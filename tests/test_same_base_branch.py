"""Whether a pull request's own base is the branch merged onto: by name, not by ending.

A pull request made for ``main``, red there, was dropped from an analysis onto
``release-main``, since that text ends in ``main``.
"""

import pytest

from mergeset.analysis import analyze, green_ci_changes
from mergeset.base import Change
from mergeset.gitops import branch_names
from mergeset.validation import command_validation
from conftest import run


@pytest.fixture
def cloned(repo, tmp_path):
    """``repo`` with a local bare remote, and branches whose names end alike."""
    for branch in ("release-main", "team/main", "release/1.x"):
        run(repo, "branch", branch, "main")
    for remote in ("origin", "mirror/eu"):
        bare = str(tmp_path / remote.replace("/", "-"))
        run(repo, "init", "-q", "--bare", bare)
        run(repo, "remote", "add", remote, bare)
        run(repo, "push", "-q", remote, "--all")
        run(repo, "fetch", "-q", remote)
    run(repo, "tag", "v/main", "main")
    run(repo, "branch", "mirror/main", "main")  # a branch, though it looks like a remote's
    run(repo, "update-ref", "refs/remotes/mirror/main", "main")
    run(repo, "update-ref", "refs/remotes/gone/main", "main")  # no such remote now
    return repo


@pytest.mark.parametrize(
    "ref, names",
    [
        ("main", {"main"}),
        ("refs/heads/main", {"main"}),
        ("origin/main", {"main"}),
        ("refs/remotes/origin/main", {"main"}),
        ("origin/release/1.x", {"release/1.x"}),
        ("mirror/eu/main", {"main"}),
        ("release-main", {"release-main"}),
        ("origin/release-main", {"release-main"}),
        ("team/main", {"team/main"}),
        ("origin/team/main", {"team/main"}),
        ("mirror/main", {"mirror/main"}),
        ("gone/main", {"main"}),
        ("v/main", set()),  # a tag
        ("main~0", set()),
        ("HEAD", set()),  # a name for whatever is checked out
        ("origin", set()),
        ("nope/main", set()),
    ],
)
def test_the_branch_a_ref_names(cloned, ref, names):
    assert branch_names(cloned, ref) == names | {ref}


def _red_for_main(base):
    meta = {"base_ref": "main", "ci": "failure"}
    return [Change(id="b", head="feat-b", base=base, meta=meta)]


@pytest.mark.parametrize("base", ["release-main", "team/main", "origin/team/main"])
def test_a_red_ci_on_another_branch_excludes_nothing(cloned, base):
    result = analyze(
        cloned, _red_for_main(base), base=base, validate=command_validation("true")
    )
    assert result.maximal_sets == [frozenset("b")]
    assert any("is against `main`, not" in n for n in result.notes)


@pytest.mark.parametrize("base", ["main", "origin/main", "mirror/eu/main"])
def test_a_red_ci_on_the_same_branch_still_does(cloned, base):
    result = analyze(
        cloned, _red_for_main(base), base=base, validate=command_validation("true")
    )
    assert result.maximal_sets == [frozenset()]
    assert any("excluded for free" in n for n in result.notes)


@pytest.mark.parametrize(
    "base, taken", [("origin/main", {"b"}), ("release-main", set())]
)
def test_a_green_ci_answers_only_for_its_own_branch(cloned, base, taken):
    main, head = (run(cloned, "rev-parse", r) for r in ("main", "feat-b"))
    green = {"ci_green": True, "head_sha": head, "base_sha": main, "base_ref": "main"}
    found = green_ci_changes(
        cloned,
        [Change(id="b", head="feat-b", base=base, meta=green)],
        base=base,
        base_sha=main,
        head_shas={"b": head},
    )
    assert found == taken
