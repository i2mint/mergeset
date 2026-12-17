"""Failure history: which checks and tests fail, read from the evaluation log, so the likeliest run first.

A merged set's full validation can take an hour, and the step that fails is often near
the end of it: a test suite that runs after the builds. The evaluation log already
records, for every failing set, the changes it held, the stage that failed and the
tests and files it named. This module turns those rows into predictions, so that a
search can run the checks most likely to fail *first* (test prioritization, predictive
test selection) and stop a failing set in minutes:

- **per test and per file**: every failing row votes for the tests and files it named,
  weighted by recency (a half-life in days), and more strongly when it held one of the
  changes now being judged;
- **per changed file**: a test file the judged changes edit is a candidate even with
  no history (the tests a change brings are the ones likeliest to disagree with the
  others; one it adds is not on the base, so the probe leaves it out), and a failing
  test whose name matches a changed source file is promoted;
- **per stage**: how often each stage of a staged validator failed, and its median
  duration, so a cheap check that has failed before can run in the probe whole;
- **per change**: a failure prior for each change (:meth:`FailureHistory.change_risk`),
  the blame of each failing set shared over its members, against a base rate, with
  rows about an older head of the change discounted. It is the built-in ``risk=`` of
  :func:`mergeset.analyze` (i2mint/mergeset#75).

:func:`mergeset.analyze` uses it with ``fail_first=True``: before each full validation
of a set, the predicted tests run on their own (the validator's ``rerun``); a set that
fails them fails there, a set that passes them gets the full validation. Nothing here
runs anything: it reads rows.

>>> from mergeset.base import Evaluation, Stage, ValidationOutcome, Verdict
>>> rows = [
...     Evaluation(frozenset({'a', 'b'}), Verdict.FAIL, stage=Stage.VALIDATE,
...                validation=ValidationOutcome(False, failing_files=['t/x.test.ts'])),
...     Evaluation(frozenset({'c'}), Verdict.PASS),
... ]
>>> history = FailureHistory.from_rows(rows)
>>> history.predict(changes={'a'}).files
('t/x.test.ts',)
>>> round(history.change_risk('a'), 2) > round(history.change_risk('c'), 2)
True
"""

from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from statistics import median
from typing import (
    Collection,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from mergeset.base import ChangeId, ChangeSet, Evaluation, Stage, Verdict

#: Test ids a staged validator prefixes with its stage name (``"test: t.py::x"``).
_STAGE_PREFIX = re.compile(r"^([^:/\s]+): (.*)$")

#: What a test file looks like, across the usual runners (pytest, vitest, jest, go).
_TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|spec)/"
    r"|(^|/)test_[^/]+\.py$"
    r"|_test\.(py|go)$"
    r"|\.(test|spec)\.[cm]?[jt]sx?$"
)


def is_test_file(path: str) -> bool:
    """Whether ``path`` looks like a test file.

    >>> [is_test_file(p) for p in ('tests/test_a.py', 'src/a.test.ts', 'src/a.ts')]
    [True, True, False]
    """
    return bool(_TEST_FILE.search(path))


def _stem(path: str) -> str:
    """The name a test and the file it tests share.

    >>> [_stem(p) for p in ('test/guide_coverage.test.ts', 'tests/test_solve.py', 'src/solve.py')]
    ['guide_coverage', 'solve', 'solve']
    """
    name = os.path.basename(path)
    name = re.sub(r"\.(test|spec)(?=\.)", "", name)
    name = name.split(".", 1)[0]
    name = re.sub(r"^test_|_test$", "", name)
    return name.lower()


def _moment(at: Optional[str]) -> Optional[datetime]:
    if not at:
        return None
    try:
        moment = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class FailFirst:
    """How to choose and run the checks likeliest to fail (``analyze(fail_first=...)``).

    Args:
        max_tests: At most this many tests (or test files) in one probe.
        half_life_days: A failure this many days old counts half as much as one today.
        change_affinity: Extra weight of a failure that held one of the judged changes
            (``1 + change_affinity`` times). The per-change signal.
        file_affinity: Extra weight of a failing test whose name matches a file the
            judged changes touch. The per-file signal.
        touched_weight: Score of a test file the judged changes add or edit, history
            or not.
        stale_head: Weight of a failure that held an *older* head of a judged change
            (it may since have been fixed).
        max_stage_seconds: A whole stage of a staged validator joins the probe when it
            failed before and its median *completed* run (exit 0) is at most this many
            seconds; ``0`` keeps whole stages out. Failing runs are not counted: a
            stage that stops at its first failure looks short when it fails and costs
            its whole length when it passes, which a probe on the base always does.
        min_score: Tests scoring at most this are not probed.

    >>> FailFirst().max_tests
    10
    """

    max_tests: int = 10
    half_life_days: float = 14.0
    change_affinity: float = 3.0
    file_affinity: float = 1.0
    touched_weight: float = 0.5
    stale_head: float = 0.5
    max_stage_seconds: float = 300.0
    min_score: float = 0.0

    def __post_init__(self):
        if self.max_tests < 1:
            raise ValueError(f"max_tests is at least 1, not {self.max_tests!r}.")
        if self.half_life_days <= 0:
            raise ValueError(
                f"half_life_days is positive, not {self.half_life_days!r}."
            )


@dataclass(frozen=True)
class Failure:
    """One failing evaluation, as the history keeps it."""

    subset: ChangeSet
    at: Optional[datetime] = None
    heads: Mapping[ChangeId, str] = field(default_factory=dict)
    #: ``(stage or "", test id)`` for each failing test the row named.
    tests: Tuple[Tuple[str, str], ...] = ()
    #: ``(stage or "", file)`` for each failing file the row named.
    files: Tuple[Tuple[str, str], ...] = ()
    #: The stage that failed, when the validator was staged.
    stage: str = ""


@dataclass(frozen=True)
class Prediction:
    """The checks a probe should run first, best first.

    ``tests`` and ``files`` are what a validator's ``rerun`` takes; ``by_stage`` holds
    the same per stage (``""``: not staged); ``stages`` names whole stages to run;
    ``scores`` says why.
    """

    tests: Tuple[str, ...] = ()
    files: Tuple[str, ...] = ()
    by_stage: Mapping[str, Dict[str, Tuple[str, ...]]] = field(default_factory=dict)
    stages: Tuple[str, ...] = ()
    scores: Mapping[str, float] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.tests or self.files or self.stages)


@dataclass
class FailureHistory:
    """What the log says failed, and how often each stage failed and took.

    Build it with :meth:`from_rows` (an :class:`~mergeset.log.EvaluationLog` iterates as
    rows; pass ``log.rows`` to read rows about other bases and heads too, which is the
    point: history outlives the commits it was measured on).
    """

    failures: List[Failure] = field(default_factory=list)
    #: Rows with a validation verdict about a non-empty set.
    judged: int = 0
    #: ``{change: [(at, head, failed, size), ...]}``: every judged row that held it.
    exposure: Dict[ChangeId, List[tuple]] = field(default_factory=dict)
    stage_failures: Counter = field(default_factory=Counter)
    #: ``{stage: [seconds, ...]}`` of runs that completed (exit 0): what a stage costs.
    stage_seconds: Dict[str, List[float]] = field(default_factory=dict)
    settings: FailFirst = field(default_factory=FailFirst)

    @classmethod
    def from_rows(
        cls, rows: Iterable[Evaluation], *, settings: Optional[FailFirst] = None
    ) -> "FailureHistory":
        """Read the failures, exposures and stage timings out of ``rows``.

        Merge failures (a textual conflict) and the base's own rows are no test
        history; an ERROR is no verdict.
        """
        history = cls(settings=settings or FailFirst())
        for row in rows:
            history.add(row)
        return history

    def add(self, row: Evaluation) -> "FailureHistory":
        """Learn one row: a run judged during a search teaches the probes after it.

        A test that fails for the first time in a full check is then predicted for every
        later set, so the search that isolates its culprit runs it, not the full check.

        >>> from mergeset.base import Evaluation, Verdict, ValidationOutcome
        >>> h = FailureHistory()
        >>> _ = h.add(Evaluation(frozenset('ab'), Verdict.FAIL,
        ...           validation=ValidationOutcome(False, failing_files=['t/x.test.ts'])))
        >>> h.predict(changes='a').files
        ('t/x.test.ts',)
        """
        if row.verdict is Verdict.ERROR or row.stage is Stage.MERGE:
            return self
        outcome = row.validation
        if outcome is not None:
            for run in outcome.stages:
                if not run.skipped and run.duration and run.returncode == 0:
                    self.stage_seconds.setdefault(run.name, []).append(run.duration)
        if not row.subset:
            return self
        failed = row.verdict is Verdict.FAIL
        self.judged += 1
        for change in row.subset:
            self.exposure.setdefault(change, []).append(
                (_moment(row.at), row.heads.get(change), failed, len(row.subset))
            )
        if failed and outcome is not None:
            self.failures.append(_failure_of(row))
            if outcome.stages:
                last = outcome.stages[-1]
                if last.returncode not in (0, None):
                    self.stage_failures[last.name] += 1
        return self

    # ---------------------------------------------------------------- weights

    def _decay(self, at: Optional[datetime], now: datetime) -> float:
        if at is None:
            return 1.0
        days = max(0.0, (now - at).total_seconds() / 86400.0)
        return 0.5 ** (days / self.settings.half_life_days)

    def _weight(
        self,
        failure: Failure,
        *,
        changes: Collection[ChangeId],
        heads: Mapping[ChangeId, str],
        now: datetime,
    ) -> float:
        weight = self._decay(failure.at, now)
        shared = failure.subset & frozenset(changes)
        if shared:
            same_head = any(
                heads.get(c) is None or failure.heads.get(c) in (None, heads[c])
                for c in shared
            )
            boost = self.settings.change_affinity
            weight *= 1.0 + (boost if same_head else boost * self.settings.stale_head)
        return weight

    # ---------------------------------------------------------------- predictions

    def scores(
        self,
        *,
        changes: Collection[ChangeId] = (),
        files: Collection[str] = (),
        heads: Mapping[ChangeId, str] = {},
        now: Optional[datetime] = None,
    ) -> Dict[Tuple[str, str, str], float]:
        """``{(kind, stage, name): score}`` for every test (``kind='test'``) and file (``'file'``).

        ``changes`` are the changes being judged, ``files`` the files they touch,
        ``heads`` their current heads (a failure that held an older head counts less).
        """
        now = now or datetime.now(timezone.utc)
        out: Dict[Tuple[str, str, str], float] = defaultdict(float)
        stems = {_stem(f) for f in files if not is_test_file(f)}
        for failure in self.failures:
            weight = self._weight(failure, changes=changes, heads=heads, now=now)
            for stage, test in failure.tests:
                out[("test", stage, test)] += weight
            for stage, path in failure.files:
                out[("file", stage, path)] += weight
        for key in list(out):
            kind, _, name = key
            path = name.split("::", 1)[0] if kind == "test" else name
            if _stem(path) in stems:
                out[key] *= 1.0 + self.settings.file_affinity
        stages_of_files = self._stages_of_files()
        for path in files:
            if is_test_file(path):
                for stage in stages_of_files.get(path, ("",)):
                    out[("file", stage, path)] += self.settings.touched_weight
        return dict(out)

    def _stages_of_files(self) -> Dict[str, Tuple[str, ...]]:
        seen: Dict[str, Dict[str, None]] = defaultdict(dict)
        for failure in self.failures:
            for stage, path in failure.files:
                seen[path][stage] = None
        return {path: tuple(stages) for path, stages in seen.items()}

    def predict(
        self,
        *,
        changes: Collection[ChangeId] = (),
        files: Collection[str] = (),
        heads: Mapping[ChangeId, str] = {},
        now: Optional[datetime] = None,
    ) -> Prediction:
        """The tests and files likeliest to fail for ``changes``, best first.

        A test named by id is preferred to its file (it is the narrower run); a file is
        kept when no test of it scored. At most ``settings.max_tests`` in all.

        >>> FailureHistory().predict(files=['src/a.ts', 'src/a.test.ts']).files
        ('src/a.test.ts',)
        """
        scored = self.scores(changes=changes, files=files, heads=heads, now=now)
        ranked = sorted(
            (
                (score, key)
                for key, score in scored.items()
                if score > self.settings.min_score
            ),
            # a test before its file on a tie: the narrower run covers the file
            key=lambda item: (-item[0], item[1][0] != "test", item[1]),
        )
        tests: Dict[str, None] = {}
        paths: Dict[str, None] = {}
        by_stage: Dict[str, Dict[str, Dict[str, None]]] = defaultdict(
            lambda: {"tests": {}, "files": {}}
        )
        scores: Dict[str, float] = {}
        covered = set()
        for score, (kind, stage, name) in ranked:
            if len(tests) + len(paths) >= self.settings.max_tests:
                break
            if kind == "test":
                tests[name] = None
                by_stage[stage]["tests"][name] = None
                covered.add((stage, name.split("::", 1)[0]))
            else:
                if (stage, name) in covered:
                    continue
                paths[name] = None
                by_stage[stage]["files"][name] = None
            scores[name] = max(scores.get(name, 0.0), round(score, 3))
        return Prediction(
            tests=tuple(tests),
            files=tuple(paths),
            by_stage={
                stage: {k: tuple(v) for k, v in kinds.items()}
                for stage, kinds in by_stage.items()
            },
            stages=self.cheap_failing_stages(),
            scores=scores,
        )

    def cheap_failing_stages(self) -> Tuple[str, ...]:
        """Stages that failed before and whose median completed run is short, most failures first.

        >>> h = FailureHistory(stage_failures=Counter(lint=2, build=1),
        ...                    stage_seconds={'lint': [20.0], 'build': [900.0]})
        >>> h.cheap_failing_stages()
        ('lint',)
        """
        limit = self.settings.max_stage_seconds
        if not limit:
            return ()
        return tuple(
            name
            for name, _ in sorted(
                self.stage_failures.items(), key=lambda kv: (-kv[1], kv[0])
            )
            if self.stage_seconds.get(name)
            and median(self.stage_seconds[name]) <= limit
        )

    # ---------------------------------------------------------------- per change

    def base_rate(self) -> float:
        """The share of judged non-empty sets that failed, per change, smoothed.

        >>> FailureHistory().base_rate()
        0.1
        """
        if not self.judged:
            return 0.1
        failing = len(self.failures)
        sizes = [
            size for rows in self.exposure.values() for (_, _, _, size) in rows
        ] or [1]
        mean_size = sum(sizes) / len(sizes)
        per_set = (failing + 1) / (self.judged + 2)
        # A set of k changes fails with 1-(1-p)^k: solve for p.
        return 1 - (1 - per_set) ** (1 / max(1.0, mean_size))

    def change_risk(
        self,
        change: ChangeId,
        *,
        head: Optional[str] = None,
        now: Optional[datetime] = None,
        strength: float = 2.0,
    ) -> float:
        """A failure prior for ``change``: its share of the blame, against the base rate.

        Each judged set that held it is one exposure (recency-weighted); each failing
        one adds ``1/size`` of blame, so a change that failed alone carries it all.
        Rows about another head of the change count ``settings.stale_head`` as much.
        ``strength`` is how many exposures the base rate is worth.
        """
        now = now or datetime.now(timezone.utc)
        prior = self.base_rate()
        blame = exposure = 0.0
        for at, row_head, failed, size in self.exposure.get(change, ()):
            weight = self._decay(at, now)
            if head is not None and row_head not in (None, head):
                weight *= self.settings.stale_head
            exposure += weight
            if failed:
                blame += weight / max(1, size)
        return (prior * strength + blame) / (strength + exposure) if exposure else prior

    def risk(self, *, heads: Mapping[ChangeId, str] = {}):
        """``change -> prior``, the shape ``analyze(risk=...)`` takes."""

        def risk_of(change) -> float:
            cid = getattr(change, "id", change)
            return self.change_risk(cid, head=heads.get(cid))

        return risk_of


def _failure_of(row: Evaluation) -> Failure:
    outcome = row.validation
    stage = ""
    if outcome.stages:
        stage = outcome.stages[-1].name
    tests: List[Tuple[str, str]] = []
    for test in outcome.failing_tests:
        match = _STAGE_PREFIX.match(test)
        if match and outcome.stages:
            which, name = match.groups()
            if name.startswith("<"):
                continue  # "<build failed>": a whole stage, counted apart
            tests.append((which, name))
        else:
            tests.append(("", test))
    per_stage = [
        (run.name, path) for run in outcome.stages for path in run.failing_files
    ]
    files = per_stage or [(stage, path) for path in outcome.failing_files]
    return Failure(
        subset=row.subset,
        at=_moment(row.at),
        heads=dict(row.heads),
        tests=tuple(dict.fromkeys(tests)),
        files=tuple(dict.fromkeys(files)),
        stage=stage,
    )


def order_by_risk(changes: Sequence[ChangeId], risk_of) -> List[ChangeId]:
    """``changes`` riskiest first (ties by id), the order a halving search splits in.

    >>> order_by_risk(['a', 'b', 'c'], {'b': 0.5, 'a': 0.1, 'c': 0.5}.get)
    ['b', 'c', 'a']
    """
    return sorted(changes, key=lambda c: (-(risk_of(c) or 0.0), c))
