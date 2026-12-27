"""Repairs may reuse an approval only for the exact assignments reviewed."""
from dataclasses import replace
from datetime import date

import pytest

from roster_core.assignment_exception import AssignmentException
from roster_core.cp_draft import CpPolicyRevision, generate_cp_draft
from roster_core.models import Prefect
from roster_core.occupancy_exception import OccupancyException, fact_for
from roster_core.repair import repair_draft
from roster_core.schedule_draft import encode_draft, validate_draft
from roster_policy import PrefectRole, SchoolDay
from roster_policy.configurable import default_cp_policy


@pytest.mark.parametrize("kind", ["leave", "same_day"])
def test_repair_reconciles_evidence_for_each_proposed_assignment(kind):
    day = date(2026, 9, 12)
    policy = default_cp_policy(f1_room="501", f2_room="502", f3_room="503")
    people = tuple(Prefect(id=f"fixture-{n}", name="測" + "甲乙丙丁戊己庚辛"[n], form="F.4", class_name="A",
                           role=PrefectRole.STUDY_PREFECT, available_days=frozenset(SchoolDay), history_weight=0)
                   for n in range(8))
    draft = generate_cp_draft(CpPolicyRevision(2026, 1, policy), start=day, end=day,
                              selected_dates=(day,), rooms_confirmed=True, people=people)
    first, target = [c for c in draft.cells if c.state == "assigned"][:2]
    roster = "ROSTER-" + "a" * 32
    if kind == "leave":
        grant = AssignmentException(fact_for(draft, roster, target), ("leave",), "approve-leave", 1)
        draft = replace(draft, leaves=((target.prefect_id, day),), assignment_exceptions=(grant,))
    else:
        target = replace(target, prefect_id=first.prefect_id, prefect_name=first.prefect_name)
        grant = OccupancyException(fact_for(draft, roster, first), fact_for(draft, roster, target), "approve-pair", 1)
        draft = replace(draft, cells=tuple(target if c.key == target.key else c for c in draft.cells),
                        occupancy_exceptions=(grant,))
    validate_draft(draft)
    before = encode_draft(draft)
    fixed = repair_draft(draft, editable_keys=()).proposals[0].draft
    assert fixed.assignment_exceptions + fixed.occupancy_exceptions == (grant,)
    result = repair_draft(draft, editable_keys=(target.key,))
    assert result.minimum_changes == 1 and result.proposals
    for proposal in result.proposals:
        validate_draft(proposal.draft)
        assert [change.key for change in proposal.changes] == [target.key]
        assert not proposal.draft.assignment_exceptions and not proposal.draft.occupancy_exceptions
    if kind == "leave":
        restored = repair_draft(draft, editable_keys=(target.key,), leaves=()).proposals[0]
        assert not restored.changes and restored.draft.assignment_exceptions == (grant,)
    assert encode_draft(draft) == before


def test_default_generation_and_repair_exclude_only_the_corrected_assignment():
    from roster_core.dated_draft import edit_draft, generate_draft
    from roster_core.ordinary_allocation import OrdinaryHistory
    from roster_core.policy_settings import PolicyRevision
    from roster_policy.configurable import BusinessId, default_weekly_policy

    policy = default_weekly_policy()
    policy = replace(policy, businesses=tuple(
        replace(post, open_weekdays=(0, 4)) if post.business is BusinessId.STUDY_ROOM
        else replace(post, enabled=False) for post in policy.businesses))
    people = tuple(Prefect(id=identity, name=name, form="F.4", class_name="A",
                           role=PrefectRole.STUDY_PREFECT, available_days=frozenset(SchoolDay), history_weight=0)
                   for identity, name in (("A", "測一"), ("B", "測二")))
    reference = PolicyRevision(2026, 1, policy)
    monday = date(2026, 11, 2)
    original = generate_draft(reference, monday, people)
    first, last = (cell for cell in original.cells if cell.state == "assigned")
    assert (first.prefect_id, last.prefect_id) == ("A", "B")
    vacant = edit_draft(original, {last.key: None}, locks=(first.key,))

    def fill(history):
        generated = generate_draft(reference, monday, people, locked_cells=(first,), ordinary_history=history)
        result = repair_draft(vacant, editable_keys=(last.key,), ordinary_history=history)
        proposal = result.proposals[0]
        assert [change.key for change in proposal.changes] == [last.key]
        person = proposal.changes[0].after.prefect_id
        assert [c.prefect_id for c in generated.cells if c.state == "assigned"] == ["A", person]
        return person

    assert fill(OrdinaryHistory((), current_nonservice=(("B", first.key.value),))) == "B"
    assert fill(OrdinaryHistory((), current_nonservice=(("A", first.key.value),))) == "A"
    assert fill(OrdinaryHistory(())) == "B"
