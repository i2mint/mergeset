"""A result says no more than it knows: a search cut short, a failure seen on a guess."""

import os
from dataclasses import replace

import pytest

from mergeset import Tier, analyze, analyze_tiered
from mergeset.base import Change, Evaluation, Verdict
from mergeset.cli import show_log
from mergeset.log import EvaluationLog
from mergeset.report import html_report, markdown_report
from mergeset.tiers import tier_lines
from mergeset.validation import command_validation
from conftest import run
from test_batching import _analyze, _keys, four  # noqa: F401

CONFLICT = "test ! -e a || test ! -e c"


# --- a search whose budget ran out --------------------------------------------------------


NONE_IS_GOOD = "test ! -e a && test ! -e b && test ! -e c && test ! -e d"


def _changes(ids, *, red=()):
    """The changes ``ids``; the own CI of those in ``red`` failed."""
    return [
        Change(id=c, head=c, base="main", meta={"ci": "failure"} if c in red else {})
        for c in ids
    ]


def _pages(result):
    return markdown_report(result), html_report(result)


@pytest.mark.parametrize("decompose", [True, False])
@pytest.mark.parametrize("budget", [None, 0, 1, 3])
def test_only_a_search_that_finished_says_that_nothing_is_good(
    four, tmp_path, budget, decompose
):  # noqa: F811
    result = analyze(
        four,
        _changes("abcd"),
        base="main",
        validate=command_validation(NONE_IS_GOOD),
        log_path=str(tmp_path / "log.jsonl"),
        max_evaluations=budget,
        decompose=decompose,
    )
    assert not any(result.maximal_sets)
    for page in _pages(result):
        assert ("Every candidate conflicts." in page) == result.answered
        assert ("this is not a finding." in page) != result.answered
        assert "Plan 1" not in page.split("<script>")[0]
    assert result.answered or budget is not None


# x is what makes y pass, and both change one file: {x, y} passes, {y} would not.
X_FIXES_Y = "test ! -e y || test -e x"


@pytest.fixture
def x_fixes_y(four):  # noqa: F811
    for branch in "xy":
        run(four, "checkout", "-qb", branch, "main")
        for name, text in {branch: branch, "shared": "same"}.items():
            with open(os.path.join(four, name), "w") as f:
                f.write(text)
        run(four, "add", "-A")
        run(four, "commit", "-qm", branch)
    run(four, "checkout", "-q", "main")
    return four


@pytest.mark.parametrize("budget", [0, 1])
@pytest.mark.parametrize("tiered", [True, False])
def test_a_set_that_is_only_inferred_is_never_given_as_verified(
    x_fixes_y, tmp_path, tiered, budget
):
    def judge(red=(), **limit):
        given = dict(base="main", **limit)
        if tiered:
            tiers = [Tier("only", command_validation(X_FIXES_Y))]
            changes = _changes("xy", red=red)
            return analyze_tiered(x_fixes_y, changes, tiers=tiers, **given).analysis
        return analyze(
            x_fixes_y,
            _changes("xy", red=red),
            validate=command_validation(X_FIXES_Y),
            log_path=str(tmp_path / "log.jsonl"),
            component_local=True,
            **given,
        )

    first = judge()
    assert _keys(first.maximal_sets) == [("x", "y")] and not first.unverified_sets
    then = judge(red="x", max_evaluations=budget)
    assert set(then.unverified_sets) == {s for s in then.maximal_sets if s}


def test_a_set_that_ran_is_offered_before_one_that_is_inferred(four, tmp_path):  # noqa: F811
    given = dict(
        base="main",
        validate=command_validation("test ! -e b || test -e a"),
        log_path=str(tmp_path / "log.jsonl"),
    )
    analyze(four, _changes("d"), **given)
    analyze(four, _changes("ab"), max_evaluations=1, decompose=False, **given)
    result = analyze(four, _changes("abd", red="a"), max_evaluations=0, **given)
    assert _keys(result.maximal_sets) == [("d",)] and not result.unverified_sets


def test_what_passed_and_was_ruled_out_after_is_not_said_to_conflict(
    four,
    tmp_path,  # noqa: F811
):
    def green(name):
        head, base = (run(four, "rev-parse", r).strip() for r in (name, "main"))
        said = {"ci": "success", "ci_green": True, "ci_succeeded": ("tests",)}
        meta = {**said, "base_sha": base, "head_sha": head}
        return Change(id=name, head=name, base="main", meta=meta)

    two_pairs = "(test ! -e a || test ! -e b) && (test ! -e c || test ! -e d)"
    result = analyze(
        four,
        [green(c) for c in "abcd"],
        base="main",
        validate=command_validation(two_pairs),
        log_path=str(tmp_path / "log.jsonl"),
        trust_green_ci=True,
        component_local=True,
    )
    assert result.answered and not any(result.maximal_sets) and result.log.passing
    for page in _pages(result):
        assert "Every candidate conflicts." not in page
        assert "Some passed when they ran" in page


def test_a_base_that_fails_blames_no_change(four, tmp_path):  # noqa: F811
    result = analyze(
        four,
        _changes("ab"),
        base="main",
        validate=command_validation("false"),
        log_path=str(tmp_path / "log.jsonl"),
        base_failure="report",
    )
    for page in _pages(result):
        assert "the base fails by itself, so no change is blamed." in page
        assert "Every candidate conflicts." not in page


def test_a_page_with_a_plan_does_not_say_there_is_none(four, tmp_path):  # noqa: F811
    for page in _pages(_analyze(four, tmp_path)):
        assert "No good set" not in page and "No set was judged" not in page


@pytest.fixture
def rerun(four, tmp_path):  # noqa: F811
    """``rerun(ids, ...)``: an analysis of these changes over one log, by default with no
    budget: what it says then rests on the log."""

    def run(ids, *, red=(), check=CONFLICT, budget=0, **options):
        return analyze(
            four,
            _changes(ids, red=red),
            base="main",
            validate=command_validation(check),
            log_path=str(tmp_path / "log.jsonl"),
            max_evaluations=budget,
            **options,
        )

    return run


@pytest.mark.parametrize("decompose", [True, False])
def test_what_is_left_of_a_good_set_is_offered(rerun, decompose):
    """``{a, b, d}`` passed; then a's own CI went red. ``{b, d}`` is known to pass."""
    assert _keys(
        rerun("abd", budget=1, decompose=False, check="true").maximal_sets
    ) == [("a", "b", "d")]
    after = rerun("abd", red="a", decompose=decompose, check="true")
    assert _keys(after.maximal_sets) == [("b", "d")]
    assert _keys(after.unverified_sets) == [("b", "d")]  # no run of its own


def test_a_set_that_ran_is_offered_before_one_that_did_not(rerun):
    rerun("b", budget=None, check="true")
    rerun("abd", budget=1, decompose=False, check="true")
    after = rerun("abd", red="a", decompose=False, check="true")
    assert _keys(after.maximal_sets) == [("b",)] and not after.unverified_sets


@pytest.mark.parametrize("decompose", [True, False])
def test_what_is_left_is_not_offered_when_a_part_of_it_failed(rerun, decompose):
    """``a`` fixes ``b``: ``{a, b, d}`` passes, and ``{b}`` does not."""
    fixed = "test ! -e b || test -e a"
    rerun("abd", budget=1, decompose=False, check=fixed)
    rerun("b", budget=None, check=fixed)
    after = rerun("abd", red="a", decompose=decompose, check=fixed)
    assert not any("b" in s for s in after.maximal_sets)


def test_batches_that_were_not_combined_are_not_called_refuted(four, tmp_path):  # noqa: F811
    said = {}
    for budget in range(1, 7):
        (tmp_path / str(budget)).mkdir()
        result = _analyze(
            four, tmp_path / str(budget), max_evaluations=budget, batch_size=2
        )
        said[budget] = " ".join(result.notes)
    assert any("across the batches found no set in time" in n for n in said.values())
    assert not any("Every combined set was refuted" in n for n in said.values())


# --- a failure seen on a guess, inside a set that passed ------------------------------------


@pytest.fixture
def log_of(tmp_path):
    """``log_of(guessed)``: a log where ``a`` failed and ``{a, b}`` passed."""

    def make(*guessed, name="log"):
        path = str(tmp_path / f"{name}.jsonl")
        log = EvaluationLog(path)
        for on_a_guess in guessed:
            log.record(Evaluation(frozenset("a"), Verdict.FAIL, guessed=on_a_guess))
        log.record(Evaluation(frozenset("ab"), Verdict.PASS))
        return path

    return make


def test_show_log_tells_a_guess_from_a_contradiction(log_of):
    shown = show_log(log_path=log_of(True))
    assert "ran only on a guess" in shown and "monotonicity violation" not in shown
    shown = show_log(log_path=log_of(False, name="needed"))
    assert "! monotonicity violation" in shown and "on a guess" not in shown


def test_a_failure_seen_on_a_guess_and_again_when_needed_is_a_contradiction(log_of):
    for guessed in ((True, False), (False, True)):
        assert "! monotonicity" in show_log(
            log_path=log_of(*guessed, name=str(guessed))
        )


def test_the_statistics_count_a_guess_on_a_line_of_its_own(log_of):
    said = show_log(log_path=log_of(True), stats=True)
    assert "monotonicity violations: 0" in said
    assert "and 1 set(s) that failed only on a guess" in said
    said = show_log(log_path=log_of(False, name="needed"), stats=True)
    assert "monotonicity violations: 1" in said and "on a guess" not in said


@pytest.mark.parametrize("guessed", [True, False])
def test_a_tier_tells_a_guess_from_a_contradiction(four, tmp_path, guessed):  # noqa: F811
    """A row of the first tier's log that a later tier's passing set contradicts."""
    changes = [Change(id=c, head=c, base="main") for c in "ab"]
    tiers = [Tier(name, command_validation("true")) for name in ("screen", "deep")]
    analyze_tiered(four, changes, base="main", tiers=tiers)
    deep = EvaluationLog(tier_lines(four, "deep"))
    passed = deep.exact(frozenset("ab"))
    failed = {"subset": frozenset("a"), "heads": {"a": passed.heads["a"]}}
    deep.record(replace(passed, verdict=Verdict.FAIL, guessed=guessed, **failed))

    again = analyze_tiered(four, changes, base="main", tiers=tiers)
    notes = " ".join(again.analysis.notes)
    assert ("Tier `deep`: 1 set(s) that ran only on a guess" in notes) == guessed
    assert ("MONOTONICITY VIOLATION at tier `deep`" in notes) != guessed
    assert ("not fully trustworthy" in notes) != guessed


def test_a_pair_that_becomes_a_contradiction_at_a_later_tier_is_called_one(
    four, tmp_path
):  # noqa: F811
    """``a`` fails on a guess at the first tier, and again when the deeper one needs it."""
    needs_b = "(test ! -e a || test -e b)"
    tiers = [
        Tier(
            "screen", command_validation(f"{needs_b} && (test ! -e c || test ! -e d)")
        ),
        Tier("deep", command_validation("test ! -e a || test ! -e b")),
    ]
    found = analyze_tiered(
        four, _changes("abcd"), base="main", tiers=tiers, at_once=2, decompose=False
    )
    log = found.logs["screen"]
    real, guessed = log.violations_by_weight()
    notes = found.analysis.notes
    assert bool(real) == any("MONOTONICITY VIOLATION" in n for n in notes)
    assert bool(guessed) == any("ran only on a guess" in n for n in notes)
    assert real, "the deeper tier needed {a}, and it failed"
