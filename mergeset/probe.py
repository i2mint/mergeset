"""The fail-first probe: run the checks likeliest to fail before a set's full validation.

A full validation can spend most of an hour on builds before it reaches the test that
fails. With ``analyze(fail_first=True)`` each set the search asks about is first run
through a *probe*: the validator's ``rerun`` (:func:`mergeset.validation.rerun_validation`)
restricted to the tests and files the failure history predicts
(:class:`mergeset.history.FailureHistory`), plus any cheap stage that failed before.

- The probe **fails** the set: the probe is run once on the base too (once per distinct
  probe); when the base passes it, the set's failure is the set's, and it is the
  answer, recorded like any FAIL (so a culprit search goes on with probes too, and the
  history learns from it). When the base fails it as well, the probe cannot tell the
  set from the base (a test that needs a build the probe skipped, a broken environment):
  that probe is set aside for the run and the full validation answers.
- The probe **passes**: the set gets the full validation, as without a probe.

A probe FAIL is a FAIL of the full check (the full check runs the same tests on the
same tree), which is why it can stand for it; a probe PASS is no answer at all. Each
conflict is still confirmed with a real full run (``confirm_conflicts``) before it is
recorded, so a probe never decides a conflict on its own.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Callable, Dict, List, Mapping, Optional, Set

from mergeset.base import ChangeId, ChangeSet, Evaluation, Stage, Verdict, set_key
from mergeset.history import FailureHistory, Prediction
from mergeset.validation import fingerprint_of, rerun_validation

Evaluate = Callable[[ChangeSet], Evaluation]


@dataclass
class Probing:
    """An oracle that probes before it runs the full check; it counts what it did.

    ``full`` is the full check; ``oracle_for(validator)`` builds an oracle merging a
    set and running ``validator`` on it; ``files_of(subset)`` the files the set's
    changes touch.

    >>> from mergeset.base import ValidationOutcome
    >>> from mergeset.history import FailureHistory
    >>> def full(s):
    ...     return Evaluation(s, Verdict.FAIL if 'b' in s else Verdict.PASS)
    >>> p = Probing(full, validate=None, history=FailureHistory(),
    ...             oracle_for=lambda v: full, files_of=lambda s: set())
    >>> p(frozenset('ab')).verdict.value, p.runs
    ('fail', 0)
    """

    full: Evaluate
    validate: Optional[Callable]
    history: FailureHistory
    oracle_for: Callable[[Callable], Evaluate]
    files_of: Callable[[ChangeSet], Set[str]]
    heads: Mapping[ChangeId, str] = field(default_factory=dict)
    on_event: Callable[[str, dict], None] = lambda name, payload: None
    #: Probe runs, base probes included.
    runs: int = 0
    #: Sets a probe failed (each one a full run not paid).
    caught: int = 0
    #: Sets a probe passed, then the full check failed (the history missed).
    missed: int = 0
    seconds: float = 0.0
    #: Probes set aside because the base failed them too.
    unusable: Set[str] = field(default_factory=set)
    _oracles: Dict[str, Evaluate] = field(default_factory=dict)
    _base: Dict[str, Evaluation] = field(default_factory=dict)
    caught_seconds: List[float] = field(default_factory=list)

    def predict(self, subset: ChangeSet) -> Prediction:
        """What the probe for ``subset`` would run."""
        return self.history.predict(
            changes=subset, files=self.files_of(subset), heads=self.heads
        )

    def _run(self, oracle: Evaluate, subset: ChangeSet) -> Evaluation:
        began = time.time()
        result = oracle(subset)
        self.runs += 1
        self.seconds += time.time() - began
        return result

    def __call__(self, subset: ChangeSet) -> Evaluation:
        if not subset:
            return self.full(subset)  # the base is always judged in full
        prediction = self.predict(subset)
        check = (
            rerun_validation(
                self.validate,
                tests={s: v.get("tests", ()) for s, v in prediction.by_stage.items()},
                files={s: v.get("files", ()) for s, v in prediction.by_stage.items()},
                stages=prediction.stages,
            )
            if prediction
            else None
        )
        key = fingerprint_of(check) if check is not None else None
        if check is None or key is None or key in self.unusable:
            return self.full(subset)
        oracle = self._oracles.get(key)
        if oracle is None:
            oracle = self._oracles[key] = self.oracle_for(check)
        began = time.time()
        result = self._run(oracle, subset)
        if result.verdict is Verdict.FAIL:
            if result.stage is Stage.MERGE:
                return result  # it does not merge: no check would say otherwise
            base = self._base.get(key)
            if base is None:
                base = self._base[key] = self._run(oracle, frozenset())
            if base.verdict is Verdict.PASS:
                self.caught += 1
                self.caught_seconds.append(time.time() - began)
                named = list(prediction.tests) + list(prediction.files)
                self.on_event(
                    "probe_failed",
                    {"subset": set_key(subset), "checks": named, "stages": list(prediction.stages)},
                )
                return replace(
                    result,
                    note=f"fail-first probe ({len(named)} predicted checks"
                    + (f", stages {', '.join(prediction.stages)}" if prediction.stages else "")
                    + ")",
                )
            self.unusable.add(key)
            self.on_event("probe_unusable", {"subset": set_key(subset)})
        self.on_event(
            "probe_passed" if result.verdict is Verdict.PASS else "probe_inconclusive",
            {"subset": set_key(subset)},
        )
        answer = self.full(subset)
        if result.verdict is Verdict.PASS and answer.verdict is Verdict.FAIL:
            self.missed += 1
        return answer

    def notes(self) -> List[str]:
        """What the probe did, for the report."""
        if not self.runs:
            return []
        text = (
            f"Fail-first: {self.runs} probe runs ({self.seconds:.0f} s) ran the checks "
            f"the failure history predicts before the full check; {self.caught} sets "
            "failed there without a full run"
        )
        if self.caught_seconds:
            text += f" (a median of {sorted(self.caught_seconds)[len(self.caught_seconds) // 2]:.0f} s each)"
        if self.missed:
            text += f"; {self.missed} passed the probe and failed the full check"
        if self.unusable:
            text += (
                f"; {len(self.unusable)} probes also failed on the base and were set "
                "aside (a check that needs a step the probe skips)"
            )
        return [text + "."]
