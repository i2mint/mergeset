"""The collision oracle: one change against the others in flight, on real repos."""

import os
import subprocess

import pytest

from mergeset.base import Change
from mergeset.collide import (
    CONFLICT,
    OTHER_BASE,
    OUT_OF_TIME,
    OVERLAP,
    STACKED,
    UNREADABLE,
    collisions,
    declared_overlaps,
    describe,
    pr_collisions,
    pr_number,
)
from conftest import run


def _write(repo, name, text):
    path = os.path.join(repo, name)
    os.makedirs(os.path.dirname(path) or repo, exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def _branch(repo, name, files, *, start="main"):
    run(repo, "checkout", "-q", "-b", name, start)
    for path, text in files.items():
        _write(repo, path, text)
    run(repo, "add", "-A")
    run(repo, "commit", "-qm", name)
    run(repo, "checkout", "-q", "main")
    return run(repo, "rev-parse", name)


TEN = "".join(f"line {i}\n" for i in range(1, 11))


def _edit(line, text):
    lines = TEN.splitlines(keepends=True)
    lines[line - 1] = text + "\n"
    return "".join(lines)


@pytest.fixture
def lanes(tmp_path):
    """main, and four lanes: two that conflict, one that shares a file cleanly,
    one that touches nothing the others touch."""
    repo = str(tmp_path / "lanes")
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    run(repo, "config", "user.email", "t@example.com")
    run(repo, "config", "user.name", "T")
    _write(repo, "app.py", TEN)
    _write(repo, "other.py", "x = 1\n")
    _write(repo, "README.md", "readme\n")
    run(repo, "add", "-A")
    run(repo, "commit", "-qm", "base")
    _branch(repo, "opened", {"app.py": _edit(2, "opened")})
    _branch(repo, "clash", {"app.py": _edit(2, "clash")})
    _branch(repo, "near", {"app.py": _edit(9, "near")})
    _branch(repo, "apart", {"other.py": "x = 2\n"})
    return repo


def _change(name, *, base="main", **meta):
    return Change(id=name, head=name, base=base, meta={"head_ref": name, **meta})


def test_a_textual_conflict_is_certain_and_names_the_file(lanes):
    report = collisions(lanes, _change("opened"), [_change("clash")])
    assert [(c.other, c.kind, c.files) for c in report.collisions] == [
        ("clash", CONFLICT, ("app.py",))
    ]
    assert report.base_conflict is None


def test_a_shared_file_that_merges_cleanly_may_interact(lanes):
    report = collisions(lanes, _change("opened"), [_change("near")])
    assert [(c.other, c.kind, c.files) for c in report.collisions] == [
        ("near", OVERLAP, ("app.py",))
    ]


def test_disjoint_changes_do_not_collide(lanes):
    report = collisions(lanes, _change("opened"), [_change("apart")])
    assert report.collisions == ()
    assert describe(report) == "opened collides with no other open change."


def test_conflicts_come_before_overlaps_and_the_change_itself_is_ignored(lanes):
    others = [_change(n) for n in ("near", "apart", "opened", "clash")]
    report = collisions(lanes, _change("opened"), others)
    assert [(c.other, c.kind) for c in report.collisions] == [
        ("clash", CONFLICT),
        ("near", OVERLAP),
    ]
    assert report.files == ("app.py",)
    text = describe(report)
    assert text.splitlines()[0].startswith("CONFLICT with clash on app.py")
    assert "may interact" in text.splitlines()[1]


def test_a_stale_other_change_does_not_manufacture_a_conflict(lanes):
    """The base moves on after the other lane was cut; chaining through the base
    keeps main's own commits from reading as a conflict (ADR 0013)."""
    _write(lanes, "README.md", "main moved on\n")
    run(lanes, "commit", "-qam", "main moves on")
    report = collisions(lanes, _change("opened"), [_change("apart")])
    assert report.collisions == ()


def test_a_change_that_cannot_merge_onto_its_base_reports_only_overlaps(lanes):
    _write(lanes, "app.py", _edit(2, "main took this line"))
    run(lanes, "commit", "-qam", "main edits line 2")
    report = collisions(lanes, _change("opened"), [_change("near")])
    assert report.base_conflict == ("app.py",)
    [only] = report.collisions
    assert only.kind == OVERLAP and "this change does not merge" in only.note
    assert "update it from the base first" in describe(report)


def test_an_other_change_that_cannot_merge_alone_is_never_blamed_with_a_conflict(lanes):
    _write(lanes, "app.py", _edit(9, "main took line 9"))
    run(lanes, "commit", "-qam", "main edits line 9")
    report = collisions(lanes, _change("opened"), [_change("near")])
    assert report.base_conflict is None
    [only] = report.collisions
    assert only.kind == OVERLAP and "it does not merge onto the base" in only.note


def test_stacked_changes_are_skipped_with_the_reason(lanes):
    _branch(lanes, "on-top", {"app.py": _edit(5, "on top")}, start="opened")
    upper = _change("on-top", base="opened", base_ref="opened")
    report = collisions(lanes, _change("opened"), [upper])
    assert report.collisions == () and report.skipped == {"on-top": STACKED}


def test_a_change_on_another_base_is_skipped(lanes):
    run(lanes, "branch", "release", "main")
    _write(lanes, "README.md", "main moved\n")
    run(lanes, "commit", "-qam", "main moves")
    report = collisions(lanes, _change("opened"), [_change("clash", base="release")])
    assert report.skipped == {"clash": OTHER_BASE}


def test_declared_files_find_the_lanes_already_touching_them(lanes):
    others = [_change(n) for n in ("clash", "near", "apart")]
    found = declared_overlaps(lanes, ["./app.py", " "], others)
    assert [(c.other, c.kind, c.files) for c in found] == [
        ("clash", OVERLAP, ("app.py",)),
        ("near", OVERLAP, ("app.py",)),
    ]


def _pr(number, branch, sha, **extra):
    return {
        "number": number,
        "title": f"t{number}",
        "headRefName": branch,
        "headRefOid": sha,
        "baseRefName": "main",
        "url": f"https://github.com/o/r/pull/{number}",
        **extra,
    }


def test_pr_collisions_reads_open_prs_by_their_head_sha(lanes):
    prs = [
        _pr(1, "opened", run(lanes, "rev-parse", "opened")),
        _pr(2, "clash", run(lanes, "rev-parse", "clash")),
        _pr(3, "near", run(lanes, "rev-parse", "near")),
    ]
    # No `origin` remote here: the PR's base is named origin/main, so give one.
    run(lanes, "update-ref", "refs/remotes/origin/main", "main")
    report = pr_collisions(
        "o/r",
        "https://github.com/o/r/pull/1",
        repo=lanes,
        fetch=False,
        pull_requests=prs,
    )
    assert [(c.meta["number"], c.kind) for c in report.collisions] == [
        (2, CONFLICT),
        (3, OVERLAP),
    ]
    assert "CONFLICT with #2 (t2) on app.py." in describe(report)
    assert report.to_jdict()["collisions"][0]["meta"]["url"].endswith("/pull/2")


def test_pr_collisions_fetches_heads_it_does_not_have(lanes, tmp_path):
    clone = str(tmp_path / "clone")
    subprocess.run(
        ["git", "clone", "-q", "--branch", "main", "--single-branch", lanes, clone],
        check=True,
    )
    # A merge writes a commit object, and a CI runner has no global identity.
    run(clone, "config", "user.email", "t@example.com")
    run(clone, "config", "user.name", "T")
    # The PR refs a forge keeps: refs/pull/N/head on the remote.
    run(lanes, "update-ref", "refs/pull/2/head", "clash")
    run(lanes, "update-ref", "refs/pull/1/head", "opened")
    prs = [
        _pr(1, "opened", run(lanes, "rev-parse", "opened")),
        _pr(2, "clash", run(lanes, "rev-parse", "clash")),
    ]
    report = pr_collisions("o/r", 1, repo=clone, pull_requests=prs)
    assert [(c.meta["number"], c.kind) for c in report.collisions] == [(2, CONFLICT)]
    assert "refs/pull" not in run(clone, "for-each-ref"), (
        "no local ref is written for a PR head"
    )


def test_pr_number_refuses_what_is_not_one():
    with pytest.raises(ValueError):
        pr_number("main")


def test_an_other_change_that_cannot_be_read_is_skipped_and_the_rest_stands(lanes):
    gone = Change(id="gone", head="0" * 40, base="main")
    report = collisions(lanes, _change("opened"), [gone, _change("clash")])
    assert report.skipped == {"gone": UNREADABLE}
    assert [c.other for c in report.conflicts] == ["clash"]


def test_a_spent_budget_skips_what_it_left_no_time_for(lanes):
    report = collisions(lanes, _change("opened"), [_change("clash")], deadline=0.0)
    assert report.collisions == () and report.skipped == {"clash": OUT_OF_TIME}


def test_the_caller_s_head_beats_a_forge_that_has_not_caught_up(lanes):
    """A push resolved the conflict; GitHub's headRefOid still names the old commit."""
    resolved = _branch(lanes, "resolved", {"app.py": _edit(2, "clash")}, start="opened")
    stale = run(lanes, "rev-parse", "opened")
    prs = [
        _pr(1, "opened", stale),
        _pr(2, "clash", run(lanes, "rev-parse", "clash")),
    ]
    run(lanes, "update-ref", "refs/remotes/origin/main", "main")
    before = pr_collisions("o/r", 1, repo=lanes, fetch=False, pull_requests=prs)
    after = pr_collisions(
        "o/r", 1, repo=lanes, fetch=False, pull_requests=prs, head=resolved
    )
    assert [c.kind for c in before.collisions] == [CONFLICT]
    assert [c.kind for c in after.collisions] == [OVERLAP]


def test_the_base_is_read_from_the_named_remote(lanes):
    prs = [
        _pr(1, "opened", run(lanes, "rev-parse", "opened")),
        _pr(2, "clash", run(lanes, "rev-parse", "clash")),
    ]
    run(lanes, "update-ref", "refs/remotes/upstream/main", "main")
    report = pr_collisions(
        "o/r", 1, repo=lanes, fetch=False, pull_requests=prs, remote="upstream"
    )
    assert [c.kind for c in report.collisions] == [CONFLICT]
