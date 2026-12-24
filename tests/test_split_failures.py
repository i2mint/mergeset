"""``analyze(split_failures=)``: several broken changes are looked for at once (#127)."""

import inspect
import threading
import time
from functools import partial
from pathlib import Path

import pytest

from culpa.split import Split

from conftest import py_command, run
from mergeset import analyze
from mergeset.base import Change, Evaluation, ValidationOutcome, Verdict
from mergeset.history import FailFirst
from mergeset.analysis import _answering_many, _every_set_needed
from mergeset.log import EvaluationLog, MemoryLines
from mergeset.solve import as_split, split_culprits, two_round_split
from mergeset.storage import artifact_mall
from mergeset.tiers import Tier, analyze_tiered
from mergeset.validation import command_validation, merge_only_validation

BROKEN = {"c02", "c05", "c06", "c11", "c13"}


@pytest.fixture(scope="module")
def many(tmp_path_factory):
    """A repository with 16 one-file branches, those of ``BROKEN`` marked as such."""
    path = str(tmp_path_factory.mktemp("many"))
    run(path, "init", "-q", "-b", "main")
    run(path, "config", "user.email", "t@example.com")
    run(path, "config", "user.name", "T")
    run(path, "commit", "-q", "--allow-empty", "-m", "base")
    for i in range(16):
        name = f"c{i:02d}"
        run(path, "checkout", "-q", "-b", name, "main")
        Path(path, "src").mkdir(exist_ok=True)
        Path(path, "src", f"{name}.py").write_text(
            "broken" if name in BROKEN else "fine"
        )
        run(path, "add", "-A")
        run(path, "commit", "-qm", name)
    run(path, "checkout", "-q", "main")
    return path


def _validate(worktree, *, failing_files=()):
    """Fails when a broken change is in, and names ``failing_files``."""
    texts = [Path(worktree, name).read_text() for name in _changed(worktree)]
    return ValidationOutcome(ok="broken" not in texts, failing_files=failing_files)


def _changed(worktree):
    return [f"src/{f.name}" for f in sorted(Path(worktree, "src").glob("*.py"))]


def _changes(names=tuple(f"c{i:02d}" for i in range(16))):
    return [Change(id=n, head=n, base="main") for n in names]


def _analyze(repo, tmp_path, name, **kwargs):
    return analyze(
        repo,
        _changes(),
        base="main",
        validate=kwargs.pop("validate", _validate),
        log_path=str(tmp_path / f"{name}.jsonl"),
        decompose=False,
        **kwargs,
    )


def _runs(analysis):
    return sum(state.evaluations for state in analysis.searches)


def test_splitting_gives_the_same_answer_for_fewer_runs(many, tmp_path, request):
    split = _analyze(many, tmp_path, "on")  # the one search here with every real merge
    request.getfixturevalue("merges_by_copying")
    one_by_one = _analyze(many, tmp_path, "off", split_failures=False)
    for analysis in (split, one_by_one):
        assert {next(iter(c)) for c in analysis.conflicts} == BROKEN
        assert analysis.maximal_sets == [frozenset(c.id for c in _changes()) - BROKEN]
    assert _runs(split) < _runs(one_by_one)


@pytest.mark.usefixtures("merges_by_copying")
def test_a_failure_that_names_its_suspects_is_not_split(many, tmp_path):
    def names_the_file(worktree):
        guilty = [f for f in _changed(worktree) if Path(f).stem in BROKEN]
        return _validate(worktree, failing_files=guilty)

    def refuse(*args, **kwargs):
        raise AssertionError("split")

    analysis = _analyze(
        many, tmp_path, "named", validate=names_the_file, split_failures=refuse
    )
    assert {next(iter(c)) for c in analysis.conflicts} == BROKEN


@pytest.mark.usefixtures("merges_by_copying")
def test_a_strategy_of_ones_own_is_used(many, tmp_path):
    asked = []

    def spy(items, evaluate, **kwargs):
        asked.append(sorted(items))
        return split_culprits(items, evaluate, **kwargs)

    _analyze(many, tmp_path, "spy", split_failures=spy)
    assert len(asked) == 1 and len(asked[0]) == 14  # after the second culprit


@pytest.mark.usefixtures("merges_by_copying")
def test_the_deeper_tiers_split_too(many, tmp_path):
    def answer(name, **kwargs):
        asked = []

        def spy(items, evaluate, **options):
            asked.append(len(items))
            return split_culprits(items, evaluate, **options)

        found = analyze_tiered(
            many,
            _changes(),
            base="main",
            tiers=[Tier("screen", merge_only_validation()), Tier("deep", _validate)],
            artifacts=artifact_mall(rootdir=str(tmp_path / name)),
            decompose=False,
            **({"split_failures": spy} if not kwargs else kwargs),
        )
        return found.maximal_sets, asked

    kept, asked = answer("spied")
    assert asked == [14] and kept == [frozenset(c.id for c in _changes()) - BROKEN]
    assert answer("off", split_failures=False) == (kept, [])


def _spy(asked):
    def spy(items, evaluate, **options):
        asked.append((sorted(items), options.get("risk")))
        return split_culprits(items, evaluate, **options)

    return spy


@pytest.mark.usefixtures("merges_by_copying")
def test_the_risks_reach_the_split(many, tmp_path):
    asked = []
    risk = {"c05": 0.3, "c00": None, "c03": float("nan"), "c01": 7}
    analysis = _analyze(
        many,
        tmp_path,
        "risk",
        split_failures=_spy(asked),
        risk=lambda change: risk.get(change.id),
        risk_threshold=8,
    )
    assert [r for _, r in asked] == [{"c05": 0.3, "c01": 1.0}]
    assert {next(iter(c)) for c in analysis.conflicts} == BROKEN


def test_a_set_with_a_change_that_rewrites_tests_is_not_split():
    asked = []
    split = as_split(_spy(asked), whole=frozenset({"b"}))
    refuse = lambda subset: pytest.fail("run")
    assert split(["a", "b"], refuse) == Split() and not asked


#: Enough for a split once two culprits are found, and few to merge.
FEW = ("c00", "c01", "c02", "c05", "c06", "c11")


@pytest.mark.usefixtures("merges_by_copying")
def test_a_few_changes_are_split(many, tmp_path):
    """What the rewriter below turns off."""
    asked = []
    options = dict(base="main", decompose=False, split_failures=_spy(asked))
    log = str(tmp_path / "few.jsonl")
    analyze(many, _changes(FEW), validate=_validate, log_path=log, **options)
    assert len(asked) == 1


@pytest.mark.parametrize("tiered", [False, True])
def test_a_rewriter_among_the_changes_keeps_the_search_one_at_a_time(
    many, tmp_path, tiered
):
    """`c00` rewrites a test of the base's, so no set holding it is cut up."""
    run(many, "checkout", "-q", "-B", "tested", "main")
    Path(many, "tests").mkdir(exist_ok=True)
    Path(many, "tests", "test_x.py").write_text("def test_x(): pass\n")
    run(many, "add", "-A")
    run(many, "commit", "-qm", "a test")
    run(many, "checkout", "-q", "-B", "rewriter", "tested")
    Path(many, "tests", "test_x.py").write_text("def test_x(): assert 1\n")
    run(many, "commit", "-qam", "rewrite it")
    run(many, "checkout", "-q", "main")
    asked = []
    changes = [Change(id="rewriter", head="rewriter", base="tested"), *_changes(FEW)]
    options = dict(base="tested", decompose=False, split_failures=_spy(asked))
    if tiered:
        found = analyze_tiered(
            many,
            changes,
            tiers=[Tier("screen", merge_only_validation()), Tier("deep", _validate)],
            artifacts=artifact_mall(rootdir=str(tmp_path / "tiers")),
            **options,
        )
        analysis = found.analysis
    else:
        analysis = analyze(
            many,
            changes,
            validate=_validate,
            log_path=str(tmp_path / "rewriter.jsonl"),
            **options,
        )
    assert {next(iter(c)) for c in analysis.conflicts} == BROKEN & set(FEW)
    assert not asked


@pytest.mark.usefixtures("merges_by_copying")
def test_fail_first_turns_the_default_off(many, tmp_path, monkeypatch):
    """Splitting saves failing runs, which the probe already makes cheap."""
    asked = []
    monkeypatch.setattr("mergeset.solve.split_culprits", _spy(asked))
    command = py_command(
        tmp_path,
        "check",
        "import pathlib, sys\n"
        "texts = [f.read_text() for f in pathlib.Path('src').glob('*.py')]\n"
        "sys.exit('broken' in texts)\n",
    )
    options = dict(validate=command_validation(command, narrow=command + " {files}"))
    _analyze(many, tmp_path, "default", **options)
    assert len(asked) == 1
    _analyze(many, tmp_path, "probed", fail_first=FailFirst(), **options)
    assert len(asked) == 1
    _analyze(many, tmp_path, "forced", fail_first=True, split_failures=True, **options)
    assert len(asked) == 2


def test_a_bad_value_is_refused_before_anything_runs(many, tmp_path):
    never = lambda worktree: pytest.fail("run")
    with pytest.raises(TypeError, match="split_failures is 'yes'"):
        _analyze(many, tmp_path, "bad", validate=never, split_failures="yes")


def test_a_risk_of_the_strategys_own_wins():
    mine = partial(split_culprits, risk={"a": 0.1})
    assert as_split(mine, risk={"a": 0.3}) is mine


@pytest.mark.usefixtures("merges_by_copying")
def test_with_several_at_once_the_split_runs_its_rounds_together(many, tmp_path):
    lock, running, most = threading.Lock(), [0], [0]
    asked = []

    def gauged(worktree):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.05)
        try:
            return _validate(worktree)
        finally:
            with lock:
                running[0] -= 1

    def spy(items, evaluate, *, evaluate_many=None, **options):
        # A splitter is given the batch oracle when it names `evaluate_many`.
        asked.append(evaluate_many)
        return two_round_split(items, evaluate, evaluate_many=evaluate_many, **options)

    many_at_once = _analyze(many, tmp_path, "batched", validate=gauged, at_once=4)
    alone = _analyze(
        many, tmp_path, "alone", split_failures=split_culprits, at_once=4
    )
    spied = _analyze(many, tmp_path, "spied", split_failures=spy, at_once=4)
    for analysis in (many_at_once, alone, spied):
        assert {next(iter(c)) for c in analysis.conflicts} == BROKEN
        assert analysis.maximal_sets == [frozenset(c.id for c in _changes()) - BROKEN]
    assert 1 < most[0] <= 4
    waits = sum(state.rounds for state in many_at_once.searches)
    assert waits < sum(state.rounds for state in alone.searches)
    assert asked and all(callable(evaluate_many) for evaluate_many in asked)


def test_a_change_left_whole_still_lets_the_split_run_its_rounds_together():
    splitting = as_split(None, in_batches=True, whole={"x"}, risk={"a": 0.3})
    named = inspect.signature(splitting).parameters.get("evaluate_many")
    assert named is not None and named.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


def test_on_is_the_two_rounds_when_the_search_runs_several_at_once():
    assert as_split(None, in_batches=True) is two_round_split
    assert as_split(True, in_batches=True) is two_round_split
    assert as_split(split_culprits, in_batches=True) is split_culprits
    assert as_split(None, in_batches=True, default=False) is None


def test_every_set_of_a_split_round_is_needed_and_none_a_guess():
    log = EvaluationLog(MemoryLines())
    a, b, c, d = (frozenset(x) for x in "abcd")
    _, answer_many = _answering_many(
        None,
        lambda subset: Evaluation(subset, Verdict.FAIL),
        log,
        green=frozenset(),
        at_once=3,
    )

    def split(items, evaluate, *, evaluate_many=None):
        return evaluate_many([a, b])

    splitting = _every_set_needed(split, answer_many)
    assert "evaluate_many" in inspect.signature(splitting).parameters
    splitting([], None, evaluate_many=answer_many)
    answer_many([c, d])  # outside the split, the second is a guess again
    guessed = {row.subset: row.guessed for row in log.rows}
    assert guessed == {a: False, b: False, c: False, d: True}
