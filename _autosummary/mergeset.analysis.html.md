# mergeset.analysis

The facade: one call that goes from a repository to a merge plan.

`analyze` is the “simple thing made simple” entry point. It wires together the
pieces — sources, cheap pre-oracles, file-overlap decomposition, the expensive
oracle, the log, the search — with defaults that work out of the box, and every
piece stays replaceable by one keyword argument.

The order of operations is the whole point, because it is the order of *cost*:

1. free: per-change CI status (a red singleton is a conflict of size one);
2. milliseconds: pairwise `git merge-tree` textual conflicts;
3. milliseconds: file-overlap components — independent subproblems;
4. minutes each: the real merge-and-test oracle, only on what is left.

### Module Attributes

| [`HISTORY`](#mergeset.analysis.HISTORY)             | each change's failure prior from the log's history.                               |
|----------------------------------------------------------------------|-----------------------------------------------------------------------------------|
| [`DFLT_RISK_THRESHOLD`](#mergeset.analysis.DFLT_RISK_THRESHOLD) | Failure probability from which a change is worth running alone first (#70).       |
| [`NARROWED_LOG_KEY`](#mergeset.analysis.NARROWED_LOG_KEY)    | The artifact-store key of the narrowed checks' log.                               |
| [`PROBE_LOG_KEY`](#mergeset.analysis.PROBE_LOG_KEY)       | The artifact-store key of the fail-first probes' log (`analyze(fail_first=...)`). |

### Functions

| [`analyze`](#mergeset.analysis.analyze)(repo, changes, \*[, base, validate, ...])   | Find the maximal sets of `changes` that merge and validate on `base`.                    |
|------------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------|
| [`at_tiers`](#mergeset.analysis.at_tiers)(names)                                     | Where, for a reader: nothing for the unnamed tier of an untiered run.                    |
| [`base_failure_of`](#mergeset.analysis.base_failure_of)(evaluate)                           | Run `evaluate` on the base alone (the empty change set).                                 |
| [`direct_conflicts`](#mergeset.analysis.direct_conflicts)(analysis, log, validate, \*)       | Give each conflict found by `log`'s validator its direction (ADR 0046).                  |
| [`files_on_base`](#mergeset.analysis.files_on_base)(repo, base_sha)                       | `(path, changed files) -> whether the base has that file`.                               |
| [`green_ci_changes`](#mergeset.analysis.green_ci_changes)(repo, changes, \*, base, ...)      | The changes whose green forge CI judged the tree this analysis would build.              |
| [`guard_unguarded`](#mergeset.analysis.guard_unguarded)(analysis, log, oracle)              | Run once more, guarded, each recommended set whose PASS carries no guard to rely on.     |
| [`narrowing`](#mergeset.analysis.narrowing)(analysis, validate, \*, log, ...[, ...])  | `(failed evaluation, set) -> a cached oracle running only the failing check`, or `None`. |
| [`note_narrowing`](#mergeset.analysis.note_narrowing)(analysis, \*narrowings, logs)        | Say how many runs checked only the failing tests, replacing what was said before.        |
| [`note_on_guesses`](#mergeset.analysis.note_on_guesses)(pairs)                              | What to say of the guessed pairs of `EvaluationLog.violations_by_weight()`.              |
| [`note_oracle_rewrites`](#mergeset.analysis.note_oracle_rewrites)(analysis, \*[, also])          | Say where a recommended set passes only under tests its changes rewrote.                 |
| [`unmatched_log_notes`](#mergeset.analysis.unmatched_log_notes)(log, \*[, label])               | Say how many rows a pinned log is keeping but not using, and why.                        |
| [`unreadable_log_notes`](#mergeset.analysis.unreadable_log_notes)(log, \*[, label])              | Say how many lines of a log were skipped, when there are any.                            |

### Classes

| [`Analysis`](#mergeset.analysis.Analysis)(repo, base, base_sha, changes[, ...])   | Everything a run learned.                                                       |
|---------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------|
| [`Weakening`](#mergeset.analysis.Weakening)(changes, paths, judged_alone, tiers)   | Rewritten tests whose base version fails on a set that passes with the rewrite. |

### *class* mergeset.analysis.Analysis(repo, base, base_sha, changes, head_shas=dict(), maximal_sets=list(), conflicts=list(), textual_conflicts=list(), components=list(), files_by_change=dict(), oracle_deltas=dict(), directions=list(), stacks=dict(), merged_through=dict(), weights=dict(), own_weights=dict(), singleton_conflicts=dict(), components_combined=False, aborted_tier=None, aborted_phase=None, unverified_sets=list(), log=None, tier_logs=dict(), narrowed_log=None, resolver_answers=dict(), uncounted_narrowed=0, probing=None, probe_log=None, searches=list(), notes=list(), pre_existing=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Everything a run learned. Every field is derivable from `log` + git.

#### *property* aborted *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

Why a search stopped on an `ERROR`, or `None`.

An abort is not a budget stop (ADR 0017, 0036): the run could not do
what it was asked, and what it reports is only what it had established.

#### aborted_phase *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

the tiers’
results are complete, only that phase’s answer is missing.

* **Type:**
  A phase after the tiers that aborted (`"--must-include"`)

#### aborted_tier *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

The confirm tier whose search aborted, when one did after the screen
finished (`None`: the screen itself aborted, or nothing did).

#### *property* answered *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

the one across the batches
when there was one, whatever the searches before it.

* **Type:**
  Whether the search that gives the answer finished

#### *property* by_id *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Change](mergeset.base.html.md#mergeset.base.Change)]*

Changes keyed by id.

#### components_combined *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

Whether the per-component answers were trusted to combine, or whether a
global search had to verify them. See `analyze(component_local=...)`.

#### directions *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Direction](mergeset.attribution.html.md#mergeset.attribution.Direction)]*

Conflicts whose failing test belongs to one of their changes, with
which way they point (“A’s test fails on B’s code”, ADR 0046).

#### *property* evaluations *: [int](https://docs.python.org/3/builtins/functions.html#int)*

How many expensive evaluations this analysis rests on.

In a tiered run, those of the first tier (`log`); every tier’s count
is [`evaluations_by_tier`](#mergeset.analysis.Analysis.evaluations_by_tier), which is what the reports show.

Counted from the **log**, which is the source of truth, not from the
search state, which only knows what *this process* ran. Regenerating a
report from a complete log spends nothing, and the search-state number
then reads 0 — so the better the cache worked, the more the archived
report understated the work. A real 18-candidate run that cost 9
evaluations and 344 s reported “0 expensive evaluations spent”.

Rows are counted when they decided something about this candidate set:
a recorded PASS or FAIL (an ERROR established nothing) over a subset of
the changes in play (so an older run’s rows for a different candidate
set in the same log are not claimed as this analysis’s work). The base
check counts — it is an evaluation, and on a real project it is one of
the slowest.

#### *property* evaluations_by_tier *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [int](https://docs.python.org/3/builtins/functions.html#int)]*

[`evaluations`](#mergeset.analysis.Analysis.evaluations), per tier, cheapest first; empty when untiered.

#### *property* evaluations_this_run *: [int](https://docs.python.org/3/builtins/functions.html#int)*

How many expensive evaluations *this process* spent.

The number a progress display wants — 0 on a re-run is correct here and
misleading in a report. See [`evaluations`](#mergeset.analysis.Analysis.evaluations).

#### *property* exhausted *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff every component’s search finished rather than hit a budget.

#### head_shas *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

Full head sha of each change, resolved once at the start. Everything that
merges uses these, never the refs, so what is recorded is what was merged.

#### logs_deepest_first()

Every tier’s log by name, or the one log under `""` when not tiered.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`EvaluationLog`](mergeset.log.html.md#mergeset.log.EvaluationLog)]

#### merge_plan()

One entry per maximal set: what to merge, in what order, what it drops.

This is the deliverable — “merge these, in this order, and you lose these”.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

#### merged_through *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

The `stacks` edges whose child head really contains the parent’s head,
so merging the child brings the parent along. Only these let the oracle
merge a tip alone; any other parent is merged explicitly, or the row
would name a parent head that was never in the tree (#23).

#### *property* narrowed_evaluations *: [int](https://docs.python.org/3/builtins/functions.html#int)*

Evaluations this run that ran only a narrowed check (the failing tests).

Not part of [`evaluations`](#mergeset.analysis.Analysis.evaluations), which counts full validations.

#### narrowed_log *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[EvaluationLog](mergeset.log.html.md#mergeset.log.EvaluationLog)]* *= None*

The narrowed checks’ own log, when the search narrowed failures to the
failing tests (`analyze(narrow_to_failing=True)`, i2mint/mergeset#72).
Kept apart from `log`: a narrowed PASS is no answer to the full check.
With tiers, one log for all of them, each row pinned to its own check.

#### oracle_deltas *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [OracleDelta](mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta)]*

the tests, test configuration and
fixtures it adds, edits or removes (ADR 0043). Empty when the analysis
was run with `oracle_classifier=None`.

* **Type:**
  What each change does to the oracle

#### oracle_guard_of(subset)

The one guard to show for `subset`: the deepest that failed, else the deepest.

`None` when that PASS row carries none, or nothing passed `subset` exactly.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`OracleGuard`](mergeset.base.html.md#mergeset.base.OracleGuard)]

#### oracle_guards_of(subset)

The oracle guard of each tier that passed exactly `subset`, deepest first.

Keyed by tier name (`""` when validation was not tiered); `None` where that
tier’s PASS row carries no guard. A guard speaks only for the tests its own tier
runs, so one that held at a deep tier does not answer for a cheaper one
(ADR 0045, i2mint/mergeset#145).

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`OracleGuard`](mergeset.base.html.md#mergeset.base.OracleGuard)]]

#### own_weights *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

Cost of the change on its own, before the cone is accounted for.

#### parts_of(subset)

What `subset` has in each of the components; itself when there are none.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### *property* pinned_changes *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Change](mergeset.base.html.md#mergeset.base.Change)]*

The changes with `head` replaced by the sha it resolved to.

A branch that moves mid-run must not have its new commits merged under
a row pinned to the old ones; merging the resolved shas rules that out.

#### pre_existing *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Why the base itself failed validation, when it did and the run was asked
to report that (`analyze(base_failure="report")`). `None` otherwise.
A failure here is *pre-existing*: it belongs to the base, no change is
blamed for it, and no culprit search ran (i2mint/mergeset#68).

#### probe_log *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[EvaluationLog](mergeset.log.html.md#mergeset.log.EvaluationLog)]* *= None*

their FAILs steer the search and are never the full
check’s answer, so they are kept apart from `log`.

* **Type:**
  The probes’ own log

#### probing *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[Probing](mergeset.probe.html.md#mergeset.probe.Probing)]* *= None*

What the fail-first probe did (`analyze(fail_first=...)`), when it was on.

#### resolver_answers *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)*

What the resolver did with each conflict this run, shared by every oracle so that
a conflict is paid for once (`git_oracle(answers=)`).

#### singleton_conflicts *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [List](https://docs.python.org/3/library/typing.html#typing.List)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]]*

Changes that will not even merge onto base alone -> conflicting files.

#### *property* suspected_flakes *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Failing sets that passed when run again, over every search (#76).

#### tier_logs *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [EvaluationLog](mergeset.log.html.md#mergeset.log.EvaluationLog)]*

Each tier’s log, cheapest first, when validation was tiered
([`mergeset.analyze_tiered()`](mergeset.html.md#mergeset.analyze_tiered)); `log` is then the first of them.
Empty otherwise. What reports read to show every tier’s work, not only
the screen’s (i2mint/mergeset#29).

#### uncounted_narrowed *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Narrowed runs that a deeper tier’s search did not count against its budget.

#### unguarded_tiers_of(subset)

The tiers whose PASS of `subset` should carry a guard to rely on, and does not.

Such a row was written without one (an older release, or a run with no
classifier), or its guard did not show that it ran the tests: never guarded is
not “guard held”. A guard with nothing to run is neither:
[`note_oracle_rewrites()`](#mergeset.analysis.note_oracle_rewrites) says that one. `[""]` for the one log of an
untiered run, and when nothing passed `subset` exactly.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### unverified_sets *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Sets reported without ever having been evaluated as a whole. Empty is the
normal case. See [`merge_plan()`](#mergeset.analysis.Analysis.merge_plan)’s `verified` and ADR 0025.

#### weakenings_of(subset)

What the guards of every tier that passed `subset` found, once each.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Weakening`](#mergeset.analysis.Weakening)]

#### weights *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

Cost of dropping each change *including its descendant cone*.

### mergeset.analysis.DFLT_RISK_THRESHOLD *= 0.3*

Failure probability from which a change is worth running alone first (#70).

### mergeset.analysis.HISTORY *= 'history'*

each change’s failure prior from the log’s history.

* **Type:**
  `analyze(risk=HISTORY)`

### mergeset.analysis.NARROWED_LOG_KEY *= 'narrowed-checks'*

The artifact-store key of the narrowed checks’ log. Not a valid tier name
(tiers are identifiers), so it cannot collide with one.

### mergeset.analysis.PROBE_LOG_KEY *= 'fail-first-probes'*

The artifact-store key of the fail-first probes’ log (`analyze(fail_first=...)`).

### *class* mergeset.analysis.Weakening(changes, paths, judged_alone, tiers)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Rewritten tests whose base version fails on a set that passes with the rewrite.

#### changes *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

The rewriting changes; the failure is of one of them when it names no file.

#### judged_alone *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

Whether that version is known to pass on the rewriting change’s own code.

#### paths *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

The paths whose base version was put back.

#### tiers *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

The tiers that found it, deepest first; `("",)` when not tiered.

### mergeset.analysis.analyze(repo, changes, \*, base=None, validate=None, resolver=None, log=None, log_path=None, trust_unpinned=None, artifacts=None, weight=None, pairwise_preoracle=None, decompose=True, batch_size=None, failure_rate=None, component_local=None, use_ci_status=True, trust_green_ci=False, check_base=True, base_failure='raise', narrow_to_failing=False, narrowed_log=None, shrink=<function quickxplain>, split_failures=None, risk=None, risk_threshold=0.3, fail_first=None, history=None, confirm_conflicts=True, max_evaluations=None, max_seconds=None, max_sets=None, at_once=1, worktree_root=None, reuse_worktree=None, oracle_classifier=<function default_oracle_classifier>, on_event=None)

Find the maximal sets of `changes` that merge and validate on `base`.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Path to the git repository.
  * **changes** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Change`](mergeset.base.html.md#mergeset.base.Change)]) – Candidate changes (see [`mergeset.sources`](mergeset.sources.html.md#module-mergeset.sources)).
  * **base** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – What to merge onto. Default: the merge base of every change’s own
    base, which is the only choice that is fair to all of them.
  * **validate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]]) – `worktree -> ValidationOutcome`; default is a fail-fast
    pytest run. Pass `merge_only_validation()` for a free first pass.
  * **resolver** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – Optional AI-assisted conflict resolver (results are flagged).
  * **artifacts** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)]]) – The artifact stores, as a `{kind: MutableMapping}` mall (see
    [`mergeset.storage.artifact_mall()`](mergeset.storage.html.md#mergeset.storage.artifact_mall)). This is the storage seam:
    pass a mall over S3 and the evaluation log goes to S3 with no other
    change. Default: local files under `~/.local/share/mergeset/`.
  * **log_path** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The evaluation log — the single source of truth. Defaults
    to `<artifact root>/evaluations/<repo-slug>.jsonl` (see
    [`mergeset.storage`](mergeset.storage.html.md#module-mergeset.storage)), *outside* the analysed repository. Reusing
    an existing one makes a re-run nearly free. Only rows evaluated
    against the same base and heads, by the same validator, are reused
    (see ADR 0028 and [`mergeset.validation.fingerprint_of()`](mergeset.validation.html.md#mergeset.validation.fingerprint_of)).
  * **trust_unpinned** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]) – Reuse log rows written before rows recorded their
    commits or their validator (an old log). Default: the log’s own
    setting, which is off. Only when neither the heads nor the
    validator have changed since those rows were written.
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Change`](mergeset.base.html.md#mergeset.base.Change)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `Change -> cost of dropping it`; default is size-based.
  * **pairwise_preoracle** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]) – Use `git merge-tree` to find textual conflicts for
    free before spending any evaluation, and exclude them. `None` (the
    default) means on, unless a `resolver` is given: those conflicts
    are what it is for, so each is offered to it once, up front, and
    only the ones it declines are excluded (ADRs 0034, 0042). Pass
    `True` to exclude them all even then, `False` to skip the
    pre-oracle.
  * **decompose** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Use file-overlap components to find conflicts cheaply. The
    components are always searched first, because a conflict found
    inside a small component is a conflict found for a fraction of the
    price; whether their answers are then *trusted* to combine is
    `component_local`.
  * **component_local** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]) – Assert that the validator cannot see across
    components — i.e. that two changes touching disjoint files can never
    fail together. True for a merge-only or per-file validator; **false
    for any whole-repo test run**, which can fail on generated
    artifacts, barrel exports, snapshots, type checks or project-wide
    lint that no changed-file overlap predicts. When false (the
    default), the combined result is verified by a global search seeded
    with every conflict the components found. `None` (the default)
    asks the validator: one may set `validate.component_local = True`
    to declare it, as [`merge_only_validation()`](mergeset.validation.html.md#mergeset.validation.merge_only_validation)
    does.
  * **check_base** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Evaluate the base commit on its own before anything else, so
    a broken base or a misconfigured validator is a refusal rather than
    15 confident failures.
  * **base_failure** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – What to do when the base fails its own check: `"raise"`
    (default) refuses with an error; `"report"` returns an analysis
    with [`Analysis.pre_existing`](#mergeset.analysis.Analysis.pre_existing) set, blames no change, runs no
    culprit search, and leaves the base row in the evaluation log
    (i2mint/mergeset#68).
  * **confirm_conflicts** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Run each minimal conflict once more, for real
    (never from the log), before recording it (i2mint/mergeset#76).
    Under monotone validation only a FAIL can be a flake, and only a
    failure that decides something (the conflict that drops a change)
    matters, so this costs one run per conflict where retrying every
    failure ([`flake_tolerant()`](mergeset.validation.html.md#mergeset.validation.flake_tolerant), kept for
    whole-run paranoia) runs every genuine failure twice. A conflict
    that does not reproduce is not recorded: it is listed in
    [`Analysis.suspected_flakes`](#mergeset.analysis.Analysis.suspected_flakes), noted, and its failing set is
    searched again. `False` records a conflict on its first failure.
  * **narrow_to_failing** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Once a set fails, shrink it to a conflict with
    only the check that reproduces that failure (the failing tests;
    the stages up to the failing one), when the validator can narrow
    itself ([`narrowed_validation()`](mergeset.validation.html.md#mergeset.validation.narrowed_validation)). Each
    narrowed check is first run on the base (a test that fails alone
    is no culprit test); the conflict it finds is confirmed with the
    full validator before it is recorded, and the recommended sets are
    always full validations. Narrowed verdicts go to their own log
    ([`Analysis.narrowed_log`](#mergeset.analysis.Analysis.narrowed_log)). A narrowed run that fails with
    *other* tests is a failure, never a pass, and is noted
    (i2mint/mergeset#72).
  * **narrowed_log** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`EvaluationLog`](mergeset.log.html.md#mergeset.log.EvaluationLog)]) – Where narrowed verdicts are kept. Default: beside the
    evaluation log, or in memory when `log` is given.
  * **batch_size** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`int`](https://docs.python.org/3/builtins/functions.html#int), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Search at most this many changes together, then validate
    the batches’ answers as a whole (i2mint/mergeset#73). `None`
    (default) does not split. `'auto'` takes about
    `1/sqrt(failure_rate)`, one at a time past the break-even, and leaves a
    component whole below 5% or while at most one of its changes is expected to
    fail ([`mergeset.batching.batch_size_for()`](mergeset.batching.html.md#mergeset.batching.batch_size_for)). Components are searched apart
    either way, unless `decompose=False`. A stack is never cut.
  * **failure_rate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – How often one change breaks the integration, for
    `batch_size='auto'`. Default: what the log has measured
    for this validator ([`mergeset.stats.log_statistics()`](mergeset.stats.html.md#mergeset.stats.log_statistics)); under
    `mergeset.batching.MIN_CHANGES_MEASURED` changes, no split.
    When split, `max_evaluations` and `max_seconds` are shared by
    the batches and the final check.
  * **shrink** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]) – `(evaluate, candidates) -> a minimal conflict`: how a
    failing set is narrowed, or the name of one in
    `mergeset.solve.SHRINKS`. Default
    [`quickxplain()`](mergeset.solve.html.md#mergeset.solve.quickxplain); `'halve'`
    ([`halve_first()`](mergeset.solve.html.md#mergeset.solve.halve_first)) bisects the failing set as a
    merge queue does, and leaves QuickXplain only the failures that need
    both halves (i2mint/mergeset#74). With a `risk`, any shrink splits
    the riskiest changes into the first half
    ([`ordered()`](mergeset.solve.html.md#mergeset.solve.ordered)). With tiers, it is the screen’s.
  * **split_failures** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), `Split`]]) – Once two changes were found failing on their own, look for the
    others all at once, by group testing the next failing set
    ([`split_culprits()`](mergeset.solve.html.md#mergeset.solve.split_culprits)), instead of one conflict at a
    time (i2mint/mergeset#127). About 20% fewer runs when 30 changes are
    searched together and a fifth are broken; no gain when they are searched
    in small groups (`decompose`, `batch_size`) or few are broken. What it
    saves is failing runs, so the default (`None`) is on, but off when
    `fail_first` makes those cheap. Not split: a failure with a clue to
    follow (`narrow_to_failing`, or, except in a deeper tier, output that
    names suspects), and a set with a change that rewrites tests. Splitting
    runs more changes without the others, so one that passes only beside a
    change it needs is reported as failing alone more often than one at a
    time: stack such changes, or give `False`. A callable replaces
    `split_culprits` and is called like it (with `risk=` too, when there
    is a `risk`). With tiers, it is every tier’s. With `at_once`, on is
    [`two_round_split()`](mergeset.solve.html.md#mergeset.solve.two_round_split): each of its two rounds runs as
    batches of `at_once` sets, for fewer waits and more runs (so under
    `max_evaluations` it may resolve less); give `split_culprits` to
    split one set at a time.
  * **risk** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Change`](mergeset.base.html.md#mergeset.base.Change)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `change -> probability that it breaks the integration` (not
    `weight`, which is the cost of dropping it). Changes at or above
    `risk_threshold` are run alone before the search, riskiest first,
    so a bad one is excluded at the price of one run instead of a
    culprit search (i2mint/mergeset#75). Pays when risks differ a lot.
    One that fails alone is excluded, even if it would pass beside a
    change it needs: leave such changes out of `risk`, or stack them.
    `'history'`: the failure prior the log’s history gives each
    change ([`mergeset.history.FailureHistory.change_risk()`](mergeset.history.html.md#mergeset.history.FailureHistory.change_risk)).
    Default: no change is singled out.
  * **fail_first** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`FailFirst`](mergeset.history.html.md#mergeset.history.FailFirst)]) – Before each set’s full validation, run the tests and files
    the failure history predicts for it, through the validator’s
    `rerun` ([`mergeset.probe`](mergeset.probe.html.md#module-mergeset.probe)): a set that fails them fails in
    the time of those tests, not of the whole validation; a set that
    passes them is validated in full. `True` for the defaults, or a
    [`FailFirst`](mergeset.history.html.md#mergeset.history.FailFirst) to tune them. Needs a
    validator that can rerun some of its checks (pytest, a command with
    a `narrow` template, a staged validator with a `narrow` stage);
    otherwise a note says so and nothing changes. A probe only steers
    the search: its FAILs are kept in their own log (never the full
    check’s), and every conflict is confirmed by the full check, or
    named in a `NOT CONFIRMED` note when the budget ran out first. A set
    caught by a probe counts as one evaluation against
    `max_evaluations` (probe runs are reported apart, in
    [`Analysis.probing`](#mergeset.analysis.Analysis.probing)); `max_seconds` sees every run. Off,
    with a note, when a `resolver` is in use.
  * **history** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`FailureHistory`](mergeset.history.html.md#mergeset.history.FailureHistory)]) – The [`FailureHistory`](mergeset.history.html.md#mergeset.history.FailureHistory) that
    `fail_first` and `risk='history'` read. Default: every row of
    the log, whatever base, heads or validator it was about.
  * **use_ci_status** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Treat a change whose own CI is red as a size-1 conflict.
  * **trust_green_ci** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`Collection`](https://docs.python.org/3/library/typing.html#typing.Collection)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – Also take a change’s green CI as a PASS of that change
    alone, so the search never pays to run it
    (i2mint/mergeset#78). Off by default: turn it on only when the
    forge’s CI checks everything `validate` checks. Pass the names of
    the checks that must have succeeded, so that a green run of some
    other check (a labeler, a preview) is not taken for the tests.
    Even then the verdict is taken only when it is about the very tree
    this run would build (see [`green_ci_changes()`](#mergeset.analysis.green_ci_changes)), is never
    written to the log, yields to any row the log holds, and a set
    recommended on it alone is run once for real.
  * **max_evaluations** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets; partial results are
    always returned. Narrowed runs count against them.
  * **max_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Budgets; partial results are
    always returned. Narrowed runs count against them.
  * **max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets; partial results are
    always returned. Narrowed runs count against them.
  * **at_once** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many sets may be validated at the same time, each in a
    worktree of its own. While a failure is shrunk to a conflict, the sets
    that may be needed next are run together: fewer waits, more runs, the
    same conflict (a budget may end on runs that were not needed). It helps
    most with `decompose=False`. The search for the other changes that fail
    on their own (`split_failures`) runs its rounds together too;
    everything else still runs one at a time. Default 1, since only you know
    that two runs of `validate` do not disturb each other (a port, a
    database, the machine’s memory). `validate` and `on_event` are then
    called from several threads, and an interrupt waits for a `validate` that starts its
    programs other than through [`mergeset.validation.run_tree()`](mergeset.validation.html.md#mergeset.validation.run_tree). One at a
    time in any case, with a note, with `reuse_worktree`, a `resolver` or
    `fail_first`.
  * **reuse_worktree** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Reuse one worktree for every evaluation instead of a
    fresh one, so an expensive setup step (`npm install`, a build
    cache) is paid once rather than per evaluation. Pair it with
    [`mergeset.validation.staged_validation()`](mergeset.validation.html.md#mergeset.validation.staged_validation).
  * **oracle_classifier** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – `path -> 'test' | 'config' | 'fixture' | None`:
    which files are the oracle. Each change’s diff is classified into
    the tests it adds, edits and removes ([`Analysis.oracle_deltas`](#mergeset.analysis.Analysis.oracle_deltas)),
    and that delta is used three ways: no PASS is inferred for a
    subset that leaves out a change which edits or removes tests; a
    passing set holding such a change is also run with the base’s
    version of them (`Evaluation.oracle_guard`); a conflict whose
    failing test one change brought is reported with its direction
    ([`Analysis.directions`](#mergeset.analysis.Analysis.directions)). See ADRs 0043-0046. Default: the
    common runners’ discovery rules
    ([`mergeset.oracle_delta.default_oracle_classifier()`](mergeset.oracle_delta.html.md#mergeset.oracle_delta.default_oracle_classifier)). `None`
    turns all of it off: one oracle for every set, as before.
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event, payload)` progress callback.
* **Return type:**
  [`Analysis`](#mergeset.analysis.Analysis)
* **Returns:**
  An [`Analysis`](#mergeset.analysis.Analysis).

### mergeset.analysis.at_tiers(names)

Where, for a reader: nothing for the unnamed tier of an untiered run.

```pycon
>>> at_tiers([""]), at_tiers(["deep", "unit"])
('', ' at tier `deep`, `unit`')
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.analysis.base_failure_of(evaluate)

Run `evaluate` on the base alone (the empty change set).

Returns `None` when the base passes, otherwise the most specific detail
of why it does not: that failure is *pre-existing*, the base’s, never a
change’s. The row lands in the evaluation log like any other. This is the
base check [`analyze()`](#mergeset.analysis.analyze) makes, callable on its own (i2mint/mergeset#68).

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.analysis.direct_conflicts(analysis, log, validate, `*`, worktree_root=None, reuse_worktree=None)

Give each conflict found by `log`’s validator its direction (ADR 0046).

A conflict whose failing tests belong to one change’s oracle delta reads
“A’s test fails on B’s code”. A’s version of those tests is then run on
base+B and, if it fails there, on the base, so the report can say whether
B breaks it, or the test needs A’s own code. At most two checks
per directed conflict, narrowed where the validator can, each followed by a full run
when the narrowed one does not show what it ran; the base run is shared by conflicts with the same
owner and tests. Appended to [`Analysis.directions`](#mergeset.analysis.Analysis.directions) and returned.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Direction`](mergeset.attribution.html.md#mergeset.attribution.Direction)]

### mergeset.analysis.files_on_base(repo, base_sha)

`(path, changed files) -> whether the base has that file`.

`path` as a runner prints it, which may be from a package’s directory. The file a
change names in full is that very file; else any file of the base that ends so counts.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`bool`](https://docs.python.org/3/builtins/functions.html#bool)]

### mergeset.analysis.green_ci_changes(repo, changes, `*`, base, base_sha, head_shas, skip=frozenset({}), required=())

The changes whose green forge CI judged the tree this analysis would build.

All of these must hold: `meta['ci_green']`, with every check named in
`required` among `meta['ci_succeeded']`; the CI ran on the head being
merged (`meta['head_sha']`) for this base branch (ADR 0016) and this base
commit (`meta['base_sha']`, which a local ref that was not fetched does
not match); and the head already contains `base_sha`, so merging it alone
gives exactly the head’s tree. `skip` leaves out changes that need a run
of their own anyway (stacked ones, and those that rewrite tests, ADR 0045).

* **Return type:**
  [`FrozenSet`](https://docs.python.org/3/library/typing.html#typing.FrozenSet)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.analysis.guard_unguarded(analysis, log, oracle)

Run once more, guarded, each recommended set whose PASS carries no guard to rely on.

A row written without the guard (an older release, a run with
`oracle_classifier=None`) still matches the pins, so the cache answers
with it and the guard never runs. Re-running the set through the
uncached `oracle` records a guarded row, which answers from then on.
So does a row whose guard held without showing that it ran the restored tests
(`OracleGuard.shown`), as every row did before that was asked.
One run per such plan, once. Returns the sets re-run.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.analysis.narrowing(analysis, validate, `*`, log, oracle, pins, checker='the validator', on_base=None)

`(failed evaluation, set) -> a cached oracle running only the failing check`, or `None`.

One cached oracle per distinct narrowed check, answered from its own
pinned view of `log`; `checker` names the validator in notes; `on_base` says whether
the base has a file ([`files_on_base()`](#mergeset.analysis.files_on_base)). The search decides whether
to use it (it must fail on the set and pass on the base, both counted
against the budget) and confirms what it finds with the full check; see
[`mergeset.solve.find_maximal_good_sets()`](mergeset.solve.html.md#mergeset.solve.find_maximal_good_sets).

A narrowed check with no fingerprint is never used: its verdicts could not
be told apart from another narrowed check’s in the log.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)]]

### mergeset.analysis.note_narrowing(analysis, \*narrowings, logs)

Say how many runs checked only the failing tests, replacing what was said before.

`narrowings`: what [`narrowing()`](#mergeset.analysis.narrowing) made, for the failures it left uncounted.
`logs`: of the full checks, which say what conflicts they confirmed.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.analysis.note_on_guesses(pairs)

What to say of the guessed pairs of `EvaluationLog.violations_by_weight()`.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.analysis.note_oracle_rewrites(analysis, `*`, also=())

Say where a recommended set passes only under tests its changes rewrote.

Two notes, both about the maximal sets, at every tier: a set whose oracle guard
failed (ADR 0045), and a set that passes while a subset of it failed and the
difference rewrites tests (ADR 0044), which the closure no longer calls a
monotonicity violation. `also` are sets recommended beside the maximal ones;
they have no plan to carry a flag, so an unchecked one is said here too.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.analysis.unmatched_log_notes(log, `*`, label='')

Say how many rows a pinned log is keeping but not using, and why.

Rows about other commits are never dropped, and never silently ignored
either: a re-run that is suddenly slow should say it is because heads moved.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.analysis.unreadable_log_notes(log, `*`, label='')

Say how many lines of a log were skipped, when there are any.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]
