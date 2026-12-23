# mergeset.oracle

The oracle: turn a change set into a verdict by merging, then validating.

This is the expensive seam of the whole package, and it is assembled from two
injected pieces — a *merge function* and a *validation function* — so that every
part of it can be replaced without touching the search.

The default merge is a plain sequential `git merge` in a throwaway worktree:
any textual conflict is a failure, and the conflicting files are recorded. An
**AI-assisted** mode is available (and is intended as the default when running
inside a Claude Code subagent): on a textual conflict a resolver may attempt a
fix under a strict policy — mechanical conflicts only, never a semantic guess —
and the result is *flagged* as “mergeable with assisted resolution” with the
resolution diff saved. It is never silently reported as a clean merge.

### Module Attributes

| [`RESOLVED_REF_PREFIX`](#mergeset.oracle.RESOLVED_REF_PREFIX)       | Where a resolved merge commit is kept reachable (`<prefix><sha>`), so a log that outlives `git gc`'s grace period can still be confirmed.   |
|----------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------|
| [`Resolver`](#mergeset.oracle.Resolver)                  | `(worktree, conflicting_files) -> (resolved?, diff)`.                                                                                       |
| [`RESOLVER_FINGERPRINT_ATTR`](#mergeset.oracle.RESOLVER_FINGERPRINT_ATTR) | The attribute a resolver carries to say how it resolves (i2mint/mergeset#34).                                                               |

### Functions

| [`claude_code_resolver`](#mergeset.oracle.claude_code_resolver)(\*[, timeout, command])   | Resolve conflicts with a Claude Code subagent, under a strict policy.   |
|-------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------|
| [`git_oracle`](#mergeset.oracle.git_oracle)(repo, base, changes, \*[, ...])     | Build the evaluator: merge the set onto `base`, then validate the tree. |
| [`merge_order`](#mergeset.oracle.merge_order)(subset, changes)                   | A deterministic merge order for a change set.                           |
| [`oracle_resolving_as`](#mergeset.oracle.oracle_resolving_as)(oracle, \*, resolver, ...) | An oracle that merges each set as another one did, or would.            |
| [`resolver_fingerprint_of`](#mergeset.oracle.resolver_fingerprint_of)(resolver)              | How `resolver` resolves conflicts, as the string a log row records.     |

### mergeset.oracle.RESOLVED_REF_PREFIX *= 'refs/mergeset/resolved/'*

Where a resolved merge commit is kept reachable (`<prefix><sha>`), so a
log that outlives `git gc`’s grace period can still be confirmed.

### mergeset.oracle.RESOLVER_FINGERPRINT_ATTR *= 'resolver_fingerprint'*

The attribute a resolver carries to say how it resolves (i2mint/mergeset#34).

### mergeset.oracle.Resolver

`(worktree, conflicting_files) -> (resolved?, diff)`.

* **Type:**
  A resolver

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], `Tuple`[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.oracle.claude_code_resolver(`*`, timeout=300.0, command='claude')

Resolve conflicts with a Claude Code subagent, under a strict policy.

The policy is in the prompt and is deliberately narrow: mechanical conflicts
only (import blocks, changelog entries, adjacent independent edits, lockfile
regeneration), and an explicit refusal whenever the resolution requires
guessing intent. Anything it does resolve is flagged and its diff kept.

`command` is the program’s name or path. It is run as `command -p` in the worktree
and reads the prompt on its standard input, not as an argument: on Windows npm installs
`claude` as a `.cmd` file, and `cmd.exe` would cut it at its first line break.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.oracle.git_oracle(repo, base, changes, `*`, validate=None, resolver=None, resolution=None, answers=None, depends_on=None, reuse_worktree=None, worktree_root=None, keep_worktrees=False, oracle_deltas=None, on_event=None)

Build the evaluator: merge the set onto `base`, then validate the tree.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Path to the git repository (worktrees are created off it).
  * **base** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The commit everything is merged onto.
  * **changes** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Change`](mergeset.base.html.md#mergeset.base.Change)]) – The changes in play; only their ids are passed around later.
  * **validate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]]) – `worktree -> ValidationOutcome`. Defaults to a fail-fast
    pytest run; see [`mergeset.validation`](mergeset.validation.html.md#module-mergeset.validation) for the alternatives.
  * **resolver** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – Optional AI-assisted conflict resolver. When given, a textual
    conflict is offered to it; a success is recorded with
    `merge.assisted = True`, the diff kept, and the resolved merge
    commit kept as `merge.resolved_commit`.
  * **resolution** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`MergeOutcome`](mergeset.base.html.md#mergeset.base.MergeOutcome)]]]) – `subset -> MergeOutcome` of an earlier assisted
    resolution of that set, or `None` – the alternative to
    `resolver` for a deeper tier (i2mint/mergeset#30). A conflicting
    set is then not resolved again: the recorded commit is checked out,
    once it is shown to hold the base and every head, so every tier
    validates the very tree the first one did and the resolver is paid
    once. A conflict with no usable recorded resolution is an
    `ERROR`, never a guess.
  * **answers** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]) – What `resolver` did with each conflict so far, by content.
    Give several oracles one dict and a conflict is offered to the
    resolver once for all of them, and resolved the same way in each
    (i2mint/mergeset#81). Default: this oracle’s own.
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]]) – `child -> parent` for stacked changes. Only the *tips* of
    a set are merged, because merging a tip already brings its
    ancestors; merging them explicitly is wasted work and perturbs the
    merge order for no reason.
  * **reuse_worktree** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – An existing worktree to check every candidate merge out
    into, instead of a fresh one per evaluation. This is what makes an
    expensive per-tree setup (dependency install, build cache)
    amortizable across the whole run.
  * **worktree_root** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Where throwaway worktrees go. Default: a temp dir.
  * **keep_worktrees** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Keep them for inspection (they add up fast).
  * **oracle_deltas** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`OracleDelta`](mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta)]]) – Each change’s oracle delta
    ([`mergeset.oracle_delta.git_oracle_deltas()`](mergeset.oracle_delta.html.md#mergeset.oracle_delta.git_oracle_deltas)). When given, a
    set of two or more that passes and holds a change that edits or
    removes tests is run again with the base’s version of what it
    rewrote, and the result is kept as `Evaluation.oracle_guard`
    (ADR 0045). The verdict stays the merged tree’s; the guard is a
    flag, like an assisted merge, never a silent pass.
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event, payload)` progress callback.
* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)]
* **Returns:**
  `evaluate(subset) -> Evaluation`. Wrap it in
  `EvaluationLog.caching` before handing it to the solver.

### mergeset.oracle.merge_order(subset, changes)

A deterministic merge order for a change set.

Order should not matter when merges are clean; when it does, the run is
recorded with the order that was used so the result stays reproducible.
Stacked changes are merged parent-first; otherwise smallest-first, which
surfaces the cheap conflicts early.

```pycon
>>> merge_order(frozenset({'b', 'a'}), {})
['a', 'b']
```

* **Return type:**
  [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.oracle.oracle_resolving_as(oracle, `*`, resolver, answers, recorded)

An oracle that merges each set as another one did, or would.

`oracle(**merging)` builds it ([`git_oracle()`](#mergeset.oracle.git_oracle) with everything but how
conflicts are settled); `recorded(subset)` is the other oracle’s row for that very
set, and `answers` the resolver’s answers it shares. A set the resolver has settled
before is checked on that same tree, or fails as it did; any other is offered to the
resolver, whose answer the other oracle then finds in `answers`.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)]

### mergeset.oracle.resolver_fingerprint_of(resolver)

How `resolver` resolves conflicts, as the string a log row records.

A row whose outcome a resolver decided (an assisted merge, or a conflict
left standing) answers only runs that resolve the same way: see
[`mergeset.base.Evaluation.merge_dependent`](mergeset.base.html.md#mergeset.base.Evaluation.merge_dependent). `None` resolves
nothing ([`NO_RESOLVER`](mergeset.base.html.md#mergeset.base.NO_RESOLVER)); a resolver that cannot say
how it resolves records [`UNKNOWN_FINGERPRINT`](mergeset.base.html.md#mergeset.base.UNKNOWN_FINGERPRINT), which
matches only other such rows. A user resolver may set
`resolver.resolver_fingerprint = 'my-resolver-v2'`.

```pycon
>>> resolver_fingerprint_of(None)
'none'
>>> resolver_fingerprint_of(lambda worktree, files: (False, ''))
'unknown'
>>> resolver_fingerprint_of(claude_code_resolver()).startswith('claude-code:')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)
