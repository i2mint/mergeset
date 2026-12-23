"""Statistics of an evaluation log: the inputs a batching policy needs, measured.

Whether to batch changes, and how many at a time, turns on four numbers that used to
be read out of the log by hand (i2mint/mergeset#70):

- **p-hat**, the share of the changes searched that had to be dropped because of a
  *validation* conflict (a hidden integration failure), with a Wilson interval.
  "Had to be dropped" is the smallest set of changes that hits every observed
  conflict, so an interaction of two changes costs one drop, not two. Changes that
  could not even be merged (textual conflicts) cost no validation run, so they are
  counted apart. Only those found while searching leave a row: exclusions known up
  front (the pairwise pre-oracle, a change's own red CI) are not in the log.
- **conflict sizes**: a conflict is a minimal failing set; size 1 is a single bad
  change, size 2 or more an interaction. Which is more common decides which search
  strategy is cheaper.
- **durations**: the median of passing and of failing evaluations, and per stage
  when the rows recorded stages. Failing runs usually end sooner.
- **flakes**: a set judged more than once, against the same commits, with
  disagreeing verdicts (a non-reproducing result), and monotonicity violations (a
  passing set that contains a failing one: the log's own definition).

Rows are first grouped into *searches*: rows about the same base, validator and
resolver whose commits agree. A set that failed on one head and passed on a rewritten
one is a fix, not a flake. Rows that record no commits are one group of their own,
used for conflicts and durations but never for flakes. An empty-set row is the base
itself: a failing one is reported as ``base_failing`` and is no conflict.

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
(3, 1, {2: 1})
>>> round(stats.p_hat, 2), stats.interaction_share
(0.33, 1.0)
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Dict, Iterable, List, Optional, Tuple, Union

from mergeset.base import ChangeSet, Evaluation, Stage, Verdict
from mergeset.log import EvaluationLog, MemoryLines
from mergeset.solve import minimal_hitting_sets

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
    """A UTC datetime from an ISO string, date or datetime.

    A bare date (string or ``date``) as ``end`` means the start of the *next* day,
    exclusive; anything with a time is taken as given.
    """
    if value is None:
        return None
    bare = False
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment, bare = datetime(value.year, value.month, value.day), True
    else:
        text = str(value).strip()
        try:
            moment = datetime.fromisoformat(
                text[:-1] + "+00:00" if text.endswith("Z") else text
            )
        except ValueError:
            raise ValueError(
                f"not an ISO date or datetime: {value!r} (e.g. 2026-12-01)"
            ) from None
        bare = len(text) <= 10
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment + timedelta(days=1) if end and bare else moment


def _in_range(row: Evaluation, since, until) -> bool:
    if since is None and until is None:
        return True
    if not row.at:
        return False  # a row with no time cannot be placed in a date range
    at = _moment(row.at)
    return (since is None or at >= since) and (until is None or at < until)


@dataclass
class LogStatistics:
    """What :func:`log_statistics` measured; every field is derived from the rows."""

    evaluations: int = 0
    verdicts: Dict[str, int] = field(default_factory=dict)
    #: Groups of rows that are about the same commits (see the module docstring).
    searches: int = 0
    #: Rows that record no commits (kept for conflicts and durations only).
    unpinned_rows: int = 0
    #: Changes that reached validation, summed over searches.
    changes_searched: int = 0
    #: Of those, the fewest that hit every validation conflict (what had to go).
    changes_dropped: int = 0
    #: Changes that are in some validation conflict (an upper bound on the drops).
    changes_in_conflicts: int = 0
    p_hat: Optional[float] = None
    p_interval: Tuple[float, float] = (0.0, 1.0)
    #: Changes in a textual (merge-stage) conflict found while searching.
    textual_exclusions: int = 0
    #: Whether a row says the base itself fails validation.
    base_failing: bool = False
    #: ``{size: how many validation conflicts of that size}``.
    conflict_sizes: Dict[int, int] = field(default_factory=dict)
    interaction_share: Optional[float] = None
    median_pass_seconds: Optional[float] = None
    median_fail_seconds: Optional[float] = None
    #: ``{stage: (median seconds in passing rows, in failing rows)}`` (``None``: no rows).
    stage_medians: Dict[str, Tuple[Optional[float], Optional[float]]] = field(
        default_factory=dict
    )
    #: Distinct failing sets that sit inside a passing set (:meth:`EvaluationLog.monotonicity_violations`).
    monotonicity_violations: int = 0
    #: The same, of sets that failed only when they ran on a guess: not counted above.
    guessed_violations: int = 0
    repeated_sets: int = 0
    non_reproducing_sets: int = 0
    flake_rate: Optional[float] = None
    flake_interval: Tuple[float, float] = (0.0, 1.0)
    z: float = DFLT_Z
    since: Optional[str] = None
    until: Optional[str] = None


def _searches(
    rows: List[Evaluation],
) -> Tuple[List[List[Evaluation]], List[Evaluation]]:
    """Group pinned rows into searches (same base, validator, resolver, agreeing heads)."""
    groups: List[Tuple[tuple, Dict[str, str], List[Evaluation]]] = []
    unpinned: List[Evaluation] = []
    for row in rows:
        if not row.heads or row.base_sha is None:
            unpinned.append(row)
            continue
        key = (row.base_sha, row.validator, row.resolver)
        for gkey, heads, members in groups:
            if gkey == key and all(heads.get(c, h) == h for c, h in row.heads.items()):
                heads.update(row.heads)
                members.append(row)
                break
        else:
            groups.append((key, dict(row.heads), [row]))
    return [members for _, _, members in groups], unpinned


def _median(values: List[float]) -> Optional[float]:
    return median(values) if values else None


def _sub_log(rows: List[Evaluation], rewrites_oracle) -> EvaluationLog:
    lines = MemoryLines()
    for row in rows:
        lines.append(row.to_jdict())
    return EvaluationLog(lines, rewrites_oracle=rewrites_oracle)


def log_statistics(
    rows: Union[EvaluationLog, Iterable[Evaluation]],
    *,
    since: Moment = None,
    until: Moment = None,
    z: float = DFLT_Z,
) -> LogStatistics:
    """The statistics of ``rows``, optionally restricted to a date range.

    :param rows: Evaluations, or an :class:`~mergeset.log.EvaluationLog` (all its
        rows are used, and its ``rewrites_oracle`` exempts the monotonicity pairs a
        test rewrite explains).
    :param since, until: ISO date/datetime strings, dates or datetimes. ``since`` is
        inclusive; a bare-date ``until`` includes that whole day. Rows with no
        timestamp are left out of a dated range.
    :param z: Normal quantile of the Wilson intervals (default 95%).

    Only PASS and FAIL rows speak; ERROR and SKIPPED rows carry no information
    about the changes and are counted in ``verdicts`` only. A FAIL row with no
    ``stage`` counts as a validation failure.
    """
    rewrites = frozenset()
    if isinstance(rows, EvaluationLog):
        rewrites, rows = rows.rewrites_oracle, rows.rows
    lo, hi = _moment(since), _moment(until, end=True)
    chosen = [r for r in rows if _in_range(r, lo, hi)]
    stats = LogStatistics(
        evaluations=len(chosen),
        verdicts=dict(Counter(r.verdict.value for r in chosen)),
        z=z,
        since=None if since is None else str(since),
        until=None if until is None else str(until),
    )
    decided = [r for r in chosen if r.verdict in (Verdict.PASS, Verdict.FAIL)]
    groups, unpinned = _searches(decided)
    stats.searches = len(groups)
    stats.unpinned_rows = len(unpinned)
    stats.base_failing = any(
        r.verdict is Verdict.FAIL and not r.subset for r in decided
    )

    sizes: Counter = Counter()
    repeated = non_reproducing = 0
    violating: set = set()
    guessing: set = set()
    for index, members in enumerate(groups + ([unpinned] if unpinned else [])):
        is_unpinned = bool(unpinned) and index == len(groups)
        rows_ = [r for r in members if r.subset]  # the empty set is the base
        textual = [
            r.subset
            for r in rows_
            if r.verdict is Verdict.FAIL and r.stage is Stage.MERGE
        ]
        validated = [r for r in rows_ if r.stage is not Stage.MERGE]
        log = _sub_log(rows_, rewrites)
        conflicts = [
            c
            for c in log.minimal_failing_sets()
            if any(r.subset == c and r.stage is not Stage.MERGE for r in validated)
        ]
        searched = (
            frozenset().union(*[r.subset for r in validated])
            if validated
            else frozenset()
        )
        stats.changes_searched += len(searched)
        if conflicts:
            stats.changes_dropped += len(next(iter(minimal_hitting_sets(conflicts))))
            stats.changes_in_conflicts += len(frozenset().union(*conflicts))
        stats.textual_exclusions += len(frozenset().union(*textual)) if textual else 0
        sizes.update(len(c) for c in conflicts)
        for found, pairs in zip((violating, guessing), log.violations_by_weight()):
            found.update((index, bad) for good, bad in pairs if bad != good)
        if not is_unpinned:  # without commits, a repeat may be a different tree
            by_key: Dict[tuple, set] = defaultdict(set)
            n_runs: Counter = Counter()
            for r in rows_:
                key = (r.subset, tuple(sorted(r.heads.items())))
                by_key[key].add(r.verdict)
                n_runs[key] += 1
            again = [k for k, n in n_runs.items() if n > 1]
            repeated += len(again)
            non_reproducing += sum(len(by_key[k]) > 1 for k in again)

    if stats.changes_searched:
        stats.p_hat = stats.changes_dropped / stats.changes_searched
        stats.p_interval = wilson_interval(
            stats.changes_dropped, stats.changes_searched, z=z
        )
    stats.conflict_sizes = dict(sorted(sizes.items()))
    if sizes:
        stats.interaction_share = sum(n for k, n in sizes.items() if k >= 2) / sum(
            sizes.values()
        )

    # Durations of whole evaluations, then stage by stage when recorded.
    real = [r for r in decided if r.subset]
    passed = [r for r in real if r.verdict is Verdict.PASS]
    failed = [
        r for r in real if r.verdict is Verdict.FAIL and r.stage is not Stage.MERGE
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

    stats.monotonicity_violations = len(violating)
    stats.guessed_violations = len(guessing)
    stats.repeated_sets, stats.non_reproducing_sets = repeated, non_reproducing
    if repeated:
        stats.flake_rate = non_reproducing / repeated
        stats.flake_interval = wilson_interval(non_reproducing, repeated, z=z)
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
    level = f"{100 * math.erf(stats.z / math.sqrt(2)):.0f}%"
    sizes = (
        ", ".join(f"size {k}: {v}" for k, v in stats.conflict_sizes.items()) or "none"
    )
    lines = [
        f"{stats.evaluations} evaluations{span}: "
        + (", ".join(f"{n} {v}" for v, n in sorted(stats.verdicts.items())) or "none"),
        f"{stats.searches} searches over distinct commits"
        + (
            f"; {stats.unpinned_rows} rows record no commits"
            if stats.unpinned_rows
            else ""
        ),
        f"changes searched: {stats.changes_searched}; dropped by validation conflicts: "
        f"{stats.changes_dropped} (in a conflict: {stats.changes_in_conflicts})",
        f"p-hat (integration failure rate): {_pct(stats.p_hat)} "
        f"[{_pct(lo)}, {_pct(hi)}] (Wilson {level})",
        f"textual conflicts found while searching: {stats.textual_exclusions} changes "
        "(exclusions known up front are not logged)",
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
    if stats.guessed_violations:
        lines.append(
            f"  and {stats.guessed_violations} set(s) that failed only on a guess, inside "
            "a set that passed: a sign of a flaky check, but no larger set was judged by "
            "them"
        )
    if stats.base_failing:
        lines.append(
            "! a row says the base itself fails validation: no change is blamed"
        )
    return "\n".join(lines)
