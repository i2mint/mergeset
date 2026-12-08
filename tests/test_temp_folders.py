"""An evaluation leaves nothing behind in the temporary directory."""

import tempfile

import pytest

from mergeset.gitops import merged_worktree
from mergeset.oracle import _new_worktree, _remove_worktree


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def test_a_merged_worktree_leaves_no_folder(repo, scratch):
    with merged_worktree(repo, "main", [("a", "feat-a")]) as (path, outcome):
        assert outcome.ok and path.startswith(str(scratch))
    assert list(scratch.iterdir()) == []


def test_a_kept_worktree_stays(repo, scratch):
    with merged_worktree(repo, "main", [("a", "feat-a")], keep=True) as (path, _):
        pass
    assert len(list(scratch.iterdir())) == 1


def test_a_caller_s_root_is_not_removed(repo, scratch, tmp_path):
    root = tmp_path / "mine"
    with merged_worktree(repo, "main", [("a", "feat-a")], root=str(root)):
        pass
    assert root.is_dir()


def test_an_assisted_worktree_leaves_no_folder(repo, scratch):
    _remove_worktree(repo, _new_worktree(repo, "main", None))
    assert list(scratch.iterdir()) == []
