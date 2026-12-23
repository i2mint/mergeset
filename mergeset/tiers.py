"""Tiered validation: a cheap oracle screens, an expensive one confirms.

``mergeset`` searches a **monotone** predicate — if a set fails, every superset
fails — which is what makes the search tractable at all. This module uses the
second half of that structure, which the package has so far left on the table:

    **The tiers are monotone in each other.** A set that fails a cheap tier
    fails overall, whatever the expensive tier would have said. So a cheap tier
    is a *sound filter*, and an expensive tier only ever needs to run on
    cheap-tier survivors.

That has a consequence worth stating as a lemma, because it is what makes an
unaffordable tier affordable:

    **Every maximal good set of the full oracle is contained in some maximal
    good set of the screen.** (If ``S`` passes everything then it passes the
    screen, so it sits inside some maximal screen-passing set.)

The maximal screen-passing sets are the **frontier**, and there are usually a
handful of them — four, on a real run of eighteen changes. Everything else the
search touches is *interior*: hitting-set probes and conflict shrinking, dozens
of evaluations, none of which can be the answer. So the question stops being
"which of 2**18 subsets do I dare run browser tests on" and becomes "how few runs
confirm these four".

The claim is **not** that the expensive tier never touches the interior — that
would be false, and measuring it says so. A conflict visible *only* to the deep
tier has to be shrunk at deep prices, and QuickXplain's ``O(k log(n/k))`` queries
for a conflict of size ``k`` are interior by construction. What holds is the
useful half: a set the screen refutes is never paid for at depth, so the interior
the *screen* explores is free, and deep spending is bounded by the frontier plus
the shrinking that genuine deep-only conflicts force. On eight branches with one
deep-only conflict that is 7 deep runs against 10 screen runs; with no deep-only
conflict it is the frontier and nothing else.

Mechanically that is one composed evaluator with two properties:

- **it short-circuits** — a cheap-tier failure answers the query without paying
  for the deep tier;
- **each tier keeps its own log.** A cheap-tier PASS is not evidence about the
  deep tier, so the two verdicts must not share a cache entry. This is D25 one
  level up: *verified* has to mean **verified at the tier you are claiming**,
  and a set confirmed only to the unit tier says so.

Two stages, and what each costs:

1. **Screen** — the ordinary search (:func:`mergeset.analyze`), with the cheap
   tier as its validator. Pays the whole interior at cheap-tier prices and
   returns the frontier plus every conflict it found.
2. **Confirm** — the same search again, one tier deeper, *seeded with those
   conflicts* so it starts almost finished. Its candidates are frontier sets;
   its interior is answered from the screen's log for free.

If a deep tier is unavailable (no container daemon today) or unaffordable,
stage 2 is skipped rather than degraded, and the answer is labelled with the
depth it actually reached. **A tier that did not run is not a tier that
passed.**
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from dataclasses import dataclass, field, replace
from functools import partial
from typing import (
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from mergeset.analysis import (
    NARROWED_LOG_KEY,
    Analysis,
    analyze,
    direct_conflicts,
    files_on_base,
    narrowing,
    note_narrowing,
    note_on_guesses,
    note_oracle_rewrites,
    unmatched_log_notes,
)
from mergeset.oracle_delta import rewritten_paths
from mergeset.base import (
    Change,
    ChangeId,
    ChangeSet,
    Evaluation,
    EvaluationAborted,
    MergeOutcome,
    MergesetError,
    ValidationOutcome,
    Verdict,
    set_key,
)
from mergeset.confirm import confirming_run as _confirming_run
from mergeset.cost import CostModel, MeasuredCost
from mergeset.log import EvaluationLog, JsonlLines, StoreLines
from mergeset.oracle import (
    git_oracle,
    oracle_resolving_as,
    resolver_fingerprint_of,
)
from mergeset.solve import (
    confirm_conflict,
    SearchState,
    SPLIT_AFTER,
    as_split,
    find_maximal_good_sets,
    minimal_hitting_sets,
    quickxplain,
)
from mergeset.stacks import close_down, largest_closed_subset
from mergeset.storage import evaluation_log_path, slugify
from mergeset.validation import fingerprint_of, recorded_fingerprint


@dataclass(frozen=True)
class Tier:
    """One rung of validation, from cheapest to dearest.

    Args:
        name: What this tier is (``unit``, ``integration``, ``e2e``). It names
            the tier's own evaluation log and appears in every claim the report
            makes, because "passed the unit tier" and "passed everything" are
            different facts.
        validate: ``worktree -> ValidationOutcome`` — the same contract as every
            validator in :mod:`mergeset.validation`, so
            :func:`~mergeset.validation.staged_validation` and friends drop
            straight in. A tier is *one* validator; the stages *within* it are
            that validator's own business.
        cost: Declared seconds per run, used until the tier has been timed.
            Worth setting for a tier nobody has run yet: it is what stops a
            cost-ordered scheduler treating an unmeasured tier as cheap.
        available: ``() -> bool`` — is the infrastructure this tier needs up?
            The honest reason a tier gets skipped is usually not budget but
            absence: no daemon, no display, no credentials. ``None`` means
            always available, which is the truth for a unit-test tier.

    >>> from mergeset.validation import merge_only_validation
    >>> tier = Tier('merge', merge_only_validation(), cost=0.5)
    >>> tier.name, tier.is_available()
    ('merge', True)
    >>> Tier('e2e', merge_only_validation(), available=lambda: False).is_available()
    False
    """

    name: str
    validate: Callable[[str], ValidationOutcome]
    cost: Optional[float] = None
    available: Optional[Callable[[], bool]] = None

    def is_available(self) -> bool:
        """Whether this tier can run right now."""
        return True if self.available is None else bool(self.available())


@dataclass(frozen=True)
class AnytimeAnswer:
    """The best answer so far, and how much better an answer could still be.

    ``bound`` is a genuine upper bound, not a hope. Every conflict — found at
    any tier, by any pre-oracle — refutes a real set, so the heaviest set that
    no known conflict forbids is the heaviest set that *could* still pass. Its
    weight is therefore an upper bound on the optimum, and ``gap`` is what is
    still unknown.

    ``gap <= 0`` together with full tier depth is a **certificate**: the
    heaviest set nothing refutes has itself been validated, so nothing better
    exists. That is a stopping rule rather than a budget running out.

    Attributes:
        best: Heaviest set validated so far, at ``best_tier``.
        best_weight: Its weight (the sum of its changes' weights).
        best_tier: Deepest tier that actually ran on ``best``; ``None`` when
            nothing has been validated yet.
        full_depth: True iff every tier ran on ``best``. When False, ``best`` is
            a partial claim however good ``gap`` looks.
        bound, bound_set: The upper bound and the set that realizes it.
        gap: ``bound - best_weight`` — what might still be being missed.
        optimal: ``gap <= 0 and full_depth``; nothing better exists.
        pending: ``(set, estimated seconds to confirm)`` for candidates not yet
            taken to full depth. The answer to "what would closing the gap
            cost".
        spent: Seconds spent, per tier.
    """

    best: Optional[ChangeSet]
    best_weight: float
    best_tier: Optional[str]
    full_depth: bool
    bound: float
    bound_set: Optional[ChangeSet]
    gap: float
    optimal: bool
    pending: Sequence[Tuple[ChangeSet, float]] = ()
    spent: Mapping[str, float] = field(default_factory=dict)

    def summary(self) -> str:
        """One line a progress display or a report can print.

        >>> AnytimeAnswer(frozenset({'a'}), 1.0, 'unit', False, 2.0,
        ...               frozenset({'a', 'b'}), 1.0, False).summary()
        'best 1 change (weight 1.0, confirmed to tier `unit`); bound 2.0; gap 1.0'
        >>> AnytimeAnswer(frozenset({'a', 'b'}), 2.0, 'e2e', True, 2.0,
        ...               frozenset({'a', 'b'}), 0.0, True).summary()
        'best 2 changes (weight 2.0, all tiers); provably maximal'
        """
        if self.best is None:
            return f"nothing validated yet; bound {round(self.bound, 3)}"
        depth = (
            "all tiers" if self.full_depth else f"confirmed to tier `{self.best_tier}`"
        )
        n = len(self.best)
        head = (
            f"best {n} change{'s' if n != 1 else ''} "
            f"(weight {round(self.best_weight, 3)}, {depth})"
        )
        if self.optimal:
            return head + "; provably maximal"
        return head + f"; bound {round(self.bound, 3)}; gap {round(self.gap, 3)}"


@dataclass
class TieredAnalysis:
    """Result of a tiered run.

    ``analysis`` is an ordinary :class:`~mergeset.analysis.Analysis` whose
    ``maximal_sets``, ``unverified_sets`` and ``notes`` have been updated to the
    depth validation actually reached — so every existing report renders it
    unchanged and says the right thing about tiers.
    """

    tiers: List[Tier]
    analysis: Analysis
    logs: Dict[str, EvaluationLog]
    cost_model: CostModel
    #: How deep validation actually got, as a tier name.
    depth_reached: Optional[str] = None
    #: ``tier -> why it did not run``. Empty is the normal case.
    skipped: Dict[str, str] = field(default_factory=dict)
    #: Seconds spent per tier, measured from that tier's log.
    spent: Dict[str, float] = field(default_factory=dict)
    #: Evaluations actually performed, per tier.
    runs: Dict[str, int] = field(default_factory=dict)
    answer: Optional[AnytimeAnswer] = None
    #: Changes the caller required in the answer, if any.
    must_include: ChangeSet = frozenset()
    #: Heaviest validated set containing every change in ``must_include``.
    #: ``None`` when they cannot all be kept together. A second, differently
    #: constrained answer -- never a replacement for the first.
    best_including: Optional[ChangeSet] = None

    @property
    def maximal_sets(self) -> List[ChangeSet]:
        """The answer: maximal sets at the depth reached."""
        return list(self.analysis.maximal_sets)

    def cost_lines(self) -> List[str]:
        """One line per tier: what its log records, and how the tier is priced.

        Runs and seconds are read from the tier's log, so they include earlier
        invocations against the same commits, and the line says so. The price
        says where it came from -- ``measured`` from the log, ``declared`` by
        the caller, or neither, in which case the model's default is shown --
        because an estimate with no provenance reads as a fact.
        """
        summarize = getattr(self.cost_model, "summary", None)
        summary = summarize() if callable(summarize) else None
        lines = []
        for tier in self.tiers:
            row = (summary or {}).get(tier.name, {})
            spent = self.spent.get(tier.name, 0.0)
            runs = self.runs.get(tier.name, 0)
            line = (
                f"Tier `{tier.name}`: {runs} run{'s' if runs != 1 else ''} on "
                f"record, {spent:.1f}s in total"
            )
            if row.get("source") == "measured":
                line += f"; priced from measurements, median {row['median_seconds']}s"
            elif row.get("source") == "declared":
                line += f"; priced as declared, {row['declared_seconds']}s per run"
            elif summary is None:
                # A model that publishes no provenance: say what it charges,
                # not where that came from.
                price = self.cost_model.estimate(tier.name, frozenset())
                line += f"; priced by the cost model at {round(price, 1)}s per run"
            else:
                default = self.cost_model.estimate(tier.name, frozenset())
                line += (
                    f"; no measured or declared price, so a default of "
                    f"{round(default, 1)}s per run is assumed"
                )
            if tier.name in self.skipped:
                line += "; skipped (the reason is in the notes)"
            lines.append(line + ".")
        return lines

    def credited_tier(
        self, subset: ChangeSet, *, entered: Optional[str] = None
    ) -> Optional[str]:
        """:meth:`verified_tier`, crediting a tier deeper than ``entered`` (one this
        run did not enter, so its rows come from an earlier run) only when its exact
        PASS records the commits and a known validator, and the tier was not skipped
        for failing on the base alone (#36). A row that pins less (a Python callable's
        ``unknown`` validator, a row adopted by ``trust_unpinned``) is no evidence that
        a run here would pass.
        """
        from mergeset.base import UNKNOWN_FINGERPRINT

        names = [t.name for t in self.tiers]
        limit = names.index(entered) if entered in names else len(names) - 1
        deepest = None
        for i, tier in enumerate(self.tiers):
            log = self.logs.get(tier.name)
            exact = log.exact(frozenset(subset)) if log else None
            if exact is None or exact.verdict is not Verdict.PASS:
                return deepest
            if i > limit and (
                not exact.pinned
                or exact.validator in (None, UNKNOWN_FINGERPRINT)
                or self.skipped.get(tier.name, "").startswith(_BASE_FAILS)
            ):
                return deepest
            deepest = tier.name
        return deepest

    def verified_tier(self, subset: ChangeSet) -> Optional[str]:
        """The deepest tier that recorded an exact PASS for ``subset``.

        Inference across the monotone closure deliberately does not count. A
        passing *superset* is what makes a subset good by inference, and if such
        a superset existed it would be the answer instead — so for the purpose
        of "was this claim actually run", only an exact recorded PASS counts.
        D25's rule, applied per tier.
        """
        deepest = None
        for tier in self.tiers:
            log = self.logs.get(tier.name)
            exact = log.exact(frozenset(subset)) if log else None
            if exact is None or exact.verdict is not Verdict.PASS:
                return deepest
            deepest = tier.name
        return deepest


# --------------------------------------------------------------------------
# The lever: one evaluator per tier, chained and short-circuiting
# --------------------------------------------------------------------------


def chained_evaluate(evaluators: Sequence[Callable[[ChangeSet], Evaluation]]):
    """Compose per-tier evaluators into one, short-circuiting on the first failure.

    This is the lever. A set the cheap tier refutes never reaches the expensive
    one, so the search's interior — every hitting-set probe, every QuickXplain
    step — is paid at cheap-tier prices, and the expensive tier is spent only on
    sets that survived.

    >>> def cheap(s):
    ...     return Evaluation(s, Verdict.FAIL if 'bad' in s else Verdict.PASS)
    >>> deep_calls = []
    >>> def deep(s):
    ...     deep_calls.append(set_key(s))
    ...     return Evaluation(s, Verdict.PASS)
    >>> evaluate = chained_evaluate([cheap, deep])
    >>> evaluate(frozenset({'bad', 'x'})).verdict.value
    'fail'
    >>> deep_calls
    []
    >>> evaluate(frozenset({'x'})).verdict.value
    'pass'
    >>> deep_calls
    [('x',)]
    """
    if not evaluators:
        raise ValueError("chained_evaluate needs at least one evaluator")

    def evaluate(subset: ChangeSet) -> Evaluation:
        result = None
        for evaluate_at_tier in evaluators:
            result = evaluate_at_tier(subset)
            if result.verdict is not Verdict.PASS:
                return result
        return result

    return evaluate


_TIER_UNSAFE = re.compile(r"[^a-z0-9_-]+")


def tier_key(tier: str) -> str:
    """The key-safe form of a tier name.

    The repository half of a log key has always been slugified; the tier half
    was interpolated raw, and that is not merely untidy. ``e2e`` and ``E2E`` are
    two tier names and one file on macOS and Windows — a cheap-tier PASS
    answering an expensive-tier question, on the default filesystem of two of
    three platforms. ``a/b`` and ``x/../y`` reach outside the store entirely.

    Case is folded rather than preserved because the collision is the point: two
    names differing only in case must be *rejected* as duplicates, never
    silently merged into one log. A name that had to be changed at all carries a
    short digest of the original, so two different unsafe names cannot be
    flattened onto one key either.

    ``mergeset.storage.slugify`` is not reused here: it always appends a digest,
    which is right for a long filesystem path and wrong for a name a person
    typed and will read back in a report.

    >>> tier_key('e2e'), tier_key('E2E')
    ('e2e', 'e2e')
    >>> tier_key('a/b') == tier_key('x/../y')
    False
    >>> '/' in tier_key('a/b')
    False
    """
    name = str(tier).strip()
    if not name:
        raise ValueError(
            "A tier name cannot be blank; it names this tier's evaluation log, "
            "and two blank names would be one log."
        )
    folded = name.lower()
    key = _TIER_UNSAFE.sub("-", folded).strip("-")
    if key != folded:
        digest = hashlib.sha256(folded.encode()).hexdigest()[:6]
        key = f"{key or 'tier'}-{digest}"
    return key


def tier_lines(repo: str, tier: str, *, store=None):
    """The append-only lines object backing one tier's evaluation log.

    One log per tier, in the same artifact store as everything else, keyed by
    repository *and* tier. Sharing one log between tiers would make a cheap
    PASS answer an expensive question, which is the one thing this module
    exists to prevent — so both halves of the key are slugified.

    >>> backing = {}
    >>> lines = tier_lines('/x/proj/widget', 'e2e', store=backing)
    >>> lines.append({'a': 1}); list(backing)[0].endswith('.e2e.jsonl')
    True
    """
    name = tier_key(tier)
    if store is None:
        path = evaluation_log_path(repo)
        stem, ext = os.path.splitext(path)
        return JsonlLines(f"{stem}.{name}{ext}")
    key = f"{slugify(os.path.abspath(os.path.expanduser(str(repo))))}.{name}.jsonl"
    return StoreLines(store, key)


def _sync_costs(
    cost_model: CostModel,
    log: EvaluationLog,
    tier: str,
    ingested: Dict[str, int],
) -> float:
    """Feed a tier's new log rows to the cost model; return the seconds it records.

    The log has recorded the wall-clock of every evaluation since the package
    was written, so the price of a tier is measured rather than declared — this
    is what reads it back.

    ``ingested`` tracks how many rows each tier has already contributed, so
    calling this after every stage adds only what is new. An earlier version
    cleared the model's observation list instead, which worked for
    :class:`~mergeset.cost.MeasuredCost` and silently double-counted into every
    other :class:`~mergeset.cost.CostModel`: the seam publishes a protocol with
    no ``reset``, so the facade must not require one. The count assumes the
    log's pins do not change between calls, which is how ``analyze_tiered``
    uses it: rows are filtered by validator, and a filter that changed would
    shift the count.
    """
    # Every row, pinned to these commits or not: what an evaluation cost is a
    # fact about the tier, and a rewritten branch does not make it untrue. Not
    # rows judged by another validator, though: an edited command is a new
    # price, and a 2 s check's timings must not admit a 600 s one (#32). Rows
    # recording no validator (written before #32) still price it: they are most
    # often from the same command, and leaving them out would price every tier
    # from the default on the first run after an upgrade -- the over-admission
    # this function exists to prevent. Not rows another resolver decided
    # either (#34): an assisted row's time includes the resolver's, and a
    # conflict's is a merge alone.
    other = {id(e) for e in [*log.other_validator, *log.other_resolver]}
    durations = [
        (e.subset, e.duration)
        for e in log.rows
        if (e.duration or 0) > 0 and id(e) not in other
    ]
    already = ingested.get(tier, 0)
    for subset, seconds in durations[already:]:
        cost_model.observe(tier, subset, seconds)
    ingested[tier] = len(durations)
    # What this answer cost: the rows it rests on, the same population that
    # `runs` counts -- not time spent on heads that have since moved.
    return sum(e.duration or 0 for e in log)


def _seed_conflicts(analysis: Analysis) -> List[ChangeSet]:
    """Every conflict the cheap phases established, in one list.

    The deep search is seeded with these so it starts at the frontier instead of
    rediscovering, at deep-tier prices, what a ``merge-tree`` call already knew.
    """
    seeds = [frozenset(c) for c in analysis.conflicts]
    seeds += [frozenset({a, b}) for a, b, _ in analysis.textual_conflicts]
    seeds += [frozenset({cid}) for cid in analysis.singleton_conflicts]
    return [s for s in seeds if s]


def _runs_allowed(
    cost_model: CostModel,
    tier: str,
    biggest: ChangeSet,
    *,
    budget_seconds: Optional[float],
    max_runs: Optional[int],
    reserve: float = 0.0,
) -> Optional[int]:
    """How many runs of ``tier`` the budget admits; ``None`` means unlimited.

    Priced on the *largest* candidate with the *pessimistic* estimate, so the
    number is one the run can actually honour. An explicit ``max_runs`` wins,
    because a stated cap is a decision and a budget is an inference.

    ``reserve`` comes off the budget before dividing — the tier's own base check
    is a real evaluation, and the most expensive one it will run, being the only
    one guaranteed to pay the cold setup path.

    >>> from mergeset.cost import MeasuredCost
    >>> cost = MeasuredCost(declared={'e2e': 300.0})
    >>> _runs_allowed(cost, 'e2e', frozenset({'a'}), budget_seconds=700, max_runs=None)
    2
    >>> _runs_allowed(cost, 'e2e', frozenset({'a'}), budget_seconds=100, max_runs=None)
    0
    >>> _runs_allowed(cost, 'e2e', frozenset({'a'}), budget_seconds=None, max_runs=None)

    The same budget admits one fewer run once the base check is reserved:

    >>> _runs_allowed(cost, 'e2e', frozenset({'a'}), budget_seconds=700,
    ...               max_runs=None, reserve=300.0)
    1
    """
    if max_runs is not None:
        return max_runs
    if budget_seconds is None:
        return None
    remaining = budget_seconds - reserve
    if remaining <= 0:
        return 0
    each = cost_model.pessimistic(tier, biggest)
    if each <= 0:
        # A model pricing this tier at nothing has told us nothing, and
        # "unlimited" is the one answer a *budget* must never produce. Admit a
        # single run — which is also what re-prices the tier for the next one.
        return 1
    return int(remaining // each)


# --------------------------------------------------------------------------
# The anytime answer
# --------------------------------------------------------------------------


def _upper_bound(universe, conflicts, weight, weight_of, feasible, stacked, limit):
    """The heaviest set no known conflict forbids, and that could actually land.

    Every conflict refutes a real set, so the complement of a hitting set is an
    upper bound on what can still pass. Without stacks the *cheapest* minimal
    hitting set gives the heaviest complement, so the first one enumerated is
    the answer.

    With stacks it is not: closure can only shrink a complement, so the shrunken
    weights no longer arrive in order and the first is not the largest. Scanning
    is therefore required, and a partial scan would not be a bound at all — so
    if the enumeration runs past ``limit`` the unclosed complement is used
    instead. That is looser (it may name a set that could never land) but it is
    still sound, which is the property that matters.
    """
    first = next(iter(minimal_hitting_sets(conflicts, weight=weight)), frozenset())
    unclosed = universe - first
    if not stacked:
        return unclosed, weight_of(unclosed)
    best_set, best = frozenset(), 0.0
    for seen, hitting in enumerate(minimal_hitting_sets(conflicts, weight=weight)):
        if seen >= limit:
            return unclosed, weight_of(unclosed)
        candidate = feasible(universe - hitting)
        if weight_of(candidate) > best or not best_set:
            best_set, best = candidate, weight_of(candidate)
    return best_set, best


def anytime_answer(
    change_ids: Sequence[ChangeId],
    conflicts: Sequence[ChangeSet],
    *,
    weight: Callable[[ChangeId], float],
    verified: Sequence[Tuple[ChangeSet, Optional[str]]],
    tiers: Sequence[Tier],
    cost_model: Optional[CostModel] = None,
    remaining_tiers: Sequence[str] = (),
    depends_on: Optional[Mapping[ChangeId, ChangeId]] = None,
    spent: Optional[Mapping[str, float]] = None,
    pending_limit: int = 5,
    bound_search_limit: int = 64,
) -> AnytimeAnswer:
    """The best validated set so far, plus a sound bound on what is being missed.

    Args:
        change_ids: The universe.
        conflicts: Every refuted set, from any tier or pre-oracle.
        weight: ``change id -> weight``; a set's weight is the sum of its own.
        verified: ``(set, deepest tier that ran on it)`` pairs.
        tiers: The tier chain, which is what "full depth" means.
        cost_model, remaining_tiers: Used to price ``pending``.
        depends_on: ``child -> parent`` for stacked changes. Without it the
            bound names sets that could never land — a child without its parent
            — so ``optimal`` never becomes true however much is validated, and
            ``pending`` prices candidates nobody can run.
        bound_search_limit: How many minimal hitting sets to consider when
            tightening the bound under stack closure. Closure can only shrink a
            complement, so it breaks the weight ordering the enumeration relies
            on; past this many, the loose-but-sound unclosed bound is used.
        spent: Seconds per tier, carried through for reporting.
        pending_limit: How many unconfirmed candidates to price.

    >>> tiers = [Tier('unit', lambda w: None), Tier('e2e', lambda w: None)]
    >>> answer = anytime_answer(
    ...     ['a', 'b', 'c'], [frozenset({'a', 'b'})], weight=lambda c: 1.0,
    ...     verified=[(frozenset({'a', 'c'}), 'e2e')], tiers=tiers)
    >>> answer.best_weight, answer.bound, answer.optimal
    (2.0, 2.0, True)

    Same conflicts, but the deep tier never ran. The bound is unchanged and the
    answer is explicitly *not* optimal, because a tier that did not run is not a
    tier that passed:

    >>> partial = anytime_answer(
    ...     ['a', 'b', 'c'], [frozenset({'a', 'b'})], weight=lambda c: 1.0,
    ...     verified=[(frozenset({'a', 'c'}), 'unit')], tiers=tiers)
    >>> partial.optimal, partial.full_depth, partial.best_tier
    (False, False, 'unit')
    """
    universe = frozenset(change_ids)
    parents = dict(depends_on or {})
    negative = sorted(cid for cid in universe if weight(cid) < 0)
    if negative:
        # The bound is the complement of the *cheapest* minimal hitting set, and
        # that enumeration is best-first over cumulative weight -- Dijkstra,
        # which is simply wrong with negative edges. Rather than return a bound
        # silently below the true optimum while reporting `optimal`, refuse.
        raise ValueError(
            f"Change weights must be non-negative; {', '.join(negative)} are "
            "negative. Weight is the cost of *dropping* a change, so 'drop this "
            "one first' is expressed by a weight of zero, not a negative one."
        )

    def weight_of(subset: ChangeSet) -> float:
        return sum(weight(cid) for cid in subset)

    def feasible(subset: ChangeSet) -> ChangeSet:
        """The largest part of ``subset`` that could actually land."""
        return largest_closed_subset(subset, parents) if parents else subset

    deepest = tiers[-1].name if tiers else None
    best_set: Optional[ChangeSet] = None
    best_weight = float("-inf")
    best_tier: Optional[str] = None
    for subset, tier_name in verified:
        if tier_name is None:
            continue
        candidate_weight = weight_of(subset)
        # Depth outranks weight: a set confirmed at the deepest tier is a better
        # *answer* than a heavier set confirmed only at the screen, however much
        # better the screen result looks on paper. Separating the tiers is
        # pointless if the ranking then ignores which one ran.
        rank = (tier_name == deepest, candidate_weight)
        best_rank = (best_tier == deepest, best_weight)
        if best_set is None or rank > best_rank:
            best_set = frozenset(subset)
            best_weight = candidate_weight
            best_tier = tier_name

    live = [frozenset(c) for c in conflicts if c]
    bound_set, bound = _upper_bound(
        universe, live, weight, weight_of, feasible, bool(parents), bound_search_limit
    )

    if best_set is None:
        best_weight = 0.0
    full_depth = best_tier is not None and best_tier == deepest
    # Comparable only at full depth. A screen-confirmed set's weight is not a
    # lower bound on what passes *every* tier, and subtracting it produced a
    # negative gap -- and a report claiming more than the log held -- whenever
    # the deep tier refuted everything the screen had accepted.
    gap = bound - (best_weight if full_depth else 0.0)
    optimal = full_depth and gap <= 0

    pending: List[Tuple[ChangeSet, float]] = []
    if cost_model is not None and remaining_tiers:
        confirmed = {frozenset(s) for s, t in verified if t == deepest}
        seen = set()
        for hitting_set in minimal_hitting_sets(live, weight=weight):
            candidate = feasible(universe - hitting_set)
            if not candidate or candidate in confirmed or candidate in seen:
                continue
            seen.add(candidate)
            price = sum(
                cost_model.pessimistic(tier, candidate) for tier in remaining_tiers
            )
            pending.append((candidate, round(price, 1)))
            if len(pending) >= pending_limit:
                break

    return AnytimeAnswer(
        best=best_set,
        best_weight=best_weight if best_set is not None else 0.0,
        best_tier=best_tier,
        full_depth=full_depth,
        bound=bound,
        bound_set=bound_set,
        gap=gap,
        optimal=optimal,
        pending=pending,
        spent=dict(spent or {}),
    )


# --------------------------------------------------------------------------
# The other frontier: the best plan that KEEPS a particular change
# --------------------------------------------------------------------------


#: The name an abort during ``--must-include`` is reported under
#: (``Analysis.aborted_phase``): a phase after the tiers, not a tier.
MUST_INCLUDE_PHASE = "--must-include"


def best_set_including(
    change_ids: Sequence[ChangeId],
    evaluate: Callable[[ChangeSet], Evaluation],
    *,
    must_include: Sequence[ChangeId],
    conflicts: Sequence[ChangeSet] = (),
    weight: Optional[Callable[[ChangeId], float]] = None,
    depends_on: Optional[Mapping[ChangeId, ChangeId]] = None,
    max_evaluations: Optional[int] = None,
    shrink: Callable[..., ChangeSet] = quickxplain,
    confirm: Optional[Callable[[ChangeSet], Evaluation]] = None,
) -> Tuple[Optional[ChangeSet], List[ChangeSet], int]:
    """The heaviest validated set that **contains** every change in ``must_include``.

    This is a different question from "the heaviest validated set", and on real
    data the two answers can be far apart. A change that must land — because it
    is the one the expensive tier exists for, or because someone has decided it
    ships — may conflict with several members of the unconstrained best plan; the
    best plan that keeps it is then not a superset of that plan, not a subset,
    and not reachable by adding anything to it. It is the complement of a minimal
    hitting set that *avoids* the required changes, which is what this
    enumerates.

    Args:
        change_ids: The universe.
        evaluate: The (chained, log-cached) oracle.
        must_include: Changes the answer must contain. With stacked changes the
            set is closed downward first, since keeping a change means keeping
            what it is built on.
        conflicts: Conflicts already known — the point of the exercise is to
            reuse everything the unconstrained search learned.
        weight: ``id -> weight``; candidates are proposed heaviest-first.
        depends_on: ``child -> parent`` for stacked changes.
        max_evaluations: Budget, in real (uncached) evaluations.
        shrink: Conflict-minimization strategy.
        confirm: An oracle that really runs a set (never answered from the log). Each
            minimal conflict found is run once with it before it is recorded, as
            :func:`mergeset.solve.find_maximal_good_sets` does (#92, #93); stops once
            ``max_evaluations`` is spent. ``None`` records a conflict on its first
            failure.

    Returns:
        ``(best set or None, the conflicts now known, evaluations spent)``.
        ``None`` means the required changes cannot all be kept: every way of
        resolving the known conflicts drops one of them.

    Raises:
        EvaluationAborted: an evaluation could not be performed (``ERROR``).
            That is not an answer; the exception carries the conflicts known
            so far.

    >>> from mergeset.base import Evaluation, Verdict
    >>> def oracle(subset):                      # 'h' conflicts with 'a' and 'b'
    ...     bad = {'h', 'a'} <= subset or {'h', 'b'} <= subset
    ...     return Evaluation(subset, Verdict.FAIL if bad else Verdict.PASS)
    >>> best, _, _ = best_set_including('abch', oracle, must_include=['h'])
    >>> set_key(best)
    ('c', 'h')

    Unconstrained, the answer would have been the three changes that exclude
    ``h`` — bigger, and not an answer to the question that was asked.
    """
    universe = frozenset(change_ids)
    parents = dict(depends_on or {})
    must = frozenset(must_include)
    if parents:
        must = close_down(must, parents)
    unknown = must - universe
    if unknown:
        raise ValueError(
            f"must_include names changes that are not candidates: {sorted(unknown)}"
        )
    weight = weight or (lambda _: 1.0)
    known = _minimal(list(conflicts))
    tried: set = set()
    spent = 0

    def counted(subset: ChangeSet, oracle=evaluate) -> Evaluation:
        nonlocal spent
        result = oracle(frozenset(subset))
        if not result.cached:
            spent += 1
        if result.verdict is Verdict.ERROR:
            # Not "no set keeps these" and not "not bad" inside a shrink: the
            # experiment could not be run (ADR 0017, 0036).
            raise EvaluationAborted(
                result.note or "an evaluation could not be performed", known
            )
        return result

    def accept(candidate: ChangeSet):
        """The answer once ``candidate`` is known to pass: grown within what is known."""
        # Proposals arrive in hitting-set weight order, but stack closure
        # shrinks them *after* that order is fixed, so the first passing
        # proposal need not be the heaviest -- it can be a whole change
        # short. `solve.py::_grow_within_known` exists for exactly this and
        # says so; re-implementing the loop here without it re-introduced
        # the bug it documents. Growing costs no evaluations of its own: it
        # only consults conflicts already known.
        grown = _grow_within(candidate, universe, known, parents)
        try:
            grown_passes = grown != candidate and counted(grown).verdict is Verdict.PASS
        except EvaluationAborted as stop:
            # `candidate` itself passed: do not lose it (as in solve.py).
            stop.best_so_far = candidate
            raise
        return (grown if grown_passes else candidate), known, spent

    while max_evaluations is None or spent < max_evaluations:
        candidate = None
        for hitting_set in minimal_hitting_sets(known, weight=weight):
            proposal = universe - hitting_set
            if parents:
                proposal = largest_closed_subset(proposal, parents)
            # The one constraint that makes this a different search: a
            # resolution that drops a required change is not an answer to this
            # question, however good an answer it is to the unconstrained one.
            if not (must <= proposal) or proposal in tried:
                continue
            candidate = proposal
            break
        if candidate is None:
            return None, known, spent
        tried.add(candidate)
        result = counted(candidate)
        if result.verdict is Verdict.PASS:
            return accept(candidate)
        if result.verdict is not Verdict.FAIL:
            return None, known, spent
        conflict = shrink(counted, sorted(candidate))
        if confirm is not None:
            conflict = confirm_conflict(
                conflict,
                candidate,
                run=lambda subset: counted(subset, confirm),
                shrink=shrink,
                out_of_budget=lambda: (
                    max_evaluations is not None and spent >= max_evaluations
                ),
            )
            if conflict is None:  # it did not reproduce: the candidate is good
                return accept(candidate)
        known = _minimal(known + [conflict])
        if conflict <= must:
            # The required changes conflict with each other (or with the base).
            # No set containing them all can pass; say so rather than looping.
            return None, known, spent
    return None, known, spent


# --------------------------------------------------------------------------
# The facade
# --------------------------------------------------------------------------


def analyze_tiered(
    repo: str,
    changes: Sequence[Change],
    *,
    tiers: Sequence[Tier],
    cost_model: Optional[CostModel] = None,
    confirm_budget_seconds: Optional[float] = None,
    confirm_max_runs: Optional[int] = None,
    confirm_max_sets: Optional[int] = None,
    must_include: Sequence[ChangeId] = (),
    on_event: Optional[Callable[[str, dict], None]] = None,
    **analyze_kwargs,
) -> TieredAnalysis:
    """Screen with the cheap tier, confirm the frontier with the expensive ones.

    Args:
        repo, changes: As :func:`mergeset.analyze`.
        tiers: Ordered cheapest-first. The first is the **screen** and pays for
            the whole search interior; each later one confirms what its
            predecessor left standing. One tier reproduces today's behaviour
            exactly.
        cost_model: The price list — a seam. Default:
            :class:`~mergeset.cost.MeasuredCost` seeded from each tier's
            declared ``cost``, then fitted to the durations the tier's own
            evaluation log records. Measurements from one run price the next.
        confirm_budget_seconds: Wall-clock a deep tier may spend. Admission uses
            the model's *pessimistic* estimate, because overrunning a budget is
            worse than deferring one evaluation.
        confirm_max_runs: Cap on evaluations per deep tier, narrowed ones
            (``narrow_to_failing``) included. Checked between candidates, so
            shrinking a failure can pass it by some runs. Takes
            precedence over the budget when both are given.
        confirm_max_sets: Stop a deep tier after this many confirmed maximal
            sets. ``1`` is "just tell me the single best plan, cheaply".
        must_include: Changes that must be in the answer. Answers a *different*
            question alongside the main one — "the best plan that keeps this" —
            and the two can be far apart when the required change conflicts with
            members of the unconstrained best plan. Reported as
            ``TieredAnalysis.best_including``; see :func:`best_set_including`.
        on_event: ``(event, payload)``. Adds ``tier``, ``tier_skipped`` and
            ``anytime`` on top of the events :func:`mergeset.analyze` emits, so
            a caller can display the best-so-far after every deep run.
        **analyze_kwargs: Everything else goes to :func:`mergeset.analyze`
            unchanged (``base``, ``decompose``, ``max_evaluations``, ...). Not
            ``validate`` and not ``log``: the tiers own both.

    Returns:
        A :class:`TieredAnalysis`.
    """
    tiers = list(tiers)
    if not tiers:
        raise ValueError(
            "analyze_tiered needs at least one tier. For a single validator pass "
            "tiers=[Tier('validate', my_validator)] -- or call analyze(), which "
            "is the same thing."
        )
    # `log_path` belongs in this list even though it names a path rather than a
    # log. One path cannot hold several tiers without collapsing them into the
    # one shared cache entry this design exists to prevent -- and since the
    # screen's log is passed explicitly below, `analyze` would ignore it in
    # silence. An argument that is quietly discarded is worse than one refused.
    for reserved in ("validate", "log", "log_path"):
        if reserved in analyze_kwargs:
            raise MergesetError(
                f"analyze_tiered owns `{reserved}`: each tier has its own "
                "validator and its own evaluation log, because a cheap-tier PASS "
                "is not evidence about an expensive tier and the two must not "
                "share a cache entry. Put a validator in a Tier; for the logs' "
                "location, pass `artifacts=` (the storage seam), which routes "
                f"every tier's log through one store. Do not pass {reserved}=."
            )
    names = [t.name for t in tiers]
    # Uniqueness of *keys*, not of names: the name identifies the tier's
    # evaluation log, and two names differing only in case or punctuation are
    # one log on a case-insensitive filesystem.
    keys = [tier_key(n) for n in names]
    if len(set(keys)) != len(keys):
        raise ValueError(
            f"Tier names must stay distinct once made key-safe; {names} give "
            f"{keys}. Each tier keeps its own evaluation log, so two tiers "
            "sharing a key would let a cheap PASS answer an expensive question."
        )

    # Checked before the screen, not after it: `best_set_including` refuses an
    # unknown id too, but only once the whole screen and every confirm stage
    # have been paid for -- a typo in a change id should cost nothing.
    unknown = set(must_include) - {c.id for c in changes}
    if unknown:
        raise ValueError(
            f"must_include names changes that are not candidates: "
            f"{', '.join(sorted(unknown))}. The candidates are: "
            f"{', '.join(sorted(c.id for c in changes)) or '(none)'}."
        )

    emit = on_event or (lambda name, payload: None)
    cost_model = cost_model or MeasuredCost(
        declared={t.name: t.cost for t in tiers if t.cost is not None}
    )
    artifacts = analyze_kwargs.get("artifacts")
    store = artifacts["evaluations"] if artifacts else None
    logs = {t.name: EvaluationLog(tier_lines(repo, t.name, store=store)) for t in tiers}

    narrows = bool(analyze_kwargs.get("narrow_to_failing"))
    if narrows and analyze_kwargs.get("narrowed_log") is None:
        # One log for every tier's narrowed checks, the screen's too (#81).
        analyze_kwargs["narrowed_log"] = EvaluationLog(
            tier_lines(repo, NARROWED_LOG_KEY, store=store)
        )

    # --- stage 1: screen --------------------------------------------------
    screen = tiers[0]
    emit("tier", {"name": screen.name, "role": "screen"})
    analysis = analyze(
        repo,
        changes,
        validate=screen.validate,
        log=logs[screen.name],
        on_event=on_event,
        **analyze_kwargs,
    )
    result = TieredAnalysis(
        tiers=tiers,
        analysis=analysis,
        logs=logs,
        cost_model=cost_model,
        depth_reached=screen.name,
    )
    # The screen's log was pinned by `analyze`; every deeper tier's log answers
    # questions about the same commits, so it is pinned to them too (#23).
    logs[screen.name] = analysis.log  # the pinned view `analyze` made
    # `analyze` has reported these; the confirm stages can find more (#31).
    noted_violations, noted_guesses = analysis.log.violations_by_weight()
    for tier in tiers[1:]:
        logs[tier.name] = logs[tier.name].pinned(
            base=analysis.base_sha,
            heads=analysis.head_shas,
            # A tier whose command was edited asks a new question (#32): its
            # log keeps the old rows, and stops answering with them.
            validator=recorded_fingerprint(tier.validate),
            # A deeper tier merges with the screen's resolutions, so its
            # assisted rows are about the screen's resolver (#34).
            resolver=resolver_fingerprint_of(analyze_kwargs.get("resolver")),
            trust_unpinned=analyze_kwargs.get("trust_unpinned"),
            # The same changes rewrite the oracle at every tier (ADR 0044).
            rewrites_oracle=rewritten_paths(analysis.oracle_deltas),
        )
        analysis.notes.extend(unmatched_log_notes(logs[tier.name], label=tier.name))
    # Every report reads these, so none of them covers only the screen (#29).
    analysis.tier_logs = logs
    ingested: Dict[str, int] = {}

    # Every tier's log, not just the screen's. Budget admission for a deep tier
    # happens before that tier has run anything in *this* process, so pricing it
    # from `declared` while a log full of real timings sat on disk is how a
    # 600 s budget admitted 3000 s of work. The docstring promised "measurements
    # from one run price the next"; this is what makes that true.
    def sync_every_tier() -> None:
        # Every tier, not only the one just searched: a confirm stage runs the
        # cheaper tiers too, on sets they had only inferred (#31).
        for tier in tiers:
            result.spent[tier.name] = _sync_costs(
                cost_model, logs[tier.name], tier.name, ingested
            )
            # Evaluations are counted from the tier's log, not from the search
            # state: a search resumed against a complete log runs nothing and
            # would report zero spend for work that really happened (#16).
            result.runs[tier.name] = len(logs[tier.name])

    sync_every_tier()

    change_ids = [c.id for c in changes]
    universe = frozenset(change_ids)

    def weight_of_id(cid: ChangeId) -> float:
        return analysis.weights.get(cid, 1.0)

    conflicts = _seed_conflicts(analysis)

    def refresh_answer() -> AnytimeAnswer:
        reached = names[: names.index(result.depth_reached) + 1]
        remaining = [n for n in names if n not in reached]
        answer = anytime_answer(
            change_ids,
            conflicts,
            weight=weight_of_id,
            verified=[
                (
                    s,
                    result.credited_tier(
                        s, entered=analysis.aborted_tier or result.depth_reached
                    ),
                )
                for s in analysis.maximal_sets
            ],
            tiers=tiers,
            cost_model=cost_model,
            remaining_tiers=remaining,
            depends_on=analysis.stacks,
            spent=result.spent,
        )
        result.answer = answer
        emit("anytime", {"summary": answer.summary(), "gap": answer.gap})
        return answer

    refresh_answer()

    # --- stages 2..n: confirm the frontier, one tier deeper each time -----
    # How a set is merged is not a tier's business: every tier merges the same
    # way the screen did, or a deep tier re-installs in a fresh worktree each
    # run and cannot merge what the resolver merged for the screen.
    merging = {
        k: analyze_kwargs[k]
        for k in ("resolver", "reuse_worktree", "worktree_root")
        if analyze_kwargs.get(k) is not None
    }
    # ... but only the screen *resolves*. A deeper tier reuses the resolution
    # the screen recorded for the set (#30): asking the resolver again would
    # multiply its paid calls by the number of tiers, and could hand the deep
    # tier a different resolved tree than the one the screen passed. The chain
    # reaches a deep tier only after the screen recorded an exact PASS (#31),
    # so that row is there to read. Every tier's log is pinned to the screen's
    # resolver (#34), so the resolution read is always one it made.
    tree_options = {k: v for k, v in merging.items() if k != "resolver"}

    def screen_resolution(subset: ChangeSet) -> Optional[MergeOutcome]:
        row = logs[screen.name].exact(frozenset(subset))
        return row.merge if row is not None else None

    deep_merging = {**tree_options, "resolution": screen_resolution}
    if "resolver" in merging:
        merging["answers"] = analysis.resolver_answers
    # (log, oracle) per tier entered so far; `_confirming_chain` caches each
    # oracle by its own log and chains them.
    #: Per tier, the sets this run really evaluated (what ``confirm`` may rerun).
    ran: Dict[str, Set[ChangeSet]] = {t.name: set() for t in tiers}
    # A failure at any tier is shrunk with that tier's failing tests alone
    # (#81). Its sets have mostly not been through the screen, so with a resolver a
    # narrowed check can ask it, and shares its answers with the screen.
    narrowings: Dict[str, Callable] = {}
    if narrows:
        has_on_base = files_on_base(repo, analysis.base_sha)
        for tier in tiers:
            narrowings[tier.name] = narrowing(
                analysis,
                tier.validate,
                log=analysis.narrowed_log,
                checker=f"tier `{tier.name}`",
                oracle=lambda narrowed, tier=tier: oracle_resolving_as(
                    partial(
                        _tier_oracle,
                        repo,
                        analysis,
                        replace(tier, validate=narrowed),
                        emit,
                        guard=False,
                        **tree_options,
                    ),
                    resolver=merging.get("resolver"),
                    answers=analysis.resolver_answers,
                    recorded=logs[screen.name].exact,
                ),
                pins=dict(
                    base=analysis.base_sha,
                    heads=analysis.head_shas,
                    resolver=resolver_fingerprint_of(merging.get("resolver")),
                    trust_unpinned=analyze_kwargs.get("trust_unpinned"),
                    rewrites_oracle=rewritten_paths(analysis.oracle_deltas),
                ),
                on_base=has_on_base,
            )
    evaluators = [
        (
            logs[screen.name],
            _recording(
                ran[screen.name],
                _tier_oracle(repo, analysis, screen, emit, **merging),
            ),
        )
    ]
    for tier in tiers[1:]:
        if (aborted := _aborted(analysis)) is not None:
            # An ERROR means the experiment cannot be run (ADR 0036): asking
            # again, a tier deeper or for `must_include`, spends the same
            # failing call (a resolver's timeout, minutes each) once more.
            _skip(result, analysis, tier, f"an earlier search aborted: {aborted}", emit)
            break
        if not tier.is_available():
            _skip(
                result,
                analysis,
                tier,
                "the infrastructure it needs is not available",
                emit,
            )
            break
        check_base = analyze_kwargs.get("check_base", True)
        allowance = _runs_allowed(
            cost_model,
            tier.name,
            universe,
            budget_seconds=confirm_budget_seconds,
            max_runs=confirm_max_runs,
            reserve=(
                cost_model.pessimistic(tier.name, frozenset()) if check_base else 0.0
            ),
        )
        if allowance is not None and allowance < 1:
            price = round(cost_model.pessimistic(tier.name, universe), 1)
            _skip(
                result,
                analysis,
                tier,
                f"the budget does not admit even one run (estimated {price}s each)",
                emit,
            )
            break
        evaluators.append(
            (
                logs[tier.name],
                _recording(
                    ran[tier.name],
                    _tier_oracle(repo, analysis, tier, emit, **deep_merging),
                ),
            )
        )
        # ADR-0018 applies to every tier, not only the first. `analyze` checks
        # the base for the screen; without the same check here, a deep tier that
        # is red on the base alone makes every frontier set fail, and the run
        # reports "nothing passes <tier>" as a *finding* rather than as the
        # misconfiguration it is. That is worst exactly where it is hardest to
        # notice: a tier expensive enough to need this design is a tier nobody
        # can cheaply re-run by hand to cross-check.
        if check_base:
            baseline = _confirming_chain(evaluators)(frozenset())
            if baseline.verdict is not Verdict.PASS:
                # Skipped, not raised -- the one place this departs from
                # ADR-0018. By now the screen search is banked, often many
                # minutes of it, and discarding a true answer in order to report
                # a misconfiguration is the worse trade. The depth label already
                # says this tier confirmed nothing.
                evaluators.pop()
                _skip(
                    result,
                    analysis,
                    tier,
                    f"{_BASE_FAILS}, so every result from it "
                    f"would be meaningless ({_why(baseline)}). Fix the tier's "
                    "command or its environment, then re-run",
                    emit,
                )
                break
        emit("tier", {"name": tier.name, "role": "confirm", "max_runs": allowance})
        chain = _confirming_chain(evaluators)
        exact_chain = _confirming_chain(evaluators, exact_deepest=True)
        # Sets this tier must run for real: maximal sets it had only inferred.
        run_exactly: Set[ChangeSet] = set()

        def evaluate(subset: ChangeSet) -> Evaluation:
            return (exact_chain if subset in run_exactly else chain)(subset)

        # Each minimal conflict this tier finds is run once more for real, as
        # `analyze` does for the screen (#76, #92): a false conflict costs most
        # here, where a run is dear.
        confirm = (
            _confirming_run(evaluators, ran)
            if analyze_kwargs.get("confirm_conflicts", True)
            else None
        )
        tier_started = time.monotonic()
        spent_here = 0
        maximal_so_far: List[ChangeSet] = []
        while True:
            state = find_maximal_good_sets(
                change_ids,
                evaluate,
                known_conflicts=conflicts,
                depends_on=analysis.stacks,
                weight=weight_of_id,
                max_evaluations=(
                    None if allowance is None else max(allowance - spent_here, 0)
                ),
                max_seconds=(
                    None
                    if confirm_budget_seconds is None
                    else max(
                        confirm_budget_seconds - (time.monotonic() - tier_started), 0
                    )
                ),
                max_sets=confirm_max_sets,
                confirm=confirm,
                split=as_split(
                    analyze_kwargs.get("split_failures"),
                    whole=logs[tier.name].rewrites_oracle,
                ),
                split_after=SPLIT_AFTER,
                narrow=(
                    _narrow_at_its_tier(
                        [(t, narrowings[t.name]) for t in tiers[: len(evaluators)]],
                        analysis,
                        # A budget in seconds became a number of full runs, and a
                        # narrowed one costs a fraction: the clock bounds those.
                        counted=confirm_max_runs is not None
                        or confirm_budget_seconds is None,
                    )
                    if narrowings
                    else None
                ),
                on_event=on_event,
            )
            analysis.searches.append(state)
            conflicts = conflicts + list(state.conflicts)
            analysis.conflicts = _minimal(analysis.conflicts + state.conflicts)
            sync_every_tier()
            spent_here += state.evaluations
            if run_exactly and not state.exhausted and not state.error:
                # A repeat that the budget cut short knows only the sets it got
                # to. The sets of the search before it that this one has not
                # refuted still stand, as unrun inferences; dropping them would
                # replace a complete answer with a partial one.
                standing = [
                    s
                    for s in maximal_so_far
                    if not any(known <= s for known in conflicts)
                ]
                state.maximal_good_sets = _maximal_among(
                    list(state.maximal_good_sets) + standing
                )
            maximal_so_far = list(state.maximal_good_sets)
            if state.error:
                break
            # The tier vouches for the plan it is handed (#37): a maximal set
            # this tier only inferred from a bigger one it had run is run now,
            # and if it fails, the search refines around the failure.
            pending = {
                s for s in state.maximal_good_sets if logs[tier.name].exact(s) is None
            }
            if not pending or pending <= run_exactly:
                break  # nothing to run, or running it again would change nothing
            if allowance is not None and spent_here >= allowance:
                break
            if (
                confirm_budget_seconds is not None
                and time.monotonic() - tier_started >= confirm_budget_seconds
            ):
                break
            run_exactly |= pending
        if state.error:
            # An aborted tier confirmed nothing: its partial sets do not replace
            # the previous depth's answer, and the depth is not reached (#55).
            # The conflicts it did find are evidence, and are kept above.
            analysis.aborted_tier = tier.name
            _skip(result, analysis, tier, f"it aborted: {state.error}", emit)
            refresh_answer()
            break
        if state.maximal_good_sets:
            analysis.maximal_sets = state.maximal_good_sets
        result.depth_reached = tier.name
        refresh_answer()

    if must_include and _aborted(analysis) is not None:
        analysis.notes.append(
            f"--must-include was not evaluated: a search aborted ({_aborted(analysis)})."
        )
    elif must_include:
        result.must_include = frozenset(must_include)
        # The same budget, priced at the depth actually reached. Passing only
        # `confirm_max_runs` left this phase completely uncapped whenever the
        # caller had expressed its budget in seconds -- which is the documented
        # way to express one -- so a 600 s budget could spend thousands.
        deepest_reached = result.depth_reached or screen.name
        constrained_allowance = _runs_allowed(
            cost_model,
            deepest_reached,
            universe,
            budget_seconds=confirm_budget_seconds,
            max_runs=confirm_max_runs,
        )
        try:
            best, found, _ = best_set_including(
                change_ids,
                _confirming_chain(evaluators),
                must_include=must_include,
                conflicts=conflicts,
                weight=weight_of_id,
                depends_on=analysis.stacks,
                max_evaluations=constrained_allowance,
                # as each tier's search does (#92): a conflict is run once more
                confirm=(
                    _confirming_run(evaluators, ran)
                    if analyze_kwargs.get("confirm_conflicts", True)
                    else None
                ),
            )
        except EvaluationAborted as stop:
            # Reported as the abort it is (exit status, banner), not as the
            # finding "no validated set keeps ..." (#54).
            failed = SearchState()
            failed.error = stop.why
            failed.stopped_because = f"aborted: {stop.why}"
            analysis.searches.append(failed)
            analysis.aborted_phase = MUST_INCLUDE_PHASE
            emit("aborted", {"subset": [], "error": stop.why})
            conflicts = _minimal(list(conflicts) + stop.conflicts)
            analysis.conflicts = _minimal(list(analysis.conflicts) + stop.conflicts)
            kept = ", ".join(sorted(result.must_include))
            if stop.best_so_far is not None:
                result.best_including = stop.best_so_far
                analysis.notes.append(
                    f"--must-include was not fully answered: {stop.why}. A "
                    f"validated set that keeps {kept} is "
                    f"{', '.join(set_key(stop.best_so_far))}, but a heavier one "
                    "may exist: the search aborted before it could look."
                )
            else:
                result.best_including = None
                analysis.notes.append(
                    f"--must-include was not answered: {stop.why}. The maximal "
                    "sets above stand; the constrained question has no answer yet."
                )
        else:
            result.best_including = best
            conflicts = _minimal(list(conflicts) + list(found))
            analysis.conflicts = _minimal(list(analysis.conflicts) + list(found))
            kept = ", ".join(sorted(result.must_include))
            if best is None:
                analysis.notes.append(
                    f"No validated set keeps {kept}: every way of resolving the "
                    "known conflicts drops at least one of them. Landing it means "
                    "fixing a conflict, not choosing a different subset."
                )
            else:
                analysis.notes.append(
                    f"Best validated set that keeps {kept}: {len(best)} of "
                    f"{len(change_ids)} changes ({', '.join(set_key(best))}). This "
                    "is a different question from the maximal set above, and a "
                    "smaller answer to it is not a worse answer."
                )
        sync_every_tier()

    sync_every_tier()  # a skipped tier's base check ran too
    note_narrowing(analysis, *narrowings.values(), logs=list(logs.values()))
    # A cheaper tier runs, on the way to a deeper one, sets it had only
    # inferred from a passing superset (`_confirming_chain`); when one fails,
    # the monotone prior broke at that tier, and the reader must hear it.
    for tier_name in names:
        violations, guessed = logs[tier_name].violations_by_weight()
        if tier_name == screen.name:
            violations = [p for p in violations if p not in noted_violations]
            if guessed == noted_guesses:
                guessed = []
            elif (
                noted_guesses
            ):  # one of them has failed again since, when it was needed
                analysis.notes.remove(note_on_guesses(noted_guesses))
        if guessed:
            analysis.notes.append(f"Tier `{tier_name}`: {note_on_guesses(guessed)}")
        for good, bad in violations:
            analysis.notes.append(
                f"MONOTONICITY VIOLATION at tier `{tier_name}`: {set_key(bad)} "
                f"failed but {set_key(good)} passed, though it contains it. "
                "Suspect a flaky test, or a change that fixes another. Results "
                "below are not fully trustworthy."
            )
    # Each tier guards the plans it passed, and only for the tests it runs; say
    # where one passes only under rewritten tests, and which way each conflict
    # points at the tier that found it (ADRs 0045, 0046).
    # The screen's own notes were about the screen's sets and log: replaced.
    analysis.notes[:] = [
        n
        for n in analysis.notes
        if not n.startswith(("ORACLE WEAKENED", "ORACLE REWRITE", "ORACLE NOT GUARDED"))
    ]
    note_oracle_rewrites(
        analysis, also=[result.best_including] if result.best_including else []
    )
    if analysis.oracle_deltas and not analysis.aborted:
        by_name = {t.name: t for t in tiers}
        for tier_name in names[1:]:
            direct_conflicts(
                analysis,
                logs[tier_name],
                by_name[tier_name].validate,
                worktree_root=analyze_kwargs.get("worktree_root"),
                reuse_worktree=analyze_kwargs.get("reuse_worktree"),
            )
    _record_what_may_be_claimed(result, analysis, names, refresh_answer())
    return result


def _confirming_chain(
    stages: Sequence[Tuple[EvaluationLog, Callable[[ChangeSet], Evaluation]]],
    *,
    exact_deepest: bool = False,
) -> Callable[[ChangeSet], Evaluation]:
    """Chain the tiers' oracles, each cached by its own log, cheapest first.

    Each log answers for its own tier, so a set the screen already decided is a
    cache hit at the screen and a real run only at the tier that has not seen
    it. Two exceptions, both about not letting inference stand in for a run
    (i2mint/mergeset#31, #37):

    - A cheaper tier never passes a set *by inference* on the way to a deeper
      one; it runs the set. The deep tier is about to spend real money on the
      set, and the claim that comes out of it -- "passed every tier up to this
      one" (``TieredAnalysis.verified_tier``, D25) -- needs an exact PASS at
      each. Inference from a passing superset is a prior, not a run: a change
      that fixes another makes ``{a, b, d}`` pass while ``{a, b}`` fails. The
      cheap run costs little by the tiers' own ordering, and a cheap FAIL saves
      the deep run outright. But not when a deeper log already refutes the set:
      then the cheap run would only re-learn what the chain knows.
    - The deepest tier infers during a search, as any search does from its own
      tier's results; ``exact_deepest=True`` makes it run a set whose PASS it
      would only infer, which is how a plan is given the exact row it needs.
    """
    *cheaper, (log, oracle) = stages

    def cheaper_stage(position: int):
        own_log, own_oracle = cheaper[position]
        deeper = [lg for lg, _ in stages[position + 1 :]]
        run = own_log.caching(own_oracle, infer_pass=False)

        def stage(subset: ChangeSet) -> Evaluation:
            known = own_log.known(subset)
            would_run = not known or (
                known.exact is None and known.verdict is Verdict.PASS
            )
            if would_run:
                for deeper_log in deeper:
                    refuted = deeper_log.known(subset)
                    if refuted and refuted.verdict is Verdict.FAIL:
                        return refuted.answer(subset)
            return run(subset)

        return stage

    chain = chained_evaluate(
        [cheaper_stage(i) for i in range(len(cheaper))]
        + [log.caching(oracle, infer_pass=not exact_deepest)]
    )

    def evaluate(subset: ChangeSet) -> Evaluation:
        before = len(log.rows)
        result = chain(subset)
        # The search spending this chain counts its budget (`max_runs` of the
        # deepest tier) in uncached results. A set refuted by a cheaper tier
        # cost the deepest tier nothing -- that run is on the cheaper tier's
        # own log and counted there -- so it must not use up a deep run.
        if not result.cached and len(log.rows) == before:
            result = replace(result, cached=True)
        return result

    return evaluate


def _narrow_at_its_tier(
    narrowings: Sequence[Tuple[Tier, Callable]],
    analysis: Analysis,
    *,
    counted: bool = True,
) -> Callable[[Evaluation, ChangeSet], Optional[Callable]]:
    """``narrow`` for a chain of tiers: a failure is narrowed by the tier it came from.

    ``narrowings`` holds ``(tier, its narrow)`` for the tiers entered, deepest last. A
    row says which validator judged it, which is how its tier is known; one that does not
    say (no fingerprint) is taken for the deepest's. A wrong guess costs a run or two,
    since a narrowed check is used only if it fails on the set and passes on the base.
    ``counted=False`` keeps the deepest tier's narrowed runs, too, out of the number of
    runs its search may spend.
    """
    by_validator = {
        fingerprint: (tier, narrow)
        for tier, narrow in narrowings
        if (fingerprint := fingerprint_of(tier.validate)) is not None
    }
    deepest = narrowings[-1][0].name

    def narrow(failed: Evaluation, subset: ChangeSet) -> Optional[Callable]:
        tier, narrow_there = by_validator.get(failed.validator, narrowings[-1])
        narrowed = narrow_there(failed, subset)
        if narrowed is None or (counted and tier.name == deepest):
            return narrowed

        def uncounted(asked: ChangeSet) -> Evaluation:
            # As in `_confirming_chain`: a cheaper tier's run uses up no deep run.
            found = narrowed(asked)
            analysis.uncounted_narrowed += not found.cached
            return replace(found, cached=True)

        return uncounted

    return narrow


def _recording(
    seen: Set[ChangeSet], oracle: Callable[[ChangeSet], Evaluation]
) -> Callable[[ChangeSet], Evaluation]:
    """``oracle`` that notes in ``seen`` every set it really evaluates."""

    def recording(subset: ChangeSet) -> Evaluation:
        seen.add(frozenset(subset))
        return oracle(subset)

    return recording


def _maximal_among(sets: Sequence[ChangeSet]) -> List[ChangeSet]:
    """The members of ``sets`` that no other member strictly contains."""
    out: List[ChangeSet] = []
    for s in sets:
        if s not in out and not any(s < other for other in sets):
            out.append(s)
    return out


def _tier_oracle(
    repo: str,
    analysis: Analysis,
    tier: Tier,
    emit: Callable[[str, dict], None],
    *,
    guard: bool = True,
    **merging,
):
    """The uncached evaluator for one tier: merge onto the base, then run the tier.

    ``merging`` is how sets are merged (``resolver`` for the screen,
    ``resolution`` for the tiers after it, ``reuse_worktree``,
    ``worktree_root``). Cached by :func:`_confirming_chain`. ``guard=False`` leaves
    out the second run that judges a set by the base's version of rewritten tests: a
    narrowed check only steers the search, so nothing would read it.
    """
    return git_oracle(
        repo,
        analysis.base_sha,
        analysis.pinned_changes,
        validate=tier.validate,
        depends_on=analysis.merged_through,
        oracle_deltas=analysis.oracle_deltas if guard else None,
        on_event=lambda event, payload: emit(event, {**payload, "tier": tier.name}),
        **merging,
    )


def _why(evaluation: Evaluation) -> str:
    """The most specific thing that can be said about why an evaluation failed.

    "exit code 1 and nothing else" is exactly the case where a bare verdict
    leaves the reader nowhere to look, so name the failing tests when the runner
    named some, and fall back to what it printed.
    """
    validation = evaluation.validation
    if validation is not None:
        if validation.failing_tests:
            return "; ".join(validation.failing_tests[:3])
        tail = (validation.stdout_tail or "").strip().splitlines()
        if tail:
            return f"exit {validation.returncode}: " + " / ".join(tail[-2:])
        return f"the command exited {validation.returncode} and printed nothing"
    if evaluation.merge is not None and not evaluation.merge.ok:
        return evaluation.merge.detail or "the merge failed"
    return evaluation.note or "no detail was reported"


def _grow_within(
    candidate: ChangeSet,
    universe: ChangeSet,
    conflicts: Sequence[ChangeSet],
    parents: Mapping[ChangeId, ChangeId],
) -> ChangeSet:
    """Add back anything no *known* conflict forbids, keeping the set closed.

    Costs no evaluations: it consults only conflicts already found. A change is
    added together with its ancestors, because a set holding a child must hold
    what the child is built on.
    """
    grown = set(candidate)
    for extra in sorted(universe - candidate):
        trial = set(grown) | {extra}
        parent = parents.get(extra)
        seen = set()
        while parent is not None and parent in universe and parent not in seen:
            seen.add(parent)
            trial.add(parent)
            parent = parents.get(parent)
        if any(conflict <= trial for conflict in conflicts):
            continue
        grown = trial
    return frozenset(grown)


def _minimal(conflicts: Sequence[ChangeSet]) -> List[ChangeSet]:
    """Keep only minimal conflicts; a superset of a conflict says nothing new."""
    unique = {frozenset(c) for c in conflicts if c}
    return sorted(
        (c for c in unique if not any(other < c for other in unique)),
        key=lambda c: (len(c), set_key(c)),
    )


def _aborted(analysis: Analysis) -> Optional[str]:
    """Why a search stopped on an ERROR, or ``None`` if none did."""
    return analysis.aborted


#: How a tier skipped for failing on the base alone is described; its earlier
#: rows are not credited either, since its environment has drifted (#36).
_BASE_FAILS = "it does not pass on the base alone"


def _skip(
    result: TieredAnalysis,
    analysis: Analysis,
    tier: Tier,
    why: str,
    emit: Callable[[str, dict], None],
) -> None:
    result.skipped[tier.name] = why
    emit("tier_skipped", {"name": tier.name, "why": why})


def _record_what_may_be_claimed(
    result: TieredAnalysis,
    analysis: Analysis,
    names: Sequence[str],
    answer: AnytimeAnswer,
) -> None:
    """Write the tier depth into the Analysis, so every report says it.

    ``unverified_sets`` is the existing mechanism for "reported but never run as
    a whole" (D25). A set confirmed only to the screen is exactly that, one
    level up, so it goes in the same field and the same reports flag it.
    """
    deepest = result.depth_reached
    # `components_combined` is `analyze`'s record of whether the per-component
    # answers were *trusted* to combine (a merge-only validator declares that
    # they may). Where it trusted them, this layer must not be stricter than the
    # untiered path for the same validator -- that would report NOT VERIFIED on
    # every merge-only run. It only ever applies to the screen: every deeper tier
    # here is searched globally, so an exact PASS genuinely exists or does not.
    trusted = (
        analysis.components_combined
        and deepest == result.tiers[0].name
        and deepest == names[-1]
    )
    # A tier that aborted ran on some sets (and refuted or confirmed them) even
    # though it is not "reached": a set is judged against the deepest tier that
    # was entered, so a set the aborted tier refuted stays NOT VERIFIED and one
    # it confirmed is not (#55, review).
    entered = analysis.aborted_tier or deepest
    # A set is unverified when no tier at least as deep as the one entered holds
    # an exact PASS for it. A deeper PASS from an earlier run counts: every tier's
    # log is pinned to the same commits and validator (#23, #32), so it answers
    # the same question this run would have asked (#36).
    depth = {name: i for i, name in enumerate(names)}

    def credited(subset: ChangeSet) -> Optional[str]:
        return result.credited_tier(subset, entered=entered)

    def confirmed_deeper_than(subset: ChangeSet, tier: str) -> bool:
        found = credited(subset)
        return found is not None and depth.get(found, -1) > depth[tier]

    def shallower_than_entered(subset: ChangeSet) -> bool:
        found = credited(subset)
        return found is None or depth.get(found, -1) < depth[entered]

    def earlier_note(sets: Sequence[ChangeSet]) -> str:
        """``[a, b] at `deep`; [c] at `mid` (not at `deep`)``."""

        def one(subset: ChangeSet) -> str:
            found = credited(subset)
            short = names[depth[found] + 1 :] if found else []
            tail = f" (not at {', '.join(f'`{n}`' for n in short)})" if short else ""
            return f"[{', '.join(sorted(subset))}] at `{found}`{tail}"

        return "; ".join(one(s) for s in sets)

    analysis.unverified_sets = [
        s
        for s in analysis.maximal_sets
        if shallower_than_entered(s)
        and not (trusted and not any(map(shallower_than_entered, analysis.parts_of(s))))
    ]
    chain = " -> ".join(names)
    if deepest == names[-1] and not analysis.unverified_sets:
        analysis.notes.append(
            f"Validation was tiered ({chain}); every set below was confirmed at "
            f"the deepest tier, `{deepest}`."
        )
    elif deepest == names[-1]:
        # The deepest tier was entered but confirmed nothing -- a budget that
        # admitted no runs, or a tier that refuted everything the screen had
        # accepted. Saying "confirmed at the deepest tier" here would contradict
        # the NOT VERIFIED list three lines below, and the prose is what a
        # reader believes.
        analysis.notes.append(
            f"Validation was tiered ({chain}) and reached `{deepest}`, but not "
            f"every set below was confirmed there. `{deepest}` refuted or did "
            "not run on the sets marked NOT VERIFIED; they hold only at the "
            "tier that did accept them."
        )
    elif analysis.aborted_tier:
        earlier = [
            s
            for s in analysis.maximal_sets
            if confirmed_deeper_than(s, analysis.aborted_tier)
        ]
        analysis.notes.append(
            f"Validation was tiered ({chain}) but `{analysis.aborted_tier}` "
            f"aborted, so only `{deepest}` is claimed. A set marked NOT VERIFIED "
            f"was not confirmed at `{analysis.aborted_tier}`; one it did confirm "
            "before aborting is not marked."
            + (
                " An earlier run against the same commits and validators confirmed "
                f"deeper: {earlier_note(earlier)}."
                if earlier
                else ""
            )
        )
    else:
        missing = ", ".join(f"`{n}`" for n in names[names.index(deepest) + 1 :])
        earlier = [
            s for s in analysis.maximal_sets if confirmed_deeper_than(s, deepest)
        ]
        if not earlier:
            analysis.notes.append(
                f"Validation was tiered ({chain}) but only reached `{deepest}`. The "
                f"sets below were NOT validated at {missing}, and a tier that did "
                f"not run is not a tier that passed."
            )
        else:
            confirmed = earlier_note(earlier)
            rest = (
                f" The others were NOT validated at {missing}, and a tier that "
                "did not run is not a tier that passed."
                if len(earlier) < len(analysis.maximal_sets)
                else ""
            )
            analysis.notes.append(
                f"Validation was tiered ({chain}) but this run only reached "
                f"`{deepest}`. An earlier run against the same commits and "
                f"validators confirmed deeper: {confirmed}.{rest}"
            )
    for tier_name, why in result.skipped.items():
        ran = "ran but" if why.startswith("it aborted") else "did not run because"
        analysis.notes.append(f"Tier `{tier_name}` {ran} {why}.")
    analysis.notes.append("Anytime status: " + answer.summary())
    if not answer.optimal and answer.pending:
        cheapest = min(price for _, price in answer.pending)
        analysis.notes.append(
            f"The gap is {round(answer.gap, 3)}. Closing it means confirming at "
            f"least one more candidate, the cheapest of which is estimated at "
            f"{cheapest}s at the remaining tiers."
        )
