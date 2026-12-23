"""The one rule for confirming a failure: rerun it for real, unless this run did not see it.

Shared by :func:`mergeset.analysis.analyze` (one stage, the screen) and
:mod:`mergeset.tiers` (a stage per tier), so the two cannot drift apart. It lives below
both: ``tiers`` imports ``analysis``.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Callable, Mapping, Sequence, Set, Tuple

from mergeset.base import ChangeSet, Evaluation, Verdict
from mergeset.log import EvaluationLog


def confirming_run(
    stages: Sequence[Tuple[EvaluationLog, Callable[[ChangeSet], Evaluation]]],
    ran: Mapping[str, Set[ChangeSet]],
) -> Callable[[ChangeSet], Evaluation]:
    """The ``confirm`` oracle of a tier's search: a real run of its chain.

    The one confirm rule of the package: :func:`mergeset.analyze` uses it with the screen
    as the only stage (i2mint/mergeset#76, #96), :func:`mergeset.tiers.analyze_tiered`
    with a stage per tier. The chain is walked cheapest first, as
    :func:`_confirming_chain` does, and stops at the first FAIL. The stage that
    failed the set is run again for real, and its row is recorded in its own log
    (it replaces the one it contradicts, the log reading the most recent exact row).
    A stage that passed the set keeps its exact PASS, and one whose FAIL this run did
    not see for real (``ran``) is not run again: the run that made it confirmed or
    adopted it, so a rerun over an old log stays free (but one it only guessed at,
    :attr:`mergeset.base.Evaluation.guessed`, is run). A stage with no exact answer
    is run, as the chain would.

    ``stages`` pairs each tier's log with its oracle, in tier order, and is read when
    called, so it holds every tier entered so far. ``ran`` maps tier names (in the
    same order) to the sets this run really evaluated. A result that spent nothing
    of the deepest tier's runs is marked cached, so the search's budget counts only
    what that tier paid for. With three or more tiers a middle tier with no exact
    answer for the set is run (as the chain would), and that run is not counted
    against any budget.
    """
    names = list(ran)

    def confirm(subset: ChangeSet) -> Evaluation:
        log = stages[-1][0]
        before = len(log.rows)
        for (own_log, oracle), name in zip(stages, names):
            known = own_log.known(subset)
            unseen = subset not in ran[name] and not (
                known.exact and known.exact.guessed
            )
            if known.verdict is Verdict.FAIL and unseen:
                result = known.answer(subset)
            elif known.exact is not None and known.verdict is Verdict.PASS:
                result = known.answer(subset)
            else:
                result = own_log.record(oracle(subset))
            if result.verdict is not Verdict.PASS:
                break
        if len(log.rows) == before:
            result = replace(result, cached=True)
        return result

    return confirm
