"""Running the risky changes alone first (i2mint/mergeset#75)."""

import os

import pytest

from mergeset import analyze
from mergeset.analysis import _try_risky_alone
from mergeset.base import Change, Evaluation, Verdict, set_key
from mergeset.validation import command_validation
from conftest import run


@pytest.fixture
def four(tmp_path):
    """Branches a-d off main; ``c`` fails on its own."""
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
    for branch in "abcd":
        run(path, "checkout", "-qb", branch, "main")
        commit(branch)
    run(path, "checkout", "-q", "main")
    return path


def _analyze(repo, tmp_path, **kwargs):
    return analyze(
        repo,
        [Change(id=c, head=c, base="main") for c in "abcd"],
        base="main",
        validate=command_validation("test ! -e c"),
        decompose=False,
        log_path=str(tmp_path / "log.jsonl"),
        **kwargs,
    )


def _sets(result):
    return [set_key(e.subset) for e in result.log if e.subset]


def test_the_risky_change_is_run_alone_first_and_saves_runs(four, tmp_path):
    plain = _analyze(four, tmp_path / "plain")
    risky = _analyze(four, tmp_path / "risk", risk=lambda c: 0.9 if c.id == "c" else 0)
    assert _sets(risky)[:2] == [("c",), ("c",)]  # the run and its confirmation
    assert [set_key(s) for s in risky.conflicts] == [("c",)]
    assert risky.maximal_sets == plain.maximal_sets
    assert len(_sets(risky)) < len(_sets(plain))
    assert any(n.startswith("risk: ran c alone") for n in risky.notes)


def test_a_risky_change_that_passes_stays_in_play(four, tmp_path):
    result = _analyze(four, tmp_path, risk=lambda c: 0.9 if c.id == "a" else 0)
    assert _sets(result)[0] == ("a",)
    assert [set_key(s) for s in result.maximal_sets] == [("a", "b", "d")]


def test_below_the_threshold_nothing_is_singled_out(four, tmp_path):
    result = _analyze(four, tmp_path, risk=lambda c: 0.2)
    assert _sets(result)[0] == ("a", "b", "c", "d")


def test_the_runs_alone_count_against_the_budget(four, tmp_path):
    result = _analyze(
        four, tmp_path, risk=lambda c: 1, max_evaluations=2, check_base=False
    )
    assert len(_sets(result)) == 2


def _answers(**verdicts):
    return lambda s: Evaluation(s, verdicts.get(next(iter(s)), Verdict.PASS))


def test_a_failure_that_does_not_repeat_is_a_flake():
    found = _try_risky_alone(
        _answers(a=Verdict.FAIL), ["a"], confirm=_answers(a=Verdict.PASS)
    )
    assert found.conflicts == [] and found.flakes == ["a"]
    assert any("SUSPECTED FLAKE" in n for n in found.notes())


def test_an_error_stops_and_says_what_was_not_run():
    found = _try_risky_alone(_answers(a=Verdict.ERROR), ["a", "b"])
    assert (found.asked, found.conflicts, found.unrun) == ([], [], ["a", "b"])


def test_a_stacked_change_is_not_run_alone(four, tmp_path):
    run(four, "checkout", "-qb", "top", "a")
    run(four, "commit", "-qm", "top", "--allow-empty")
    run(four, "checkout", "-q", "main")
    result = analyze(
        four,
        [
            Change(id="a", head="a", base="main", meta={"head_ref": "a"}),
            Change(id="top", head="top", base="main", meta={"base_ref": "a"}),
        ],
        base="main",
        validate=command_validation("true"),
        log_path=str(tmp_path / "log.jsonl"),
        risk=lambda c: 1,
    )
    assert any(n.startswith("risk: ran a alone") for n in result.notes)
