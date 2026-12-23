"""Confirming each minimal conflict once, tier by tier (i2mint/mergeset#92).

``analyze(confirm_conflicts=True)`` (#76) did this for the screen only. The deeper
tiers' searches are where a false conflict costs most, so they confirm too: a real run
of the tier's chain, recorded in that tier's log.
"""

import os

from mergeset.base import Change, Evaluation, ValidationOutcome, Verdict
from mergeset.log import EvaluationLog, MemoryLines
from mergeset.tiers import Tier, _confirming_run, analyze_tiered
from mergeset.validation import merge_only_validation

F = frozenset


def _stages(*verdicts_by_tier):
    """``(logs, oracles, ran, runs)`` for tiers whose oracle answers ``verdicts_by_tier``
    (one callable ``subset -> Verdict`` per tier), recording what really ran."""
    logs = [EvaluationLog(MemoryLines()) for _ in verdicts_by_tier]
    runs = [[] for _ in verdicts_by_tier]
    ran = {f"t{i}": set() for i in range(len(logs))}
    oracles = []
    for i, truth in enumerate(verdicts_by_tier):

        def oracle(subset, i=i, truth=truth):
            ran[f"t{i}"].add(F(subset))
            runs[i].append(F(subset))
            return Evaluation(F(subset), truth(F(subset)))

        oracles.append(oracle)
    return logs, oracles, ran, runs


def test_a_failure_this_run_saw_is_run_again_at_the_tier_that_failed_it():
    (screen, deep), oracles, ran, runs = _stages(
        lambda s: Verdict.PASS, lambda s: Verdict.FAIL
    )
    ab = F("ab")
    # the chain just ran it: the screen passed, the deep tier failed
    screen.record(oracles[0](ab))
    deep.record(oracles[1](ab))
    confirm = _confirming_run([(screen, oracles[0]), (deep, oracles[1])], ran)
    result = confirm(ab)
    assert result.verdict is Verdict.FAIL and not result.cached
    assert runs == [[ab], [ab, ab]], "only the failing tier is run again"
    assert [e.verdict for e in deep.rows] == [Verdict.FAIL, Verdict.FAIL]


def test_a_failure_that_does_not_reproduce_replaces_its_row_in_the_log():
    outcomes = iter([Verdict.FAIL, Verdict.PASS])
    (log,), oracles, ran, _ = _stages(lambda s: next(outcomes))
    ab = F("ab")
    log.record(oracles[0](ab))  # the flake
    result = _confirming_run([(log, oracles[0])], ran)(ab)
    assert result.verdict is Verdict.PASS
    assert log.exact(ab).verdict is Verdict.PASS
    assert log.failing == [], "the contradicted failure no longer speaks"


def test_an_old_failure_seen_once_on_a_guess_is_run_again():
    """The run that made it never needed it, so it never confirmed it."""
    (log,), oracles, ran, runs = _stages(lambda s: Verdict.PASS)
    log.record(Evaluation(F("ab"), Verdict.FAIL, guessed=True))
    log = EvaluationLog(MemoryLines([row.to_jdict() for row in log.rows]))
    assert log.known(F("abc")).verdict is None, "it speaks for its own set only"
    assert _confirming_run([(log, oracles[0])], ran)(F("ab")).verdict is Verdict.PASS
    assert runs == [[F("ab")]] and log.failing == []


def test_an_old_failure_is_not_run_again():
    """A rerun over an old log stays free: the run that made the row confirmed it."""
    (log,), oracles, ran, runs = _stages(lambda s: Verdict.FAIL)
    ab = F("ab")
    log.record(Evaluation(ab, Verdict.FAIL))  # from an earlier run: not in `ran`
    result = _confirming_run([(log, oracles[0])], ran)(ab)
    assert result.verdict is Verdict.FAIL and result.cached
    assert runs == [[]]


def test_a_cheaper_tiers_failure_is_confirmed_there_and_spends_no_deep_run():
    (screen, deep), oracles, ran, runs = _stages(
        lambda s: Verdict.FAIL, lambda s: Verdict.PASS
    )
    ab = F("ab")
    screen.record(oracles[0](ab))
    confirm = _confirming_run([(screen, oracles[0]), (deep, oracles[1])], ran)
    result = confirm(ab)
    assert result.verdict is Verdict.FAIL
    assert result.cached, "nothing of the deep tier's budget was spent"
    assert runs[1] == []


def _changes(names):
    return [Change(id=n, head=n, base="main") for n in names]


def _flaky_deep():
    """A deep validator that fails the first time it sees ``feat-d`` merged, only."""
    seen = {"calls": 0}

    def deep(worktree):
        if os.path.exists(os.path.join(worktree, "new-d.txt")):
            seen["calls"] += 1
            if seen["calls"] == 1:
                return ValidationOutcome(ok=False, failing_tests=["deep: flake"])
        return ValidationOutcome(ok=True)

    return deep, seen


def _tiered(repo, **kw):
    deep, seen = _flaky_deep()
    result = analyze_tiered(
        repo,
        _changes(["feat-b", "feat-d"]),
        base="main",
        tiers=[Tier("screen", merge_only_validation()), Tier("deep", deep)],
        pairwise_preoracle=False,
        use_ci_status=False,
        **kw,
    )
    return result, seen


def test_a_deep_tier_flake_is_not_recorded_as_a_conflict(repo):
    result, _ = _tiered(repo)
    assert result.depth_reached == "deep"
    assert result.maximal_sets == [F({"feat-b", "feat-d"})]
    assert not result.analysis.conflicts
    flakes = [f for s in result.analysis.searches for f in s.suspected_flakes]
    assert flakes, "the flake is kept as evidence"


def test_the_flag_turns_the_deep_confirmation_off(repo):
    result, _ = _tiered(repo, confirm_conflicts=False)
    assert result.analysis.conflicts, "unconfirmed, the flake is believed"
    assert F({"feat-b", "feat-d"}) not in result.maximal_sets


def test_show_log_and_stats_do_not_count_a_conflict_a_later_run_contradicted(tmp_path):
    from mergeset.base import Stage
    from mergeset.cli import show_log

    path = str(tmp_path / "log.jsonl")
    log = EvaluationLog(path)
    for verdict, ids in [
        (Verdict.FAIL, "ab"),  # the flake
        (Verdict.PASS, "ab"),  # the confirming run contradicts it
        (Verdict.FAIL, "cd"),  # a real conflict
    ]:
        log.record(Evaluation(F(ids), verdict, stage=Stage.VALIDATE, duration=1.0))
    out = show_log(log_path=path)
    conflicts = out.split("Minimal failing sets (conflicts):")[1].strip().splitlines()
    assert [c.strip() for c in conflicts] == ["c, d"]
    assert "conflicts by size: size 2: 1;" in show_log(log_path=path, stats=True)
