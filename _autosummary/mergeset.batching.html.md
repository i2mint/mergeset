# mergeset.batching

How many changes to search together, given how often integration fails.

Searching a large candidate set in one go is cheap while failures are rare: up to about
5%, the cheapest or close to it (integration failures were measured at 0.7%,
i2mint/mergeset#70). As the failure rate *p* grows, most runs of a large set fail and have
to be split, so smaller batches cost less: about `1/sqrt(p)` changes each (Dorfman
pooling), and one at a time past the break-even (i2mint/mergeset#73). A set searched
alone, so small that at most one of its changes is expected to fail, costs less whole than
in batches up to a rate of about a third. Beside other components, whose answers are
checked together in any case (but for `component_local`), it costs up to about a tenth
more when changes fail one by one, and less when they fail in pairs.

That arithmetic counts runs, as if a failing run cost what a passing one does. With
`analyze(fail_first=True)` a failing set usually stops in its first predicted tests,
so a failed attempt at the whole set is cheap, and the whole pending set first
(`batch_size=None`, no cap from the caller) is the better bet; split only where
failing runs still cost about as much as passing ones.

The rule lives in `culpa.batching` and is re-exported here.

### Functions

| [`batch_size_for`](#mergeset.batching.batch_size_for)(failure_rate, \*[, n])              | The batch size for a failure rate; `None` means do not split.     |
|-----------------------------------------------------------------------------------------------------|-------------------------------------------------------------------|
| [`check_batch_size`](#mergeset.batching.check_batch_size)(batch_size, \*[, failure_rate])   | Refuse a bad `batch_size` or `failure_rate` before anything runs. |
| [`split_into_batches`](#mergeset.batching.split_into_batches)(groups, size, \*[, depends_on]) | Cut each group into batches of at most `size` changes.            |

### mergeset.batching.batch_size_for(failure_rate, `*`, n=None)

The batch size for a failure rate; `None` means do not split.

`n` is the size of the one group to be cut: of a component, when each is cut on its
own, not of all of them together. Left out, the group is taken to be large.

```pycon
>>> [batch_size_for(p) for p in (0, 0.01, 0.05, 0.1, 0.2, 0.3, 0.9)]
[None, None, 4, 3, 2, 1, 1]
>>> [batch_size_for(0.1, n=n) for n in (3, 10, 11, 30)]
[None, None, 3, 3]
>>> batch_size_for(0.4, n=2), batch_size_for(0.4, n=3)
(None, 1)
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]

### mergeset.batching.check_batch_size(batch_size, `*`, failure_rate=None)

Refuse a bad `batch_size` or `failure_rate` before anything runs.

```pycon
>>> check_batch_size(0)
Traceback (most recent call last):
...
ValueError: batch_size is None, 'auto' or a positive integer, not 0.
```

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.batching.split_into_batches(groups, size, `*`, depends_on=None)

Cut each group into batches of at most `size` changes.

A stack (`depends_on` maps a change to the one it sits on) is never cut,
so a stack longer than `size` makes one larger batch.

```pycon
>>> [set_key(b) for b in split_into_batches([frozenset('abcde')], 2)]
[('a', 'b'), ('c', 'd'), ('e',)]
>>> stack = {'c': 'b', 'b': 'a'}
>>> [set_key(b) for b in split_into_batches([frozenset('abcd')], 2, depends_on=stack)]
[('a', 'b', 'c'), ('d',)]
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]
