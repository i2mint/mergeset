"""A green CI taken as a PASS of that change alone (i2mint/mergeset#78)."""

import os
from types import SimpleNamespace

import pytest

from mergeset import analyze
from mergeset.analysis import _run_vouched
from mergeset.base import Change, Evaluation, Verdict, set_key
from mergeset.log import EvaluationLog, MemoryLines
from mergeset.sources import pr_changes
from mergeset.validation import command_validation
from conftest import run


@pytest.fixture
def pair(tmp_path):
    """Branches a, b, c off main; ``a`` and ``b`` pass alone and fail together."""
    path = str(tmp_path / "repo")
    run(str(tmp_path), "init", "-q", "-b", "main", path)
    run(path, "config", "user.email", "t@example.com")
    run(path, "config", "user.name", "T")

    def commit(name):
        with open(os.path.join(path, name), "w") as f:
            f.write(name)
        run(path, "add", "-A")
        run(path, "commit", "-qm", name)

    commit("base")
    for branch in "abc":
        run(path, "checkout", "-qb", branch, "main")
        commit(branch)
    run(path, "checkout", "-q", "main")
    return path


def _changes(repo, **meta):
    return [
        Change(
            id=c,
            head=c,
            base="main",
            meta={
                "ci_green": True,
                "head_sha": run(repo, "rev-parse", c),
                "base_sha": run(repo, "rev-parse", "main"),
                **meta,
            },
        )
        for c in "abc"
    ]


def _analyze(repo, changes, *, check="test ! -e a || test ! -e b", **kwargs):
    result = analyze(
        repo,
        changes,
        base="main",
        validate=command_validation(check),
        decompose=False,
        confirm_conflicts=False,
        log_path=os.path.join(repo, "..", f"log-{len(os.listdir(repo + '/..'))}"),
        **kwargs,
    )
    singles = {set_key(e.subset) for e in result.log if len(e.subset) == 1}
    return result, singles


def test_green_singletons_are_not_run_and_not_logged(pair):
    plain, plain_singles = _analyze(pair, _changes(pair))
    trusted, singles = _analyze(pair, _changes(pair), trust_green_ci=True)
    assert plain_singles and singles == set()
    assert sorted(map(set_key, trusted.conflicts)) == [("a", "b")]
    assert sorted(map(set_key, trusted.maximal_sets)) == sorted(
        map(set_key, plain.maximal_sets)
    )
    assert trusted.unverified_sets == []
    assert any(n.startswith("trust_green_ci") for n in trusted.notes)


@pytest.mark.parametrize(
    "meta",
    [
        {"ci_green": False},
        {"head_sha": "0" * 40},
        {"base_ref": "release"},
        {"base_sha": "0" * 40},  # CI saw another base than the local ref
        {"base_sha": None},
    ],
)
def test_a_verdict_about_something_else_is_not_taken(pair, meta):
    _, singles = _analyze(pair, _changes(pair, **meta), trust_green_ci=True)
    assert singles


def test_a_head_behind_the_base_is_not_taken(pair):
    with open(os.path.join(pair, "later"), "w") as f:
        f.write("moved")
    run(pair, "add", "-A")
    run(pair, "commit", "-qm", "main moved on")
    _, singles = _analyze(pair, _changes(pair), trust_green_ci=True)
    assert singles


def test_a_required_check_must_have_succeeded(pair):
    changes = _changes(pair, ci_succeeded=("labeler",))
    _, singles = _analyze(pair, changes, trust_green_ci=["tests"])
    assert singles
    changes = _changes(pair, ci_succeeded=("labeler", "tests"))
    _, singles = _analyze(pair, changes, trust_green_ci=["tests"])
    assert not singles


def test_a_false_green_is_never_recommended(pair):
    """The forge says ``a`` passes; this validator says it does not."""
    result, _ = _analyze(pair, _changes(pair), check="test ! -e a", trust_green_ci=True)
    assert frozenset("a") not in result.maximal_sets
    assert any(n.startswith("CI DISAGREES") for n in result.notes)


def test_a_logged_failure_beats_a_green_ci(pair, tmp_path):
    kwargs = dict(
        base="main",
        validate=command_validation("test ! -e a"),
        decompose=False,
        log_path=str(tmp_path / "shared.jsonl"),
    )
    analyze(pair, _changes(pair), **kwargs)
    again = analyze(pair, _changes(pair), trust_green_ci=True, **kwargs)
    assert frozenset("a") not in again.maximal_sets
    assert not any(n.startswith("CI DISAGREES") for n in again.notes)


def test_a_change_that_rewrites_tests_is_run(pair):
    classify = lambda path: "test" if path == "a" else None
    run(pair, "checkout", "-q", "main")
    with open(os.path.join(pair, "a"), "w") as f:
        f.write("old test")
    run(pair, "add", "-A")
    run(pair, "commit", "-qm", "a test on main")
    for branch in "ab":
        run(pair, "checkout", "-q", branch)
        run(pair, "reset", "-q", "--hard", "main")
        with open(os.path.join(pair, "a" if branch == "a" else "b"), "w") as f:
            f.write("new")
        run(pair, "add", "-A")
        run(pair, "commit", "-qm", branch)
    run(pair, "checkout", "-q", "main")
    result, singles = _analyze(
        pair,
        _changes(pair),
        check="true",
        trust_green_ci=True,
        oracle_classifier=classify,
    )
    note = next(n for n in result.notes if n.startswith("trust_green_ci"))
    assert "for b on" in note


def test_pr_records_carry_what_the_trust_needs(pair):
    record = {
        "number": 1,
        "headRefName": "a",
        "headRefOid": "H",
        "baseRefName": "main",
        "baseRefOid": "B",
        "statusCheckRollup": [{"name": "tests", "conclusion": "SUCCESS"}],
    }
    (change,) = pr_changes(pair, [record])
    meta = change.meta
    assert (meta["head_sha"], meta["base_sha"]) == ("H", "B")
    assert meta["ci_green"] and meta["ci_succeeded"] == ("tests",)


def test_a_combination_of_vouched_changes_is_run_before_it_is_recommended(
    pair, tmp_path
):
    """``component_local`` combines per-component answers without a run."""
    result = analyze(
        pair,
        _changes(pair),
        base="main",
        validate=command_validation("test ! -e a"),
        trust_green_ci=True,
        component_local=True,
        log_path=str(tmp_path / "log.jsonl"),
    )
    assert not any("a" in s for s in result.maximal_sets)
    assert any(n.startswith("CI DISAGREES") for n in result.notes)


def _combined(repo, tmp_path, **kwargs):
    return analyze(
        repo,
        _changes(repo),
        base="main",
        validate=command_validation("test ! -e a"),
        trust_green_ci=True,
        component_local=True,
        log_path=str(tmp_path / "log.jsonl"),
        **kwargs,
    )


def test_only_the_failing_vouched_change_is_taken_out(pair, tmp_path):
    result = _combined(pair, tmp_path)
    assert [set_key(s) for s in result.maximal_sets] == [("b", "c")]
    assert frozenset("a") in result.conflicts
    assert not result.unverified_sets


def test_vouched_runs_stay_within_the_budget(pair, tmp_path):
    result = _combined(pair, tmp_path, max_evaluations=1)
    assert [set_key(s) for s in result.unverified_sets] == [("a", "b", "c")]
    assert len((tmp_path / "log.jsonl").read_text().splitlines()) <= 1  # runs made


def test_what_is_stacked_on_a_failing_change_leaves_with_it():
    """Ids longer than one character: ``stacks`` is child -> parent, both strings."""
    names = ("pr1", "pr2", "pr3")
    analysis = SimpleNamespace(
        maximal_sets=[frozenset(names)],
        stacks={"pr2": "pr1"},
        notes=[],
        conflicts=[],
    )
    log = EvaluationLog(MemoryLines())

    def oracle(subset):
        bad = "pr1" in subset
        return Evaluation(subset, Verdict.FAIL if bad else Verdict.PASS)

    assert _run_vouched(analysis, log, oracle, {"pr1", "pr3"}) == []
    assert analysis.maximal_sets == [frozenset({"pr3"})]


def _vouched(sets, vouched, fails, *, stacks=None, errors=(), may_run=lambda: True):
    """Run ``_run_vouched`` against an oracle: a set FAILs when it holds any of ``fails``
    (a tuple of changes that fail together) and ERRORs when it equals one of ``errors``."""
    analysis = SimpleNamespace(
        maximal_sets=[frozenset(s) for s in sets],
        stacks=stacks or {},
        notes=[],
        conflicts=[],
    )
    log = EvaluationLog(MemoryLines())

    def oracle(subset):
        if subset in [frozenset(e) for e in errors]:
            return Evaluation(subset, Verdict.ERROR)
        bad = any(set(group) <= subset for group in fails)
        return Evaluation(subset, Verdict.FAIL if bad else Verdict.PASS)

    unchecked = _run_vouched(analysis, log, oracle, set(vouched), may_run=may_run)
    return analysis, unchecked


def test_an_unreached_set_does_not_hide_a_set_that_was_run_and_passed():
    """The budget runs out on the larger set: the smaller one, which passed, stays."""
    import itertools

    runs = itertools.chain([True], itertools.repeat(False))
    analysis, unchecked = _vouched(
        [{"a", "b"}, {"a", "b", "c"}],
        {"a", "b", "c"},
        fails=[],
        may_run=lambda: next(runs),
    )
    keys = {set_key(s) for s in analysis.maximal_sets}
    assert ("a", "b") in keys and ("a", "b", "c") in keys
    assert [set_key(s) for s in unchecked] == [("a", "b", "c")]


def test_a_culprit_found_later_is_taken_out_of_an_earlier_unchecked_set():
    analysis, unchecked = _vouched(
        [{"a", "c"}, {"b", "c"}],
        {"a", "b", "c"},
        fails=[("c",)],
        errors=[{"a", "c"}],
    )
    assert all("c" not in s for s in analysis.maximal_sets + unchecked)
    assert frozenset({"c"}) in analysis.conflicts


def test_two_vouched_changes_that_fail_only_together_are_a_recorded_conflict():
    analysis, _ = _vouched([{"a", "b", "c"}], {"a", "b"}, fails=[("a", "b")])
    assert frozenset({"a", "b"}) in analysis.conflicts
    assert {set_key(s) for s in analysis.maximal_sets} == {("a", "c"), ("b", "c")}


def test_a_pair_conflict_found_later_leaves_an_unchecked_set_that_holds_it():
    analysis, unchecked = _vouched(
        [{"a", "b", "x"}, {"a", "b", "c"}],
        {"a", "b", "c", "x"},
        fails=[("a", "b")],
        errors=[{"a", "b", "x"}],
    )
    assert frozenset({"a", "b"}) in analysis.conflicts
    assert not any({"a", "b"} <= s for s in analysis.maximal_sets + unchecked)
