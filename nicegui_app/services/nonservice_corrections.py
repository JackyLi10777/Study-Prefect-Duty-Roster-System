"""Head corrections to fairness, without rewriting issued arrangements.

The existing serialized command ledger owns the append-only revisions. A
correction identifies a publication, dated duty and person; an unrelated new
publication version does not erase it and a replacement person does not inherit it.
"""
import json

from sqlalchemy import select

from nicegui_app.persistence.models import OperationCommandRecord
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.workflow_types import WorkflowConflictError
from roster_core.assist_seats import plan_policy
from roster_core.ordinary_fairness import ordinary_duty_weight
from roster_core.publication import PublicationId
from roster_policy.configurable import ScheduleMode, row_for_seat

OPERATION = 'head_nonservice_corrected'


def correction_history(session, publication_id=None):
    query = select(OperationCommandRecord.result_json).where(
        OperationCommandRecord.operation_type == OPERATION,
        OperationCommandRecord.status == 'committed')
    if publication_id is not None:
        from sqlalchemy import func
        query = query.where(func.json_extract(OperationCommandRecord.result_json,
            '$.correction.publicationId') == publication_id)
    return tuple(json.loads(document)['correction'] for document in session.scalars(query))


def latest_corrections(session, publication_id=None):
    latest = {}
    for row in correction_history(session, publication_id):
        key = row['publicationId'], row['cell'], row['personId']
        if key not in latest or row['revision'] > latest[key]['revision']:
            latest[key] = row
    return latest


def current_exclusions(session):
    """Keys use stable cell strings, allowing one capture for every caller."""
    return frozenset((publication, person, cell) for (publication, cell, person), row
        in latest_corrections(session).items() if row['notServed'])


class HeadNonserviceCorrections:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def _publication(self, session, identity, *, require_published=True):
        self.portal._guard()
        _, year = self.portal._study_head(session)
        publication_id = PublicationId(identity)
        self.portal.roster_workspace()._target(publication=publication_id)(session, year)
        publication = self.workflow._read_publication(session, publication_id)
        if (require_published and publication.status != 'published'
                or publication.plan.schedule.mode is not ScheduleMode.WEEKLY):
            raise ValueError('Choose a published ordinary-service roster.')
        return publication

    def snapshot(self, publication_id):
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            publication = self._publication(session, publication_id, require_published=False)
            corrections = latest_corrections(session, publication_id)
            today = member_business_time(session).membership_date
            rows = []
            versions = {publication.version: publication}
            def original(correction):
                version = correction.get('sourcePublicationVersion', correction['publicationVersion'])
                if version not in versions:
                    versions[version] = self.workflow._read_publication(session,
                        PublicationId(publication_id), version)
                source = versions[version]
                cell = next(item for item in source.plan.cells
                    if item.key.value == correction['cell'] and item.prefect_id == correction['personId'])
                return source, cell

            def display_fields(source, cell):
                person = next(person for person in source.plan.people if person.id == cell.prefect_id)
                policy = plan_policy(source.plan, cell.key.duty_date)
                post = next(post for post in policy.businesses if post.business == cell.key.business)
                display = row_for_seat(source.plan.schedule, cell.key)
                return dict(name=person.name, className=person.class_name,
                    business=cell.key.business.value, room=display.room, customDisplay=display.custom_display,
                    multipleSeats=sum(row.business == display.business for row in source.plan.schedule.rows) > 1,
                    seatIndex=cell.key.seat_index, postLabel=display.business_name,
                    postLabelZh=post.display_name_zh)

            def append_row(source, cell, *, current_assignment):
                person = next(person for person in source.plan.people if person.id == cell.prefect_id)
                current = corrections.get((publication_id, cell.key.value, person.id))
                policy = plan_policy(source.plan, cell.key.duty_date)
                rows.append(dict(cell=cell.key.value, personId=person.id,
                    date=cell.key.duty_date.isoformat(), **display_fields(source, cell),
                    points=ordinary_duty_weight(cell.key.business, policy),
                    revision=current['revision'] if current else 0,
                    notServed=current['notServed'] if current else False,
                    reason=current['reason'] if current else '', currentAssignment=current_assignment,
                    editable=bool(current and current['notServed']) or
                        current_assignment and cell.key.duty_date <= today))
            if publication.status == 'published':
                for cell in publication.plan.cells:
                    if cell.state == 'assigned' and cell.prefect_id:
                        append_row(publication, cell, current_assignment=True)
            represented = {(row['cell'], row['personId']) for row in rows}
            for (_, cell_key, person), correction in corrections.items():
                if correction['notServed'] and (cell_key, person) not in represented:
                    source, cell = original(correction)
                    append_row(source, cell, current_assignment=False)
            history = [{**correction, **display_fields(*original(correction))}
                for correction in correction_history(session, publication_id)]
            return dict(publicationId=publication_id, publicationVersion=publication.version,
                rows=rows, history=sorted(history,
                    key=lambda item: (item['recordedAt'], item['revision'])))

    def record(self, publication_id, cell, person_id, *, publication_version,
               expected_revision, not_served, reason='', command_id):
        if type(not_served) is not bool or type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('Choose a correction and its current revision.')
        if type(publication_version) is not int or publication_version < 1:
            raise ValueError('Review the current published roster.')
        from nicegui_app.services.member_availability import _reason
        reason = _reason(reason, required=False)

        def authorize(session):
            self._publication(session, publication_id, require_published=not_served)

        def action(session):
            publication = self._publication(session, publication_id, require_published=not_served)
            if publication.version != publication_version:
                raise WorkflowConflictError('The published roster changed. Review the arrangement again.')
            previous = latest_corrections(session, publication_id).get((publication_id, cell, person_id))
            if (previous['revision'] if previous else 0) != expected_revision:
                raise WorkflowConflictError('This correction changed. Reload it before saving.')
            if (previous['notServed'] if previous else False) == not_served:
                raise WorkflowConflictError('This arrangement already has the selected fairness status.')
            source = publication if not_served else self.workflow._read_publication(session,
                PublicationId(publication_id), previous.get('sourcePublicationVersion', previous['publicationVersion']))
            selected = next((item for item in source.plan.cells if item.key.value == cell), None)
            if selected is None or selected.state != 'assigned' or selected.prefect_id != person_id:
                raise WorkflowConflictError('Review the person assigned to this duty.')
            if not_served and selected.key.duty_date > member_business_time(session).membership_date:
                raise ValueError('Record actual non-service on or after the duty date.')
            policy = plan_policy(source.plan, selected.key.duty_date)
            correction = dict(publicationId=publication_id, publicationVersion=publication_version,
                sourcePublicationVersion=source.version,
                cell=cell, personId=person_id, revision=expected_revision + 1,
                notServed=not_served, reason=reason, date=selected.key.duty_date.isoformat(),
                points=ordinary_duty_weight(selected.key.business, policy),
                recordedAt=self.workflow._now().isoformat(),
                effect='EXCLUDE_FROM_FAIRNESS' if not_served else 'RESTORE_FAIRNESS')
            return dict(operation=OPERATION, correction=correction, publishedArrangementUnchanged=True)

        return self.portal._observed_command(OPERATION, command_id,
            dict(publicationId=publication_id, cell=cell, personId=person_id,
                 publicationVersion=publication_version, expectedRevision=expected_revision,
                 notServed=not_served, reason=reason), action, study_head=True,
            authorize_before_claim=authorize)
