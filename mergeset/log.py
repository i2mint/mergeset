"""The evaluation log: append-only JSONL, and the single source of truth.

Every expensive evaluation is written here once and never re-run. The log also
carries the *monotone closure*: because good sets are (approximately) downward
closed, a passing set marks all of its subsets known-good, and a failing set
marks all of its supersets known-bad. That closure is computed lazily from the
stored rows rather than materialized, so the file stays small and honest.

Monotonicity is a strong prior, not a law: a change may contain the fix that
makes another change work, and flaky tests break it outright. Violations are
detected and reported (:meth:`EvaluationLog.monotonicity_violations`) instead of
being silently trusted.

The oracle is not fixed either: a change can edit or remove tests, and a subset
that leaves it out is judged by the base's stronger version. So a PASS is never
inferred for a subset that leaves out a change that rewrites the oracle
(``rewrites_oracle``, ADR 0044). FAIL still propagates upwards: when that is
wrong it costs a plan, never a safe-looking answer.

A row is an answer about *commits*, not about ids. Once the log is pinned
(:meth:`EvaluationLog.pin`) to the base and the head of each change in play,
only rows evaluated against those same commits count — rows about an older head
of a rewritten branch are kept on disk and in :attr:`EvaluationLog.rows`, and
simply not matched (i2mint/mergeset#23). The same holds for *what* was run:
rows judged by another validator (another command, other stages) are kept and
not matched (i2mint/mergeset#32).

A line that cannot be read (a run killed while it wrote, a row of another
version) is skipped and counted (:attr:`EvaluationLog.unreadable`): the log reads
as if it had not been written. A file with no line of a log in it is refused (ADR
0048).
"""

from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Tuple,
)

from mergeset.base import (
    NO_RESOLVER,
    UNKNOWN_FINGERPRINT,
    ChangeId,
    ChangeSet,
    Evaluation,
    MergesetError,
    Verdict,
    set_key,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


#: How a row starts: its keys are written sorted (``duration`` is the second one of the
#: rows written before they recorded their commits).
_ROW_START = re.compile(r'\{"at": "[^"]*", "(base_sha|duration)"')


def _line(jdict: dict) -> str:
    return json.dumps(jdict, sort_keys=True) + "\n"


def _objects(lines: Iterable) -> Tuple[List[dict], List[str]]:
    """The JSON objects in ``lines`` (text or bytes), and the lines that hold none.

    >>> _objects(['{"at": 1}', '', '{"at": 2, "no'])
    ([{'at': 1}], ['{"at": 2, "no'])
    """
    objects, unreadable = [], []
    for line in lines:
        if not line.strip():
            continue
        try:
            text = line if isinstance(line, str) else line.decode("utf-8")
            found = json.loads(text)
        except (ValueError, RecursionError):
            found = None
        if isinstance(found, dict):
            objects.append(found)
        else:
            unreadable.append(
                line if isinstance(line, str) else line.decode("utf-8", "replace")
            )
    return objects, unreadable


def _remains_of_a_log(cut: Iterable[str], whole: Iterable) -> bool:
    """Whether lines that hold no evaluation can be all that is left of a log: every
    whole one is a row (of another version), and one is whole or starts as a row does.

    >>> _remains_of_a_log(['{"at": "2026-01-01", "base_sha": "4', 'end"}'], [])
    True
    >>> _remains_of_a_log(['# Notes'], []), _remains_of_a_log([], [{'at': 0}])
    (False, False)
    """
    whole = list(whole)
    rows = [
        isinstance(d, dict) and isinstance(d.get("subset"), list) and "verdict" in d
        for d in whole
    ]
    return all(rows) and (bool(rows) or any(map(_ROW_START.match, cut)))


class JsonlLines:
    """Append-only sequence of JSON objects backed by one file.

    The default persistence seam of :class:`EvaluationLog`. Any object with
    ``append(jdict)`` and ``__iter__() -> Iterable[jdict]`` can replace it (an
    in-memory list, a ``dol`` store, a database table).

    >>> import tempfile, os
    >>> path = os.path.join(tempfile.mkdtemp(), 'x.jsonl')
    >>> lines = JsonlLines(path)
    >>> lines.append({'a': 1}); lines.append({'a': 2})
    >>> [d['a'] for d in lines]
    [1, 2]

    A line that holds no JSON object is left out, and is in the list ``unreadable``
    until the next reading. A backend built on this one hands that list on, or the log
    cannot say what was skipped; one that skips nothing needs no such attribute.
    """

    def __init__(self, path: str):
        self.path = str(path)
        self.unreadable: List[str] = []
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent:
            os.makedirs(parent, exist_ok=True)

    def append(self, jdict: dict) -> None:
        """Append one record, flushing immediately (crash-safe enough).

        On a line of its own: a file that ends inside a line, as a killed run or a full
        disk leaves it, gets a new line first, so that the cut row takes no other with it.
        """
        data = _line(jdict).encode("utf-8")
        with open(self.path, "a+b") as f:
            if f.seek(0, os.SEEK_END):
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    data = b"\n" + data
            f.write(data)

    def __iter__(self) -> Iterator[dict]:
        objects, self.unreadable = [], []
        if os.path.exists(self.path):
            with open(self.path, "rb") as f:
                objects, self.unreadable = _objects(f)
        return iter(objects)

    def __len__(self) -> int:
        return sum(1 for _ in self)


class StoreLines:
    r"""Lines backed by one key of a ``MutableMapping`` — the non-file backend.

    :class:`JsonlLines` is the right thing over a filesystem: ``open(..., 'a')``
    is a true append. An object store has no append, so this reads, concatenates
    and writes back. That is honest about the cost rather than pretending, and it
    is what lets the evaluation log — the source of truth — reach S3 through the
    same seam as everything else.

    A missing key reads as empty rather than raising, so a first run works.

    >>> backing = {}
    >>> lines = StoreLines(backing, 'run.jsonl')
    >>> list(lines)
    []
    >>> lines.append({'a': 1}); lines.append({'a': 2})
    >>> [d['a'] for d in lines]
    [1, 2]
    >>> backing['run.jsonl']
    '{"a": 1}\n{"a": 2}\n'
    """

    def __init__(self, store, key: str):
        self.store = store
        self.key = key
        self.unreadable: List[str] = []

    def _text(self) -> str:
        try:
            return self.store[self.key]
        except KeyError:
            return ""

    def append(self, jdict: dict) -> None:
        """Append one record by rewriting the value (no append primitive here)."""
        text = self._text()
        if text and not text.endswith("\n"):
            text += "\n"
        self.store[self.key] = text + _line(jdict)

    def __iter__(self) -> Iterator[dict]:
        objects, self.unreadable = _objects(self._text().splitlines())
        return iter(objects)

    def __len__(self) -> int:
        return sum(1 for _ in self)


class MemoryLines(list):
    """In-memory stand-in for :class:`JsonlLines` (tests, dry runs)."""

    def append(self, jdict: dict) -> None:  # noqa: D102 - list.append with a name
        list.append(self, jdict)


@dataclass(frozen=True)
class Known:
    """What the log already knows about a set, without re-evaluating it."""

    verdict: Optional[Verdict]  # None == unknown
    #: The recorded evaluation, when the set itself was evaluated.
    exact: Optional[Evaluation] = None
    #: The witness set that implied the verdict, when it was inferred.
    witness: Optional[ChangeSet] = None

    def __bool__(self) -> bool:
        return self.verdict is not None

    def answer(self, subset: ChangeSet) -> Evaluation:
        """The evaluation this knowledge stands for, as a cache hit returns it."""
        if self.exact is not None:
            return replace(self.exact, cached=True)
        return Evaluation(
            subset=subset,
            verdict=self.verdict,
            note=f"inferred from {set_key(self.witness)}",
            cached=True,
        )


@dataclass(frozen=True)
class Pins:
    """What a question is about: the base, each change's head sha, the validator.

    A row *matches* when it was merged onto the same base and every change it
    holds is in play with the same head. A row holding a change that is not in
    play does not match: its head for that change is unchecked, and such a row
    would otherwise surface as an "established" set recommending a change
    nobody asked about, or as a monotonicity violation between two heads of it.

    >>> from mergeset.base import Evaluation, Verdict
    >>> pins = Pins('B', {'a': 'A1', 'b': 'B1'})
    >>> row = Evaluation(frozenset('ab'), Verdict.PASS,
    ...                  base_sha='B', heads={'a': 'A1', 'b': 'B1'})
    >>> pins.matches(row)
    True
    >>> pins.matches(replace(row, heads={'a': 'A0', 'b': 'B1'}))  # a rewritten
    False
    >>> pins.matches(replace(row, base_sha='B0'))                 # base moved
    False
    >>> Pins('B', {'a': 'A1'}).matches(row)          # b is not in play
    False

    With a ``validator`` fingerprint, a row must also have been judged by that
    validator. A row recording none (written before i2mint/mergeset#32) is not
    refuted, only incomplete: see :attr:`EvaluationLog.unpinned`.

    >>> pins = Pins('B', {'a': 'A1', 'b': 'B1'}, validator='command:1')
    >>> pins.matches(replace(row, validator='command:1'))
    True
    >>> pins.refutes(replace(row, validator='command:2'))   # the command changed
    True
    >>> pins.matches(row), pins.refutes(row)                # recorded no validator
    (False, False)
    """

    base: str
    heads: Mapping[ChangeId, str]
    #: Fingerprint of the validator the question is asked of (``'unknown'``
    #: when it cannot say what it runs). ``None`` compares no validator at all.
    validator: Optional[str] = None
    #: How the question's sets are merged: ``'none'`` (conflicts stand), or the
    #: resolver's fingerprint (i2mint/mergeset#34). ``None`` compares none.
    resolver: Optional[str] = None

    def _resolved_alike(self, evaluation: Evaluation) -> Optional[bool]:
        """Whether ``evaluation`` was merged the way these pins merge.

        ``None`` when the row cannot tell (it records no resolver and its
        outcome depends on one). A clean merge is merged alike by every
        resolver; a conflict no resolver resolved stands when none is used,
        whoever recorded it; an assisted merge or a conflict a resolver
        declined answers only that resolver.

        >>> from mergeset.base import MergeOutcome
        >>> conflict = Evaluation(frozenset('ab'), Verdict.FAIL,
        ...     merge=MergeOutcome(False, 'conflict'), resolver='claude-code:1')
        >>> Pins('B', {}, resolver='none')._resolved_alike(conflict)
        True
        >>> Pins('B', {}, resolver='claude-code:2')._resolved_alike(conflict)
        False
        """
        if self.resolver is None or not evaluation.merge_dependent:
            return True
        if self.resolver == NO_RESOLVER:
            # Known without the row saying who resolved it: a conflict stands
            # without a resolver, and an assisted merge cannot happen without
            # one -- so even an old row (``trust_unpinned``) is decided here.
            return evaluation.unresolved_conflict
        if evaluation.resolver is None:
            return None
        return evaluation.resolver == self.resolver

    def _same_commits(self, evaluation: Evaluation) -> bool:
        if evaluation.base_sha != self.base:
            return False
        recorded = evaluation.heads
        return all(
            cid in self.heads and recorded.get(cid) == self.heads[cid]
            for cid in evaluation.subset
        )

    def refutes(self, evaluation: Evaluation) -> bool:
        """True iff what ``evaluation`` records shows it answers another question.

        Other commits, or another validator. A row that records too little to
        tell is not refuted -- it is incomplete (see :meth:`complete`).
        """
        if evaluation.pinned and not self._same_commits(evaluation):
            return True
        if self._resolved_alike(evaluation) is False:
            return True
        return (
            self.validator is not None
            and evaluation.validator is not None
            and evaluation.validator != self.validator
        )

    def complete(self, evaluation: Evaluation) -> bool:
        """True iff ``evaluation`` records everything these pins compare."""
        return (
            evaluation.pinned
            and (self.validator is None or evaluation.validator is not None)
            and self._resolved_alike(evaluation) is not None
        )

    def matches(self, evaluation: Evaluation) -> bool:
        """True iff ``evaluation`` was run against these commits, by this validator."""
        return self.complete(evaluation) and not self.refutes(evaluation)

    def stamp(self, evaluation: Evaluation) -> Evaluation:
        """``evaluation`` pinned to these commits and validator, where it is not.

        Pins naming no validator stamp :data:`~mergeset.base.UNKNOWN_FINGERPRINT`,
        never nothing: a row recording no validator reads as written before
        validators were recorded, and ``trust_unpinned`` would adopt it.
        """
        if not evaluation.pinned:
            heads = {c: self.heads[c] for c in evaluation.subset if c in self.heads}
            evaluation = replace(evaluation, base_sha=self.base, heads=heads)
        if evaluation.validator is None:
            evaluation = replace(
                evaluation, validator=self.validator or UNKNOWN_FINGERPRINT
            )
        if evaluation.resolver is None:
            evaluation = replace(
                evaluation, resolver=self.resolver or UNKNOWN_FINGERPRINT
            )
        return evaluation


class EvaluationLog:
    """Append-only record of evaluations, plus the monotone closure over it.

    Args:
        store: Persistence seam. A path (str/PathLike) is wrapped in
            :class:`JsonlLines`; pass :class:`StoreLines` to put the log in an
            artifact store (S3 and friends), or :class:`MemoryLines` for an
            ephemeral log. With no argument at all the log goes to the artifact
            store's ``evaluations/adhoc.jsonl`` — never the working directory.
        pins: The commits the questions are about (see :class:`Pins` and
            :meth:`pin`). Unpinned, every row counts, as before pinning existed;
            :func:`mergeset.analyze` always pins.
        trust_unpinned: Let rows that record no commits at all (written before
            i2mint/mergeset#23, or by an unpinned log), or no validator while
            the pins name one (written before i2mint/mergeset#32), count as
            matches once the log is pinned. Off by default, because such a row
            may be about a head that has since moved, or judged by a command
            that has since changed — which is the defect pinning exists to
            close. Turn it on only when you know neither has changed since those
            rows were written; it is the migration path for an old log. A row
            whose recorded commits or validator differ never counts.

    >>> log = EvaluationLog(MemoryLines())
    >>> from mergeset.base import Evaluation, Verdict
    >>> _ = log.record(Evaluation(frozenset({'a', 'b'}), Verdict.PASS))
    >>> bool(log.known(frozenset({'a'})))          # subset of a passing set
    True
    >>> log.known(frozenset({'a'})).verdict.value
    'pass'
    >>> _ = log.record(Evaluation(frozenset({'c', 'd'}), Verdict.FAIL))
    >>> log.known(frozenset({'a', 'c', 'd'})).verdict.value   # superset of a failing set
    'fail'
    >>> log.known(frozenset({'a', 'c'})).verdict is None
    True

    A subset that leaves out a change which edits or removes tests is judged
    by the base's version of them, so its PASS is not inferred:

    >>> log = EvaluationLog(MemoryLines(), rewrites_oracle={'c'})
    >>> _ = log.record(Evaluation(frozenset({'b', 'c'}), Verdict.PASS))
    >>> log.known(frozenset({'b'})).verdict is None, log.known(frozenset({'c'})).verdict.value
    (True, 'pass')
    """

    def __init__(
        self,
        store: Any = None,
        *,
        pins: Optional[Pins] = None,
        trust_unpinned: bool = False,
        rewrites_oracle: Any = (),
    ):
        if store is None:
            # Never ``./evaluations.jsonl``: that writes derived data into
            # whatever repository the caller happens to be standing in, which is
            # the default this package exists to have removed.
            from mergeset.storage import artifact_path

            store = JsonlLines(artifact_path("evaluations", "adhoc.jsonl"))
        elif isinstance(store, (str, os.PathLike)):
            store = JsonlLines(str(store))
        self.store = store
        self._trust_unpinned = trust_unpinned
        #: Every row, in log order, whatever commits it is about. Shared with
        #: every view made by :meth:`pinned`, so a row recorded through one
        #: is in all of them, and each decides for itself whether it counts.
        self._rows: List[Evaluation] = []
        no_evaluation = []
        for jdict in self.store:
            try:
                self._rows.append(Evaluation.from_jdict(jdict))
            except (AttributeError, KeyError, TypeError, ValueError):
                no_evaluation.append(jdict)
        cut = list(getattr(self.store, "unreadable", ()))
        #: How many lines were skipped because they hold no evaluation.
        self.unreadable: int = len(cut) + len(no_evaluation)
        if (
            self.unreadable
            and not self._rows
            and not _remains_of_a_log(cut, no_evaluation)
        ):
            # Some other file, which the next row would be written into.
            where = getattr(self.store, "path", None) or getattr(
                self.store, "key", "The store given"
            )
            raise MergesetError(
                f"{where} is not an evaluation log: none of its {self.unreadable} "
                "line(s) is a row of one. Name another file, or move this one away."
            )
        self.pins: Optional[Pins] = pins
        self._set_rewriters(rewrites_oracle)
        self._view: List[Evaluation] = []
        self._view_of = -1  # len(self._rows) when _view was computed

    # -- pinning -----------------------------------------------------------

    def pinned(
        self,
        *,
        base: str,
        heads: Mapping[ChangeId, str],
        validator: Optional[str] = None,
        resolver: Optional[str] = None,
        trust_unpinned: Optional[bool] = None,
        rewrites_oracle: Any = None,
    ) -> "EvaluationLog":
        """A view of this log scoped to ``base``, these heads and ``validator``.

        Same store, same rows; this log itself is left as it was, so a caller
        that hands one log to two analyses keeps its own view of it.

        >>> from mergeset.base import Evaluation, Verdict
        >>> log = EvaluationLog(MemoryLines())
        >>> view = log.pinned(base='B', heads={'a': 'A1'})
        >>> _ = view.record(Evaluation(frozenset('a'), Verdict.PASS))
        >>> log.pins is None, len(log), len(view)
        (True, 1, 1)
        >>> len(log.pinned(base='B', heads={'a': 'A2'}))
        0
        """
        view = copy.copy(self)
        view._view_of = -1
        if trust_unpinned is not None:
            view.trust_unpinned = trust_unpinned
        return view.pin(
            base=base,
            heads=heads,
            validator=validator,
            resolver=resolver,
            rewrites_oracle=rewrites_oracle,
        )

    def pin(
        self,
        *,
        base: str,
        heads: Mapping[ChangeId, str],
        validator: Optional[str] = None,
        resolver: Optional[str] = None,
        rewrites_oracle: Any = None,
    ) -> "EvaluationLog":
        """Scope *this* log to ``base``, these heads and ``validator``; returns ``self``.

        ``validator`` is the fingerprint of what the questions will be asked of
        (:func:`mergeset.validation.fingerprint_of`); ``None`` matches rows on
        commits alone. ``resolver`` is how their sets are merged
        (:func:`mergeset.oracle.resolver_fingerprint_of`): rows whose outcome a
        different resolver decided stop counting; ``None`` ignores it.
        ``rewrites_oracle``: the changes in play that edit or remove tests,
        as ids or as ``{id: rewritten paths}``
        (:func:`mergeset.oracle_delta.rewritten_paths`); a fact about these
        heads, so it is given with them. ``None`` keeps the current set.

        :meth:`pinned` is the same without changing this object.

        From here on, reading (:meth:`known`, :meth:`exact`, the closure,
        iteration, ``len``) sees only rows evaluated against these commits, and
        :meth:`record` stamps new rows with them. Nothing is removed: the other
        rows stay in the store and in :attr:`rows`, and are reported by
        :attr:`stale` and :attr:`unpinned`.

        >>> from mergeset.base import Evaluation, Verdict
        >>> log = EvaluationLog(MemoryLines()).pin(base='B', heads={'a': 'A1'})
        >>> _ = log.record(Evaluation(frozenset('a'), Verdict.PASS))
        >>> log.known(frozenset('a')).verdict.value
        'pass'
        >>> _ = log.pin(base='B', heads={'a': 'A2'})   # branch a was rewritten
        >>> log.known(frozenset('a')).verdict is None, len(log.rows), len(log.stale)
        (True, 1, 1)
        """
        self.pins = Pins(base, dict(heads), validator, resolver)
        if rewrites_oracle is not None:
            self._set_rewriters(rewrites_oracle)
        self._view_of = -1
        return self

    def _set_rewriters(self, rewrites_oracle: Any) -> None:
        """Take ids, or ``{id: rewritten paths}`` (the paths sharpen the violation check)."""
        if isinstance(rewrites_oracle, Mapping):
            paths = {k: tuple(v) for k, v in rewrites_oracle.items()}
        else:
            paths = {k: None for k in rewrites_oracle}
        #: Changes that edit or remove tests (or add test configuration): a
        #: subset leaving one out is judged by other tests (ADR 0044).
        self.rewrites_oracle: frozenset = frozenset(paths)
        #: What each of them rewrote, when known (``None``: not said).
        self.rewritten_paths: Dict[ChangeId, Optional[tuple]] = paths

    def _rewrite_explains(self, good: ChangeSet, bad: ChangeSet) -> frozenset:
        """The rewriters in ``good - bad`` that can explain ``bad`` failing.

        One that rewrote paths the failure of ``bad`` does not name cannot:
        ``bad`` failed on something the rewrite never touched. A failure that
        names no file, or a rewriter whose paths are not known, can.
        """
        rewrote = (good - bad) & self.rewrites_oracle
        if not rewrote:
            return frozenset()
        row = self.exact(bad)
        outcome = row.validation if row is not None else None
        named = (
            [
                *outcome.failing_files,
                *(t.split("::", 1)[0] for t in outcome.failing_tests),
            ]
            if outcome is not None
            else []
        )
        if not named:
            return frozenset(rewrote)
        from mergeset.base import _same_path

        return frozenset(
            cid
            for cid in rewrote
            if self.rewritten_paths.get(cid) is None
            or any(_same_path(p, f) for p in self.rewritten_paths[cid] for f in named)
        )

    @property
    def _evaluations(self) -> List[Evaluation]:
        """The rows that count, recomputed when rows were added (by any view)."""
        if self._view_of != len(self._rows):
            self._view = [e for e in self._rows if self._counts(e)]
            self._view_of = len(self._rows)
        return self._view

    def _counts(self, evaluation: Evaluation) -> bool:
        if self.pins is None:
            return True
        if self.pins.refutes(evaluation):
            return False
        if self.pins.complete(evaluation):
            return True
        # It records less than the pins compare (written before #23 or #32).
        if not self.trust_unpinned:
            return False
        # Even trusted, an old row can only speak for changes in play: one
        # holding another change would surface it in a fallback set.
        return evaluation.pinned or evaluation.subset <= self.pins.heads.keys()

    @property
    def trust_unpinned(self) -> bool:
        """Whether rows recording no commits count once the log is pinned."""
        return self._trust_unpinned

    @trust_unpinned.setter
    def trust_unpinned(self, value: bool) -> None:
        self._trust_unpinned = bool(value)
        self._view_of = -1

    @property
    def rows(self) -> List[Evaluation]:
        """Every row in the log, matching the pins or not, in log order."""
        return list(self._rows)

    @property
    def stale(self) -> List[Evaluation]:
        """Rows evaluated against other commits, or by another validator.

        Not wrong — about a different question — so kept, and not matched.
        """
        if self.pins is None:
            return []
        return [e for e in self._rows if self.pins.refutes(e)]

    @property
    def other_validator(self) -> List[Evaluation]:
        """The :attr:`stale` rows judged by a validator other than the pinned one.

        Usually a tier or ``--validate-command`` whose command was edited.
        """
        pinned = self.pins.validator if self.pins is not None else None
        if pinned is None:
            return []
        return [
            e for e in self._rows if e.validator is not None and e.validator != pinned
        ]

    @property
    def other_resolver(self) -> List[Evaluation]:
        """The :attr:`stale` rows whose outcome another resolver decided.

        An assisted PASS read by a run without the resolver, or a conflict
        recorded without one read by a run with one (i2mint/mergeset#34).
        """
        if self.pins is None:
            return []
        return [e for e in self._rows if self.pins._resolved_alike(e) is False]

    @property
    def unpinned(self) -> List[Evaluation]:
        """Rows recording too little to match that a pinned log is not counting.

        No commits (written before #23), or no validator while the pins name
        one (written before #32). All of them by default; with
        ``trust_unpinned``, only those holding a change that is not in play.
        Empty when the log is unpinned.
        """
        if self.pins is None:
            return []
        return [
            e for e in self._rows if not self.pins.refutes(e) and not self._counts(e)
        ]

    # -- reading -----------------------------------------------------------

    def __iter__(self) -> Iterator[Evaluation]:
        """The rows that count: all of them, or those matching the pins."""
        return iter(list(self._evaluations))

    def __len__(self) -> int:
        return len(self._evaluations)

    def __bool__(self) -> bool:
        """Always true.

        Without this, ``__len__`` makes an empty log falsy, and every
        ``log = log or EvaluationLog(...)`` silently discards the caller's log
        on the one run where it matters most: the first.
        """
        return True

    @property
    def passing(self) -> List[ChangeSet]:
        """Sets recorded as good, largest first."""
        return sorted(
            (e.subset for e in self._evaluations if e.verdict is Verdict.PASS),
            key=len,
            reverse=True,
        )

    @property
    def failing(self) -> List[ChangeSet]:
        """Sets recorded as bad, smallest first (smallest are the most useful)."""
        # A failure that a later run of the same set contradicted (a flake the
        # search confirmed, i2mint/mergeset#76) no longer speaks for its supersets.
        latest = {}
        for e in self._evaluations:
            if e.verdict in (Verdict.PASS, Verdict.FAIL):
                latest[e.subset] = e.verdict
        return sorted(
            (
                e.subset
                for e in self._evaluations
                if e.verdict is Verdict.FAIL and latest[e.subset] is Verdict.FAIL
            ),
            key=len,
        )

    def exact(self, subset: ChangeSet) -> Optional[Evaluation]:
        """The most recent evaluation of exactly this set, if any."""
        for e in reversed(self._evaluations):
            if e.subset == subset and e.verdict in (Verdict.PASS, Verdict.FAIL):
                return e
        return None

    def known(self, subset: ChangeSet) -> Known:
        """What we know about ``subset`` without evaluating it.

        Exact hits win; otherwise the monotone closure decides, preferring the
        cheapest witness (the largest passing superset, the smallest failing
        subset). A passing superset is a witness only when every change it
        holds beyond ``subset`` leaves the oracle alone: leaving out a change
        that edits or removes tests brings back the base's version of them,
        which ``good`` was never judged by (ADR 0044). A failing subset is one only
        when the search needed it: a set run on a guess may have failed by chance,
        and nothing was built on it that would have shown so.

        >>> log = EvaluationLog(MemoryLines())
        >>> _ = log.record(Evaluation(frozenset("a"), Verdict.FAIL, guessed=True))
        >>> log.known(frozenset("a")).verdict.value, log.known(frozenset("ab")).verdict
        ('fail', None)
        """
        exact = self.exact(subset)
        if exact is not None:
            return Known(exact.verdict, exact=exact)
        for good in self.passing:  # largest first
            if subset <= good and not (good - subset) & self.rewrites_oracle:
                return Known(Verdict.PASS, witness=good)
        for bad in self.failing:  # smallest first
            if bad <= subset and not self.exact(bad).guessed:
                return Known(Verdict.FAIL, witness=bad)
        return Known(None)

    def minimal_failing_sets(self) -> List[ChangeSet]:
        """Recorded failing sets with no recorded failing proper subset.

        These are the *conflicts* the solver hits. They are minimal with respect
        to what has been observed, which is not necessarily globally minimal —
        the solver shrinks them further with QuickXplain as it goes. A set run on a
        guess that failed inside one that passed is left out: a chance failure, which
        nobody had a reason to run again.
        """
        passing = self.passing
        failing = [
            bad
            for bad in self.failing
            if not (
                self.exact(bad).guessed
                and any(
                    bad < good and not self._rewrite_explains(good, bad)
                    for good in passing
                )
            )
        ]
        return [s for s in failing if not any(other < s for other in failing)]

    def maximal_passing_sets(self) -> List[ChangeSet]:
        """Recorded passing sets with no recorded passing proper superset."""
        passing = self.passing
        return [s for s in passing if not any(s < other for other in passing)]

    def monotonicity_violations(self) -> List[Tuple[ChangeSet, ChangeSet]]:
        """``(good, bad)`` pairs where a *subset* of a good set was seen failing.

        A non-empty result means the downward-closure assumption broke here:
        a flaky test, a non-deterministic build, or a change that *fixes*
        another. Reported, never silently smoothed over.

        A pair whose difference holds a change that rewrote the tests the
        smaller set failed is not one: the two sets were judged by different
        tests. See :meth:`oracle_rewrite_pairs`. A rewrite of other tests
        explains nothing, and the pair is still reported.
        """
        out = []
        for good in self.passing:
            for bad in self.failing:
                if (bad < good or bad == good) and not self._rewrite_explains(
                    good, bad
                ):
                    out.append((good, bad))
        return out

    def violations_by_weight(
        self,
    ) -> Tuple[List[Tuple[ChangeSet, ChangeSet]], List[Tuple[ChangeSet, ChangeSet]]]:
        """:meth:`monotonicity_violations`, each pair once, in two groups: those that
        put the results in doubt, and those whose smaller set failed only when it ran on
        a guess. No larger set was judged by such a failure (:meth:`known`), so it says
        no more than that the check may be flaky.

        >>> log = EvaluationLog(MemoryLines())
        >>> for failed, guessed in ("a", True), ("b", False):
        ...     _ = log.record(Evaluation(frozenset(failed), Verdict.FAIL, guessed=guessed))
        >>> _ = log.record(Evaluation(frozenset("ab"), Verdict.PASS))
        >>> [[set_key(bad) for _, bad in pairs] for pairs in log.violations_by_weight()]
        [[('b',)], [('a',)]]
        """
        needed = {e.subset for e in self if e.verdict is Verdict.FAIL and not e.guessed}
        pairs = list(dict.fromkeys(self.monotonicity_violations()))
        return (
            [(good, bad) for good, bad in pairs if bad in needed],
            [(good, bad) for good, bad in pairs if bad not in needed],
        )

    def oracle_rewrite_pairs(self) -> List[Tuple[ChangeSet, ChangeSet, ChangeSet]]:
        """``(good, bad, rewriters)``: a subset failed, a superset passed, and
        the superset adds changes that edit or remove tests.

        Not a monotonicity violation: the superset was judged by the rewritten
        tests, the subset by the base's. Either the added change fixes the
        subset, or its rewrite hides what the subset fails. The oracle guard
        (ADR 0045) is what tells them apart.

        >>> log = EvaluationLog(MemoryLines(), rewrites_oracle={'c'})
        >>> _ = log.record(Evaluation(frozenset('b'), Verdict.FAIL))
        >>> _ = log.record(Evaluation(frozenset('bc'), Verdict.PASS))
        >>> log.monotonicity_violations(), [set_key(r) for *_, r in log.oracle_rewrite_pairs()]
        ([], [('c',)])
        """
        out = []
        for good in self.passing:
            for bad in self.failing:
                rewrote = self._rewrite_explains(good, bad) if bad < good else None
                if rewrote:
                    out.append((good, bad, rewrote))
        return out

    # -- writing -----------------------------------------------------------

    def record(self, evaluation: Evaluation) -> Evaluation:
        """Append ``evaluation`` and return it.

        ``at`` is stamped if absent, and so are the pinned commits: a row that
        does not say what it was run against cannot be told apart from one
        about a branch that has since been rewritten.
        """
        if evaluation.at is None:
            evaluation = replace(evaluation, at=_now())
        if self.pins is not None:
            evaluation = self.pins.stamp(evaluation)
        self.store.append(evaluation.to_jdict())
        self._rows.append(evaluation)
        return evaluation

    def caching(
        self, evaluate: Callable[[ChangeSet], Evaluation], *, infer_pass: bool = True
    ):
        """Wrap ``evaluate`` so known sets are answered from the log.

        The returned callable is what the solver should be handed: it never
        spends a real evaluation on a set the log can already decide.

        ``infer_pass=False`` runs a set whose PASS would only be *inferred*
        from a passing superset, and records it: for a caller that needs an
        exact PASS behind every claim (a cheaper tier on the way to a deeper
        one). Exact rows and inferred FAILs are still answered from the log.

        >>> log = EvaluationLog(MemoryLines())
        >>> _ = log.record(Evaluation(frozenset('ab'), Verdict.PASS))
        >>> runs = []
        >>> def run(s):
        ...     runs.append(set_key(s))
        ...     return Evaluation(s, Verdict.PASS)
        >>> log.caching(run)(frozenset('a')).cached, runs
        (True, [])
        >>> log.caching(run, infer_pass=False)(frozenset('a')).cached, runs
        (False, [('a',)])
        """

        def cached(subset: ChangeSet) -> Evaluation:
            known = self.known(subset)
            inferred_pass = known.exact is None and known.verdict is Verdict.PASS
            if known and (infer_pass or not inferred_pass):
                return known.answer(subset)
            return self.record(evaluate(subset))

        return cached


def rewriters_recorded(rows: Iterable[Evaluation]) -> Dict[ChangeId, tuple]:
    """``{change: test paths it rewrote}``, as the rows' oracle guards say.

    A log read without the changes in hand (``show-log``) learns from this
    which changes rewrote tests, so a pair explained by a rewrite is not shown
    as a monotonicity violation (ADR 0044, i2mint/mergeset#88). A set that
    passed with a rewriter in it carries a guard, which is the side that counts.
    """
    paths: Dict[ChangeId, dict] = {}
    for row in rows:
        guard = row.oracle_guard
        if guard is None:
            continue
        for record in (guard.restored, guard.skipped):
            for change, rewritten in record.items():
                paths.setdefault(change, {}).update(dict.fromkeys(rewritten))
    return {change: tuple(found) for change, found in paths.items()}


def sets_evaluated(log: EvaluationLog) -> Iterable[Tuple[Tuple[str, ...], str]]:
    """Yield ``(sorted ids, verdict)`` for every row — handy for reports."""
    for e in log:
        yield set_key(e.subset), e.verdict.value
