"""Statistics of an evaluation log: the inputs a batching policy needs, measured.

Whether to batch changes, and how many at a time, turns on four numbers that used to
be read out of the log by hand (i2mint/mergeset#70):

- **p-hat**, the share of the changes searched that were dropped by a *validation*
  conflict (a hidden integration failure), with a Wilson interval. Changes that
  could not even be merged (textual conflicts) are *free exclusions*: they cost no
  validation run, so they are counted apart, not in p-hat.
- **conflict sizes**: a conflict is a minimal failing set; size 1 is a single bad
  change, size 2 or more an interaction. Which is more common decides which search
  strategy is cheaper.
- **durations**: the median of passing and of failing evaluations, and per stage
  when the rows recorded stages. Failing runs usually end sooner.
- **flakes**: sets evaluated more than once with disagreeing verdicts (a
  non-reproducing result), and monotonicity violations (a passing set that contains
  a failing one).

:func:`log_statistics` takes rows (an :class:`~mergeset.log.EvaluationLog` iterates
as them) and an optional date range; :func:`format_statistics` renders the result,
and ``mergeset show-log --stats`` prints it.

>>> from mergeset.base import Evaluation, Stage, Verdict
>>> rows = [
...     Evaluation(frozenset('a'), Verdict.PASS, duration=10.0),
...     Evaluation(frozenset('b'), Verdict.PASS, duration=12.0),
...     Evaluation(frozenset('c'), Verdict.PASS, duration=11.0),
...     Evaluation(frozenset('ab'), Verdict.FAIL, stage=Stage.VALIDATE, duration=4.0),
... ]
>>> stats = log_statistics(rows)
>>> stats.changes_searched, stats.changes_dropped, stats.conflict_sizes
(3, 2, {2: 1})
>>> round(stats.p_hat, 2), stats.interaction_share
(0.67, 1.0)
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from statistics import median
from typing import Dict, Iterable, List, Optional, Tuple, Union

from mergeset.base import ChangeSet, Evaluation, Stage, Verdict

#: The normal quantile of the default 95% Wilson interval.
DFLT_Z = 1.959964

Moment = Union[str, date, datetime, None]


def wilson_interval(k: int, n: int, *, z: float = DFLT_Z) -> Tuple[float, float]:
    """The Wilson score interval of a proportion ``k / n`` (``(0, 1)`` when ``n == 0``).

    >>> tuple(round(x, 3) for x in wilson_interval(2, 10))
    (0.057, 0.51)
    >>> wilson_interval(0, 0)
    (0.0, 1.0)
    """
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def _moment(value: Moment, *, end: bool = False) -> Optional[datetime]:
    """A UTC datetime from an ISO string, date or datetime (a bare date ``end`` is inclusive)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day)
    else:
        text = str(value)
        moment = datetime.fromisoformat(text)
        end = end and len(text) <= 10  # a bare date: through the end of that day
    if end and isinstance(value, (date, str)) and moment.time() == datetime.min.time():
        moment = moment.replace(hour=23, minute=59, second=59)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _in_range(row: Evaluation, since, until) -> bool:
    if since is None and until is None:
        return True
    if not row.at:
        return False  # a row with no time cannot be placed in a date range
    at = _moment(row.at)
    return (since is None or at >= since) and (until is None or at <= until)


@dataclass
class LogStatistics:
    """What :func:`log_statistics` measured; every field is derived from the rows."""

    evaluations: int = 0
    verdicts: Dict[str, int] = field(default_factory=dict)
    #: Changes that reached validation in some row.
    changes_searched: int = 0
    #: Of those, the ones in some validation conflict.
    changes_dropped: int = 0
    p_hat: Optional[float] = None
    p_interval: Tuple[float, float] = (0.0, 1.0)
    #: Changes excluded for free: in a textual (merge-stage) conflict.
    free_exclusions: int = 0
    #: ``{size: how many validation conflicts of that size}``.
    conflict_sizes: Dict[int, int] = field(default_factory=dict)
    interaction_share: Optional[float] = None
    median_pass_seconds: Optional[float] = None
    median_fail_seconds: Optional[float] = None
    #: ``{stage: (median seconds in passing rows, in failing rows)}`` (``None``: no rows).
    stage_medians: Dict[str, Tuple[Optional[float], Optional[float]]] = field(
        default_factory=dict
    )
    monotonicity_violations: int = 0
    repeated_sets: int = 0
    non_reproducing_sets: int = 0
    flake_rate: Optional[float] = None
    flake_interval: Tuple[float, float] = (0.0, 1.0)
    since: Optional[str] = None
    until: Optional[str] = None


def _minimal(sets: Iterable[ChangeSet]) -> List[ChangeSet]:
    sets = list(dict.fromkeys(sets))
    return [s for s in sets if not any(other < s for other in sets)]


def _median(values: List[float]) -> Optional[float]:
    return median(values) if values else None


def log_statistics(
    rows: Iterable[Evaluation],
    *,
    since: Moment = None,
    until: Moment = None,
    z: float = DFLT_Z,
) -> LogStatistics:
    """The statistics of ``rows``, optionally restricted to a date range.

    :param rows: Evaluations (an :class:`~mergeset.log.EvaluationLog` iterates as
        its counted rows; ``log.rows`` is every row).
    :param since, until: ISO date/datetime strings, dates or datetimes; both ends
        inclusive (a bare ``until`` date runs to the end of that day). Rows with no
        timestamp are left out of a dated range.
    :param z: Normal quantile of the Wilson intervals (default 95%).

    Only PASS and FAIL rows speak; ERROR and SKIPPED rows carry no information
    about the changes and are counted in ``verdicts`` only.
    """
    lo, hi = _moment(since), _moment(until, end=True)
    chosen = [r for r in rows if _in_range(r, lo, hi)]
    stats = LogStatistics(
        evaluations=len(chosen),
        verdicts=dict(Counter(r.verdict.value for r in chosen)),
        since=None if since is None else str(since),
        until=None if until is None else str(until),
    )
    decided = [r for r in chosen if r.verdict in (Verdict.PASS, Verdict.FAIL)]

    # Free exclusions: textual conflicts never reach validation.
    textual = _minimal(
        r.subset
        for r in decided
        if r.verdict is Verdict.FAIL and r.stage is Stage.MERGE
    )
    stats.free_exclusions = len(frozenset().union(*textual)) if textual else 0

    # Validation conflicts: minimal failing sets among rows that were validated.
    validated_fail = [
        r.subset
        for r in decided
        if r.verdict is Verdict.FAIL and r.stage is not Stage.MERGE
    ]
    conflicts = _minimal(validated_fail)
    reached_validation = (
        frozenset().union(
            *[
                r.subset
                for r in decided
                if r.verdict is Verdict.PASS or r.stage is not Stage.MERGE
            ]
        )
        if decided
        else frozenset()
    )
    dropped = frozenset().union(*conflicts) if conflicts else frozenset()
    stats.changes_searched = len(reached_validation)
    stats.changes_dropped = len(dropped & reached_validation)
    if stats.changes_searched:
        stats.p_hat = stats.changes_dropped / stats.changes_searched
        stats.p_interval = wilson_interval(
            stats.changes_dropped, stats.changes_searched, z=z
        )
    stats.conflict_sizes = dict(sorted(Counter(len(c) for c in conflicts).items()))
    if conflicts:
        stats.interaction_share = sum(len(c) >= 2 for c in conflicts) / len(conflicts)

    # Durations: whole evaluations, then stage by stage when recorded.
    passed = [r for r in decided if r.verdict is Verdict.PASS]
    failed = [
        r for r in decided if r.verdict is Verdict.FAIL and r.stage is not Stage.MERGE
    ]
    stats.median_pass_seconds = _median([r.duration for r in passed])
    stats.median_fail_seconds = _median([r.duration for r in failed])
    by_stage: Dict[str, Tuple[List[float], List[float]]] = defaultdict(lambda: ([], []))
    for r in passed + failed:
        if r.validation is None:
            continue
        side = 0 if r.verdict is Verdict.PASS else 1
        for stage in r.validation.stages:
            if not stage.skipped:
                by_stage[stage.name][side].append(stage.duration)
    stats.stage_medians = {
        name: (_median(ok), _median(bad)) for name, (ok, bad) in by_stage.items()
    }

    # Flakes: the same set judged more than once, against the same commits and
    # validator, with disagreeing verdicts; and a passing set holding a failing one.
    verdicts_of: Dict[tuple, set] = defaultdict(set)
    counts: Counter = Counter()
    for r in decided:
        key = (r.subset, r.base_sha, tuple(sorted(r.heads.items())), r.validator)
        verdicts_of[key].add(r.verdict)
        counts[key] += 1
    repeated = [key for key, n in counts.items() if n > 1]
    stats.repeated_sets = len(repeated)
    stats.non_reproducing_sets = sum(len(verdicts_of[key]) > 1 for key in repeated)
    if repeated:
        stats.flake_rate = stats.non_reproducing_sets / len(repeated)
        stats.flake_interval = wilson_interval(
            stats.non_reproducing_sets, len(repeated), z=z
        )
    good = {r.subset for r in passed}
    stats.monotonicity_violations = sum(
        1 for g in good for bad in set(validated_fail) if bad <= g
    )
    return stats


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{100 * value:.1f}%"


def _secs(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.1f}s"


def format_statistics(stats: LogStatistics) -> str:
    """The statistics as plain text, one fact per line."""
    span = ""
    if stats.since or stats.until:
        span = f" ({stats.since or '...'} to {stats.until or '...'})"
    lo, hi = stats.p_interval
    sizes = (
        ", ".join(f"size {k}: {v}" for k, v in stats.conflict_sizes.items()) or "none"
    )
    lines = [
        f"{stats.evaluations} evaluations{span}: "
        + (", ".join(f"{n} {v}" for v, n in sorted(stats.verdicts.items())) or "none"),
        f"changes searched: {stats.changes_searched}; dropped by validation conflicts: "
        f"{stats.changes_dropped}",
        f"p-hat (integration failure rate): {_pct(stats.p_hat)} "
        f"[{_pct(lo)}, {_pct(hi)}] (Wilson 95%)",
        f"free exclusions (textual conflicts): {stats.free_exclusions}",
        f"conflicts by size: {sizes}; interaction share (size >= 2): "
        f"{_pct(stats.interaction_share)}",
        f"median duration: passing {_secs(stats.median_pass_seconds)}, "
        f"failing {_secs(stats.median_fail_seconds)}",
    ]
    for name, (ok, bad) in stats.stage_medians.items():
        lines.append(f"  stage {name}: passing {_secs(ok)}, failing {_secs(bad)}")
    flo, fhi = stats.flake_interval
    lines.append(
        f"flakes: {stats.non_reproducing_sets} of {stats.repeated_sets} re-evaluated sets "
        f"disagreed with themselves ({_pct(stats.flake_rate)}, [{_pct(flo)}, {_pct(fhi)}]); "
        f"monotonicity violations: {stats.monotonicity_violations}"
    )
    return "\n".join(lines)
