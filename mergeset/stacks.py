"""Stacked changes: when the candidates are not independent.

A pull request opened against another pull request's branch already *contains*
it. That single fact breaks the assumption that any subset of the candidates is
a meaningful thing to evaluate, and it breaks it in three places at once:

- **Validity.** Asking for ``{616}`` when 616 is stacked on 604 on 587 really
  means ``{587, 604, 616}``. A valid set must be **downward-closed** under the
  parent relation. Note "downward-closed in a forest", not "a prefix of a
  chain": stacks branch, so two changes can be siblings on the same parent.
- **Cost.** Merging a stack's tip brings every ancestor with it, so merging the
  ancestors explicitly is wasted work and can perturb merge order. Reduce a set
  to its **tips** before merging.
- **Weight.** Dropping a change drops its whole descendant cone. Weighting
  changes independently lets a hitting set cheerfully discard thousands of lines
  while believing it discarded one small PR.

Discovering the relation is :func:`mergeset.sources.detect_stacks`; acting on it
is here. The dependency map is always ``child -> parent``.

The functions live in ``culpa.prereq`` (prerequisites between items, in general)
and are re-exported here.
"""

from culpa.prereq import (
    Dependencies,
    ancestors,
    close_down,
    close_up,
    cone_weights,
    count_closed_subsets,
    descendants,
    largest_closed_subset,
    stack_roots,
    tips,
)

__all__ = [
    "Dependencies",
    "ancestors",
    "close_down",
    "close_up",
    "cone_weights",
    "count_closed_subsets",
    "descendants",
    "largest_closed_subset",
    "stack_roots",
    "tips",
]
