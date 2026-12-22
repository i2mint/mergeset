# mergeset.probe

The fail-first probe: run the checks likeliest to fail before a set’s full validation.

A full validation can spend most of an hour on builds before it reaches the test that
fails. With `analyze(fail_first=True)` each set the search asks about, and the full
check has not judged, is first run through a *probe*: the validator’s `rerun`
([`mergeset.validation.rerun_validation()`](mergeset.validation.html.md#mergeset.validation.rerun_validation)) restricted to the tests and files the
failure history predicts ([`mergeset.history.FailureHistory`](mergeset.history.html.md#mergeset.history.FailureHistory)), plus any cheap
stage that failed before.

The probe only **steers the search**; it never decides a conflict:

- Its FAILs are kept in a log of their own, never in the full check’s log, so a later
  run without the probe, or with another history, never inherits them.
- A probe FAIL counts only when the probe also passes on the base (once per distinct
  probe) and the run names one of the predicted tests or files as failing, or a whole
  stage it ran unnarrowed failed. A runner that found no such test, a missing file, a
  failure the base shares: all are inconclusive, and the full check answers.
- Every conflict the search records is confirmed by a real run of the **full** check
  (`confirm_conflicts`), so a probe that fails a good set costs runs, never a wrong
  plan. One the budget left no run for is named in a `NOT CONFIRMED` note. A PASS always comes from the full check.

Only paths that exist on the base and that no change in the set deletes are probed (a
probe of a deleted test fails for want of the file), and a test the base fails in a
probe is set aside for the rest of the run.

### Classes

| [`Probing`](#mergeset.probe.Probing)(full, probe_log, validate, history, ...)   | An oracle that probes before it runs the full check; it counts what it did.   |
|-----------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------|

### *class* mergeset.probe.Probing(full, probe_log, validate, history, oracle_for, files_of, present=<function Probing.<lambda>>, heads=dict(), on_event=<function Probing.<lambda>>, runs=0, caught=set(), missed=0, inconclusive=0, seconds=0.0, set_aside=set(), caught_seconds=list(), \_learned=0, \_oracles=dict(), \_base=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

An oracle that probes before it runs the full check; it counts what it did.

`full` is the full check, already answering from its log; `probe_log` is the
probes’ own (pinned) log; `oracle_for(validator)` builds an oracle merging a set
and running `validator` on it; `files_of(subset)` the files the set’s changes
touch; `present(subset)` says whether a path exists on the base and survives the
set (default: every path does).

```pycon
>>> from mergeset.log import EvaluationLog, MemoryLines
>>> def full(s):
...     return Evaluation(s, Verdict.FAIL if 'b' in s else Verdict.PASS)
>>> p = Probing(full, probe_log=EvaluationLog(MemoryLines()), validate=None,
...             history=FailureHistory(), oracle_for=lambda v: full,
...             files_of=lambda s: set())
>>> p(frozenset('ab')).verdict.value, p.runs
('fail', 0)
```

#### caught *: [Set](https://docs.python.org/3/library/typing.html#typing.Set)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Distinct sets a probe failed.

#### inconclusive *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Probes whose FAIL was not taken (inconclusive), each a full run after it.

#### missed *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Sets a probe passed, then the full check failed (the history missed).

#### notes()

What the probe did, for the report.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### predict(subset)

What the probe for `subset` would run: predicted, present, not set aside.

* **Return type:**
  [`Prediction`](mergeset.history.html.md#mergeset.history.Prediction)

#### runs *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Probe runs, base probes included.

#### set_aside *: [Set](https://docs.python.org/3/library/typing.html#typing.Set)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

the base failed them in a probe.

* **Type:**
  Tests and files set aside
