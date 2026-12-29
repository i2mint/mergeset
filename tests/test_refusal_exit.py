"""A refusal is not a finished run: the CLI prints why, and exits 5.

A base that fails its own tests, a bad option or a missing capability printed an
explanation and exited 0, so ``mergeset branches ... && next-step`` went on.
"""

import pytest

import mergeset.cli as cli
from mergeset.base import CapabilityError, Change, MergesetError
from conftest import py_command


@pytest.fixture
def mergeset(repo, tmp_path, capsys):
    """``mergeset(*words)`` -> ``(exit status, what it printed)``, on ``repo``."""

    def call(*words):
        status = cli.main(
            [*words, "--repo", repo, "--quiet", "--report-dir", str(tmp_path / "out")]
        )
        return status, capsys.readouterr().out

    return call


@pytest.fixture
def green(tmp_path):
    return py_command(tmp_path, "green", "raise SystemExit(0)\n")


@pytest.fixture
def red(tmp_path):
    return py_command(tmp_path, "red", "raise SystemExit(1)\n")


def test_a_base_that_fails_its_own_check_exits_5(mergeset, red):
    status, said = mergeset("branches", "feat-a", "-b", "main", "--validate-command", red)
    assert "refused to run" in said and "does not pass validation on its own" in said
    assert status == cli.EXIT_REFUSED == 5


def test_a_tiered_run_refused_exits_5(mergeset, red):
    status, said = mergeset("branches", "feat-a", "-b", "main", "--tier", f"unit:{red}")
    assert "refused to run" in said and status == cli.EXIT_REFUSED


@pytest.mark.parametrize(
    "options, says",
    [
        (["--shrink", "nope"], "--shrink is one of"),
        (["--resolver", "nope"], "Unknown resolver"),
        (["--at-once", "0"], "at_once is at least 1"),
        (["--confirm-max-runs", "1"], "only mean something with --tier"),
        (["--validate-stage", "no-command"], "expects 'name:value'"),
    ],
)
def test_an_option_it_cannot_use_exits_5(mergeset, green, options, says):
    status, said = mergeset(
        "branches", "feat-a", "-b", "main", "--validate-command", green, *options
    )
    assert says in said and status == cli.EXIT_REFUSED


@pytest.mark.parametrize("branch, base", [("nope", "main"), ("feat-a", "nope")])
def test_a_name_git_does_not_know_exits_5(mergeset, green, branch, base):
    status, said = mergeset("branches", branch, "-b", base, "--validate-command", green)
    assert "cannot run yet" in said and status == cli.EXIT_REFUSED


def test_no_change_to_analyse_exits_5(mergeset, green):
    status, said = mergeset("branches", "-b", "main", "--validate-command", green)
    assert "nothing to analyze" in said and status == cli.EXIT_REFUSED


def test_skills_that_cannot_be_installed_exit_5(monkeypatch, tmp_path, capsys):
    def refuses(*_, **__):
        raise MergesetError("no skill in this install")

    monkeypatch.setattr(cli, "_install_skills", refuses)
    status = cli.main(["install-skills", "--target", str(tmp_path)])
    assert "refused to install" in capsys.readouterr().out
    assert status == cli.EXIT_REFUSED


def test_a_run_with_a_report_exits_0_whatever_it_found(mergeset, repo, tmp_path, green):
    """Conflicts, and a change that fails alone, are findings: not refusals."""
    status, said = mergeset(
        "branches", "feat-a", "feat-c", "-b", "main", "--validate-command", green
    )
    assert status == 0 and "Textual conflicts" in said
    fails_on_d = py_command(
        tmp_path, "on_d", "import os\nraise SystemExit(os.path.exists('new-d.txt'))\n"
    )
    status, said = mergeset(
        "branches", "feat-b", "feat-d", "-b", "main", "--validate-command", fails_on_d
    )
    assert status == 0 and "Conflicts found by validation" in said


@pytest.mark.parametrize(
    "options, says",
    [
        (["--validate-command", "GREEN", "--max-evaluations", "0"], "partial"),
        (["--tier", "unit:GREEN", "deep:RED"], "NOT validated at `deep`"),
    ],
)
def test_a_plan_that_is_not_all_validated_exits_0(mergeset, green, red, options, says):
    options = [o.replace("GREEN", green).replace("RED", red) for o in options]
    status, said = mergeset("branches", "feat-a", "feat-b", "-b", "main", *options)
    assert says in said and status == 0


def test_prs_exits_5_too(mergeset, monkeypatch, red):
    monkeypatch.setattr(cli, "fetch_pull_requests", lambda *_, **__: [{}])
    monkeypatch.setattr(
        cli, "pr_changes", lambda *_, **__: [Change(id="pr1", head="feat-a", base="main")]
    )
    status, said = mergeset("prs", "o/r", "-b", "main", "--validate-command", red)
    assert "refused to run" in said and status == cli.EXIT_REFUSED


def test_prs_without_gh_exits_5(mergeset, monkeypatch):
    def no_gh(*_, **__):
        raise CapabilityError("`gh` is installed but not authenticated.")

    monkeypatch.setattr(cli, "fetch_pull_requests", no_gh)
    status, said = mergeset("prs", "o/r", "-b", "main")
    assert "cannot run yet" in said and "not authenticated" in said
    assert status == cli.EXIT_REFUSED


def test_no_open_pull_request_is_an_answer(monkeypatch, mergeset):
    monkeypatch.setattr(cli, "fetch_pull_requests", lambda *_, **__: [])
    status, said = mergeset("prs", "owner/name", "-b", "main")
    assert "No pull requests matched" in said and status == 0


def test_the_help_names_the_exit_statuses(capsys):
    for command in ("branches", "prs"):
        cli.main([command, "--help"])
        said = " ".join(capsys.readouterr().out.split())
        assert "Exits 5 when it refused" in said, command
        assert "3 when the run aborted" in said, command
        assert "0 says that there is a report" in said, command
