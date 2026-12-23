# mergeset.together

Several checks at the same time, each in a working copy of its own.

A search waits for one check before it chooses the next. When the machine can run more
than one, the sets a search may need next are known (`culpa.ahead`), and
[`run_together()`](#mergeset.together.run_together) runs them side by side. The checks run in threads, since each one is
a program that this process only waits for.

An interrupt reaches the main thread only, so it is passed on: every check still running
is ended, with the programs it started, before the interrupt goes up
([`mergeset.validation.ended_by()`](mergeset.validation.html.md#mergeset.validation.ended_by)).

```pycon
>>> dict(run_together(str.upper, ["a", "b", "c"], at_once=2)) == {"a": "A", "b": "B", "c": "C"}
True
```

### Functions

| [`run_together`](#mergeset.together.run_together)(run, asked, \*, at_once)   | `(question, run(question))` for each of `asked`, as they finish.   |
|------------------------------------------------------------------------------------------|--------------------------------------------------------------------|

### mergeset.together.run_together(run, asked, `*`, at_once)

`(question, run(question))` for each of `asked`, as they finish.

At most `at_once` run at the same time. When one raises, or the caller is
interrupted or stops reading, those not started never start, those running are ended,
and the generator returns only when they have: nothing is left behind. One more
interrupt while they are given time to end kills them. A `run` that starts its
programs other than through [`mergeset.validation.run_tree()`](mergeset.validation.html.md#mergeset.validation.run_tree) cannot be ended, and
is waited for.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[`Asked`, `Answer`]]
