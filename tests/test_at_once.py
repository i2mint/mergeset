"""``analyze(at_once=)``: several sets are validated at the same time (i2mint/culpa#18)."""

import os
import signal
import threading
import time

import pytest

from conftest import py_command
from conftest import run as git
from mergeset import Change, analyze
from mergeset.base import ValidationOutcome
from mergeset.together import run_together
from mergeset.validation import command_validation, ended_by, run_tree

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX signals")

IDS = [f"c{i}" for i in range(8)]


@pytest.fixture
def eight(tmp_path):
    """Eight branches off ``main``, each adding a file; c2 and c5 fail together."""
    root = tmp_path / "eight"
    root.mkdir()
    git(root, "init", "-q", "-b", "main", ".")
    git(root, "config", "user.email", "t@t")
    git(root, "config", "user.name", "t")
    (root / "base").write_text("x")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    for name in IDS:
        git(root, "checkout", "-qb", name, "main")
        (root / name).write_text(name)
        git(root, "add", "-A")
        git(root, "commit", "-qm", name)
    git(root, "checkout", "-q", "main")
    return str(root)


class Gauge:
    """A validator that counts how many of it run at the same time."""

    def __init__(self, seconds=0.2):
        self.seconds, self.running, self.most, self.runs = seconds, 0, 0, 0
        self.lock = threading.Lock()

    def __call__(self, worktree):
        with self.lock:
            self.running += 1
            self.runs += 1
            self.most = max(self.most, self.running)
        time.sleep(self.seconds)
        with self.lock:
            self.running -= 1
        here = set(os.listdir(worktree))
        return ValidationOutcome(ok=not {"c2", "c5"} <= here)


def _analyze(repo, tmp_path, name, **options):
    return analyze(
        repo,
        [Change(id=c, head=c, base="main") for c in IDS],
        base="main",
        decompose=False,
        log_path=str(tmp_path / f"{name}.jsonl"),
        **options,
    )


def _waits(analysis):
    return sum(state.rounds for state in analysis.searches)


def _runs(analysis):
    return sum(state.evaluations for state in analysis.searches)


def test_the_same_answer_for_fewer_waits(eight, tmp_path, request):
    alone, together = Gauge(0), Gauge()
    many = _analyze(eight, tmp_path, "many", validate=together, at_once=3)
    # No worktree is left behind (the other searches here do without).
    assert len(git(eight, "worktree", "list").splitlines()) == 1
    request.getfixturevalue("merges_by_copying")
    one = _analyze(eight, tmp_path, "one", validate=alone)
    assert set(many.maximal_sets) == set(one.maximal_sets)
    assert many.conflicts == one.conflicts == [frozenset({"c2", "c5"})]
    assert alone.most == 1 and 1 < together.most <= 3
    assert _waits(many) < _waits(one) == _runs(one) <= _runs(many)
    # Every run is a row of the log, and is not made again.
    assert len(many.log.rows) == together.runs
    assert any("at_once=3: the search took" in note for note in many.notes)
    again = Gauge(0)
    _analyze(eight, tmp_path, "many", validate=again, at_once=3, trust_unpinned=True)
    assert not again.runs


@pytest.mark.usefixtures("merges_by_copying")
@pytest.mark.parametrize(
    "option", [{"reuse_worktree": "wt"}, {"fail_first": True}, {"resolver": print}]
)
def test_one_at_a_time_where_two_would_meet(eight, tmp_path, option):
    if "reuse_worktree" in option:
        path = str(tmp_path / "wt")
        git(eight, "worktree", "add", "-q", "--detach", path, "main")
        option = {"reuse_worktree": path}
    gauge = Gauge(0)
    result = _analyze(eight, tmp_path, "one", validate=gauge, at_once=3, **option)
    assert gauge.most == 1
    assert any("validated one at a time" in note for note in result.notes)


def test_at_least_one(eight, tmp_path):
    with pytest.raises(ValueError, match="at_once is at least 1, not 0"):
        _analyze(eight, tmp_path, "none", at_once=0)


def test_one_that_raises_ends_the_others(tmp_path):
    started = time.monotonic()
    slow = py_command(tmp_path, "slow", "import time; time.sleep(60)")

    def run(command):
        if command == "raise":
            time.sleep(0.5)
            raise RuntimeError("no such program")
        return run_tree(slow, cwd=str(tmp_path), timeout=None, shell=True)

    with pytest.raises(RuntimeError, match="no such program"):
        dict(run_together(run, ["first", "raise", "never started"], at_once=2))
    assert time.monotonic() - started < 30


def test_a_time_limit_holds_in_a_thread_too(tmp_path):
    code = "import time; print('before', flush=True); time.sleep(60)"
    slow = py_command(tmp_path, "slow", code)
    with ended_by(threading.Event()):
        out, _, timed_out = run_tree(slow, cwd=str(tmp_path), timeout=4, shell=True)
        assert timed_out and "before" in out
        assert run_tree("echo hi", cwd=str(tmp_path), timeout=None, shell=True)[1] == 0


@posix_only
def test_an_interrupt_ends_every_check(eight, tmp_path):
    pids = tmp_path / "pids"
    pids.mkdir()

    def interrupt(*_):
        raise KeyboardInterrupt

    # The whole set fails at once; what the search runs next, together, hangs.
    slow = command_validation(
        f"test -e c0 -a -e c7 && exit 1; test -e c0 -o -e c7 || exit 0; "
        f"echo $$ > {pids}/$$; sleep 300"
    )
    before = signal.signal(signal.SIGALRM, interrupt)
    signal.setitimer(signal.ITIMER_REAL, 6)
    try:
        with pytest.raises(KeyboardInterrupt):
            _analyze(eight, tmp_path, "cut", validate=slow, at_once=3)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
    running = [int(p.name) for p in pids.iterdir()]
    assert len(running) > 1, "the checks did not run together"
    for pid in running:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    assert len(git(eight, "worktree", "list").splitlines()) == 1
