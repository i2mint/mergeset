"""A command validator's timeout ends the whole process tree, and the call returns.

``subprocess.run(shell=True, capture_output=True, timeout=)`` killed only the shell:
the gate's grandchildren ran on as orphans after the timeout.
"""

import os
import signal
import sys
import time

import pytest

from mergeset.validation import command_validation, run_tree

posix_only = pytest.mark.skipif(os.name != "posix", reason="process groups, POSIX")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers signal 0; ps says whether it is one.
    import subprocess

    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


def test_a_command_that_finishes_gives_its_output_and_code(tmp_path):
    script = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"
    out, code, timed_out = run_tree(
        [sys.executable, "-c", script], cwd=str(tmp_path), timeout=30
    )
    assert (code, timed_out) == (3, False)
    assert "out" in out and "err" in out


def test_a_command_reads_its_input(tmp_path):
    script = (
        "import sys; b = sys.stdin.buffer.read(); "
        "sys.stdout.buffer.write(b.replace(b'\\r', b'').upper())"
    )
    out, _, _ = run_tree(
        [sys.executable, "-c", script],
        cwd=str(tmp_path),
        timeout=30,
        input="a\nb \u00e9\u6f22\n",
        encoding="utf-8",
    )
    assert out == "A\nB \u00e9\u6f22\n"


@posix_only
def test_a_timeout_returns_though_a_grandchild_holds_the_pipe(tmp_path):
    pid_file = tmp_path / "child.pid"
    # The shell waits on a background child that inherited stdout: the shape of
    # `npm run gate` starting a preview server.
    command = f"sleep 300 & echo $! > {pid_file}; wait"
    started = time.monotonic()
    out, code, timed_out = run_tree(
        command, cwd=str(tmp_path), timeout=1, shell=True, grace=2
    )
    elapsed = time.monotonic() - started
    assert timed_out and code == -1
    assert elapsed < 1 + 2 * 2 + 3
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while _alive(child) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(child), "the grandchild outlived the timeout"


_STUBBORN = "trap '' TERM; echo $$ > {}; while :; do sleep 1; done"


@posix_only
@pytest.mark.parametrize(
    "command, timeout, interrupts",
    [
        ("sleep 300 & echo $! > {}; wait", 120, 1),
        # One that ignores the first signal is killed at once by another Ctrl-C.
        (_STUBBORN, 120, 2),
        # Also while a run that timed out is being ended.
        (_STUBBORN, 1, 1),
    ],
)
def test_an_interrupt_ends_what_was_running(tmp_path, command, timeout, interrupts):
    """It runs in a session of its own, which the terminal's Ctrl-C does not reach."""
    pid_file = tmp_path / "child.pid"
    left = [interrupts]

    def interrupt(*_):
        left[0] -= 1
        if left[0]:
            signal.setitimer(signal.ITIMER_REAL, 1.5)
        raise KeyboardInterrupt

    before = signal.signal(signal.SIGALRM, interrupt)
    signal.setitimer(signal.ITIMER_REAL, 2.5)
    started = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt):
            run_tree(
                command.format(pid_file),
                cwd=str(tmp_path),
                timeout=timeout,
                shell=True,
                grace=60,
            )
        assert time.monotonic() - started < 50, "it waited for the whole grace"
        child = int(pid_file.read_text())
        deadline = time.monotonic() + 5
        while _alive(child) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not _alive(child), "the command outlived the interrupt"
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass


@posix_only
def test_a_grandchild_that_ignores_sigterm_is_killed(tmp_path):
    pid_file = tmp_path / "child.pid"
    command = f"sh -c 'trap \"\" TERM; echo $$ > {pid_file}; while :; do sleep 1; done' & wait"
    out, code, timed_out = run_tree(
        command, cwd=str(tmp_path), timeout=1, shell=True, grace=1
    )
    assert timed_out
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while _alive(child) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(child)


@posix_only
def test_a_descendant_that_left_the_group_does_not_hold_the_call(tmp_path):
    pid_file = tmp_path / "escaped.pid"
    # A new session of its own escapes the group's signals, and keeps stdout open.
    escape = (
        "import os, time, sys; os.setsid(); print('partial', flush=True); "
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    )
    command = f'python3 -c "{escape}" & wait'
    started = time.monotonic()
    try:
        out, code, timed_out = run_tree(
            command, cwd=str(tmp_path), timeout=1, shell=True, grace=1
        )
        assert timed_out
        assert time.monotonic() - started < 1 + 2 * 1 + 3
        assert "partial" in out  # what was read before the call gave up is kept
    finally:
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), 9)
            except ProcessLookupError:
                pass


@posix_only
def test_command_validation_times_out_as_a_failed_run(tmp_path):
    validate = command_validation("sleep 300 & wait", timeout=1)
    started = time.monotonic()
    outcome = validate(str(tmp_path))
    assert time.monotonic() - started < 30
    assert not outcome.ok and outcome.returncode == -1
    assert "timed out after 1s" in outcome.stdout_tail
