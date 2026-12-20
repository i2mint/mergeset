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

__all__ = [
    "SHRINKS",
    "Evaluate",
    "SearchState",
    "combine_components",
    "confirm_conflict",
    "find_maximal_good_sets",
    "halve_first",
    "independent_components",
    "minimal_hitting_sets",
    "ordered",
    "quickxplain",
    "shrink_linear",
]
