"""Input digests do not block on a FIFO, and a missing pytest is a refusal (#51)."""

import os
import re
import shutil
import subprocess
import sys
import sysconfig
import threading

import pytest

import mergeset.cli as cli
import mergeset.validation as validation
from mergeset.base import CapabilityError
from mergeset.oracle import claude_code_resolver
from mergeset.validation import act_validation, inputs_digest, pytest_validation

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


def test_windows_programs_are_looked_up_for_the_check_not_for_mergeset(
    tmp_path, monkeypatch
):
    """Windows, and ``shutil.which`` there, would look in mergeset's own folder first."""
    mine, check, tools = (tmp_path / name for name in ("mine", "check", "tools"))
    (tmp_path / "a folder" / "act.exe").mkdir(parents=True)
    for folder in (mine, check / "bin", tools):
        folder.mkdir(parents=True)
    for file in (
        mine / "act.exe",
        check / "act.com",
        check / "bin" / "act.cmd",
        tools / "act.py",
        tools / "act.bat",
        tools / "act.exe",
    ):
        file.write_text("")
    monkeypatch.chdir(mine)

    def found(program, *path):
        env = {"PATH": os.pathsep.join(map(str, path))}
        return validation._windows_program(program, env=env, cwd=str(check))

    assert found("act") is None
    # an empty entry is no folder, and a folder is no program
    assert found("act", "", tmp_path / "a folder", tools) == str(tools / "act.exe")
    assert found("act", f'"{tools}"') == str(tools / "act.exe")
    (tools / "ACT.EXE").write_text("")
    assert found("ACT.EXE", tools) == str(tools / "ACT.EXE")
    assert found("act.bat", tools) == str(tools / "act.bat")
    assert found("act.py", tools) is None, "not a program for Windows"
    # what is relative is relative to the check's folder, as on POSIX
    assert found("act", "bin", tools) == str(check / "bin" / "act.cmd")
    assert found("bin/act") == str(check / "bin" / "act.cmd")
    assert found("./act") == str(check / "act.com")
    assert found("./no-such-program") is None


def test_a_line_too_long_for_cmd_is_a_refusal_not_a_failing_check(tmp_path):
    (tmp_path / "pytest.bat").write_text("")
    run = dict(env={"PATH": str(tmp_path)}, cwd=str(tmp_path))
    line, in_shell = validation._windows_command(["pytest", "a.py"], **run)
    assert in_shell and line == f'"{tmp_path / "pytest.bat"}" a.py'
    # the second fits, but not with what the launcher puts before it
    for length in (9000, 7800):
        with pytest.raises(CapabilityError, match="command line has"):
            validation._windows_command(["pytest", "x" * length], **run)
    # a program that needs no shell takes four times as much
    (tmp_path / "pytest.exe").write_text("")
    validation._windows_command(["pytest", *["t.py::test_x"] * 700], **run)


only_windows = pytest.mark.skipif(os.name != "nt", reason="only Windows has .cmd files")


def _run_launcher(tmp_path, code, *arguments, timeout=60):
    """Run a ``.cmd`` file, in a folder with a space, that runs the Python ``code``."""
    bin_dir = tmp_path / "with space"
    bin_dir.mkdir()
    program = py_command(tmp_path, "launched", code)
    (bin_dir / "launcher.cmd").write_text(f"@{program} %*\n")
    env = {"Path": str(bin_dir)}  # Windows' own spelling
    cmd = ["launcher", *arguments]
    return validation._run(cmd, str(tmp_path), timeout=timeout, env=env)


@only_windows
def test_a_cmd_file_gets_its_arguments_whole(tmp_path):
    arguments = ["-q", "t.py::a b", "t.py::c[x&y|z>w^2]", "back\\"]
    code = "import sys; print(repr(sys.argv[1:]))"
    outcome = _run_launcher(tmp_path, code, *arguments)
    assert outcome.ok and outcome.stdout_tail.strip() == repr(arguments)


@only_windows
def test_a_cmd_file_that_fails_is_a_failing_check(tmp_path):
    outcome = _run_launcher(tmp_path, "import sys; sys.exit(3)")
    assert not outcome.ok and outcome.returncode == 3


@only_windows
def test_a_cmd_file_that_hangs_is_stopped_with_what_it_started(tmp_path):
    """`_run` returns once the output is closed, so what it started must be gone too."""
    outcome = _run_launcher(tmp_path, "import time; time.sleep(120)", timeout=5)
    assert not outcome.ok and "timed out" in outcome.stdout_tail
    assert outcome.duration < 60


@only_windows
def test_a_launcher_whose_program_is_gone_is_a_refusal(tmp_path):
    bin_dir = tmp_path / "bin"
    work = tmp_path / "work"
    for folder in (bin_dir, work):
        folder.mkdir()
    (bin_dir / "pytest.cmd").write_text('@"C:\\gone\\python.exe" -m pytest %*\n')
    validate = pytest_validation(env={"PATH": str(bin_dir)})
    with pytest.raises(CapabilityError, match="does not run.*Reinstall it"):
        validate(str(work))
    # One in the checked folder may be the changes' own doing: a failing check.
    shutil.copy(bin_dir / "pytest.cmd", work)
    assert not pytest_validation(env={"PATH": "."})(str(work)).ok


@only_windows
def test_the_pytest_exe_of_an_environment_whose_python_is_gone_is_a_refusal(tmp_path):
    installed = os.path.join(os.path.dirname(sys.executable), "pytest.exe")
    if not os.path.exists(installed):
        installed = os.path.join(sysconfig.get_path("scripts"), "pytest.exe")
    with open(installed, "rb") as f:
        launcher = f.read()
    # The launcher holds the path of its Python, uv's twice: one as long, not there.
    broken = re.sub(rb"(?i)python(?=w?\.exe)", b"nython", launcher)
    assert broken != launcher, installed
    bin_dir, work = tmp_path / "bin", tmp_path / "work"
    for folder in (bin_dir, work):
        folder.mkdir()
    program = bin_dir / "pytest.exe"
    program.write_bytes(broken)
    asked = validation.run_tree([str(program), "--version"], cwd=str(work), timeout=60)
    assert asked[1] != 0, f"it still runs: {asked}"
    with pytest.raises(CapabilityError, match="does not run") as caught:
        pytest_validation(env={"PATH": str(bin_dir)})(str(work))
    print(caught.value)


class _Windows:
    """``os`` as :mod:`mergeset.validation` sees it on Windows; the rest is this system's."""

    name = "nt"

    def __getattr__(self, attribute):
        return getattr(os, attribute)


def _launcher(tmp_path, monkeypatch, name, code):
    """A program ``name`` that runs ``code``, outside the checked folder ``work``; on
    other systems, looked up and judged as on Windows. Returns ``(PATH, work)``."""
    bin_dir, work = tmp_path / "bin", tmp_path / "work"
    for folder in (bin_dir, work):
        folder.mkdir()
    program = py_command(tmp_path, "launched", code)
    if os.name == "nt":
        (bin_dir / f"{name}.cmd").write_text(f"@{program} %*\n")
    else:
        monkeypatch.setattr(validation, "os", _Windows())
        (bin_dir / f"{name}.exe").write_text(f'#!/bin/sh\nexec {program} "$@"\n')
        (bin_dir / f"{name}.exe").chmod(0o755)
    return str(bin_dir), work


@pytest.mark.parametrize("name", ["pytest", "act"])
def test_a_launcher_that_says_the_same_whatever_it_is_asked_does_not_run(
    tmp_path, monkeypatch, name
):
    """As ``pytest.exe`` does: its message repeats the arguments it was given."""
    path, work = _launcher(
        tmp_path,
        monkeypatch,
        name,
        "import sys\n"
        "asked = ' '.join(f'\"{a}\"' for a in sys.argv[1:])\n"
        "sys.exit(f'Unable to create process using \"gone.exe\" {asked}: not found')\n",
    )
    monkeypatch.setattr(validation, "check_validation_capability", lambda *a, **k: None)
    validator = {"pytest": pytest_validation, "act": act_validation}[name]
    with pytest.raises(CapabilityError, match="does not run.*not found.*Reinstall it"):
        validator(env={"PATH": path})(str(work))


def test_a_program_that_needs_the_projects_folder_is_not_taken_for_a_broken_one(
    tmp_path, monkeypatch
):
    """``--version`` fails in an empty folder (a version manager's launcher, an option the
    project defines), and the check fails because of a change: a failing check."""
    path, work = _launcher(
        tmp_path,
        monkeypatch,
        "pytest",
        "import os, sys\n"
        "if not os.path.exists('.python-version'): sys.exit('no version is set')\n"
        "print('ImportError while loading conftest'); sys.exit(4)\n",
    )
    (work / ".python-version").write_text("3.12")
    outcome = pytest_validation(env={"PATH": path})(str(work))
    assert not outcome.ok and outcome.returncode == 4


@pytest.mark.parametrize(
    "code",
    [
        # The same words for a plugin that a change deleted, asked with the same options.
        "print('No module named plug'); sys.exit(1 if os.getenv('PYTEST_PLUGINS') else 0)",
        "print('No module named plug'); sys.exit(1 if os.getenv('PYTEST_ADDOPTS') else 0)",
        # A crash that says nothing is not known to be the launcher's.
        "sys.exit(1 if '--version' in sys.argv else 139)",
    ],
)
def test_only_the_same_failure_with_nothing_of_the_project_is_the_launchers(
    tmp_path, monkeypatch, code
):
    path, work = _launcher(tmp_path, monkeypatch, "pytest", f"import os, sys\n{code}\n")
    env = {"PATH": path, "PYTEST_PLUGINS": "plug", "PYTEST_ADDOPTS": "-p plug"}
    assert not pytest_validation(env=env)(str(work)).ok


@only_windows
def test_a_check_that_fails_and_names_no_test_is_still_a_failing_check(tmp_path):
    bin_dir, work = tmp_path / "bin", tmp_path / "work"
    for folder in (bin_dir, work):
        folder.mkdir()
    program = py_command(
        tmp_path, "launched", "import sys; sys.exit('--version' not in sys.argv)"
    )
    (bin_dir / "pytest.cmd").write_text(f"@{program} %*\n")
    outcome = pytest_validation(env={"PATH": str(bin_dir)})(str(work))
    assert not outcome.ok and outcome.returncode == 1


@only_windows
def test_a_claude_installed_by_npm_gets_the_whole_policy(tmp_path, monkeypatch):
    """Gates #138: npm installs ``claude.cmd``, which Python does not find as ``claude``."""
    got = tmp_path / "got.txt"
    program = py_command(
        tmp_path,
        "claude_stub",
        f"import sys; open({str(got)!r}, 'wb').write(sys.stdin.buffer.read()); "
        "print(sys.argv[1:], 'UNRESOLVED')",
    )
    bin_dir = tmp_path / "npm"
    bin_dir.mkdir()
    (bin_dir / "claude.cmd").write_text(f"@{program} %*\n")
    path = os.pathsep.join([str(bin_dir), os.environ["PATH"]])
    monkeypatch.setenv("PATH", path)
    resolved, said = claude_code_resolver()(str(tmp_path), ["caf\u00e9.txt"])
    assert not resolved and "['-p'] UNRESOLVED" in said
    prompt = got.read_bytes().decode("utf-8")
    assert "POLICY" in prompt and 'Conflicted files: ["caf\u00e9.txt"]' in prompt


def _resolver_stub(tmp_path, monkeypatch, code):
    """The resolver's ``command``: a program that runs ``code``, found by its name."""
    program = py_command(tmp_path, "resolver_stub", code)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if os.name == "nt":
        (bin_dir / "resolver.cmd").write_text(f"@{program} %*\n")
    else:
        (bin_dir / "resolver").write_text(f'#!/bin/sh\nexec {program} "$@"\n')
        (bin_dir / "resolver").chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(bin_dir), os.environ["PATH"]]))
    return "resolver"


def test_the_resolver_is_asked_in_the_worktree_on_its_standard_input(
    tmp_path, monkeypatch
):
    got = tmp_path / "got.bin"
    command = _resolver_stub(
        tmp_path,
        monkeypatch,
        "import os, sys\n"
        f"open({str(got)!r}, 'wb').write(sys.stdin.buffer.read())\n"
        "print(sys.argv[1:], os.path.basename(os.getcwd()), 'UNRESOLVED')\n",
    )
    work = tmp_path / "work"
    work.mkdir()
    resolve = claude_code_resolver(command=command)
    resolved, said = resolve(str(work), ["caf\u00e9.txt", "caf\udce9.txt"])
    assert not resolved and "['-p'] work UNRESOLVED" in said
    prompt = got.read_bytes()
    assert b"POLICY" in prompt and "caf\u00e9.txt".encode() in prompt
    assert b"caf\xe9.txt" in prompt  # a name that is not UTF-8, as it is on the disk


def test_a_resolver_that_hangs_is_a_timeout_not_a_refusal_to_resolve(
    tmp_path, monkeypatch
):
    """A refusal is recorded as a failing set, and answers later runs (ADR 0036)."""
    command = _resolver_stub(
        tmp_path,
        monkeypatch,
        "import time; print('UNRESOLVED', flush=True); time.sleep(60)",
    )
    many = [f"folder/file-{n:05}.txt" for n in range(20_000)]  # more than a pipe holds
    with pytest.raises(subprocess.TimeoutExpired):
        claude_code_resolver(command=command, timeout=3)(str(tmp_path), many)


@only_windows
def test_a_shell_command_too_long_for_cmd_is_a_refusal(tmp_path):
    cmd = ["echo", "x" * 8200]
    with pytest.raises(CapabilityError, match="command line has"):
        validation._run(cmd, str(tmp_path), timeout=60, env=None, shell=True)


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
