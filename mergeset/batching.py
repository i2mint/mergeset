"""How many changes to search together, given how often integration fails.

Searching a large candidate set in one go is cheap while failures are rare: up to about
5%, the cheapest or close to it (integration failures were measured at 0.7%,
i2mint/mergeset#70). As the failure rate *p* grows, most runs of a large set fail and have
to be split, so smaller batches cost less: about ``1/sqrt(p)`` changes each (Dorfman
pooling), and one at a time past the break-even (i2mint/mergeset#73). A set searched
alone, so small that at most one of its changes is expected to fail, costs less whole than
in batches up to a rate of about a third. Beside other components, whose answers are
checked together in any case (but for ``component_local``), it costs up to about a tenth
more when changes fail one by one, and less when they fail in pairs.

That arithmetic counts runs, as if a failing run cost what a passing one does. With
``analyze(fail_first=True)`` a failing set usually stops in its first predicted tests,
so a failed attempt at the whole set is cheap, and the whole pending set first
(``batch_size=None``, no cap from the caller) is the better bet; split only where
failing runs still cost about as much as passing ones.

The rule lives in ``culpa.batching`` and is re-exported here.
"""

from culpa.batching import (
    AUTO,
    MIN_CHANGES_MEASURED,
    ONE_BY_ONE_RATE,
    WHOLE_SET_RATE,
    BatchSize,
    batch_size_for,
    check_batch_size,
    split_into_batches,
)

__all__ = [
    "AUTO",
    "MIN_CHANGES_MEASURED",
    "ONE_BY_ONE_RATE",
    "WHOLE_SET_RATE",
    "BatchSize",
    "batch_size_for",
    "check_batch_size",
    "split_into_batches",
]
