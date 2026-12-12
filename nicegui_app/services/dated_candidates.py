"""Bounded page-owned memoization after fresh authorization and input reads."""
from collections import OrderedDict, defaultdict, deque
from concurrent.futures import Future
from threading import Lock
from roster_core.candidate_review import review_candidates
from roster_core.schedule_draft import edit_draft


class CandidateCache:
    def __init__(self):
        self._context = None
        self._values = OrderedDict()
        self._pending = {}
        self._generation = 0
        self._lock = Lock()

    def review(self, source, snapshot, seat, people, leaves, occupied, changes, locks, *, ordinary_history=None):
        # Full immutable inputs, not timestamps/TTL, determine equality. A new
        # database file or Guest revision also invalidates the page generation.
        context = (source, snapshot, tuple(people), tuple(leaves), tuple(occupied),
                   tuple(sorted(changes.items(), key=lambda pair: pair[0].value)), locks, ordinary_history)
        with self._lock:
            if context != self._context:
                self._context = context
                self._values.clear()
                self._pending.clear()
                self._generation += 1
            elif seat in self._values:
                self._values.move_to_end(seat)
                return self._values[seat]
            generation = self._generation
            pending = self._pending.get(seat)
            owner = pending is None
            if owner:
                pending = Future()
                # Like completed entries, tracked in-flight seats are bounded.
                if len(self._pending) < 8:
                    self._pending[seat] = pending
        if not owner:
            return pending.result()  # Never wait while holding the cache lock.
        try:
            result = candidate_review(snapshot, seat, people, leaves, occupied, changes, locks,
                **({"ordinary_history": ordinary_history} if ordinary_history is not None else {}))
        except BaseException as error:
            with self._lock:
                if self._pending.get(seat) is pending:
                    self._pending.pop(seat)
            pending.set_exception(error)
            raise
        with self._lock:
            # Generation also rejects A -> B -> A races; equality alone cannot.
            if generation == self._generation:
                self._values[seat] = result
                while len(self._values) > 8:
                    self._values.popitem(last=False)
                if self._pending.get(seat) is pending:
                    self._pending.pop(seat)
        pending.set_result(result)
        return result


def candidate_review(snapshot, seat, people, leaves, occupied, changes, locks, *, ordinary_history=None):
    args = {"ordinary_history": ordinary_history} if ordinary_history is not None else {}
    preview = edit_draft(snapshot.draft, changes, people=people, leaves=leaves, occupied=occupied, locks=locks, **args) if changes or locks is not None else snapshot.draft
    return review_candidates(preview, seat, people=people, leaves=leaves, occupied=occupied, **args)


def _contested_groups(options):
    """Find groups that cannot receive distinct people under these exact seat choices."""
    assigned = {}  # person id -> seat
    groups = []
    for start in options:
        queue = deque([start])
        parent = {start: None}
        free = None
        while queue and free is None:
            seat = queue.popleft()
            for person in options[seat]:
                other = assigned.get(person)
                if other is None:
                    free = (person, seat)
                    break
                if other not in parent:
                    parent[other] = (person, seat)
                    queue.append(other)
        if free is not None:
            # Move matched people along the path to make room for this seat.
            while free is not None:
                person, seat = free
                assigned[person] = seat
                free = parent[seat]
        else:
            # Every candidate of every reached seat is already matched inside it.
            reached = set(parent)
            for group in groups.copy():
                if reached & group:
                    reached.update(group)
                    groups.remove(group)
            groups.append(reached)
    for group in groups:
        seats = tuple(seat for seat in options if seat in group)
        people = set().union(*(options[seat] for seat in seats))
        if len(seats) > len(people):
            yield seats, len(people)


def vacancy_shortages(snapshot, people, leaves, occupied, changes, locks, *, ordinary_history=None):
    args = {"ordinary_history": ordinary_history} if ordinary_history is not None else {}
    draft = edit_draft(snapshot.draft, changes, people=people, leaves=leaves, occupied=occupied,
                       locks=locks, **args) if changes or locks is not None else snapshot.draft
    by_day = defaultdict(list)
    for cell in draft.cells:
        if cell.state == "vacant" and cell.key not in draft.locks:
            by_day[cell.key.duty_date].append(cell.key)
    result = []
    for day, seats in sorted(by_day.items()):
        if len(seats) < 2:
            continue
        options = {}
        for seat in seats:
            eligible = review_candidates(draft, seat, people=people, leaves=leaves, occupied=occupied, **args).eligible
            if eligible:  # An individually unfillable seat is a different issue.
                options[seat] = tuple(person.id for person in eligible)
        for group, count in _contested_groups(options):
            result.append((day, group, count))
    return tuple(result)


def cached_candidate_review(source, snapshot, seat, people, leaves, occupied, changes, locks, cache, *, ordinary_history=None):
    if cache is None:
        return candidate_review(snapshot, seat, people, leaves, occupied, changes, locks,
            **({"ordinary_history": ordinary_history} if ordinary_history is not None else {}))
    if not isinstance(cache, CandidateCache):
        raise ValueError("Use a page-owned candidate cache.")
    return cache.review(source, snapshot, seat, people, leaves, occupied, changes, locks, ordinary_history=ordinary_history)
