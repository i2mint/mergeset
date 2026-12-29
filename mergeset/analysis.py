"""The facade: one call that goes from a repository to a merge plan.

``analyze`` is the "simple thing made simple" entry point. It wires together the
pieces — sources, cheap pre-oracles, file-overlap decomposition, the expensive
oracle, the log, the search — with defaults that work out of the box, and every
piece stays replaceable by one keyword argument.

The order of operations is the whole point, because it is the order of *cost*:

1. free: per-change CI status (a red singleton is a conflict of size one);
2. milliseconds: pairwise ``git merge-tree`` textual conflicts;
3. milliseconds: file-overlap components — independent subproblems;
4. minutes each: the real merge-and-test oracle, only on what is left.
"""

from __future__ import annotations

import os
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from functools import partial, wraps
from collections.abc import Mapping, MutableMapping
from typing import (
    AbstractSet,
    Any,
    Callable,
    Collection,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from mergeset.base import (
    Change,
    ChangeId,
    ChangeSet,
    Evaluation,
    MergesetError,
    OracleGuard,
    ValidationOutcome,
    Verdict,
    _same_path,
    set_key,
)
from mergeset.gitops import (
    branch_names,
    changed_files,
    changed_paths_status,
    git,
    git_names,
    singleton_textual_conflicts,
    check_git_capability,
    is_ancestor,
    merge_base,
    pairwise_textual_conflicts,
    resolve,
    shown_name,
)
from mergeset.attribution import (
    Direction,
    direction_of,
    git_diff_reader,
    probe_direction,
    suspects as attribute_suspects,
)
from mergeset.batching import (
    AUTO,
    BatchSize,
    MIN_CHANGES_MEASURED,
    batch_size_for,
    check_batch_size,
    split_into_batches,
)
from mergeset.confirm import confirming_run
from mergeset.log import EvaluationLog, MemoryLines
from mergeset.oracle import (
    Resolver,
    git_oracle,
    merge_order,
    oracle_resolving_as,
    resolver_fingerprint_of,
)
from mergeset.oracle_delta import (
    Classifier,
    OracleDelta,
    default_oracle_classifier,
    git_oracle_deltas,
    rewritten_paths,
    run_overlaid,
)
from mergeset.history import FailFirst, FailureHistory
from mergeset.probe import Probing
from mergeset.solve import (
    SHRINKS,
    SearchState,
    SplitFailures,
    SPLIT_AFTER,
    as_split,
    combine_components,
    find_maximal_good_sets,
    independent_components,
    ordered,
    quickxplain,
)
from mergeset.stacks import close_down
from mergeset.sources import detect_stacks, size_weight
from mergeset.stats import log_statistics
from mergeset.storage import evaluation_lines
from mergeset.together import run_together
from mergeset.validation import (
    fingerprint_of,
    narrowed_validation,
    pytest_validation,
    recorded_fingerprint,
    rerun_validation,
)

#: ``analyze(risk=HISTORY)``: each change's failure prior from the log's history.
HISTORY = "history"
from mergeset.stacks import (
    close_up,
    cone_weights,
    count_closed_subsets,
    stack_roots,
    tips,
)


#: Failure probability from which a change is worth running alone first (#70).
DFLT_RISK_THRESHOLD = 0.3


def at_tiers(names: Iterable[str]) -> str:
    """Where, for a reader: nothing for the unnamed tier of an untiered run.

    >>> at_tiers([""]), at_tiers(["deep", "unit"])
    ('', ' at tier `deep`, `unit`')
    """
    named = ", ".join(f"`{name}`" for name in names if name)
    return f" at tier {named}" if named else ""


@dataclass(frozen=True)
class Weakening:
    """Rewritten tests whose base version fails on a set that passes with the rewrite."""

    #: The rewriting changes; the failure is of one of them when it names no file.
    changes: Tuple[ChangeId, ...]
    #: The paths whose base version was put back.
    paths: Tuple[str, ...]
    #: Whether that version is known to pass on the rewriting change's own code.
    judged_alone: bool
    #: The tiers that found it, deepest first; ``("",)`` when not tiered.
    tiers: Tuple[str, ...]


@dataclass
class Analysis:
    """Everything a run learned. Every field is derivable from ``log`` + git."""

    repo: str
    base: str
    base_sha: str
    changes: List[Change]
    #: Full head sha of each change, resolved once at the start. Everything that
    #: merges uses these, never the refs, so what is recorded is what was merged.
    head_shas: Dict[ChangeId, str] = field(default_factory=dict)
    maximal_sets: List[ChangeSet] = field(default_factory=list)
    conflicts: List[ChangeSet] = field(default_factory=list)
    textual_conflicts: List[Tuple[ChangeId, ChangeId, List[str]]] = field(
        default_factory=list
    )
    components: List[ChangeSet] = field(default_factory=list)
    files_by_change: Dict[ChangeId, List[str]] = field(default_factory=dict)
    #: What each change does to the oracle: the tests, test configuration and
    #: fixtures it adds, edits or removes (ADR 0043). Empty when the analysis
    #: was run with ``oracle_classifier=None``.
    oracle_deltas: Dict[ChangeId, OracleDelta] = field(default_factory=dict)
    #: Conflicts whose failing test belongs to one of their changes, with
    #: which way they point ("A's test fails on B's code", ADR 0046).
    directions: List[Direction] = field(default_factory=list)
    stacks: Dict[ChangeId, ChangeId] = field(default_factory=dict)
    #: The ``stacks`` edges whose child head really contains the parent's head,
    #: so merging the child brings the parent along. Only these let the oracle
    #: merge a tip alone; any other parent is merged explicitly, or the row
    #: would name a parent head that was never in the tree (#23).
    merged_through: Dict[ChangeId, ChangeId] = field(default_factory=dict)
    #: Cost of dropping each change *including its descendant cone*.
    weights: Dict[ChangeId, float] = field(default_factory=dict)
    #: Cost of the change on its own, before the cone is accounted for.
    own_weights: Dict[ChangeId, float] = field(default_factory=dict)
    #: Changes that will not even merge onto base alone -> conflicting files.
    singleton_conflicts: Dict[ChangeId, List[str]] = field(default_factory=dict)
    #: Whether the per-component answers were trusted to combine, or whether a
    #: global search had to verify them. See ``analyze(component_local=...)``.
    components_combined: bool = False
    #: The confirm tier whose search aborted, when one did after the screen
    #: finished (``None``: the screen itself aborted, or nothing did).
    aborted_tier: Optional[str] = None
    #: A phase after the tiers that aborted (``"--must-include"``): the tiers'
    #: results are complete, only that phase's answer is missing.
    aborted_phase: Optional[str] = None
    #: Sets reported without ever having been evaluated as a whole. Empty is the
    #: normal case. See :meth:`merge_plan`'s ``verified`` and ADR 0025.
    unverified_sets: List[ChangeSet] = field(default_factory=list)
    log: Optional[EvaluationLog] = None
    #: Each tier's log, cheapest first, when validation was tiered
    #: (:func:`mergeset.analyze_tiered`); ``log`` is then the first of them.
    #: Empty otherwise. What reports read to show every tier's work, not only
    #: the screen's (i2mint/mergeset#29).
    tier_logs: Dict[str, EvaluationLog] = field(default_factory=dict)
    #: The narrowed checks' own log, when the search narrowed failures to the
    #: failing tests (``analyze(narrow_to_failing=True)``, i2mint/mergeset#72).
    #: Kept apart from ``log``: a narrowed PASS is no answer to the full check.
    #: With tiers, one log for all of them, each row pinned to its own check.
    narrowed_log: Optional[EvaluationLog] = None
    #: What the resolver did with each conflict this run, shared by every oracle so that
    #: a conflict is paid for once (``git_oracle(answers=)``).
    resolver_answers: dict = field(default_factory=dict, repr=False)
    #: Narrowed runs that a deeper tier's search did not count against its budget.
    uncounted_narrowed: int = 0
    #: What the fail-first probe did (``analyze(fail_first=...)``), when it was on.
    probing: Optional[Probing] = None
    #: The probes' own log: their FAILs steer the search and are never the full
    #: check's answer, so they are kept apart from ``log``.
    probe_log: Optional[EvaluationLog] = None
    searches: List[SearchState] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    #: Why the base itself failed validation, when it did and the run was asked
    #: to report that (``analyze(base_failure="report")``). ``None`` otherwise.
    #: A failure here is *pre-existing*: it belongs to the base, no change is
    #: blamed for it, and no culprit search ran (i2mint/mergeset#68).
    pre_existing: Optional[str] = None

    @property
    def suspected_flakes(self) -> List[ChangeSet]:
        """Failing sets that passed when run again, over every search (#76)."""
        return [f for state in self.searches for f in state.suspected_flakes]

    @property
    def by_id(self) -> Dict[ChangeId, Change]:
        """Changes keyed by id."""
        return {c.id: c for c in self.changes}

    def logs_deepest_first(self) -> Dict[str, EvaluationLog]:
        """Every tier's log by name, or the one log under ``""`` when not tiered."""
        if self.tier_logs:
            return dict(reversed(list(self.tier_logs.items())))
        return {"": self.log} if self.log is not None else {}

    def oracle_guards_of(self, subset: ChangeSet) -> Dict[str, Optional[OracleGuard]]:
        """The oracle guard of each tier that passed exactly ``subset``, deepest first.

        Keyed by tier name (``""`` when validation was not tiered); ``None`` where that
        tier's PASS row carries no guard. A guard speaks only for the tests its own tier
        runs, so one that held at a deep tier does not answer for a cheaper one
        (ADR 0045, i2mint/mergeset#145).
        """
        rows = {
            tier: log.exact(frozenset(subset))
            for tier, log in self.logs_deepest_first().items()
        }
        return {
            tier: row.oracle_guard
            for tier, row in rows.items()
            if row is not None and row.verdict is Verdict.PASS
        }

    def oracle_guard_of(self, subset: ChangeSet) -> Optional[OracleGuard]:
        """The one guard to show for ``subset``: the deepest that failed, else the deepest.

        ``None`` when that PASS row carries none, or nothing passed ``subset`` exactly.
        """
        guards = list(self.oracle_guards_of(subset).values())
        failed = [g for g in guards if g is not None and not g.ok]
        return next(iter(failed or guards), None)

    def weakenings_of(self, subset: ChangeSet) -> List[Weakening]:
        """What the guards of every tier that passed ``subset`` found, once each."""
        tiers: Dict[tuple, List[str]] = {}
        for tier, guard in self.oracle_guards_of(subset).items():
            if guard is None or not guard.weakened_by:
                continue
            who = guard.weakened_by
            paths = tuple(p for cid in who for p in guard.restored.get(cid, ()))
            judged = not set(who) & set(guard.unjudged)
            tiers.setdefault((who, paths, judged), []).append(tier)
        return [Weakening(*found, tuple(names)) for found, names in tiers.items()]

    def unguarded_tiers_of(self, subset: ChangeSet) -> List[str]:
        """The tiers whose PASS of ``subset`` should carry a guard to rely on, and does not.

        Such a row was written without one (an older release, or a run with no
        classifier), or its guard did not show that it ran the tests: never guarded is
        not "guard held". A guard with nothing to run is neither:
        :func:`note_oracle_rewrites` says that one. ``[""]`` for the one log of an
        untiered run, and when nothing passed ``subset`` exactly.
        """
        rewritten = any(
            self.oracle_deltas.get(c) and self.oracle_deltas[c].rewrites for c in subset
        )
        if len(subset) < 2 or not rewritten:
            return []
        guards = self.oracle_guards_of(subset) or {"": None}
        return [
            tier
            for tier, g in guards.items()
            if g is None or (g.ok and not g.shown and not g.nothing_restored)
        ]

    @property
    def pinned_changes(self) -> List[Change]:
        """The changes with ``head`` replaced by the sha it resolved to.

        A branch that moves mid-run must not have its new commits merged under
        a row pinned to the old ones; merging the resolved shas rules that out.
        """
        return [
            replace(c, head=self.head_shas[c.id]) if c.id in self.head_shas else c
            for c in self.changes
        ]

    @property
    def evaluations(self) -> int:
        """How many expensive evaluations this analysis rests on.

        In a tiered run, those of the first tier (``log``); every tier's count
        is :attr:`evaluations_by_tier`, which is what the reports show.

        Counted from the **log**, which is the source of truth, not from the
        search state, which only knows what *this process* ran. Regenerating a
        report from a complete log spends nothing, and the search-state number
        then reads 0 — so the better the cache worked, the more the archived
        report understated the work. A real 18-candidate run that cost 9
        evaluations and 344 s reported "0 expensive evaluations spent".

        Rows are counted when they decided something about this candidate set:
        a recorded PASS or FAIL (an ERROR established nothing) over a subset of
        the changes in play (so an older run's rows for a different candidate
        set in the same log are not claimed as this analysis's work). The base
        check counts — it is an evaluation, and on a real project it is one of
        the slowest.
        """
        if self.log is None:
            return self.evaluations_this_run
        return self._decided(self.log)

    @property
    def evaluations_by_tier(self) -> Dict[str, int]:
        """:attr:`evaluations`, per tier, cheapest first; empty when untiered."""
        return {name: self._decided(log) for name, log in self.tier_logs.items()}

    def _decided(self, log: EvaluationLog) -> int:
        ids = frozenset(c.id for c in self.changes)
        return sum(
            1
            for e in log
            if e.verdict in (Verdict.PASS, Verdict.FAIL) and e.subset <= ids
        )

    @property
    def narrowed_evaluations(self) -> int:
        """Evaluations this run that ran only a narrowed check (the failing tests).

        Not part of :attr:`evaluations`, which counts full validations.
        """
        return self.uncounted_narrowed + sum(
            state.narrowed_evaluations for state in self.searches
        )

    @property
    def evaluations_this_run(self) -> int:
        """How many expensive evaluations *this process* spent.

        The number a progress display wants — 0 on a re-run is correct here and
        misleading in a report. See :attr:`evaluations`.
        """
        return sum(s.evaluations for s in self.searches)

    @property
    def exhausted(self) -> bool:
        """True iff every component's search finished rather than hit a budget."""
        return all(s.exhausted for s in self.searches) if self.searches else False

    @property
    def answered(self) -> bool:
        """Whether the search that gives the answer finished: the one across the batches
        when there was one, whatever the searches before it."""
        if self.searches and not self.components_combined:
            return self.searches[-1].exhausted
        return self.exhausted

    def parts_of(self, subset: ChangeSet) -> List[ChangeSet]:
        """What ``subset`` has in each of the components; itself when there are none."""
        parts = [subset & component for component in self.components or [subset]]
        return [part for part in parts if part] or [subset]

    @property
    def aborted(self) -> Optional[str]:
        """Why a search stopped on an ``ERROR``, or ``None``.

        An abort is not a budget stop (ADR 0017, 0036): the run could not do
        what it was asked, and what it reports is only what it had established.
        """
        return next((s.error for s in self.searches if s.error), None)

    def merge_plan(self) -> List[dict]:
        """One entry per maximal set: what to merge, in what order, what it drops.

        This is the deliverable — "merge these, in this order, and you lose these".
        """
        all_ids = frozenset(c.id for c in self.changes)
        by_id = self.by_id
        unverified = {frozenset(s) for s in self.unverified_sets}
        plans = []
        for subset in self.maximal_sets:
            dropped = all_ids - subset
            # Only edges git confirmed: a child that lags its parent does not
            # bring the parent's current head, so the parent is merged too --
            # exactly as the oracle did when it validated this set.
            merge_these = tips(subset, self.merged_through)
            guard = self.oracle_guard_of(subset)
            weakenings = self.weakenings_of(subset)
            unguarded_at = self.unguarded_tiers_of(subset)
            plans.append(
                {
                    "changes": list(merge_order(subset, by_id)),
                    # Merging a stack's tip brings its ancestors along, so these
                    # are the merges you actually perform.
                    "merge": list(merge_order(merge_these, by_id)),
                    "dropped": list(set_key(dropped)),
                    "dropped_weight": round(
                        sum(self.weights.get(i, 1.0) for i in dropped), 3
                    ),
                    "kept_weight": round(
                        sum(self.weights.get(i, 1.0) for i in subset), 3
                    ),
                    "size": len(subset),
                    # False means: this exact set was never merged and validated
                    # as a whole. It is a *combination* of answers, and a
                    # whole-repo validator can object to a combination it has
                    # never seen. Do not present such a plan as a result.
                    "verified": frozenset(subset) not in unverified,
                    # The changes whose rewritten tests this set passes only
                    # in their rewritten form: the base's version fails here
                    # though it passes on their own code (ADR 0045), at any tier.
                    "oracle_weakened": sorted(
                        {cid for found in weakenings for cid in found.changes}
                    ),
                    # Which tests, whose, and the tiers that say so (none is named
                    # when not tiered).
                    "oracle_weakenings": [
                        {
                            "changes": list(found.changes),
                            "paths": list(found.paths),
                            "tiers": [tier for tier in found.tiers if tier],
                        }
                        for found in weakenings
                    ],
                    "oracle_guard": guard.to_jdict() if guard else None,
                    "oracle_unguarded": bool(unguarded_at),
                    "oracle_unguarded_at": [tier for tier in unguarded_at if tier],
                }
            )
        # Unverified plans rank last however cheap they look: a plan nobody ran
        # is not a better answer than a smaller one somebody did. A plan that
        # passes only under weakened tests ranks after the plans that do not.
        plans.sort(
            key=lambda p: (
                not p["verified"],
                bool(p["oracle_weakened"]),
                p["oracle_unguarded"],
                p["dropped_weight"],
                -p["size"],
            )
        )
        # Rank is assigned *after* ordering, so "Plan 1" is the first plan the
        # reader sees. Numbering before the sort made the two disagree.
        for rank, plan in enumerate(plans, start=1):
            plan["rank"] = rank
        return plans


def analyze(
    repo: str,
    changes: Sequence[Change],
    *,
    base: Optional[str] = None,
    validate: Optional[Callable[[str], ValidationOutcome]] = None,
    resolver: Optional[Resolver] = None,
    log: Optional[EvaluationLog] = None,
    log_path: Optional[str] = None,
    trust_unpinned: Optional[bool] = None,
    artifacts: Optional[Mapping[str, MutableMapping]] = None,
    weight: Optional[Callable[[Change], float]] = None,
    pairwise_preoracle: Optional[bool] = None,
    decompose: bool = True,
    batch_size: BatchSize = None,
    failure_rate: Optional[float] = None,
    component_local: Optional[bool] = None,
    use_ci_status: bool = True,
    trust_green_ci: Union[bool, Collection[str]] = False,
    check_base: bool = True,
    base_failure: str = "raise",
    narrow_to_failing: bool = False,
    narrowed_log: Optional[EvaluationLog] = None,
    shrink: Union[str, Callable[..., ChangeSet]] = quickxplain,
    split_failures: SplitFailures = None,
    risk: Union[None, str, Callable[[Change], float]] = None,
    risk_threshold: float = DFLT_RISK_THRESHOLD,
    fail_first: Union[None, bool, FailFirst] = None,
    history: Optional[FailureHistory] = None,
    confirm_conflicts: bool = True,
    max_evaluations: Optional[int] = None,
    max_seconds: Optional[float] = None,
    max_sets: Optional[int] = None,
    at_once: int = 1,
    worktree_root: Optional[str] = None,
    reuse_worktree: Optional[str] = None,
    oracle_classifier: Optional[Classifier] = default_oracle_classifier,
    on_event: Optional[Callable[[str, dict], None]] = None,
) -> Analysis:
    """Find the maximal sets of ``changes`` that merge and validate on ``base``.

    Args:
        repo: Path to the git repository.
        changes: Candidate changes (see :mod:`mergeset.sources`).
        base: What to merge onto. Default: the merge base of every change's own
            base, which is the only choice that is fair to all of them.
        validate: ``worktree -> ValidationOutcome``; default is a fail-fast
            pytest run. Pass ``merge_only_validation()`` for a free first pass.
        resolver: Optional AI-assisted conflict resolver (results are flagged).
        artifacts: The artifact stores, as a ``{kind: MutableMapping}`` mall (see
            :func:`mergeset.storage.artifact_mall`). This is the storage seam:
            pass a mall over S3 and the evaluation log goes to S3 with no other
            change. Default: local files under ``~/.local/share/mergeset/``.
        log / log_path: The evaluation log — the single source of truth. Defaults
            to ``<artifact root>/evaluations/<repo-slug>.jsonl`` (see
            :mod:`mergeset.storage`), *outside* the analysed repository. Reusing
            an existing one makes a re-run nearly free. Only rows evaluated
            against the same base and heads, by the same validator, are reused
            (see ADR 0028 and :func:`mergeset.validation.fingerprint_of`).
        trust_unpinned: Reuse log rows written before rows recorded their
            commits or their validator (an old log). Default: the log's own
            setting, which is off. Only when neither the heads nor the
            validator have changed since those rows were written.
        weight: ``Change -> cost of dropping it``; default is size-based.
        pairwise_preoracle: Use ``git merge-tree`` to find textual conflicts for
            free before spending any evaluation, and exclude them. ``None`` (the
            default) means on, unless a ``resolver`` is given: those conflicts
            are what it is for, so each is offered to it once, up front, and
            only the ones it declines are excluded (ADRs 0034, 0042). Pass
            ``True`` to exclude them all even then, ``False`` to skip the
            pre-oracle.
        decompose: Use file-overlap components to find conflicts cheaply. The
            components are always searched first, because a conflict found
            inside a small component is a conflict found for a fraction of the
            price; whether their answers are then *trusted* to combine is
            ``component_local``.
        component_local: Assert that the validator cannot see across
            components — i.e. that two changes touching disjoint files can never
            fail together. True for a merge-only or per-file validator; **false
            for any whole-repo test run**, which can fail on generated
            artifacts, barrel exports, snapshots, type checks or project-wide
            lint that no changed-file overlap predicts. When false (the
            default), the combined result is verified by a global search seeded
            with every conflict the components found. ``None`` (the default)
            asks the validator: one may set ``validate.component_local = True``
            to declare it, as :func:`~mergeset.validation.merge_only_validation`
            does.
        check_base: Evaluate the base commit on its own before anything else, so
            a broken base or a misconfigured validator is a refusal rather than
            15 confident failures.
        base_failure: What to do when the base fails its own check: ``"raise"``
            (default) refuses with an error; ``"report"`` returns an analysis
            with :attr:`Analysis.pre_existing` set, blames no change, runs no
            culprit search, and leaves the base row in the evaluation log
            (i2mint/mergeset#68).
        confirm_conflicts: Run each minimal conflict once more, for real
            (never from the log), before recording it (i2mint/mergeset#76).
            Under monotone validation only a FAIL can be a flake, and only a
            failure that decides something (the conflict that drops a change)
            matters, so this costs one run per conflict where retrying every
            failure (:func:`~mergeset.validation.flake_tolerant`, kept for
            whole-run paranoia) runs every genuine failure twice. A conflict
            that does not reproduce is not recorded: it is listed in
            :attr:`Analysis.suspected_flakes`, noted, and its failing set is
            searched again. ``False`` records a conflict on its first failure.
        narrow_to_failing: Once a set fails, shrink it to a conflict with
            only the check that reproduces that failure (the failing tests;
            the stages up to the failing one), when the validator can narrow
            itself (:func:`~mergeset.validation.narrowed_validation`). Each
            narrowed check is first run on the base (a test that fails alone
            is no culprit test); the conflict it finds is confirmed with the
            full validator before it is recorded, and the recommended sets are
            always full validations. Narrowed verdicts go to their own log
            (:attr:`Analysis.narrowed_log`). A narrowed run that fails with
            *other* tests is a failure, never a pass, and is noted
            (i2mint/mergeset#72).
        narrowed_log: Where narrowed verdicts are kept. Default: beside the
            evaluation log, or in memory when ``log`` is given.
        batch_size: Search at most this many changes together, then validate
            the batches' answers as a whole (i2mint/mergeset#73). ``None``
            (default) does not split. ``'auto'`` takes about
            ``1/sqrt(failure_rate)``, one at a time past the break-even, and leaves a
            component whole below 5% or while at most one of its changes is expected to
            fail (:func:`mergeset.batching.batch_size_for`). Components are searched apart
            either way, unless ``decompose=False``. A stack is never cut.
        failure_rate: How often one change breaks the integration, for
            ``batch_size='auto'``. Default: what the log has measured
            for this validator (:func:`mergeset.stats.log_statistics`); under
            :data:`mergeset.batching.MIN_CHANGES_MEASURED` changes, no split.
            When split, ``max_evaluations`` and ``max_seconds`` are shared by
            the batches and the final check.
        shrink: ``(evaluate, candidates) -> a minimal conflict``: how a
            failing set is narrowed, or the name of one in
            :data:`mergeset.solve.SHRINKS`. Default
            :func:`~mergeset.solve.quickxplain`; ``'halve'``
            (:func:`~mergeset.solve.halve_first`) bisects the failing set as a
            merge queue does, and leaves QuickXplain only the failures that need
            both halves (i2mint/mergeset#74). With a ``risk``, any shrink splits
            the riskiest changes into the first half
            (:func:`~mergeset.solve.ordered`). With tiers, it is the screen's.
        split_failures: Once two changes were found failing on their own, look for the
            others all at once, by group testing the next failing set
            (:func:`~mergeset.solve.split_culprits`), instead of one conflict at a
            time (i2mint/mergeset#127). About 20% fewer runs when 30 changes are
            searched together and a fifth are broken; no gain when they are searched
            in small groups (``decompose``, ``batch_size``) or few are broken. What it
            saves is failing runs, so the default (``None``) is on, but off when
            ``fail_first`` makes those cheap. Not split: a failure with a clue to
            follow (``narrow_to_failing``, or, except in a deeper tier, output that
            names suspects), and a set with a change that rewrites tests. Splitting
            runs more changes without the others, so one that passes only beside a
            change it needs is reported as failing alone more often than one at a
            time: stack such changes, or give ``False``. A callable replaces
            ``split_culprits`` and is called like it (with ``risk=`` too, when there
            is a ``risk``). With tiers, it is every tier's. With ``at_once``, on is
            :func:`~mergeset.solve.two_round_split`: each of its two rounds runs as
            batches of ``at_once`` sets, for fewer waits and more runs (so under
            ``max_evaluations`` it may resolve less); give ``split_culprits`` to
            split one set at a time.
        risk: ``change -> probability that it breaks the integration`` (not
            ``weight``, which is the cost of dropping it). Changes at or above
            ``risk_threshold`` are run alone before the search, riskiest first,
            so a bad one is excluded at the price of one run instead of a
            culprit search (i2mint/mergeset#75). Pays when risks differ a lot.
            One that fails alone is excluded, even if it would pass beside a
            change it needs: leave such changes out of ``risk``, or stack them.
            ``'history'``: the failure prior the log's history gives each
            change (:meth:`mergeset.history.FailureHistory.change_risk`).
            Default: no change is singled out.
        fail_first: Before each set's full validation, run the tests and files
            the failure history predicts for it, through the validator's
            ``rerun`` (:mod:`mergeset.probe`): a set that fails them fails in
            the time of those tests, not of the whole validation; a set that
            passes them is validated in full. ``True`` for the defaults, or a
            :class:`~mergeset.history.FailFirst` to tune them. Needs a
            validator that can rerun some of its checks (pytest, a command with
            a ``narrow`` template, a staged validator with a ``narrow`` stage);
            otherwise a note says so and nothing changes. A probe only steers
            the search: its FAILs are kept in their own log (never the full
            check's), and every conflict is confirmed by the full check, or
            named in a ``NOT CONFIRMED`` note when the budget ran out first. A set
            caught by a probe counts as one evaluation against
            ``max_evaluations`` (probe runs are reported apart, in
            :attr:`Analysis.probing`); ``max_seconds`` sees every run. Off,
            with a note, when a ``resolver`` is in use.
        history: The :class:`~mergeset.history.FailureHistory` that
            ``fail_first`` and ``risk='history'`` read. Default: every row of
            the log, whatever base, heads or validator it was about.
        use_ci_status: Treat a change whose own CI is red as a size-1 conflict.
        trust_green_ci: Also take a change's green CI as a PASS of that change
            alone, so the search never pays to run it
            (i2mint/mergeset#78). Off by default: turn it on only when the
            forge's CI checks everything ``validate`` checks. Pass the names of
            the checks that must have succeeded, so that a green run of some
            other check (a labeler, a preview) is not taken for the tests.
            Even then the verdict is taken only when it is about the very tree
            this run would build (see :func:`green_ci_changes`), is never
            written to the log, yields to any row the log holds, and a set
            recommended on it alone is run once for real.
        max_evaluations, max_seconds, max_sets: Budgets; partial results are
            always returned. Narrowed runs count against them.
        at_once: How many sets may be validated at the same time, each in a
            worktree of its own. While a failure is shrunk to a conflict, the sets
            that may be needed next are run together: fewer waits, more runs, the
            same conflict (a budget may end on runs that were not needed). It helps
            most with ``decompose=False``. The search for the other changes that fail
            on their own (``split_failures``) runs its rounds together too;
            everything else still runs one at a time. Default 1, since only you know
            that two runs of ``validate`` do not disturb each other (a port, a
            database, the machine's memory). ``validate`` and ``on_event`` are then
            called from several threads, and an interrupt waits for a ``validate`` that starts its
            programs other than through :func:`mergeset.validation.run_tree`. One at a
            time in any case, with a note, with ``reuse_worktree``, a ``resolver`` or
            ``fail_first``.
        reuse_worktree: Reuse one worktree for every evaluation instead of a
            fresh one, so an expensive setup step (``npm install``, a build
            cache) is paid once rather than per evaluation. Pair it with
            :func:`mergeset.validation.staged_validation`.
        oracle_classifier: ``path -> 'test' | 'config' | 'fixture' | None``:
            which files are the oracle. Each change's diff is classified into
            the tests it adds, edits and removes (:attr:`Analysis.oracle_deltas`),
            and that delta is used three ways: no PASS is inferred for a
            subset that leaves out a change which edits or removes tests; a
            passing set holding such a change is also run with the base's
            version of them (``Evaluation.oracle_guard``); a conflict whose
            failing test one change brought is reported with its direction
            (:attr:`Analysis.directions`). See ADRs 0043-0046. Default: the
            common runners' discovery rules
            (:func:`mergeset.oracle_delta.default_oracle_classifier`). ``None``
            turns all of it off: one oracle for every set, as before.
        on_event: ``(event, payload)`` progress callback.

    Returns:
        An :class:`Analysis`.
    """
    check_batch_size(batch_size, failure_rate=failure_rate)
    if isinstance(shrink, str):
        if shrink not in SHRINKS:
            raise ValueError(
                f"shrink is one of {', '.join(SHRINKS)} or a callable, not {shrink!r}."
            )
        shrink = SHRINKS[shrink]
    if isinstance(risk, str) and risk != HISTORY:
        raise ValueError(f"risk is a callable or {HISTORY!r}, not {risk!r}.")
    as_split(split_failures)  # a bad value is refused before anything is run
    if at_once < 1:
        raise ValueError(f"at_once is at least 1, not {at_once!r}.")
    if fail_first is True:
        fail_first = FailFirst()
    check_git_capability()
    changes = list(changes)
    emit = on_event or (lambda name, payload: None)
    if not changes:
        raise ValueError("No candidate changes were given; nothing to analyze.")

    base = base or _common_base(repo, changes)
    base_sha = resolve(repo, base)
    head_shas = {c.id: resolve(repo, c.head) for c in changes}
    caller_log = log is not None
    if log is None:
        # Default to the artifact store, never inside the repository being
        # analysed: the log captures that repository's internals, and a repo is
        # the one place derived data must not accumulate (mergeset.storage).
        log = EvaluationLog(
            log_path
            or evaluation_lines(
                repo, store=artifacts["evaluations"] if artifacts else None
            )
        )
    # A row counts only if it was evaluated against these very commits: the
    # same ids over rewritten branches are a different question (#23). A view,
    # so a log the caller hands to several analyses is not re-scoped under it.
    # ... and only if it was judged by this very validator: the same commits
    # under an edited test command are a different question too (#32).
    validate = validate or pytest_validation()
    # The oracle is part of each change (ADR 0043): the tests it adds, edits
    # or removes. A subset leaving out one that edits or removes tests is
    # judged by the base's version of them, so the closure must not infer
    # its PASS (ADR 0044).
    oracle_deltas = (
        git_oracle_deltas(repo, base_sha, head_shas, classify=oracle_classifier)
        if oracle_classifier is not None
        else {}
    )
    # ... and only if its outcome was not decided by another resolver: an
    # assisted PASS is no answer to a run that cannot resolve, nor a conflict
    # recorded without a resolver to a run that has one (#34).
    log = log.pinned(
        base=base_sha,
        heads=head_shas,
        validator=recorded_fingerprint(validate),
        resolver=resolver_fingerprint_of(resolver),
        trust_unpinned=trust_unpinned,
        rewrites_oracle=rewritten_paths(oracle_deltas),
    )

    # A validator may declare that it cannot see across components (the
    # merge-only one does); otherwise assume it can, which is the safe default.
    if component_local is None:
        component_local = bool(getattr(validate, "component_local", False))

    weight = weight or (lambda c: size_weight(repo, c))
    own_weights = {
        c.id: (c.weight if c.weight is not None else weight(c)) for c in changes
    }

    stacks = detect_stacks(changes)
    # Dropping a change drops everything stacked on it, so that is what dropping
    # it costs. Weighting changes independently lets the hitting set discard a
    # whole stack while believing it discarded one small PR.
    weights = cone_weights(own_weights, stacks)

    analysis = Analysis(
        repo=repo,
        base=base,
        base_sha=base_sha,
        changes=changes,
        head_shas=head_shas,
        weights=weights,
        own_weights=own_weights,
        log=log,
        oracle_deltas=oracle_deltas,
        stacks=stacks,
        merged_through={
            child: parent
            for child, parent in stacks.items()
            if is_ancestor(repo, head_shas[parent], head_shas[child])
        },
    )
    for child, parent in stacks.items():
        if child not in analysis.merged_through:
            analysis.notes.append(
                f"{child} is stacked on {parent} but does not contain "
                f"{parent}'s current head (one of them moved without the other "
                f"being rebased), so {parent} is merged explicitly alongside it."
            )
    analysis.notes.extend(unmatched_log_notes(log))
    if stacks:
        ids = [c.id for c in changes]
        analysis.notes.append(
            f"{len(stacks)} of {len(changes)} changes are stacked on another "
            f"candidate. Only downward-closed sets are considered, which reduces "
            f"the search space from {2 ** len(ids)} subsets to "
            f"{count_closed_subsets(stacks, ids)} valid ones."
        )
    for child, parent in stacks.items():
        analysis.notes.append(
            f"{child} is stacked on {parent}: it already contains it, so a set "
            f"holding {child} must hold {parent}, and dropping {parent} drops "
            f"{child} too."
        )

    analysis.files_by_change = {
        c.id: changed_files(repo, base_sha, head_shas[c.id]) for c in changes
    }

    known_conflicts: List[ChangeSet] = []
    if use_ci_status:
        base_names = branch_names(repo, base)
        for c in changes:
            # A forge's CI/mergeable verdict is about the PR's OWN base branch.
            # When that is not the base we are merging onto, the verdict says
            # nothing about this analysis -- a PR can be green and "MERGEABLE"
            # on GitHub and still refuse to merge onto main, because its base
            # branch moved on without it. Trust the signal only when the bases
            # agree, and say so when they do not.
            own_base = c.meta.get("base_ref")
            same_base = own_base is None or own_base in base_names
            if (
                c.meta.get("ci") == "failure"
                and same_base
                and c.meta.get("ci_from_code") is False
            ):
                analysis.notes.append(
                    f"{c.id}'s CI is red, but no failed step could be told to be "
                    "a test, build, lint or typecheck one, so it is not held "
                    "against the change."
                )
            elif c.meta.get("ci") == "failure" and same_base:
                known_conflicts.append(frozenset({c.id}))
                analysis.notes.append(
                    f"{c.id} is excluded for free: its own CI is red against "
                    f"`{own_base}`, which is the base we are merging onto."
                )
            elif c.meta.get("ci") and not same_base:
                analysis.notes.append(
                    f"{c.id}'s CI status (`{c.meta['ci']}`) is against `{own_base}`, "
                    f"not `{base}`, so it is ignored as a pre-oracle. Its "
                    "mergeability here is decided by actually merging it."
                )

    # The cheapest oracle of all: does each change even merge onto base alone?
    heads_by_id = dict(head_shas)
    offer_once = pairwise_preoracle is None and resolver is not None
    if offer_once:
        # A textual conflict is what a resolver exists for. Seeded as a known
        # failure it would be excluded before the resolver was ever offered it,
        # and `resolver=` would do nothing (#44). The pre-oracle still finds
        # them for free, but only to offer each one to the resolver once, after
        # the base check and before the search (#47); see `_offer_once`.
        pairwise_preoracle = True
    pairwise_preoracle = (
        True if pairwise_preoracle is None else bool(pairwise_preoracle)
    )
    textual_singletons: List[ChangeId] = []
    textual_pairs: List[Tuple[ChangeId, ChangeId]] = []
    if pairwise_preoracle:
        singles = list(singleton_textual_conflicts(repo, base_sha, heads_by_id))
        viable = {
            cid: head for cid, head in heads_by_id.items() if cid not in dict(singles)
        }
        pairs = list(pairwise_textual_conflicts(repo, base_sha, viable))
        if offer_once:
            textual_singletons = [cid for cid, _ in singles]
            textual_pairs = [(a, b) for a, b, _ in pairs]
        else:
            for change_id, files in singles:
                known_conflicts.append(frozenset({change_id}))
                analysis.singleton_conflicts[change_id] = files
                analysis.notes.append(
                    f"{change_id} does not merge onto the base at all "
                    f"({len(files)} conflicting files). Excluded before any test ran."
                )
            analysis.textual_conflicts = pairs
            for a, b, files in pairs:
                known_conflicts.append(frozenset({a, b}))
                emit("textual_conflict", {"pair": (a, b), "files": files})

    ids = [c.id for c in changes]
    if decompose:
        analysis.components = independent_components(
            ids, lambda cid: analysis.files_by_change.get(cid, ())
        )
    else:
        analysis.components = [frozenset(ids)]

    oracle = git_oracle(
        repo,
        base_sha,
        analysis.pinned_changes,
        validate=validate,
        resolver=resolver,
        answers=analysis.resolver_answers,
        depends_on=analysis.merged_through,
        reuse_worktree=reuse_worktree,
        worktree_root=worktree_root,
        oracle_deltas=oracle_deltas,
        on_event=on_event,
    )
    ran: set = set()  # the sets this run really evaluated

    # the whole run's budget, before earlier steps take their share out of it
    given_evaluations, given_seconds = max_evaluations, max_seconds
    began, runs = time.time(), []

    def recording_oracle(subset):
        runs.append(subset)  # repeats (a confirming run) count too
        ran.add(frozenset(subset))
        return oracle(subset)

    if fail_first and history is not None:
        history = replace(history, settings=fail_first)
    if history is None and (fail_first or risk == HISTORY):
        history = FailureHistory.from_rows(log.rows, settings=fail_first or FailFirst())
    if risk == HISTORY:
        risk = history.risk(heads=head_shas)
    risk_of: Dict[ChangeId, Optional[float]] = {}
    if risk is not None:
        # The order a failing set is split in: riskiest first, so the likely
        # culprits share a half (the order seam of #81, the priors of #75).
        risk_of = {c.id: risk(c) for c in changes}
        shrink = ordered(shrink, key=lambda cid: (-(risk_of.get(cid) or 0.0), cid))

    evaluate = log.caching(recording_oracle)
    if fail_first and resolver is not None:
        # Each probe would merge again with its own oracle, and pay the resolver
        # again, possibly for a different resolution than the full check judged.
        analysis.notes.append(
            "fail_first is off when a resolver is in use: each probe would resolve "
            "the conflicting merges again, at a cost, and could judge another tree."
        )
    elif fail_first:
        if rerun_validation(validate, files=["probe"], tests=["probe"]) is None:
            analysis.notes.append(
                "fail_first: the validator cannot run some of its checks alone (no "
                "`rerun`: give a command a narrow template, or a stage one), so "
                "every set was validated in full."
            )
        analysis.probe_log = _side_log(
            log_path, repo, artifacts, caller_log=caller_log, key=PROBE_LOG_KEY
        )
        analysis.notes += unreadable_log_notes(analysis.probe_log, label="probes'")
        probing = Probing(
            evaluate,
            probe_log=analysis.probe_log.pinned(
                base=base_sha,
                heads=head_shas,
                validator=f"fail-first:{recorded_fingerprint(validate)}",
                resolver=resolver_fingerprint_of(resolver),
                trust_unpinned=False,
            ),
            validate=validate,
            history=history,
            oracle_for=lambda check: git_oracle(
                repo,
                base_sha,
                analysis.pinned_changes,
                validate=check,
                depends_on=analysis.merged_through,
                reuse_worktree=reuse_worktree,
                worktree_root=worktree_root,
                on_event=on_event,
            ),
            files_of=lambda subset: {
                f for cid in subset for f in analysis.files_by_change.get(cid, ())
            },
            present=_presence(repo, base_sha, head_shas),
            heads=head_shas,
            on_event=emit,
        )
        analysis.probing = probing
        # The probe answers in front of the full check's log, never into it: the
        # log holds only what the full check said (and a probe FAIL must not be
        # inherited by a run without it). Confirmations below run the full check.
        evaluate = probing

    forge_passed: FrozenSet[ChangeId] = frozenset()
    if trust_green_ci is not False:
        forge_passed = green_ci_changes(
            repo,
            changes,
            base=base,
            base_sha=base_sha,
            head_shas=head_shas,
            skip=frozenset(stacks) | log.rewrites_oracle,
            required=() if trust_green_ci is True else tuple(trust_green_ci),
        )
        evaluate = _answering_green(evaluate, log, forge_passed)
        if forge_passed:
            analysis.notes.append(
                f"trust_green_ci: the forge's CI answers for "
                f"{', '.join(sorted(forge_passed))} on their own, so the search "
                "does not run them alone."
            )

    evaluate_many = None
    if at_once > 1:
        needs_one = {
            "they share the reused worktree": reuse_worktree,
            "a conflict met by two sets would be offered to the resolver twice": resolver,
            "fail_first chooses each probe from the last answer": fail_first,
        }
        why = next((why for why, given in needs_one.items() if given), None)
        if why is not None:
            analysis.notes.append(
                f"at_once={at_once}: the sets were validated one at a time: {why}."
            )
        else:
            evaluate, evaluate_many = _answering_many(
                evaluate, recording_oracle, log, green=forge_passed, at_once=at_once
            )

    # A real run, never answered from the log, whose row replaces the one it
    # contradicts (the log reads the most recent exact row): the one confirm rule.
    confirm = (
        confirming_run([(log, recording_oracle)], {"screen": ran})
        if confirm_conflicts
        else None
    )

    if check_base:
        # One evaluation of the empty set. If the base does not validate, every
        # subsequent failure is meaningless and "nothing can be merged" would be
        # reported as a finding rather than as the misconfiguration it is.
        detail = base_failure_of(evaluate)
        if detail is not None:
            if base_failure == "report":
                analysis.pre_existing = detail
                analysis.notes.append(
                    f"PRE-EXISTING: the base ({base} @ {base_sha[:8]}) already "
                    f"fails validation: {detail}. No change is blamed and no "
                    "culprit search ran; fix the base, then re-run."
                )
                return analysis
            raise MergesetError(
                f"The base ({base} @ {base_sha[:8]}) does not pass validation on "
                f"its own: {detail}\n\n"
                "Every result would be meaningless, so nothing was evaluated. "
                "Either the base is genuinely broken, or the validation command "
                "is wrong for this repository. Check it by hand, then re-run "
                "(pass check_base=False to proceed anyway)."
            )

    if textual_singletons or textual_pairs:
        offered = _offer_once(
            evaluate,
            textual_singletons,
            textual_pairs,
            known=known_conflicts,
            parents=analysis.stacks,
            max_evaluations=max_evaluations,
            max_seconds=max_seconds,
            on_event=on_event,
        )
        known_conflicts.extend(offered.declined)
        analysis.notes.append(offered.note)
        if max_evaluations is not None:
            max_evaluations = max(0, max_evaluations - offered.spent)
        if max_seconds is not None:
            max_seconds = max(0.0, max_seconds - offered.seconds)

    if risk is not None:
        # ``None``: no opinion on that change, as for one left out
        scores = {c.id: s for c in changes if (s := risk(c)) is not None}
        tried = _try_risky_alone(
            evaluate,
            sorted(
                (
                    cid
                    for cid, score in scores.items()
                    # A stacked change cannot be run without what it sits on.
                    if score >= risk_threshold
                    and cid not in analysis.stacks
                    and cid not in forge_passed  # the forge already answers
                    and frozenset({cid}) not in known_conflicts
                ),
                key=lambda cid: (-scores[cid], cid),
            ),
            confirm=confirm,
            max_evaluations=max_evaluations,
            max_seconds=max_seconds,
        )
        known_conflicts.extend(tried.conflicts)
        analysis.notes.extend(tried.notes())
        if max_evaluations is not None:
            max_evaluations = max(0, max_evaluations - tried.spent)
        if max_seconds is not None:
            max_seconds = max(0.0, max_seconds - tried.seconds)

    diff_of = git_diff_reader(repo, base_sha, heads_by_id)

    narrow_failure = None
    if narrow_to_failing:
        analysis.narrowed_log = (
            narrowed_log
            if narrowed_log is not None
            else _side_log(
                log_path, repo, artifacts, caller_log=caller_log, key=NARROWED_LOG_KEY
            )
        )
        analysis.notes += unreadable_log_notes(
            analysis.narrowed_log, label="narrowed checks'"
        )
        narrow_failure = narrowing(
            analysis,
            validate,
            log=analysis.narrowed_log,
            oracle=lambda narrowed: oracle_resolving_as(
                partial(
                    git_oracle,
                    repo,
                    base_sha,
                    analysis.pinned_changes,
                    validate=narrowed,
                    depends_on=analysis.merged_through,
                    reuse_worktree=reuse_worktree,
                    worktree_root=worktree_root,
                    on_event=on_event,
                ),
                resolver=resolver,
                answers=analysis.resolver_answers,
                recorded=log.exact,
            ),
            pins=dict(
                base=base_sha,
                heads=head_shas,
                resolver=resolver_fingerprint_of(resolver),
                trust_unpinned=trust_unpinned,
                rewrites_oracle=rewritten_paths(oracle_deltas),
            ),
            on_base=files_on_base(repo, base_sha),
        )

    def suspects_from_failure(result, subset: ChangeSet) -> ChangeSet:
        """Which changes in ``subset`` the failure output points at."""
        if result.validation is None:
            return frozenset()
        return attribute_suspects(
            result.validation,
            files_by_change=analysis.files_by_change,
            within=subset,
            diff_of=diff_of,
        )

    batches = analysis.components
    if batch_size is not None:
        rate, sizes = None, [batch_size] * len(analysis.components)
        if batch_size == AUTO:
            rate = failure_rate
            if rate is None:
                judged = recorded_fingerprint(validate)
                measured = log_statistics(
                    [row for row in log.rows if row.validator == judged]
                )
                if measured.changes_searched >= MIN_CHANGES_MEASURED:
                    rate = measured.p_hat
            # What is excluded already (red on its own, say, or stacked on what is)
            # costs no run.
            dead = {
                c
                for conflict in known_conflicts
                if len(conflict) == 1
                for c in conflict
            }
            live = [
                sum(not dead & close_down({c}, analysis.stacks) for c in component)
                for component in analysis.components
            ]
            sizes = [
                batch_size_for(rate, n=n) if rate is not None and n else None
                for n in live
            ]
        by_component = [
            [component]
            if size is None
            else split_into_batches([component], size, depends_on=analysis.stacks)
            for component, size in zip(analysis.components, sizes)
        ]
        batches = [batch for cut in by_component for batch in cut]
        if batch_size == AUTO:
            cut = [size for size, parts in zip(sizes, by_component) if len(parts) > 1]
            of = f" in {len(cut)} of {len(sizes)} components"
            analysis.notes.append(
                "batch_size='auto': too little is measured to know a failure rate, "
                "so nothing is split."
                if rate is None
                else f"batch_size='auto': failure rate {rate:.1%}, "
                + (
                    f"batches of {cut[0]}{of if len(cut) < len(sizes) else ''}."
                    if cut
                    else "no split."
                )
            )
    # A component cut into batches was never searched whole, so no declaration
    # that components cannot interact covers combining its batches.
    split = len(batches) > len(analysis.components)

    started = time.time()

    def budgets() -> dict:
        """What the next search may spend. Batches share one budget."""
        evaluations, seconds = max_evaluations, max_seconds
        if split and evaluations is not None:
            spent = sum(state.evaluations for state in analysis.searches)
            evaluations = max(0, evaluations - spent)
        if split and seconds is not None:
            seconds = max(0.0, seconds - (time.time() - started))
        return dict(max_evaluations=evaluations, max_seconds=seconds)

    splitting = as_split(
        split_failures,
        default=analysis.probing is None,
        risk=risk_of,
        whole=log.rewrites_oracle,
        in_batches=evaluate_many is not None,
    )
    if splitting is not None and evaluate_many is not None:
        splitting = _every_set_needed(splitting, evaluate_many)
    per_component: List[List[ChangeSet]] = []
    cut_short: List[str] = []  # what to say of answers taken from the log
    for component in batches:
        if any(state.error for state in analysis.searches):
            break  # an ERROR cannot be cured by asking again (ADR 0036)
        component_conflicts = [c for c in known_conflicts if c <= component]
        emit("component", {"changes": set_key(component)})
        state = find_maximal_good_sets(
            component,
            evaluate,
            evaluate_many=evaluate_many,
            known_conflicts=component_conflicts,
            depends_on=analysis.stacks,
            weight=lambda cid: weights.get(cid, 1.0),
            **budgets(),
            max_sets=max_sets,
            suspects=suspects_from_failure,
            narrow=narrow_failure,
            confirm=confirm,
            shrink=shrink,
            split=splitting,
            split_after=SPLIT_AFTER,
            on_event=on_event,
        )
        analysis.searches.append(state)
        analysis.conflicts.extend(state.conflicts)
        found = [s for s in state.maximal_good_sets or () if s]
        if not found and not split and not state.exhausted:
            # One each when there are several: every choice of theirs is a set to report.
            limit = max_sets if len(batches) == 1 else 1
            known = dict(
                conflicts=analysis.conflicts + known_conflicts, parents=analysis.stacks
            )
            found = _established(
                log,
                within=component,
                # Beside a set that ran, one that is only inferred would make a whole
                # that did not.
                inferred=not _established(log, within={c.id for c in changes}, **known),
                **known,
            )[:limit]
            if found and not state.error:
                cut_short.append(
                    f"The search of {len(component)} changes stopped before it had an "
                    "answer. For these, the sets below rest on the largest known to "
                    "pass: re-run with a larger budget."
                )
        per_component.append(found or [frozenset()])

    # Built only when read: a cartesian product over many batches is large.
    # When split there are too many of them to be worth a fallback: the log's
    # own passing sets are used instead.
    def combined() -> List[ChangeSet]:
        analysis.notes.extend(cut_short)
        return combine_components(per_component)

    def fallback() -> List[ChangeSet]:
        established = _established(
            log,
            within={c.id for c in changes},
            conflicts=analysis.conflicts + known_conflicts,
            parents=analysis.stacks,
            inferred=True,
        )
        return _fallback_sets(
            [] if split else combined(), log, analysis, established=established
        )

    if len(batches) <= 1 or (component_local and not split):
        analysis.components_combined = True
        analysis.maximal_sets = combined()
    else:
        # Decomposition is sound for *textual* conflicts and unsound for
        # anything a whole-repo run can see: a drift test in one component can
        # read generated artifacts derived from sources another component edits,
        # with no changed file in common. So the components buy cheap conflicts,
        # and then one global search -- seeded with every one of them, so it
        # starts almost finished -- decides the answer.
        analysis.notes.append(
            f"{len(batches)} {'batches' if split else 'file-overlap components'} were searched "
            "first to find conflicts cheaply, then verified globally: a whole-repo "
            "validator can fail on changes that share no file, so component "
            "results are not assumed to combine freely "
            + (
                "."
                if split
                else " (pass component_local=True if your validator cannot see "
                "across them)."
            )
        )
        if any(state.error for state in analysis.searches):
            # Verifying globally would ask the same failing question again.
            analysis.maximal_sets = fallback()
        else:
            global_state = find_maximal_good_sets(
                [c.id for c in changes],
                evaluate,
                evaluate_many=evaluate_many,
                # Batching can part the two sides of a textual conflict.
                known_conflicts=_dedupe_conflicts(analysis.conflicts + known_conflicts),
                depends_on=analysis.stacks,
                weight=lambda cid: weights.get(cid, 1.0),
                **budgets(),
                max_sets=max_sets,
                suspects=suspects_from_failure,
                narrow=narrow_failure,
                confirm=confirm,
                shrink=shrink,
                on_event=on_event,
            )
            analysis.searches.append(global_state)
            analysis.conflicts = _dedupe_conflicts(
                analysis.conflicts + global_state.conflicts
            )
            analysis.maximal_sets = global_state.maximal_good_sets or fallback()

    for state in analysis.searches:
        for flake in state.suspected_flakes:
            analysis.notes.append(
                f"SUSPECTED FLAKE: {', '.join(sorted(flake))} failed, then passed "
                "when run again, so it was not recorded as a conflict. Both rows "
                "are in the evaluation log."
            )
        if state.error:
            analysis.notes.append(
                f"ABORTED: {state.error}. The sets below are whatever had been "
                "established before that point; they are not an answer."
            )
    unchecked: List[ChangeSet] = []
    if forge_passed and not analysis.aborted:
        unchecked = _run_vouched(
            analysis,
            log,
            recording_oracle,
            forge_passed,
            may_run=lambda: (
                (given_evaluations is None or len(runs) < given_evaluations)
                and (given_seconds is None or time.time() - began < given_seconds)
            ),
        )
    _mark_unverified(
        analysis,
        log,
        unchecked=unchecked,
        # an aborted run never got to check what the forge vouched for
        trusted=component_local
        and not split
        and not (forge_passed and analysis.aborted),
    )
    if evaluate_many is not None:
        runs_made = sum(state.evaluations for state in analysis.searches)
        waits = sum(state.rounds for state in analysis.searches)
        analysis.notes.append(
            f"at_once={at_once}: the search took {runs_made} runs in {waits} waits."
        )
    if analysis.probing is not None:
        analysis.notes.extend(analysis.probing.notes())
    note_narrowing(analysis, narrow_failure, logs=[log])

    violations, guessed = log.violations_by_weight()
    if guessed:
        analysis.notes.append(note_on_guesses(guessed))
    for good, bad in violations:
        analysis.notes.append(
            f"MONOTONICITY VIOLATION: {set_key(bad)} failed but {set_key(good)} "
            "passed, though it contains it. Suspect a flaky test, or a change "
            "that fixes another. Results below are not fully trustworthy."
        )
    if oracle_deltas and not analysis.aborted:
        guard_unguarded(analysis, log, oracle)
    note_oracle_rewrites(analysis)
    if oracle_deltas and not analysis.aborted:
        direct_conflicts(
            analysis,
            log,
            validate,
            worktree_root=worktree_root,
            reuse_worktree=reuse_worktree,
        )
    return analysis


def note_on_guesses(pairs: Iterable[Tuple[ChangeSet, ChangeSet]]) -> str:
    """What to say of the guessed pairs of :meth:`EvaluationLog.violations_by_weight`."""
    return (
        f"{len({bad for _, bad in pairs})} set(s) that ran only on a guess failed inside "
        "a set that passed. Suspect a flaky test, or a change that fixes another. No "
        "larger set was judged by them."
    )


@dataclass
class _Alone:
    """What running the risky changes alone established, and what it cost."""

    asked: List[ChangeId] = field(default_factory=list)
    conflicts: List[ChangeSet] = field(default_factory=list)
    flakes: List[ChangeId] = field(default_factory=list)
    unrun: List[ChangeId] = field(default_factory=list)
    spent: int = 0
    seconds: float = 0.0

    def notes(self) -> List[str]:
        """What the report should say about it."""
        notes = []
        if self.asked:
            failed = sorted(change for subset in self.conflicts for change in subset)
            notes.append(
                f"risk: ran {', '.join(self.asked)} alone first; "
                f"{len(failed)} failed."
                + (
                    f" Excluded for it: {', '.join(failed)}. One that needs "
                    "another change to pass is excluded wrongly: run without risk."
                    if failed
                    else ""
                )
            )
        for change in self.flakes:
            notes.append(
                f"SUSPECTED FLAKE: {change} failed alone, then passed when run "
                "again, so it was not recorded as a conflict."
            )
        if self.unrun:
            notes.append(
                f"risk: {', '.join(self.unrun)} not run alone (the budget was "
                "spent, or an evaluation could not be performed)."
            )
        return notes


def _try_risky_alone(
    evaluate: Callable[[ChangeSet], Evaluation],
    risky: Sequence[ChangeId],
    *,
    confirm: Optional[Callable[[ChangeSet], Evaluation]] = None,
    max_evaluations: Optional[int] = None,
    max_seconds: Optional[float] = None,
) -> _Alone:
    """Run each of ``risky`` by itself; the failures are conflicts of size one.

    A failure is recorded only if it fails again (``confirm``), like any other
    conflict. An ERROR says nothing about the change: it stops here, and the
    search meets it and reports it (ADR 0036).

    >>> bad = lambda s: Evaluation(s, Verdict.FAIL if 'b' in s else Verdict.PASS)
    >>> found = _try_risky_alone(bad, ['b', 'a'])
    >>> found.asked, [set_key(c) for c in found.conflicts], found.spent
    (['b', 'a'], [('b',)], 2)
    """
    out, started = _Alone(), time.time()

    def spent_up() -> bool:
        return (max_evaluations is not None and out.spent >= max_evaluations) or (
            max_seconds is not None and time.time() - started >= max_seconds
        )

    def run(oracle, subset):
        result = oracle(subset)
        out.spent += not result.cached
        return result

    for position, change in enumerate(risky):
        if spent_up():
            out.unrun = list(risky[position:])
            break
        subset = frozenset({change})
        result = run(evaluate, subset)
        if result.verdict is Verdict.ERROR:
            out.unrun = list(risky[position:])
            break
        out.asked.append(change)
        if result.verdict is not Verdict.FAIL:
            continue
        if confirm is not None and not spent_up():
            if run(confirm, subset).verdict is not Verdict.FAIL:
                out.flakes.append(change)
                continue
        out.conflicts.append(subset)
    out.seconds = time.time() - started
    return out


def guard_unguarded(
    analysis: Analysis, log: EvaluationLog, oracle: Callable[[ChangeSet], Evaluation]
) -> List[ChangeSet]:
    """Run once more, guarded, each recommended set whose PASS carries no guard to rely on.

    A row written without the guard (an older release, a run with
    ``oracle_classifier=None``) still matches the pins, so the cache answers
    with it and the guard never runs. Re-running the set through the
    uncached ``oracle`` records a guarded row, which answers from then on.
    So does a row whose guard held without showing that it ran the restored tests
    (``OracleGuard.shown``), as every row did before that was asked.
    One run per such plan, once. Returns the sets re-run.
    """
    done = []
    for subset in analysis.maximal_sets:
        row = log.exact(frozenset(subset))
        needs = len(subset) >= 2 and frozenset(subset) & log.rewrites_oracle
        if (
            row is None
            or row.verdict is not Verdict.PASS
            or (
                row.oracle_guard and (row.oracle_guard.shown or not row.oracle_guard.ok)
            )
            or not needs
        ):
            continue
        fresh = log.record(oracle(frozenset(subset)))
        done.append(frozenset(subset))
        if fresh.verdict is not Verdict.PASS:
            analysis.notes.append(
                f"{set_key(subset)} passed in an earlier run, and failed when run "
                "again to guard it: suspect a flaky test. Its plan stands on the "
                "earlier row; treat it as unconfirmed."
            )
    return done


def note_oracle_rewrites(analysis: Analysis, *, also: Iterable[ChangeSet] = ()) -> None:
    """Say where a recommended set passes only under tests its changes rewrote.

    Two notes, both about the maximal sets, at every tier: a set whose oracle guard
    failed (ADR 0045), and a set that passes while a subset of it failed and the
    difference rewrites tests (ADR 0044), which the closure no longer calls a
    monotonicity violation. ``also`` are sets recommended beside the maximal ones;
    they have no plan to carry a flag, so an unchecked one is said here too.
    """
    said = {n for n in analysis.notes}

    def say(text: str) -> None:
        if text not in said:
            said.add(text)
            analysis.notes.append(text)

    maximal = [frozenset(s) for s in analysis.maximal_sets]
    others = [s for s in map(frozenset, also) if s not in maximal]
    for subset in [*maximal, *others]:
        guards = analysis.oracle_guards_of(subset)
        unusable = {tier: g for tier, g in guards.items() if g and g.nothing_restored}
        if unusable:
            skipped = next(iter(unusable.values())).skipped
            unused = ", ".join(sorted({p for ps in skipped.values() for p in ps}))
            say(
                f"ORACLE NOT GUARDED: {set_key(subset)} edits or removes tests, and the "
                f"base's version of them ({unused}) does not pass on its rewriting "
                f"change's own code{at_tiers(unusable)}. That is what a deliberate "
                "change of contract looks like, or a change that needs another one, and "
                "it leaves nothing to check the set against: read the edit."
            )
        unchecked = analysis.unguarded_tiers_of(subset)
        if unchecked and subset in others:
            say(
                f"ORACLE NOT GUARDED: {set_key(subset)} edits or removes tests, and "
                "whether the base's version of them still passes was not checked"
                f"{at_tiers(unchecked)}: read the edit."
            )
        for found in analysis.weakenings_of(subset):
            one_of = "one of " if len(found.changes) > 1 else ""
            alone = (
                "passes on its rewriting change's own code"
                if found.judged_alone
                else "could not be judged on its rewriting change's own code (which "
                "fails by itself)"
            )
            say(
                f"ORACLE WEAKENED: {set_key(subset)} passes only under rewritten "
                f"tests ({one_of}{', '.join(found.changes)}). "
                f"The base's version of {', '.join(map(shown_name, found.paths))} "
                f"{alone}, and fails on this set{at_tiers(found.tiers)}: "
                "the rewrite may hide a failure the other changes cause. Decide "
                "whether the edit is the intended contract before merging."
            )
    for log in analysis.logs_deepest_first().values():
        for good, bad, rewrote in log.oracle_rewrite_pairs():
            if good not in maximal:
                continue
            who = ", ".join(sorted(rewrote))
            say(
                f"ORACLE REWRITE: {set_key(bad)} failed but {set_key(good)} passed, "
                f"and {who} edit or remove tests, so the two were judged by "
                f"different tests. Either {who} fixes {set_key(bad)}, or the rewrite "
                "hides what it fails; the oracle guard on the larger set tells them "
                "apart."
            )


def direct_conflicts(
    analysis: Analysis,
    log: EvaluationLog,
    validate: Callable,
    *,
    worktree_root: Optional[str] = None,
    reuse_worktree: Optional[str] = None,
) -> List[Direction]:
    """Give each conflict found by ``log``'s validator its direction (ADR 0046).

    A conflict whose failing tests belong to one change's oracle delta reads
    "A's test fails on B's code". A's version of those tests is then run on
    base+B and, if it fails there, on the base, so the report can say whether
    B breaks it, or the test needs A's own code. At most two checks
    per directed conflict, narrowed where the validator can, each followed by a full run
    when the narrowed one does not show what it ran; the base run is shared by conflicts with the same
    owner and tests. Appended to :attr:`Analysis.directions` and returned.
    """
    by_id = {c.id: c for c in analysis.pinned_changes}
    own = {cid: d.own_tests for cid, d in analysis.oracle_deltas.items()}
    seen = {(d.owner, d.others) for d in analysis.directions}
    runs: Dict[tuple, object] = {}
    made: List[Direction] = []
    for conflict in analysis.conflicts:
        row = log.exact(frozenset(conflict))
        if row is None or row.verdict is not Verdict.FAIL or row.validation is None:
            continue
        found = direction_of(frozenset(conflict), row.validation, own)
        if found is None or (found.owner, found.others) in seen:
            continue
        owner = by_id[found.owner]
        kinds = analysis.oracle_deltas[found.owner].kinds

        def run(ids, found=found, owner=owner, kinds=kinds):
            key = (found.owner, found.tests, tuple(ids))
            if key not in runs:
                heads = [
                    (cid, by_id[cid].head)
                    for cid in merge_order(
                        tips(frozenset(ids), analysis.merged_through), by_id
                    )
                ]
                runs[key] = run_overlaid(
                    analysis.repo,
                    analysis.base_sha,
                    heads,
                    overlay_from=owner.head,
                    paths=found.tests,
                    validate=validate,
                    kinds=kinds,
                    worktree_root=worktree_root,
                    reuse_worktree=reuse_worktree,
                )
            return runs[key]

        probed = probe_direction(found, run)
        seen.add((probed.owner, probed.others))
        made.append(probed)
    analysis.directions.extend(made)
    return made


@dataclass
class _Offered:
    """What offering the textual conflicts to the resolver once came to."""

    declined: List[ChangeSet] = field(default_factory=list)
    spent: int = 0
    seconds: float = 0.0
    note: str = ""


def _offer_once(
    evaluate: Callable[[ChangeSet], Any],
    singletons: Sequence[ChangeId],
    pairs: Sequence[Tuple[ChangeId, ChangeId]],
    *,
    parents: Mapping[ChangeId, ChangeId],
    known: Iterable[ChangeSet] = (),
    max_evaluations: Optional[int] = None,
    max_seconds: Optional[float] = None,
    on_event: Optional[Callable[[str, dict], None]] = None,
) -> _Offered:
    """Evaluate each textual conflict once, so a resolver is asked at most once.

    Without this, a resolver that declines a pair is asked again for every
    superset the search evaluates before it narrows to the pair (#47). A set
    that holds a ``known`` conflict (e.g. a change whose own CI is red) is not
    offered: the search would never evaluate it. The
    evaluations go through the caching oracle, so the search re-uses them. Only
    the sets that FAIL are returned, to be seeded as known conflicts; one that
    PASSes was resolved and stays in play. Singletons go first, because a
    declined singleton makes every pair holding it redundant. What is
    recorded is the change set offered, not its closure over the stack it sits
    on: the search closes sets itself, and blaming a parent for its child's
    conflict would hide the parent's own pairs.

    An ERROR stops the offering and seeds nothing for that set: the search
    meets it again and aborts there (ADR 0036). The offering spends from the
    budgets the caller gave, and the caller deducts :attr:`_Offered.spent`.
    """
    emit = on_event or (lambda name, payload: None)
    started = time.time()
    out = _Offered()
    known = [frozenset(k) for k in known]
    asked = 0
    stopped = ""
    errored = ""

    def budget_left() -> bool:
        nonlocal stopped
        if max_evaluations is not None and out.spent >= max_evaluations:
            stopped = f"max_evaluations ({max_evaluations}) reached"
        elif max_seconds is not None and time.time() - started >= max_seconds:
            stopped = f"max_seconds ({max_seconds}) reached"
        return not stopped

    def offer(subset: ChangeSet) -> bool:
        """Evaluate ``subset``; True when the offering may continue."""
        nonlocal asked, errored
        closed = close_down(subset, parents) if parents else subset
        if any(k <= closed for k in known + out.declined):
            return True  # already known to fail; the search will not ask
        if not budget_left():
            return False
        result = evaluate(closed)
        asked += 1
        if not result.cached:
            out.spent += 1
        emit(
            "offered",
            {
                "subset": set_key(closed),
                "verdict": result.verdict.value,
                "cached": result.cached,
            },
        )
        if result.verdict is Verdict.ERROR:
            errored = result.note or "an evaluation could not be performed"
            return False
        if result.verdict is Verdict.FAIL:
            out.declined.append(subset)
        return True

    ok = all(offer(frozenset({cid})) for cid in singletons)
    if ok:
        for a, b in pairs:
            if not offer(frozenset({a, b})):
                break
    out.seconds = time.time() - started
    out.note = (
        f"The textual conflicts ({len(singletons)} change(s), {len(pairs)} "
        f"pair(s)) were offered to the resolver once, before the search "
        f"({asked} evaluated, {out.spent} not cached): {len(out.declined)} "
        "failed and are known conflicts."
    )
    if errored:
        out.note += (
            f" The offering stopped on an evaluation that could not be "
            f"performed ({errored}); the search will meet it again."
        )
    elif stopped:
        out.note += (
            f" The offering stopped early ({stopped}); the sets not yet offered "
            "are found by the search instead."
        )
    return out


def unreadable_log_notes(log: EvaluationLog, *, label: str = "") -> List[str]:
    """Say how many lines of a log were skipped, when there are any."""
    if not log.unreadable:
        return []
    where = f"The {label} evaluation log" if label else "The evaluation log"
    return [
        f"{where} holds {log.unreadable} line(s) that could not be read, as a run "
        "killed while it writes leaves. They are skipped, as if they had not been "
        "written: a set is run again when no other row answers for it."
    ]


def unmatched_log_notes(log: EvaluationLog, *, label: str = "") -> List[str]:
    """Say how many rows a pinned log is keeping but not using, and why.

    Rows about other commits are never dropped, and never silently ignored
    either: a re-run that is suddenly slow should say it is because heads moved.
    """
    where = f"The {label} evaluation log" if label else "The evaluation log"
    notes = unreadable_log_notes(log, label=label)
    if log.stale:
        by_validator = len(log.other_validator)
        why = (
            f" {by_validator} of them {'was' if by_validator == 1 else 'were'} "
            "judged by a different validator (its command, stages, timeout or "
            "environment changed, or a validator that cannot say what it runs "
            "took the place of one that can, or the reverse)."
            if by_validator
            else ""
        )
        by_resolver = len(log.other_resolver)
        if by_resolver:
            why += (
                f" {by_resolver} of them {'was' if by_resolver == 1 else 'were'} "
                "decided by how conflicts were resolved, and this run resolves "
                "them differently (another resolver, or none)."
            )
        notes.append(
            f"{where} holds {len(log.stale)} row(s) evaluated against other "
            "commits, other changes or by another validator (a base or a head "
            "has moved, the row holds a change not in play, or the validation "
            f"was edited).{why} They are kept, and not used: they answer a "
            "different question."
        )
    if log.unpinned:
        notes.append(
            f"{where} holds {len(log.unpinned)} row(s) written before evaluations "
            "recorded their commits, their validator or their conflict "
            "resolver, so what they are about is unknown. They are kept, and "
            "not used. If neither the heads, the validation nor the resolver "
            "have changed since, pass `trust_unpinned=True` "
            "(`--trust-unpinned-log` on the command line) to use them."
        )
    return notes


def _fallback_sets(
    combined: Sequence[ChangeSet],
    log: EvaluationLog,
    analysis: "Analysis",
    *,
    established: List[ChangeSet],
) -> List[ChangeSet]:
    """Combined sets to fall back on when the global search produced nothing.

    The global search runs out of budget (or aborts) before finding a single
    passing set, and the only other answer in hand is the cartesian combination
    of the per-component answers. That combination has never been evaluated as a
    whole — and a whole-repo validator can fail on changes that share no file,
    which is the entire reason the global search exists.

    So: never hand back a set the log already refutes, and let whatever is left
    through only as *unverified*. Recommending a set recorded as failing is the
    original defect this whole path was written to prevent.
    """
    # A failure seen once on a guess is enough here, unless a passing set contradicts it:
    # these sets are run no more.
    refuted = [
        s
        for s in combined
        if log.known(s).verdict is not Verdict.PASS
        and any(bad <= s for bad in log.minimal_failing_sets())
    ]
    for s in refuted:
        analysis.notes.append(
            f"Dropped the combined set {set_key(s)}: the log records it as "
            "failing. Component answers do not combine freely for a validator "
            "that sees the whole repository."
        )
    surviving = [s for s in combined if s not in refuted]
    if any(surviving) or (surviving and not established):
        return surviving
    # Nothing combinable survives. Rather than report nothing, report what was
    # actually established: the largest sets the log knows to pass. They
    # are smaller than the answer, and they are true, which is the right trade.
    if established:
        if refuted:
            why = "Every combined set was refuted"
        elif combined:
            why = "No search had an answer in time"
        else:
            why = "The search across the batches found no set in time"
        analysis.notes.append(
            f"{why}, so the sets below are the largest known to pass. They are what was "
            "established within the budget, not the maximal answer — re-run with a "
            "larger budget."
        )
    return established or [s for s in dict.fromkeys(log.passing) if not s]


def _established(
    log: EvaluationLog,
    *,
    within: AbstractSet[ChangeId],
    conflicts: Iterable[ChangeSet],
    parents: Mapping[ChangeId, ChangeId],
    inferred: bool = False,
) -> List[ChangeSet]:
    """The largest sets of changes ``within`` that the log records as passing and that may
    be recommended: none holds a conflict (a change excluded since, say) or a stacked
    change without its parent. Largest first.

    With ``inferred``, when none is left: what is left of one without the changes excluded
    since, and those stacked on them. It is known to pass because a larger set did, so not
    when a set inside it failed.

    >>> log = EvaluationLog(MemoryLines())
    >>> for passed in ("ab", "bc", "c", "e"):
    ...     _ = log.record(Evaluation(frozenset(passed), Verdict.PASS))
    >>> sets = lambda **given: [
    ...     set_key(s) for s in _established(
    ...         log, **{"within": set("abce"), "conflicts": [], "parents": {}, **given})
    ... ]
    >>> sets()
    [('a', 'b'), ('b', 'c'), ('e',)]
    >>> sets(conflicts=[frozenset("b")], parents={"e": "a"})
    [('c',)]
    >>> sets(conflicts=[frozenset("b"), frozenset("c"), frozenset("e")], inferred=True)
    [('a',)]
    """
    conflicts = list(conflicts)
    passed = [
        s for s in dict.fromkeys(log.passing) if log.exact(s).verdict is Verdict.PASS
    ]

    def largest(candidates: Iterable[ChangeSet]) -> List[ChangeSet]:
        offered = [
            s
            for s in dict.fromkeys(candidates)
            if s
            and s <= within
            and close_down(s, parents) == s
            and not any(conflict <= s for conflict in conflicts)
        ]
        offered = [s for s in offered if not any(s < other for other in offered)]
        return sorted(offered, key=len, reverse=True)

    exact = largest(passed)
    if exact or not inferred:
        return exact
    excluded = {c for conflict in conflicts if len(conflict) == 1 for c in conflict}
    left = (
        frozenset(c for c in s if not excluded & close_down({c}, parents))
        for s in passed
    )
    failing = log.failing
    return largest(
        s
        for s in left
        if log.known(s).verdict is Verdict.PASS and not any(bad <= s for bad in failing)
    )


def green_ci_changes(
    repo: str,
    changes: Sequence[Change],
    *,
    base: str,
    base_sha: str,
    head_shas: Mapping[ChangeId, str],
    skip: AbstractSet[ChangeId] = frozenset(),
    required: Sequence[str] = (),
) -> FrozenSet[ChangeId]:
    """The changes whose green forge CI judged the tree this analysis would build.

    All of these must hold: ``meta['ci_green']``, with every check named in
    ``required`` among ``meta['ci_succeeded']``; the CI ran on the head being
    merged (``meta['head_sha']``) for this base branch (ADR 0016) and this base
    commit (``meta['base_sha']``, which a local ref that was not fetched does
    not match); and the head already contains ``base_sha``, so merging it alone
    gives exactly the head's tree. ``skip`` leaves out changes that need a run
    of their own anyway (stacked ones, and those that rewrite tests, ADR 0045).
    """

    base_names = branch_names(repo, base)

    def judged_this_tree(c: Change) -> bool:
        own_base = c.meta.get("base_ref")
        return (
            c.id not in skip
            and bool(c.meta.get("ci_green"))
            and set(required) <= set(c.meta.get("ci_succeeded") or ())
            and c.meta.get("head_sha") == head_shas[c.id]
            and c.meta.get("base_sha") == base_sha
            and (own_base is None or own_base in base_names)
            and is_ancestor(repo, base_sha, head_shas[c.id])
        )

    return frozenset(c.id for c in changes if judged_this_tree(c))


def _answering_green(
    evaluate: Callable[[ChangeSet], Evaluation],
    log: EvaluationLog,
    green: AbstractSet[ChangeId],
) -> Callable[[ChangeSet], Evaluation]:
    """``evaluate``, except that a green change alone needs no run.

    The answer is not recorded: the log holds what *this* validator judged.
    Anything the log already knows about the set wins.
    """

    def answer(subset: ChangeSet) -> Evaluation:
        if len(subset) == 1 and subset <= green and not log.known(subset):
            return Evaluation(
                subset=frozenset(subset),
                verdict=Verdict.PASS,
                note="the forge's CI is green on this tree",
                cached=True,
            )
        return evaluate(subset)

    return answer


def _answering_many(
    evaluate: Callable[[ChangeSet], Evaluation],
    oracle: Callable[[ChangeSet], Evaluation],
    log: EvaluationLog,
    *,
    green: AbstractSet[ChangeId],
    at_once: int,
) -> Tuple[Callable, Callable]:
    """``evaluate``, and the same for a list of sets, run ``at_once`` at a time.

    ``evaluate`` answers what costs no run (its ``remembers`` says which sets those are).
    ``oracle`` runs the others, each recorded as it finishes, so an interrupt loses only
    those that were running. The log is read and written by the calling thread only.
    The search needs the first of a list, and guesses at the others: their failures are
    recorded as such (a textual conflict is one whoever asks). Inside
    ``answer_many.every_set_needed()`` each set of a list is needed: a split's rounds.
    """
    every_set = [0]  # how deep in splits: a count, so a nested one cannot clear it

    @contextmanager
    def every_set_needed():
        every_set[0] += 1
        try:
            yield
        finally:
            every_set[0] -= 1

    def remembers(subset: ChangeSet) -> bool:
        known = bool(log.known(frozenset(subset)))
        return known or (len(subset) == 1 and green.issuperset(subset))

    def answer(subset: ChangeSet) -> Evaluation:
        return evaluate(subset)

    def answer_many(subsets: Sequence[ChangeSet]) -> List[Evaluation]:
        subsets = [frozenset(subset) for subset in subsets]
        unknown = [s for s in dict.fromkeys(subsets) if not remembers(s)]
        ran = {}
        with closing(run_together(oracle, unknown, at_once=at_once)) as finished:
            for subset, evaluation in finished:
                needed = (
                    every_set[0]
                    or subset == unknown[0]
                    or evaluation.unresolved_conflict
                )
                ran[subset] = log.record(
                    replace(
                        evaluation,
                        guessed=evaluation.verdict is Verdict.FAIL and not needed,
                    )
                )
        return [ran[s] if s in ran else evaluate(s) for s in subsets]

    answer.remembers = remembers
    answer_many.at_once = at_once
    answer_many.every_set_needed = every_set_needed
    return answer, answer_many


def _every_set_needed(split: Callable[..., Any], answer_many: Callable) -> Callable:
    """``split``, during which every set ``answer_many`` is asked for is needed.

    Its signature shows through (:func:`functools.wraps`), so the search still hands it
    the batch oracle when it names ``evaluate_many``.
    """

    @wraps(split)
    def split_needing_every_set(*args, **options):
        with answer_many.every_set_needed():
            return split(*args, **options)

    return split_needing_every_set


def _run_vouched(
    analysis: "Analysis",
    log: EvaluationLog,
    oracle: Callable[[ChangeSet], Evaluation],
    vouched: AbstractSet[ChangeId],
    *,
    may_run: Callable[[], bool] = lambda: True,
) -> List[ChangeSet]:
    """Run each recommended set that rests partly on the forge's word.

    Never recommend what this validator has not seen: a recommended set holding
    a vouched change and never run as a whole is run once, whatever its size
    (``component_local`` can combine changes that were each only vouched for).
    A failure says the CI was not a stand-in for the validator: the vouched
    changes are then run alone, and only the ones that fail are taken out.

    ``may_run`` says whether the budget allows another run. The sets it did not
    reach are returned, for the caller to report as unverified.
    """

    def verdict(subset: ChangeSet) -> Optional[Verdict]:
        """The logged or freshly run PASS/FAIL, or None if there is no answer."""
        known = log.exact(subset)
        if (known is None or known.guessed) and may_run():
            known = log.record(oracle(subset))
        if known is None or known.verdict not in (Verdict.PASS, Verdict.FAIL):
            return None
        return known.verdict

    def without(subset: ChangeSet, bad: set) -> ChangeSet:
        """``subset`` less ``bad`` and whatever is stacked on them."""
        gone = set(bad)
        while True:
            more = {c for c in subset - gone if analysis.stacks.get(c) in gone}
            if not more:
                return frozenset(subset - gone)
            gone |= more

    unanswered: List[ChangeSet] = []

    def _fails_only_together(subset: ChangeSet) -> List[ChangeSet]:
        """Sets to keep when ``subset`` fails and no vouched change fails alone.

        Each vouched change whose removal makes the rest pass is in every failing core;
        the rest then pass as verified sets. When those changes also fail together (one
        more run) that is a conflict, recorded: two vouched changes that fail only
        together used to drop the whole set and say nothing.
        """
        passing = {}
        for c in sorted(subset & set(vouched)):
            rest = without(subset, {c})
            answer = verdict(rest) if rest else Verdict.FAIL
            if answer is Verdict.PASS:
                passing[c] = rest
            elif answer is None:  # no answer (budget, ERROR): report it as unchecked
                unanswered.append(rest)
        if len(passing) >= 2 and verdict(frozenset(passing)) is Verdict.FAIL:
            analysis.conflicts = _dedupe_conflicts(
                analysis.conflicts + [frozenset(passing)]
            )
        return list(passing.values())

    kept: List[ChangeSet] = []
    unchecked: List[ChangeSet] = []
    culprits: set = set()
    for subset in analysis.maximal_sets:
        if not subset & set(vouched):
            kept.append(subset)
            continue
        subset = without(subset, culprits)
        answer = verdict(subset)
        if answer is Verdict.FAIL:
            bad = {
                c
                for c in sorted(subset & set(vouched))
                if verdict(frozenset({c})) is Verdict.FAIL
            }
            culprits |= bad
            analysis.notes.append(
                f"CI DISAGREES: {', '.join(sorted(subset))} holds a change that is "
                "green on the forge and does not pass here"
                + (f" ({', '.join(sorted(bad))} fails alone)" if bad else "")
                + ". The conflicts found with it may be that change's own fault: "
                "run again without trust_green_ci."
            )
            if not bad:
                kept.extend(_fails_only_together(subset))
                continue
            subset = without(subset, bad)
            answer = verdict(subset) if subset else None
            if answer is Verdict.FAIL:
                continue
        if not subset:
            continue
        kept.append(subset)
        if answer is None:
            unchecked.append(subset)

    # A conflict found after a set was handled can still sit in a set whose run gave no
    # answer (an ERROR, or the budget): take a failing change out of those, and drop one
    # that holds a recorded conflict of several changes.
    kept.extend(unanswered)
    unchecked.extend(unanswered)
    together = [c for c in analysis.conflicts if len(c) > 1]

    def settle(s):
        s = without(s, culprits)
        return frozenset() if any(c <= s for c in together) else s

    stripped = {s: settle(s) for s in unchecked}
    kept = [stripped.get(s, s) for s in kept]
    unchecked = [
        s
        for s in dict.fromkeys(stripped.values())
        if s and not (log.exact(s) and log.exact(s).verdict is Verdict.PASS)
    ]
    kept = [s for s in kept if s]

    # Only a set that passed here (or never held a vouched change) takes its subsets
    # with it: one the budget never reached must not hide a set that was run and passed.
    analysis.maximal_sets = [
        s
        for s in dict.fromkeys(kept)
        if not any(s < other and other not in unchecked for other in kept)
    ]
    if culprits:
        analysis.conflicts = _dedupe_conflicts(
            analysis.conflicts + [frozenset({c}) for c in culprits]
        )
    return [s for s in unchecked if s in analysis.maximal_sets]


def _mark_unverified(
    analysis: "Analysis",
    log: EvaluationLog,
    *,
    trusted: bool,
    unchecked: Sequence[ChangeSet] = (),
) -> None:
    """Flag every reported set that was never evaluated as a whole.

    The log is the source of truth: a set is verified iff it has an exact
    recorded PASS. Inference across the monotone closure does not count here —
    a passing *superset* is what makes a set good by inference, and if such a
    superset existed it would be the answer instead.

    ``trusted`` (the validator declared itself component-local) means combining
    is sound by contract, so a set is verified too when its part in each component
    is. The ``unchecked`` sets are flagged whatever ``trusted`` says.
    """

    def passed(s: ChangeSet) -> bool:
        return bool(log.exact(s)) and log.exact(s).verdict is Verdict.PASS

    analysis.unverified_sets = [
        s
        for s in analysis.maximal_sets
        if s in unchecked
        or not (passed(s) or (trusted and all(map(passed, analysis.parts_of(s)))))
    ]
    if analysis.unverified_sets:
        analysis.notes.append(
            "NOT VERIFIED: "
            + "; ".join(
                set_key(s) and ", ".join(set_key(s)) or "(base alone)"
                for s in analysis.unverified_sets
            )
            + " — reported without ever being merged and validated as a whole. "
            "These are combinations of per-component answers, and a whole-repo "
            "validator can object to a combination it has never seen. Re-run "
            "with a larger budget before acting on them."
        )


def _common_base(repo: str, changes: Sequence[Change]) -> str:
    """The commit every change can fairly be measured against.

    When all candidates already share a base, that is it. When they do not
    (stacked PRs, PRs opened against a non-default branch), fall back to the
    merge base of all of them — and the caller is told, because "which base"
    silently differing is the classic way this analysis becomes meaningless.
    """
    bases = {c.base for c in changes}
    if len(bases) == 1:
        return next(iter(bases))
    current = resolve(repo, sorted(bases)[0])
    for other in sorted(bases)[1:]:
        current = merge_base(repo, current, resolve(repo, other))
    return current


def _dedupe_conflicts(conflicts: Sequence[ChangeSet]) -> List[ChangeSet]:
    """Keep only the minimal conflicts; a superset of a conflict says nothing new."""
    unique = {frozenset(c) for c in conflicts if c}
    return sorted(
        (c for c in unique if not any(other < c for other in unique)),
        key=lambda c: (len(c), set_key(c)),
    )


def _side_log(
    log_path: Optional[str],
    repo: str,
    artifacts: Optional[Mapping[str, MutableMapping]],
    *,
    caller_log: bool,
    key: str,
) -> EvaluationLog:
    """A log kept beside the full check's: the narrowed checks', the probes'.

    Beside an explicit log path; in memory when the caller passed its own log
    object (whose store we cannot see, so we do not write elsewhere behind its
    back); otherwise its own key in the artifact store.
    """
    if log_path:
        stem, ext = os.path.splitext(str(log_path))
        suffix = "narrowed" if key == NARROWED_LOG_KEY else key
        return EvaluationLog(f"{stem}.{suffix}{ext or '.jsonl'}")
    if caller_log:
        return EvaluationLog(MemoryLines())
    from mergeset.tiers import tier_lines  # tiers builds on this module

    return EvaluationLog(
        tier_lines(repo, key, store=artifacts["evaluations"] if artifacts else None)
    )


def files_on_base(repo: str, base_sha: str) -> Callable[[str, Sequence[str]], bool]:
    """``(path, changed files) -> whether the base has that file``.

    ``path`` as a runner prints it, which may be from a package's directory. The file a
    change names in full is that very file; else any file of the base that ends so counts.
    """
    listed: List[set] = []

    def on_base(path: str, changed: Sequence[str]) -> bool:
        if not listed:
            listed.append(
                set(git_names(repo, "ls-tree", "-r", "--name-only", base_sha))
            )
        if path in changed:
            return path in listed[0]
        return any(_same_path(path, there) for there in listed[0])

    return on_base


def _presence(repo: str, base_sha: str, head_shas: Mapping[ChangeId, str]):
    """``subset -> (path -> whether it exists on the base and no change in subset deletes it)``.

    Read from git once per change, when first asked: a probe of a file the merged
    tree lacks fails for want of the file, which says nothing about the set.
    """
    on_base: List[set] = []
    deleted: Dict[ChangeId, set] = {}

    def base_files() -> set:
        if not on_base:
            on_base.append(
                set(git_names(repo, "ls-tree", "-r", "--name-only", base_sha))
            )
        return on_base[0]

    def deleted_by(cid: ChangeId) -> set:
        if cid not in deleted:
            deleted[cid] = {
                path
                for status, path in changed_paths_status(repo, base_sha, head_shas[cid])
                if status == "D"
            }
        return deleted[cid]

    def present(subset: ChangeSet):
        gone = set().union(*(deleted_by(c) for c in subset if c in head_shas))
        files = base_files()
        return lambda path: path in files and path not in gone

    return present


#: The artifact-store key of the narrowed checks' log. Not a valid tier name
#: (tiers are identifiers), so it cannot collide with one.
NARROWED_LOG_KEY = "narrowed-checks"

#: The artifact-store key of the fail-first probes' log (``analyze(fail_first=...)``).
PROBE_LOG_KEY = "fail-first-probes"

#: At most this many "failed differently" notes per run; the rest are counted.
_MAX_OTHER_FAILURE_NOTES = 5


def narrowing(
    analysis: Analysis,
    validate: Callable,
    *,
    log: EvaluationLog,
    oracle: Callable[[Callable], Callable[[ChangeSet], Evaluation]],
    pins: dict,
    checker: str = "the validator",
    on_base: Optional[Callable[[str, Sequence[str]], bool]] = None,
) -> Callable[[Evaluation, ChangeSet], Optional[Callable]]:
    """``(failed evaluation, set) -> a cached oracle running only the failing check``, or ``None``.

    One cached oracle per distinct narrowed check, answered from its own
    pinned view of ``log``; ``checker`` names the validator in notes; ``on_base`` says whether
    the base has a file (:func:`files_on_base`). The search decides whether
    to use it (it must fail on the set and pass on the base, both counted
    against the budget) and confirms what it finds with the full check; see
    :func:`mergeset.solve.find_maximal_good_sets`.

    A narrowed check with no fingerprint is never used: its verdicts could not
    be told apart from another narrowed check's in the log.
    """
    made: Dict[str, Callable] = {}
    said = set()
    other_failures = {"noted": 0, "more": 0}

    def say_once(key: str, text: str) -> None:
        if key not in said:
            said.add(key)
            analysis.notes.append(text)

    def narrow(failed: Evaluation, subset: ChangeSet) -> Optional[Callable]:
        if failed.validation is None:
            return None  # a textual conflict: there is no test to narrow to
        narrowed = narrowed_validation(validate, failed.validation)
        if narrowed is None:
            say_once(
                "cannot",
                f"Narrowing was asked for, but {checker} could not narrow "
                f"the failure of {set_key(subset)} (no failing tests named, or "
                "no narrow template for it); it was shrunk with the full check.",
            )
            return None
        key = fingerprint_of(narrowed)
        if key is None:
            say_once(
                "unfingerprinted",
                "Narrowing skipped: the narrowed check has no fingerprint, so "
                "its verdicts could not be kept apart from other checks'.",
            )
            return None
        # Of the stage that failed, not of an advisory one before it.
        stages = failed.validation.stages
        brought = (stages[-1].failing_files if stages else ()) or (
            failed.validation.failing_files
        )
        changed = [f for c in subset for f in analysis.files_by_change.get(c, ())]
        if (
            brought
            and on_base is not None
            # Stages with no template narrow to "stop after the one that failed",
            # which runs no file in particular.
            and getattr(narrowed, "narrowed_stages", True)
            and all(any(_same_path(b, f) for f in changed) for b in brought)
            and not any(on_base(b, changed) for b in brought)
        ):
            say_once(
                "brought",
                f"Narrowing skipped for a failure in {', '.join(brought)}, which a "
                "change adds: the base has no such file, so a check of it alone cannot "
                "pass there.",
            )
            return None
        if key not in made:
            made[key] = log.pinned(validator=key, **pins).caching(oracle(narrowed))
        return _noting_other_failures(analysis, made[key], failed, other_failures)

    narrow.other_failures = other_failures
    return narrow


def _never_failed_in_full(
    analysis: Analysis, logs: Sequence[EvaluationLog]
) -> List[ChangeSet]:
    """The conflicts that failed a narrowed check or a probe, and no full check of ``logs``.

    A search confirms what it finds; one that ran out of budget first has not.
    """
    # From the logs, not from this run's counts: an earlier run's rows answer too.
    lighter = [
        log.pinned(base=analysis.base_sha, heads=analysis.head_shas)
        for log in (analysis.narrowed_log, analysis.probe_log)
        if log is not None
    ]
    failed_lightly = {
        frozenset(row.subset)
        for log in lighter
        for row in log
        if row.verdict is Verdict.FAIL
    }

    def failed_in_full(conflict: ChangeSet) -> bool:
        rows = (log.exact(conflict) for log in logs)
        return any(row is not None and row.verdict is Verdict.FAIL for row in rows)

    found = failed_lightly & {frozenset(conflict) for conflict in analysis.conflicts}
    return sorted((c for c in found if not failed_in_full(c)), key=set_key)


def note_narrowing(
    analysis: Analysis,
    *narrowings: Optional[Callable],
    logs: Sequence[EvaluationLog],
) -> None:
    """Say how many runs checked only the failing tests, replacing what was said before.

    ``narrowings``: what :func:`narrowing` made, for the failures it left uncounted.
    ``logs``: of the full checks, which say what conflicts they confirmed.
    """
    unconfirmed = _never_failed_in_full(analysis, logs)
    analysis.notes[:] = [n for n in analysis.notes if not n.startswith(_NOT_CONFIRMED)]
    if unconfirmed:
        analysis.notes.append(
            f"{_NOT_CONFIRMED}{'; '.join(str(set_key(c)) for c in unconfirmed)} failed "
            "the narrowed check or the fail-first probe, and the full check was not run "
            "on it (the budget ran out, or conflicts were not to be confirmed). Run it "
            "again before acting on it."
        )
    if analysis.narrowed_evaluations:
        analysis.notes[:] = [
            n for n in analysis.notes if not n.startswith(_NARROWING_NOTE)
        ]
        analysis.notes.append(
            f"{_NARROWING_NOTE}{analysis.narrowed_evaluations} runs this run checked "
            "only the failing tests (kept in their own log). They steer the search "
            "and vouch for nothing: "
            + ("" if unconfirmed else "every conflict failed the full check too, and ")
            + "only a full check verifies a set."
        )
    more = sum(getattr(n, "other_failures", {}).get("more", 0) for n in narrowings)
    if more:
        analysis.notes.append(
            f"... and {more} more sets failed differently while narrowing."
        )


_NARROWING_NOTE = "Narrowing: "
_NOT_CONFIRMED = "NOT CONFIRMED: "


def _noting_other_failures(
    analysis: Analysis,
    evaluate: Callable,
    failed: Evaluation,
    tally: dict,
) -> Callable[[ChangeSet], Evaluation]:
    """``evaluate``, noting sets whose narrowed run fails with other tests than ``failed``'s.

    Such a set is bad all the same (a narrowed FAIL is a FAIL of the full
    check), so it stays a FAIL to the search; it is only never a PASS. The
    conflict the search ends with is confirmed by the full check and reported
    under its own failure. ``tally`` is shared across failures, to cap notes.
    """
    target = set(failed.validation.failing_tests or ())
    noted = set()

    def evaluate_noting(subset: ChangeSet) -> Evaluation:
        result = evaluate(subset)
        if result.verdict is Verdict.FAIL and result.validation is not None:
            seen = set(result.validation.failing_tests or ())
            if target and not seen & target and subset not in noted:
                noted.add(subset)
                if tally["noted"] < _MAX_OTHER_FAILURE_NOTES:
                    tally["noted"] += 1
                    analysis.notes.append(
                        f"While narrowing a failure of {', '.join(sorted(target))}, "
                        f"{set_key(subset)} failed differently "
                        f"({_failure_detail(result)}): counted as failing, never "
                        "as passing; the conflict it leads to is reported on its own."
                    )
                else:
                    tally["more"] += 1
        return result

    return evaluate_noting


def base_failure_of(evaluate: Callable) -> Optional[str]:
    """Run ``evaluate`` on the base alone (the empty change set).

    Returns ``None`` when the base passes, otherwise the most specific detail
    of why it does not: that failure is *pre-existing*, the base's, never a
    change's. The row lands in the evaluation log like any other. This is the
    base check :func:`analyze` makes, callable on its own (i2mint/mergeset#68).
    """
    baseline = evaluate(frozenset())
    if baseline.verdict is Verdict.PASS:
        return None
    return _failure_detail(baseline)


def _failure_detail(evaluation) -> str:
    """The most specific thing we can say about why an evaluation failed.

    Failing test ids when the runner named some; otherwise the tail of what it
    printed, because "exit code 1 and nothing else" is exactly the case where a
    bare verdict leaves the user with nowhere to look.
    """
    validation = evaluation.validation
    if validation is not None:
        if validation.failing_tests:
            return "; ".join(validation.failing_tests[:5])
        tail = (validation.stdout_tail or "").strip().splitlines()
        if tail:
            return f"exit {validation.returncode}: " + " / ".join(tail[-3:])
        return (
            f"the validation command exited {validation.returncode} and printed nothing"
        )
    if evaluation.merge is not None and not evaluation.merge.ok:
        return evaluation.merge.detail or "the merge failed"
    return evaluation.note or "no detail was reported"
