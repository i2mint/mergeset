"""The fail-first probe: run the checks likeliest to fail before a set's full validation.

A full validation can spend most of an hour on builds before it reaches the test that
fails. With ``analyze(fail_first=True)`` each set the search asks about, and the full
check has not judged, is first run through a *probe*: the validator's ``rerun``
(:func:`mergeset.validation.rerun_validation`) restricted to the tests and files the
failure history predicts (:class:`mergeset.history.FailureHistory`), plus any cheap
stage that failed before.

The probe only **steers the search**; it never decides a conflict:

- Its FAILs are kept in a log of their own, never in the full check's log, so a later
  run without the probe, or with another history, never inherits them.
- A probe FAIL counts only when the probe also passes on the base (once per distinct
  probe) and the run names one of the predicted tests or files as failing, or a whole
  stage it ran unnarrowed failed. A runner that found no such test, a missing file, a
  failure the base shares: all are inconclusive, and the full check answers.
- Every conflict the search records is confirmed by a real run of the **full** check
  (``confirm_conflicts``), so a probe that fails a good set costs runs, never a wrong
  plan. A PASS always comes from the full check.

Only paths that exist on the base and that no change in the set deletes are probed (a
probe of a deleted test fails for want of the file), and a test the base fails in a
probe is set aside for the rest of the run.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Callable, Collection, Dict, List, Mapping, Optional, Set

from mergeset.base import (
    ChangeId,
    ChangeSet,
    Evaluation,
    Stage,
    ValidationOutcome,
    Verdict,
    set_key,
)
from mergeset.history import FailureHistory, Prediction
from mergeset.validation import fingerprint_of, rerun_validation

Evaluate = Callable[[ChangeSet], Evaluation]


def _named_failures(outcome: Optional[ValidationOutcome]) -> Set[str]:
    """The tests and files a failed run named, stage prefixes stripped, files of test ids added.

    >>> sorted(_named_failures(ValidationOutcome(False, failing_tests=['gate: t/a.py::x'],
    ...                                           failing_files=['t/b.test.ts'])))
    ['t/a.py', 't/a.py::x', 't/b.test.ts']
    """
    if outcome is None:
        return set()
    named = set(outcome.failing_files)
    for test in outcome.failing_tests:
        head, sep, rest = test.partition(": ")
        name = rest if sep and " " not in head and "/" not in head else test
        if name.startswith("<"):
            continue
        named.add(name)
        named.add(name.split("::", 1)[0])
    return named


def _whole_stage_failed(outcome: ValidationOutcome, narrowed: Collection[str]) -> bool:
    """Whether the run stopped in a stage the probe ran whole (as the full check runs it)."""
    if not outcome.stages:
        return False
    last = outcome.stages[-1]
    return last.returncode not in (0, None) and last.name not in narrowed


@dataclass
class Probing:
    """An oracle that probes before it runs the full check; it counts what it did.

    ``full`` is the full check, already answering from its log; ``probe_log`` is the
    probes' own (pinned) log; ``oracle_for(validator)`` builds an oracle merging a set
    and running ``validator`` on it; ``files_of(subset)`` the files the set's changes
    touch; ``present(subset)`` says whether a path exists on the base and survives the
    set (default: every path does).

    >>> from mergeset.log import EvaluationLog, MemoryLines
    >>> def full(s):
    ...     return Evaluation(s, Verdict.FAIL if 'b' in s else Verdict.PASS)
    >>> p = Probing(full, probe_log=EvaluationLog(MemoryLines()), validate=None,
    ...             history=FailureHistory(), oracle_for=lambda v: full,
    ...             files_of=lambda s: set())
    >>> p(frozenset('ab')).verdict.value, p.runs
    ('fail', 0)
    """

    full: Evaluate
    probe_log: object
    validate: Optional[Callable]
    history: FailureHistory
    oracle_for: Callable[[Callable], Evaluate]
    files_of: Callable[[ChangeSet], Set[str]]
    present: Callable[[ChangeSet], Callable[[str], bool]] = lambda subset: (
        lambda path: True
    )
    heads: Mapping[ChangeId, str] = field(default_factory=dict)
    on_event: Callable[[str, dict], None] = lambda name, payload: None
    #: Probe runs, base probes included.
    runs: int = 0
    #: Distinct sets a probe failed.
    caught: Set[ChangeSet] = field(default_factory=set)
    #: Sets a probe passed, then the full check failed (the history missed).
    missed: int = 0
    #: Probes whose FAIL was not taken (inconclusive), each a full run after it.
    inconclusive: int = 0
    seconds: float = 0.0
    #: Tests and files set aside: the base failed them in a probe.
    set_aside: Set[str] = field(default_factory=set)
    caught_seconds: List[float] = field(default_factory=list)
    #: Full-check failures learned during the search (see :meth:`_full`).
    _learned: int = 0
    _oracles: Dict[str, Evaluate] = field(default_factory=dict)
    _base: Dict[str, Evaluation] = field(default_factory=dict)

    def predict(self, subset: ChangeSet) -> Prediction:
        """What the probe for ``subset`` would run: predicted, present, not set aside."""
        exists = self.present(subset)
        prediction = self.history.predict(
            changes=subset, files=self.files_of(subset), heads=self.heads
        )
        keep = lambda name: (  # noqa: E731
            name not in self.set_aside
            and name.split("::", 1)[0] not in self.set_aside
            and exists(name.split("::", 1)[0])
        )
        by_stage = {
            stage: {
                kind: tuple(sorted(n for n in names if keep(n)))
                for kind, names in kinds.items()
            }
            for stage, kinds in prediction.by_stage.items()
        }
        return replace(
            prediction,
            tests=tuple(sorted(t for t in prediction.tests if keep(t))),
            files=tuple(sorted(f for f in prediction.files if keep(f))),
            by_stage=by_stage,
        )

    def _full(self, subset: ChangeSet) -> Evaluation:
        """The full check; what it finds, the probes after it run first."""
        answer = self.full(subset)
        if not answer.cached:
            self.history.add(answer)
            if answer.verdict is Verdict.FAIL:
                self._learned += 1
        return answer

    def _run(self, oracle: Evaluate, subset: ChangeSet) -> Evaluation:
        began = time.time()
        result = oracle(subset)
        self.runs += 1
        self.seconds += time.time() - began
        return result

    def __call__(self, subset: ChangeSet) -> Evaluation:
        if not subset:
            return self._full(subset)  # the base is always judged in full
        known = self.probe_log.known(subset)
        if known.verdict is Verdict.FAIL:
            return known.answer(subset)  # a superset of a set a probe failed
        prediction = self.predict(subset)
        check = None
        if prediction:
            check = rerun_validation(
                self.validate,
                tests={s: v.get("tests", ()) for s, v in prediction.by_stage.items()},
                files={s: v.get("files", ()) for s, v in prediction.by_stage.items()},
                stages=prediction.stages,
            )
        key = fingerprint_of(check) if check is not None else None
        if key is None:
            return self._full(subset)
        oracle = self._oracles.get(key)
        if oracle is None:
            oracle = self._oracles[key] = self.oracle_for(check)
        began = time.time()
        result = self._run(oracle, subset)
        if result.verdict is Verdict.FAIL and result.stage is Stage.MERGE:
            return result  # it does not merge: no check would say otherwise
        if result.verdict is Verdict.FAIL and self._counts(
            result, prediction, check, key
        ):
            self.caught.add(frozenset(subset))
            self.caught_seconds.append(time.time() - began)
            self.on_event(
                "probe_failed",
                {
                    "subset": set_key(subset),
                    "checks": list(prediction.tests) + list(prediction.files),
                },
            )
            return self.probe_log.record(
                replace(result, note=f"fail-first probe {key}")
            )
        if result.verdict is not Verdict.PASS:
            self.inconclusive += 1
        self.on_event(
            "probe_passed" if result.verdict is Verdict.PASS else "probe_inconclusive",
            {"subset": set_key(subset)},
        )
        answer = self._full(subset)
        if result.verdict is Verdict.PASS and answer.verdict is Verdict.FAIL:
            self.missed += 1
        return answer

    def _counts(
        self, result: Evaluation, prediction: Prediction, check, key: str
    ) -> bool:
        """Whether a probe FAIL may stand for the set (see the module docstring)."""
        outcome = result.validation
        if outcome is None:
            return False
        narrowed = getattr(check, "narrowed_stages", ())
        targets = set(prediction.tests) | set(prediction.files)
        named = _named_failures(outcome)
        if not (named & targets or _whole_stage_failed(outcome, narrowed)):
            return False
        base = self._base.get(key)
        if base is None:
            base = self._base[key] = self._run(self._oracles[key], frozenset())
        if base.verdict is Verdict.PASS:
            return True
        # The base fails it too: what it names cannot tell a set from the base.
        on_base = _named_failures(base.validation) & targets
        self.set_aside |= on_base or targets
        self.on_event("probe_set_aside", {"checks": sorted(on_base or targets)})
        return False

    def notes(self) -> List[str]:
        """What the probe did, for the report."""
        if not self.runs:
            return []
        text = (
            f"Fail-first: {self.runs} probe runs ({self.seconds:.0f} s) ran the checks "
            f"the failure history predicts before the full check; {len(self.caught)} "
            "sets failed there, each without a full run (every conflict was still "
            "confirmed by the full check)"
        )
        if self.caught_seconds:
            middle = sorted(self.caught_seconds)[len(self.caught_seconds) // 2]
            text += f"; a failing probe took a median of {middle:.0f} s"
        if self.missed:
            text += f"; {self.missed} sets passed the probe and failed the full check"
        if self.inconclusive:
            text += f"; {self.inconclusive} probes failed without naming a predicted check, and the full check answered"
        if self._learned:
            text += (
                f"; {self._learned} full-check failures found during the search were "
                "probed first from then on"
            )
        if self.set_aside:
            text += (
                f"; {len(self.set_aside)} tests failed on the base too and were set "
                "aside"
            )
        return [text + "."]
