"""``show-log`` knows a test rewrite explains a pair (i2mint/mergeset#88)."""

import pytest

from mergeset.base import Evaluation, OracleGuard, Verdict
from mergeset.cli import show_log
from mergeset.log import EvaluationLog


def _log(path, guard):
    log = EvaluationLog(str(path))
    log.record(Evaluation(frozenset("b"), Verdict.FAIL))
    log.record(Evaluation(frozenset("bc"), Verdict.PASS, oracle_guard=guard))
    return str(path)


@pytest.mark.parametrize("record", ["restored", "skipped"])
def test_a_rewrite_is_not_shown_as_a_violation(tmp_path, record):
    guard = OracleGuard(**{record: {"c": ("tests/test_x.py",)}})
    path = _log(tmp_path / "log.jsonl", guard)
    assert "monotonicity violation" not in show_log(log_path=path)
    assert "monotonicity violations: 0" in show_log(log_path=path, stats=True)


def test_without_a_rewrite_it_still_is(tmp_path):
    path = _log(tmp_path / "log.jsonl", None)
    assert "monotonicity violation:" in show_log(log_path=path)
    assert "monotonicity violations: 1" in show_log(log_path=path, stats=True)
