# Ordinary allocation and reversible non-service corrections

Head can opt into a saved ordinary-service allocation strategy in the existing
school-year policy editor or custom weekly form. The setting is versioned with
the policy, effective-date rules, profiles and templates. Without a local setting, the usual ranking order applies.
CP rules remain independent.

## What the settings mean

- Compare workload, assignment count, lower/higher form and time since the last
  known assignment in the chosen order. Only one form direction can be selected.
- Open an ordinary service's **分配方式** to choose a comparison order, fixed
  members, ordered rotation, or manual selection for the whole service or a weekday. A weekday choice takes
  precedence over the service choice and ordinary default. History windows and
  caps remain shared. An effective-date policy can make the choice temporary.
- On manual duties Head sees **Select a prefect** in the draft. Generation
  leaves them open and repair retains their current state. Head can choose an
  eligible person using the existing editor and lock the selection before
  regeneration. The existing publication check still requires all open duties
  to be filled. Changing the setting affects published rosters only through
  the existing explicit revision process.
- Fixed members are configured per duty position. Unspecified positions use
  ordinary allocation. Fixed candidates must satisfy the same date, leave,
  qualification and workload constraints. An unfilled fixed duty shows
  **Review fixed duty**, and Head can choose another eligible prefect. Year
  copies and portable settings omit named bindings. Profile import keeps the
  target year's local fixed choices, backup lists and rotation groups.
- Fixed assignments can have an ordered backup list shared by the fixed
  positions in this service or weekday scope. Generation gives available
  primary members priority and evaluates backups against the same eligibility,
  leave, occupancy and workload rules. Duties without a usable backup stay
  open for Head. Repairs and candidate review preserve the backup order.
- Ordered rotation follows the saved member sequence. It resumes after the
  latest relevant published assignment in the selected history window, then
  follows earlier positions in the same draft. A weekday scope uses only that
  weekday. Ineligible or unavailable members are skipped. If the group cannot
  fill the duty, Head sees **Review rotation** and can select an eligible
  replacement. Existing workload limits still apply.
- An optional same-service experience criterion gives priority to people with
  more published assignments to the same stable service before the duty date
  within the selected history window. When replacing someone, earlier days
  of this same published roster count once. Draft choices, other services,
  later duties and recorded non-service do not count as experience.
  It measures documented arrangements. Training, availability and caps still apply.
- “同崗師徒支援優先” (mentoring support) is optional. Use it for services
  with several people working in the same place. It favours a partner for a
  prefect explicitly marked as needing support, based on an earlier published
  assignment to that service within the selected history window. It also
  works in reverse when the experienced prefect was assigned first. Each
  matching partner balances one support need on the same date at the same
  service and location. Unknown history, a different room or an empty post
  offers no advantage. Corrections, eligibility, training and limits apply.
  A new member is not automatically flagged. This preference neither reserves
  a place nor certifies a mentor.
- Use the school year or a rolling number of calendar weeks, including the duty
  week. A rolling window can cross the school-year boundary.
- Ranking uses published assignments before the target duty date and the current
  draft's allocations. Only historical workload points receive the existing
  history multiplier. The final name/identity tie-break remains deterministic.
- Optional weekly and period caps count the complete selected window, including
  already-published future assignments and the proposed draft. Supervisor duties
  contribute to those counts, but these caps do not replace fixed/rotating
  Supervisor rules. They constrain ordinary candidates and final arrangements.
  When planning or amending an earlier week, also check overlapping limits on
  the person's other published ordinary duties. Each rolling limit keeps the
  number of weeks and maximum set for that duty. A later week can limit a new
  assignment without increasing earlier experience or workload scores.
  For example, if next week's published roster limits a prefect to one duty
  over two weeks, reopening a seat this week still respects that limit. This
  applies to default, fixed, manual and ordered assignments. Withdrawing the
  later duty or recording non-service frees that capacity.
  The search for people to fill gaps uses the remaining capacity after
  published and locked duties. A partial week does not limit the whole week.
- Missing dated history is not evidence that somebody has never served. Undated
  legacy balances are not invented as dated assignments. Longest-wait ranking
  does not give an unknown last-assignment date automatic first priority.

Generation, candidate review, manual editing, repair, publication and subsequent
changes use the same captured dated facts. A changed published roster is excluded
before its replacement is counted. Changes spanning several rosters are checked
against their final set, avoiding false conflicts against an intermediate version.
Repair still prioritises retaining unaffected assignments; the bounded search
does not claim a globally optimal solution.

For ordinary duties the first feasible choice in the established order gives
a fallback. A complete first pass needs no backtracking. When seats remain
open, the solver tries to fill more seats, even if one day has no eligible
member. It skips impossible totals using an upper bound on capacity from
non-consecutive days and applicable caps. Fixed selections already placed
in the fallback are protected in a partial improvement. If the search
budget runs out or no improvement is found, the fallback remains available
for review. Supervisor fallback and CP rules are separate.

A/B comparisons retain one raw input snapshot but apply each proposal's own
policy. The people table shows separate existing A/B counts and points when a
new strategy is used, with the Monday summary window explicitly stated. Daily
scheduling uses each duty date's actual policy rather than that summary date.

## Head's non-service correction

The owner's 10 December decision is to count published arrangements, with a Head
correction when a prefect did not actually serve. Positive completion confirmation
and completion-based ranking are deferred; a past date or missing exception is
never treated as proof of completion.

From a published ordinary roster, **未當值更正** opens a same-page editor. Head
selects the duty/person, optionally records a reason, and records non-service.
That assignment is excluded from fairness counts and workload points. A Head
can withdraw the correction even after a replacement or roster withdrawal.
The duty counts again only if the assignment still applies. Each action has
its own optional reason and leaves the issued roster, download and publication
version unchanged. Corrections remain in the append-only command history.

The default order and partial repairs use the same correction as a custom
ranking. For example, a locked Monday duty marked as not served still appears
on the roster. It adds no workload when assigning Friday. Withdrawing the
correction restores its weight if the same person still holds that duty.

Corrections bind publication + dated duty + person. An unrelated roster version
does not erase a correction, and a replacement person never inherits it. Active
corrections to earlier assignments remain available for withdrawal after the
person changes or the publication is withdrawn. Current Head scope, exact viewed
publication/correction versions and the original command replay are checked by
the existing transaction owner. The UI exposes names and dated duties rather
than identifiers, retains captured retry outcomes and returns focus on closing.

Period fairness trends, Supervisor rotation history for new drafts, and the
Head's A/B comparison apply the same non-service correction. Withdrawal restores
the contribution. When Head reopens a seat on the same published roster, the live candidate
order, rotation, duty count, workload and caps also omit the corrected person
and seat. This prevents a missed Monday duty from consuming the only weekly
place on Friday. Same-day conflicts, leave and seat qualifications still apply.
A subsequent revision freezes that calculation without changing earlier versions.

When a roster is withdrawn and rebuilt, seats return to the draft's approved
closures. Reopening a seat in a published version affects that version and
its revisions. Head reviews the closures again before republishing.

In comparisons and rebuilds, a missed duty still belongs to the same roster,
person and dated seat. Both comparison columns exclude that duty from counts
and points. Scheduled minutes continue to show the full timetable.
Coverage, scheduled hours and the published roster still
describe the issued arrangements. The period report puts the distinction
beside the totals and offers the calculation details on demand.
