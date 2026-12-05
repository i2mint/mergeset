"""mergeset.stats: the statistics of an evaluation log (i2mint/mergeset#77)."""

import json

import pytest

from mergeset import cli
from mergeset.base import (
    Evaluation,
    StageRun,
    Stage,
    ValidationOutcome,
    Verdict,
)
from mergeset.stats import format_statistics, log_statistics, wilson_interval


def _ev(subset, verdict, *, stage=None, duration=1.0, at=None, stages=(), **kw):
    validation = (
        ValidationOutcome(verdict is Verdict.PASS, stages=stages) if stages else None
    )
    return Evaluation(
        frozenset(subset),
        verdict,
        stage=stage,
        duration=duration,
        at=at,
        validation=validation,
        **kw,
    )


P, F = Verdict.PASS, Verdict.FAIL
V, M = Stage.VALIDATE, Stage.MERGE


def _rows():
    return [
        _ev("a", P, duration=10),
        _ev("b", P, duration=12),
        _ev("c", P, duration=14),
        _ev("d", F, stage=V, duration=3),  # a single bad change
        _ev("ab", F, stage=V, duration=5),  # an interaction
        _ev("ef", F, stage=M, duration=0.1),  # textual: a free exclusion
        _ev("abc", F, stage=V, duration=6),  # a superset of a conflict: not minimal
    ]


def test_counts_and_rates():
    stats = log_statistics(_rows())
    assert stats.evaluations == 7
    assert stats.conflict_sizes == {1: 1, 2: 1}
    assert stats.interaction_share == 0.5
    assert stats.textual_exclusions == 2  # e and f
    assert stats.changes_searched == 4  # a b c d; e and f never reached validation
    # dropping d and one of a/b hits both conflicts; three changes are in one
    assert stats.changes_dropped == 2 and stats.changes_in_conflicts == 3
    assert stats.p_hat == pytest.approx(2 / 4)
    lo, hi = stats.p_interval
    assert lo < stats.p_hat < hi
    assert stats.median_pass_seconds == 12 and stats.median_fail_seconds == 5


def test_wilson_matches_known_values():
    assert wilson_interval(0, 0) == (0.0, 1.0)
    lo, hi = wilson_interval(5, 10)
    assert (round(lo, 3), round(hi, 3)) == (0.237, 0.763)
    lo, hi = wilson_interval(0, 10)
    assert lo == 0.0 and 0.2 < hi < 0.3


def test_per_stage_medians_skip_skipped_stages():
    rows = [
        _ev("a", P, stages=[StageRun("setup", 30.0, 0), StageRun("test", 6.0, 0)]),
        _ev("b", P, stages=[StageRun("setup", skipped=True), StageRun("test", 8.0, 0)]),
        _ev(
            "c",
            F,
            stage=V,
            stages=[StageRun("setup", 20.0, 0), StageRun("test", 1.0, 1)],
        ),
    ]
    medians = log_statistics(rows).stage_medians
    assert medians["setup"] == (30.0, 20.0)
    assert medians["test"] == (7.0, 1.0)


def _pin(subset, base="b1", head="h1", validator="v1"):
    return dict(
        base_sha=base, heads={c: f"{c}{head}" for c in subset}, validator=validator
    )


def test_flake_estimate_needs_the_same_commits_and_validator():
    rows = [
        _ev("a", P, **_pin("a")),
        _ev("a", F, stage=V, **_pin("a")),  # disagrees with itself: a flake
        _ev("b", P, **_pin("b")),
        _ev("b", P, **_pin("b")),  # agrees
        _ev("c", P, **_pin("c")),
        _ev("c", F, stage=V, **_pin("c", head="h2")),  # other head: a fix, no repeat
    ]
    stats = log_statistics(rows)
    assert (stats.repeated_sets, stats.non_reproducing_sets) == (2, 1)
    assert stats.flake_rate == 0.5


def test_monotonicity_violation_counts_distinct_failing_sets():
    rows = [_ev("abc", P), _ev("abd", P), _ev("a", F, stage=V)]
    assert log_statistics(rows).monotonicity_violations == 1  # not one per pair


def test_date_range_is_inclusive_and_drops_undated_rows():
    rows = [
        _ev("a", P, at="2026-12-01T10:00:00+00:00"),
        _ev("b", P, at="2026-12-02T23:00:00+00:00"),
        _ev("c", P, at="2026-12-03T00:00:00+00:00"),
        _ev("d", P),  # no timestamp
    ]
    assert log_statistics(rows).evaluations == 4
    assert log_statistics(rows, since="2026-12-02").evaluations == 2
    assert log_statistics(rows, until="2026-12-02").evaluations == 2  # the whole day
    assert log_statistics(rows, since="2026-12-02", until="2026-12-02").evaluations == 1


def test_empty_log_is_all_none_not_an_error():
    stats = log_statistics([])
    assert stats.p_hat is None and stats.flake_rate is None
    assert "n/a" in format_statistics(stats)


def test_error_and_skipped_rows_say_nothing_about_the_changes():
    rows = [_ev("a", Verdict.ERROR), _ev("b", Verdict.SKIPPED), _ev("c", P)]
    stats = log_statistics(rows)
    assert stats.changes_searched == 1 and stats.verdicts["error"] == 1


def test_show_log_stats_flag(tmp_path):
    path = tmp_path / "log.jsonl"
    with open(path, "w") as fp:
        for row in _rows():
            fp.write(json.dumps(row.to_jdict()) + "\n")
    text = cli.show_log(log_path=str(path), stats=True)
    assert "p-hat" in text and "interaction share" in text and "Wilson" in text
    assert "Maximal passing sets" not in text
    assert "Maximal passing sets" in cli.show_log(log_path=str(path))


PIN1 = dict(base_sha="b1", heads={"a": "a1", "b": "b1", "c": "c1"}, validator="v")
PIN2 = dict(base_sha="b1", heads={"a": "a2", "b": "b1", "c": "c1"}, validator="v")


def test_a_failing_base_is_reported_not_taken_for_a_conflict():
    rows = [
        _ev("", F, stage=V, **PIN1),
        _ev("a", P, **PIN1),
        _ev("c", F, stage=V, **PIN1),
    ]
    stats = log_statistics(rows)
    assert stats.base_failing
    assert stats.conflict_sizes == {1: 1} and stats.changes_dropped == 1
    assert stats.monotonicity_violations == 0


def test_a_rewritten_head_is_a_fix_not_a_flake_or_a_violation():
    rows = [
        _ev("ab", F, stage=V, **{**PIN1, "heads": {"a": "a1", "b": "b1"}}),
        _ev("ab", P, **{**PIN2, "heads": {"a": "a2", "b": "b1"}}),
    ]
    stats = log_statistics(rows)
    assert stats.searches == 2
    assert stats.non_reproducing_sets == 0 and stats.monotonicity_violations == 0


def test_unpinned_repeats_are_never_called_flakes():
    rows = [_ev("a", P), _ev("a", F, stage=V)]
    stats = log_statistics(rows)
    assert stats.unpinned_rows == 2 and stats.repeated_sets == 0


def test_a_test_rewrite_explains_a_violation_through_the_log():
    from mergeset.log import EvaluationLog, MemoryLines

    log = EvaluationLog(MemoryLines(), rewrites_oracle=["t"])
    for row in [_ev("at", P, **PIN1), _ev("a", F, stage=V, **PIN1)]:
        log.record(row)
    assert log_statistics(log).monotonicity_violations == 0
    assert log_statistics(log.rows).monotonicity_violations == 1


def test_midnight_datetime_until_and_bad_dates():
    from datetime import datetime

    rows = [_ev("a", P, at="2026-12-02T10:00:00+00:00")]
    assert log_statistics(rows, until=datetime(2026, 12, 2)).evaluations == 0
    assert log_statistics(rows, since="2026-12-02T09:00:00Z").evaluations == 1
    with pytest.raises(ValueError, match="ISO"):
        log_statistics(rows, since="yesterday")


def test_the_interval_level_is_printed_from_z():
    text = format_statistics(log_statistics(_rows(), z=2.576))
    assert "Wilson 99%" in text
