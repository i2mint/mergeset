"""Confirming a conflict once before recording it (i2mint/mergeset#76)."""

from mergeset.base import Evaluation, Verdict, set_key
from mergeset.log import EvaluationLog, MemoryLines
from mergeset.solve import find_maximal_good_sets

BAD = [{"a", "c"}]


def _truth(subset):
    return not any(pair <= set(subset) for pair in BAD)


def _oracle(flaky_once=()):
    """A validator that is right, except it fails each set in ``flaky_once`` the
    first time it sees it. Returns the oracle and the list of sets really run."""
    runs, flaked = [], set()

    def run(subset):
        subset = frozenset(subset)
        runs.append(subset)
        if subset in map(frozenset, flaky_once) and subset not in flaked:
            flaked.add(subset)
            return Evaluation(subset, Verdict.FAIL)
        return Evaluation(subset, Verdict.PASS if _truth(subset) else Verdict.FAIL)

    return run, runs


def _search(flaky_once=(), *, confirm=True, changes=("a", "b", "c")):
    run, runs = _oracle(flaky_once)
    log = EvaluationLog(MemoryLines())
    evaluate = log.caching(run)
    state = find_maximal_good_sets(
        changes,
        evaluate,
        confirm=(lambda s: log.record(run(s))) if confirm else None,
    )
    return state, runs, log


def _keys(sets):
    return sorted(set_key(s) for s in sets)


def test_a_real_conflict_costs_one_extra_run_and_is_recorded():
    plain, plain_runs, _ = _search(confirm=False)
    state, runs, _ = _search()
    assert _keys(state.conflicts) == _keys(plain.conflicts) == [("a", "c")]
    assert _keys(state.maximal_good_sets) == _keys(plain.maximal_good_sets)
    assert state.suspected_flakes == []
    assert len(runs) == len(plain_runs) + 1  # one conflict, one confirmation


def test_a_conflict_that_does_not_reproduce_is_not_recorded():
    # Without confirmation, a single flaky failure of {a, b, c} -> conflict {a,c}
    # is real here, so flake a set that is truly good: {a, b}.
    state, _, log = _search(flaky_once=[{"a", "b"}], changes=("a", "b"))
    assert state.conflicts == []
    assert _keys(state.maximal_good_sets) == [("a", "b")]
    assert _keys(state.suspected_flakes).count(("a", "b")) >= 1
    # the log shows the disagreement, which is the flake estimate's input
    assert {e.verdict for e in log.rows if e.subset == {"a", "b"}} == {
        Verdict.PASS,
        Verdict.FAIL,
    }


def test_without_confirmation_the_flake_is_believed():
    state, _, _ = _search(flaky_once=[{"a", "b"}], confirm=False, changes=("a", "b"))
    assert _keys(state.conflicts) != []  # a wrong conflict: what #76 prevents


def test_a_conflict_that_flakes_on_confirmation_but_is_real_is_shrunk_again():
    """{a, c} fails, passes once when confirmed, then fails again: the candidate
    still fails when run again, so the conflict is found again by real runs."""
    seen = {"ac": 0}
    runs = []

    def run(subset):
        subset = frozenset(subset)
        runs.append(subset)
        ok = _truth(subset)
        if subset == {"a", "c"}:
            seen["ac"] += 1
            ok = seen["ac"] == 2  # the confirmation run alone passes
        return Evaluation(subset, Verdict.PASS if ok else Verdict.FAIL)

    log = EvaluationLog(MemoryLines())
    state = find_maximal_good_sets(
        ["a", "b", "c"],
        log.caching(run),
        confirm=lambda s: log.record(run(s)),
    )
    assert _keys(state.conflicts) == [("a", "c")]
    assert _keys(state.suspected_flakes) == [("a", "c")]
    assert _keys(state.maximal_good_sets) == [("a", "b"), ("b", "c")]


def test_a_stale_failure_does_not_condemn_supersets():
    log = EvaluationLog(MemoryLines())
    log.record(Evaluation(frozenset("d"), Verdict.FAIL))
    log.record(Evaluation(frozenset("d"), Verdict.PASS))
    assert log.known(frozenset("de")).verdict is None
    assert log.failing == []


def test_error_on_confirmation_aborts_instead_of_recording():
    def run(subset):
        subset = frozenset(subset)
        return Evaluation(subset, Verdict.PASS if _truth(subset) else Verdict.FAIL)

    def boom(subset):
        return Evaluation(frozenset(subset), Verdict.ERROR, note="worktree gone")

    state = find_maximal_good_sets(["a", "c"], run, confirm=boom)
    assert state.conflicts == [] and "worktree gone" in state.error


# --- the budget bounds confirmation, and the must_include phase confirms (#93) ---


def test_confirmation_stops_once_the_run_budget_is_spent():
    """A probe with a budget of one run used to spend four on confirming."""
    run, runs = _oracle()
    log = EvaluationLog(MemoryLines())
    confirm_runs = []

    def confirm(subset):
        confirm_runs.append(frozenset(subset))
        return log.record(run(subset))

    state = find_maximal_good_sets(
        ("a", "b", "c"), log.caching(run), confirm=confirm, max_evaluations=1
    )
    assert confirm_runs == [], "the budget was spent before any confirmation"
    assert _keys(state.conflicts) == [("a", "c")], "the unconfirmed conflict is still kept"
    # (the shrink that found it is the search's own, not confirmation, and is not cut)
    again = []
    find_maximal_good_sets(
        ("a", "b", "c"),
        log.caching(run),
        confirm=lambda s: (again.append(s), log.record(run(s)))[1],
    )
    assert again, "with budget to spare the same conflict is confirmed"


def test_a_conflict_unconfirmed_for_want_of_budget_is_never_called_a_good_set():
    from mergeset.solve import confirm_conflict

    passes = [Verdict.PASS]
    spent = []

    def run(subset):
        spent.append(subset)
        return Evaluation(subset, passes[0])

    ac, abc = frozenset("ac"), frozenset("abc")
    # the conflict did not reproduce, and the budget is gone before the candidate reruns
    out = confirm_conflict(
        ac,
        abc,
        run=run,
        shrink=None,
        out_of_budget=lambda: len(spent) >= 1,
    )
    assert len(spent) == 1 and out == abc


def test_the_must_include_phase_confirms_its_conflicts():
    from mergeset.tiers import best_set_including

    flaked = set()
    runs = []

    def run(subset):
        subset = frozenset(subset)
        runs.append(subset)
        if subset == frozenset("hab") and subset not in flaked:
            flaked.add(subset)  # one false failure of the first proposal
            return Evaluation(subset, Verdict.FAIL)
        bad = {"h", "a"} <= subset
        return Evaluation(subset, Verdict.FAIL if bad else Verdict.PASS)

    log = EvaluationLog(MemoryLines())
    plain, _, _ = best_set_including("abh", log.caching(run), must_include=["h"])

    flaked.clear()
    log2 = EvaluationLog(MemoryLines())
    best, known, _ = best_set_including(
        "abh",
        log2.caching(run),
        must_include=["h"],
        confirm=lambda s: log2.record(run(s)),
    )
    assert set_key(best) == ("b", "h")
    assert all(set(c) != {"a", "b", "h"} for c in known), "a flake is not a conflict"
    assert plain is not None


def test_the_must_include_phase_stops_confirming_when_its_budget_is_spent():
    from mergeset.tiers import best_set_including

    runs = []

    def run(subset):
        runs.append(frozenset(subset))
        bad = {"h", "a"} <= frozenset(subset)
        return Evaluation(frozenset(subset), Verdict.FAIL if bad else Verdict.PASS)

    confirm_runs = []

    def confirm(subset):
        confirm_runs.append(frozenset(subset))
        return run(subset)

    best_set_including(
        "abh", run, must_include=["h"], confirm=confirm, max_evaluations=1
    )
    assert confirm_runs == []
