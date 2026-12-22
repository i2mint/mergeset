"""Input digests do not block on a FIFO, and a missing pytest is a refusal (#51)."""

import os
import shutil
import sys
import threading

import pytest

import mergeset.cli as cli
import mergeset.validation as validation
from mergeset.base import CapabilityError
from mergeset.validation import inputs_digest, pytest_validation

from conftest import py_command
from test_cli_tiers import _captured


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs POSIX FIFOs")
def test_a_file_replaced_by_a_fifo_between_stat_and_open_does_not_block(
    tmp_path, monkeypatch
):
    fifo = str(tmp_path / "input.py")
    os.mkfifo(fifo)
    regular = tmp_path / "other.py"
    regular.write_text("print(1)")
    real_stat = os.stat
    # What `stat` saw a moment before the swap: a regular file.
    monkeypatch.setattr(
        validation.os,
        "stat",
        lambda p, *a, **k: real_stat(regular if p == fifo else p, *a, **k),
    )
    result = {}
    worker = threading.Thread(
        target=lambda: result.update(inputs_digest([fifo], cache=None)), daemon=True
    )
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "opening the FIFO blocked"
    assert list(result.values()) == ["missing"]


def test_the_cache_key_is_the_opened_files_own_stat(tmp_path, monkeypatch):
    path = tmp_path / "check.py"
    path.write_text("print(1)")
    # Below zero, not zero: Windows' clock moves in steps of about 16 ms, so a file
    # written in the same step as its read is not *older* than that read.
    monkeypatch.setattr(validation, "RACY_SECONDS", -60.0)
    cache = {}
    inputs_digest([str(path)], cache=cache)
    (key,) = cache
    opened = os.stat(path)
    assert key[1:] == (
        opened.st_dev,
        opened.st_ino,
        opened.st_size,
        opened.st_mtime_ns,
        opened.st_ctime_ns,
    )


def test_the_default_cache_shows_by_name_in_a_signature():
    import inspect

    assert "FILE_DIGESTS" in str(inspect.signature(inputs_digest))
    assert "object object" not in str(inspect.signature(inputs_digest))


def test_a_missing_pytest_is_a_refusal_not_a_traceback(tmp_path):
    validate = pytest_validation(env={"PATH": str(tmp_path)})
    with pytest.raises(CapabilityError, match="pytest.*not on PATH"):
        validate(str(tmp_path))


def test_a_program_is_looked_up_on_the_path_the_check_is_given(tmp_path):
    """Windows would look on this process's own PATH."""
    here = os.path.dirname(sys.executable)
    program = os.path.basename(sys.executable)
    (found, flag) = validation._found_on_path([program, "-V"], {"PATH": here})
    assert os.path.dirname(found) == here and flag == "-V"
    with pytest.raises(FileNotFoundError):
        validation._found_on_path([program], {"PATH": str(tmp_path)})
    assert validation._found_on_path([sys.executable], {}) == [sys.executable]


@pytest.mark.skipif(os.name != "nt", reason="only Windows has .cmd programs")
def test_a_program_that_is_a_cmd_file_is_run_with_its_arguments_whole(tmp_path):
    bin_dir = tmp_path / "with space"
    bin_dir.mkdir()
    code = "import sys; print(repr(sys.argv[1:]))"
    record = py_command(tmp_path, "record", code)
    (bin_dir / "recorder.cmd").write_text(f"@{record} %*\n")
    arguments = ["-q", "t.py::a b", "t.py::c[x&y|z>w^2]", "back\\"]
    outcome = validation._run(
        ["recorder", *arguments],
        str(tmp_path),
        timeout=60,
        env={"Path": str(bin_dir)},  # Windows' own spelling
    )
    assert outcome.ok and outcome.stdout_tail.strip() == repr(arguments)


def test_a_vanished_worktree_is_still_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        validation._run(
            [sys.executable, "-c", "pass"],
            str(tmp_path / "gone"),
            timeout=None,
            env=None,
        )


def test_the_cli_refuses_when_pytest_is_missing(repo, tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if os.name == "nt":  # git needs what is installed beside it
        bin_dir = os.path.dirname(shutil.which("git"))
    else:
        (bin_dir / "git").symlink_to(shutil.which("git"))  # git yes, pytest no
    monkeypatch.setenv("PATH", str(bin_dir))
    # Hermetic: the user's global git config (LFS filters, a hooks path of
    # scripts that need tools missing from this PATH) must not break the worktree.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    out = cli.branches(["feat-b", "feat-d"], repo=repo, base="main")
    assert "cannot run yet" in str(out) and "pytest" in str(out)


def test_two_bare_tiers_are_refused_before_a_validator_is_built(repo, monkeypatch):
    _captured(monkeypatch)
    built = []
    monkeypatch.setattr(cli, "_validator", lambda **kw: built.append(kw))
    out = cli.branches(["feat-a"], repo=repo, base="main", tier=["unit", "e2e"])
    assert "Only one --tier can be a bare name" in str(out)
    assert built == []


@pytest.mark.parametrize("content", ["#!/gone/venv/bin/python\n", "no program\n"])
def test_an_installed_program_that_cannot_start_is_a_refusal(tmp_path, content):
    """A dead interpreter, or none. On Windows both are a file that is no program."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / ("pytest.exe" if os.name == "nt" else "pytest")
    script.write_text(content)
    script.chmod(0o755)
    validate = pytest_validation(env={"PATH": str(bin_dir)})
    with pytest.raises(CapabilityError, match="found but could not be started"):
        validate(str(tmp_path))


def test_the_pip_hint_is_only_for_pytest(tmp_path):
    with pytest.raises(CapabilityError) as caught:
        validation._run(
            ["act", "-j", "x"], str(tmp_path), timeout=None, env={"PATH": str(tmp_path)}
        )
    assert "pip install" not in str(caught.value)
