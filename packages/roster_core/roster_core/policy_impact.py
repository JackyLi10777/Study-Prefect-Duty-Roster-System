"""Read-only comparison of proposed weekly settings against frozen arrangements."""
from dataclasses import dataclass, replace
from datetime import date
from roster_core.assist_seats import plan_policy
from roster_core.effective_policy import PolicyCalendar, compile_effective_dates, operational_closures
from roster_core.policy_settings import PolicyRevision, PolicySettingsError
from roster_policy.configurable import BusinessId, CustomBusinessId, WeeklyPolicy, compile_weekly


@dataclass(frozen=True)
class DutyPolicyImpact:
    duty_date: date
    business: BusinessId | CustomBusinessId
    seat_index: int
    changes: tuple[str, ...]
    details: tuple[tuple[str, str, str], ...] = ()
    display_name: str | None = None
    custom_display: bool = False
    prior_custom_display: bool = False
    multiple: bool = False


@dataclass(frozen=True)
class RosterPolicyImpact:
    identity: str
    version: int
    kind: str
    dates: tuple[date, ...]
    duties: tuple[DutyPolicyImpact, ...]
    conflict: bool = False


def validate_impact_scope(year_start, policy, from_date):
    if isinstance(policy, PolicyCalendar):
        if policy.baseline.year_start != year_start:
            raise PolicySettingsError('Choose a calendar for the selected school year.')
    else:
        PolicyRevision(year_start, 1, policy)
    if type(from_date) is not date or not date(year_start, 9, 1) <= from_date <= date(year_start+1, 8, 31):
        raise PolicySettingsError('Choose a date inside the selected school year.')


def compare_plan_settings(plan, proposed, from_date):
    """Compare the actual compiled posts, never infer new assignee choices."""
    calendar = proposed if isinstance(proposed, PolicyCalendar) else None
    last = date(calendar.baseline.year_start + 1, 8, 31) if calendar else plan.schedule.dates[-1]
    relevant = tuple(day for day in plan.schedule.dates if from_date <= day <= last)
    if not relevant:
        return (), False
    exceptions = replace(plan.exceptions,
        closed_dates=tuple(day for day in plan.exceptions.closed_dates if day in relevant),
        unavailable=tuple(item for item in plan.exceptions.unavailable if item.seat.duty_date in relevant),
        reopened=tuple(key for key in plan.exceptions.reopened if key.duty_date in relevant))
    try:
        if calendar:
            days = compile_effective_dates((calendar,), relevant, exceptions=exceptions)
            targets = tuple(day.schedule for day in days)
            policies = {day.duty_date: day.policy_ref.policy for day in days}
        else:
            # Editing an individual rule retains the roster's frozen school events.
            exceptions, closed = operational_closures(proposed, relevant, plan.operational_events, exceptions)
            targets = (compile_weekly(proposed, plan.schedule.dates[0], exceptions=exceptions, closed_services=closed),)
            policies = dict.fromkeys(relevant, proposed)
    except ValueError:
        # Never drop an existing approved exception to force a comparison.
        return (), True

    def slots(schedules):
        return {seat.key: (seat.context or row, seat.state) for schedule in schedules
                for row in schedule.rows for seat in row.seats if seat.key.duty_date in relevant}
    before, after = slots((plan.schedule,)), slots(targets)
    result = []
    for key in sorted(before.keys() | after.keys(), key=lambda item:item.value):
        proposed = policies[key.duty_date]
        old_policy = plan_policy(plan, key.duty_date)
        old_post = next((post for post in old_policy.businesses if post.business == key.business), None)
        new_post = next((post for post in proposed.businesses if post.business == key.business), None)
        previous, following = before.get(key), after.get(key)
        changes = []
        details = []
        if previous is None or following is None:
            changes.append('staffing')
            details.append(('staffing', '0' if previous is None else '1', '0' if following is None else '1'))
            if old_post is not None and new_post is not None and old_post.archived != new_post.archived:
                changes.append('archived')
                details.append(('archived', str(old_post.archived).lower(), str(new_post.archived).lower()))
        else:
            old, old_state = previous;new, new_state = following
            new_positions = {post.business: position for position, post in enumerate(proposed.display_businesses, 1)}
            old_positions = {post.business: position for position, post in enumerate(old_policy.display_businesses, 1)}
            if old_positions[key.business] != new_positions[key.business]:
                changes.append('display_position')
                details.append(('display_position', str(old_positions[key.business]), str(new_positions[key.business])))
            if old_state != new_state:
                changes.append('availability')
                details.append(('availability', old_state.value, new_state.value))
            if old.room != new.room:
                changes.append('location')
                details.append(('location', old.room or '—', new.room or '—'))
            if old.business_name != new.business_name:
                changes.append('name')
                details.append(('name', old.business_name, new.business_name))
            if old_post.display_name_zh != new_post.display_name_zh:
                changes.append('name_zh')
                details.append(('name_zh', old_post.display_name_zh or '—', new_post.display_name_zh or '—'))
            from .ordinary_fairness import ordinary_duty_weight
            old_weight = ordinary_duty_weight(key.business, policy=old_policy)
            new_weight = ordinary_duty_weight(key.business, policy=proposed)
            if old_weight != new_weight:
                changes.append('workload_weight')
                details.append(('workload_weight', f'{old_weight:g}', f'{new_weight:g}'))
            if old_post.eligibility != new_post.eligibility:
                # The UI renders a named eligibility-change category, never raw person IDs.
                changes.append('eligibility')
            if (old_post.training_required, old_post.training_records) != (new_post.training_required, new_post.training_records):
                changes.append('training')
            if old_post.public_visible != new_post.public_visible:
                changes.append('public_visible')
                details.append(('public_visible', str(old_post.public_visible).lower(),
                                str(new_post.public_visible).lower()))
            weekday = key.duty_date.weekday()
            if (key.business is not BusinessId.ASSIST_IN_CHARGE
                    and (old_policy.allocation_for(key.business, weekday) != proposed.allocation_for(key.business, weekday)
                         or old_policy.requires_manual_assignment(key.business, weekday)
                            != proposed.requires_manual_assignment(key.business, weekday)
                         or old_policy.fixed_candidates(key) != proposed.fixed_candidates(key)
                         or old_policy.ordered_allocation(key) != proposed.ordered_allocation(key))):
                changes.append('allocation')
            if (old.opening,old.service) != (new.opening,new.service):
                changes.append('hours')
                for kind in ('opening', 'service'):
                    first, last = getattr(old, kind), getattr(new, kind)
                    if first != last:
                        details.append((kind, f'{first.start}–{first.end}', f'{last.start}–{last.end}'))
        if key.business is BusinessId.ASSIST_IN_CHARGE:
            def owner(post):
                return next((person for day,seat,person in post.assist_owners
                             if day == key.duty_date.weekday() and seat == key.seat_index), None)
            if owner(old_post) != owner(new_post):
                changes.append('fixed_person')
            old_rotation, new_rotation = old_policy.supervisor_rotation, proposed.supervisor_rotation
            if key.duty_date.weekday() == 4:
                if ((old_rotation.friday_order, old_rotation.friday_priorities) if old_rotation else None) != (
                        (new_rotation.friday_order, new_rotation.friday_priorities) if new_rotation else None):
                    changes.append('rotation')
                    if old_rotation and new_rotation and len(old_rotation.friday_order) != len(new_rotation.friday_order):
                        details.append(('rotation', str(len(old_rotation.friday_order)), str(len(new_rotation.friday_order))))
            elif ((old_rotation.preferred_substitute, old_rotation.fallback_groups) if old_rotation else None) != (
                    (new_rotation.preferred_substitute, new_rotation.fallback_groups) if new_rotation else None):
                changes.append('fallback')
        if changes:
            row = (following or previous)[0]
            result.append(DutyPolicyImpact(
                key.duty_date, key.business, key.seat_index, tuple(changes), tuple(details), row.business_name,
                custom_display=row.custom_display, prior_custom_display=bool(previous and previous[0].custom_display),
                multiple=any(post.capacity > 1 for post in (old_post, new_post) if post is not None)))
    return tuple(result), False


def preview_policy_impact(year_start, policy, from_date, drafts, publications):
    validate_impact_scope(year_start, policy, from_date)
    published = tuple(item for item in publications if item.status == 'published')
    issued_sources = {(item.source.identity,item.source.version) for item in published}
    sources = [(item.schedule_id,item.version,'draft',item.draft) for item in drafts
               if (item.schedule_id,item.version) not in issued_sources]
    sources += [(item.identity.value,item.version,'published',item.plan) for item in published]
    result = []
    for identity,version,kind,plan in sources:
        if (plan.policy_ref.year_start != year_start or not isinstance(plan.policy_ref.policy, WeeklyPolicy)
                or plan.custom is not None):
            continue
        duties, conflict = compare_plan_settings(plan, policy, from_date)
        if duties or conflict:
            result.append(RosterPolicyImpact(identity,version,kind,plan.schedule.dates,duties,conflict))
    return tuple(sorted(result, key=lambda item:(item.dates,item.kind,item.identity)))
