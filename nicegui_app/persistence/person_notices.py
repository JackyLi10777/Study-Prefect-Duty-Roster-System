"""Small same-transaction notice writer; no transport or automatic accounts."""
from datetime import date
import hashlib
import json
from sqlalchemy import select
from .models import PersonNoticeRecord, TeamMembershipRecord


def record_team_notice(session, *, command_id, person_ids, team_id, kind, now, head_kind=None, reference=None, membership_date=None):
    recipients = {identity:kind for identity in person_ids}
    if head_kind:
        if type(membership_date) is not date:
            raise ValueError("An explicit current membership date is required for Head notices.")
        heads = session.scalars(select(TeamMembershipRecord.person_id).where(TeamMembershipRecord.team_id == team_id,
            TeamMembershipRecord.active.is_(True), TeamMembershipRecord.role_code == "head",
            TeamMembershipRecord.starts_on <= membership_date, TeamMembershipRecord.ends_before > membership_date))
        recipients.update({identity:head_kind for identity in heads})
    event_id = hashlib.sha256(json.dumps([command_id, kind, reference], ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()
    for identity, selected_kind in sorted(recipients.items()):
        session.add(PersonNoticeRecord(event_id=event_id, person_id=identity, kind=selected_kind,
            command_id=command_id, created_at=now))
