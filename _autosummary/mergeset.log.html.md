# mergeset.log

The evaluation log: append-only JSONL, and the single source of truth.

Every expensive evaluation is written here once and never re-run. The log also
carries the *monotone closure*: because good sets are (approximately) downward
closed, a passing set marks all of its subsets known-good, and a failing set
marks all of its supersets known-bad. That closure is computed lazily from the
stored rows rather than materialized, so the file stays small and honest.

Monotonicity is a strong prior, not a law: a change may contain the fix that
makes another change work, and flaky tests break it outright. Violations are
detected and reported ([`EvaluationLog.monotonicity_violations()`](#mergeset.log.EvaluationLog.monotonicity_violations)) instead of
being silently trusted.

The oracle is not fixed either: a change can edit or remove tests, and a subset
that leaves it out is judged by the base’s stronger version. So a PASS is never
inferred for a subset that leaves out a change that rewrites the oracle
(`rewrites_oracle`, ADR 0044). FAIL still propagates upwards: when that is
wrong it costs a plan, never a safe-looking answer.

A row is an answer about *commits*, not about ids. Once the log is pinned
([`EvaluationLog.pin()`](#mergeset.log.EvaluationLog.pin)) to the base and the head of each change in play,
only rows evaluated against those same commits count — rows about an older head
of a rewritten branch are kept on disk and in [`EvaluationLog.rows`](#mergeset.log.EvaluationLog.rows), and
simply not matched (i2mint/mergeset#23). The same holds for *what* was run:
rows judged by another validator (another command, other stages) are kept and
not matched (i2mint/mergeset#32).

A line that cannot be read (a run killed while it wrote, a row of another
version) is skipped and counted ([`EvaluationLog.unreadable`](#mergeset.log.EvaluationLog.unreadable)): the log reads
as if it had not been written. A file with no line of a log in it is refused (ADR
0048).

### Functions

| [`rewriters_recorded`](#mergeset.log.rewriters_recorded)(rows)   | `{change: test paths it rewrote}`, as the rows' oracle guards say.   |
|-----------------------------------------------------------------------------|----------------------------------------------------------------------|
| [`sets_evaluated`](#mergeset.log.sets_evaluated)(log)        | Yield `(sorted ids, verdict)` for every row — handy for reports.     |

### Classes

| [`EvaluationLog`](#mergeset.log.EvaluationLog)([store, pins, trust_unpinned, ...])   | Append-only record of evaluations, plus the monotone closure over it.                                 |
|------------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------|
| [`JsonlLines`](#mergeset.log.JsonlLines)(path)                                    | Append-only sequence of JSON objects backed by one file.                                              |
| [`Known`](#mergeset.log.Known)(verdict[, exact, witness])                    | What the log already knows about a set, without re-evaluating it.                                     |
| [`MemoryLines`](#mergeset.log.MemoryLines)([iterable])                             | In-memory stand-in for [`JsonlLines`](#mergeset.log.JsonlLines) (tests, dry runs). |
| [`Pins`](#mergeset.log.Pins)(base, heads[, validator, resolver])            | What a question is about: the base, each change's head sha, the validator.                            |
| [`StoreLines`](#mergeset.log.StoreLines)(store, key)                              | Lines backed by one key of a `MutableMapping` — the non-file backend.                                 |

### *class* mergeset.log.EvaluationLog(store=None, `*`, pins=None, trust_unpinned=False, rewrites_oracle=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Append-only record of evaluations, plus the monotone closure over it.

* **Parameters:**
  * **store** ([`Any`](https://docs.python.org/3/library/typing.html#typing.Any)) – Persistence seam. A path (str/PathLike) is wrapped in
    [`JsonlLines`](#mergeset.log.JsonlLines); pass [`StoreLines`](#mergeset.log.StoreLines) to put the log in an
    artifact store (S3 and friends), or [`MemoryLines`](#mergeset.log.MemoryLines) for an
    ephemeral log. With no argument at all the log goes to the artifact
    store’s `evaluations/adhoc.jsonl` — never the working directory.
  * **pins** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Pins`](#mergeset.log.Pins)]) – The commits the questions are about (see [`Pins`](#mergeset.log.Pins) and
    [`pin()`](#mergeset.log.EvaluationLog.pin)). Unpinned, every row counts, as before pinning existed;
    [`mergeset.analyze()`](mergeset.html.md#mergeset.analyze) always pins.
  * **trust_unpinned** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Let rows that record no commits at all (written before
    i2mint/mergeset#23, or by an unpinned log), or no validator while
    the pins name one (written before i2mint/mergeset#32), count as
    matches once the log is pinned. Off by default, because such a row
    may be about a head that has since moved, or judged by a command
    that has since changed — which is the defect pinning exists to
    close. Turn it on only when you know neither has changed since those
    rows were written; it is the migration path for an old log. A row
    whose recorded commits or validator differ never counts.

```pycon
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
```

A subset that leaves out a change which edits or removes tests is judged
by the base’s version of them, so its PASS is not inferred:

```pycon
>>> log = EvaluationLog(MemoryLines(), rewrites_oracle={'c'})
>>> _ = log.record(Evaluation(frozenset({'b', 'c'}), Verdict.PASS))
>>> log.known(frozenset({'b'})).verdict is None, log.known(frozenset({'c'})).verdict.value
(True, 'pass')
```

#### caching(evaluate, `*`, infer_pass=True)

Wrap `evaluate` so known sets are answered from the log.

The returned callable is what the solver should be handed: it never
spends a real evaluation on a set the log can already decide.

`infer_pass=False` runs a set whose PASS would only be *inferred*
from a passing superset, and records it: for a caller that needs an
exact PASS behind every claim (a cheaper tier on the way to a deeper
one). Exact rows and inferred FAILs are still answered from the log.

```pycon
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
```

#### exact(subset)

The most recent evaluation of exactly this set, if any.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)]

#### *property* failing *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Sets recorded as bad, smallest first (smallest are the most useful).

#### known(subset)

What we know about `subset` without evaluating it.

Exact hits win; otherwise the monotone closure decides, preferring the
cheapest witness (the largest passing superset, the smallest failing
subset). A passing superset is a witness only when every change it
holds beyond `subset` leaves the oracle alone: leaving out a change
that edits or removes tests brings back the base’s version of them,
which `good` was never judged by (ADR 0044). A failing subset is one only
when the search needed it: a set run on a guess may have failed by chance,
and nothing was built on it that would have shown so.

```pycon
>>> log = EvaluationLog(MemoryLines())
>>> _ = log.record(Evaluation(frozenset("a"), Verdict.FAIL, guessed=True))
>>> log.known(frozenset("a")).verdict.value, log.known(frozenset("ab")).verdict
('fail', None)
```

* **Return type:**
  [`Known`](#mergeset.log.Known)

#### maximal_passing_sets()

Recorded passing sets with no recorded passing proper superset.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### minimal_failing_sets()

Recorded failing sets with no recorded failing proper subset.

These are the *conflicts* the solver hits. They are minimal with respect
to what has been observed, which is not necessarily globally minimal —
the solver shrinks them further with QuickXplain as it goes. A set run on a
guess that failed inside one that passed is left out: a chance failure, which
nobody had a reason to run again.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### monotonicity_violations()

`(good, bad)` pairs where a *subset* of a good set was seen failing.

A non-empty result means the downward-closure assumption broke here:
a flaky test, a non-deterministic build, or a change that *fixes*
another. Reported, never silently smoothed over.

A pair whose difference holds a change that rewrote the tests the
smaller set failed is not one: the two sets were judged by different
tests. See [`oracle_rewrite_pairs()`](#mergeset.log.EvaluationLog.oracle_rewrite_pairs). A rewrite of other tests
explains nothing, and the pair is still reported.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]

#### oracle_rewrite_pairs()

`(good, bad, rewriters)`: a subset failed, a superset passed, and
the superset adds changes that edit or remove tests.

Not a monotonicity violation: the superset was judged by the rewritten
tests, the subset by the base’s. Either the added change fixes the
subset, or its rewrite hides what the subset fails. The oracle guard
(ADR 0045) is what tells them apart.

```pycon
>>> log = EvaluationLog(MemoryLines(), rewrites_oracle={'c'})
>>> _ = log.record(Evaluation(frozenset('b'), Verdict.FAIL))
>>> _ = log.record(Evaluation(frozenset('bc'), Verdict.PASS))
>>> log.monotonicity_violations(), [set_key(r) for *_, r in log.oracle_rewrite_pairs()]
([], [('c',)])
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]

#### *property* other_resolver *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](mergeset.base.html.md#mergeset.base.Evaluation)]*

The [`stale`](#mergeset.log.EvaluationLog.stale) rows whose outcome another resolver decided.

An assisted PASS read by a run without the resolver, or a conflict
recorded without one read by a run with one (i2mint/mergeset#34).

#### *property* other_validator *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](mergeset.base.html.md#mergeset.base.Evaluation)]*

The [`stale`](#mergeset.log.EvaluationLog.stale) rows judged by a validator other than the pinned one.

Usually a tier or `--validate-command` whose command was edited.

#### *property* passing *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Sets recorded as good, largest first.

#### pin(`*`, base, heads, validator=None, resolver=None, rewrites_oracle=None)

Scope *this* log to `base`, these heads and `validator`; returns `self`.

`validator` is the fingerprint of what the questions will be asked of
([`mergeset.validation.fingerprint_of()`](mergeset.validation.html.md#mergeset.validation.fingerprint_of)); `None` matches rows on
commits alone. `resolver` is how their sets are merged
([`mergeset.oracle.resolver_fingerprint_of()`](mergeset.oracle.html.md#mergeset.oracle.resolver_fingerprint_of)): rows whose outcome a
different resolver decided stop counting; `None` ignores it.
`rewrites_oracle`: the changes in play that edit or remove tests,
as ids or as `{id: rewritten paths}`
([`mergeset.oracle_delta.rewritten_paths()`](mergeset.oracle_delta.html.md#mergeset.oracle_delta.rewritten_paths)); a fact about these
heads, so it is given with them. `None` keeps the current set.

[`pinned()`](#mergeset.log.EvaluationLog.pinned) is the same without changing this object.

From here on, reading ([`known()`](#mergeset.log.EvaluationLog.known), [`exact()`](#mergeset.log.EvaluationLog.exact), the closure,
iteration, `len`) sees only rows evaluated against these commits, and
[`record()`](#mergeset.log.EvaluationLog.record) stamps new rows with them. Nothing is removed: the other
rows stay in the store and in [`rows`](#mergeset.log.EvaluationLog.rows), and are reported by
[`stale`](#mergeset.log.EvaluationLog.stale) and [`unpinned`](#mergeset.log.EvaluationLog.unpinned).

```pycon
>>> from mergeset.base import Evaluation, Verdict
>>> log = EvaluationLog(MemoryLines()).pin(base='B', heads={'a': 'A1'})
>>> _ = log.record(Evaluation(frozenset('a'), Verdict.PASS))
>>> log.known(frozenset('a')).verdict.value
'pass'
>>> _ = log.pin(base='B', heads={'a': 'A2'})   # branch a was rewritten
>>> log.known(frozenset('a')).verdict is None, len(log.rows), len(log.stale)
(True, 1, 1)
```

* **Return type:**
  [`EvaluationLog`](#mergeset.log.EvaluationLog)

#### pinned(`*`, base, heads, validator=None, resolver=None, trust_unpinned=None, rewrites_oracle=None)

A view of this log scoped to `base`, these heads and `validator`.

Same store, same rows; this log itself is left as it was, so a caller
that hands one log to two analyses keeps its own view of it.

```pycon
>>> from mergeset.base import Evaluation, Verdict
>>> log = EvaluationLog(MemoryLines())
>>> view = log.pinned(base='B', heads={'a': 'A1'})
>>> _ = view.record(Evaluation(frozenset('a'), Verdict.PASS))
>>> log.pins is None, len(log), len(view)
(True, 1, 1)
>>> len(log.pinned(base='B', heads={'a': 'A2'}))
0
```

* **Return type:**
  [`EvaluationLog`](#mergeset.log.EvaluationLog)

#### record(evaluation)

Append `evaluation` and return it.

`at` is stamped if absent, and so are the pinned commits: a row that
does not say what it was run against cannot be told apart from one
about a branch that has since been rewritten.

* **Return type:**
  [`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)

#### *property* rows *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](mergeset.base.html.md#mergeset.base.Evaluation)]*

Every row in the log, matching the pins or not, in log order.

#### *property* stale *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](mergeset.base.html.md#mergeset.base.Evaluation)]*

Rows evaluated against other commits, or by another validator.

Not wrong — about a different question — so kept, and not matched.

#### *property* trust_unpinned *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

Whether rows recording no commits count once the log is pinned.

#### *property* unpinned *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](mergeset.base.html.md#mergeset.base.Evaluation)]*

Rows recording too little to match that a pinned log is not counting.

No commits (written before #23), or no validator while the pins name
one (written before #32). All of them by default; with
`trust_unpinned`, only those holding a change that is not in play.
Empty when the log is unpinned.

#### unreadable *: [int](https://docs.python.org/3/builtins/functions.html#int)*

How many lines were skipped because they hold no evaluation.

#### violations_by_weight()

[`monotonicity_violations()`](#mergeset.log.EvaluationLog.monotonicity_violations), each pair once, in two groups: those that
put the results in doubt, and those whose smaller set failed only when it ran on
a guess. No larger set was judged by such a failure ([`known()`](#mergeset.log.EvaluationLog.known)), so it says
no more than that the check may be flaky.

```pycon
>>> log = EvaluationLog(MemoryLines())
>>> for failed, guessed in ("a", True), ("b", False):
...     _ = log.record(Evaluation(frozenset(failed), Verdict.FAIL, guessed=guessed))
>>> _ = log.record(Evaluation(frozenset("ab"), Verdict.PASS))
>>> [[set_key(bad) for _, bad in pairs] for pairs in log.violations_by_weight()]
[[('b',)], [('a',)]]
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]], [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]]

### *class* mergeset.log.JsonlLines(path)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Append-only sequence of JSON objects backed by one file.

The default persistence seam of [`EvaluationLog`](#mergeset.log.EvaluationLog). Any object with
`append(jdict)` and `__iter__() -> Iterable[jdict]` can replace it (an
in-memory list, a `dol` store, a database table).

```pycon
>>> import tempfile, os
>>> path = os.path.join(tempfile.mkdtemp(), 'x.jsonl')
>>> lines = JsonlLines(path)
>>> lines.append({'a': 1}); lines.append({'a': 2})
>>> [d['a'] for d in lines]
[1, 2]
```

A line that holds no JSON object is left out, and is in the list `unreadable`
until the next reading. A backend built on this one hands that list on, or the log
cannot say what was skipped; one that skips nothing needs no such attribute.

#### append(jdict)

Append one record, flushing immediately (crash-safe enough).

On a line of its own: a file that ends inside a line, as a killed run or a full
disk leaves it, gets a new line first, so that the cut row takes no other with it.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### *class* mergeset.log.Known(verdict, exact=None, witness=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What the log already knows about a set, without re-evaluating it.

#### answer(subset)

The evaluation this knowledge stands for, as a cache hit returns it.

* **Return type:**
  [`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)

#### exact *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[Evaluation](mergeset.base.html.md#mergeset.base.Evaluation)]* *= None*

The recorded evaluation, when the set itself was evaluated.

#### witness *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]* *= None*

The witness set that implied the verdict, when it was inferred.

### *class* mergeset.log.MemoryLines(iterable=(), `/`)

Bases: [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)

In-memory stand-in for [`JsonlLines`](#mergeset.log.JsonlLines) (tests, dry runs).

#### append(jdict)

Append object to the end of the list.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### *class* mergeset.log.Pins(base, heads, validator=None, resolver=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What a question is about: the base, each change’s head sha, the validator.

A row *matches* when it was merged onto the same base and every change it
holds is in play with the same head. A row holding a change that is not in
play does not match: its head for that change is unchecked, and such a row
would otherwise surface as an “established” set recommending a change
nobody asked about, or as a monotonicity violation between two heads of it.

```pycon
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
```

With a `validator` fingerprint, a row must also have been judged by that
validator. A row recording none (written before i2mint/mergeset#32) is not
refuted, only incomplete: see [`EvaluationLog.unpinned`](#mergeset.log.EvaluationLog.unpinned).

```pycon
>>> pins = Pins('B', {'a': 'A1', 'b': 'B1'}, validator='command:1')
>>> pins.matches(replace(row, validator='command:1'))
True
>>> pins.refutes(replace(row, validator='command:2'))   # the command changed
True
>>> pins.matches(row), pins.refutes(row)                # recorded no validator
(False, False)
```

#### complete(evaluation)

True iff `evaluation` records everything these pins compare.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### matches(evaluation)

True iff `evaluation` was run against these commits, by this validator.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### refutes(evaluation)

True iff what `evaluation` records shows it answers another question.

Other commits, or another validator. A row that records too little to
tell is not refuted – it is incomplete (see [`complete()`](#mergeset.log.Pins.complete)).

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### resolver *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

`'none'` (conflicts stand), or the
resolver’s fingerprint (i2mint/mergeset#34). `None` compares none.

* **Type:**
  How the question’s sets are merged

#### stamp(evaluation)

`evaluation` pinned to these commits and validator, where it is not.

Pins naming no validator stamp [`UNKNOWN_FINGERPRINT`](mergeset.base.html.md#mergeset.base.UNKNOWN_FINGERPRINT),
never nothing: a row recording no validator reads as written before
validators were recorded, and `trust_unpinned` would adopt it.

* **Return type:**
  [`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)

#### validator *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Fingerprint of the validator the question is asked of (`'unknown'`
when it cannot say what it runs). `None` compares no validator at all.

### *class* mergeset.log.StoreLines(store, key)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Lines backed by one key of a `MutableMapping` — the non-file backend.

[`JsonlLines`](#mergeset.log.JsonlLines) is the right thing over a filesystem: `open(..., 'a')`
is a true append. An object store has no append, so this reads, concatenates
and writes back. That is honest about the cost rather than pretending, and it
is what lets the evaluation log — the source of truth — reach S3 through the
same seam as everything else.

A missing key reads as empty rather than raising, so a first run works.

```pycon
>>> backing = {}
>>> lines = StoreLines(backing, 'run.jsonl')
>>> list(lines)
[]
>>> lines.append({'a': 1}); lines.append({'a': 2})
>>> [d['a'] for d in lines]
[1, 2]
>>> backing['run.jsonl']
'{"a": 1}\n{"a": 2}\n'
```

#### append(jdict)

Append one record by rewriting the value (no append primitive here).

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.log.rewriters_recorded(rows)

`{change: test paths it rewrote}`, as the rows’ oracle guards say.

A log read without the changes in hand (`show-log`) learns from this
which changes rewrote tests, so a pair explained by a rewrite is not shown
as a monotonicity violation (ADR 0044, i2mint/mergeset#88). A set that
passed with a rewriter in it carries a guard, which is the side that counts.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)]

### mergeset.log.sets_evaluated(log)

Yield `(sorted ids, verdict)` for every row — handy for reports.

* **Return type:**
  [`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]
