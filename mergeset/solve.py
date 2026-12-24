"""The search: from expensive yes/no evaluations to maximal good sets.

The search now lives in `culpa <https://github.com/i2mint/culpa>`_ (``culpa.search``),
extracted from this module so that other tools (localising breakages after a bulk
code migration, for one) can use it without mergeset. This module re-exports it
under the names mergeset has always used; nothing in it knows about git, and the
one mergeset-specific hint it used to read (the changes a failed merge names) is
now :attr:`mergeset.base.Evaluation.suspects`, which the generic search reads.

Vocabulary (standard in the MUS/MSS literature): a **conflict** is a minimal bad
set (an MUS); a **maximal good set** cannot be grown (an MSS); by Reiter's
hitting-set duality, the complement of a maximal good set is a minimal hitting
set of the conflicts.
"""

import math
from functools import partial, wraps
from typing import AbstractSet, Callable, Mapping, Optional, Union

from culpa.search import (
    SHRINKS,
    Evaluate,
    SearchState,
    combine_components,
    confirm_conflict,
    find_maximal_good_sets,
    halve_first,
    independent_components,
    minimal_hitting_sets,
    ordered,
    quickxplain,
    shrink_linear,
)
from culpa.rounds import two_round_split
from culpa.split import Split, split_culprits

#: How many changes a search must have found failing alone before it splits. One broken
#: change says little about the others; after two, splitting costs no more runs than going
#: one at a time when few are broken, and drops fewer changes that need another (#127).
SPLIT_AFTER = 2

#: How ``split_failures=`` names a strategy: the default, on, off, or a function.
SplitFailures = Union[None, bool, Callable[..., Split]]


def as_split(
    split_failures: SplitFailures,
    *,
    default: bool = True,
    risk: Optional[Mapping[str, Optional[float]]] = None,
    whole: AbstractSet[str] = frozenset(),
    in_batches: bool = False,
) -> Optional[Callable[..., Split]]:
    """The strategy ``split_failures`` asks for, or ``None`` for no splitting.

    ``default`` is what ``None`` stands for. On (``True``) is
    :func:`~culpa.split.split_culprits`, or :func:`~culpa.rounds.two_round_split` when
    ``in_batches`` says the search runs several sets at once: it runs each of its two
    rounds as one batch, for fewer waits and more runs. ``risk`` (``change ->
    probability that it is broken``) is handed to the strategy when it says anything,
    unless the strategy is
    a :func:`functools.partial` that already has one. A failing set holding
    a change of ``whole`` is left in one piece: changes that rewrite tests, whose
    absence from a pool changes what judges the others.

    >>> as_split(None) is split_culprits, as_split(None, default=False), as_split(False)
    (True, None, None)
    >>> as_split(True, in_batches=True) is two_round_split
    True
    >>> as_split('yes')
    Traceback (most recent call last):
    ...
    TypeError: split_failures is 'yes': give None, True, False or a function called like culpa.split_culprits.
    """
    if split_failures is None:
        split_failures = default
    if split_failures is False:
        return None
    on = two_round_split if in_batches else split_culprits
    strategy = on if split_failures is True else split_failures
    if not callable(strategy):
        raise TypeError(
            f"split_failures is {split_failures!r}: give None, True, False or a "
            "function called like culpa.split_culprits."
        )
    known = {
        change: min(max(value, 0.0), 1.0)
        for change, value in (risk or {}).items()
        if value is not None and not math.isnan(value)
    }
    if known and "risk" not in getattr(strategy, "keywords", {}):
        strategy = partial(strategy, risk=known)
    if not whole:
        return strategy

    @wraps(strategy)  # its parameters show through: `evaluate_many`, for one
    def split_unless_whole(items, evaluate, **options) -> Split:
        if not whole.isdisjoint(items):
            return Split()  # found nothing: the search shrinks the set instead
        return strategy(items, evaluate, **options)

    return split_unless_whole


__all__ = [
    "SHRINKS",
    "SPLIT_AFTER",
    "Evaluate",
    "SearchState",
    "SplitFailures",
    "as_split",
    "combine_components",
    "confirm_conflict",
    "find_maximal_good_sets",
    "halve_first",
    "independent_components",
    "minimal_hitting_sets",
    "ordered",
    "quickxplain",
    "shrink_linear",
    "split_culprits",
    "two_round_split",
]
