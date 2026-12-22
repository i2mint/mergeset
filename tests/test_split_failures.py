"""``analyze(split_failures=)``: several broken changes are looked for at once (#127)."""

from pathlib import Path

import pytest

from conftest import run
from mergeset import analyze
from mergeset.base import Change, ValidationOutcome
from mergeset.solve import split_culprits
from mergeset.storage import artifact_mall
from mergeset.tiers import Tier, analyze_tiered
from mergeset.validation import merge_only_validation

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


def _changes():
    names = [f"c{i:02d}" for i in range(16)]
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


def test_splitting_gives_the_same_answer_for_fewer_runs(many, tmp_path):
    split = _analyze(many, tmp_path, "on")
    one_by_one = _analyze(many, tmp_path, "off", split_failures=False)
    for analysis in (split, one_by_one):
        assert {next(iter(c)) for c in analysis.conflicts} == BROKEN
        assert analysis.maximal_sets == [frozenset(c.id for c in _changes()) - BROKEN]
    assert _runs(split) < _runs(one_by_one)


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


def test_a_strategy_of_ones_own_is_used(many, tmp_path):
    asked = []

    def spy(items, evaluate, **kwargs):
        asked.append(sorted(items))
        return split_culprits(items, evaluate, **kwargs)

    _analyze(many, tmp_path, "spy", split_failures=spy)
    assert len(asked) == 1 and len(asked[0]) == 15  # after the first culprit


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
    assert asked == [15] and kept == [frozenset(c.id for c in _changes()) - BROKEN]
    assert answer("off", split_failures=False) == (kept, [])
