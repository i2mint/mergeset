# mergeset.base

Core data structures and vocabulary of `mergeset`.

The unit of work is a **change**: a commit range `base..head`. Branches, pull
requests and explicit commit lists are merely *sources* that produce changes
(see [`mergeset.sources`](mergeset.sources.html.md#module-mergeset.sources)). Everything downstream — the evaluation log, the
solver, the report — speaks only of changes, identified by their string `id`.

A **change set** is a `frozenset` of change ids. Sets are the atoms the solver
reasons about; they are serialized as sorted lists so the JSONL log is stable
and diffable.

### Module Attributes

| [`Verdict`](#mergeset.base.Verdict)(\*values)   | Outcome of evaluating a change set: `PASS`, `FAIL`, `ERROR` (the evaluation itself broke; carries no monotone information), `SKIPPED` (budget exhausted).                                                              |
|----------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`UNKNOWN_FINGERPRINT`](#mergeset.base.UNKNOWN_FINGERPRINT) | that is what rows written before fingerprints existed read back as, and the migration switch (`trust_unpinned`) must not adopt today's rows from an unknown validator as if they were old rows from a known one (#32). |
| [`NO_RESOLVER`](#mergeset.base.NO_RESOLVER)         | What a row records as its resolver when conflicts were left unresolved (i2mint/mergeset#34).                                                                                                                           |
| [`MergeFn`](#mergeset.base.MergeFn)             | (changes to merge, in order) -> outcome + a tree to validate.                                                                                                                                                          |
| [`ValidateFn`](#mergeset.base.ValidateFn)          | (path to a merged worktree) -> outcome.                                                                                                                                                                                |

### Functions

| [`change_set`](#mergeset.base.change_set)(ids)   | Normalize any iterable of change ids into a `frozenset`.   |
|--------------------------------------------------------------------|------------------------------------------------------------|
| [`set_key`](#mergeset.base.set_key)(ids)      | A stable, hashable, JSON-friendly key for a change set.    |

### Classes

| [`Change`](#mergeset.base.Change)(id, head, base[, source, weight, meta])   | One candidate change: everything between `base` and `head`.              |
|---------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------|
| [`Evaluation`](#mergeset.base.Evaluation)(subset, verdict[, stage, merge, ...]) | One row of the evaluation log — the single source of truth.              |
| [`Evaluator`](#mergeset.base.Evaluator)(\*args, \*\*kwargs)                    | Callable that decides whether a change set is good.                      |
| [`MergeOutcome`](#mergeset.base.MergeOutcome)(ok[, reason, ...])                  | Result of merging a change set onto its base.                            |
| [`OracleGuard`](#mergeset.base.OracleGuard)([restored, skipped, ok, ...])        | The base's version of rewritten tests, run on a merged tree that passed. |
| [`Stage`](#mergeset.base.Stage)(\*values)                                  | Where an evaluation ended.                                               |
| [`StageRun`](#mergeset.base.StageRun)(name[, duration, returncode, ...])      | What one stage of a staged validation did, and what it cost.             |
| [`ValidationOutcome`](#mergeset.base.ValidationOutcome)(ok[, failing_tests, ...])      | Result of validating a merged tree.                                      |

### Exceptions

| [`CapabilityError`](#mergeset.base.CapabilityError)                                  | A required external capability is missing; the message says how to fix it.   |
|---------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------|
| [`EvaluationAborted`](#mergeset.base.EvaluationAborted)(why[, conflicts, best_so_far]) | An evaluation could not be performed (`Verdict.ERROR`, ADR 0017).            |
| [`MergesetError`](#mergeset.base.MergesetError)                                    | Base class for errors this package raises deliberately.                      |

### *exception* mergeset.base.CapabilityError

Bases: [`MergesetError`](#mergeset.base.MergesetError)

A required external capability is missing; the message says how to fix it.

### *class* mergeset.base.Change(id, head, base, source='branch', weight=None, meta=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One candidate change: everything between `base` and `head`.

* **Parameters:**
  * **id** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Short stable identifier, used everywhere else (log, report, CLI).
  * **head** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Commit-ish holding the change (branch name, sha, PR head).
  * **base** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Commit-ish the change is measured against.
  * **source** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Which source produced it (`'branch'`, `'pr'`, `'commit'`).
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Cost of *dropping* this change. The solver drops the cheapest
    changes it can when it must drop something, so a high weight means
    “keep me”. `None` means “let the weighting policy decide”.
  * **meta** ([`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]) – Source-specific extras (PR number, author, CI status, draft flag…).

```pycon
>>> c = Change(id='fix-a', head='origin/fix-a', base='origin/main')
>>> c.id, c.source
('fix-a', 'branch')
```

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](#mergeset.base.Change.to_jdict).

* **Return type:**
  [`Change`](#mergeset.base.Change)

#### to_jdict()

JSON-able view of the change.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

#### with_weight(weight)

A copy of this change carrying `weight`.

* **Return type:**
  [`Change`](#mergeset.base.Change)

### *class* mergeset.base.Evaluation(subset, verdict, stage=None, merge=None, validation=None, duration=0.0, at=None, note='', base_sha=None, heads=dict(), validator=None, resolver=None, oracle_guard=None, guessed=False, cached=False)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One row of the evaluation log — the single source of truth.

Everything else (conflict set, known-good/known-bad closure, merge plan,
reports) is *derived* from a sequence of these and is re-derivable.

A row is about the commits that were actually merged, not about the ids:
`base_sha` and `heads` (change id -> head sha) pin it to them, so a row
written before a branch was rewritten is never mistaken for an answer about
the rewritten branch (i2mint/mergeset#23). Rows written before pinning
existed carry neither and read back as *unpinned*; see
[`mergeset.log.EvaluationLog`](mergeset.log.html.md#mergeset.log.EvaluationLog). `validator` pins it to what was run
on that tree, the same way (i2mint/mergeset#32): the same commits under a
different test command are a different question.

#### base_sha *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Full sha of the base the set was merged onto. `None` on unpinned rows.

#### cached *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

True when this came from the log rather than from a real run. Not
serialized: it is a fact about *this* lookup, not about the evaluation.

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](#mergeset.base.Evaluation.to_jdict).

* **Return type:**
  [`Evaluation`](#mergeset.base.Evaluation)

#### guessed *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

True on the failure of a set run only because the search might have asked for it
next (`at_once`). Nobody ran it again, so it speaks for this very set and not for
larger ones, and it is run again before a conflict is made of it.

#### heads *: [Mapping](https://docs.python.org/3/library/typing.html#typing.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

Full head sha of each change in `subset` when it was evaluated.

#### *property* merge_dependent *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff how conflicts were resolved decided this row’s outcome.

An assisted merge exists only because a resolver resolved it; a
textual conflict stands only because none did. A clean merge is the
same tree whatever the resolver, so its verdict answers any of them.

```pycon
>>> Evaluation(frozenset('a'), Verdict.PASS).merge_dependent
False
>>> Evaluation(frozenset('a'), Verdict.PASS,
...            merge=MergeOutcome(True, assisted=True)).merge_dependent
True
>>> Evaluation(frozenset('ab'), Verdict.FAIL,
...            merge=MergeOutcome(False, 'conflict')).merge_dependent
True
```

#### *property* ok *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff the set evaluated as good.

#### oracle_guard *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[OracleGuard](#mergeset.base.OracleGuard)]* *= None*

The base’s version of the tests this set’s changes rewrote, run on the
merged tree after it passed (ADR 0045). `None` when nothing was
rewritten, the set failed, or the row predates the guard.

#### *property* pinned *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff the row records which commits it was evaluated against.

#### resolver *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Fingerprint of how conflicts were resolved when the set was merged
([`NO_RESOLVER`](#mergeset.base.NO_RESOLVER), or [`mergeset.oracle.resolver_fingerprint_of()`](mergeset.oracle.html.md#mergeset.oracle.resolver_fingerprint_of)).
`None` on rows written before i2mint/mergeset#34. It matters only on a
row whose outcome the resolver decided: see [`merge_dependent`](#mergeset.base.Evaluation.merge_dependent).

#### *property* suspects *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

The changes a failed merge names, which the search shrinks within first.

A textual merge failure stops at the change it choked on: `merge.order`
holds the changes merged up to it. The generic search (`culpa`) reads this
attribute from any outcome that has it.

#### to_jdict()

JSON-able view; `subset` becomes a sorted list.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

#### *property* unresolved_conflict *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff the row is a textual conflict that no resolver resolved.

#### validator *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Fingerprint of the validator that judged the tree (see
[`mergeset.validation.fingerprint_of()`](mergeset.validation.html.md#mergeset.validation.fingerprint_of)). `None` on rows written
before fingerprints, and on rows judged by a validator that has none.

### *exception* mergeset.base.EvaluationAborted(why, conflicts=(), best_so_far=None)

Bases: [`MergesetError`](#mergeset.base.MergesetError)

An evaluation could not be performed (`Verdict.ERROR`, ADR 0017).

Raised by searches that return a plain answer and so have no room to say
“unfinished” (`best_set_including`): returning `None` there would read
as a finding (“no set keeps X”) when the experiment never ran. `why` is
the evaluation’s note; `conflicts` are the (sound) conflicts established
before it.

#### best_so_far

A set that was validated before the abort (and keeps what was asked),
not proven the heaviest; `None` when there is none.

### *class* mergeset.base.Evaluator(\*args, \*\*kwargs)

Bases: [`Protocol`](https://docs.python.org/3/library/typing.html#typing.Protocol)

Callable that decides whether a change set is good.

This is *the* expensive seam: one call is typically a merge plus a test run.

### mergeset.base.MergeFn

(changes to merge, in order) -> outcome + a tree to validate.

* **Type:**
  A merge function

alias of `Callable`[[…], [`MergeOutcome`](#mergeset.base.MergeOutcome)]

### *class* mergeset.base.MergeOutcome(ok, reason='conflict', conflicting_files=(), assisted=False, assist_diff=None, order=(), detail='', resolved_commit=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Result of merging a change set onto its base.

`reason` is load-bearing. “These changes conflict with each other” and “we
could not run the experiment” are completely different facts, and conflating
them is how a run reports *0 of 15 mergeable, complete* with total
confidence when the real problem was a bad worktree path. Only
`reason == 'conflict'` may ever enter the conflict set; an `'error'`
aborts, because a set that was never tested has told us nothing.

#### reason *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)* *= 'conflict'*

`'conflict'` (a real textual conflict) or `'error'` (the merge could
not be attempted: bad path, missing ref, unusable worktree).

#### resolved_commit *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

base plus every head,
conflicts resolved. A deeper tier checks this commit out instead of
asking the resolver again (i2mint/mergeset#30). Not in [`to_jdict()`](#mergeset.base.MergeOutcome.to_jdict):
[`Evaluation.to_jdict()`](#mergeset.base.Evaluation.to_jdict) stores it beside `merge`, because releases
before #30 build `MergeOutcome(**merge)` and would refuse the log.

* **Type:**
  The merge commit an assisted resolution produced

#### to_jdict()

JSON-able view (without [`resolved_commit`](#mergeset.base.MergeOutcome.resolved_commit); see there).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *exception* mergeset.base.MergesetError

Bases: [`Exception`](https://docs.python.org/3/builtins/exceptions.html#Exception)

Base class for errors this package raises deliberately.

### mergeset.base.NO_RESOLVER *= 'none'*

What a row records as its resolver when conflicts were left unresolved
(i2mint/mergeset#34).

### *class* mergeset.base.OracleGuard(restored=dict(), skipped=dict(), ok=True, failing_tests=(), failing_files=(), detail='', shown=False, unjudged=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The base’s version of rewritten tests, run on a merged tree that passed.

A change that edits or removes a test changes the oracle that judges every
set holding it (ADR 0045). When such a set passes, the base’s version of
each rewritten path is put back into the merged tree and run again. A path
whose base version already fails on its own change’s code is a deliberate
change of contract and is not used (`skipped`); the rest (`restored`)
must still pass. When they do not, the set passes only under the rewritten
tests: the rewriting change may be weakening a test the others need.

```pycon
>>> g = OracleGuard(restored={'c': ('tests/test_x.py',)}, ok=False,
...                 failing_files=('tests/test_x.py',))
>>> g.weakened_by
('c',)
>>> OracleGuard.from_jdict(g.to_jdict()) == g
True
```

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](#mergeset.base.OracleGuard.to_jdict).

* **Return type:**
  [`OracleGuard`](#mergeset.base.OracleGuard)

#### *property* nothing_restored *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

Whether every rewritten path was left out, so the guard had nothing to run.

#### restored *: [Mapping](https://docs.python.org/3/library/typing.html#typing.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]]*

Rewriting change -> the paths whose base version was put back.

#### shown *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

Whether the run is known to have run the restored tests. Rows written before it
was looked at read `False`: a check narrowed to them may have run nothing.

#### skipped *: [Mapping](https://docs.python.org/3/library/typing.html#typing.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]]*

their base version fails on that
change’s own code, so the change meant to change what they check.

* **Type:**
  Rewriting change -> paths not used

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

#### unjudged *: [Mapping](https://docs.python.org/3/library/typing.html#typing.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]]*

Rewriting change -> the restored paths whose base version was not judged on that
change’s own code, which fails by itself (it needs another change).

#### *property* weakened_by *: [tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)*

The rewriting changes whose restored tests failed; `()` when it held.

Every change that restored something when the failure names no file:
the guard ran only restored tests, so one of theirs failed.

### *class* mergeset.base.Stage(\*values)

Bases: [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Enum`](https://docs.python.org/3/library/enum.html#enum.Enum)

Where an evaluation ended.

### *class* mergeset.base.StageRun(name, duration=0.0, returncode=None, skipped=False, failing_files=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What one stage of a staged validation did, and what it cost.

A stage skipped because its fingerprint matched (an install whose lockfile
did not change) is recorded too, with `skipped=True` and no time: that
skip is often the largest term in what an evaluation costs, and a log that
cannot show it cannot confirm it (i2mint/mergeset#17).

```pycon
>>> StageRun.from_jdict(StageRun('setup', 33.0, 0).to_jdict())
StageRun(name='setup', duration=33.0, returncode=0, skipped=False)
```

#### failing_files *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]* *= ()*

The files *this* stage’s failure named, for narrowing it (#81).

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](#mergeset.base.StageRun.to_jdict).

* **Return type:**
  [`StageRun`](#mergeset.base.StageRun)

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### mergeset.base.UNKNOWN_FINGERPRINT *= 'unknown'*

that
is what rows written before fingerprints existed read back as, and the
migration switch (`trust_unpinned`) must not adopt today’s rows from an
unknown validator as if they were old rows from a known one (#32).

* **Type:**
  What a row records when its validator had no fingerprint. Not `None`

### mergeset.base.ValidateFn

(path to a merged worktree) -> outcome.

* **Type:**
  A validation function

alias of `Callable`[[…], [`ValidationOutcome`](#mergeset.base.ValidationOutcome)]

### *class* mergeset.base.ValidationOutcome(ok, failing_tests=(), failing_files=(), duration=0.0, stdout_tail='', returncode=None, stages=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Result of validating a merged tree.

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](#mergeset.base.ValidationOutcome.to_jdict); rows without `stages` read as none.

Keys it does not know are ignored, so a log written by a later version
still loads here instead of failing on its first new field.

* **Return type:**
  [`ValidationOutcome`](#mergeset.base.ValidationOutcome)

#### *property* stage_seconds *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

`{stage name: seconds}` for the stages that ran (skips excluded).

The shape `mergeset.cost.Seconds` accepts as a breakdown. Two
stages sharing a name are summed, never overwritten.

```pycon
>>> ValidationOutcome(True, stages=[StageRun('setup', skipped=True),
...                                 StageRun('test', 6.0, 0)]).stage_seconds
{'test': 6.0}
```

#### stages *: [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[StageRun](#mergeset.base.StageRun)]* *= ()*

Per-stage breakdown, in run order, for a staged validator; empty for a
single-command one and on rows written before stages were recorded.

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *class* mergeset.base.Verdict(\*values)

Bases: [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Enum`](https://docs.python.org/3/library/enum.html#enum.Enum)

Outcome of evaluating a change set: `PASS`, `FAIL`, `ERROR` (the evaluation
itself broke; carries no monotone information), `SKIPPED` (budget exhausted).
The same enum as `culpa.Verdict`, so the generic search compares by identity.

### mergeset.base.change_set(ids)

Normalize any iterable of change ids into a `frozenset`.

```pycon
>>> change_set(['b', 'a', 'b']) == frozenset({'a', 'b'})
True
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.base.set_key(ids)

A stable, hashable, JSON-friendly key for a change set.

```pycon
>>> set_key({'b', 'a'})
('a', 'b')
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)
