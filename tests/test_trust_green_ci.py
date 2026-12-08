"""A green CI taken as a PASS of that change alone (i2mint/mergeset#78)."""

import os

import pytest

from mergeset import analyze
from mergeset.base import Change, set_key
from mergeset.validation import command_validation
from conftest import run


@pytest.fixture
def pair(tmp_path):
    """Two branches off main that pass alone and fail together."""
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
    for branch in "ab":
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
            meta={"ci_green": True, "head_sha": run(repo, "rev-parse", c), **meta},
        )
        for c in "ab"
    ]


def _analyze(repo, changes, **kwargs):
    ran = []
    result = analyze(
        repo,
        changes,
        base="main",
        validate=command_validation("test ! -e a || test ! -e b"),
        decompose=False,
        confirm_conflicts=False,
        log_path=os.path.join(repo, "..", f"log-{len(os.listdir(repo + '/..'))}"),
        on_event=lambda name, p: name == "evaluation" and ran.append(p),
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
    assert any("Taken from the forge's CI" in n for n in trusted.notes)


@pytest.mark.parametrize(
    "meta",
    [{"ci_green": False}, {"head_sha": "0" * 40}, {"base_ref": "release"}],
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
