"""Reviewed school-year enrolment of an existing person, without identity cloning.

This service does not end a membership or cancel duties. Departure uses its
separate impact-handling commands. Selecting a directory profile is presentation
state; authorization and scheduling continue to resolve actual dates.
"""
from datetime import date
from uuid import uuid4
from sqlalchemy import func, or_, select
from nicegui_app.persistence.models import (PersonRecord, TeamMembershipRecord, PrefectAvailabilityRecord,
    PersonMergeRecord, PersonCorrectionRecord, PersonNoticeRecord)
from nicegui_app.services.directory_identity import school_year_fields
from nicegui_app.services.member_authorization import member_business_time, resolve_actor
from nicegui_app.services.identity_correction import record_data, encoded
from nicegui_app.services.member_security import digest
from nicegui_app.services.member_directory_guard import head_term_overlaps
from nicegui_app.services.workflow_types import PrefectInput, WorkflowConflictError


class TeamMemberships:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def _actor(self, session):
        principal = self.portal._guard()
        actor = resolve_actor(session, principal, require_team=False)
        self.portal._study_scope.require_current()
        if actor.global_grant and not self.portal._study_scope.selection:
            return actor
        return self.portal._study_head(session)[0]

    def recheck_head_access(self, classification=False):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            if classification:
                self.portal._study_head(session)
            else:
                self._actor(session)
            return True

    def _year(self, session, actor):
        if actor.global_grant and not self.portal._study_scope.selection:
            return None  # Existing global enrolment governance.
        return self.portal._study_year(session)

    @staticmethod
    def _directory(session_year):
        people = select(PersonRecord)
        if session_year is None:
            return people
        profiles = select(TeamMembershipRecord.membership_id).where(TeamMembershipRecord.person_id == PersonRecord.id)
        # Existing Study identities can re-enrol, and an unassigned school identity can join.
        study = profiles.where(TeamMembershipRecord.team_id == "study_prefects",
                               TeamMembershipRecord.year_start <= session_year)
        return people.where(or_(study.exists(), ~profiles.exists()))

    @staticmethod
    def _study_profiles(year):
        query = select(TeamMembershipRecord).where(TeamMembershipRecord.team_id == "study_prefects")
        return query.where(TeamMembershipRecord.year_start == year) if year is not None else query

    def _visible_person_options(self, year, directory):
        # The class is the latest one the existing profiles read could show.
        # Rank matching names before pagination, inside the same directory and year.
        visible_class = self._study_profiles(year).with_only_columns(TeamMembershipRecord.class_name).where(
            TeamMembershipRecord.person_id == PersonRecord.id
        ).order_by(TeamMembershipRecord.year_start.desc(), TeamMembershipRecord.membership_id).limit(1).correlate(
            PersonRecord).scalar_subquery()
        people = directory.with_only_columns(PersonRecord.id.label("id"), PersonRecord.name_zh.label("name"),
            PersonRecord.version.label("version"), func.coalesce(func.trim(visible_class), "").label("class_name")).subquery()
        peers = (people.c.name, people.c.class_name)
        return select(people,
            func.count().over(partition_by=peers).label("peer_count"),
            func.row_number().over(partition_by=peers, order_by=people.c.id).label("peer_number"),
        ).subquery()

    @staticmethod
    def _person_option(row):
        return {"id": row.id, "name": row.name, "version": row.version,
                **({"className": row.class_name} if row.class_name else {}),
                **({"matchCode": f"{row.peer_number:02d}"} if row.peer_count > 1 else {})}

    def people(self, *, query="", page=1, with_page=False):
        if type(query) is not str or len(query) > 120 or type(page) is not int or page < 1:
            raise ValueError("Invalid person search.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            year = self._year(session, self._actor(session))
            directory = self._directory(year).where(PersonRecord.name_zh.contains(query.strip(), autoescape=True))
            choices = self._visible_person_options(year, directory)
            rows = session.execute(select(choices).order_by(choices.c.name, choices.c.id).offset((page-1)*20).limit(21 if with_page else 20)).all()
            items = [self._person_option(row) for row in rows[:20]]
            return {"items": items, "hasNext": len(rows) > 20} if with_page else items

    def person_option(self, person_id):
        """Bind a direct selection to the same scoped label as a search result."""
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            year = self._year(session, self._actor(session))
            directory = self._directory(year)
            name = session.scalar(directory.with_only_columns(PersonRecord.name_zh).where(PersonRecord.id == person_id))
            if name is None:
                raise PermissionError("This person is outside the available membership directory.")
            peers = self._visible_person_options(year, directory.where(PersonRecord.name_zh == name))
            row = session.execute(select(peers).where(peers.c.id == person_id)).one()
            return self._person_option(row)

    def profiles(self, person_id):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            year = self._year(session, self._actor(session))
            query = self._study_profiles(year).where(TeamMembershipRecord.person_id == person_id)
            return [record_data(row) for row in session.scalars(query.order_by(TeamMembershipRecord.year_start))]

    @staticmethod
    def _recurring_source(session, person_id, year_start):
        from nicegui_app.services.questionnaire_availability import confirmed_recurring
        previous = session.scalar(select(TeamMembershipRecord).where(
            TeamMembershipRecord.person_id == person_id, TeamMembershipRecord.team_id == 'study_prefects',
            TeamMembershipRecord.year_start < year_start).order_by(TeamMembershipRecord.year_start.desc()).limit(1))
        return confirmed_recurring(session, previous) if previous else None

    def _preview(self, session, person_id, expected_version, values):
        actor = self._actor(session)
        year = self._year(session, actor)
        person = session.scalar(self._directory(year).where(PersonRecord.id == person_id))
        if person is None or type(expected_version) is not int or person.version != expected_version:
            raise WorkflowConflictError("The person changed; reload the identity before enrolment.")
        required = {"yearStart", "startsOn", "endsBefore", "form", "className", "roleCode", "availableDays",
            "needsMentoring", "fixedGeneralDuty", "selectDirectory"}
        if type(values) is not dict or set(values) != required or any(type(values[key]) is not bool
                for key in ("needsMentoring", "selectDirectory")):
            raise ValueError("Supply a complete explicit school-year profile.")
        if year is not None and values["yearStart"] != year:
            raise PermissionError("Select the current Study Prefects school year.")
        bounds = school_year_fields(self.workflow._now().date(), values["yearStart"])
        start, end = date.fromisoformat(values["startsOn"]), date.fromisoformat(values["endsBefore"])
        if not bounds["starts_on"] <= start < end <= bounds["ends_before"]:
            raise ValueError("Membership dates must stay within the selected school year; the end is exclusive.")
        source = self._recurring_source(session, person_id, values['yearStart']) if values['availableDays'] is None else None
        days = source['days'] if source else () if values['availableDays'] is None else values['availableDays']
        item = PrefectInput(name_zh=person.name_zh, name_en=person.name_en, year_start=values["yearStart"],
            form=values["form"], class_name=values["className"], role_code=values["roleCode"],
            available_days=tuple(days), needs_mentoring=values["needsMentoring"],
            fixed_general_duty=values["fixedGeneralDuty"])
        self.workflow._validate_prefect_input(item)
        members = session.scalars(select(TeamMembershipRecord).where(TeamMembershipRecord.person_id == person_id,
            TeamMembershipRecord.team_id == "study_prefects").order_by(TeamMembershipRecord.year_start)).all()
        blockers = []
        if values['availableDays'] is None and source is None:
            blockers.append('confirmed_availability_required')
        merged = session.get(PersonMergeRecord, person_id)
        if merged and merged.active:
            blockers.append("merged_person_requires_correction")
        if any(row.year_start == values["yearStart"] for row in members):
            blockers.append("membership_year_already_exists")
        if any(row.starts_on < end and start < row.ends_before for row in members):
            blockers.append("membership_dates_overlap")
        if item.role_code == "head" and actor.global_grant is None:
            blockers.append("head_membership_requires_system_administrator")
        if item.role_code == "assistant_head" and item.fixed_general_duty != "NONE":
            owner = session.scalar(select(TeamMembershipRecord.membership_id).where(TeamMembershipRecord.team_id == "study_prefects",
                TeamMembershipRecord.year_start == values["yearStart"], TeamMembershipRecord.active.is_(True),
                TeamMembershipRecord.role_code == "assistant_head", TeamMembershipRecord.fixed_general_duty == item.fixed_general_duty))
            if owner:
                blockers.append("assist_weekday_already_owned")
        evidence = {"personId": person_id, "personVersion": person.version, "name": person.name_zh,
            "recurringAvailabilitySource": source, "effectiveAvailableDays": list(item.available_days),
            "values": values, "memberships": [record_data(row) for row in members if year is None or row.year_start == year],
            "actorEvidence": actor.evidence(), "systemAdministrator": actor.global_grant is not None,
            "blockers": blockers, "newYearFairnessAnchor": {"weight": 0, "duties": 0},
            "accountsAndDutiesUnchanged": True, "nextActor": "operator" if not blockers else "review_required",
            "availableActions": ["confirm_enrolment"] if not blockers else ["revise_profile"]}
        if item.role_code == "head" and not blockers:
            evidence["headOverlaps"] = head_term_overlaps(session, person_id, [(start, end)])
        return {**evidence, "fingerprint": digest(evidence)}

    def preview(self, person_id, *, expected_version, values):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview(session, person_id, expected_version, values)

    def enrol(self, person_id, *, expected_version, values, fingerprint, confirmed, reason, command_id):
        if confirmed is not True or type(reason) is not str or len(reason.strip()) > 1000:
            raise ValueError("Confirm the complete enrolment preview. Any reason must be at most 1000 characters.")
        with self.workflow._session() as session:
            actor = self._actor(session)
            global_authority = actor.global_grant is not None and self.portal._study_scope.selection is None
        def authorize_target(session):
            year = self._year(session, self._actor(session))
            if year is not None and values["yearStart"] != year:
                raise PermissionError("This enrolment belongs to another school year.")
        def action(session):
            review = self._preview(session, person_id, expected_version, values)
            if review["blockers"] or review["fingerprint"] != fingerprint:
                raise WorkflowConflictError("The enrolment preview is blocked or changed. Review the current profile.")
            person = session.get(PersonRecord, person_id)
            if values["selectDirectory"]:
                for row in session.scalars(select(TeamMembershipRecord).where(TeamMembershipRecord.person_id == person_id,
                        TeamMembershipRecord.team_id == "study_prefects", TeamMembershipRecord.is_current.is_(True))):
                    row.is_current = False
                    row.membership_version += 1
                session.flush()
            member = TeamMembershipRecord(membership_id=str(uuid4()), person_id=person_id, team_id="study_prefects",
                year_start=values["yearStart"], starts_on=date.fromisoformat(values["startsOn"]),
                ends_before=date.fromisoformat(values["endsBefore"]), is_current=values["selectDirectory"],
                membership_version=1, active=True, form=values["form"], class_name=values["className"],
                role_code=values["roleCode"], needs_mentoring=values["needsMentoring"], fixed_general_duty=values["fixedGeneralDuty"])
            session.add(member)
            session.flush()
            from nicegui_app.services.effective_availability import append_changes
            from roster_policy import SchoolDay
            days = set(review['effectiveAvailableDays'])
            for allowed in (False, True):
                append_changes(session, person_id, [int(day) for day in SchoolDay if (day.name in days) == allowed],
                    allowed, now=self.workflow._now(), membership_id=member.membership_id)
            session.add_all(PrefectAvailabilityRecord(prefect_id=person_id, membership_id=member.membership_id, day=day) for day in days)
            person.version += 1
            person.updated_at = self.workflow._now()
            session.add(PersonCorrectionRecord(command_id=command_id, actor_account_id=review["actorEvidence"]["accountId"],
                person_id=person_id, action="membership_enrolled", evidence=encoded({"preview": review, "reason": reason.strip(),
                    "membershipId": member.membership_id}), created_at=self.workflow._now()))
            from nicegui_app.persistence.person_notices import record_team_notice
            record_team_notice(session, membership_date=member_business_time(session).membership_date, command_id=command_id, person_ids=(person_id,), team_id=member.team_id,
                kind="membership_enrolled", head_kind="team_membership_changed", now=self.workflow._now())
            return {"personId": person_id, "membershipId": member.membership_id, "version": person.version,
                "yearStart": member.year_start, "accountsAndDutiesUnchanged": True, "status": "enrolled"}
        return self.portal._observed_command("membership_enrolled", command_id, {"personId": person_id, "expectedVersion": expected_version,
            "values": values, "fingerprint": fingerprint, "confirmed": confirmed, "reason": reason.strip()}, action,
            system_admin=global_authority, study_head=not global_authority,
            authorize_before_claim=authorize_target)
