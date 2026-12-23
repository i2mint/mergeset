"""The oracle is part of each change (i2mint/mergeset#86, ADRs 0043-0046).

Every repository here is real, and every verdict comes from a real pytest run
in a merged worktree: what is being tested is what the tests in a change do to
the verdict on a set, and only a real runner on a real tree says that.

The shape used throughout: ``lib.f()`` returns 1, and ``tests/test_lib.py``
checks it. ``break-f`` makes it return 2 without touching any test.
``loosen-test`` edits that test to accept 1 or 2: it changes no code, and the
set ``{break-f, loosen-test}`` passes only because of it.
"""

import os
import subprocess
import sys
import textwrap
from dataclasses import replace

import pytest

from mergeset.analysis import analyze
from mergeset.base import Evaluation, Verdict
from mergeset.log import EvaluationLog, MemoryLines
from mergeset.oracle_delta import (
    default_oracle_classifier,
    git_oracle_deltas,
    rewriters,
)
from mergeset.report import html_report, markdown_report
from mergeset.sources import branch_changes
from mergeset.validation import command_validation
from conftest import py_command, run

_PYTEST = f'"{sys.executable}" -m pytest -x -q -p no:cacheprovider'


def _validator():
    """Real pytest, narrowable to files, so the guard and probes run only what they name."""
    return command_validation(_PYTEST, narrow=_PYTEST + " {files}")


def _repo(tmp_path, branches):
    """A repo whose base passes its tests, plus ``branches``: name -> {path: text or None}."""
    path = str(tmp_path / "repo")
    os.makedirs(path)
    run(str(tmp_path), "init", "-q", "-b", "main", path)
    run(path, "config", "user.email", "t@example.com")
    run(path, "config", "user.name", "T")

    def write(name, text):
        full = os.path.join(path, name)
        if text is None:
            os.remove(full)
            return
        os.makedirs(os.path.dirname(full) or path, exist_ok=True)
        with open(full, "w") as f:
            f.write(textwrap.dedent(text))

    write("lib.py", "def f():\n    return 1\n")
    write(
        "tests/test_lib.py",
        "from lib import f\n\n\ndef test_f():\n    assert f() == 1\n",
    )
    write("tests/__init__.py", "")
    write(
        "conftest.py", "import os, sys\nsys.path.insert(0, os.path.dirname(__file__))\n"
    )
    run(path, "add", "-A")
    run(path, "commit", "-qm", "base")
    for branch, files in branches.items():
        run(path, "checkout", "-q", "-b", branch, "main")
        for name, text in files.items():
            write(name, text)
        run(path, "add", "-A")
        run(path, "commit", "-qm", branch)
        run(path, "checkout", "-q", "main")
    return path


BREAK_F = {"lib.py": "def f():\n    return 2\n"}
LOOSEN_TEST = {
    "tests/test_lib.py": "from lib import f\n\n\ndef test_f():\n    assert f() in (1, 2)\n"
}


# --- 1. the delta, and the classifier seam -----------------------------------


def test_each_change_carries_the_tests_it_adds_edits_and_removes(tmp_path):
    repo = _repo(
        tmp_path,
        {
            "mixed": {
                "tests/test_new.py": "def test_new():\n    pass\n",
                "tests/test_lib.py": None,
                "lib.py": "def f():\n    return 1  # same\n",
            },
            "loosen-test": LOOSEN_TEST,
        },
    )
    heads = {"mixed": "mixed", "loosen-test": "loosen-test"}
    deltas = git_oracle_deltas(repo, "main", heads)
    assert deltas["mixed"].added == ("tests/test_new.py",)
    assert deltas["mixed"].removed == ("tests/test_lib.py",)
    assert "lib.py" not in deltas["mixed"].kinds, "code is not oracle"
    assert deltas["loosen-test"].edited == ("tests/test_lib.py",)
    assert rewriters(deltas) == {"mixed", "loosen-test"}


def test_the_classifier_is_a_seam(tmp_path):
    repo = _repo(tmp_path, {"checks": {"checks/smoke.txt": "ok\n"}})
    assert not git_oracle_deltas(repo, "main", {"c": "checks"})["c"]

    def classify(path):
        return "test" if path.startswith("checks/") else default_oracle_classifier(path)

    delta = git_oracle_deltas(repo, "main", {"c": "checks"}, classify=classify)["c"]
    assert delta.added == ("checks/smoke.txt",)


# --- 2. the closure ----------------------------------------------------------


def test_closure_infers_no_pass_for_a_subset_leaving_out_a_rewriter():
    """Gates ``known``: ``{b, c}`` passing says nothing about ``{b}`` when c rewrote tests.

    Shown to gate: drop the ``rewrites_oracle`` condition in
    ``EvaluationLog.known`` and ``{b}`` reads as an inferred PASS.
    """
    log = EvaluationLog(MemoryLines(), rewrites_oracle={"c"})
    log.record(Evaluation(frozenset("bc"), Verdict.PASS))
    assert log.known(frozenset("b")).verdict is None
    assert log.known(frozenset("c")).verdict is Verdict.PASS, "c is still covered"
    log.record(Evaluation(frozenset("d"), Verdict.FAIL))
    assert log.known(frozenset("bcd")).verdict is Verdict.FAIL, "FAIL still goes up"


@pytest.fixture
def weakened(tmp_path):
    """``{break-f, loosen-test}``, analysed for real, the whole set tried first.

    Without ``decompose=False`` the two (which share no file) are searched as
    separate components, ``{break-f}`` fails alone, and FAIL-upward excludes
    the pair before it is tried: the safe answer, and not the one under test.
    """
    repo = _repo(tmp_path, {"break-f": BREAK_F, "loosen-test": LOOSEN_TEST})
    changes = branch_changes(repo, ["break-f", "loosen-test"], base="main")
    return analyze(
        repo,
        changes,
        base="main",
        validate=_validator(),
        log=EvaluationLog(MemoryLines()),
        worktree_root=str(tmp_path / "wt"),
        decompose=False,
    )


def test_analyze_pins_the_rewriters_so_the_closure_holds_back(weakened):
    """Gates the wiring: the analysis's log knows which changes rewrite tests.

    Shown to gate: drop ``rewrites_oracle=`` from ``log.pinned`` in
    ``analyze`` and ``{break-f}`` is inferred to pass from the passing pair.
    """
    assert weakened.maximal_sets == [frozenset({"break-f", "loosen-test"})]
    assert weakened.log.known(frozenset({"break-f"})).verdict is None


# --- 3. the guard ------------------------------------------------------------


def test_a_set_passing_only_under_a_weakened_test_is_flagged(weakened):
    """Gates the guard: the base's test_lib.py fails on break-f, loosen-test hides it.

    Shown to gate: skip ``guard(worktree, plan)`` in ``git_oracle`` and the
    plan reads as a clean pass.
    """
    (plan,) = weakened.merge_plan()
    assert plan["oracle_weakened"] == ["loosen-test"]
    assert plan["oracle_guard"]["restored"] == {"loosen-test": ["tests/test_lib.py"]}
    assert any(n.startswith("ORACLE WEAKENED") for n in weakened.notes)
    report = markdown_report(weakened)
    assert "ORACLE WEAKENED" in report and "the tests `loosen-test` rewrote" in report
    assert "oracle: tests ~1 (rewrites)" in report


def test_a_change_that_rewrites_its_own_contract_is_not_flagged(tmp_path):
    """The base's version is not used where it fails on the rewriter's own code.

    ``change-f`` makes ``f`` return 3 and updates the test to match: the base's
    test fails on ``change-f`` alone, so it guards nothing, and the pair with
    an unrelated change is a clean pass. Shown to gate: make ``guard_paths``
    keep every candidate, and the plan is flagged as weakened.
    """
    repo = _repo(
        tmp_path,
        {
            "change-f": {
                "lib.py": "def f():\n    return 3\n",
                "tests/test_lib.py": "from lib import f\n\n\ndef test_f():\n    assert f() == 3\n",
            },
            "docs": {"README.md": "hello\n"},
        },
    )
    analysis = analyze(
        repo,
        branch_changes(repo, ["change-f", "docs"], base="main"),
        base="main",
        validate=_validator(),
        log=EvaluationLog(MemoryLines()),
        worktree_root=str(tmp_path / "wt"),
    )
    (plan,) = analysis.merge_plan()
    assert plan["size"] == 2 and plan["oracle_weakened"] == []
    assert plan["oracle_guard"]["skipped"] == {"change-f": ["tests/test_lib.py"]}


def test_no_classifier_means_one_oracle_as_before(tmp_path):
    repo = _repo(tmp_path, {"break-f": BREAK_F, "loosen-test": LOOSEN_TEST})
    analysis = analyze(
        repo,
        branch_changes(repo, ["break-f", "loosen-test"], base="main"),
        base="main",
        validate=_validator(),
        log=EvaluationLog(MemoryLines()),
        worktree_root=str(tmp_path / "wt"),
        decompose=False,
        oracle_classifier=None,
    )
    (plan,) = analysis.merge_plan()
    assert plan["oracle_guard"] is None and not analysis.oracle_deltas


# --- 4. the direction --------------------------------------------------------

#: A change adding a test that checks only the base's code.
ADD_TEST = {
    "tests/test_double.py": "from lib import f\n\n\ndef test_double():\n    assert f() + f() == 2\n"
}
#: A change making f return 2, with its own test updated (a legitimate rewrite).
MOVE_F = {
    "lib.py": "def f():\n    return 2\n",
    "tests/test_lib.py": "from lib import f\n\n\ndef test_f():\n    assert f() == 2\n",
}


def _directed(tmp_path, branches):
    repo = _repo(tmp_path, branches)
    analysis = analyze(
        repo,
        branch_changes(repo, list(branches), base="main"),
        base="main",
        validate=_validator(),
        log=EvaluationLog(MemoryLines()),
        worktree_root=str(tmp_path / "wt"),
    )
    assert [sorted(c) for c in analysis.conflicts] == [sorted(branches)]
    return analysis


def test_a_conflict_names_whose_test_fails_on_whose_code(tmp_path):
    """add-test's new test fails on move-f's code: it passes on the base, fails on base+move-f.

    Shown to gate: return before ``probe_direction`` in ``direct_conflicts``
    and no direction is recorded.
    """
    analysis = _directed(tmp_path, {"add-test": ADD_TEST, "move-f": MOVE_F})
    (d,) = analysis.directions
    assert (d.owner, sorted(d.others), d.tests) == (
        "add-test",
        ["move-f"],
        ("tests/test_double.py",),
    )
    assert d.finding == "breaks", d
    assert "add-test's test fails on move-f's code" in markdown_report(analysis)
    assert "not a verdict on who is wrong" in d.reading


def test_a_test_that_needs_its_own_code_is_said_to(tmp_path):
    """The test calls code its own change adds, so base+other cannot judge it alone."""
    add_g = {
        "ext.py": "from lib import f\n\n\ndef g():\n    return f() + 1\n",
        "tests/test_ext.py": "from ext import g\n\n\ndef test_g():\n    assert g() == 2\n",
    }
    analysis = _directed(tmp_path, {"add-g": add_g, "move-f": MOVE_F})
    (d,) = analysis.directions
    assert d.owner == "add-g" and d.finding == "needs-owner", d


# --- what the adversarial review found ungated --------------------------------

import json

from mergeset.analysis import Analysis, note_oracle_rewrites
from mergeset.base import Change, OracleGuard, ValidationOutcome
from mergeset.oracle_delta import focused, oracle_delta, overlay


def test_a_guard_survives_the_trip_through_a_stored_log(weakened):
    """A persistent log reloads rows from JSON: the guard must come back with them."""
    row = weakened.log.exact(frozenset({"break-f", "loosen-test"}))
    again = Evaluation.from_jdict(json.loads(json.dumps(row.to_jdict())))
    assert again.oracle_guard == row.oracle_guard and again.oracle_guard.weakened_by


def test_a_pass_recorded_without_a_guard_is_guarded_on_the_next_run(tmp_path):
    """Gates ``guard_unguarded``: an unguarded cached PASS is not read as a clean one.

    Shown to gate: drop the ``guard_unguarded`` call in ``analyze`` and the
    second run's plan carries no guard (``oracle_unguarded`` instead).
    """
    repo = _repo(tmp_path, {"break-f": BREAK_F, "loosen-test": LOOSEN_TEST})
    changes = list(branch_changes(repo, ["break-f", "loosen-test"], base="main"))
    log = EvaluationLog(MemoryLines())
    kwargs = dict(
        base="main",
        validate=_validator(),
        log=log,
        worktree_root=str(tmp_path / "wt"),
        decompose=False,
    )
    analyze(repo, changes, oracle_classifier=None, **kwargs)
    (plan,) = analyze(repo, changes, **kwargs).merge_plan()
    assert plan["oracle_weakened"] == ["loosen-test"], plan
    assert not plan["oracle_unguarded"]


def _fabricated(rows, *, rewriters, maximal):
    log = EvaluationLog(MemoryLines(), rewrites_oracle=rewriters)
    for row in rows:
        log.record(row)
    ids = sorted({c for row in rows for c in row.subset})
    return Analysis(
        repo="r",
        base="main",
        base_sha="0" * 40,
        changes=[Change(id=c, head=c, base="main") for c in ids],
        maximal_sets=[frozenset(s) for s in maximal],
        log=log,
        oracle_deltas={
            c: oracle_delta([("M", p) for p in paths]) for c, paths in rewriters.items()
        },
    )


def test_a_weakened_plan_ranks_after_a_clean_one():
    """Shown to gate: drop ``bool(p["oracle_weakened"])`` from the sort key."""
    weak = OracleGuard(restored={"c": ("tests/test_x.py",)}, ok=False)
    held = OracleGuard(restored={"c": ("tests/test_x.py",)}, ok=True)
    analysis = _fabricated(
        [
            Evaluation(frozenset("ac"), Verdict.PASS, oracle_guard=weak),
            Evaluation(frozenset("bc"), Verdict.PASS, oracle_guard=held),
        ],
        rewriters={"c": ("tests/test_x.py",)},
        maximal=["ac", "bc"],
    )
    analysis.weights = {"a": 2.0, "b": 1.0, "c": 1.0}  # weakened {a, c} drops less
    plans = analysis.merge_plan()
    assert [p["changes"] for p in plans] == [["b", "c"], ["a", "c"]]
    assert plans[1]["oracle_weakened"] == ["c"]


def test_a_rewrite_explains_only_failures_of_the_tests_it_rewrote():
    """A rewrite of tests/test_x.py explains {b} failing test_x, not test_y.

    Shown to gate: the ORACLE REWRITE note (drop its loop in
    ``note_oracle_rewrites``) and the path check in ``_rewrite_explains``.
    """
    fails = lambda path: Evaluation(  # noqa: E731
        frozenset("b"),
        Verdict.FAIL,
        validation=ValidationOutcome(False, failing_tests=[f"{path}::t"]),
    )
    passes = Evaluation(frozenset("bc"), Verdict.PASS)
    analysis = _fabricated(
        [fails("tests/test_x.py"), passes],
        rewriters={"c": ("tests/test_x.py",)},
        maximal=["bc"],
    )
    assert analysis.log.monotonicity_violations() == []
    note_oracle_rewrites(analysis)
    assert any(n.startswith("ORACLE REWRITE") for n in analysis.notes)

    unrelated = _fabricated(
        [fails("tests/test_y.py"), passes],
        rewriters={"c": ("tests/test_x.py",)},
        maximal=["bc"],
    )
    assert unrelated.log.monotonicity_violations() == [
        (frozenset("bc"), frozenset("b"))
    ]


def test_the_base_version_of_an_added_conftest_is_no_conftest(tmp_path):
    """Shown to gate: make ``overlay`` skip paths the base lacks."""
    repo = _repo(tmp_path, {})
    base = run(repo, "rev-parse", "HEAD")
    with open(os.path.join(repo, "tests", "conftest.py"), "w") as f:
        f.write("import pytest\n")
    run(repo, "add", "-A")
    run(repo, "commit", "-qm", "adds a conftest")
    overlay(repo, base, ["tests/conftest.py", "tests/test_lib.py"])
    assert not os.path.exists(os.path.join(repo, "tests", "conftest.py"))
    assert os.path.exists(os.path.join(repo, "tests", "test_lib.py"))


def test_files_are_never_offered_as_test_ids_to_a_template():
    """``go test -run {tests}`` given file paths would run nothing and pass.

    Shown to gate: offer the paths as ``failing_tests`` to every validator.
    """
    kinds = {"tests/test_a.py": "test"}
    by_name = command_validation("make test", narrow="make test RUN={tests}")
    assert focused(by_name, ["tests/test_a.py"], kinds) is by_name
    by_file = command_validation("make test", narrow="make test FILES={files}")
    assert focused(by_file, ["tests/test_a.py"], kinds) is not by_file


def test_a_staged_validator_guards_only_the_overlaid_test_files(tmp_path):
    """The guard's run of a staged gate is its setup, then only the files it guards.

    A staged validator's ``narrow`` needs a real failure naming its stage, so a
    guard that asked only ``narrow`` ran the whole gate once per rewriting
    change and once more for the guard itself (hours on a slow gate). Shown to
    gate: drop the ``rerun`` branch from ``focused``.
    """
    from mergeset.validation import ValidationStage, flake_tolerant, staged_validation

    ran = tmp_path / "ran.txt"
    gate = flake_tolerant(
        staged_validation(
            [
                ValidationStage("setup", f"echo setup >> {ran}"),
                ValidationStage(
                    "gate",
                    f"echo whole-gate >> {ran}",
                    narrow=f"echo only {{files}} >> {ran}",
                ),
            ]
        ),
        retries=1,
    )
    paths = ["test/a.test.ts", "test/b.test.ts"]
    check = focused(gate, paths, {p: "test" for p in paths})
    assert check is not gate
    assert check(str(tmp_path)).ok
    # cmd's `echo x >> f` keeps the space before `>>`: compare stripped lines
    assert [line.strip() for line in ran.read_text().splitlines()][:2] == [
        "setup",
        "only test/a.test.ts test/b.test.ts",
    ]
    # a fixture among the paths affects tests it does not name: the whole gate
    assert focused(gate, [*paths, "test/helpers/h.ts"], {p: "test" for p in paths}) is gate


#: Stands for a JavaScript runner: it runs only ``.test.ts`` files, and given none of
#: them it fails, or passes when ``--passWithNoTests`` is among its arguments.
_JS_RUNNER = """
import sys
given = sys.argv[1:]
lenient = "--passWithNoTests" in given
files = [f for f in given if not f.startswith("--")]
if files and not any(f.endswith(".test.ts") for f in files):
    print("No test files found, exiting with code", 0 if lenient else 1)
    sys.exit(0 if lenient else 1)
"""


@pytest.mark.parametrize("option", ["", " --passWithNoTests"])
def test_another_runners_template_does_not_silence_the_guard(tmp_path, option):
    """The only template belongs to the JavaScript stage; the rewritten test is Python."""
    from mergeset.validation import ValidationStage, staged_validation

    js = py_command(tmp_path, "js", _JS_RUNNER) + option
    repo = _repo(tmp_path, {"break-f": BREAK_F, "loosen-test": LOOSEN_TEST})
    analysis = analyze(
        repo,
        list(branch_changes(repo, ["break-f", "loosen-test"], base="main")),
        base="main",
        validate=staged_validation(
            [
                ValidationStage("js", js, narrow=js + " {files}"),
                ValidationStage("py", _PYTEST),
            ]
        ),
        log=EvaluationLog(MemoryLines()),
        worktree_root=str(tmp_path / "wt"),
        decompose=False,
    )
    (plan,) = analysis.merge_plan()
    assert plan["oracle_weakened"] == ["loosen-test"], plan


def _judged(tmp_path, base, changes, validate):
    """The one plan for ``changes`` (``{name: files}``), merged on ``base``."""
    repo = _repo_of(tmp_path, base, changes)
    analysis = analyze(
        repo,
        list(branch_changes(repo, list(changes), base="main")),
        base="main",
        validate=validate,
        log=EvaluationLog(MemoryLines()),
        worktree_root=str(tmp_path / "wt"),
        decompose=False,
    )
    (plan,) = analysis.merge_plan()
    return plan, " ".join(analysis.notes)


def _repo_of(tmp_path, base, changes):
    repo = tmp_path / "judged"
    repo.mkdir()
    run(repo, "init", "-q", "-b", "main")
    run(repo, "config", "user.name", "T")
    run(repo, "config", "user.email", "t@example.com")

    def commit(files, message):
        for name, text in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text)
        run(repo, "add", "-A")
        run(repo, "commit", "-qm", message)

    commit(base, "base")
    for name, files in changes.items():
        run(repo, "checkout", "-q", "-b", name, "main")
        commit(files, name)
    run(repo, "checkout", "-q", "main")
    return str(repo)


_LIMIT = {
    "pytest.ini": "[pytest]\naddopts = -q\npythonpath = .\n",
    "core.py": "LIMIT = 10\n",
    "tests/test_core.py": "import core\ndef test_limit():\n    assert core.LIMIT == 10\n",
}
#: ``rewrites`` loosens the test, and needs ``breaks`` to pass at all.
_NEEDS_THE_OTHER = {
    "rewrites": {
        "tests/test_core.py": "import core\ndef test_limit():\n    assert core.LIMIT > 0\n",
        "tests/test_new.py": "import core\ndef test_new():\n    assert core.NEW\n",
    },
    "breaks": {"core.py": "LIMIT = 3\nNEW = 1\n"},
}


@pytest.mark.parametrize("retries", [0, 1])
def test_a_quiet_pytest_still_guards_a_change_that_needs_another(
    tmp_path, monkeypatch, retries
):
    """``addopts = -q`` and ours make ``-qq``: pytest then prints no count at all."""
    from mergeset.validation import flake_tolerant, pytest_validation

    here = os.path.dirname(sys.executable)  # `pytest` itself must be found
    monkeypatch.setenv("PATH", here + os.pathsep + os.environ["PATH"])
    validate = pytest_validation()
    if retries:
        validate = flake_tolerant(validate, retries=retries)
    plan, notes = _judged(tmp_path, _LIMIT, _NEEDS_THE_OTHER, validate)
    assert plan["oracle_weakened"] == ["rewrites"]
    assert plan["oracle_guard"]["unjudged"] == {}
    assert "NOT GUARDED" not in notes


def test_a_change_that_fails_alone_is_still_guarded_by_the_full_check(tmp_path):
    """No narrower check here: what fails on the change alone is the change itself."""
    from mergeset.validation import command_validation

    plan, notes = _judged(
        tmp_path, _LIMIT, _NEEDS_THE_OTHER, command_validation(_PYTEST)
    )
    assert plan["oracle_weakened"] == ["rewrites"]
    assert plan["oracle_guard"]["unjudged"] == {"rewrites": ["tests/test_core.py"]}
    assert "could not be judged" in notes


def test_a_failure_that_is_not_theirs_drops_no_path():
    from mergeset.oracle_delta import guard_paths

    kinds = {"tests/test_a.py": "test", "tests/conftest.py": "config"}
    for alone, kept in [(False, tuple(kinds)), (True, ())]:
        asked = []

        def passes_alone():
            asked.append(1)
            return alone

        keep, skipped = guard_paths(
            lambda paths: ValidationOutcome(False),
            list(kinds),
            kinds,
            passes_alone=passes_alone,
        )
        assert keep == kept and set(keep) | set(skipped) == set(kinds)
        assert len(asked) == 1


@pytest.mark.parametrize(
    "printed, path, ran",
    [
        ("1 passed in 0.02s (0:00:02)", "tests/test_a.py", True),
        ("\x1b[32m\x1b[1m1 passed\x1b[0m\x1b[32m in 0.01s\x1b[0m", "tests/test_a.py", True),
        ("  5 passed (3.2s)", "tests/test_a.py", False),  # playwright
        ("Tests:       5 passed, 5 total", "tests/test_a.py", False),  # jest
        ("ok. 5 passed; 0 failed; finished in 0.00s", "tests/test_a.py", False),  # cargo
        ("types \u2713\n\nweb/src/a.test.ts\n  1:1 warning", "web/src/a.test.ts", False),
        ("PASS web/src/a.test.ts (5.2 s)", "web/src/a.test.ts", True),
        ("pkg test:  \u2713 |unit| src/a.test.ts (1 test)", "web/src/a.test.ts", True),
        (" \u2713 src/b.test.ts (1 test)", "src/b.test.ts", False),  # packages/b has one too
        (" \u2713 packages/b/src/b.test.ts (1 test)", "src/b.test.ts", False),
        ("vitest run src/b.test.ts\n  0 passing (1ms)", "src/b.test.ts", False),
        ("web:test: > vitest run src/a.test.ts\ndone", "web/src/a.test.ts", False),
        ("Ignored by config: web/src/a.test.ts", "web/src/a.test.ts", False),
        ("go test pkg/a_test.go\ntesting: warning: no tests to run", "pkg/a_test.go", False),
    ],
)
def test_only_a_result_shows_that_a_file_ran(tmp_path, printed, path, ran):
    from mergeset.oracle_delta import _ran

    files = ["web/src/a.test.ts", "src/b.test.ts", "packages/b/src/b.test.ts"]
    repo = _repo_of(tmp_path, dict.fromkeys(files, ""), {})
    outcome = ValidationOutcome(True, stdout_tail=printed)
    assert _ran(outcome, [path], repo) is ran


#: The whole suite, and a failure when both ``a.txt`` and ``b.txt`` are there.
_DEEP = """
import os, subprocess, sys
if os.path.exists("a.txt") and os.path.exists("b.txt"):
    print("FAILED deep::ab - x")
    sys.exit(1)
sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]))
"""


def test_what_the_screen_said_of_a_set_the_deep_tier_rejects_is_dropped(tmp_path):
    from mergeset.storage import artifact_mall
    from mergeset.tiers import Tier, analyze_tiered

    five = {k: v.replace("10", "5") for k, v in _LIMIT.items() if k != "pytest.ini"}
    changes = {"contract": five, "a": {"a.txt": "1"}, "b": {"b.txt": "1"}}
    repo = _repo_of(tmp_path, _LIMIT, changes)
    analysis = analyze_tiered(
        repo,
        list(branch_changes(repo, list(changes), base="main")),
        base="main",
        tiers=[
            Tier("unit", command_validation(_PYTEST)),
            Tier("deep", command_validation(py_command(tmp_path, "deep", _DEEP))),
        ],
        artifacts=artifact_mall(rootdir=str(tmp_path / "store")),
        decompose=False,
    ).analysis
    plans = analysis.merge_plan()
    assert {tuple(sorted(p["changes"])) for p in plans} == {
        ("a", "contract"),
        ("b", "contract"),
    }
    # Said of the two plans, and no longer of all three changes together. Nothing
    # could be restored, which is not the same as a guard that showed nothing.
    said = [n for n in analysis.notes if n.startswith("ORACLE NOT GUARDED")]
    assert len(said) == 2 and not any("'a', 'b'" in n for n in said)
    assert not any(p["oracle_unguarded"] for p in plans)


def test_a_pass_whose_guard_showed_nothing_is_not_a_guarded_plan():
    """An old row of a deeper tier: nothing runs it again."""
    written_before = {"restored": {"c": ["tests/test_x.py"]}, "ok": True}
    guard = OracleGuard.from_jdict(written_before)
    for guard, unguarded in [(guard, True), (replace(guard, shown=True), False)]:
        analysis = _fabricated(
            [Evaluation(frozenset("bc"), Verdict.PASS, oracle_guard=guard)],
            rewriters={"c": ("tests/test_x.py",)},
            maximal=[frozenset("bc")],
        )
        (plan,) = analysis.merge_plan()
        assert plan["oracle_unguarded"] is unguarded


def test_a_guard_that_did_not_show_its_tests_ran_is_run_again(weakened):
    """A row from before that was asked: its guard may have run nothing."""
    from mergeset.analysis import guard_unguarded

    both = frozenset({"break-f", "loosen-test"})
    row = weakened.log.exact(both)
    assert row.oracle_guard.shown
    asked = []

    def oracle(subset):
        asked.append(subset)
        return row

    for guard, again in [
        (replace(row.oracle_guard, ok=True), []),
        (replace(row.oracle_guard, ok=True, shown=False), [both]),
        (replace(row.oracle_guard, ok=False, shown=False), []),
    ]:
        weakened.log.record(replace(row, oracle_guard=guard))
        asked.clear()
        guard_unguarded(weakened, weakened.log, oracle)
        assert asked == again


def test_a_set_with_nothing_to_guard_it_says_so():
    guard = OracleGuard(skipped={"c": ("tests/test_x.py",)}, shown=True)
    analysis = _fabricated(
        [Evaluation(frozenset("bc"), Verdict.PASS, oracle_guard=guard)],
        rewriters={"c": ("tests/test_x.py",)},
        maximal=[frozenset("bc")],
    )
    note_oracle_rewrites(analysis)
    (note,) = [n for n in analysis.notes if n.startswith("ORACLE NOT GUARDED")]
    assert "tests/test_x.py" in note


def test_a_classifier_answering_outside_the_vocabulary_is_refused():
    with pytest.raises(ValueError, match="returned 'tests'"):
        oracle_delta([("M", "t.py")], classify=lambda path: "tests")


def test_the_deepest_tier_guards_the_plan_it_vouches_for(tmp_path):
    """Gates the tier wiring: the confirming tier's rows carry the guard.

    Shown to gate: drop ``oracle_deltas=`` from ``_tier_oracle``, and the
    note names the unit tier alone.
    """
    from mergeset.tiers import Tier, analyze_tiered

    repo = _repo(tmp_path, {"break-f": BREAK_F, "loosen-test": LOOSEN_TEST})
    tiered = analyze_tiered(
        repo,
        list(branch_changes(repo, ["break-f", "loosen-test"], base="main")),
        tiers=[
            Tier("unit", _validator()),
            Tier(
                "full",
                command_validation(_PYTEST + " -ra", narrow=_PYTEST + " -ra {files}"),
            ),
        ],
        base="main",
        worktree_root=str(tmp_path / "wt"),
        decompose=False,
    )
    (plan,) = tiered.analysis.merge_plan()
    assert plan["oracle_weakened"] == ["loosen-test"], plan
    # both tiers found the same thing: said once, naming both
    (note,) = [n for n in tiered.analysis.notes if n.startswith("ORACLE WEAKENED")]
    assert "at tier `full`, `unit`" in note


@pytest.mark.parametrize("order", [("unit", "deep"), ("deep", "unit")])
def test_a_tier_that_does_not_run_the_rewritten_test_does_not_clear_the_plan(
    tmp_path, order
):
    """Only the unit tier runs the test that ``loosen-test`` rewrote (#145).

    Shown to gate: read the deepest tier's guard alone in ``merge_plan``, and with the
    unit tier as the screen the plan is clean.
    """
    from mergeset.tiers import Tier, analyze_tiered

    checks = {
        "unit": _validator(),
        "deep": command_validation(py_command(tmp_path, "deep", "print(1)\n")),
    }
    repo = _repo(tmp_path, {"break-f": BREAK_F, "loosen-test": LOOSEN_TEST})
    analysis = analyze_tiered(
        repo,
        list(branch_changes(repo, ["break-f", "loosen-test"], base="main")),
        tiers=[Tier(name, checks[name]) for name in order],
        base="main",
        worktree_root=str(tmp_path / "wt"),
        decompose=False,
    ).analysis
    (plan,) = analysis.merge_plan()
    assert len(plan["changes"]) == 2 and plan["verified"]
    guards = analysis.oracle_guards_of(frozenset(plan["changes"]))
    assert guards["deep"].ok  # it held, for a test it does not run
    assert plan["oracle_weakened"] == ["loosen-test"]
    assert [w["tiers"] for w in plan["oracle_weakenings"]] == [["unit"]]
    assert not plan["oracle_guard"]["ok"]
    (note,) = [n for n in analysis.notes if n.startswith("ORACLE WEAKENED")]
    assert "at tier `unit`" in note
    report = markdown_report(analysis)
    assert " — ORACLE WEAKENED" in report and "fails on this set at tier `unit`" in report


def _guarded_by_tier(guards, *, rewriters, also=()):
    """One plan, ``{b, c, d}``, that every tier passed: ``{tier: its guard}``.

    Given ``also=["bcd"]``, the set is an answer beside the plans instead."""
    rows = {
        tier: Evaluation(frozenset("bcd"), Verdict.PASS, oracle_guard=guard)
        for tier, guard in guards.items()
    }
    analysis = _fabricated(
        [next(iter(rows.values()))],
        rewriters=rewriters,
        maximal=[] if also else ["bcd"],
    )
    analysis.tier_logs = {
        tier: EvaluationLog(MemoryLines(), rewrites_oracle=rewriters) for tier in rows
    }
    for tier, row in rows.items():
        analysis.tier_logs[tier].record(row)
    note_oracle_rewrites(analysis, also=map(frozenset, also))
    return analysis


_TWO_REWRITERS = {"c": ("tests/test_x.py",), "d": ("e2e/test_y.py",)}


def test_two_tiers_can_each_find_a_test_that_was_weakened():
    restored = _TWO_REWRITERS
    analysis = _guarded_by_tier(
        {
            "unit": OracleGuard(restored, ok=False, failing_files=restored["c"]),
            "deep": OracleGuard(restored, ok=False, failing_files=restored["d"]),
        },
        rewriters=restored,
    )
    (plan,) = analysis.merge_plan()
    assert plan["oracle_weakened"] == ["c", "d"]
    assert plan["oracle_weakenings"] == [
        {"changes": ["d"], "paths": ["e2e/test_y.py"], "tiers": ["deep"]},
        {"changes": ["c"], "paths": ["tests/test_x.py"], "tiers": ["unit"]},
    ]
    said = [n for n in analysis.notes if n.startswith("ORACLE WEAKENED")]
    assert ["tests/test_x.py" in n for n in said] == [False, True]
    report = markdown_report(analysis)
    for who, tier in [("c", "unit"), ("d", "deep")]:
        (said,) = [x for x in report.splitlines() if f"the tests `{who}` rewrote" in x]
        assert f"fails on this set at tier `{tier}`" in said


@pytest.mark.parametrize("unit_guard", [None, OracleGuard(_TWO_REWRITERS, ok=True)])
def test_a_tier_that_was_not_guarded_is_not_covered_by_a_deeper_one(unit_guard):
    """The unit row is from before guards, or its guard never showed what it ran."""
    held = OracleGuard(_TWO_REWRITERS, ok=True, shown=True)
    guards = {"unit": unit_guard, "deep": held}
    (plan,) = _guarded_by_tier(guards, rewriters=_TWO_REWRITERS).merge_plan()
    assert plan["oracle_unguarded"] and not plan["oracle_weakened"]
    guards["unit"] = held
    (plan,) = _guarded_by_tier(guards, rewriters=_TWO_REWRITERS).merge_plan()
    assert not plan["oracle_unguarded"]


@pytest.mark.parametrize("shown", [True, False])  # an old row does not say
def test_the_tier_where_nothing_could_be_restored_is_named(shown):
    skipped = OracleGuard(skipped=_TWO_REWRITERS, shown=shown)
    held = OracleGuard(_TWO_REWRITERS, ok=True, shown=True)
    analysis = _guarded_by_tier(
        {"unit": skipped, "deep": held}, rewriters=_TWO_REWRITERS
    )
    (note,) = [n for n in analysis.notes if n.startswith("ORACLE NOT GUARDED")]
    assert "own code at tier `unit`." in note
    (plan,) = analysis.merge_plan()
    assert not plan["oracle_unguarded"]  # said once, by the note


def test_accepting_a_rewrite_does_not_hide_a_tier_that_was_not_guarded():
    failed = OracleGuard(
        _TWO_REWRITERS, ok=False, failing_files=_TWO_REWRITERS["c"], shown=True
    )
    analysis = _guarded_by_tier(
        {"unit": failed, "deep": None}, rewriters=_TWO_REWRITERS
    )
    (plan,) = analysis.merge_plan()
    assert plan["oracle_weakened"] == ["c"]
    assert plan["oracle_unguarded"] and plan["oracle_unguarded_at"] == ["deep"]
    assert "was not checked at tier `deep`." in markdown_report(analysis)
    # The plan says it: a note is for a set without one.
    assert not any("NOT GUARDED" in n for n in analysis.notes)


@pytest.mark.parametrize("unchecked", ["unit", "deep"])
def test_an_answer_without_a_plan_names_each_tier_that_did_not_check_it(unchecked):
    """Shown to gate: say the second note only when there is no first one."""
    skipped = OracleGuard(skipped=_TWO_REWRITERS)  # an old row: ``shown`` is not set
    guards = {"unit": skipped, "deep": skipped, unchecked: None}
    analysis = _guarded_by_tier(guards, rewriters=_TWO_REWRITERS, also=["bcd"])
    nothing, not_checked = [n for n in analysis.notes if "NOT GUARDED" in n]
    (other,) = {"unit", "deep"} - {unchecked}
    assert f"own code at tier `{other}`." in nothing
    assert f"was not checked at tier `{unchecked}`:" in not_checked


def test_the_html_report_is_given_what_its_two_flags_show():
    failed = OracleGuard(
        _TWO_REWRITERS, ok=False, failing_files=_TWO_REWRITERS["c"], shown=True
    )
    analysis = _guarded_by_tier(
        {"unit": failed, "deep": None}, rewriters=_TWO_REWRITERS
    )
    html = html_report(analysis)
    (plan,) = analysis.merge_plan()
    for key in ("oracle_weakenings", "oracle_unguarded_at"):
        assert plan[key] and json.dumps(plan[key]) in html
    assert "NOT GUARDED" in html and "atTiers(p.oracle_unguarded_at)" in html
    assert "p.oracle_weakenings.map(" in html and "atTiers(w.tiers)" in html


@pytest.mark.parametrize("tier", ["unit", "deep"])
def test_a_rewrite_is_said_whichever_tier_saw_the_smaller_set_fail(tier):
    """Shown to gate: read one log alone in ``note_oracle_rewrites``."""
    held = OracleGuard(_TWO_REWRITERS, ok=True, shown=True)
    analysis = _guarded_by_tier(
        {"unit": held, "deep": held}, rewriters=_TWO_REWRITERS
    )
    assert not any(n.startswith("ORACLE REWRITE") for n in analysis.notes)
    analysis.tier_logs[tier].record(Evaluation(frozenset("bc"), Verdict.FAIL))
    note_oracle_rewrites(analysis)
    (note,) = [n for n in analysis.notes if n.startswith("ORACLE REWRITE")]
    assert "('b', 'c') failed" in note


def test_an_answer_that_keeps_a_given_change_is_judged_too(tmp_path):
    """``must_include`` can recommend a set that is not maximal, so has no plan card.

    Shown to gate: call ``note_oracle_rewrites`` without ``also=``.
    """
    from mergeset.tiers import Tier, analyze_tiered

    changes = {
        "break-f": {**BREAK_F, "c.txt": "one\n"},
        "loosen-test": LOOSEN_TEST,
        "other": {"c.txt": "two\n"},
    }
    repo = _repo(tmp_path, changes)
    tiered = analyze_tiered(
        repo,
        list(branch_changes(repo, list(changes), base="main")),
        tiers=[Tier("unit", _validator()), Tier("deep", _validator())],
        base="main",
        worktree_root=str(tmp_path / "wt"),
        decompose=False,
        confirm_max_sets=1,
        weight=lambda c: 0.1 if c.id == "break-f" else 1.0,
        must_include=["break-f"],
    )
    best = tiered.best_including
    assert best == {"break-f", "loosen-test"}
    assert best not in tiered.analysis.maximal_sets
    (note,) = [n for n in tiered.analysis.notes if n.startswith("ORACLE WEAKENED")]
    assert "('break-f', 'loosen-test')" in note
