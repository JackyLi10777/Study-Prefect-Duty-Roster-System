"""Pure questionnaire eligibility and recurring/dated precedence decisions."""
from dataclasses import dataclass

DAYS = ('MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY')


def ordered_days(value):
    if (not isinstance(value, (list, tuple, set, frozenset))
            or any(type(day) is not str or day not in DAYS for day in value)
            or len(set(value)) != len(value)):
        raise ValueError('Invalid weekday evidence.')
    return tuple(day for day in DAYS if day in value)


@dataclass(frozen=True)
class ApplicationDecision:
    status: str
    effective_days: tuple[str, ...]
    changed_days: tuple[str, ...]


def decide_application(before, desired, *, conflicts):
    """Conflict is whole-answer pending, never an additive partial application."""
    before, desired = ordered_days(before), ordered_days(desired)
    if type(conflicts) is not bool:
        raise ValueError('Conflict evaluation must be explicit.')
    return ApplicationDecision('pending' if conflicts else 'applied',
        before if conflicts else desired,
        () if conflicts else tuple(day for day in DAYS if (day in before) != (day in desired)))


def scheduling_state(*, managed, responded=False, application_status=None, positive=False):
    if not managed:
        return 'unmanaged'
    if not responded:
        return 'awaiting_response'
    if application_status != 'applied':
        return 'application_pending'
    return 'applied' if positive else 'none_available'


def automatic_eligible(state, *, confirmed_recurring=False):
    if state not in {'unmanaged', 'awaiting_response', 'application_pending', 'applied', 'none_available'}:
        raise ValueError('Unknown questionnaire eligibility state.')
    if type(confirmed_recurring) is not bool:
        raise ValueError('Confirmed recurring provenance must be explicit.')
    return state in {'unmanaged', 'applied'} or confirmed_recurring and state in {'awaiting_response', 'application_pending'}


def winning_change(candidates, *, questionnaire_commands):
    """A questionnaire baseline never displaces an approved dated exception.

    Other writers retain their existing sequence semantics. Persistence supplies
    only exact-membership, matching-date facts and verified application commands.
    """
    winner = max(candidates, key=lambda item: item.sequence, default=None)
    if winner is not None and winner.command_id in questionnaire_commands:
        dated = [item for item in candidates if item.start is not None and not getattr(item, 'recurring', False)
                 and item.command_id not in questionnaire_commands]
        winner = max(dated, key=lambda item: item.sequence, default=winner)
    return winner
