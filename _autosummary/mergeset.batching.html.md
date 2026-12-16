# mergeset.batching

How many changes to search together, given how often integration fails.

Searching a large candidate set in one go is cheap while failures are rare. As
the failure rate *p* grows, most runs of a large set fail and have to be split,
so smaller batches cost less: about `1/sqrt(p)` changes each (Dorfman
pooling), and one at a time past the break-even (i2mint/mergeset#73).

That arithmetic counts runs, as if a failing run cost what a passing one does. With
`analyze(fail_first=True)` a failing set usually stops in its first predicted tests,
so a failed attempt at the whole set is cheap, and the whole pending set first
(`batch_size=None`, no cap from the caller) is the better bet; split only where
failing runs still cost about as much as passing ones.

### Module Attributes

| [`AUTO`](#mergeset.batching.AUTO)                 | `batch_size` value asking for the size to be derived from the failure rate.                                          |
|-----------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------|
| [`ONE_BY_ONE_RATE`](#mergeset.batching.ONE_BY_ONE_RATE)      | From this failure rate on, a batch of one is the cheapest (simulation of mergeset's own search, i2mint/mergeset#70). |
| [`MIN_CHANGES_MEASURED`](#mergeset.batching.MIN_CHANGES_MEASURED) | a few rows give any rate at all, and a high one means the costliest batch size.                                      |

### Functions

| [`batch_size_for`](#mergeset.batching.batch_size_for)(failure_rate)                       | The batch size for a failure rate; `None` means do not split.     |
|-----------------------------------------------------------------------------------------------------|-------------------------------------------------------------------|
| [`check_batch_size`](#mergeset.batching.check_batch_size)(batch_size, \*[, failure_rate])   | Refuse a bad `batch_size` or `failure_rate` before anything runs. |
| [`split_into_batches`](#mergeset.batching.split_into_batches)(groups, size, \*[, depends_on]) | Cut each group into batches of at most `size` changes.            |

### mergeset.batching.AUTO *= 'auto'*

`batch_size` value asking for the size to be derived from the failure rate.

### mergeset.batching.MIN_CHANGES_MEASURED *= 20*

a few
rows give any rate at all, and a high one means the costliest batch size.

* **Type:**
  Changes the log must have searched before `'auto'` believes its rate

### mergeset.batching.ONE_BY_ONE_RATE *= 0.3*

From this failure rate on, a batch of one is the cheapest (simulation of
mergeset’s own search, i2mint/mergeset#70).

### mergeset.batching.batch_size_for(failure_rate)

The batch size for a failure rate; `None` means do not split.

```pycon
>>> [batch_size_for(p) for p in (0, 0.01, 0.1, 0.2, 0.3, 0.9)]
[None, 10, 3, 2, 1, 1]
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
