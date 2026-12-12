"""Head-owned batch dated settings on the existing availability ledger."""
import hashlib
import json

from nicegui_app.persistence.member_exchanges import mark_recheck_people
from nicegui_app.persistence.person_notices import record_team_notice
from nicegui_app.services.effective_availability import append_changes
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.member_dated_availability import DAY_CODES, period
from nicegui_app.services.workflow_types import WorkflowConflictError


class HeadDatedAvailabilityMixin:
    @staticmethod
    def _batch_people(person_ids):
        values = tuple(person_ids)
        if not values or any(type(value) is not str or not value for value in values) or len(set(values)) != len(values):
            raise ValueError('Choose distinct people for the dated setting.')
        return tuple(sorted(values))

    def _head_dated_batch_preview(self, session, identities, scope, dates, allowed):
        rows = []
        for identity in identities:
            _, person = self._head_target(session, identity)
            if any(not person.starts_on <= day < person.ends_before for day in dates):
                raise WorkflowConflictError('Choose dates within each selected person’s current school-year membership.')
            review = self._dated_preview(session, person, scope, dates, allowed=allowed)
            self._scope_impacts(session, review, person.year_start)
            rows.append({**review, 'personId':person.id, 'name':person.name_zh,
                         'className':person.class_name,
                         'changedDates':sum(day['before'] != day['after'] for day in review['calendar'])})
        evidence = {'scope':scope, 'allowed':allowed, 'people':rows, 'basis':'head_dated_batch',
                    'publishedAction':'KEEP_EXISTING', 'baselineUnchanged':True}
        return {**evidence, 'fingerprint':hashlib.sha256(json.dumps(evidence,sort_keys=True).encode()).hexdigest()}

    def preview_head_dated_batch(self, person_ids, start, end, weekdays, *, allowed=False, rule_profile='weekly'):
        self.portal._guard()
        if type(allowed) is not bool:
            raise ValueError('Choose whether these dates are available.')
        identities = self._batch_people(person_ids)
        scope, dates = period(start,end,weekdays,rule_profile)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._head_dated_batch_preview(session,identities,scope,dates,allowed)

    def save_head_dated_batch(self, person_ids, start, end, weekdays, *, allowed=False, rule_profile='weekly',
                              reason, preview_fingerprint, command_id):
        from nicegui_app.services.member_availability import _reason
        self.portal._guard()
        if type(allowed) is not bool:
            raise ValueError('Choose whether these dates are available.')
        identities = self._batch_people(person_ids)
        scope, dates = period(start,end,weekdays,rule_profile)
        reason = _reason(reason,required=False)
        def authorize(session):
            for identity in identities:
                self._head_target(session,identity)
        def action(session):
            review = self._head_dated_batch_preview(session,identities,scope,dates,allowed)
            if review['fingerprint'] != preview_fingerprint:
                raise WorkflowConflictError('The people, availability or published duties changed. Review the whole batch again.')
            changed = []
            for row in review['people']:
                if not row['changedDates']:
                    continue
                _, person = self._head_target(session,row['personId'])
                append_changes(session,person.id,(DAY_CODES.index(day) for day in scope['weekdays']),allowed,
                    now=self.workflow._now(),rule_profile=rule_profile,start=start,end=end,membership_id=person.membership_id)
                person.version += 1
                person.updated_at = self.workflow._now()
                changed.append(person.id)
            if changed:
                mark_recheck_people(session,tuple(changed))
                record_team_notice(session,membership_date=member_business_time(session).membership_date,
                    command_id=command_id,person_ids=tuple(changed),team_id=scope['teamId'],
                    kind='dated_availability_changed',head_kind='team_availability_changed',now=self.workflow._now())
            return {'operation':'head_dated_availability_batch',
                    'status':'saved' if changed else 'unchanged','personIds':list(identities),
                    'changedPersonIds':changed,'scope':scope,'allowed':allowed,'baselineUnchanged':True,
                    'publishedAction':'KEEP_EXISTING','review':review}
        return self.portal._observed_command('head_dated_availability_batch',command_id,
            {'personIds':list(identities),'scope':scope,'allowed':allowed,'reason':reason,
             'previewFingerprint':preview_fingerprint},action,study_head=True,authorize_before_claim=authorize)
