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
    assert stats.free_exclusions == 2  # e and f
    assert stats.changes_searched == 4  # a b c d; e and f never reached validation
    assert stats.changes_dropped == 3  # d, a, b
    assert stats.p_hat == pytest.approx(3 / 4)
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


def test_flake_estimate_needs_the_same_commits_and_validator():
    same = dict(base_sha="b1", validator="v1")
    rows = [
        _ev("a", P, **same),
        _ev("a", F, stage=V, **same),  # disagrees with itself: a flake
        _ev("b", P, **same),
        _ev("b", P, **same),  # agrees
        _ev("c", P, base_sha="b1", validator="v1"),
        _ev("c", F, stage=V, base_sha="b2", validator="v1"),  # other base: not a repeat
    ]
    stats = log_statistics(rows)
    assert (stats.repeated_sets, stats.non_reproducing_sets) == (2, 1)
    assert stats.flake_rate == 0.5


def test_monotonicity_violation_counted():
    rows = [_ev("ab", P), _ev("a", F, stage=V)]
    assert log_statistics(rows).monotonicity_violations == 1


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
