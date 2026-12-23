"""A result says no more than it knows: a search cut short, a failure seen on a guess."""

from dataclasses import replace

import pytest

from mergeset import Tier, analyze, analyze_tiered
from mergeset.base import Change, Evaluation, Verdict
from mergeset.cli import show_log
from mergeset.log import EvaluationLog
from mergeset.report import html_report, markdown_report
from mergeset.tiers import tier_lines
from mergeset.validation import command_validation
from test_batching import _analyze, _keys, four  # noqa: F401

CONFLICT = "test ! -e a || test ! -e c"


# --- a search whose budget ran out --------------------------------------------------------


@pytest.mark.parametrize("finished", [True, False])
def test_only_a_search_that_finished_says_that_nothing_is_good(
    four, tmp_path, finished
):  # noqa: F811
    result = _analyze(four, tmp_path, **({} if finished else {"max_evaluations": 0}))
    result.maximal_sets = []
    for page in (markdown_report(result), html_report(result)):
        assert ("Every candidate conflicts." in page) == finished
        assert ("this is not a finding." in page) != finished


def test_what_is_left_of_a_good_set_is_offered(four, tmp_path):  # noqa: F811
    """``{a, b}`` passed; then a's own CI went red. That ``{b}`` passes is known."""

    def result(ids, *, red=(), budget):
        changes = [
            Change(
                id=c, head=c, base="main", meta={"ci": "failure"} if c in red else {}
            )
            for c in ids
        ]
        return analyze(
            four,
            changes,
            base="main",
            validate=command_validation(CONFLICT),
            log_path=str(tmp_path / "log.jsonl"),
            max_evaluations=budget,
        )

    assert _keys(result("ab", budget=1).maximal_sets) == [("a", "b")]
    after = result("abd", red="a", budget=0)
    assert _keys(after.maximal_sets) == [("b",)] and not after.unverified_sets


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
