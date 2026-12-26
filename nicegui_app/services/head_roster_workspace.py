"""Fixed full roster surface for the live Head's Study Prefects school year.

The same transactional owners implement operator and Head actions. This facade
does not forward arbitrary attributes or grant persistent-write/ADMIN access.
Each read and write rechecks the actor and captured target in its own session.
"""
from datetime import date, timedelta
from functools import lru_cache

from sqlalchemy import select
from roster_policy import SchoolDay

from nicegui_app.access_context import AccessMode
from nicegui_app.persistence.models import AuditEventRecord, OperationCommandRecord
from nicegui_app.services.study_exception_scope import plan_in_year
from roster_core.command_identity import normalize_command_id


class _TargetDocuments:
    """Reuse parsed text only within one Head action. No session or decisions are kept."""

    def __init__(self):
        from roster_core.publication import decode_publication, decode_publication_and_source
        from roster_core.schedule_draft import decode_draft

        self.draft = lru_cache(maxsize=1, typed=True)(decode_draft)
        self.publication = lru_cache(maxsize=1, typed=True)(decode_publication_and_source)
        self.previous = lru_cache(maxsize=1, typed=True)(decode_publication)


class HeadRosterWorkspace:
    access_mode = AccessMode.MEMBER
    period_report_domains = ('dated', 'legacy')

    def __init__(self, portal):
        self.portal = portal
        self._workflow = portal._workflow

    def _target(self, *, year=None, draft=None, publication=None, template=None, version=None, dates=(), command=None, person=None, leave=None):
        command = normalize_command_id(command) if command is not None else None
        documents = _TargetDocuments() if draft is not None or publication is not None or command is not None else None
        def check(session, current_year):
            if year is not None and (type(year) is not int or year != current_year):
                raise PermissionError('Select the current Head school year.')
            lower, upper = date(current_year, 9, 1), date(current_year + 1, 9, 1)
            def plan(value):
                if not plan_in_year(value, current_year):
                    raise PermissionError('This roster belongs to another Head school year.')
            if any(type(day) is not date or not lower <= day < upper for day in dates):
                raise PermissionError('Keep the roster dates in the current Head school year.')
            if draft is not None:
                plan(self._workflow._read_dated_draft(session, draft, version, documents=documents).draft)
            if publication is not None:
                plan(self._workflow._read_publication(session, publication, version, documents=documents).plan)
            if template is not None and self._workflow._template_snapshot(session, template, version=version).settings.year_start != current_year:
                raise PermissionError('This template belongs to another Head school year.')
            stored_command = session.get(OperationCommandRecord, command) if command is not None else None
            if stored_command is not None:
                import json
                subject = self.portal._context.principal.subject
                rows = session.scalars(select(AuditEventRecord).where(AuditEventRecord.command_id == command,
                    AuditEventRecord.event_type == stored_command.operation_type)).all()
                authority = json.loads(rows[0].metadata_json).get('headAuthority', {}) if len(rows) == 1 else {}
                current_actor, _ = self.portal._study_head(session)
                grant_version = current_actor.global_grant.version if current_actor.global_grant else None
                if (not authority or authority.get('accountId') != current_actor.account.id
                        or (self.portal._study_scope.selection and authority.get('globalGrantVersion') != grant_version)
                        or (not self.portal._study_scope.selection and authority.get('membershipId') != current_actor.membership.membership_id)
                        or authority.get('identityId') != current_actor.identity.id
                        or authority.get('teamId') != 'study_prefects' or authority.get('yearStart') != current_year
                        or authority.get('role') != ('system_administrator' if self.portal._study_scope.selection else 'head')
                        or rows[0].actor_mode != 'member' or rows[0].actor_subject != subject):
                    raise PermissionError('This is not your Head command.')
                receipt = json.loads(stored_command.result_json)
                if 'documentDigest' in receipt and 'scheduleId' in receipt:
                    identity = receipt['scheduleId']
                    if identity.startswith('DRAFT-'):
                        plan(self._workflow._read_dated_draft(session, identity, receipt['version'], documents=documents).draft)
                    elif identity.startswith('ROSTER-'):
                        from roster_core.publication import PublicationId
                        plan(self._workflow._read_publication(session, PublicationId(identity), receipt['version'], documents=documents).plan)
            selected_person = person
            if leave is not None:
                from nicegui_app.persistence.models import LeaveDeclarationRecord
                value = session.get(LeaveDeclarationRecord, leave)
                if value is None or not lower <= value.week_start + timedelta(days=SchoolDay[value.day]) < upper:
                    raise PermissionError('This leave is outside the current Head school year.')
                selected_person = value.prefect_id
            if selected_person is not None:
                from nicegui_app.persistence.models import DatedPersonRecord
                member = session.scalar(select(DatedPersonRecord).where(DatedPersonRecord.id == selected_person,
                    DatedPersonRecord.team_id == 'study_prefects', DatedPersonRecord.year_start == current_year,
                    DatedPersonRecord.active.is_(True)))
                if member is None:
                    raise PermissionError('Select a current member of your team and school year.')
        return check

    def _call(self, method, *args, operation=None, publication=False, target=None, children=None, **kwargs):
        # All method names below are server-owned literals, never request data.
        if 'command_id' in kwargs:
            kwargs['command_id'] = normalize_command_id(kwargs['command_id'])
        return self.portal._head_roster_call(lambda: method(*args, **kwargs),
            command_id=kwargs.get('command_id'), publication=publication,
            operations=() if operation is None else (operation,), target=target, children=children)

    def export_profiles(self):
        return self._call(self._workflow.export_profiles)

    def export_profile(self, profile_id=None, *, version=None):
        return self._call(self._workflow.export_profile, profile_id, version=version)

    def policy_current(self, year_start):
        return self._call(self._workflow.policy_current, year_start, target=self._target(year=year_start))

    def policy_calendar(self, year_start, *, revision=None):
        return self._call(self._workflow.policy_calendar, year_start, revision=revision,
                          target=self._target(year=year_start))

    def activity_calendar_review(self, dates):
        return self._call(self._workflow.activity_calendar_review, dates, target=self._target(dates=dates))

    def save_policy_calendar(self, year_start, calendar, *, expected_revision, command_id):
        return self._call(self._workflow.save_policy_calendar, year_start, calendar,
            expected_revision=expected_revision, command_id=command_id, operation='policy_calendar_saved',
            target=self._target(year=year_start))

    def policy_calendar_command_result(self, *, command_id):
        return self._call(self._workflow.policy_calendar_command_result, command_id=command_id,
                          target=self._target(command=command_id))

    def policy_impact_preview(self, year_start, policy, from_date):
        return self._call(self._workflow.policy_impact_preview, year_start, policy, from_date,
                          target=self._target(year=year_start))

    def policy_scenario_preview(self, year_start, proposed_policy, week_start, *, expected_revision,
                                history_multiplier=1.0, proposed_history_multiplier=1.0):
        return self._call(self._workflow.policy_scenario_preview, year_start, proposed_policy, week_start,
            expected_revision=expected_revision, history_multiplier=history_multiplier,
            proposed_history_multiplier=proposed_history_multiplier, target=self._target(year=year_start))

    def policy_revision(self, year_start, revision):
        return self._call(self._workflow.policy_revision, year_start, revision, target=self._target(year=year_start))

    def initialize_policy(self, year_start, *, command_id):
        return self._call(self._workflow.initialize_policy, year_start, command_id=command_id,
            operation='policy_initialized', target=self._target(year=year_start))

    def save_policy(self, year_start, policy, *, expected_revision, command_id):
        return self._call(self._workflow.save_policy, year_start, policy, expected_revision=expected_revision,
            command_id=command_id, operation='policy_saved', target=self._target(year=year_start))

    def policy_copy_preview(self, source_year, target_year, sections):
        return self._call(self._workflow.policy_copy_preview, source_year, target_year, sections,
            target=self._target(year=target_year))

    def initialize_configured_policy(self, year_start, policy, *, command_id):
        return self._call(self._workflow.initialize_configured_policy, year_start, policy, command_id=command_id,
            operation='policy_configured', target=self._target(year=year_start))

    def policy_command_result(self, *, command_id):
        return self._call(self._workflow.policy_command_result, command_id=command_id,
            target=self._target(command=command_id))

    def dashboard_summary(self, week_start):
        def read():
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                _, year = self.portal._study_head(session)
                people = self._workflow._active_prefects(session, dates=(date(year, 9, 1),))
                chosen = self._workflow._dated_summaries(session, week_start=week_start, limit=1)
                recent = self._workflow._dated_summaries(session, limit=1)
                return dict(hasPrefects=bool(people), selectedWeek=chosen[0].dashboard_week() if chosen else None,
                    recentWeeks=[item.dashboard_week() for item in recent])
        return self.portal._head_roster_call(read, operations=())

    def dated_roster_summaries(self, **options):
        return self._call(self._workflow.dated_roster_summaries, **options,
            target=self._target(draft=options.get('draft_id')))

    def dated_draft_snapshot(self, schedule_id, *, version=None):
        return self._call(self._workflow.dated_draft_snapshot, schedule_id, version=version,
            target=self._target(draft=schedule_id, version=version))

    def publication_snapshot(self, identity, *, version=None):
        return self._call(self._workflow.publication_snapshot, identity, version=version,
            target=self._target(publication=identity, version=version))

    def publication_comparison(self, identity, *, before_version=None, after_version=None, history_page=1,
                               history_through_version=None):
        """Compare own-team snapshots and page through a fixed revision range."""
        from roster_core.publication import PublicationId, effective_occupancy
        from nicegui_app.persistence.models import PublicationRevisionRecord
        from nicegui_app.services.dated_draft_types import draft_version
        from nicegui_app.services.publication_comparison import compare_publications
        identity = PublicationId(identity)
        for version in (before_version, after_version, history_through_version):
            if version is not None:
                draft_version(version)
        if type(history_page) is not int or history_page < 1:
            raise ValueError('Select an existing revision-history page.')
        def read():
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                _, year = self.portal._study_head(session)
                current = self._workflow._read_publication(session, identity)
                records = session.execute(select(PublicationRevisionRecord.version, PublicationRevisionRecord.created_at)
                    .where(PublicationRevisionRecord.schedule_id == identity.value)
                    .order_by(PublicationRevisionRecord.version)).all()
                versions = [row.version for row in records]
                if len(versions) != current.version or any(version != position for position, version in enumerate(versions, 1)):
                    raise ValueError('Publication history differs from its current pointer.')
                history_ceiling = current.version if history_through_version is None else history_through_version
                page_end = history_ceiling - (history_page - 1) * 20
                if history_ceiling > current.version or page_end < 1:
                    raise ValueError('Select an existing revision-history page.')
                after = current.version if after_version is None else after_version
                before = max(1, after - 1) if before_version is None else before_version
                if before not in versions or after not in versions or before > after:
                    raise ValueError('Select an earlier and a later revision of this publication.')
                snapshots = {current.version: current}
                def snapshot(version):
                    if version not in snapshots:
                        snapshots[version] = self._workflow._read_publication(session, identity, version)
                    value = snapshots[version]
                    lower, upper = date(year, 9, 1), date(year + 1, 9, 1)
                    if (value.plan.policy_ref.year_start != year
                            or any(not lower <= day < upper for day in value.plan.schedule.dates)
                            or any(item.team_id != 'study_prefects' for item in effective_occupancy((value,)))):
                        raise PermissionError('This publication is outside your Head team and school year.')
                    return value
                result = compare_publications(snapshot(before), snapshot(after))
                page_records = reversed(records[max(0, page_end - 20):page_end])
                result.update(currentVersion=current.version, versions=versions, historyPage=history_page,
                    historyHasNext=page_end > 20, history=[
                        {'version': row.version, 'status': snapshot(row.version).status,
                            'operation': snapshot(row.version).operation, 'reason': snapshot(row.version).reason,
                            'recordedAt': row.created_at.isoformat() + 'Z'} for row in page_records])
                return result
        return self.portal._head_roster_call(read, operations=(), target=self._target(publication=identity))

    def create_dated_weekly_draft(self, year_start, policy_revision, week_start, *, command_id, **options):
        return self._call(self._workflow.create_dated_weekly_draft, year_start, policy_revision, week_start,
            command_id=command_id, operation='dated_draft_created',
            target=self._target(year=year_start, dates=tuple(week_start + timedelta(days=i) for i in range(5))), **options)

    def create_cp_draft(self, reference, start, end, selected_dates, *, command_id, **options):
        selected_dates = tuple(selected_dates)
        return self._call(self._workflow.create_cp_draft, reference, start, end, selected_dates,
            command_id=command_id, operation='dated_draft_created',
            target=self._target(year=reference.year_start, dates=(start, end, *selected_dates)), **options)

    def activity_scenario_preview(self, baseline, proposed, *, source_id=None,
                                  expected_version=None, expected_publication_version=None):
        from roster_core.publication import PublicationId
        publication = PublicationId(source_id) if isinstance(source_id, str) and source_id.startswith('ROSTER-') else None
        draft = source_id if publication is None else None
        return self._call(self._workflow.activity_scenario_preview, baseline, proposed,
            source_id=source_id, expected_version=expected_version,
            expected_publication_version=expected_publication_version,
            target=self._target(year=proposed.reference.year_start, draft=draft, publication=publication,
                dates=(baseline.start, baseline.end, proposed.start, proposed.end, *baseline.dates, *proposed.dates)))

    def create_custom_draft(self, reference, custom, *, command_id, **options):
        return self._call(self._workflow.create_custom_draft, reference, custom, command_id=command_id,
            operation='dated_draft_created', target=self._target(year=reference.year_start, dates=custom.dates), **options)

    def revise_cp_draft(self, schedule_id, policy, start, end, selected_dates, *, command_id, **options):
        selected_dates = tuple(selected_dates)
        return self._call(self._workflow.revise_cp_draft, schedule_id, policy, start, end, selected_dates,
            command_id=command_id, operation='cp_draft_settings_revised',
            target=self._target(draft=schedule_id, dates=(start, end, *selected_dates)), **options)

    def revise_custom_draft(self, schedule_id, reference, custom, *, command_id, **options):
        return self._call(self._workflow.revise_custom_draft, schedule_id, reference, custom,
            command_id=command_id, operation='custom_draft_settings_revised',
            target=self._target(year=reference.year_start, draft=schedule_id, dates=custom.dates), **options)

    def edit_dated_draft(self, schedule_id, changes, *, command_id, **options):
        return self._call(self._workflow.edit_dated_draft, schedule_id, changes, command_id=command_id,
            operation='dated_draft_edited', target=self._target(draft=schedule_id), **options)

    def regenerate_dated_draft(self, schedule_id, *, command_id, **options):
        return self._call(self._workflow.regenerate_dated_draft, schedule_id, command_id=command_id,
            operation='dated_draft_regenerated', target=self._target(draft=schedule_id), **options)

    def adopt_dated_draft_policy(self, schedule_id, policy_revision, *, command_id, **options):
        return self._call(self._workflow.adopt_dated_draft_policy, schedule_id, policy_revision,
            command_id=command_id, operation='dated_draft_policy_adopted', target=self._target(draft=schedule_id), **options)

    def revise_dated_exceptions(self, schedule_id, exceptions, *, command_id, **options):
        return self._call(self._workflow.revise_dated_exceptions, schedule_id, exceptions, command_id=command_id,
            operation='dated_draft_exceptions_revised', target=self._target(draft=schedule_id), **options)

    def dated_draft_candidate_review(self, schedule_id, seat, **options):
        return self._call(self._workflow.dated_draft_candidate_review, schedule_id, seat,
            target=self._target(draft=schedule_id), **options)

    def dated_draft_edit_preview(self, schedule_id, **options):
        return self._call(self._workflow.dated_draft_edit_preview, schedule_id,
            target=self._target(draft=schedule_id), **options)

    def dated_draft_vacancy_shortages(self, schedule_id, **options):
        return self._call(self._workflow.dated_draft_vacancy_shortages, schedule_id,
            target=self._target(draft=schedule_id), **options)

    def dated_repair_preview(self, schedule_id, **options):
        return self._call(self._workflow.dated_repair_preview, schedule_id, target=self._target(draft=schedule_id), **options)

    def dated_draft_command_result(self, *, command_id):
        return self._call(self._workflow.dated_draft_command_result, command_id=command_id,
            target=self._target(command=command_id))

    def publication_command_result(self, *, command_id):
        return self._call(self._workflow.publication_command_result, command_id=command_id,
            target=self._target(command=command_id))

    def _publication_target(self, draft_id):
        def check(session, year):
            from nicegui_app.persistence.member_exchanges import ACTIVE
            from nicegui_app.persistence.models import MemberExchangeRecord
            from nicegui_app.services.member_exchanges import exchange_year_scope
            self._target(draft=draft_id)(session, year)
            outside = session.scalar(select(MemberExchangeRecord.id).where(
                MemberExchangeRecord.draft_id == draft_id, MemberExchangeRecord.status.in_(ACTIVE),
                exchange_year_scope(year).is_not(True)).limit(1))
            if outside is not None:
                raise PermissionError("A pending return links to a duty outside this workspace.")
        return check

    @property
    def closure_reason_optional(self):
        return self.portal._study_scope.selection is None

    @property
    def can_review_initial_publication_exception(self):
        return self.portal._study_scope.selection is not None

    def initial_publication_exception_review(self, draft_id, **options):
        return self._call(self._workflow.initial_publication_exception_review, draft_id,
                          target=self._publication_target(draft_id), **options)

    def publish_dated_draft(self, draft_id, *, command_id, **options):
        from nicegui_app.services.draft_return_publication import child_command, selections
        command_id = normalize_command_id(command_id)
        children = {child_command(command_id, item['id']): ('member_exchange_action', {
            'parentPublicationCommand': command_id, 'id': item['id'], 'version':item['version'],
            'proposalDigest':item['proposalDigest']}) for item in selections(options.get('draft_returns', ()))}
        draft_target = self._publication_target(draft_id)
        target = draft_target
        if options.get("administrative_exception") is not None:
            def target(session, year):
                current, _ = self.portal._study_head(session)
                if not self.portal._study_scope.selection or current.global_grant is None:
                    raise PermissionError("Select Study work scope with a current System Administrator grant.")
                draft_target(session, year)
                existing = session.get(OperationCommandRecord, command_id)
                if existing is not None and existing.status == "committed":
                    self._target(command=command_id)(session, year)
        return self._call(self._workflow.publish_dated_draft, draft_id, command_id=command_id,
            operation='publication_published', publication=True, target=target, children=children, **options)

    def publication_candidate_review(self, identity, seat, **options):
        return self._call(self._workflow.publication_candidate_review, identity, seat,
            target=self._target(publication=identity), **options)

    def published_open_seat_review(self, identity, seat, *, expected_version, reopen):
        return self._call(self._workflow.published_open_seat_review, identity, seat,
            expected_version=expected_version, reopen=reopen, target=self._target(publication=identity))

    def change_published_open_seat(self, identity, seat, person, *, expected_version, command_id,
                                   confirmed, reopen, reason="", expected_team_notice=None):
        if confirmed is not True:
            raise ValueError("Confirm the selected seat change before publishing.")
        return self._call(self._workflow.change_published_open_seat, identity, seat, person,
            expected_version=expected_version, command_id=command_id, reopen=reopen, reason=reason,
            expected_team_notice=expected_team_notice, operation='publication_corrected', publication=True,
            target=self._target(publication=identity, version=expected_version))

    def draft_return_publication_review(self, draft_id, **options):
        return self._call(self._workflow.draft_return_publication_review, draft_id,
            target=self._publication_target(draft_id), **options)

    def reconcile_draft_return_publication(self, draft_id, **options):
        return self._call(self._workflow.reconcile_draft_return_publication, draft_id,
            target=self._publication_target(draft_id), **options)

    def require_current_dates(self, dates):
        """Recheck Head access and return the workflow's UTC time for the authorised view."""
        return self._call(self._workflow._now, target=self._target(dates=dates))

    def cp_people_choices(self, *, only_assist=False, dates=None):
        # The renderer can ask for Assist owners before dates are selected.
        def read():
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                _, year = self.portal._study_head(session)
                selected = tuple(dates) if dates is not None else (date(year, 9, 1),)
                self._target(dates=selected)(session, year)
                from nicegui_app.services.cp_workflow import CpPersonChoice
                people = self._workflow._active_prefects(session, dates=selected)
                if dates is not None:
                    from nicegui_app.services.effective_availability import project_people
                    from roster_core.effective_availability import available_on
                    people = project_people(session, people, selected)
                    people = [person for person in people if any(available_on(person, day) for day in selected)]
                return tuple(CpPersonChoice(person.id, person.name, person.class_name, person.form) for person in sorted(people, key=lambda p:(p.name,p.id))
                    if not only_assist or person.role.value == 'assistant_head')
        return self.portal._head_roster_call(read, operations=())

    def pre_generation_leaves(self, week_start, *, include_inactive=False):
        def read():
            from nicegui_app.persistence.models import LeaveDeclarationRecord, DatedPersonRecord
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                _, year = self.portal._study_head(session)
                statement = select(LeaveDeclarationRecord, DatedPersonRecord).join(DatedPersonRecord,
                    DatedPersonRecord.id == LeaveDeclarationRecord.prefect_id).where(
                    LeaveDeclarationRecord.week_start == week_start,
                    LeaveDeclarationRecord.day.in_([day.name for day in SchoolDay if
                        date(year, 9, 1) <= week_start + timedelta(days=day) < date(year + 1, 9, 1)]),
                    DatedPersonRecord.team_id == 'study_prefects',
                    DatedPersonRecord.year_start == year)
                if not include_inactive:
                    statement = statement.where(LeaveDeclarationRecord.active.is_(True))
                statement = statement.order_by(LeaveDeclarationRecord.day, DatedPersonRecord.name_zh)
                return [{**self._workflow._leave_declaration_output(row, member),
                    **({'active': row.active} if include_inactive else {})} for row, member in session.execute(statement)]
        return self.portal._head_roster_call(read, operations=())

    def declare_leave(self, *, week_start, prefect_id, command_id, **options):
        day = options.get("day")
        if day not in SchoolDay.__members__:
            raise ValueError("Choose a valid school day for the leave declaration.")
        return self._call(self._workflow.declare_leave, week_start=week_start, prefect_id=prefect_id,
            command_id=command_id, operation='pre_generation_leave_declared',
            target=self._target(dates=(week_start + timedelta(days=SchoolDay[day]),), person=prefect_id), **options)

    def cancel_pre_generation_leave(self, leave_declaration_id, *, command_id, **options):
        return self._call(self._workflow.cancel_pre_generation_leave, leave_declaration_id,
            command_id=command_id, operation='pre_generation_leave_cancelled',
            target=self._target(leave=leave_declaration_id), **options)

    def pending_backup_obligation_count(self):
        return self._call(self._workflow.pending_backup_obligation_count)

    def custom_templates(self, *, page=1, archived=False):
        return self._call(self._workflow.custom_templates, page=page, archived=archived)

    def custom_template(self, identity, *, version=None):
        return self._call(self._workflow.custom_template, identity, version=version, target=self._target(template=identity, version=version))

    def save_custom_template(self, schedule_id, *, command_id, **options):
        return self._call(self._workflow.save_custom_template, schedule_id, command_id=command_id,
            operation='custom_template_saved', target=self._target(draft=schedule_id), **options)

    def update_custom_template(self, identity, *, command_id, **options):
        return self._call(self._workflow.update_custom_template, identity, command_id=command_id,
            operation='custom_template_updated', target=self._target(template=identity), **options)

    def build_period_report(self, *, period_start=None, period_end=None, source_domain='dated'):
        def read():
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                _, year = self.portal._study_head(session)
                return self._workflow._build_period_report(session, period_start=period_start, period_end=period_end,
                    source_domain=source_domain, scope_year=year)
        return self.portal._head_roster_call(read, operations=())

    def issue_period_report_download(self, report, *, kind, person_id=None):
        from nicegui_app.services.head_report_exports import issue_period
        return issue_period(self.portal, report, kind=kind, person_id=person_id)

    def issue_service_report_download(self, report, *, kind, person_id=None, appearance=None):
        from nicegui_app.services.head_report_exports import issue_hours
        return issue_hours(self.portal, report, kind=kind, person_id=person_id, appearance=appearance)

    def scheduled_service_report(self, *, start, end, mode='all'):
        def read():
            from roster_core.service_minutes import scheduled_service_minutes
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                _, year = self.portal._study_head(session)
                self._target(dates=(start, end))(session, year)
                values = tuple(value for value in self._workflow._current_publications(session)
                    if plan_in_year(value.plan, year))
                return scheduled_service_minutes(values, start=start, end=end, mode=mode)
        return self.portal._head_roster_call(read, operations=())

    def fairness_rows(self):
        def read():
            from nicegui_app.services.publication_types import rows_with_publication_fairness
            with self._workflow._session() as session:
                self._workflow._begin_consistent_read(session)
                self._workflow._require_policy_actor(session=session)
                _, year = self.portal._study_head(session)
                people = self._workflow._active_prefects(session, dates=(date(year,9,1),))
                anchors = [dict(id=p.id,nameZh=p.name,form=p.form,className=p.class_name,
                    historyWeight=p.history_weight,historyDuties=p.history_duties) for p in people]
                current = tuple(value for value in self._workflow._current_publications(session)
                    if plan_in_year(value.plan, year))
                return rows_with_publication_fairness(anchors, current, session=session)
        return self.portal._head_roster_call(read, operations=())
