"""Fail-first: predict the failing checks from history, probe them first; and halving.

Three mechanisms, each tested here:

- :class:`mergeset.history.FailureHistory` reads which tests, files and stages failed,
  per change and per file, and predicts the ones likeliest to fail;
- a validator's ``rerun`` runs only those (:func:`mergeset.validation.rerun_validation`),
  and :class:`mergeset.probe.Probing` runs it before each set's full validation;
- :func:`mergeset.solve.halve_first` bisects a failing set, as a merge queue does.
"""

import os
from datetime import datetime, timedelta, timezone

import pytest

from mergeset.analysis import analyze
from mergeset.base import (
    Evaluation,
    Stage,
    StageRun,
    ValidationOutcome,
    Verdict,
)
from mergeset.history import FailFirst, FailureHistory, order_by_risk
from mergeset.log import EvaluationLog, MemoryLines
from mergeset.probe import Probing
from mergeset.solve import find_maximal_good_sets, halve_first, ordered, quickxplain
from mergeset.sources import branch_changes
from mergeset.validation import (
    ValidationStage,
    command_validation,
    fingerprint_of,
    flake_tolerant,
    pytest_validation,
    rerun_validation,
    staged_validation,
)
from conftest import py_command

NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)


def _fail(subset, *, tests=(), files=(), days_ago=0, heads=None, stages=()):
    return Evaluation(
        frozenset(subset),
        Verdict.FAIL,
        stage=Stage.VALIDATE,
        validation=ValidationOutcome(
            False, failing_tests=list(tests), failing_files=list(files), stages=stages
        ),
        at=(NOW - timedelta(days=days_ago)).isoformat(),
        heads=heads or {},
    )


def _pass(subset, *, days_ago=0, heads=None):
    return Evaluation(
        frozenset(subset),
        Verdict.PASS,
        stage=Stage.VALIDATE,
        validation=ValidationOutcome(True),
        at=(NOW - timedelta(days=days_ago)).isoformat(),
        heads=heads or {},
    )


# --------------------------------------------------------------------------
# History: per change, per file, per test, per stage
# --------------------------------------------------------------------------


def test_a_failure_that_held_a_judged_change_ranks_first():
    history = FailureHistory.from_rows(
        [
            _fail({"x"}, files=["t/old.test.ts"]),
            _fail({"a", "b"}, files=["t/mine.test.ts"]),
        ]
    )
    predicted = history.predict(changes={"a"}, now=NOW)
    assert predicted.files == ("t/mine.test.ts", "t/old.test.ts")


def test_recent_failures_outrank_old_ones():
    history = FailureHistory.from_rows(
        [
            _fail({"x"}, files=["t/old.test.ts"], days_ago=60),
            _fail({"y"}, files=["t/new.test.ts"], days_ago=1),
        ]
    )
    assert history.predict(now=NOW).files[0] == "t/new.test.ts"


def test_a_test_whose_name_matches_a_changed_file_is_promoted():
    history = FailureHistory.from_rows(
        [
            _fail({"x"}, files=["test/guide_coverage.test.ts"], days_ago=1),
            _fail({"y"}, files=["test/other.test.ts"]),
        ]
    )
    predicted = history.predict(files=["src/guide_coverage.ts"], now=NOW)
    assert predicted.files[0] == "test/guide_coverage.test.ts"


def test_the_tests_a_change_brings_are_probed_with_no_history():
    predicted = FailureHistory().predict(
        files=["src/a.py", "tests/test_a.py", "README.md"], now=NOW
    )
    assert predicted.files == ("tests/test_a.py",)


def test_a_test_id_is_preferred_to_its_file():
    history = FailureHistory.from_rows(
        [_fail({"a"}, tests=["tests/test_a.py::test_x"], files=["tests/test_a.py"])]
    )
    predicted = history.predict(changes={"a"}, now=NOW)
    assert predicted.tests == ("tests/test_a.py::test_x",)
    assert predicted.files == ()  # the file is covered by its failing test


def test_at_most_max_tests_are_predicted():
    rows = [_fail({"a"}, files=[f"t/{i}.test.ts" for i in range(30)])]
    history = FailureHistory.from_rows(rows, settings=FailFirst(max_tests=4))
    assert len(history.predict(now=NOW).files) == 4


def test_staged_failures_are_kept_per_stage():
    row = _fail(
        {"a"},
        tests=["test: t.py::x", "build: <build failed>"],
        stages=[StageRun("setup", 3.0, 0), StageRun("test", 9.0, 1, failing_files=("t.py",))],
    )
    history = FailureHistory.from_rows([row])
    predicted = history.predict(changes={"a"}, now=NOW)
    assert predicted.by_stage["test"]["tests"] == ("t.py::x",)
    assert history.stage_failures == {"test": 1}


def test_a_cheap_stage_that_failed_joins_the_probe_and_a_slow_one_does_not():
    rows = [
        _fail({"a"}, tests=["lint: <lint failed>"], stages=[StageRun("lint", 20.0, 1)]),
        _fail({"b"}, tests=["build: <build failed>"], stages=[StageRun("build", 900.0, 1)]),
        # what each stage costs when it runs to the end (the base passes them)
        Evaluation(
            frozenset(),
            Verdict.PASS,
            stage=Stage.VALIDATE,
            validation=ValidationOutcome(
                True, stages=[StageRun("lint", 20.0, 0), StageRun("build", 900.0, 0)]
            ),
        ),
    ]
    history = FailureHistory.from_rows(rows)
    assert history.predict(now=NOW).stages == ("lint",)
    assert FailureHistory.from_rows(rows, settings=FailFirst(max_stage_seconds=0)).predict(
        now=NOW
    ).stages == ()


def test_change_risk_blames_a_change_that_failed_alone_and_forgives_a_new_head():
    rows = [
        _fail({"bad"}, heads={"bad": "h1"}, days_ago=1),
        _pass({"good"}, heads={"good": "g1"}, days_ago=1),
        _fail({"bad", "good"}, heads={"bad": "h1", "good": "g1"}, days_ago=1),
    ]
    history = FailureHistory.from_rows(rows)
    bad = history.change_risk("bad", head="h1", now=NOW)
    good = history.change_risk("good", head="g1", now=NOW)
    fixed = history.change_risk("bad", head="h2", now=NOW)
    unseen = history.change_risk("new", now=NOW)
    assert bad > fixed > good
    assert unseen == pytest.approx(history.base_rate())
    assert order_by_risk(["good", "bad", "new"], lambda c: history.change_risk(c, now=NOW))[0] == "bad"


def test_merge_failures_and_errors_are_no_test_history():
    rows = [
        Evaluation(frozenset({"a"}), Verdict.FAIL, stage=Stage.MERGE),
        Evaluation(frozenset({"a"}), Verdict.ERROR),
    ]
    history = FailureHistory.from_rows(rows)
    assert not history.failures and history.judged == 0


# --------------------------------------------------------------------------
# rerun: running only some of a validator's checks
# --------------------------------------------------------------------------


def test_a_command_reruns_through_its_narrow_template(tmp_path):
    out = tmp_path / "args.txt"
    record = py_command(
        tmp_path,
        "record",
        f"import sys\nopen(r'{out}', 'w').write(' '.join(sys.argv[1:]))\n",
    )
    full = command_validation("false", narrow=record + " {files}")
    some = rerun_validation(full, files={"": ["a.test.ts"], "x": ["b.test.ts"]})
    assert some is not None and fingerprint_of(some) != fingerprint_of(full)
    assert some(str(tmp_path)).ok
    assert out.read_text() == "a.test.ts b.test.ts"


def test_a_command_without_a_template_cannot_rerun():
    assert rerun_validation(command_validation("true"), files=["a.test.ts"]) is None


def test_pytest_reruns_tests_and_files():
    some = rerun_validation(pytest_validation(), tests=["t.py::x"], files=["u.py"])
    assert some is not None and fingerprint_of(some).startswith("pytest-rerun:")
    assert rerun_validation(pytest_validation()) is None


def test_a_staged_rerun_runs_what_the_full_check_runs_before_the_tests(tmp_path):
    log = tmp_path / "ran.txt"

    def step(name):
        return py_command(
            tmp_path, name, f"import sys\nopen(r'{log}', 'a').write('{name} ' + ' '.join(sys.argv[1:]) + '\\n')\n"
        )

    full = staged_validation(
        [
            ValidationStage("setup", step("setup"), fingerprint=lambda w: "lock"),
            ValidationStage("build", step("build")),
            ValidationStage("test", step("test"), narrow=step("test") + " {files}"),
            ValidationStage("lint", step("lint"), required=False),
        ]
    )
    some = rerun_validation(full, files={"test": ["a.test.ts"]})
    assert some(str(tmp_path)).ok
    # The build the tests need runs, as in the full check; the lint after them does not.
    assert log.read_text().splitlines() == ["setup ", "build ", "test a.test.ts"]
    assert some.narrowed_stages == ("test",)
    assert rerun_validation(full, files={"other": ["a.test.ts"]}) is None
    log.write_text("")
    rerun_validation(full, files={"test": ["a.test.ts"]}, stages=["lint"])(str(tmp_path))
    assert log.read_text().splitlines()[-1] == "lint "


def test_retries_carry_over_to_the_rerun():
    some = rerun_validation(
        flake_tolerant(pytest_validation(), retries=1), tests=["t.py::x"]
    )
    assert some is not None and "retried" in fingerprint_of(some)


# --------------------------------------------------------------------------
# Halving
# --------------------------------------------------------------------------


def _counting(bad_sets, runs):
    def evaluate(subset):
        runs.append(frozenset(subset))
        failed = any(b <= frozenset(subset) for b in bad_sets)
        return Evaluation(frozenset(subset), Verdict.FAIL if failed else Verdict.PASS)

    return evaluate


def test_halving_finds_a_single_culprit_in_at_most_two_runs_a_level():
    for culprit in "abcdefghijklmnop":
        halved = []
        assert halve_first(_counting([{culprit}], halved), "abcdefghijklmnop") == {culprit}
        assert len(set(halved)) <= 8


def test_halving_hands_an_interaction_across_the_halves_to_quickxplain():
    runs = []
    assert halve_first(_counting([{"a", "h"}], runs), "abcdefgh") == {"a", "h"}


def test_risk_order_puts_the_likely_culprit_in_the_first_half():
    plain, first = [], []
    halve_first(_counting([{"p"}], plain), "abcdefghijklmnop")
    risky = ordered(halve_first, key=lambda c: (c != "p", c))
    risky(_counting([{"p"}], first), "abcdefghijklmnop")
    assert len(first) < len(plain)


def test_the_search_with_halving_finds_every_culprit_and_the_good_rest():
    bad = [{"c"}, {"k"}, {"o"}]
    state = find_maximal_good_sets(
        "abcdefghijklmnop", _counting(bad, []), shrink=halve_first
    )
    assert sorted(map(sorted, state.conflicts)) == [["c"], ["k"], ["o"]]
    assert state.maximal_good_sets == [frozenset("abdefghijlmnp")]


# --------------------------------------------------------------------------
# The probe
# --------------------------------------------------------------------------


def _probing(full_bad, probe_bad, *, base_fails_probe=False, history=None, names=True):
    calls = {"full": [], "probe": []}

    def full(subset):
        calls["full"].append(frozenset(subset))
        failed = any(b <= subset for b in full_bad)
        return Evaluation(frozenset(subset), Verdict.FAIL if failed else Verdict.PASS, stage=Stage.VALIDATE)

    def probe_oracle(check):
        def evaluate(subset):
            calls["probe"].append(frozenset(subset))
            failed = any(b <= subset for b in probe_bad) or (base_fails_probe and not subset)
            outcome = ValidationOutcome(
                not failed, failing_files=["t/c.test.ts"] if failed and names else []
            )
            return Evaluation(
                frozenset(subset),
                Verdict.FAIL if failed else Verdict.PASS,
                stage=Stage.VALIDATE,
                validation=outcome,
            )

        return evaluate

    history = history or FailureHistory.from_rows(
        [_fail({"c"}, files=["t/c.test.ts"])]
    )
    probing = Probing(
        full,
        probe_log=EvaluationLog(MemoryLines()),
        validate=command_validation("false", narrow="run {files}"),
        history=history,
        oracle_for=probe_oracle,
        files_of=lambda subset: set(),
    )
    return probing, calls


def test_a_set_that_fails_the_probe_fails_without_a_full_run():
    probing, calls = _probing([{"c"}], [{"c"}])
    result = probing(frozenset("abc"))
    assert result.verdict is Verdict.FAIL and "fail-first probe" in result.note
    assert calls["full"] == [] and calls["probe"] == [frozenset("abc"), frozenset()]
    assert probing.caught == {frozenset("abc")}
    # The base's answer to that probe is kept: the next failing set costs one run.
    probing(frozenset("cd"))
    assert calls["probe"][-1] == frozenset("cd") and len(calls["probe"]) == 3
    # A superset of a set the probe failed is answered from the probes' log.
    assert probing(frozenset("abcd")).cached and len(calls["probe"]) == 3


def test_a_probe_fail_naming_no_predicted_check_is_inconclusive():
    """A runner that fails for want of the file ("no test files found") names nothing."""
    probing, calls = _probing([], [{"c"}], names=False)
    assert probing(frozenset("abc")).verdict is Verdict.PASS
    assert calls["full"] == [frozenset("abc")] and probing.inconclusive == 1


def test_a_set_that_passes_the_probe_gets_the_full_check():
    probing, calls = _probing([{"d"}], [{"c"}])
    assert probing(frozenset("ad")).verdict is Verdict.FAIL
    assert calls["full"] == [frozenset("ad")] and probing.missed == 1


def test_a_test_the_base_fails_too_is_set_aside():
    probing, calls = _probing([{"c"}], [{"c"}], base_fails_probe=True)
    assert probing(frozenset("abc")).verdict is Verdict.FAIL
    assert calls["full"] == [frozenset("abc")] and probing.set_aside == {"t/c.test.ts"}
    probing(frozenset("bc"))
    assert calls["full"][-1] == frozenset("bc") and len(calls["probe"]) == 2


def test_the_base_is_always_judged_in_full():
    probing, calls = _probing([], [])
    probing(frozenset())
    assert calls["full"] == [frozenset()] and calls["probe"] == []


def test_no_prediction_means_no_probe():
    probing, calls = _probing([{"c"}], [{"c"}], history=FailureHistory())
    probing(frozenset("abc"))
    assert calls["probe"] == [] and calls["full"] == [frozenset("abc")]


def test_a_path_missing_from_the_merged_tree_is_not_probed():
    probing, calls = _probing([], [{"c"}])
    probing.present = lambda subset: (lambda path: path != "t/c.test.ts")
    probing(frozenset("abc"))
    assert calls["probe"] == [] and calls["full"] == [frozenset("abc")]


# --------------------------------------------------------------------------
# End to end, on a real repository
# --------------------------------------------------------------------------

_CHECK = r"""
import os, sys
tests = sys.argv[1:]
with open(os.environ["RUNS_LOG"], "a") as f:
    f.write((" ".join(tests) or "FULL") + "\n")
failed = []
for t in tests or ["t.py::test_ok", "t.py::test_bd"]:
    if t == "t.py::test_bd":
        b = "changed by b" in open("other.txt").read()
        if b and os.path.exists("new-d.txt"):
            failed.append(t)
for t in failed:
    print("FAILED " + t)
sys.exit(1 if failed else 0)
"""


def _with_test_file(repo):
    """Put ``t.py`` on main: the probe runs only paths the merged tree has."""
    from conftest import run

    if not os.path.exists(os.path.join(repo, "t.py")):
        with open(os.path.join(repo, "t.py"), "w") as f:
            f.write("# the tests _CHECK pretends to run\n")
        run(repo, "add", "t.py")
        run(repo, "commit", "-qm", "tests")


def _e2e(repo, tmp_path, monkeypatch, **options):
    _with_test_file(repo)
    runs = tmp_path / f"runs-{'-'.join(sorted(options)) or 'plain'}.txt"
    monkeypatch.setenv("RUNS_LOG", str(runs))
    check = py_command(tmp_path, "check", _CHECK)
    validate = command_validation(check, narrow=check + " {tests}")
    changes = list(branch_changes(repo, ["feat-a", "feat-b", "feat-d"], base="main"))
    analysis = analyze(
        repo,
        changes,
        base="main",
        validate=validate,
        log=EvaluationLog(MemoryLines()),
        decompose=False,
        **options,
    )
    return analysis, [line for line in runs.read_text().splitlines() if line]


def test_fail_first_finds_the_conflict_with_fewer_full_runs(repo, tmp_path, monkeypatch):
    history = FailureHistory.from_rows(
        [_fail({"feat-d"}, tests=["t.py::test_bd"], days_ago=1)]
    )
    plain, plain_runs = _e2e(repo, tmp_path, monkeypatch)
    probed, probed_runs = _e2e(
        repo, tmp_path, monkeypatch, fail_first=True, history=history, shrink="halve"
    )
    assert [set(c) for c in probed.conflicts] == [set(c) for c in plain.conflicts] == [
        {"feat-b", "feat-d"}
    ]
    assert {tuple(sorted(s)) for s in probed.maximal_sets} == {
        tuple(sorted(s)) for s in plain.maximal_sets
    }
    # Failing sets cost a full run only to confirm the conflict; the rest failed in
    # the probe (here every run costs the same, so only the failing full runs drop).
    def full_fails(analysis):
        return sum(e.verdict is Verdict.FAIL for e in analysis.log.rows)

    assert full_fails(probed) < full_fails(plain)
    assert probed_runs.count("FULL") <= plain_runs.count("FULL")
    # The probes' FAILs live in their own log, never in the full check's.
    assert all("fail-first probe" not in e.note for e in probed.log.rows)
    assert any("fail-first probe" in e.note for e in probed.probe_log.rows)
    assert "t.py::test_bd" in probed_runs
    assert probed.probing.caught
    assert any(n.startswith("Fail-first:") for n in probed.notes)


def test_fail_first_with_a_validator_that_cannot_rerun_says_so(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_LOG", str(tmp_path / "r.txt"))
    check = py_command(tmp_path, "check", _CHECK)
    changes = list(branch_changes(repo, ["feat-a", "feat-b"], base="main"))
    analysis = analyze(
        repo,
        changes,
        base="main",
        validate=command_validation(check),
        log=EvaluationLog(MemoryLines()),
        fail_first=True,
    )
    assert any("cannot run some of its checks alone" in n for n in analysis.notes)


def test_risk_from_history_runs_the_risky_change_alone_first(repo, tmp_path, monkeypatch):
    rows = [_fail({"feat-d"}, tests=["t.py::test_bd"])] * 3
    analysis, runs = _e2e(
        repo,
        tmp_path,
        monkeypatch,
        risk="history",
        history=FailureHistory.from_rows(rows),
    )
    assert any("alone first" in n for n in analysis.notes)


def test_bad_option_names_are_refused(repo):
    changes = list(branch_changes(repo, ["feat-a"], base="main"))
    with pytest.raises(ValueError, match="shrink is one of"):
        analyze(repo, changes, base="main", shrink="bisect")
    with pytest.raises(ValueError, match="risk is a callable"):
        analyze(repo, changes, base="main", risk="ci")


def test_a_change_that_deletes_a_predicted_test_is_not_excluded(repo, tmp_path, monkeypatch):
    """The review's repro: probing a deleted test fails for want of the file."""
    from conftest import run

    _with_test_file(repo)
    run(repo, "checkout", "-q", "-b", "del-t", "main")
    run(repo, "rm", "-q", "t.py")
    run(repo, "commit", "-qm", "drop the old tests")
    run(repo, "checkout", "-q", "main")
    history = FailureHistory.from_rows([_fail({"x"}, tests=["t.py::test_bd"], days_ago=1)])
    monkeypatch.setenv("RUNS_LOG", str(tmp_path / "runs.txt"))
    # A runner given a file that is not there fails and names no failing test.
    check = py_command(
        tmp_path,
        "check",
        "import os, sys\n"
        "sys.exit(any(not os.path.exists(a.split('::')[0]) for a in sys.argv[1:]))\n",
    )
    analysis = analyze(
        repo,
        list(branch_changes(repo, ["feat-a", "del-t"], base="main")),
        base="main",
        validate=command_validation(check, narrow=check + " {tests}"),
        log=EvaluationLog(MemoryLines()),
        fail_first=True,
        history=history,
    )
    assert analysis.conflicts == []
    assert {tuple(sorted(s)) for s in analysis.maximal_sets} == {("del-t", "feat-a")}


def test_fail_first_is_off_with_a_resolver(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_LOG", str(tmp_path / "r.txt"))
    _with_test_file(repo)
    check = py_command(tmp_path, "check", _CHECK)
    analysis = analyze(
        repo,
        list(branch_changes(repo, ["feat-a", "feat-b"], base="main")),
        base="main",
        validate=command_validation(check, narrow=check + " {tests}"),
        log=EvaluationLog(MemoryLines()),
        fail_first=True,
        resolver=lambda *a, **k: None,
    )
    assert analysis.probing is None
    assert any("fail_first is off when a resolver" in n for n in analysis.notes)


def test_a_failure_the_full_check_finds_is_probed_from_then_on():
    """A test that never failed before fails in a full run: the next sets probe it."""
    probing, calls = _probing([{"c"}], [{"c"}], history=FailureHistory())

    def full(subset):
        calls["full"].append(frozenset(subset))
        failed = "c" in subset
        return Evaluation(
            frozenset(subset),
            Verdict.FAIL if failed else Verdict.PASS,
            stage=Stage.VALIDATE,
            validation=ValidationOutcome(
                not failed, failing_files=["t/c.test.ts"] if failed else []
            ),
        )

    probing.full = full
    assert probing(frozenset("abc")).verdict is Verdict.FAIL
    assert calls["probe"] == [] and calls["full"] == [frozenset("abc")]
    # The next set is probed for t/c.test.ts and fails there, without a full run.
    assert probing(frozenset("bc")).verdict is Verdict.FAIL
    assert calls["full"] == [frozenset("abc")] and frozenset("bc") in probing.caught
    assert any("found during the search" in n for n in probing.notes())


def test_a_stage_is_cheap_by_its_completed_runs_not_its_failures():
    """A gate that stops at its first failure is short when it fails, long when it passes.

    Probing it whole cost a full gate on every set that passes, and on the base.
    """

    def row(subset, seconds, code):
        return Evaluation(
            frozenset(subset),
            Verdict.FAIL if code else Verdict.PASS,
            stage=Stage.VALIDATE,
            validation=ValidationOutcome(
                not code,
                failing_tests=["gate: <gate failed>"] if code else [],
                stages=[StageRun("setup", 30.0, 0), StageRun("gate", seconds, code)],
            ),
        )

    rows = [row("a", 480.0, 1), row("b", 470.0, 1), row("c", 500.0, 1), row("", 4800.0, 0)]
    history = FailureHistory.from_rows(rows)
    assert history.stage_seconds["gate"] == [4800.0]
    assert history.cheap_failing_stages() == ()
    assert "gate" not in history.predict(changes="a").stages
    # A stage that is short when it passes still joins the probe.
    lint = FailureHistory.from_rows([row("a", 20.0, 1), row("", 25.0, 0)])
    assert lint.cheap_failing_stages() == ("gate",)
    # Never seen to complete: its cost is unknown, so it is not probed whole.
    assert FailureHistory.from_rows([row("a", 20.0, 1)]).cheap_failing_stages() == ()


def test_a_retried_rerun_still_says_what_it_narrowed():
    """The probe reads it: a narrowed stage that fails is not a whole stage failing."""
    staged = staged_validation(
        [ValidationStage("build", "true"), ValidationStage("test", "true", narrow="t {files}")]
    )
    some = rerun_validation(flake_tolerant(staged, retries=1), files=["a.test.ts"])
    assert some.narrowed_stages == ("test",) and some.whole_stages == ("build",)
    assert not some.runs_everything
