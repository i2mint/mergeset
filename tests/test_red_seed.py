"""A red CI is held against a change only when the code caused it (#78)."""

import json
import subprocess

from mergeset import analyze, cli
from mergeset.base import Change
from mergeset.sources import fetch_failed_steps, pr_changes
from mergeset.validation import command_validation

URL = "https://github.com/o/r/actions/runs/1/job/2"
RED = {"conclusion": "FAILURE", "detailsUrl": URL}


def _gh(monkeypatch, stdout, returncode=0):
    asked = []

    def run(cmd, **kwargs):
        asked.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout, "")

    monkeypatch.setattr(subprocess, "run", run)
    return asked


def test_the_failed_steps_of_a_red_check_are_read(monkeypatch):
    job = {
        "steps": [
            {"name": "Set up job", "conclusion": "success"},
            {"name": "Run Tests", "conclusion": "failure"},
        ]
    }
    asked = _gh(monkeypatch, json.dumps(job))
    green = {"conclusion": "SUCCESS", "detailsUrl": URL}
    assert fetch_failed_steps([RED, green]) == ["Run Tests"]
    assert asked == [["gh", "api", "repos/o/r/actions/jobs/2"]]


def test_steps_that_cannot_be_told_are_none(monkeypatch):
    _gh(monkeypatch, "", returncode=1)
    assert fetch_failed_steps([RED]) is None
    assert fetch_failed_steps([{"state": "FAILURE"}]) is None  # not an Actions job


def test_only_a_red_pr_is_asked_about():
    def records(conclusion):
        return {
            "number": 1,
            "headRefName": "a",
            "statusCheckRollup": [{"conclusion": conclusion}],
        }

    asked = []

    def steps(checks):
        asked.append(checks)
        return ["Install Dependencies"]

    (green,) = pr_changes(".", [records("SUCCESS")], failed_steps=steps)
    (red,) = pr_changes(".", [records("FAILURE")], failed_steps=steps)
    assert len(asked) == 1 and "ci_from_code" not in green.meta
    assert red.meta["ci_from_code"] is False


def test_an_infrastructure_red_does_not_exclude_the_change(repo, tmp_path):
    def excluded(**meta):
        result = analyze(
            repo,
            [Change(id="a", head="main", base="main", meta={"ci": "failure", **meta})],
            base="main",
            validate=command_validation("true"),
            log_path=str(tmp_path / f"log{len(meta)}"),
        )
        return frozenset("a") in result.conflicts

    assert excluded()
    assert not excluded(ci_from_code=False)


def test_the_prs_command_reads_the_failed_steps(monkeypatch):
    record = {
        "number": 1,
        "headRefName": "a",
        "statusCheckRollup": [{"conclusion": "FAILURE"}],
    }
    seen = []
    monkeypatch.setattr(cli, "fetch_pull_requests", lambda *a, **k: [record])
    monkeypatch.setattr(cli, "fetch_failed_steps", lambda checks: ["Run Tests"])
    monkeypatch.setattr(cli, "_run", lambda repo, changes, **k: seen.extend(changes))
    cli.prs("o/r", repo=".")
    assert seen[0].meta["ci_from_code"] is True
