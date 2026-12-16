"""How many changes to search together, given how often integration fails.

Searching a large candidate set in one go is cheap while failures are rare. As
the failure rate *p* grows, most runs of a large set fail and have to be split,
so smaller batches cost less: about ``1/sqrt(p)`` changes each (Dorfman
pooling), and one at a time past the break-even (i2mint/mergeset#73).

That arithmetic counts runs, as if a failing run cost what a passing one does. With
``analyze(fail_first=True)`` a failing set usually stops in its first predicted tests,
so a failed attempt at the whole set is cheap, and the whole pending set first
(``batch_size=None``, no cap from the caller) is the better bet; split only where
failing runs still cost about as much as passing ones.
"""

import math
from collections.abc import Mapping, Sequence
from typing import List, Optional, Union

from mergeset.base import ChangeId, ChangeSet, set_key

#: ``batch_size`` value asking for the size to be derived from the failure rate.
AUTO = "auto"

#: From this failure rate on, a batch of one is the cheapest (simulation of
#: mergeset's own search, i2mint/mergeset#70).
ONE_BY_ONE_RATE = 0.3

#: Changes the log must have searched before ``'auto'`` believes its rate: a few
#: rows give any rate at all, and a high one means the costliest batch size.
MIN_CHANGES_MEASURED = 20

BatchSize = Union[None, int, str]


def batch_size_for(failure_rate: float) -> Optional[int]:
    """The batch size for a failure rate; ``None`` means do not split.

    >>> [batch_size_for(p) for p in (0, 0.01, 0.1, 0.2, 0.3, 0.9)]
    [None, 10, 3, 2, 1, 1]
    """
    if not 0 <= failure_rate <= 1:
        raise ValueError(f"A failure rate is between 0 and 1, not {failure_rate!r}.")
    if failure_rate == 0:
        return None
    if failure_rate >= ONE_BY_ONE_RATE:
        return 1
    return max(1, round(1 / math.sqrt(failure_rate)))


def check_batch_size(
    batch_size: BatchSize, *, failure_rate: Optional[float] = None
) -> None:
    """Refuse a bad ``batch_size`` or ``failure_rate`` before anything runs.

    >>> check_batch_size(0)
    Traceback (most recent call last):
    ...
    ValueError: batch_size is None, 'auto' or a positive integer, not 0.
    """
    if failure_rate is not None:
        if batch_size != AUTO:
            raise ValueError("failure_rate is only read with batch_size='auto'.")
        batch_size_for(failure_rate)
    if batch_size is None or batch_size == AUTO:
        return
    if (
        not isinstance(batch_size, int)
        or isinstance(batch_size, bool)
        or batch_size < 1
    ):
        raise ValueError(
            f"batch_size is None, 'auto' or a positive integer, not {batch_size!r}."
        )


def split_into_batches(
    groups: Sequence[ChangeSet],
    size: int,
    *,
    depends_on: Optional[Mapping[ChangeId, ChangeId]] = None,
) -> List[ChangeSet]:
    """Cut each group into batches of at most ``size`` changes.

    A stack (``depends_on`` maps a change to the one it sits on) is never cut,
    so a stack longer than ``size`` makes one larger batch.

    >>> [set_key(b) for b in split_into_batches([frozenset('abcde')], 2)]
    [('a', 'b'), ('c', 'd'), ('e',)]
    >>> stack = {'c': 'b', 'b': 'a'}
    >>> [set_key(b) for b in split_into_batches([frozenset('abcd')], 2, depends_on=stack)]
    [('a', 'b', 'c'), ('d',)]
    """
    parents = depends_on or {}

    def root(change: ChangeId) -> ChangeId:
        seen = {change}
        while change in parents and parents[change] not in seen:
            change = parents[change]
            seen.add(change)
        return change

    batches: List[ChangeSet] = []
    for group in groups:
        stacks: dict = {}
        for change in set_key(group):
            stacks.setdefault(root(change), []).append(change)
        batch: List[ChangeId] = []
        for stack in stacks.values():
            if batch and len(batch) + len(stack) > size:
                batches.append(frozenset(batch))
                batch = []
            batch.extend(stack)
        if batch:
            batches.append(frozenset(batch))
    return batches
