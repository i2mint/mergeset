"""``analyze(shrink=)`` chooses how a failing set is narrowed (#74)."""

from mergeset import analyze
from mergeset.base import Change
from mergeset.solve import quickxplain
from mergeset.validation import command_validation


def test_analyze_uses_the_strategy_it_is_given(repo, tmp_path):
    asked = []

    def spy(evaluate, candidates, **kwargs):
        asked.append(sorted(candidates))
        return quickxplain(evaluate, candidates, **kwargs)

    analyze(
        repo,
        [Change(id="a", head="main", base="main")],
        base="main",
        validate=command_validation("false"),
        check_base=False,
        log_path=str(tmp_path / "log"),
        shrink=spy,
    )
    assert asked[0] == ["a"]
