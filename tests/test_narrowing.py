"""Narrowing a failure to the check that reproduces it (i2mint/mergeset#72).

Once a set fails, the culprit search can run only the failing tests (or the
stages up to the failing one) on each subset it tries. Three things must hold,
and each has a test here:

- the conflict found that way is confirmed with the full check before it is
  believed, and a narrowed check that is wrong (a test that fails only when run
  alone) falls back to the full check instead of recording a false conflict;
- a narrowed run that fails *differently* is a failure, never a pass;
- narrowed verdicts live in their own log, apart from the full check's.
"""

import os
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from mergeset import validation
from mergeset.analysis import analyze, note_narrowing
from mergeset.base import (
    Evaluation,
    MergeOutcome,
    StageRun,
    ValidationOutcome,
    Verdict,
)
from mergeset.gitops import git
from mergeset.history import FailureHistory
from mergeset.log import EvaluationLog, MemoryLines
from mergeset.oracle import git_oracle, oracle_resolving_as
from mergeset.solve import find_maximal_good_sets
from mergeset.sources import branch_changes
from mergeset.storage import artifact_mall
from mergeset.tiers import Tier, _narrow_at_its_tier, analyze_tiered
from mergeset.validation import (
    ValidationStage,
    command_validation,
    fingerprint_of,
    flake_tolerant,
    merge_only_validation,
    narrowed_validation,
    pytest_validation,
    staged_validation,
)
from conftest import py_command, run

# --------------------------------------------------------------------------
# The search, with fake oracles
# --------------------------------------------------------------------------


def _oracle(bad_sets, calls):
    """An evaluator failing every superset of a set in ``bad_sets``; logs its calls."""

    def evaluate(subset):
        calls.append(frozenset(subset))
        bad = any(b <= subset for b in bad_sets)
        return Evaluation(frozenset(subset), Verdict.FAIL if bad else Verdict.PASS)

    return evaluate


def test_a_failure_is_shrunk_with_the_narrowed_check_and_confirmed_with_the_full_one():
    conflict = frozenset("cf")
    full_calls, narrowed_calls = [], []
    full = _oracle([conflict], full_calls)
    narrowed = _oracle([conflict], narrowed_calls)

    state = find_maximal_good_sets(
        "abcdefgh", full, narrow=lambda failed, subset: narrowed
    )

    assert state.conflicts == [conflict]
    assert narrowed_calls, "the shrink should have used the narrowed check"
    assert state.narrowed_evaluations == len(narrowed_calls)
    # The conflict itself was checked by the full validator before it was kept.
    assert conflict in full_calls
    assert {frozenset(s) for s in state.maximal_good_sets} == {
        frozenset("abcdegh"),
        frozenset("abdefgh"),
    }


def test_a_narrowed_conflict_the_full_check_does_not_confirm_falls_back():
    """A test that fails only when run alone must not frame a change."""
    real = frozenset("cf")
    events = []
    full = _oracle([real], [])
    # Wrong in isolation: says any set holding `a` fails.
    misleading = _oracle([frozenset("a")], [])

    state = find_maximal_good_sets(
        "abcdefgh",
        full,
        narrow=lambda failed, subset: misleading,
        on_event=lambda name, payload: events.append(name),
    )

    assert state.conflicts == [real]
    assert "narrowing_unconfirmed" in events
    assert any("a" in s for s in state.maximal_good_sets)


def test_a_different_failure_while_narrowing_is_never_a_pass():
    """Two conflicts; narrowing the first also trips over the second.

    The narrowed check for the first failure sees the second one too (say it
    breaks the build both checks share). It must count as failing, so neither
    conflict ever ends up inside a recommended set, and both are reported.
    """
    first, second = frozenset("ab"), frozenset("cd")
    full = _oracle([first, second], [])
    narrowed = _oracle([first, second], [])

    state = find_maximal_good_sets(
        "abcdef", full, narrow=lambda failed, subset: narrowed
    )

    assert set(state.conflicts) == {first, second}
    for good in state.maximal_good_sets:
        assert not first <= good and not second <= good


def test_without_narrow_the_search_is_unchanged():
    calls_without, calls_with_none = [], []
    a = find_maximal_good_sets("abcdefgh", _oracle([frozenset("cf")], calls_without))
    b = find_maximal_good_sets(
        "abcdefgh",
        _oracle([frozenset("cf")], calls_with_none),
        narrow=lambda failed, subset: None,
    )
    assert calls_without == calls_with_none
    assert a.conflicts == b.conflicts and b.narrowed_evaluations == 0


# --------------------------------------------------------------------------
# Validators that can narrow themselves
# --------------------------------------------------------------------------


def test_pytest_narrows_to_the_failing_tests_under_its_own_fingerprint():
    full = pytest_validation()
    failed = ValidationOutcome(False, failing_tests=["tests/t.py::test_x"])
    narrowed = narrowed_validation(full, failed)
    assert narrowed is not None
    assert fingerprint_of(narrowed).startswith("pytest-narrowed:")
    assert fingerprint_of(narrowed) != fingerprint_of(full)
    other = narrowed_validation(
        full, ValidationOutcome(False, failing_tests=["tests/t.py::test_y"])
    )
    assert fingerprint_of(other) != fingerprint_of(narrowed)


def test_nothing_to_narrow_to_gives_none():
    full = pytest_validation()
    assert narrowed_validation(full, ValidationOutcome(False)) is None
    assert narrowed_validation(full, ValidationOutcome(True)) is None
    # A plain command cannot narrow itself without a template.
    assert (
        narrowed_validation(
            command_validation("make test"),
            ValidationOutcome(False, failing_tests=["x"]),
        )
        is None
    )


#: A test id made of what ``sh`` and ``cmd.exe`` read as more than a character.
_HARD_TO_QUOTE = "t.py::c[%PATH% $HOME (x)&y|z<w>^ 'q' \"r s\" \\]"


def _record_arguments(tmp_path):
    """A command that writes the list of its arguments to a file, and that file."""
    out = tmp_path / "ran.txt"
    code = f"import sys; open({str(out)!r}, 'w').write(repr(sys.argv[1:]))"
    return py_command(tmp_path, "record", code), out


def _run_narrowed(command, *, tests, cwd):
    full = command_validation("false", narrow=command + " {tests}")
    narrowed = narrowed_validation(
        full, ValidationOutcome(False, failing_tests=list(tests))
    )
    assert narrowed(str(cwd)).ok
    return narrowed


def test_a_command_template_is_filled_with_the_failing_tests(tmp_path):
    record, out = _record_arguments(tmp_path)
    tests = ["t.py::a b", "t.py::c", _HARD_TO_QUOTE]
    narrowed = _run_narrowed(record, tests=tests, cwd=tmp_path)
    assert out.read_text() == repr(sorted(tests))
    assert fingerprint_of(narrowed).startswith("command-narrowed:")


@pytest.mark.skipif(os.name != "nt", reason="only Windows has .cmd programs")
def test_a_command_that_is_a_cmd_file_gets_the_failing_tests_too(tmp_path):
    """As ``npx`` and ``pnpm`` are: they give ``cmd`` their arguments a second time."""
    record, out = _record_arguments(tmp_path)
    shim = tmp_path / "shim.cmd"
    shim.write_text(f"@IF 1==1 (\n  {record} %*\n) ELSE (\n  exit 1\n)\n")
    tests = [
        "app/(auth)/a&b.ts",
        "t.py::a b",
        "t.py::c[x|y>z^2]",
        "a back\\",
        "t.py::d",
    ]
    _run_narrowed(f'"{shim}"', tests=tests, cwd=tmp_path)
    assert out.read_text() == repr(sorted(tests))


def test_a_staged_check_narrows_to_the_stages_up_to_the_failing_one(tmp_path):
    marks = tmp_path / "marks"
    marks.mkdir()

    def mark(name, code=0):
        return py_command(
            tmp_path,
            name,
            f"import sys; open({str(marks / name)!r}, 'w').write('x'); sys.exit({code})",
        )

    full = staged_validation(
        [
            ValidationStage("build", mark("build")),
            ValidationStage("test", mark("test", 1)),
            ValidationStage("lint", mark("lint"), required=False),
        ]
    )
    failed = full(str(tmp_path))
    assert not failed.ok
    narrowed = narrowed_validation(full, failed)
    for f in marks.iterdir():
        f.unlink()
    assert not narrowed(str(tmp_path)).ok
    assert sorted(f.name for f in marks.iterdir()) == ["build", "test"]  # no lint


def test_a_stage_template_reruns_only_the_failing_files(tmp_path):
    out = tmp_path / "ran.txt"
    record = py_command(
        tmp_path,
        "record",
        f"import sys; open({str(out)!r}, 'w').write(' '.join(sys.argv[1:]))",
    )
    full = staged_validation(
        [ValidationStage("test", "false", narrow=record + " {files}")]
    )
    failed = ValidationOutcome(
        False,
        failing_tests=["test: <test failed>"],
        failing_files=["src/a.test.ts"],
        stages=[StageRun("test", 1.0, 1)],
    )
    narrowed = narrowed_validation(full, failed)
    assert narrowed(str(tmp_path)).ok
    assert out.read_text() == "src/a.test.ts"


def test_a_staged_check_with_nothing_narrower_gives_none(tmp_path):
    full = staged_validation([ValidationStage("test", "false")])
    failed = ValidationOutcome(False, stages=[StageRun("test", 1.0, 1)])
    assert narrowed_validation(full, failed) is None


def test_retries_carry_over_to_the_narrowed_check():
    full = flake_tolerant(pytest_validation(), retries=2)
    narrowed = narrowed_validation(
        full, ValidationOutcome(False, failing_tests=["t.py::x"])
    )
    assert narrowed is not None
    assert "retried" in fingerprint_of(narrowed)


# --------------------------------------------------------------------------
# End to end, on a real repository
# --------------------------------------------------------------------------

_CHECK = r"""
import os, sys
tests = sys.argv[1:] or ["t.py::test_ok", "t.py::test_bd"]
log = os.environ.get("NARROW_LOG")
if log:
    with open(log, "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\n")
failed = []
for t in tests:
    if t == "t.py::test_bd":
        b = "changed by b" in open("other.txt").read()
        if b and os.path.exists("new-d.txt"):
            failed.append(t)
for t in failed:
    print("FAILED " + t)
sys.exit(1 if failed else 0)
"""


def test_analyze_narrows_confirms_and_keeps_the_logs_apart(repo, tmp_path, monkeypatch):
    runs = tmp_path / "runs.txt"
    monkeypatch.setenv("NARROW_LOG", str(runs))
    check = py_command(tmp_path, "check", _CHECK)
    validate = command_validation(check, narrow=check + " {tests}")
    changes = list(branch_changes(repo, ["feat-a", "feat-b", "feat-d"], base="main"))
    log = EvaluationLog(MemoryLines())

    analysis = analyze(
        repo,
        changes,
        base="main",
        validate=validate,
        log=log,
        decompose=False,
        narrow_to_failing=True,
    )

    assert [set(c) for c in analysis.conflicts] == [{"feat-b", "feat-d"}]
    sets = {tuple(sorted(s)) for s in analysis.maximal_sets}
    assert sets == {("feat-a", "feat-b"), ("feat-a", "feat-d")}
    # Narrowed runs happened, only the failing test, and in their own log.
    narrowed_lines = [l for l in runs.read_text().splitlines() if l]
    assert narrowed_lines and set(narrowed_lines) == {"t.py::test_bd"}
    assert analysis.narrowed_evaluations > 0
    full_fp = fingerprint_of(validate)
    assert all(e.validator == full_fp for e in analysis.log)
    assert all(e.validator != full_fp for e in analysis.narrowed_log)
    # The conflict was confirmed by the full check: a full FAIL row exists for it.
    assert any(
        e.subset == frozenset({"feat-b", "feat-d"}) and e.verdict is Verdict.FAIL
        for e in analysis.log
    )
    assert any(n.startswith("Narrowing:") for n in analysis.notes)


@pytest.mark.parametrize("world", ["plain", "namesake", "advisory", "tiers"])
def test_a_failure_in_a_file_that_a_change_adds_is_not_narrowed(
    repo, tmp_path, monkeypatch, world
):
    """The base lacks the file: the narrowed check would fail there, and tell nothing.

    So it is when the base has a file of that name elsewhere, when an advisory stage
    fails on a file of the base, and at a deeper tier.
    """
    runs = tmp_path / "runs.txt"
    monkeypatch.setenv("NARROW_LOG", str(runs))
    check = py_command(tmp_path, "check", _CHECK.replace('"t.py::test_bd"', '"new-d.txt::t"'))
    validate = command_validation(check, narrow=check + " {tests}")
    if world == "namesake":
        (Path(repo) / "pkg").mkdir()
        (Path(repo) / "pkg" / "new-d.txt").write_text("")
        run(repo, "add", "-A")
        run(repo, "commit", "-qm", "another file of that name")
    if world == "advisory":
        old = "import sys; print('FAILED f.txt::t - old'); sys.exit(1)"
        validate = staged_validation(
            [
                ValidationStage("old", py_command(tmp_path, "old", old), required=False),
                ValidationStage("test", check, narrow=check + " {tests}"),
            ]
        )
    changes = list(branch_changes(repo, ["feat-a", "feat-b", "feat-d"], base="main"))
    options = dict(base="main", decompose=False, narrow_to_failing=True)
    if world == "tiers":
        tiers = [Tier("unit", merge_only_validation()), Tier("deep", validate)]
        store = artifact_mall(rootdir=str(tmp_path / "store"))
        analysis = analyze_tiered(
            repo, changes, tiers=tiers, artifacts=store, **options
        ).analysis
    else:
        analysis = analyze(
            repo,
            changes,
            validate=validate,
            log=EvaluationLog(MemoryLines()),
            **options,
        )
    assert [set(c) for c in analysis.conflicts] == [{"feat-b", "feat-d"}]
    assert not runs.read_text().strip()
    assert any("Narrowing skipped" in n and "new-d.txt" in n for n in analysis.notes)


@pytest.mark.parametrize("narrows", [True, False])
@pytest.mark.parametrize("budget", [2, None])
def test_a_conflict_the_full_check_never_saw_is_not_called_confirmed(
    repo, tmp_path, budget, narrows
):
    """Probes find the conflict; with a budget of 2, the full check never runs on it."""
    (Path(repo) / "t.py").write_text("")
    run(repo, "add", "-A")
    run(repo, "commit", "-qm", "the file the failing test is in")
    before = Evaluation(
        frozenset({"feat-d"}),
        Verdict.FAIL,
        validation=ValidationOutcome(False, failing_tests=["t.py::test_bd"]),
    )
    check = py_command(tmp_path, "check", _CHECK)
    log = str(tmp_path / "log.jsonl")
    analysis = None
    for _ in range(2):  # the second run answers from the first one's logs
        analysis = analyze(
            repo,
            list(branch_changes(repo, ["feat-a", "feat-b", "feat-d"], base="main")),
            base="main",
            validate=command_validation(check, narrow=check + " {tests}"),
            log_path=log,
            decompose=False,
            narrow_to_failing=narrows,
            fail_first=True,
            history=FailureHistory.from_rows([before] * 3),
            max_evaluations=budget,
            confirm_conflicts=budget is None,
        )
    assert [set(c) for c in analysis.conflicts] == [{"feat-b", "feat-d"}]
    row = analysis.log.exact(frozenset({"feat-b", "feat-d"}))
    confirmed = row is not None and row.verdict is Verdict.FAIL
    assert confirmed is (budget is None)
    said = [n for n in analysis.notes if n.startswith("NOT CONFIRMED")]
    assert len(said) == (0 if confirmed else 1)
    note_narrowing(analysis, logs=[analysis.log])  # a tiered run says it again
    assert [n for n in analysis.notes if n.startswith("NOT CONFIRMED")] == said
    # Nothing else in the report says it was.
    assert confirmed or "every conflict" not in " ".join(analysis.notes)


@pytest.mark.parametrize("retries", [0, 1])
def test_a_file_a_change_adds_does_not_stop_a_stage_from_narrowing(
    repo, tmp_path, retries
):
    """With no template, narrowing is stopping after the stage: the base passes that."""
    fails = "import os, sys\nif os.path.exists('b.txt') and os.path.exists('d.txt'):\n"
    fails += "    print('FAILED tests/test_new.py::t - x'); sys.exit(1)\n"
    for name, also in [("new-b", "b.txt"), ("new-d", "d.txt")]:
        run(repo, "checkout", "-q", "-b", name, "main")
        (Path(repo) / also).write_text("1")
        if name == "new-b":
            (Path(repo) / "tests").mkdir(exist_ok=True)
            (Path(repo) / "tests" / "test_new.py").write_text("")
        run(repo, "add", "-A")
        run(repo, "commit", "-qm", name)
    run(repo, "checkout", "-q", "main")
    validate = staged_validation(
        [
            ValidationStage("test", py_command(tmp_path, "test", fails)),
            ValidationStage("slow", py_command(tmp_path, "slow", "")),
        ]
    )
    analysis = analyze(
        repo,
        list(branch_changes(repo, ["feat-a", "new-b", "new-d"], base="main")),
        base="main",
        validate=flake_tolerant(validate, retries=retries) if retries else validate,
        log=EvaluationLog(MemoryLines()),
        decompose=False,
        narrow_to_failing=True,
    )
    assert [set(c) for c in analysis.conflicts] == [{"new-b", "new-d"}]
    assert analysis.narrowed_evaluations > 0, analysis.notes


@pytest.mark.parametrize(
    "line, test_id",
    [
        ("FAILED t/my dir/test_a.py::t[a b] - assert 1", "t/my dir/test_a.py::t[a b]"),
        ("ERROR t/test_a.py - lib::Error", "t/test_a.py"),
        ("ERROR t/test_a.py - ImportError: no foo::bar", "t/test_a.py"),
    ],
)
def test_the_message_is_no_part_of_the_failing_tests_name(line, test_id):
    assert validation._failing_test_ids(line + "\n") == [test_id]


def test_too_many_failing_tests_for_the_shell_is_no_narrowing_and_no_stop(
    repo, tmp_path, monkeypatch
):
    """``cmd.exe`` takes about 8,000 characters: the full check then does it all."""
    monkeypatch.setattr(validation, "_fill", partial(validation._fill, longest=5))
    check = py_command(tmp_path, "check", _CHECK)
    analysis = analyze(
        repo,
        list(branch_changes(repo, ["feat-a", "feat-b", "feat-d"], base="main")),
        base="main",
        validate=command_validation(check, narrow=check + " {tests}"),
        log=EvaluationLog(MemoryLines()),
        decompose=False,
        narrow_to_failing=True,
    )
    assert [set(c) for c in analysis.conflicts] == [{"feat-b", "feat-d"}]
    assert analysis.narrowed_evaluations == 0


# --------------------------------------------------------------------------
# What the adversarial review found
# --------------------------------------------------------------------------


def _counting(oracle, counter, key):
    def evaluate(subset):
        counter[key] += 1
        return oracle(subset)

    return evaluate


def test_a_narrowed_check_that_never_reproduces_costs_nothing_extra():
    """A narrowed false PASS everywhere must not blow up the full runs."""
    for n in (8, 12):
        changes = "abcdefghijkl"[:n]
        baseline = []
        find_maximal_good_sets(changes, _oracle([frozenset("cf")], baseline))
        full = []
        state = find_maximal_good_sets(
            changes,
            _oracle([frozenset("cf")], full),
            narrow=lambda failed, subset: _oracle([], []),
        )
        assert state.conflicts == [frozenset("cf")]
        assert len(full) <= len(baseline) + 1


def test_a_partly_wrong_narrowed_check_never_frames_an_innocent_change():
    """The narrowed check reproduces only when `a` is also present."""
    events = []
    state = find_maximal_good_sets(
        "abcdefgh",
        _oracle([frozenset("cf")], []),
        narrow=lambda failed, subset: _oracle([frozenset("acf")], []),
        on_event=lambda name, payload: events.append(name),
    )
    assert state.conflicts == [frozenset("cf")]
    assert "narrowing_unconfirmed" in events
    assert frozenset("abdefgh") in {frozenset(s) for s in state.maximal_good_sets}


def test_small_sets_are_not_narrowed():
    calls = []
    find_maximal_good_sets(
        "ab",
        _oracle([frozenset("ab")], []),
        narrow=lambda failed, subset: _oracle([frozenset("ab")], calls),
    )
    assert calls == []


def test_a_bad_template_is_refused_when_the_validator_is_made():
    import pytest

    with pytest.raises(ValueError, match=r"\{test\}"):
        command_validation("make test", narrow="pytest {test}")
    with pytest.raises(ValueError):
        ValidationStage("test", "make test", narrow="x | awk '{print $1}'")
    command_validation("make test", narrow="x | awk '{{print $1}}' {files}")


def test_a_wrapper_with_its_own_fingerprint_does_not_inherit_narrowing():
    import functools

    from mergeset.validation import FINGERPRINT_ATTR

    inner = pytest_validation()

    @functools.wraps(inner)
    def wrapper(worktree):
        return inner(worktree)

    failed = ValidationOutcome(False, failing_tests=["t.py::x"])
    assert narrowed_validation(wrapper, failed) is not None  # same check
    setattr(wrapper, FINGERPRINT_ATTR, "mine:1")
    assert narrowed_validation(wrapper, failed) is None
    # Nor when it is retried, though the retried check has a fingerprint of its own.
    retried = flake_tolerant(wrapper, retries=1)
    assert narrowed_validation(retried, failed) is None
    assert validation.rerun_validation(retried, tests=["t.py::x"]) is None


def test_more_failing_tests_than_the_system_takes_is_nothing_narrower():
    """Linux takes 128 KiB for the command of ``sh -c``, and refuses to start a longer one."""
    ids = [f"tests/test_module_{i:05d}.py::test_of_a_fairly_long_name" for i in range(2500)]
    failed = ValidationOutcome(False, failing_tests=ids)
    assert narrowed_validation(command_validation("t", narrow="t {tests}"), failed) is None
    assert narrowed_validation(pytest_validation(), failed) is not None or os.name == "nt"
    failed = ValidationOutcome(False, failing_tests=[f"{i}{t}" for t in ids for i in range(9)])
    assert narrowed_validation(pytest_validation(), failed) is None


def test_a_narrowed_stage_does_not_mark_the_full_stage_done(tmp_path):
    marks = tmp_path / "marks"
    marks.mkdir()
    full_test = py_command(
        tmp_path,
        "full",
        f"open({str(marks / 'full')!r}, 'a').write('x')",
    )
    narrowed_test = py_command(tmp_path, "narrow", "pass")
    validate = staged_validation(
        [
            ValidationStage(
                "test",
                full_test,
                fingerprint=lambda worktree: "same",
                narrow=narrowed_test + " {files}",
            )
        ]
    )
    failed = ValidationOutcome(
        False,
        failing_tests=["test: <test failed>"],
        failing_files=["a.test.ts"],
        stages=[StageRun("test", 1.0, 1)],
    )
    narrowed = narrowed_validation(validate, failed)
    assert narrowed(str(tmp_path)).ok
    validate(str(tmp_path))
    assert (marks / "full").exists(), "the full stage was skipped"


def test_pytest_narrowed_runs_tests_in_fingerprint_order():
    a = narrowed_validation(
        pytest_validation(), ValidationOutcome(False, failing_tests=["t::b", "t::a"])
    )
    b = narrowed_validation(
        pytest_validation(), ValidationOutcome(False, failing_tests=["t::a", "t::b"])
    )
    assert fingerprint_of(a) == fingerprint_of(b)


def _tiered(repo, tmp_path, monkeypatch, *, screen=None, cost=None, **kwargs):
    """A cheap screen that passes everything, and a deep tier that sees b + d clash."""
    runs = tmp_path / "runs.txt"
    runs.write_text("")
    monkeypatch.setenv("NARROW_LOG", str(runs))
    check = py_command(tmp_path, "check", _CHECK)
    deep = command_validation(check, narrow=check + " {tests}")
    result = analyze_tiered(
        repo,
        list(branch_changes(repo, ["feat-a", "feat-b", "feat-d"], base="main")),
        tiers=[
            Tier("screen", screen or merge_only_validation()),
            Tier("deep", deep, cost=cost),
        ],
        base="main",
        decompose=False,
        artifacts=artifact_mall(rootdir=str(tmp_path / "artifacts")),
        **kwargs,
    )
    full, narrowed = [], []
    for line in runs.read_text().splitlines():
        (narrowed if line else full).append(line)
    return result, full, narrowed


def test_the_deep_tier_narrows_its_own_failures(repo, tmp_path, monkeypatch):
    result, full, narrowed = _tiered(
        repo, tmp_path, monkeypatch, narrow_to_failing=True
    )
    assert [set(c) for c in result.analysis.conflicts] == [{"feat-b", "feat-d"}]
    sets = {tuple(sorted(s)) for s in result.maximal_sets}
    assert sets == {("feat-a", "feat-b"), ("feat-a", "feat-d")}
    assert narrowed and set(narrowed) == {"t.py::test_bd"}
    notes = [n for n in result.analysis.notes if n.startswith("Narrowing:")]
    assert len(notes) == 1 and f"{len(narrowed)} runs" in notes[0]
    # The deep tier's own full check confirmed it.
    assert not any("NOT CONFIRMED" in n for n in result.analysis.notes)
    # Two logs: the tier's own holds nothing a narrowed check said.
    deep_log = result.logs["deep"]
    (deep_check,) = {r.validator for r in deep_log.rows}
    kept = [r.validator for r in result.analysis.narrowed_log.rows]
    assert len(kept) == len(narrowed) and deep_check not in kept
    assert deep_log.exact(frozenset({"feat-b", "feat-d"})).verdict is Verdict.FAIL

    # Asked again, everything is answered from the logs, the narrowed one too.
    again, full, narrowed = _tiered(repo, tmp_path, monkeypatch, narrow_to_failing=True)
    assert again.maximal_sets == result.maximal_sets and not full and not narrowed


def test_the_screens_narrowed_runs_are_kept_too(repo, tmp_path, monkeypatch):
    """A second run repeats none of them, and the note is given once."""
    screen = command_validation(
        py_command(tmp_path, "check", _CHECK),
        narrow=py_command(tmp_path, "check", _CHECK) + " {tests}",
    )
    first, _, narrowed = _tiered(
        repo, tmp_path, monkeypatch, screen=screen, narrow_to_failing=True
    )
    assert narrowed and len(first.analysis.narrowed_log.rows) == len(narrowed)
    assert first.analysis.narrowed_evaluations == len(narrowed)
    assert sum(n.startswith("Narrowing:") for n in first.analysis.notes) == 1
    again, full, narrowed = _tiered(
        repo, tmp_path, monkeypatch, screen=screen, narrow_to_failing=True
    )
    assert again.maximal_sets == first.maximal_sets and not full and not narrowed


@pytest.mark.usefixtures("merges_by_copying")
def test_a_budget_in_seconds_is_not_spent_as_full_runs_by_narrowed_ones(
    repo, tmp_path, monkeypatch
):
    """Whatever plan a budget verifies without narrowing, it verifies with it."""
    verified = {}
    for runs in range(3, 9):
        for narrowing in (False, True):
            folder = tmp_path / f"{runs}-{narrowing}"
            folder.mkdir()
            result, _, narrowed = _tiered(
                repo,
                folder,
                monkeypatch,
                cost=60,
                confirm_budget_seconds=60 * runs,
                narrow_to_failing=narrowing,
            )
            assert result.analysis.narrowed_evaluations == len(narrowed)
            unverified = {frozenset(s) for s in result.analysis.unverified_sets}
            verified[runs, narrowing] = max(
                (len(s) for s in result.maximal_sets if frozenset(s) not in unverified),
                default=0,
            )
    assert all(verified[r, True] >= verified[r, False] for r in range(3, 9)), verified
    assert verified[8, True] == 2


def test_a_cap_on_runs_counts_the_narrowed_ones(repo, tmp_path, monkeypatch):
    result, _, narrowed = _tiered(
        repo, tmp_path, monkeypatch, narrow_to_failing=True, confirm_max_runs=50
    )
    assert narrowed and result.analysis.uncounted_narrowed == 0


def test_the_note_does_not_call_an_unverified_set_validated(
    repo, tmp_path, monkeypatch
):
    result, _, narrowed = _tiered(
        repo, tmp_path, monkeypatch, narrow_to_failing=True, confirm_max_runs=3
    )
    assert narrowed and result.analysis.unverified_sets
    (note,) = [n for n in result.analysis.notes if n.startswith("Narrowing:")]
    assert "recommended" not in note and "only a full check verifies a set" in note


def test_a_narrowed_check_is_not_run_again_with_the_bases_tests(
    repo, tmp_path, monkeypatch
):
    """Only a full check is guarded against a change that rewrites tests."""
    import mergeset.tiers as tiers_module

    guarded = []
    real = tiers_module.git_oracle

    def spy(*args, validate, oracle_deltas=None, **kwargs):
        guarded.append((fingerprint_of(validate), oracle_deltas is not None))
        return real(*args, validate=validate, oracle_deltas=oracle_deltas, **kwargs)

    monkeypatch.setattr(tiers_module, "git_oracle", spy)
    result, _, narrowed = _tiered(repo, tmp_path, monkeypatch, narrow_to_failing=True)
    full_checks = {fingerprint_of(t.validate) for t in result.tiers}
    assert narrowed and any(check not in full_checks for check, _ in guarded)
    assert all(guard == (check in full_checks) for check, guard in guarded)


def test_tiers_do_not_narrow_unless_asked(repo, tmp_path, monkeypatch):
    result, full, narrowed = _tiered(repo, tmp_path, monkeypatch)
    assert full and not narrowed and result.analysis.narrowed_log is None


def _keeps_both(calls):
    """A scripted resolver for the conflict of feat-a and feat-c, counting its calls."""

    def resolver(worktree, files):
        calls.append(sorted(files))
        Path(worktree, "shared.txt").write_text("line one\nAAA\nCCC\nline three\n")
        git(worktree, "add", "-A")
        who = ("-c", "user.email=t@example.com", "-c", "user.name=T")
        return git(worktree, *who, "commit", "--no-edit").ok, "kept both"

    return resolver


def _declines(calls):
    def resolver(worktree, files):
        calls.append(sorted(files))
        return False, "no"

    return resolver


@pytest.mark.parametrize("make_resolver", [_keeps_both, _declines])
@pytest.mark.parametrize("tiered", [False, True])
def test_with_a_resolver_narrowing_pays_for_no_conflict_twice(
    repo, tmp_path, monkeypatch, make_resolver, tiered
):
    """Same answer, and the resolver is asked no more than without narrowing (#81)."""
    log = tmp_path / "runs.txt"
    monkeypatch.setenv("NARROW_LOG", str(log))
    check = py_command(tmp_path, "check", _CHECK)
    calls = []

    def answer(folder, narrowing):
        calls.clear()
        log.write_text("")
        resolver = make_resolver(calls)
        resolver.resolver_fingerprint = "scripted"
        options = dict(
            base="main",
            resolver=resolver,
            narrow_to_failing=narrowing,
            decompose=False,
            artifacts=artifact_mall(rootdir=str(tmp_path / folder)),
        )
        validate = command_validation(check, narrow=check + " {tests}")
        changes = list(
            branch_changes(repo, ["feat-a", "feat-b", "feat-c", "feat-d"], base="main")
        )
        if tiered:
            tiers = [Tier("screen", merge_only_validation()), Tier("deep", validate)]
            found = analyze_tiered(repo, changes, tiers=tiers, **options).analysis
        else:
            found = analyze(repo, changes, validate=validate, **options)
        assert not any(state.error for state in found.searches)
        kept = {tuple(sorted(s)) for s in found.maximal_sets}
        conflicts = {tuple(sorted(c)) for c in found.conflicts}
        narrowed = [line for line in log.read_text().splitlines() if line]
        if narrowing:
            assert {r.resolver for r in found.narrowed_log.rows} == {"scripted"}
        return (kept, conflicts), len(calls), len(narrowed)

    full, asked, _ = answer("full", False)
    narrow, asked_narrowing, narrowed = answer("narrow", True)
    assert narrow == full and ("feat-b", "feat-d") in full[1]
    assert narrowed > 0 and asked_narrowing == asked == 1  # there is one conflict
    assert answer("narrow", True) == (full, 0, 0)  # the logs answer everything


def test_a_recorded_resolution_is_checked_as_it_is(repo):
    """The very tree the full check judged, or the resolver when that commit is gone."""
    changes = list(branch_changes(repo, ["feat-a", "feat-c"], base="main"))
    both, calls = frozenset({"feat-a", "feat-c"}), []
    build = partial(git_oracle, repo, "main", changes, validate=merge_only_validation())
    row = build(resolver=_keeps_both(calls))(both)
    assert row.merge.resolved_commit and len(calls) == 1

    def alike(recorded):
        return oracle_resolving_as(
            build, resolver=_keeps_both(calls), answers={}, recorded=lambda s: recorded
        )(both)

    assert alike(row).merge.resolved_commit == row.merge.resolved_commit
    assert len(calls) == 1
    gone = replace(row, merge=replace(row.merge, resolved_commit="0" * 40))
    assert alike(gone).verdict is Verdict.PASS and len(calls) == 2
    declined = replace(row, merge=MergeOutcome(False, conflicting_files=["shared.txt"]))
    assert alike(declined).verdict is Verdict.FAIL and len(calls) == 2


def test_a_failure_is_narrowed_by_the_tier_it_came_from():
    screen, deep = command_validation("cheap"), command_validation("dear")
    asked = []

    def narrows(name):
        def narrow(failed, subset):
            asked.append(name)
            return lambda s: Evaluation(s, Verdict.FAIL)

        return narrow

    analysis = SimpleNamespace(uncounted_narrowed=0)
    narrow = _narrow_at_its_tier(
        [
            (Tier("screen", screen), narrows("screen")),
            (Tier("deep", deep), narrows("deep")),
        ],
        analysis,
    )
    subset = frozenset("ab")

    def failed(validator):
        return Evaluation(subset, Verdict.FAIL, validator=validator)

    # Only the deepest tier's narrowed runs use up its run budget.
    assert narrow(failed(fingerprint_of(screen)), subset)(subset).cached
    assert not narrow(failed(fingerprint_of(deep)), subset)(subset).cached
    assert analysis.uncounted_narrowed == 1  # but the notes count the screen's
    # A row that names no validator is taken for the deepest tier's.
    assert narrow(failed(None), subset) is not None
    assert asked == ["screen", "deep", "deep"]


def test_a_failure_of_other_stages_is_not_narrowed():
    names = (
        "build",
        "test",
        "e2e",
    )  # one after "test": else there is nothing to narrow
    staged = staged_validation([ValidationStage(name, "true") for name in names])
    foreign = ValidationOutcome(
        False, stages=[StageRun("build", 1.0, 0), StageRun("lint", 1.0, 1)]
    )
    assert narrowed_validation(staged, foreign) is None


@pytest.mark.parametrize("tiered", [False, True])
def test_narrowed_checks_are_given_the_full_checks_rows(
    repo, tmp_path, monkeypatch, tiered
):
    """The screen's, with tiers: only it asks the resolver."""
    import mergeset.analysis as analysis_module
    import mergeset.tiers as tiers_module

    given = []

    def spy(oracle, *, recorded, **settled):
        given.append(recorded)
        return oracle_resolving_as(oracle, recorded=recorded, **settled)

    monkeypatch.setattr(analysis_module, "oracle_resolving_as", spy)
    monkeypatch.setattr(tiers_module, "oracle_resolving_as", spy)
    check = py_command(tmp_path, "check", _CHECK)
    validate = command_validation(check, narrow=check + " {tests}")
    names = ["feat-a", "feat-b", "feat-c", "feat-d"]
    changes = list(branch_changes(repo, names, base="main"))
    options = dict(
        base="main",
        resolver=_keeps_both([]),
        narrow_to_failing=True,
        decompose=False,
        artifacts=artifact_mall(rootdir=str(tmp_path / "artifacts")),
    )
    if tiered:
        tiers = [Tier("screen", merge_only_validation()), Tier("deep", validate)]
        analyze_tiered(repo, changes, tiers=tiers, **options)
    else:
        analyze(repo, changes, validate=validate, **options)
    assert given
    for recorded in given:
        assert recorded(frozenset(names)).merge.resolved_commit


@pytest.mark.parametrize("name", ["two words.txt", "caf\u00e9.txt"])
def test_a_conflict_in_a_file_of_any_name_is_resolved_once(repo, name):
    """Git quotes the accent, and a space cut the name: the answer was not found again."""
    run(repo, "checkout", "-q", "-b", "named", "main")
    Path(repo, name).write_text("base\n", encoding="utf-8")
    run(repo, "add", "-A")
    run(repo, "commit", "-qm", "named")
    for branch in ("one", "two", "three"):
        run(repo, "checkout", "-q", "-b", branch, "named")
        target = Path(repo, "third.txt" if branch == "three" else name)
        target.write_text(branch, encoding="utf-8")
        run(repo, "add", "-A")
        run(repo, "commit", "-qm", branch)
    run(repo, "checkout", "-q", "main")
    seen = []

    def resolver(worktree, files):
        seen.append(list(files))
        Path(worktree, name).write_text(f"merged {len(seen)}\n", encoding="utf-8")
        git(worktree, "add", "-A")
        who = ("-c", "user.email=t@example.com", "-c", "user.name=T")
        return git(worktree, *who, "commit", "--no-edit").ok, "both"

    evaluate = git_oracle(
        repo,
        "named",
        list(branch_changes(repo, ["one", "two", "three"], base="named")),
        validate=merge_only_validation(),
        resolver=resolver,
    )
    pair = evaluate(frozenset({"one", "two"}))
    everything = evaluate(frozenset({"one", "two", "three"}))
    assert seen == [[name]]
    trees = [
        run(repo, "ls-tree", row.merge.resolved_commit).splitlines()
        for row in (pair, everything)
    ]
    assert set(trees[0]) < set(trees[1])  # the same resolution, and one more file


@pytest.mark.skipif(os.name == "nt", reason="no such file names on Windows")
@pytest.mark.parametrize("name, keep", [(":(top)x.txt", True), ("*.txt", False)])
def test_a_file_name_is_not_read_as_a_pattern(repo, name, keep):
    """Replaying an answer touches that very file, kept or deleted."""
    Path(repo, name).write_text("base\n")
    run(repo, "add", "-A")
    run(repo, "commit", "-qm", "named")
    for branch in ("one", "two"):
        run(repo, "checkout", "-q", "-b", branch, "main")
        Path(repo, name).write_text(branch)
        run(repo, "commit", "-qam", branch)
    run(repo, "checkout", "-q", "main")
    calls = []

    def resolver(worktree, files):
        calls.append(list(files))
        target = Path(worktree, name)
        target.write_text("merged\n") if keep else target.unlink()
        git(worktree, "add", "-A")
        who = ("-c", "user.email=t@example.com", "-c", "user.name=T")
        return git(worktree, *who, "commit", "--no-edit").ok, "done"

    changes = list(branch_changes(repo, ["one", "two"], base="main"))
    answers = {}
    trees = []
    for _ in range(2):  # asked, then replayed
        oracle = git_oracle(
            repo,
            "main",
            changes,
            validate=merge_only_validation(),
            resolver=resolver,
            answers=answers,
        )
        merge = oracle(frozenset({"one", "two"})).merge
        trees.append(run(repo, "rev-parse", f"{merge.resolved_commit}^{{tree}}"))
    assert calls == [[name]] and trees[0] == trees[1]


def test_a_recorded_resolution_goes_into_a_reused_worktree_named_with_a_tilde(
    repo, tmp_path, monkeypatch
):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    run(repo, "worktree", "add", "-q", "--detach", str(home / "wt"), "main")
    calls, both = [], frozenset({"feat-a", "feat-c"})
    build = partial(
        git_oracle,
        repo,
        "main",
        list(branch_changes(repo, sorted(both), base="main")),
        validate=merge_only_validation(),
        reuse_worktree="~/wt",
    )
    merge = build(resolver=_keeps_both(calls))(both).merge
    again = build(resolution=lambda subset: merge)(both)
    assert again.verdict is Verdict.PASS and len(calls) == 1
    assert again.merge.resolved_commit == merge.resolved_commit


def _ran(monkeypatch, validate, outcome):
    """The commands the narrowed check runs, or ``None``."""
    ran = []

    def fake(cmd, cwd, **kwargs):
        ran.append(cmd[0])
        return ValidationOutcome(True, returncode=0)

    monkeypatch.setattr("mergeset.validation._run", fake)
    narrowed = narrowed_validation(validate, outcome)
    return None if narrowed is None else (narrowed("/w"), ran)[1]


def test_a_narrowed_check_stops_at_the_stage_that_failed(monkeypatch):
    """Even before a stage whose template names no field, so it could always run."""
    staged = staged_validation(
        [
            ValidationStage("build", "build"),
            ValidationStage("test", "test", narrow="test {files}"),
            ValidationStage("e2e", "e2e", narrow="smoke"),
        ]
    )
    build, passed = StageRun("build", 1.0, 1), StageRun("build", 1.0, 0)
    failed = ValidationOutcome(
        False, failing_files=["a.ts"], stages=[passed, StageRun("test", 1.0, 1)]
    )
    assert _ran(monkeypatch, staged, failed) == ["build", "test a.ts"]
    assert _ran(monkeypatch, staged, ValidationOutcome(False, stages=[build])) == [
        "build"
    ]


def test_what_stands_for_no_test_is_not_rerun(monkeypatch):
    staged = staged_validation(
        [ValidationStage("t", "t", narrow="t {tests}"), ValidationStage("l", "l")]
    )
    failing = ["t: <t failed>"]
    old_row = ValidationOutcome(False, failing_tests=failing)
    assert _ran(monkeypatch, staged, old_row) is None  # it does not say which stage
    failed = replace(old_row, stages=[StageRun("t", 1.0, 1)])
    assert _ran(monkeypatch, staged, failed) == ["t"]
