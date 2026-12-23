"""``analyze(at_once=)``: several sets are validated at the same time (i2mint/culpa#18)."""

import os
import signal
import threading
import time
from types import SimpleNamespace

import pytest

from conftest import py_command
from conftest import run as git
from mergeset import Change, analyze, cli, gitops
from mergeset.analysis import _answering_many, _fallback_sets, _run_vouched
from mergeset.base import (
    Evaluation,
    MergeOutcome,
    Stage,
    ValidationOutcome,
    Verdict,
)
from mergeset.log import EvaluationLog, MemoryLines
from mergeset.oracle import git_oracle
from mergeset.oracle_delta import git_oracle_deltas
from mergeset.together import run_together
from mergeset.validation import (
    KILL_GRACE_S,
    Stop,
    command_validation,
    ended_by,
    run_tree,
)
from test_oracle_delta import LOOSEN_TEST, _repo
from test_run_tree import _alive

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
        log_path=str(tmp_path / f"{name}.jsonl"),
        **{"decompose": False, **options},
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
def test_the_search_after_the_components_runs_several_too(eight, tmp_path):
    gauge = Gauge()
    result = _analyze(
        eight, tmp_path, "parts", validate=gauge, at_once=3, decompose=True
    )
    assert result.conflicts == [frozenset({"c2", "c5"})] and gauge.most > 1


def test_what_ran_is_recorded_as_it_finishes_and_a_guess_as_one():
    log = EvaluationLog(MemoryLines())
    a, b, c, d, e = (frozenset(x) for x in "abcde")
    conflict = MergeOutcome(ok=False, reason="conflict")

    def oracle(subset):
        if subset == d:
            while len(log.rows) < 4:
                assert time.monotonic() < limit, "nothing is recorded before the last"
                time.sleep(0.01)
            raise RuntimeError("the machine is out of memory")
        if subset == e:
            return Evaluation(subset, Verdict.FAIL, Stage.MERGE, conflict)
        return Evaluation(subset, Verdict.PASS if subset == c else Verdict.FAIL)

    limit = time.monotonic() + 30
    _, answer_many = _answering_many(None, oracle, log, green=frozenset(), at_once=5)
    with pytest.raises(RuntimeError, match="out of memory"):
        answer_many([a, b, c, d, e])
    # The search needs the first, and only might have needed the others; that two
    # changes conflict in the text is no guess.
    guessed = {row.subset: row.guessed for row in log.rows}
    assert guessed == {a: False, b: True, c: False, e: False}
    assert log.known(a | c).verdict is Verdict.FAIL
    assert log.known(b | c).verdict is None


def test_what_a_guess_that_failed_by_chance_still_says():
    a, ab, abc = frozenset("a"), frozenset("ab"), frozenset("abc")
    log = EvaluationLog(MemoryLines())
    log.record(Evaluation(ab, Verdict.FAIL, guessed=True))
    analysis = SimpleNamespace(notes=[], maximal_sets=[ab], conflicts=[], stacks={})
    # Nothing is run any more: a set that holds it is not recommended,
    assert _fallback_sets([abc], log, analysis, established=[]) == [] and analysis.notes
    # unless it failed inside a set that passed;
    other = EvaluationLog(MemoryLines(log.store))
    other.record(Evaluation(frozenset("abd"), Verdict.PASS))
    assert _fallback_sets([abc], other, analysis, established=[]) == [abc]
    # but where a run is possible, it is run again before it is believed.
    ran = []
    oracle = lambda s: ran.append(s) or Evaluation(s, Verdict.PASS)
    _run_vouched(analysis, log, oracle, a, may_run=lambda: False)
    assert ab not in analysis.maximal_sets and not ran
    analysis.maximal_sets = [ab]
    assert _run_vouched(analysis, log, oracle, a) == [] and ran == [ab]
    assert analysis.maximal_sets == [ab]


def test_a_guess_that_failed_inside_a_good_set_is_no_conflict():
    log = EvaluationLog(MemoryLines())
    for subset, guessed in ("ab", True), ("cd", False), ("ef", True):
        log.record(Evaluation(frozenset(subset), Verdict.FAIL, guessed=guessed))
    log.record(Evaluation(frozenset("abcd"), Verdict.PASS))
    minimal = set(log.minimal_failing_sets())
    assert minimal == {frozenset("cd"), frozenset("ef")}


@pytest.mark.parametrize("command", ["branches", "prs"])
def test_the_command_line_passes_it_on(eight, monkeypatch, command):
    asked = {}

    def analyze(*args, **options):
        asked.update(options)
        raise ValueError("stop here")

    monkeypatch.setattr(cli, "_analyze", analyze)
    monkeypatch.setattr(cli, "fetch_pull_requests", lambda *_, **__: [{"number": 1}])
    change = Change(id="c0", head="c0", base="main")
    monkeypatch.setattr(cli, "pr_changes", lambda *_, **__: [change])
    argv = ["branches", "c0"] if command == "branches" else ["prs", "o/r"]
    cli.main([*argv, "--repo", eight, "-b", "main", "--at-once", "3"])
    assert asked["at_once"] == 3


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


def test_two_sets_with_one_rewritten_test_judge_it_once(tmp_path):
    """Both pass at the same time, and both need the baseline of the change they share."""
    repo = _repo(tmp_path, {"loosen": LOOSEN_TEST, "a": {"a": "a"}, "b": {"b": "b"}})
    heads = {name: name for name in ("loosen", "a", "b")}
    judged = []
    oracle = git_oracle(
        repo,
        "main",
        [Change(id=c, head=c, base="main") for c in heads],
        validate=Gauge(),
        oracle_deltas=git_oracle_deltas(repo, "main", heads),
        on_event=lambda name, about: name == "oracle_baseline" and judged.append(about),
    )
    sets = [frozenset({"loosen", "a"}), frozenset({"loosen", "b"})]
    answers = dict(run_together(oracle, sets, at_once=2))
    assert all(answers[s].ok and answers[s].oracle_guard for s in sets)
    assert [about["change"] for about in judged] == ["loosen"]


def test_the_repository_is_written_by_one_at_a_time(eight, monkeypatch):
    """git's processes can trip over one another there: on Windows, two that write the
    same object; anywhere, a ``worktree prune`` and an ``add``."""
    writing, together = [], []
    real = gitops.git

    def watched(repo, *args, **options):
        if args[0] not in ("commit-tree", "worktree"):
            return real(repo, *args, **options)
        writing.append(args)
        together.append(len(writing))
        time.sleep(0.02)
        try:
            return real(repo, *args, **options)
        finally:
            writing.remove(args)

    monkeypatch.setattr(gitops, "git", watched)
    changes = [Change(id=c, head=c, base="main") for c in IDS]
    gauge = Gauge(2)  # long enough to meet, although each waits for its worktree
    oracle = git_oracle(eight, "main", changes, validate=gauge)
    sets = [frozenset(pair) for pair in zip(IDS[:4], IDS[4:])]
    assert all(e.ok for e in dict(run_together(oracle, sets, at_once=4)).values())
    assert gauge.most > 1 and set(together) == {1}


def test_one_that_raises_ends_the_others(tmp_path):
    started, asked = time.monotonic(), []
    slow = py_command(tmp_path, "slow", "import time; time.sleep(60)")

    def run(question):
        asked.append(question)
        if question == "raise":
            time.sleep(0.5)
            raise RuntimeError("no such program")
        return run_tree(slow, cwd=str(tmp_path), timeout=None, shell=True)

    with pytest.raises(RuntimeError, match="no such program"):
        dict(run_together(run, ["first", "raise", "not started"], at_once=2))
    assert time.monotonic() - started < 30
    assert sorted(asked) == ["first", "raise"]


def test_one_within_another_is_ended_too(tmp_path):
    slow = py_command(tmp_path, "slow", "import time; time.sleep(60)")
    started = time.monotonic()

    def run(question):
        if question == "raise":
            time.sleep(0.5)
            raise RuntimeError("no such program")
        tree = lambda _: run_tree(slow, cwd=str(tmp_path), timeout=None, shell=True)
        return dict(run_together(tree, [1, 2], at_once=2))

    with pytest.raises(RuntimeError, match="no such program"):
        dict(run_together(run, ["nested", "raise"], at_once=2))
    assert time.monotonic() - started < 30


def test_a_time_limit_holds_in_a_thread_too(tmp_path):
    code = "import time; print('before', flush=True); time.sleep(60)"
    slow = py_command(tmp_path, "slow", code)
    with ended_by(Stop()):
        out, _, timed_out = run_tree(slow, cwd=str(tmp_path), timeout=4, shell=True)
        assert timed_out and "before" in out
        assert run_tree("echo hi", cwd=str(tmp_path), timeout=None, shell=True)[1] == 0


@posix_only
@pytest.mark.parametrize("trap, interrupts", [("", 1), ("trap '' TERM; ", 2)])
def test_an_interrupt_ends_every_check(eight, tmp_path, trap, interrupts):
    """And one more, those that ignore the first signal, without their ten seconds."""
    pids = tmp_path / "pids"
    pids.mkdir()
    over, sent = threading.Event(), []

    def interrupt():
        deadline = time.monotonic() + 60
        while len(list(pids.iterdir())) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        for _ in range(interrupts):
            if not over.wait(1):
                sent.append(time.monotonic())
                os.kill(os.getpid(), signal.SIGINT)

    # The whole set fails at once; what the search runs next, together, hangs.
    slow = command_validation(
        f"test -e c0 -a -e c7 && exit 1; test -e c0 -o -e c7 || exit 0; {trap}"
        f"echo $$ > {pids}/$$; while :; do sleep 1; done",
        timeout=300,
    )
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    thread = threading.Thread(target=interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            thread.start()
            _analyze(eight, tmp_path, "cut", validate=slow, at_once=3)
        ended = time.monotonic()
    finally:
        over.set()
        thread.join()
        signal.signal(signal.SIGINT, before)
    running = [int(p.name) for p in pids.iterdir()]
    try:
        assert len(running) > 1, "the checks did not run together"
        assert ended - sent[-1] < KILL_GRACE_S - 2, "it waited for the whole grace"
        assert not any(map(_alive, running))
    finally:
        for pid in running:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    assert len(git(eight, "worktree", "list").splitlines()) == 1
