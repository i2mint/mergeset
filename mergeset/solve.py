"""The search: from expensive yes/no evaluations to maximal good sets.

Vocabulary (standard in the MUS/MSS literature):

- a **conflict** is a minimal *bad* set (an MUS): remove any member and it stops
  being bad;
- a **maximal good set** is a good set that cannot be grown (an MSS);
- by Reiter's hitting-set duality, the complement of a maximal good set is
  exactly a minimal hitting set of the conflicts.

So the loop is: propose the complement of the cheapest minimal hitting set of
the conflicts known so far; evaluate it; if it fails, shrink the failure to a
new conflict (QuickXplain) and propose again; if it passes, it is a maximal good
set — record it and ask for the next-cheapest hitting set.

Nothing here knows about git. The only thing it needs is ``evaluate(subset) ->
Evaluation``, which is why the whole package is testable without a repository.
"""

from __future__ import annotations

import heapq
import itertools
import time
from dataclasses import dataclass, field
from typing import (
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from mergeset.base import ChangeId, ChangeSet, Evaluation, Verdict, set_key
from mergeset.stacks import Dependencies, close_down, close_up, largest_closed_subset

Evaluate = Callable[[ChangeSet], Evaluation]


# --------------------------------------------------------------------------
# Conflict extraction
# --------------------------------------------------------------------------


def quickxplain(
    evaluate: Evaluate,
    candidates: Sequence[ChangeId],
    *,
    background: ChangeSet = frozenset(),
) -> ChangeSet:
    """Shrink a known-bad set to one minimal conflict, in O(k log n) evaluations.

    Junker's QuickXplain: recursive halving that costs ``O(k log(n/k))``
    evaluations for a conflict of size ``k`` among ``n`` candidates, rather than
    the ``O(n)`` of naive one-at-a-time removal.

    Args:
        evaluate: The (cached) oracle.
        candidates: Members that may be part of the conflict.
        background: Members always present and assumed not, on their own, bad.

    Returns:
        A minimal subset ``C`` of ``candidates`` with ``background | C`` bad.

    >>> bad_pairs = [{'a', 'c'}]
    >>> def ev(s):
    ...     ok = not any(p <= set(s) for p in bad_pairs)
    ...     return Evaluation(s, Verdict.PASS if ok else Verdict.FAIL)
    >>> sorted(quickxplain(ev, ['a', 'b', 'c', 'd']))
    ['a', 'c']
    """
    candidates = list(candidates)
    if not candidates:
        return frozenset()

    def bad(subset: ChangeSet) -> bool:
        return evaluate(frozenset(subset)).verdict is Verdict.FAIL

    def _qx(bg: ChangeSet, delta: bool, cands: List[ChangeId]) -> ChangeSet:
        if delta and bad(bg):
            return frozenset()
        if len(cands) == 1:
            return frozenset(cands)
        mid = len(cands) // 2
        left, right = cands[:mid], cands[mid:]
        d1 = _qx(bg | frozenset(left), bool(left), right)
        d2 = _qx(bg | d1, bool(d1), left)
        return d1 | d2

    return _qx(frozenset(background), False, candidates)


def shrink_linear(
    evaluate: Evaluate,
    candidates: Sequence[ChangeId],
    *,
    background: ChangeSet = frozenset(),
) -> ChangeSet:
    """One-at-a-time conflict shrinking: ``n`` evaluations, dead simple.

    Kept because it is the obviously-correct reference that
    :func:`quickxplain` is checked against, and because for very small ``n`` it
    is not actually slower.
    """
    current = list(candidates)
    for member in list(candidates):
        trial = frozenset(background) | (frozenset(current) - {member})
        if evaluate(trial).verdict is Verdict.FAIL:
            current.remove(member)
    return frozenset(current)


def halve_first(
    evaluate: Evaluate,
    candidates: Sequence[ChangeId],
    *,
    background: ChangeSet = frozenset(),
    key: Optional[Callable[[ChangeId], object]] = None,
) -> ChangeSet:
    """Shrink a known-bad set by halving; QuickXplain only for a failure across the halves.

    Bisection as a merge queue does it (generalized binary splitting, Hwang 1972): run
    one half; if it fails, keep halving inside it; if it passes, run the other half
    and keep halving there. One bad change among ``n`` is found in about
    ``log2(n)`` to ``2·log2(n)`` runs, where QuickXplain spends about
    ``2·log2(n) + 1``. When both halves pass, the failure needs members of both (an
    interaction), and :func:`quickxplain` finds it, as it would have (i2mint/mergeset#74).

    ``key`` orders the candidates before they are split (see :func:`ordered`).

    Measured against :func:`quickxplain` inside the search, with the log answering
    repeated sets, the two cost the same runs for single culprits (QuickXplain is
    recursive halving too) and halving costs a little more for interactions; it is
    kept as the strategy a merge queue names, so the two can be compared on one log.

    >>> bad = {'c'}
    >>> runs = []
    >>> def ev(s):
    ...     runs.append(set_key(s))
    ...     return Evaluation(s, Verdict.FAIL if bad & set(s) else Verdict.PASS)
    >>> sorted(halve_first(ev, 'abcdefgh')), len(runs)
    (['c'], 4)
    >>> bad_pair = [{'a', 'h'}]
    >>> def ev2(s):
    ...     return Evaluation(s, Verdict.FAIL if any(p <= set(s) for p in bad_pair) else Verdict.PASS)
    >>> sorted(halve_first(ev2, 'abcdefgh'))
    ['a', 'h']
    """
    cands = sorted(candidates, key=key) if key is not None else list(candidates)
    background = frozenset(background)

    def bad(subset) -> bool:
        return evaluate(background | frozenset(subset)).verdict is Verdict.FAIL

    while len(cands) > 1:
        mid = len(cands) // 2
        left, right = cands[:mid], cands[mid:]
        if bad(left):
            cands = left
        elif bad(right):
            cands = right
        else:
            return quickxplain(evaluate, cands, background=background)
    return frozenset(cands)


def ordered(
    shrink: Callable[..., ChangeSet], key: Callable[[ChangeId], object]
) -> Callable[..., ChangeSet]:
    """``shrink`` with its candidates sorted by ``key`` first: the order seam.

    Every shrink here splits its candidates in the order given, so the order decides
    which changes share a half. Riskiest first (:func:`mergeset.history.order_by_risk`)
    keeps the likely culprits together, and the half that holds them is usually the
    one that fails: measured on random worlds, about a third fewer runs when the
    risks are informative, whichever shrink is used (i2mint/mergeset#75).

    >>> runs = []
    >>> def ev(s):
    ...     runs.append(set_key(s))
    ...     return Evaluation(s, Verdict.FAIL if 'p' in s else Verdict.PASS)
    >>> sorted(ordered(quickxplain, key=lambda c: (c != 'p', c))(ev, 'abcdefghijklmnop'))
    ['p']
    >>> 'p' in runs[0]  # the first half tried holds the risky change
    True
    """

    def shrink_ordered(evaluate, candidates, *, background=frozenset()):
        return shrink(evaluate, sorted(candidates, key=key), background=background)

    shrink_ordered.__name__ = getattr(shrink, "__name__", "shrink")
    return shrink_ordered


#: The conflict-shrinking strategies, by the name a CLI or a config gives them.
SHRINKS = {
    "quickxplain": quickxplain,
    "halve": halve_first,
    "linear": shrink_linear,
}


# --------------------------------------------------------------------------
# Hitting sets (Reiter's HS-tree, best-first by weight)
# --------------------------------------------------------------------------


def minimal_hitting_sets(
    conflicts: Sequence[ChangeSet],
    *,
    weight: Optional[Callable[[ChangeId], float]] = None,
    limit: Optional[int] = None,
) -> Iterator[ChangeSet]:
    """Yield minimal hitting sets of ``conflicts``, cheapest total weight first.

    A hitting set touches every conflict; its complement is therefore a set with
    no known conflict inside it. Enumerating hitting sets cheapest-first means
    the solver proposes dropping the *least valuable* changes first.

    >>> hs = minimal_hitting_sets([frozenset({'a', 'b'}), frozenset({'b', 'c'})])
    >>> [sorted(h) for h in itertools.islice(hs, 3)]
    [['b'], ['a', 'c']]
    """
    conflicts = [frozenset(c) for c in conflicts if c]
    if not conflicts:
        yield frozenset()
        return
    weight = weight or (lambda _: 1.0)
    seen: Set[ChangeSet] = set()
    found: List[ChangeSet] = []
    heap: List[Tuple[float, int, ChangeSet]] = []
    counter = itertools.count()
    heapq.heappush(heap, (0.0, next(counter), frozenset()))
    n_yielded = 0
    while heap:
        cost, _, node = heapq.heappop(heap)
        unhit = next((c for c in conflicts if not (c & node)), None)
        if unhit is None:
            if any(prior <= node for prior in found):
                continue  # not minimal
            found.append(node)
            n_yielded += 1
            yield node
            if limit is not None and n_yielded >= limit:
                return
            continue
        for member in sorted(unhit):
            child = node | {member}
            if child in seen:
                continue
            seen.add(child)
            heapq.heappush(heap, (cost + weight(member), next(counter), child))


# --------------------------------------------------------------------------
# The main loop
# --------------------------------------------------------------------------


@dataclass
class SearchState:
    """Everything the search accumulated. Derived entirely from the log."""

    conflicts: List[ChangeSet] = field(default_factory=list)
    maximal_good_sets: List[ChangeSet] = field(default_factory=list)
    evaluations: int = 0
    #: Of ``evaluations``, how many ran a narrowed check (only the failing
    #: tests, #72) rather than the full validation.
    narrowed_evaluations: int = 0
    elapsed: float = 0.0
    exhausted: bool = False  # search space fully covered (not budget-truncated)
    stopped_because: str = ""
    #: Set when an evaluation could not be performed at all. The results below
    #: are not wrong so much as unfinished, and must not be presented as an
    #: answer: "we could not run the experiment" is not "the experiment failed".
    error: str = ""
    #: Failing sets that did not fail when run again (``confirm``): the
    #: evidence of a flake, which a conflict recorded on a single failure would
    #: have hidden. Each is also in the log as a pass after a fail.
    suspected_flakes: List[ChangeSet] = field(default_factory=list)

    def add_conflict(self, conflict: ChangeSet) -> None:
        """Add ``conflict``, keeping the list free of non-minimal members."""
        if not conflict or any(c <= conflict for c in self.conflicts):
            return
        self.conflicts = [c for c in self.conflicts if not conflict < c]
        self.conflicts.append(conflict)


def find_maximal_good_sets(
    changes: Iterable[ChangeId],
    evaluate: Evaluate,
    *,
    known_conflicts: Iterable[ChangeSet] = (),
    depends_on: Optional[Dependencies] = None,
    weight: Optional[Callable[[ChangeId], float]] = None,
    max_evaluations: Optional[int] = None,
    max_seconds: Optional[float] = None,
    max_sets: Optional[int] = None,
    shrink: Callable[..., ChangeSet] = quickxplain,
    suspects: Optional[Callable[[Evaluation, ChangeSet], ChangeSet]] = None,
    narrow: Optional[Callable[[Evaluation, ChangeSet], Optional[Evaluate]]] = None,
    confirm: Optional[Evaluate] = None,
    on_event: Optional[Callable[[str, dict], None]] = None,
) -> SearchState:
    """Enumerate maximal good subsets of ``changes``, cheapest-dropped first.

    Args:
        changes: The change ids in play.
        evaluate: The (cached, log-backed) oracle.
        known_conflicts: Conflicts already known for free — e.g. textual
            ``git merge-tree`` conflicts and singletons whose own CI is red.
            These cost zero evaluations and prune enormously.
        depends_on: ``child -> parent`` for stacked changes. When given, only
            downward-closed sets are ever proposed (a change is never evaluated
            without the changes it is built on) and dropping a change implicitly
            drops everything stacked on it. See :mod:`mergeset.stacks`.
        weight: ``id -> cost of dropping it``. Higher means "keep me".
        max_evaluations, max_seconds, max_sets: Budgets. Whichever trips first
            stops the search; partial results are always returned.
        shrink: Conflict-minimization strategy (:func:`quickxplain` by default).
        suspects: ``(failed evaluation, the set) -> the changes it implicates``.
            Lets the search shrink within the implicated changes instead of
            halving the whole set. A wrong hint costs one wasted check and then
            falls back; see :mod:`mergeset.attribution`.
        narrow: ``(failed evaluation, the set) -> a cheaper oracle, or None``.
            The cheaper oracle checks only what reproduces that failure (the
            failing tests); the failure is shrunk with it, and the conflict it
            finds is recorded only once ``evaluate`` confirms it is a minimal
            conflict (it fails, and every set one change smaller passes). The
            narrowed check is used only if it fails on the set and passes on
            the base; otherwise, or if the confirmation fails, the failure is
            shrunk with ``evaluate`` (i2mint/mergeset#72). Sets of two changes
            or fewer are never narrowed: there is nothing to save.
        confirm: An oracle that really runs the set (never answered from the
            log), used to confirm each minimal conflict once before it is
            recorded (i2mint/mergeset#76). Only a FAIL can be a flake under
            monotone validation, and only a conflict decides anything, so one
            extra run per conflict does what retrying every failure does at a
            fraction of the cost. A conflict that passes the second time is
            *not* recorded: it goes to ``SearchState.suspected_flakes``, and the
            failing set it came from is run again, so the supersets are
            searched afresh (if that passes too, it is a good set; if it fails
            again the failure was real and is shrunk with fresh runs). ``None``
            (the default here) records a conflict on its first failure.
        on_event: ``(event_name, payload)`` progress callback.

    Returns:
        A :class:`SearchState`. ``exhausted`` says whether the answer is
        complete or merely the best found within budget.

    >>> bad = [{'a', 'c'}]
    >>> def ev(s):
    ...     ok = not any(p <= set(s) for p in bad)
    ...     return Evaluation(s, Verdict.PASS if ok else Verdict.FAIL)
    >>> state = find_maximal_good_sets(['a', 'b', 'c'], ev)
    >>> [set_key(s) for s in state.maximal_good_sets]
    [('a', 'b'), ('b', 'c')]
    >>> [set_key(c) for c in state.conflicts]
    [('a', 'c')]
    """
    all_changes = frozenset(changes)
    parents = {
        child: parent
        for child, parent in (depends_on or {}).items()
        if child in all_changes and parent in all_changes
    }
    state = SearchState()
    for c in known_conflicts:
        state.add_conflict(frozenset(c))
    started = time.time()
    emit = on_event or (lambda name, payload: None)

    def run_budget_spent() -> Optional[str]:
        if max_evaluations is not None and state.evaluations >= max_evaluations:
            return f"max_evaluations ({max_evaluations}) reached"
        if max_seconds is not None and time.time() - started >= max_seconds:
            return f"max_seconds ({max_seconds}) reached"
        return None

    def budget_exceeded() -> Optional[str]:
        if (spent := run_budget_spent()) is not None:
            return spent
        if max_sets is not None and len(state.maximal_good_sets) >= max_sets:
            return f"max_sets ({max_sets}) reached"
        return None

    def counted_evaluate(subset: ChangeSet, oracle: Evaluate = evaluate) -> Evaluation:
        # Shrinking proposes arbitrary subsets, and an arbitrary subset of a
        # stack is a fiction: merging a tip brings its ancestors whether or not
        # they were named. Evaluating the closure means the log records what was
        # actually merged, and it collapses sets that differ only in labels onto
        # one cache entry -- two of eleven evaluations in one real run were
        # duplicates for exactly this reason.
        if parents:
            subset = close_down(subset, parents)
        result = oracle(subset)
        if not result.cached:
            state.evaluations += 1  # only real runs cost anything
            if oracle is not evaluate and oracle is not confirm:
                state.narrowed_evaluations += 1
        emit(
            "evaluated",
            {
                "subset": set_key(subset),
                "verdict": result.verdict.value,
                # A cache hit costs nothing, and a caller watching the stream
                # otherwise sees the same set "evaluated" repeatedly as the
                # shrink walks over it.
                "cached": result.cached,
            },
        )
        if result.verdict is Verdict.ERROR:
            # ERROR carries no information about the changes at all, and a run
            # that keeps going past one reports confident nonsense: every
            # untestable set looks bad (or, inside a shrink, not bad, which
            # records a wrong conflict), and "0 of 15 mergeable, complete" is
            # the result. Stop, wherever in the search it happened.
            why = result.note or "an evaluation could not be performed"
            raise _Aborted(subset, why)
        return result

    def explain(oracle: Evaluate, candidate: ChangeSet, hint) -> ChangeSet:
        """A minimal conflict inside the failing ``candidate``, looked for in ``hint`` first."""
        conflict = shrink(oracle, sorted(hint or candidate))
        if hint and conflict and not _is_bad(oracle, conflict):
            # The hint was wrong; fall back to the whole candidate.
            conflict = shrink(oracle, sorted(candidate))
        return conflict

    def is_minimal_conflict(conflict: ChangeSet) -> bool:
        """The full check fails on ``conflict`` and passes on every set one change smaller.

        One full run per change in the conflict (fewer when the log already
        holds them): the price of believing a conflict a cheaper check found.
        A set whose closure puts the dropped change back is not smaller.
        """
        if not _is_bad(counted_evaluate, conflict):
            return False
        for change in conflict:
            smaller = conflict - {change}
            if parents and close_down(smaller, parents) == conflict:
                continue
            if _is_bad(counted_evaluate, smaller):
                return False
        return True

    def _explain_narrowed(narrowed: Evaluate, candidate: ChangeSet, hint):
        """The conflict a narrowed check finds, once the full check confirms it; else ``None``.

        The narrowed check is used only when it reproduces the failure on
        ``candidate`` and passes on the base: a check that cannot tell the
        failing set from the base would steer the shrink anywhere. What it
        finds must then be a *minimal* conflict for the full check -- failing
        is not enough, since a narrowed false PASS makes the shrink keep
        innocent changes. A conflict that fails but is not minimal is shrunk
        again with the full check, inside that (small) set.
        """

        def check(subset: ChangeSet) -> Evaluation:
            return counted_evaluate(subset, narrowed)

        if not _is_bad(check, candidate) or _is_bad(check, frozenset()):
            emit("narrowing_unreproduced", {"candidate": set_key(candidate)})
            return None
        found = explain(check, candidate, hint)
        if found and is_minimal_conflict(found):
            emit("narrowed", {"subset": set_key(found)})
            return found
        emit(
            "narrowing_unconfirmed",
            {"subset": set_key(found), "candidate": set_key(candidate)},
        )
        if found and _is_bad(counted_evaluate, found):
            return shrink(counted_evaluate, sorted(found))
        return None

    def record_good(candidate: ChangeSet) -> None:
        """``candidate`` passed: grow it within what is known, and keep it."""
        grown = _grow_within_known(candidate, all_changes, state, parents)
        try:
            grown_passes = (
                grown != candidate and counted_evaluate(grown).verdict is Verdict.PASS
            )
        except _Aborted:
            # `candidate` itself passed: keep it in the partial answer.
            state.maximal_good_sets.append(candidate)
            emit("maximal_good_set", {"subset": set_key(candidate)})
            raise
        if grown_passes:
            candidate = grown
            tried.add(grown)
        state.maximal_good_sets.append(candidate)
        emit("maximal_good_set", {"subset": set_key(candidate)})

    def confirmed(conflict: ChangeSet, candidate: ChangeSet) -> Optional[ChangeSet]:
        """:func:`confirm_conflict` with this search's counted runs and budget."""
        if confirm is None:
            return conflict
        return confirm_conflict(
            conflict,
            candidate,
            run=lambda subset: counted_evaluate(subset, confirm),
            shrink=shrink,
            out_of_budget=lambda: run_budget_spent() is not None,
            on_flake=lambda flaky: (
                state.suspected_flakes.append(flaky),
                emit(
                    "flake", {"subset": set_key(flaky), "candidate": set_key(candidate)}
                ),
            ),
        )

    # Complements of minimal hitting sets are the only candidates worth trying.
    # The conflict list grows as we go, so the enumeration is restarted each
    # time it changes; `tried` keeps the restarts from re-proposing old ideas.
    tried: Set[ChangeSet] = set()
    while True:
        reason = budget_exceeded()
        if reason:
            state.stopped_because = reason
            break
        candidate = _next_candidate(all_changes, state, tried, weight, parents)
        if candidate is None:
            state.exhausted = True
            state.stopped_because = "search space exhausted"
            break
        tried.add(candidate)
        try:
            result = counted_evaluate(candidate)
            if result.verdict is Verdict.PASS:
                record_good(candidate)
            elif result.verdict is Verdict.FAIL:
                hint = _suspects(result, candidate)
                if not hint and suspects is not None:
                    hint = suspects(result, candidate) or frozenset()
                conflict = None
                narrowed = (
                    narrow(result, candidate)
                    if narrow is not None and len(candidate) > 2
                    else None
                )
                if narrowed is not None:
                    conflict = _explain_narrowed(narrowed, candidate, hint)
                if conflict is None:
                    conflict = explain(counted_evaluate, candidate, hint)
                conflict = confirmed(conflict, candidate)
                if conflict is None:  # it did not reproduce: the candidate is good
                    record_good(candidate)
                    continue
                state.add_conflict(conflict)
                emit("conflict", {"subset": set_key(conflict)})
        except _Aborted as stop:
            state.error = stop.why
            state.stopped_because = f"aborted: {stop.why}"
            emit("aborted", {"subset": set_key(stop.subset), "error": stop.why})
            break

    state.elapsed = time.time() - started
    state.maximal_good_sets = _keep_maximal(state.maximal_good_sets)
    return state


def confirm_conflict(
    conflict: ChangeSet,
    candidate: ChangeSet,
    *,
    run: Evaluate,
    shrink: Callable[..., ChangeSet],
    out_of_budget: Callable[[], bool] = lambda: False,
    on_flake: Callable[[ChangeSet], object] = lambda conflict: None,
) -> Optional[ChangeSet]:
    """``conflict`` if it fails again when run for real, else what to record.

    ``run`` is a real, counted run (never answered from a log). A conflict that does not
    reproduce is a suspected flake (``on_flake``). The failing ``candidate`` it was shrunk
    from is then run again: when that passes it is a good set (returns ``None``); when it
    fails the failure is taken as real, and is shrunk afresh with real runs only (that
    shrink is not confirmed again: a second flake inside it is not caught).

    Confirmation stops when ``out_of_budget()`` says the run budget is spent (a probe
    with ``max_runs=1`` once spent four runs on confirming; mergeset#93): what is not yet
    confirmed stays recorded rather than being dropped or called good unrun. Before the
    first run that is the ``conflict``; once its flake is suspected and the ``candidate``
    cannot be re-run, ``None`` would call an unrun set good, so the ``candidate`` itself
    (it failed once, and is a conflict, if not a minimal one) is returned.

    >>> passes = lambda s: Evaluation(s, Verdict.PASS)  # neither run reproduces a failure
    >>> run = passes
    >>> confirm_conflict(frozenset('a'), frozenset('ab'), run=run, shrink=None) is None
    True
    """
    if not conflict or out_of_budget():
        return conflict
    if run(conflict).verdict is Verdict.FAIL:
        return conflict
    on_flake(conflict)
    if out_of_budget():
        return candidate
    if run(candidate).verdict is Verdict.PASS:
        return None
    if out_of_budget():
        return candidate
    return shrink(run, sorted(candidate))


class _Aborted(Exception):
    """An evaluation could not be performed (ADR 0017); ends the search."""

    def __init__(self, subset: ChangeSet, why: str):
        super().__init__(why)
        self.subset, self.why = subset, why


def _is_bad(evaluate: Evaluate, subset: ChangeSet) -> bool:
    return evaluate(subset).verdict is Verdict.FAIL


def _suspects(result: Evaluation, candidate: ChangeSet) -> Optional[ChangeSet]:
    """Narrow the shrink to the changes the failure actually implicates.

    The oracle returns more than a bit: a textual merge failure names the
    conflicting files, and a test failure names failing tests and files. When a
    merge outcome already names the changes it choked on, start there.
    """
    if result.merge is not None and not result.merge.ok and result.merge.order:
        implicated = frozenset(result.merge.order) & candidate
        if implicated and implicated != candidate:
            return implicated
    return None


def _next_candidate(
    all_changes: ChangeSet,
    state: SearchState,
    tried: Set[ChangeSet],
    weight: Optional[Callable[[ChangeId], float]],
    parents: Dependencies,
) -> Optional[ChangeSet]:
    """The cheapest not-yet-tried complement of a minimal hitting set.

    With stacked changes the complement is additionally narrowed to its largest
    downward-closed subset: dropping a change means dropping everything built on
    it, whether the hitting set said so or not.
    """
    for hitting_set in minimal_hitting_sets(state.conflicts, weight=weight):
        candidate = all_changes - hitting_set
        if parents:
            candidate = largest_closed_subset(candidate, parents)
        if candidate in tried:
            continue
        if any(candidate <= good for good in state.maximal_good_sets):
            continue
        return candidate
    return None


def _grow_within_known(
    candidate: ChangeSet,
    all_changes: ChangeSet,
    state: SearchState,
    parents: Dependencies,
) -> ChangeSet:
    """Add back anything no *known* conflict forbids, before calling it maximal.

    Costs no evaluations of its own: it only consults conflicts already found.
    Without it, upward-closing a hitting set over a stack can drop a change that
    nothing actually objected to, and the "maximal" set would be a set short.
    """
    grown = set(candidate)
    for extra in sorted(all_changes - candidate):
        trial = (
            set(grown)
            | {extra}
            | set(a for a in _ancestors_within(extra, parents, all_changes))
        )
        if any(conflict <= trial for conflict in state.conflicts):
            continue
        grown = trial
    return frozenset(grown)


def _ancestors_within(
    change: ChangeId, parents: Dependencies, universe: ChangeSet
) -> ChangeSet:
    seen: Set[ChangeId] = set()
    current = parents.get(change)
    while current is not None and current in universe and current not in seen:
        seen.add(current)
        current = parents.get(current)
    return frozenset(seen)


def _keep_maximal(sets: Sequence[ChangeSet]) -> List[ChangeSet]:
    """Drop any set contained in another; keep a stable, readable order."""
    unique = {frozenset(s) for s in sets}
    maximal = [s for s in unique if not any(s < other for other in unique)]
    return sorted(maximal, key=lambda s: (-len(s), set_key(s)))


def independent_components(
    changes: Iterable[ChangeId],
    files_of: Callable[[ChangeId], Iterable[str]],
) -> List[ChangeSet]:
    """Split changes into groups that cannot possibly interact via files.

    Two changes touching disjoint file sets cannot conflict textually, and (as a
    working assumption worth stating out loud) rarely conflict semantically.
    Connected components of the file-overlap graph are therefore independent
    subproblems: solve each separately and combine the answers freely, which
    turns one ``2**n`` search into several much smaller ones.

    >>> files = {'a': ['x.py'], 'b': ['x.py'], 'c': ['y.py']}
    >>> [set_key(g) for g in independent_components(files, files.get)]
    [('a', 'b'), ('c',)]
    """
    changes = list(changes)
    file_sets: Dict[ChangeId, Set[str]] = {c: set(files_of(c) or ()) for c in changes}
    parent: Dict[ChangeId, ChangeId] = {c: c for c in changes}

    def find(x: ChangeId) -> ChangeId:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: ChangeId, y: ChangeId) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    by_file: Dict[str, List[ChangeId]] = {}
    for change, files in file_sets.items():
        for f in files:
            by_file.setdefault(f, []).append(change)
    for sharers in by_file.values():
        for other in sharers[1:]:
            union(sharers[0], other)

    groups: Dict[ChangeId, Set[ChangeId]] = {}
    for change in changes:
        groups.setdefault(find(change), set()).add(change)
    return sorted(
        (frozenset(g) for g in groups.values()), key=lambda s: (-len(s), set_key(s))
    )


def combine_components(
    per_component: Sequence[Sequence[ChangeSet]],
) -> List[ChangeSet]:
    """Cartesian-combine per-component maximal sets into global ones.

    >>> [set_key(s) for s in combine_components([[frozenset('a')], [frozenset('c')]])]
    [('a', 'c')]
    """
    combined = [frozenset()]
    for sets in per_component:
        combined = [acc | s for acc in combined for s in sets]
    return _keep_maximal(combined)
