# mergeset.history

Failure history: which checks and tests fail, read from the evaluation log, so the likeliest run first.

A merged set’s full validation can take an hour, and the step that fails is often near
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
- **per change**: a failure prior for each change ([`FailureHistory.change_risk()`](#mergeset.history.FailureHistory.change_risk)),
  the blame of each failing set shared over its members, against a base rate, with
  rows about an older head of the change discounted. It is the built-in `risk=` of
  [`mergeset.analyze()`](mergeset.html.md#mergeset.analyze) (i2mint/mergeset#75).

[`mergeset.analyze()`](mergeset.html.md#mergeset.analyze) uses it with `fail_first=True`: before each full validation
of a set, the predicted tests run on their own (the validator’s `rerun`); a set that
fails them fails there, a set that passes them gets the full validation. Nothing here
runs anything: it reads rows.

```pycon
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
```

### Functions

| [`is_test_file`](#mergeset.history.is_test_file)(path)              | Whether `path` looks like a test file.                                       |
|----------------------------------------------------------------------------------|------------------------------------------------------------------------------|
| [`order_by_risk`](#mergeset.history.order_by_risk)(changes, risk_of) | `changes` riskiest first (ties by id), the order a halving search splits in. |

### Classes

| [`FailFirst`](#mergeset.history.FailFirst)([max_tests, half_life_days, ...])       | How to choose and run the checks likeliest to fail (`analyze(fail_first=...)`).   |
|----------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------|
| [`Failure`](#mergeset.history.Failure)(subset[, at, heads, tests, files, stage]) | One failing evaluation, as the history keeps it.                                  |
| [`FailureHistory`](#mergeset.history.FailureHistory)([failures, judged, exposure, ...]) | What the log says failed, and how often each stage failed and took.               |
| [`Prediction`](#mergeset.history.Prediction)([tests, files, by_stage, stages, ...]) | The checks a probe should run first, best first.                                  |

### *class* mergeset.history.FailFirst(max_tests=10, half_life_days=14.0, change_affinity=3.0, file_affinity=1.0, touched_weight=0.5, stale_head=0.5, max_stage_seconds=300.0, min_score=0.0)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

How to choose and run the checks likeliest to fail (`analyze(fail_first=...)`).

* **Parameters:**
  * **max_tests** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – At most this many tests (or test files) in one probe.
  * **half_life_days** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – A failure this many days old counts half as much as one today.
  * **change_affinity** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Extra weight of a failure that held one of the judged changes
    (`1 + change_affinity` times). The per-change signal.
  * **file_affinity** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Extra weight of a failing test whose name matches a file the
    judged changes touch. The per-file signal.
  * **touched_weight** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Score of a test file the judged changes add or edit, history
    or not.
  * **stale_head** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Weight of a failure that held an *older* head of a judged change
    (it may since have been fixed).
  * **max_stage_seconds** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – A whole stage of a staged validator joins the probe when it
    failed before and its median *completed* run (exit 0) is at most this many
    seconds; `0` keeps whole stages out. Failing runs are not counted: a
    stage that stops at its first failure looks short when it fails and costs
    its whole length when it passes, which a probe on the base always does.
  * **min_score** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Tests scoring at most this are not probed.

```pycon
>>> FailFirst().max_tests
10
```

### *class* mergeset.history.Failure(subset, at=None, heads=dict(), tests=(), files=(), stage='')

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One failing evaluation, as the history keeps it.

#### files *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)], ...]* *= ()*

`(stage or "", file)` for each failing file the row named.

#### stage *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)* *= ''*

The stage that failed, when the validator was staged.

#### tests *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)], ...]* *= ()*

`(stage or "", test id)` for each failing test the row named.

### *class* mergeset.history.FailureHistory(failures=list(), judged=0, exposure=dict(), stage_failures=Counter(), stage_seconds=dict(), settings=FailFirst())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What the log says failed, and how often each stage failed and took.

Build it with [`from_rows()`](#mergeset.history.FailureHistory.from_rows) (an [`EvaluationLog`](mergeset.log.html.md#mergeset.log.EvaluationLog) iterates as
rows; pass `log.rows` to read rows about other bases and heads too, which is the
point: history outlives the commits it was measured on).

#### add(row)

Learn one row: a run judged during a search teaches the probes after it.

A test that fails for the first time in a full check is then predicted for every
later set, so the search that isolates its culprit runs it, not the full check.

```pycon
>>> from mergeset.base import Evaluation, Verdict, ValidationOutcome
>>> h = FailureHistory()
>>> _ = h.add(Evaluation(frozenset('ab'), Verdict.FAIL,
...           validation=ValidationOutcome(False, failing_files=['t/x.test.ts'])))
>>> h.predict(changes='a').files
('t/x.test.ts',)
```

* **Return type:**
  [`FailureHistory`](#mergeset.history.FailureHistory)

#### base_rate()

The share of judged non-empty sets that failed, per change, smoothed.

```pycon
>>> FailureHistory().base_rate()
0.1
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### change_risk(change, `*`, head=None, now=None, strength=2.0)

A failure prior for `change`: its share of the blame, against the base rate.

Each judged set that held it is one exposure (recency-weighted); each failing
one adds `1/size` of blame, so a change that failed alone carries it all.
Rows about another head of the change count `settings.stale_head` as much.
`strength` is how many exposures the base rate is worth.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### cheap_failing_stages()

Stages that failed before and whose median completed run is short, most failures first.

```pycon
>>> h = FailureHistory(stage_failures=Counter(lint=2, build=1),
...                    stage_seconds={'lint': [20.0], 'build': [900.0]})
>>> h.cheap_failing_stages()
('lint',)
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

#### exposure *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [List](https://docs.python.org/3/library/typing.html#typing.List)[[tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)]]*

every judged row that held it.

* **Type:**
  `{change: [(at, head, failed, size), ...]}`

#### *classmethod* from_rows(rows, `*`, settings=None)

Read the failures, exposures and stage timings out of `rows`.

Merge failures (a textual conflict) and the base’s own rows are no test
history; an ERROR is no verdict.

* **Return type:**
  [`FailureHistory`](#mergeset.history.FailureHistory)

#### judged *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Rows with a validation verdict about a non-empty set.

#### predict(`*`, changes=(), files=(), heads={}, now=None)

The tests and files likeliest to fail for `changes`, best first.

A test named by id is preferred to its file (it is the narrower run); a file is
kept when no test of it scored. At most `settings.max_tests` in all.

```pycon
>>> FailureHistory().predict(files=['src/a.ts', 'src/a.test.ts']).files
('src/a.test.ts',)
```

* **Return type:**
  [`Prediction`](#mergeset.history.Prediction)

#### risk(`*`, heads={})

`change -> prior`, the shape `analyze(risk=...)` takes.

#### scores(`*`, changes=(), files=(), heads={}, now=None)

`{(kind, stage, name): score}` for every test (`kind='test'`) and file (`'file'`).

`changes` are the changes being judged, `files` the files they touch,
`heads` their current heads (a failure that held an older head counts less).

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]

#### stage_seconds *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [List](https://docs.python.org/3/library/typing.html#typing.List)[[float](https://docs.python.org/3/builtins/functions.html#float)]]*

what a stage costs.

* **Type:**
  `{stage: [seconds, ...]}` of runs that completed (exit 0)

### *class* mergeset.history.Prediction(tests=(), files=(), by_stage=dict(), stages=(), scores=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The checks a probe should run first, best first.

`tests` and `files` are what a validator’s `rerun` takes; `by_stage` holds
the same per stage (`""`: not staged); `stages` names whole stages to run;
`scores` says why.

### mergeset.history.is_test_file(path)

Whether `path` looks like a test file.

```pycon
>>> [is_test_file(p) for p in ('tests/test_a.py', 'src/a.test.ts', 'src/a.ts')]
[True, True, False]
```

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### mergeset.history.order_by_risk(changes, risk_of)

`changes` riskiest first (ties by id), the order a halving search splits in.

```pycon
>>> order_by_risk(['a', 'b', 'c'], {'b': 0.5, 'a': 0.1, 'c': 0.5}.get)
['b', 'c', 'a']
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]
