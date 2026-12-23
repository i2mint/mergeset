# mergeset.stats

Statistics of an evaluation log: the inputs a batching policy needs, measured.

Whether to batch changes, and how many at a time, turns on four numbers that used to
be read out of the log by hand (i2mint/mergeset#70):

- **p-hat**, the share of the changes searched that had to be dropped because of a
  *validation* conflict (a hidden integration failure), with a Wilson interval.
  “Had to be dropped” is the smallest set of changes that hits every observed
  conflict, so an interaction of two changes costs one drop, not two. Changes that
  could not even be merged (textual conflicts) cost no validation run, so they are
  counted apart. Only those found while searching leave a row: exclusions known up
  front (the pairwise pre-oracle, a change’s own red CI) are not in the log.
- **conflict sizes**: a conflict is a minimal failing set; size 1 is a single bad
  change, size 2 or more an interaction. Which is more common decides which search
  strategy is cheaper.
- **durations**: the median of passing and of failing evaluations, and per stage
  when the rows recorded stages. Failing runs usually end sooner.
- **flakes**: a set judged more than once, against the same commits, with
  disagreeing verdicts (a non-reproducing result), and monotonicity violations (a
  passing set that contains a failing one: the log’s own definition).

Rows are first grouped into *searches*: rows about the same base, validator and
resolver whose commits agree. A set that failed on one head and passed on a rewritten
one is a fix, not a flake. Rows that record no commits are one group of their own,
used for conflicts and durations but never for flakes. An empty-set row is the base
itself: a failing one is reported as `base_failing` and is no conflict.

[`log_statistics()`](#mergeset.stats.log_statistics) takes rows (an [`EvaluationLog`](mergeset.log.html.md#mergeset.log.EvaluationLog) iterates
as them) and an optional date range; [`format_statistics()`](#mergeset.stats.format_statistics) renders the result,
and `mergeset show-log --stats` prints it.

```pycon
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
```

### Module Attributes

| [`DFLT_Z`](#mergeset.stats.DFLT_Z)   | The normal quantile of the default 95% Wilson interval.   |
|-----------------------------------------------------------|-----------------------------------------------------------|

### Functions

| [`format_statistics`](#mergeset.stats.format_statistics)(stats)                    | The statistics as plain text, one fact per line.                            |
|----------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------|
| [`log_statistics`](#mergeset.stats.log_statistics)(rows, \*[, since, until, z]) | The statistics of `rows`, optionally restricted to a date range.            |
| [`wilson_interval`](#mergeset.stats.wilson_interval)(k, n, \*[, z])              | The Wilson score interval of a proportion `k / n` (`(0, 1)` when `n == 0`). |

### Classes

| [`LogStatistics`](#mergeset.stats.LogStatistics)([evaluations, verdicts, ...])   | What [`log_statistics()`](#mergeset.stats.log_statistics) measured; every field is derived from the rows.   |
|------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------|

### mergeset.stats.DFLT_Z *= 1.959964*

The normal quantile of the default 95% Wilson interval.

### *class* mergeset.stats.LogStatistics(evaluations=0, verdicts=dict(), searches=0, unpinned_rows=0, changes_searched=0, changes_dropped=0, changes_in_conflicts=0, p_hat=None, p_interval=(0.0, 1.0), textual_exclusions=0, base_failing=False, conflict_sizes=dict(), interaction_share=None, median_pass_seconds=None, median_fail_seconds=None, stage_medians=dict(), monotonicity_violations=0, guessed_violations=0, repeated_sets=0, non_reproducing_sets=0, flake_rate=None, flake_interval=(0.0, 1.0), z=1.959964, since=None, until=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What [`log_statistics()`](#mergeset.stats.log_statistics) measured; every field is derived from the rows.

#### base_failing *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

Whether a row says the base itself fails validation.

#### changes_dropped *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Of those, the fewest that hit every validation conflict (what had to go).

#### changes_in_conflicts *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Changes that are in some validation conflict (an upper bound on the drops).

#### changes_searched *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Changes that reached validation, summed over searches.

#### conflict_sizes *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[int](https://docs.python.org/3/builtins/functions.html#int), [int](https://docs.python.org/3/builtins/functions.html#int)]*

`{size: how many validation conflicts of that size}`.

#### guessed_violations *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

not counted above.

* **Type:**
  The same, of sets that failed only when they ran on a guess

#### monotonicity_violations *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Distinct failing sets that sit inside a passing set (`EvaluationLog.monotonicity_violations()`).

#### searches *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Groups of rows that are about the same commits (see the module docstring).

#### stage_medians *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[float](https://docs.python.org/3/builtins/functions.html#float)], [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[float](https://docs.python.org/3/builtins/functions.html#float)]]]*

no rows).

* **Type:**
  `{stage: (median seconds in passing rows, in failing rows)}` (`None`

#### textual_exclusions *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Changes in a textual (merge-stage) conflict found while searching.

#### unpinned_rows *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Rows that record no commits (kept for conflicts and durations only).

### mergeset.stats.format_statistics(stats)

The statistics as plain text, one fact per line.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.stats.log_statistics(rows, `*`, since=None, until=None, z=1.959964)

The statistics of `rows`, optionally restricted to a date range.

* **Parameters:**
  * **rows** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`EvaluationLog`](mergeset.log.html.md#mergeset.log.EvaluationLog), [`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)]]) – Evaluations, or an [`EvaluationLog`](mergeset.log.html.md#mergeset.log.EvaluationLog) (all its
    rows are used, and its `rewrites_oracle` exempts the monotonicity pairs a
    test rewrite explains).
  * **until** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`date`](https://docs.python.org/3/library/datetime.html#datetime.date), [`datetime`](https://docs.python.org/3/library/datetime.html#datetime.datetime), [`None`](https://docs.python.org/3/builtins/constants.html#None)]) – ISO date/datetime strings, dates or datetimes. `since` is
    inclusive; a bare-date `until` includes that whole day. Rows with no
    timestamp are left out of a dated range.
  * **z** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Normal quantile of the Wilson intervals (default 95%).
* **Return type:**
  [`LogStatistics`](#mergeset.stats.LogStatistics)

Only PASS and FAIL rows speak; ERROR and SKIPPED rows carry no information
about the changes and are counted in `verdicts` only. A FAIL row with no
`stage` counts as a validation failure.

### mergeset.stats.wilson_interval(k, n, `*`, z=1.959964)

The Wilson score interval of a proportion `k / n` (`(0, 1)` when `n == 0`).

```pycon
>>> tuple(round(x, 3) for x in wilson_interval(2, 10))
(0.057, 0.51)
>>> wilson_interval(0, 0)
(0.0, 1.0)
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]
