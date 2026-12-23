"""Core data structures and vocabulary of ``mergeset``.

The unit of work is a **change**: a commit range ``base..head``. Branches, pull
requests and explicit commit lists are merely *sources* that produce changes
(see :mod:`mergeset.sources`). Everything downstream — the evaluation log, the
solver, the report — speaks only of changes, identified by their string ``id``.

A **change set** is a ``frozenset`` of change ids. Sets are the atoms the solver
reasons about; they are serialized as sorted lists so the JSONL log is stable
and diffable.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Mapping,
    Optional,
    Protocol,
    runtime_checkable,
    Sequence,
    Tuple,
)

from culpa.base import Verdict as _CulpaVerdict  # noqa: E402

ChangeId = str
ChangeSet = frozenset  # frozenset[ChangeId]; aliased for readability


def change_set(ids: Iterable[ChangeId]) -> ChangeSet:
    """Normalize any iterable of change ids into a ``frozenset``.

    >>> change_set(['b', 'a', 'b']) == frozenset({'a', 'b'})
    True
    """
    return frozenset(ids)


def set_key(ids: Iterable[ChangeId]) -> tuple:
    """A stable, hashable, JSON-friendly key for a change set.

    >>> set_key({'b', 'a'})
    ('a', 'b')
    """
    return tuple(sorted(ids))


@dataclass(frozen=True)
class Change:
    """One candidate change: everything between ``base`` and ``head``.

    Args:
        id: Short stable identifier, used everywhere else (log, report, CLI).
        head: Commit-ish holding the change (branch name, sha, PR head).
        base: Commit-ish the change is measured against.
        source: Which source produced it (``'branch'``, ``'pr'``, ``'commit'``).
        weight: Cost of *dropping* this change. The solver drops the cheapest
            changes it can when it must drop something, so a high weight means
            "keep me". ``None`` means "let the weighting policy decide".
        meta: Source-specific extras (PR number, author, CI status, draft flag...).

    >>> c = Change(id='fix-a', head='origin/fix-a', base='origin/main')
    >>> c.id, c.source
    ('fix-a', 'branch')
    """

    id: ChangeId
    head: str
    base: str
    source: str = "branch"
    weight: Optional[float] = None
    meta: Mapping[str, Any] = field(default_factory=dict)

    def with_weight(self, weight: float) -> "Change":
        """A copy of this change carrying ``weight``."""
        return replace(self, weight=weight)

    def to_jdict(self) -> dict:
        """JSON-able view of the change."""
        return {
            "id": self.id,
            "head": self.head,
            "base": self.base,
            "source": self.source,
            "weight": self.weight,
            "meta": dict(self.meta),
        }

    @classmethod
    def from_jdict(cls, d: Mapping[str, Any]) -> "Change":
        """Inverse of :meth:`to_jdict`."""
        return cls(
            id=d["id"],
            head=d["head"],
            base=d["base"],
            source=d.get("source", "branch"),
            weight=d.get("weight"),
            meta=d.get("meta") or {},
        )


#: Outcome of evaluating a change set: ``PASS``, ``FAIL``, ``ERROR`` (the evaluation
#: itself broke; carries no monotone information), ``SKIPPED`` (budget exhausted).
#: The same enum as ``culpa.Verdict``, so the generic search compares by identity.
Verdict = _CulpaVerdict


class Stage(str, Enum):
    """Where an evaluation ended."""

    MERGE = "merge"
    VALIDATE = "validate"


@dataclass(frozen=True)
class MergeOutcome:
    """Result of merging a change set onto its base.

    ``reason`` is load-bearing. "These changes conflict with each other" and "we
    could not run the experiment" are completely different facts, and conflating
    them is how a run reports *0 of 15 mergeable, complete* with total
    confidence when the real problem was a bad worktree path. Only
    ``reason == 'conflict'`` may ever enter the conflict set; an ``'error'``
    aborts, because a set that was never tested has told us nothing.
    """

    ok: bool
    #: ``'conflict'`` (a real textual conflict) or ``'error'`` (the merge could
    #: not be attempted: bad path, missing ref, unusable worktree).
    reason: str = "conflict"
    conflicting_files: Sequence[str] = ()
    assisted: bool = False  # resolved by an AI assist rather than cleanly
    assist_diff: Optional[str] = None
    order: Sequence[ChangeId] = ()
    detail: str = ""
    #: The merge commit an assisted resolution produced: base plus every head,
    #: conflicts resolved. A deeper tier checks this commit out instead of
    #: asking the resolver again (i2mint/mergeset#30). Not in :meth:`to_jdict`:
    #: :meth:`Evaluation.to_jdict` stores it beside ``merge``, because releases
    #: before #30 build ``MergeOutcome(**merge)`` and would refuse the log.
    resolved_commit: Optional[str] = None

    def to_jdict(self) -> dict:
        """JSON-able view (without :attr:`resolved_commit`; see there)."""
        return {
            "ok": self.ok,
            "reason": self.reason,
            "conflicting_files": list(self.conflicting_files),
            "assisted": self.assisted,
            "assist_diff": self.assist_diff,
            "order": list(self.order),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class StageRun:
    """What one stage of a staged validation did, and what it cost.

    A stage skipped because its fingerprint matched (an install whose lockfile
    did not change) is recorded too, with ``skipped=True`` and no time: that
    skip is often the largest term in what an evaluation costs, and a log that
    cannot show it cannot confirm it (i2mint/mergeset#17).

    >>> StageRun.from_jdict(StageRun('setup', 33.0, 0).to_jdict())
    StageRun(name='setup', duration=33.0, returncode=0, skipped=False)
    """

    name: str
    duration: float = 0.0
    returncode: Optional[int] = None  # None when skipped
    skipped: bool = False
    #: The files *this* stage's failure named, for narrowing it (#81).
    failing_files: Tuple[str, ...] = field(default=(), repr=False)

    def to_jdict(self) -> dict:
        """JSON-able view."""
        return {
            **(
                {"failing_files": list(self.failing_files)}
                if self.failing_files
                else {}
            ),
            "name": self.name,
            "duration": self.duration,
            "returncode": self.returncode,
            "skipped": self.skipped,
        }

    @classmethod
    def from_jdict(cls, d: Mapping[str, Any]) -> "StageRun":
        """Inverse of :meth:`to_jdict`."""
        return cls(
            name=d["name"],
            duration=d.get("duration") or 0.0,
            returncode=d.get("returncode"),
            skipped=d.get("skipped", False),
            failing_files=tuple(d.get("failing_files") or ()),
        )


@dataclass(frozen=True)
class ValidationOutcome:
    """Result of validating a merged tree."""

    ok: bool
    failing_tests: Sequence[str] = ()
    failing_files: Sequence[str] = ()
    duration: float = 0.0
    stdout_tail: str = ""
    returncode: Optional[int] = None
    #: Per-stage breakdown, in run order, for a staged validator; empty for a
    #: single-command one and on rows written before stages were recorded.
    stages: Sequence[StageRun] = ()

    def __post_init__(self):
        # A tuple whatever was passed, so a recorded outcome equals its re-read.
        object.__setattr__(self, "stages", tuple(self.stages))

    @property
    def stage_seconds(self) -> Dict[str, float]:
        """``{stage name: seconds}`` for the stages that ran (skips excluded).

        The shape :data:`mergeset.cost.Seconds` accepts as a breakdown. Two
        stages sharing a name are summed, never overwritten.

        >>> ValidationOutcome(True, stages=[StageRun('setup', skipped=True),
        ...                                 StageRun('test', 6.0, 0)]).stage_seconds
        {'test': 6.0}
        """
        seconds: Dict[str, float] = {}
        for s in self.stages:
            if not s.skipped:
                seconds[s.name] = seconds.get(s.name, 0.0) + (s.duration or 0.0)
        return seconds

    def to_jdict(self) -> dict:
        """JSON-able view."""
        return {
            "ok": self.ok,
            "failing_tests": list(self.failing_tests),
            "failing_files": list(self.failing_files),
            "duration": self.duration,
            "stdout_tail": self.stdout_tail,
            "returncode": self.returncode,
            "stages": [s.to_jdict() for s in self.stages],
        }

    @classmethod
    def from_jdict(cls, d: Mapping[str, Any]) -> "ValidationOutcome":
        """Inverse of :meth:`to_jdict`; rows without ``stages`` read as none.

        Keys it does not know are ignored, so a log written by a later version
        still loads here instead of failing on its first new field.
        """
        return cls(
            ok=d["ok"],
            failing_tests=d.get("failing_tests", ()),
            failing_files=d.get("failing_files", ()),
            duration=d.get("duration", 0.0),
            stdout_tail=d.get("stdout_tail", ""),
            returncode=d.get("returncode"),
            stages=tuple(StageRun.from_jdict(s) for s in d.get("stages") or ()),
        )


@dataclass(frozen=True)
class OracleGuard:
    """The base's version of rewritten tests, run on a merged tree that passed.

    A change that edits or removes a test changes the oracle that judges every
    set holding it (ADR 0045). When such a set passes, the base's version of
    each rewritten path is put back into the merged tree and run again. A path
    whose base version already fails on its own change's code is a deliberate
    change of contract and is not used (``skipped``); the rest (``restored``)
    must still pass. When they do not, the set passes only under the rewritten
    tests: the rewriting change may be weakening a test the others need.

    >>> g = OracleGuard(restored={'c': ('tests/test_x.py',)}, ok=False,
    ...                 failing_files=('tests/test_x.py',))
    >>> g.weakened_by
    ('c',)
    >>> OracleGuard.from_jdict(g.to_jdict()) == g
    True
    """

    #: Rewriting change -> the paths whose base version was put back.
    restored: Mapping[ChangeId, Sequence[str]] = field(default_factory=dict)
    #: Rewriting change -> paths not used: their base version fails on that
    #: change's own code, so the change meant to change what they check.
    skipped: Mapping[ChangeId, Sequence[str]] = field(default_factory=dict)
    ok: bool = True
    failing_tests: Sequence[str] = ()
    failing_files: Sequence[str] = ()
    detail: str = ""
    #: Whether the run is known to have run the restored tests. Rows written before it
    #: was looked at read ``False``: a check narrowed to them may have run nothing.
    shown: bool = False
    #: Rewriting change -> the restored paths whose base version was not judged on that
    #: change's own code, which fails by itself (it needs another change).
    unjudged: Mapping[ChangeId, Sequence[str]] = field(default_factory=dict)

    def __post_init__(self):
        for name in ("restored", "skipped", "unjudged"):
            value = {k: tuple(v) for k, v in sorted(dict(getattr(self, name)).items())}
            object.__setattr__(self, name, value)
        object.__setattr__(self, "failing_tests", tuple(self.failing_tests))
        object.__setattr__(self, "failing_files", tuple(self.failing_files))

    @property
    def nothing_restored(self) -> bool:
        """Whether every rewritten path was left out, so the guard had nothing to run."""
        return bool(self.skipped) and not self.restored

    @property
    def weakened_by(self) -> tuple:
        """The rewriting changes whose restored tests failed; ``()`` when it held.

        Every change that restored something when the failure names no file:
        the guard ran only restored tests, so one of theirs failed.
        """
        if self.ok:
            return ()
        named = [
            *self.failing_files,
            *(t.split("::", 1)[0] for t in self.failing_tests),
        ]
        hit = tuple(
            cid
            for cid, paths in self.restored.items()
            if any(_same_path(p, f) for p in paths for f in named)
        )
        return hit or tuple(cid for cid, paths in self.restored.items() if paths)

    def to_jdict(self) -> dict:
        """JSON-able view."""
        return {
            "restored": {k: list(v) for k, v in self.restored.items()},
            "skipped": {k: list(v) for k, v in self.skipped.items()},
            "shown": self.shown,
            "unjudged": {k: list(v) for k, v in self.unjudged.items()},
            "ok": self.ok,
            "failing_tests": list(self.failing_tests),
            "failing_files": list(self.failing_files),
            "detail": self.detail,
        }

    @classmethod
    def from_jdict(cls, d: Mapping[str, Any]) -> "OracleGuard":
        """Inverse of :meth:`to_jdict`."""
        return cls(
            restored=d.get("restored") or {},
            skipped=d.get("skipped") or {},
            # A guard that does not say it held did not hold (fail closed).
            ok=bool(d.get("ok", False)),
            failing_tests=d.get("failing_tests") or (),
            failing_files=d.get("failing_files") or (),
            detail=d.get("detail", ""),
            shown=bool(d.get("shown", False)),
            unjudged=d.get("unjudged") or {},
        )


def _same_path(a: str, b: str) -> bool:
    """True iff two repo paths name the same file, whatever prefix either carries.

    >>> _same_path('tests/test_x.py', 'pkg/tests/test_x.py')
    True
    >>> _same_path('tests/test_x.py', 'tests/test_y.py')
    False
    """
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


#: What a row records when its validator had no fingerprint. Not ``None``: that
#: is what rows written before fingerprints existed read back as, and the
#: migration switch (``trust_unpinned``) must not adopt today's rows from an
#: unknown validator as if they were old rows from a known one (#32).
UNKNOWN_FINGERPRINT = "unknown"

#: What a row records as its resolver when conflicts were left unresolved
#: (i2mint/mergeset#34).
NO_RESOLVER = "none"


@dataclass(frozen=True)
class Evaluation:
    """One row of the evaluation log — the single source of truth.

    Everything else (conflict set, known-good/known-bad closure, merge plan,
    reports) is *derived* from a sequence of these and is re-derivable.

    A row is about the commits that were actually merged, not about the ids:
    ``base_sha`` and ``heads`` (change id -> head sha) pin it to them, so a row
    written before a branch was rewritten is never mistaken for an answer about
    the rewritten branch (i2mint/mergeset#23). Rows written before pinning
    existed carry neither and read back as *unpinned*; see
    :class:`mergeset.log.EvaluationLog`. ``validator`` pins it to what was run
    on that tree, the same way (i2mint/mergeset#32): the same commits under a
    different test command are a different question.
    """

    subset: ChangeSet
    verdict: Verdict
    stage: Optional[Stage] = None
    merge: Optional[MergeOutcome] = None
    validation: Optional[ValidationOutcome] = None
    duration: float = 0.0
    at: Optional[str] = None  # ISO timestamp, filled by the log
    note: str = ""
    #: Full sha of the base the set was merged onto. ``None`` on unpinned rows.
    base_sha: Optional[str] = None
    #: Full head sha of each change in ``subset`` when it was evaluated.
    heads: Mapping[ChangeId, str] = field(default_factory=dict)
    #: Fingerprint of the validator that judged the tree (see
    #: :func:`mergeset.validation.fingerprint_of`). ``None`` on rows written
    #: before fingerprints, and on rows judged by a validator that has none.
    validator: Optional[str] = None
    #: Fingerprint of how conflicts were resolved when the set was merged
    #: (:data:`NO_RESOLVER`, or :func:`mergeset.oracle.resolver_fingerprint_of`).
    #: ``None`` on rows written before i2mint/mergeset#34. It matters only on a
    #: row whose outcome the resolver decided: see :attr:`merge_dependent`.
    resolver: Optional[str] = None
    #: The base's version of the tests this set's changes rewrote, run on the
    #: merged tree after it passed (ADR 0045). ``None`` when nothing was
    #: rewritten, the set failed, or the row predates the guard.
    oracle_guard: Optional[OracleGuard] = None
    #: True on the failure of a set run only because the search might have asked for it
    #: next (``at_once``). Nobody ran it again, so it speaks for this very set and not for
    #: larger ones, and it is run again before a conflict is made of it.
    guessed: bool = False
    #: True when this came from the log rather than from a real run. Not
    #: serialized: it is a fact about *this* lookup, not about the evaluation.
    cached: bool = False

    @property
    def ok(self) -> bool:
        """True iff the set evaluated as good."""
        return self.verdict is Verdict.PASS

    @property
    def suspects(self) -> Optional[ChangeSet]:
        """The changes a failed merge names, which the search shrinks within first.

        A textual merge failure stops at the change it choked on: ``merge.order``
        holds the changes merged up to it. The generic search (``culpa``) reads this
        attribute from any outcome that has it.
        """
        if self.merge is not None and not self.merge.ok and self.merge.order:
            return frozenset(self.merge.order)
        return None

    def to_jdict(self) -> dict:
        """JSON-able view; ``subset`` becomes a sorted list."""
        return {
            "subset": list(set_key(self.subset)),
            "verdict": self.verdict.value,
            "stage": self.stage.value if self.stage else None,
            "merge": self.merge.to_jdict() if self.merge else None,
            "validation": self._validation_jdict(),
            # Beside ``validation``, not inside it: releases before #17 build
            # ``ValidationOutcome(**validation)`` and would refuse the whole log
            # over one unknown key, while they ignore unknown top-level keys.
            # Beside ``merge`` for the same reason (see MergeOutcome).
            "merge_resolved_commit": (
                self.merge.resolved_commit if self.merge else None
            ),
            "validation_stages": (
                [s.to_jdict() for s in self.validation.stages]
                if self.validation
                else []
            ),
            "duration": self.duration,
            "at": self.at,
            "note": self.note,
            "base_sha": self.base_sha,
            "heads": dict(sorted(self.heads.items())),
            "validator": self.validator,
            "resolver": self.resolver,
            "oracle_guard": (
                self.oracle_guard.to_jdict() if self.oracle_guard else None
            ),
            **({"guessed": True} if self.guessed else {}),
        }

    def _validation_jdict(self) -> Optional[dict]:
        if self.validation is None:
            return None
        jdict = self.validation.to_jdict()
        del jdict["stages"]  # stored beside it; see ``to_jdict``
        return jdict

    @classmethod
    def from_jdict(cls, d: Mapping[str, Any]) -> "Evaluation":
        """Inverse of :meth:`to_jdict`."""
        merge = d.get("merge")
        validation = d.get("validation")
        if validation and d.get("validation_stages"):
            validation = {**validation, "stages": d["validation_stages"]}
        return cls(
            subset=frozenset(d["subset"]),
            verdict=Verdict(d["verdict"]),
            stage=Stage(d["stage"]) if d.get("stage") else None,
            merge=(
                MergeOutcome(**merge, resolved_commit=d.get("merge_resolved_commit"))
                if merge
                else None
            ),
            validation=ValidationOutcome.from_jdict(validation) if validation else None,
            duration=d.get("duration", 0.0),
            at=d.get("at"),
            note=d.get("note", ""),
            # Absent on rows written before pinning: they read back unpinned,
            # never dropped (i2mint/mergeset#23).
            base_sha=d.get("base_sha"),
            heads=dict(d.get("heads") or {}),
            # Absent on rows written before i2mint/mergeset#32: read back as
            # judged by an unknown validator, never dropped.
            validator=d.get("validator"),
            # Absent on rows written before i2mint/mergeset#34.
            resolver=d.get("resolver"),
            # Absent on rows written before the oracle guard (ADR 0045).
            oracle_guard=(
                OracleGuard.from_jdict(d["oracle_guard"])
                if d.get("oracle_guard")
                else None
            ),
            guessed=bool(d.get("guessed")),
        )

    @property
    def merge_dependent(self) -> bool:
        """True iff how conflicts were resolved decided this row's outcome.

        An assisted merge exists only because a resolver resolved it; a
        textual conflict stands only because none did. A clean merge is the
        same tree whatever the resolver, so its verdict answers any of them.

        >>> Evaluation(frozenset('a'), Verdict.PASS).merge_dependent
        False
        >>> Evaluation(frozenset('a'), Verdict.PASS,
        ...            merge=MergeOutcome(True, assisted=True)).merge_dependent
        True
        >>> Evaluation(frozenset('ab'), Verdict.FAIL,
        ...            merge=MergeOutcome(False, 'conflict')).merge_dependent
        True
        """
        assisted = self.merge is not None and self.merge.assisted
        return assisted or self.unresolved_conflict

    @property
    def unresolved_conflict(self) -> bool:
        """True iff the row is a textual conflict that no resolver resolved."""
        merge = self.merge
        return merge is not None and not merge.ok and merge.reason == "conflict"

    @property
    def pinned(self) -> bool:
        """True iff the row records which commits it was evaluated against."""
        return self.base_sha is not None


@runtime_checkable
class Evaluator(Protocol):
    """Callable that decides whether a change set is good.

    This is *the* expensive seam: one call is typically a merge plus a test run.
    """

    def __call__(self, subset: ChangeSet) -> Evaluation:
        """Evaluate ``subset`` and return the full record, not just a bit."""
        ...


#: A merge function: (changes to merge, in order) -> outcome + a tree to validate.
MergeFn = Callable[..., MergeOutcome]

#: A validation function: (path to a merged worktree) -> outcome.
ValidateFn = Callable[..., ValidationOutcome]


class MergesetError(Exception):
    """Base class for errors this package raises deliberately."""


class EvaluationAborted(MergesetError):
    """An evaluation could not be performed (``Verdict.ERROR``, ADR 0017).

    Raised by searches that return a plain answer and so have no room to say
    "unfinished" (``best_set_including``): returning ``None`` there would read
    as a finding ("no set keeps X") when the experiment never ran. ``why`` is
    the evaluation's note; ``conflicts`` are the (sound) conflicts established
    before it.
    """

    def __init__(self, why: str, conflicts=(), best_so_far=None):
        super().__init__(why)
        self.why = why
        self.conflicts = list(conflicts)
        #: A set that was validated before the abort (and keeps what was asked),
        #: not proven the heaviest; ``None`` when there is none.
        self.best_so_far = best_so_far


class CapabilityError(MergesetError):
    """A required external capability is missing; the message says how to fix it."""
