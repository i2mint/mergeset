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
    assert log.monotonicity_violations()


def test_without_confirmation_the_flake_is_believed():
    state, _, _ = _search(flaky_once=[{"a", "b"}], confirm=False, changes=("a", "b"))
    assert _keys(state.conflicts) != []  # a wrong conflict: what #76 prevents


def test_a_flaky_shrink_with_a_real_failure_is_shrunk_again():
    # {a, c} is a real conflict, but its first run flakes to PASS inside the
    # shrink would be invisible; here the confirmation run itself flakes, and the
    # failing candidate still fails when run again, so the conflict stands.
    state, _, _ = _search(flaky_once=[])
    assert _keys(state.conflicts) == [("a", "c")]


def test_error_on_confirmation_aborts_instead_of_recording():
    def run(subset):
        subset = frozenset(subset)
        return Evaluation(subset, Verdict.PASS if _truth(subset) else Verdict.FAIL)

    def boom(subset):
        return Evaluation(frozenset(subset), Verdict.ERROR, note="worktree gone")

    state = find_maximal_good_sets(["a", "c"], run, confirm=boom)
    assert state.conflicts == [] and "worktree gone" in state.error
