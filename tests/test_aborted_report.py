"""A run that aborted says so: header, banner, log rows, exit status (#53).

When a search met an ERROR (a resolver that timed out, ADR 0036) the report said
"partial (budget reached)", the CLI exited 0 and the log table showed
"conflict: <files>" for a row that decided nothing.
"""

import io

import pytest

import mergeset.cli as cli
from mergeset.analysis import analyze
from mergeset.base import Change, Evaluation, Verdict
from mergeset.report import html_report, markdown_report
from mergeset.validation import command_validation
from conftest import py_command

_PASS = "raise SystemExit(0)\n"


def _raising(worktree, files):
    raise TimeoutError("resolver timed out")


@pytest.fixture
def aborted(repo, tmp_path):
    return analyze(
        repo,
        [Change(id=n, head=n, base="main") for n in ("feat-a", "feat-c")],
        base="main",
        validate=command_validation(py_command(tmp_path, "pass", _PASS)),
        resolver=_raising,
        pairwise_preoracle=False,
        decompose=False,
        use_ci_status=False,
    )


def test_the_analysis_knows_it_aborted(aborted):
    assert "TimeoutError" in aborted.aborted


def test_the_header_and_banner_say_aborted_not_budget(aborted):
    text = markdown_report(aborted)
    header = text.splitlines()[2]
    assert "ABORTED" in header and "budget" not in header
    assert "> **Aborted:**" in text and "TimeoutError" in text
    assert "this is not a finding" in text


def test_a_clean_run_is_not_called_aborted(repo, tmp_path):
    clean = analyze(
        repo,
        [Change(id=n, head=n, base="main") for n in ("feat-b", "feat-d")],
        base="main",
        validate=command_validation(py_command(tmp_path, "pass", _PASS)),
        pairwise_preoracle=False,
        decompose=False,
        use_ci_status=False,
    )
    assert clean.aborted is None
    assert "ABORTED" not in markdown_report(clean)


def test_the_log_table_shows_the_error_not_a_conflict(aborted):
    from mergeset.report import _log_table

    table = "\n".join(_log_table(aborted.log))
    (row,) = [line for line in table.splitlines() if "| error |" in line]
    assert "TimeoutError" in row and "conflict:" not in row
    assert "asked again" in table


def test_the_html_data_carries_the_abort(aborted):
    page = html_report(aborted)
    assert '"aborted": "' in page and "TimeoutError" in page


def test_the_cli_exits_3_on_an_abort_and_0_otherwise(repo, tmp_path, monkeypatch):
    real = cli._analyze
    resolver = {"fn": _raising}

    def patched(repo_, changes, **kwargs):
        kwargs["resolver"] = resolver["fn"]
        return real(repo_, changes, **kwargs)

    monkeypatch.setattr(cli, "_analyze", patched)
    argv = [
        "branches",
        "feat-a",
        "feat-c",
        "--repo",
        repo,
        "--base",
        "main",
        "--validate-command",
        py_command(tmp_path, "pass", _PASS),
        "--no-pairwise",
        "--no-decompose",
        "--report-dir",
        str(tmp_path / "reports"),
    ]
    out = io.StringIO()
    import contextlib

    with contextlib.redirect_stdout(out):
        code = cli.main(argv)
    assert code == cli.EXIT_ABORTED == 3
    assert "ABORTED" in out.getvalue()

    # A run that does not abort exits 0.
    resolver["fn"] = None
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(argv)
    assert code == 0 and "ABORTED" not in out.getvalue()


def test_a_deep_tier_abort_does_not_disown_the_screens_answer(
    repo, tmp_path, monkeypatch
):
    """Review of #57: the banner called a finished screen's plans 'not an answer'."""
    import mergeset.tiers as tiers_module
    from mergeset.solve import SearchState
    from mergeset.tiers import Tier, analyze_tiered

    def deep_search_aborts(*args, **kwargs):
        # `tiers` runs a search only for the confirm tiers; the screen's is
        # `analyze`'s own.
        state = SearchState()
        state.maximal_good_sets = [frozenset({"feat-b"})]  # partial, unconfirmed
        state.error = "the deep tier's resolution is gone"
        return state

    monkeypatch.setattr(tiers_module, "find_maximal_good_sets", deep_search_aborts)
    ok = command_validation(py_command(tmp_path, "pass", _PASS))
    deep = command_validation(py_command(tmp_path, "deep", _PASS))
    result = analyze_tiered(
        repo,
        [Change(id=n, head=n, base="main") for n in ("feat-b", "feat-d")],
        base="main",
        tiers=[Tier("screen", ok), Tier("deep", deep)],
        pairwise_preoracle=False,
        decompose=False,
        use_ci_status=False,
    )
    analysis = result.analysis
    assert analysis.aborted_tier == "deep"
    text = markdown_report(analysis)
    assert "ABORTED at tier `deep`" in text.splitlines()[2]
    assert "hold at the depth they reached" in text
    assert "not an answer" not in text and "this is not a finding" not in text
    assert "No conflicts found by the tiers that finished" in text
    assert any("ran but it aborted" in n for n in analysis.notes)
    # The aborted tier is not "reached", and its partial sets are not the answer.
    assert result.depth_reached == "screen"
    assert analysis.maximal_sets == [frozenset({"feat-b", "feat-d"})]
    assert any("so only `screen` is claimed" in n for n in analysis.notes)
    assert not any("confirmed at the deepest tier" in n for n in analysis.notes)


def _search_erroring(monkeypatch, error_when):
    """Wrap the confirm tiers' search: an ERROR where ``error_when(subset, seen)``."""
    import mergeset.tiers as tiers_module

    real = tiers_module.find_maximal_good_sets

    def search(change_ids, evaluate, **kwargs):
        seen = {}

        def wrapped(subset):
            subset = frozenset(subset)
            if error_when(subset, seen):
                return Evaluation(subset, Verdict.ERROR, note="boom")
            result = evaluate(subset)
            seen[subset] = result.verdict
            return result

        return real(change_ids, wrapped, **kwargs)

    monkeypatch.setattr(tiers_module, "find_maximal_good_sets", search)


def _tiered_names(repo, tmp_path, names, deep_code):
    from mergeset.tiers import Tier, analyze_tiered
    from mergeset.validation import merge_only_validation

    return analyze_tiered(
        repo,
        [Change(id=n, head=n, base="main") for n in names],
        base="main",
        tiers=[
            Tier("screen", merge_only_validation()),
            Tier("deep", command_validation(py_command(tmp_path, "deep", deep_code))),
        ],
        pairwise_preoracle=False,
        use_ci_status=False,
        decompose=False,
    )


def test_a_set_the_aborted_tier_refuted_stays_not_verified(repo, tmp_path, monkeypatch):
    """Review of #58: with the depth at 'screen', a refuted plan lost its flag."""
    _search_erroring(
        monkeypatch,
        lambda s, seen: (
            s == frozenset({"feat-b"})
            and seen.get(frozenset({"feat-d"})) is Verdict.FAIL
        ),
    )
    deep_fails_on_d = (
        "import os, sys\nsys.exit(1 if os.path.exists('new-d.txt') else 0)\n"
    )
    result = _tiered_names(repo, tmp_path, ["feat-b", "feat-d"], deep_fails_on_d)
    analysis = result.analysis
    assert result.depth_reached == "screen" and analysis.aborted_tier == "deep"
    assert frozenset({"feat-d"}) in analysis.conflicts
    for plan_set in analysis.maximal_sets:
        if frozenset({"feat-d"}) <= plan_set:
            assert plan_set in [frozenset(u) for u in analysis.unverified_sets]
    assert any("`deep` aborted" in n for n in analysis.notes)
    assert not any("a tier that did not run" in n for n in analysis.notes)


def test_a_set_the_aborted_tier_confirmed_is_not_flagged_unverified(
    repo, tmp_path, monkeypatch
):
    _search_erroring(
        monkeypatch,
        lambda s, seen: (
            len(s) == 3
            and any(
                v is Verdict.PASS and len(k) == 3 and k != s for k, v in seen.items()
            )
        ),
    )
    result = _tiered_names(
        repo, tmp_path, ["feat-a", "feat-b", "feat-c", "feat-d"], _PASS
    )
    analysis = result.analysis
    assert analysis.aborted_tier == "deep"
    unverified = {frozenset(u) for u in analysis.unverified_sets}
    for plan_set in analysis.maximal_sets:
        confirmed = result.verified_tier(plan_set) == "deep"
        assert (plan_set in unverified) != confirmed, plan_set


def test_best_set_including_raises_on_an_error_instead_of_answering_none():
    """Review of #52: an ERROR read as 'no set keeps these' (#54)."""
    from mergeset.base import EvaluationAborted
    from mergeset.tiers import best_set_including

    def oracle(subset):
        if {"h", "a"} <= subset:
            return Evaluation(subset, Verdict.FAIL)
        if subset == frozenset("bch"):
            return Evaluation(subset, Verdict.ERROR, note="resolver timed out")
        return Evaluation(subset, Verdict.PASS)

    with pytest.raises(EvaluationAborted, match="resolver timed out") as stop:
        best_set_including("abch", oracle, must_include=["h"])
    # What was established before it is sound and travels with the exception.
    assert frozenset({"a", "h"}) in stop.value.conflicts


def test_an_error_inside_must_include_is_an_abort_not_a_finding(
    repo, tmp_path, monkeypatch
):
    import mergeset.tiers as tiers_module
    from mergeset.tiers import Tier, analyze_tiered
    from mergeset.validation import merge_only_validation

    real = tiers_module.best_set_including

    def erroring(change_ids, evaluate, **kwargs):
        def wrapped(subset):
            return Evaluation(frozenset(subset), Verdict.ERROR, note="boom")

        return real(change_ids, wrapped, **kwargs)

    monkeypatch.setattr(tiers_module, "best_set_including", erroring)
    result = analyze_tiered(
        repo,
        [Change(id=n, head=n, base="main") for n in ("feat-b", "feat-d")],
        base="main",
        tiers=[
            Tier("screen", merge_only_validation()),
            Tier("deep", command_validation(py_command(tmp_path, "deep", _PASS))),
        ],
        must_include=["feat-b"],
        pairwise_preoracle=False,
        use_ci_status=False,
        decompose=False,
    )
    analysis = result.analysis
    assert analysis.aborted == "boom"
    assert analysis.aborted_phase == "--must-include" and analysis.aborted_tier is None
    assert result.best_including is None
    assert not any("No validated set keeps" in n for n in analysis.notes)
    assert any("--must-include was not answered: boom" in n for n in analysis.notes)
    text = markdown_report(analysis)
    # A phase after the tiers: the plans were confirmed, and the report says so.
    assert "ABORTED during --must-include" in text.splitlines()[2]
    assert "the plans below stand" in text and "not** confirmed" not in text
    assert "confirmed at the deepest tier" in "\n".join(analysis.notes)


def test_a_set_validated_before_the_abort_is_not_lost(monkeypatch):
    """Review of #59: the grow step's ERROR threw away the passing candidate."""
    import mergeset.tiers as tiers_module
    from mergeset.base import EvaluationAborted
    from mergeset.tiers import best_set_including

    def oracle(subset):
        # 'c' is only ever added by the grow step, and it cannot be evaluated.
        if "c" in subset:
            return Evaluation(subset, Verdict.ERROR, note="resolver timed out")
        return Evaluation(subset, Verdict.PASS)

    monkeypatch.setattr(
        tiers_module,
        "_grow_within",
        lambda candidate, universe, known, parents: candidate | {"c"},
    )
    with pytest.raises(EvaluationAborted) as stop:
        best_set_including("abh", oracle, must_include=["h"], conflicts=[])
    assert stop.value.best_so_far == frozenset("abh")
