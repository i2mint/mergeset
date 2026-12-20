"""What an evaluation costs — per validation tier, and per change.

Until now ``mergeset`` treated every evaluation as costing the same: one suite
run. That is true only while there is one suite. As soon as validation is
*tiered* — a fast unit run, then a slow end-to-end run needing containers, a
database and a browser — the search is choosing between evaluations that differ
by two orders of magnitude, and it cannot choose well while it is told they are
the same.

So cost becomes an **input**, on the same footing as the changes and the base.
It is one keyword argument, and its default is measured rather than declared:
the evaluation log already records the wall-clock duration of everything that
has ever been run, so :func:`cost_from_log` reads back data the package has been
storing all along.

**A cost model over CI timings has at least two regimes, because caching is what
makes CI affordable.** On a real run the base check — the empty set, evaluated
before anything else — took 51.2 s, while the nine candidate sets took 27.2 to
37.2 s. The base check is not a small candidate set: it is the first evaluation,
so it is the one that always pays the cold dependency install that every later
evaluation skips through a fingerprinted setup stage. It sits at the extreme of
the independent variable (size 0) *and* is the slowest run, which is exactly the
shape that dominates a linear fit: fit one line through both regimes and the
slope comes out **negative**, i.e. the model concludes that adding changes makes
validation faster. Budgets survive that, because the residual is enormous.
Ordering does not — and a wrong budget is visible where a wrong order is not.

Hence :meth:`MeasuredCost.central`: the slope is fitted on the body only, the
empty set is priced from its own regime instead of being extrapolated, and a
negative fitted slope degrades to the mean because adding a change cannot make
validation faster.

Two estimates, not one, because they answer different questions:

- :meth:`~MeasuredCost.estimate` — the central estimate, used for **ordering**.
- :meth:`~MeasuredCost.pessimistic` — plus the worst residual against that same
  model, used for **budget admission**, because overrunning a budget is a worse
  failure than deferring one evaluation. What it carries is the spread *within*
  a regime — an install that ran because the lockfile moved, a slow runner — and
  never a stand-in for a regime that should have been separated. The expensive
  regime is priced where it occurs and reserved explicitly instead; see
  ``mergeset.tiers._runs_allowed``.

Held as a hypothesis rather than a law: on the only data available the body was
remarkably **flat** — sd 3.1 s across set sizes 1 to 13, against a 27 s floor —
so set size may barely predict cost at all, and the slope may be modelling
noise. Nine points on one repository is not enough to drop it (a validator that
selects tests per change would genuinely have a slope), but it is enough to say
that the reserve is load-bearing and the fit is not yet demonstrated to be.

The cost model lives in ``culpa.cost`` and is re-exported here.
"""

from culpa.cost import (
    UNMEASURED_TIER_SECONDS,
    CostModel,
    MeasuredCost,
    Seconds,
    cost_from_log,
    set_cost,
)

__all__ = [
    "UNMEASURED_TIER_SECONDS",
    "CostModel",
    "MeasuredCost",
    "Seconds",
    "cost_from_log",
    "set_cost",
]
