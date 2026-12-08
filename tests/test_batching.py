"""Searching in batches, then validating them together (i2mint/mergeset#73)."""

import os

import pytest

from mergeset import analyze
from mergeset.base import Change, set_key
from mergeset.validation import command_validation
from conftest import run


@pytest.fixture
def four(tmp_path):
    """Branches a-d off main; ``a`` and ``c`` pass alone and fail together."""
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
        validate=command_validation("test ! -e a || test ! -e c"),
        decompose=False,
        log_path=str(tmp_path / "log.jsonl"),
        **kwargs,
    )


def _first_tried(result):
    """The first set the search asked about, after the base."""
    return next(set_key(e.subset) for e in result.log if e.subset)


def _keys(sets):
    return sorted(set_key(s) for s in sets)


@pytest.mark.parametrize("component_local", [False, True])
def test_a_conflict_across_batches_is_still_found(four, tmp_path, component_local):
    result = _analyze(four, tmp_path, batch_size=2, component_local=component_local)
    tried = {set_key(e.subset) for e in result.log}
    assert {("a", "b"), ("c", "d"), ("a", "b", "c", "d")} <= tried
    assert _keys(result.conflicts) == [("a", "c")]
    assert _keys(result.maximal_sets) == [("a", "b", "d"), ("b", "c", "d")]
    assert result.unverified_sets == []


def test_auto_takes_its_size_from_the_rate(four, tmp_path):
    result = _analyze(four, tmp_path, batch_size="auto", failure_rate=0.2)
    assert _first_tried(result) == ("a", "b")
    assert any("batches of 2" in n for n in result.notes)


def test_auto_with_nothing_measured_does_not_split(four, tmp_path):
    result = _analyze(four, tmp_path, batch_size="auto")
    assert _first_tried(result) == ("a", "b", "c", "d")
    assert any("no failure rate" in n for n in result.notes)


@pytest.mark.parametrize("bad", [0, -1, "many", True, 1.5])
def test_a_bad_batch_size_is_refused(four, tmp_path, bad):
    with pytest.raises(ValueError, match="batch_size"):
        _analyze(four, tmp_path, batch_size=bad)
