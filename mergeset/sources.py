"""Change sources: where the candidate changes come from.

A **source** is any callable returning an iterable of :class:`~mergeset.base.Change`.
Branches, pull requests and explicit commit lists are just different sources of
the same thing — a ``base..head`` range — which is why the rest of the package
never mentions the word "PR".

PR sources carry the extra metadata that only a forge knows (author, title, CI
status, base branch, draft flag, stack relationships); it rides along in
``Change.meta`` and is used for weighting and for the report, never by the
solver.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence

from mergeset.base import CapabilityError, Change
from mergeset.gitops import changed_files, git, resolve

#: Fields worth asking `gh` for; anything else is noise in the report.
PR_FIELDS = (
    "number,title,author,headRefName,headRefOid,baseRefName,baseRefOid,isCrossRepository,isDraft,updatedAt,createdAt,"
    "state,mergeable,statusCheckRollup,url,additions,deletions,changedFiles"
)


def branch_changes(
    repo: str,
    branches: Iterable[str],
    *,
    base: str = "HEAD",
    prefix: str = "",
) -> Iterator[Change]:
    """Changes from local or remote branches.

    >>> list(branch_changes('.', []))
    []
    """
    for branch in branches:
        yield Change(
            id=(prefix + branch.rsplit("/", 1)[-1]),
            head=branch,
            base=base,
            source="branch",
            meta={"ref": branch},
        )


def local_branch_names(
    repo: str, *, pattern: Optional[str] = None, exclude: Sequence[str] = ()
) -> List[str]:
    """Local branch names, optionally filtered by a glob ``pattern``."""
    args = ["for-each-ref", "--format=%(refname:short)", "refs/heads/"]
    if pattern:
        args.append(f"refs/heads/{pattern}")
    names = git(repo, *args).stdout.split()
    return [n for n in names if n not in set(exclude)]


def commit_changes(
    repo: str, commits: Iterable[str], *, base: str = "HEAD"
) -> Iterator[Change]:
    """Changes from an explicit list of commit-ishes, one change per commit."""
    for commit in commits:
        sha = resolve(repo, commit)
        yield Change(
            id=sha[:8],
            head=sha,
            base=base,
            source="commit",
            meta={"subject": git(repo, "log", "-1", "--format=%s", sha).stdout.strip()},
        )


def check_gh_capability() -> None:
    """Raise a fixable error if the GitHub CLI is unusable."""
    if shutil.which("gh") is None:
        raise CapabilityError(
            "The GitHub CLI (`gh`) is not installed; it is how mergeset reads "
            "pull requests. Install it (https://cli.github.com/) and run "
            "`gh auth login`, or use branch/commit sources instead."
        )
    if subprocess.run(["gh", "auth", "status"], capture_output=True).returncode != 0:
        raise CapabilityError(
            "`gh` is installed but not authenticated. Run `gh auth login`."
        )


def fetch_pull_requests(
    repo_spec: str,
    *,
    author: Optional[str] = None,
    state: str = "open",
    limit: int = 100,
    extra_args: Sequence[str] = (),
    timeout: Optional[float] = None,
) -> List[dict]:
    """Raw ``gh pr list`` records for ``repo_spec`` (``owner/name``).

    ``timeout`` is the seconds ``gh`` may take; past it, a :class:`CapabilityError`.
    """
    check_gh_capability()
    cmd = [
        "gh",
        "pr",
        "list",
        "--repo",
        repo_spec,
        "--state",
        state,
        "--limit",
        str(limit),
        "--json",
        PR_FIELDS,
    ]
    if author:
        cmd += ["--author", author]
    cmd += list(extra_args)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CapabilityError(f"`gh pr list` took longer than {timeout}s") from None
    if proc.returncode != 0:
        raise CapabilityError(f"`gh pr list` failed: {proc.stderr.strip()}")
    return json.loads(proc.stdout or "[]")


#: A failed CI step that says something about the code ...
CODE_STEP = re.compile(
    r"\b(test|lint|build|compile|type.?check|validat|pytest|unittest|doctest|vitest|jest|"
    r"tox|ruff|flake8|"
    r"black|format|mypy|pyright|tsc|clippy|cargo (check|test)|pre-commit)",
    re.IGNORECASE,
)
#: ... unless it is about getting ready, or shipping, whatever else it says.
NOT_CODE_STEP = re.compile(
    r"\b(install|set ?up|checkout|cache\b|restore|download|publish|deploy|"
    r"release|attest)"
    # Only when it is what the step is for: "tests and upload coverage" is a test.
    r"|^(run )?upload",
    re.IGNORECASE,
)

#: What a failed check's ``detailsUrl`` looks like when GitHub Actions ran it.
_ACTIONS_JOB_URL = re.compile(r"github\.com/([^/]+/[^/]+)/actions/runs/\d+/job/(\d+)")

#: Seconds one ``gh api`` call about a failed job may take.
STEPS_TIMEOUT = 30


def red_is_from_code(step_names: Optional[Iterable[str]]) -> bool:
    """Whether the failed steps show the *code* failing (i2mint/mergeset#78).

    A red from installing dependencies, fetching, publishing or runner setup is
    an experiment that could not be performed, not evidence against the change
    (ADR 0017). ``None`` (the steps cannot be told) is not evidence either.

    >>> red_is_from_code(['Run Tests']), red_is_from_code(['Install Dependencies'])
    (True, False)
    >>> red_is_from_code(['Set up Python', 'Lint']), red_is_from_code(None)
    (True, False)
    >>> [red_is_from_code([s]) for s in ('Install test dependencies',
    ...      'Build and publish', 'Attest build provenance', 'Fetch latest tags')]
    [False, False, False, False]
    >>> red_is_from_code(['Run pytest -p no:cacheprovider tests/test_install.py'])
    True
    >>> [red_is_from_code([s]) for s in ('Run doctests', 'Run vitest',
    ...      'Run tests and upload coverage', 'Upload test results')]
    [True, True, True, False]
    """
    return any(
        CODE_STEP.search(name) and not NOT_CODE_STEP.search(name)
        for name in step_names or ()
    )


def fetch_failed_steps(
    checks: Sequence[dict], *, timeout: float = STEPS_TIMEOUT
) -> Optional[List[str]]:
    """Names of the failed steps behind a PR's failed checks, read with ``gh``.

    ``None`` when they cannot be told: a check that is not a GitHub Actions job,
    or a job ``gh`` cannot read. Steps found before that still count.
    """
    steps: List[str] = []
    untold = False
    for check in checks:
        if (check.get("conclusion") or check.get("state") or "").upper() != "FAILURE":
            continue
        job = _ACTIONS_JOB_URL.search(check.get("detailsUrl") or "")
        if job is None:
            untold = True
            continue
        try:
            proc = subprocess.run(
                ["gh", "api", f"repos/{job[1]}/actions/jobs/{job[2]}"],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            record = json.loads(proc.stdout) if proc.returncode == 0 else None
        except (subprocess.TimeoutExpired, OSError, ValueError):
            record = None
        if record is None:
            untold = True
            continue
        steps += [
            step["name"]
            for step in record.get("steps") or ()
            if step.get("conclusion") == "failure"
        ]
    return None if untold and not steps else steps


def pr_changes(
    repo: str,
    pull_requests: Iterable[dict],
    *,
    base: Optional[str] = None,
    ref_of: Optional[Callable[[dict], str]] = None,
    failed_steps: Optional[Callable[[Sequence[dict]], Optional[Sequence[str]]]] = None,
) -> Iterator[Change]:
    """Turn ``gh pr list`` records into changes.

    Args:
        repo: Local clone the refs live in.
        pull_requests: Records as produced by :func:`fetch_pull_requests`.
        base: Override base for every change. Default: each PR's own base ref,
            which is what makes stacked PRs visible rather than silently wrong.
        failed_steps: ``checks -> names of the failed steps`` (or ``None``),
            asked only about a red PR: :func:`fetch_failed_steps`. The result
            decides ``meta['ci_from_code']``; without it every red is taken to
            be the code's.
        ref_of: How to name a PR's head ref locally. Default ``origin/<headRef>``.
    """
    ref_of = ref_of or (lambda pr: f"origin/{pr['headRefName']}")
    for pr in pull_requests:
        checks = pr.get("statusCheckRollup") or []
        state = _rollup_state(checks)
        from_code = (
            {"ci_from_code": red_is_from_code(failed_steps(checks))}
            if failed_steps and state == "failure"
            else {}
        )
        yield Change(
            id=f"pr{pr['number']}",
            head=ref_of(pr),
            base=base or f"origin/{pr.get('baseRefName', 'main')}",
            source="pr",
            meta={
                "number": pr.get("number"),
                "title": pr.get("title"),
                "author": (pr.get("author") or {}).get("login"),
                "url": pr.get("url"),
                "head_ref": pr.get("headRefName"),
                "base_ref": pr.get("baseRefName"),
                "cross_repository": pr.get("isCrossRepository"),
                "draft": pr.get("isDraft"),
                "updated_at": pr.get("updatedAt"),
                "state": pr.get("state"),
                "mergeable": pr.get("mergeable"),
                "ci": state,
                **from_code,
                "ci_green": _is_green(checks),
                "head_sha": pr.get("headRefOid"),
                "base_sha": pr.get("baseRefOid"),
                "ci_succeeded": tuple(
                    c.get("name") or c.get("context")
                    for c in checks
                    if (c.get("conclusion") or c.get("state") or "").upper()
                    == "SUCCESS"
                ),
                "additions": pr.get("additions"),
                "deletions": pr.get("deletions"),
                "changed_files": pr.get("changedFiles"),
            },
        )


def _rollup_state(checks: Sequence[dict]) -> Optional[str]:
    """Reduce a ``statusCheckRollup`` to one word.

    >>> _rollup_state([{'conclusion': 'SUCCESS'}, {'conclusion': 'FAILURE'}])
    'failure'
    >>> _rollup_state([]) is None
    True
    """
    if not checks:
        return None
    states = {(c.get("conclusion") or c.get("state") or "").upper() for c in checks}
    if {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED"} & states:
        return "failure"
    if {"PENDING", "IN_PROGRESS", "QUEUED", ""} & states:
        return "pending"
    return "success"


def _is_green(checks: Sequence[dict]) -> bool:
    """True iff something succeeded and nothing did anything but succeed or skip.

    Stricter than :func:`_rollup_state`'s ``'success'``, which only means "not
    seen to fail": a PASS taken on trust needs a check that really ran.

    >>> _is_green([{'conclusion': 'SUCCESS'}, {'conclusion': 'SKIPPED'}])
    True
    >>> _is_green([{'conclusion': 'SKIPPED'}]), _is_green([])
    (False, False)
    >>> _is_green([{'conclusion': 'SUCCESS'}, {'conclusion': 'ACTION_REQUIRED'}])
    False
    """
    states = {(c.get("conclusion") or c.get("state") or "").upper() for c in checks}
    return "SUCCESS" in states and states <= {"SUCCESS", "SKIPPED", "NEUTRAL"}


def detect_stacks(changes: Sequence[Change]) -> Dict[str, str]:
    """Map change id -> the change id it is stacked on, for PR stacks.

    A PR whose base ref is another candidate's head ref is *stacked*: only
    prefixes of the chain make sense as a merge set, because the child contains
    the parent. Recorded so the report can say so and the solver can be told.

    >>> a = Change(id='pr1', head='origin/a', base='origin/main', source='pr',
    ...            meta={'head_ref': 'a', 'base_ref': 'main'})
    >>> b = Change(id='pr2', head='origin/b', base='origin/a', source='pr',
    ...            meta={'head_ref': 'b', 'base_ref': 'a'})
    >>> detect_stacks([a, b])
    {'pr2': 'pr1'}
    """
    by_head_ref = {
        c.meta.get("head_ref"): c.id for c in changes if c.meta.get("head_ref")
    }
    return {
        c.id: by_head_ref[c.meta["base_ref"]]
        for c in changes
        if c.meta.get("base_ref") in by_head_ref
        and by_head_ref[c.meta["base_ref"]] != c.id
    }


def size_weight(repo: str, change: Change) -> float:
    """Default weight: how much it costs to drop this change.

    Bigger changes are worth more (dropping a 900-line PR wastes more work than
    dropping a typo fix), so the weighted hitting set prefers to drop the small
    ones. ``log``-shaped so one huge branch does not dominate everything.

    Override with any ``Change -> float``; PR metadata (priority labels,
    author, age) is right there in ``change.meta`` for the taking.
    """
    from math import log1p

    added = change.meta.get("additions")
    deleted = change.meta.get("deletions")
    if added is None:
        stat = git(repo, "diff", "--shortstat", f"{change.base}...{change.head}").stdout
        numbers = [int(s) for s in stat.replace(",", " ").split() if s.isdigit()]
        size = sum(numbers[1:]) if len(numbers) > 1 else len(numbers)
    else:
        size = (added or 0) + (deleted or 0)
    return 1.0 + log1p(max(size, 0))
