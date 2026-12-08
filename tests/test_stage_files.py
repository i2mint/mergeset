"""Narrowing a stage uses the files *it* named (i2mint/mergeset#81)."""

import sys

from mergeset.base import StageRun, ValidationOutcome
from mergeset.validation import ValidationStage, staged_validation


def _python(code):
    return f'"{sys.executable}" -c "{code}"'


def _stages():
    def failing(path):
        return _python(f"print('FAILED {path}::t'); raise SystemExit(1)")

    return staged_validation(
        [
            ValidationStage("lint", failing("lint.py"), required=False),
            ValidationStage("test", failing("test_a.py"), narrow="echo {files}"),
        ]
    )


def test_each_stage_keeps_its_own_failing_files(tmp_path):
    validate = _stages()
    outcome = validate(str(tmp_path))
    assert [run.failing_files for run in outcome.stages] == [
        ("lint.py",),
        ("test_a.py",),
    ]
    assert ValidationOutcome.from_jdict(outcome.to_jdict()).stages == outcome.stages
    narrowed = validate.narrow(outcome)(str(tmp_path))
    assert "test_a.py" in narrowed.stdout_tail
    assert "lint.py" not in narrowed.stdout_tail


def test_an_old_row_still_narrows_on_the_outcome_s_files(tmp_path):
    validate = _stages()
    old = ValidationOutcome(
        ok=False,
        failing_files=["old.py"],
        stages=[StageRun("lint", returncode=1), StageRun("test", returncode=1)],
    )
    assert "old.py" in validate.narrow(old)(str(tmp_path)).stdout_tail
