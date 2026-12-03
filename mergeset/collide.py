"""Collisions: which other changes one change will run into, and on which files.

The question a change asks when it opens, before anyone has merged anything: *of
the other changes in flight on this repository, which will I collide with?* Two
answers are told apart, because one is a fact and the other a warning:

- **conflict** (certain): merging both onto the base is a textual conflict.
  ``git merge-tree --write-tree`` says so, and names the files.
- **overlap** (may interact): both change the same files and yet merge cleanly.
  Nothing textual stops them; whether the result still works is for a test to
  say (the semantic conflicts the README warns about).

Every merge is chained through the base (:func:`mergeset.gitops.merge_sequence`,
ADR 0013), never ``git merge-tree A B``, so a stale change does not manufacture
conflicts out of the base's own history. No worktree and no checkout: a pair costs
two ``merge-tree`` calls of a few milliseconds.

The cases a pairwise answer cannot honestly give are said, not guessed:

- the change does not merge onto its base by itself (``base_conflict``): every
  pairwise conflict would be its own, so only overlaps are reported;
- the other change does not merge onto the base by itself: its collision with this
  one is reported as an overlap with a note, never as a conflict it may not cause;
- the two are stacked (one contains the other): they share files by construction,
  so the pair is skipped, with the reason;
- the other change targets a different base: skipped, with the reason.

Three callers share this oracle: a warning when a change opens (crowsnest#305),
an overlap check before work is dispatched, from the files a session declares it
will touch (:func:`declared_overlaps`, crowsnest#306), and a standing lander that
orders its queue (crowsnest#304).

>>> Collision('pr7', CONFLICT, ('a.py',), ('a.py', 'b.py')).to_jdict()['kind']
'conflict'
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from mergeset.base import CapabilityError, Change, ChangeId
from mergeset.gitops import changed_files, git, is_ancestor, merge_sequence, resolve
from mergeset.sources import fetch_pull_requests, pr_changes

#: Merging both onto the base is a textual conflict: certain.
CONFLICT = "conflict"
#: Both change the same files and merge cleanly: they may interact.
OVERLAP = "overlap"

#: Why a pair was not compared (the values of :attr:`CollisionReport.skipped`).
STACKED = "stacked: one contains the other"
OTHER_BASE = "targets a different base"
UNREADABLE = "its commits could not be read"

#: What a change's files are read with: ``(repo, base, head) -> [path]``.
FilesOf = Callable[[str, str, str], Sequence[str]]

#: Seconds a ``git fetch`` may take before :func:`pr_collisions` gives up on it.
FETCH_TIMEOUT = 60.0

_PR_NUMBER = re.compile(r"(?:/pull/|^#?)(\d+)/?$")


@dataclass(frozen=True)
class Collision:
    """One other change this change will run into.

    ``files`` is what to look at: the conflicted paths for a ``conflict`` (git's
    own list), the shared paths for an ``overlap``. ``shared`` is every path both
    change, whichever the kind. ``note`` says when a verdict is weaker than its
    kind suggests. ``meta`` is the other change's source metadata (a PR's number,
    url, author and head ref).
    """

    other: ChangeId
    kind: str
    files: Tuple[str, ...]
    shared: Tuple[str, ...] = ()
    note: str = ""
    meta: Mapping = field(default_factory=dict)

    def to_jdict(self) -> dict:
        """JSON-able view."""
        return {
            "other": self.other,
            "kind": self.kind,
            "files": list(self.files),
            "shared": list(self.shared),
            "note": self.note,
            "meta": dict(self.meta),
        }


@dataclass(frozen=True)
class CollisionReport:
    """What :func:`collisions` found for one change.

    ``base_conflict`` is ``None`` when the change merges onto its base by itself,
    else the files it conflicts on (it needs an update before any pairwise
    conflict can be told). ``skipped`` maps the other changes that were not
    compared to the reason.
    """

    change: ChangeId
    base: str
    files: Tuple[str, ...]
    collisions: Tuple[Collision, ...] = ()
    base_conflict: Optional[Tuple[str, ...]] = None
    skipped: Mapping[ChangeId, str] = field(default_factory=dict)
    meta: Mapping = field(default_factory=dict)

    @property
    def conflicts(self) -> Tuple[Collision, ...]:
        """The certain ones."""
        return tuple(c for c in self.collisions if c.kind == CONFLICT)

    @property
    def overlaps(self) -> Tuple[Collision, ...]:
        """The ones that may interact."""
        return tuple(c for c in self.collisions if c.kind == OVERLAP)

    def to_jdict(self) -> dict:
        """JSON-able view."""
        return {
            "change": self.change,
            "base": self.base,
            "files": list(self.files),
            "base_conflict": (
                None if self.base_conflict is None else list(self.base_conflict)
            ),
            "collisions": [c.to_jdict() for c in self.collisions],
            "skipped": dict(self.skipped),
            "meta": dict(self.meta),
        }


def _stacked(repo: str, a: Change, b: Change) -> bool:
    """True when one change's branch is the other's base, or contains its head."""
    a_head, b_head = a.meta.get("head_ref"), b.meta.get("head_ref")
    if a_head and b.meta.get("base_ref") == a_head:
        return True
    if b_head and a.meta.get("base_ref") == b_head:
        return True
    return is_ancestor(repo, a.head, b.head) or is_ancestor(repo, b.head, a.head)


def _merges_alone(repo: str, base: str, change: Change) -> Optional[Tuple[str, ...]]:
    """``None`` if ``change`` merges onto ``base`` by itself, else its conflicted files."""
    alone = merge_sequence(repo, base, [(change.id, change.head)])
    return None if alone.ok else tuple(alone.conflicting_files)


def collisions(
    repo: str,
    change: Change,
    others: Iterable[Change],
    *,
    base: Optional[str] = None,
    files_of: FilesOf = changed_files,
) -> CollisionReport:
    """Which of ``others`` ``change`` collides with, and on which files.

    Args:
        repo: The clone holding every change's commits and the base.
        change: The change asking (a PR that just opened, a branch just pushed).
        others: The other changes in flight; ``change`` itself is ignored if listed.
        base: The base to merge onto, for every change. Default: ``change.base``,
            and another change is compared only if its own base is the same commit.
        files_of: How a change's files are read, ``(repo, base, head) -> paths``.
            Default: ``git diff --name-only base...head``.

    Conflicts come first, then overlaps, each in the order ``others`` gave them.
    """
    target = base or change.base
    base_sha = resolve(repo, target)
    mine = tuple(files_of(repo, base_sha, change.head))
    base_conflict = _merges_alone(repo, base_sha, change)
    found: List[Collision] = []
    skipped: Dict[ChangeId, str] = {}
    bases: Dict[str, str] = {target: base_sha}
    for other in others:
        if other.id == change.id:
            continue
        try:
            if _stacked(repo, change, other):
                skipped[other.id] = STACKED
                continue
            if other.base not in bases:
                bases[other.base] = resolve(repo, other.base)
            if base is None and bases[other.base] != base_sha:
                skipped[other.id] = OTHER_BASE
                continue
            theirs = set(files_of(repo, base_sha, other.head))
        except CapabilityError:
            skipped[other.id] = UNREADABLE
            continue
        shared = tuple(p for p in mine if p in theirs)
        found.extend(
            _pair(repo, base_sha, change, other, shared, mine_ok=base_conflict is None)
        )
    found.sort(key=lambda c: c.kind != CONFLICT)
    return CollisionReport(
        change=change.id,
        base=base_sha,
        files=mine,
        collisions=tuple(found),
        base_conflict=base_conflict,
        skipped=skipped,
        meta=dict(change.meta),
    )


def _pair(
    repo: str,
    base_sha: str,
    change: Change,
    other: Change,
    shared: Tuple[str, ...],
    *,
    mine_ok: bool,
) -> List[Collision]:
    """The collision between ``change`` and ``other``, if any: zero or one item."""
    meta = dict(other.meta)
    if mine_ok:
        theirs_alone = _merges_alone(repo, base_sha, other)
        if theirs_alone is None:
            both = merge_sequence(
                repo, base_sha, [(change.id, change.head), (other.id, other.head)]
            )
            if not both.ok:
                files = tuple(both.conflicting_files) or shared
                return [Collision(other.id, CONFLICT, files, shared, meta=meta)]
            note = ""
        else:
            note = "it does not merge onto the base by itself, so a conflict with it cannot be told"
    else:
        note = "this change does not merge onto the base by itself, so conflicts cannot be told"
    if not shared:
        return []
    return [Collision(other.id, OVERLAP, shared, shared, note=note, meta=meta)]


def _relative(path) -> str:
    """A declared path as git names it: stripped, without a leading ``./``.

    >>> _relative(' ./.github/ci.yml ')
    '.github/ci.yml'
    """
    path = str(path).strip()
    return path[2:] if path.startswith("./") else path


def declared_overlaps(
    repo: str,
    files: Iterable[str],
    others: Iterable[Change],
    *,
    base: Optional[str] = None,
    files_of: FilesOf = changed_files,
) -> Tuple[Collision, ...]:
    """The changes in flight that touch any of ``files``: work not yet written.

    For a change that has no commits yet (a task about to be dispatched, from the
    files it declares it will touch), only overlap can be known. Each other change
    is read against ``base`` (default: its own base).
    """
    wanted = {_relative(f) for f in files if str(f).strip()}
    found = []
    for other in others:
        try:
            theirs = files_of(repo, base or other.base, other.head)
        except CapabilityError:
            continue
        shared = tuple(p for p in theirs if p in wanted)
        if shared:
            found.append(
                Collision(other.id, OVERLAP, shared, shared, meta=dict(other.meta))
            )
    return tuple(found)


# --------------------------------------------------------------------------- forge


def pr_number(spec) -> int:
    """The PR number in ``spec``: ``12``, ``'#12'``, or a PR url.

    >>> pr_number('https://github.com/o/r/pull/12'), pr_number('#7'), pr_number(3)
    (12, 7, 3)
    """
    if isinstance(spec, int):
        return spec
    match = _PR_NUMBER.search(str(spec).strip())
    if not match:
        raise ValueError(f"not a pull request number or url: {spec!r}")
    return int(match.group(1))


def _fetch(repo: str, *refspecs: str, remote: str = "origin") -> None:
    """``git fetch`` the refspecs; a failure is a :class:`CapabilityError`."""
    git(repo, "fetch", "--quiet", remote, *refspecs, check=True, timeout=FETCH_TIMEOUT)


def _missing(repo: str, sha: str) -> bool:
    return not git(repo, "cat-file", "-e", f"{sha}^{{commit}}").ok


def pr_collisions(
    repo_spec: str,
    number,
    *,
    repo: str = ".",
    fetch: bool = True,
    pull_requests: Optional[Sequence[dict]] = None,
    files_of: FilesOf = changed_files,
    limit: int = 200,
) -> CollisionReport:
    """:func:`collisions` for one open PR of ``repo_spec`` against the others open.

    Args:
        repo_spec: GitHub ``owner/name``.
        number: The PR asking: a number, ``'#N'`` or its url.
        repo: A local clone of ``repo_spec``.
        fetch: Bring the base branch and any missing PR heads into ``repo`` first.
            The heads are fetched by sha from ``refs/pull/N/head`` and no local ref
            is written for them; the base updates its remote-tracking branch, as
            any ``git fetch`` does.
        pull_requests: The open PRs as ``gh pr list --json`` records (with
            ``headRefOid``). Default: fetched with ``gh``.
        limit: At most this many open PRs are read.

    Drafts are compared too: a draft is work in flight.
    """
    number = pr_number(number)
    prs = list(
        pull_requests
        if pull_requests is not None
        else fetch_pull_requests(repo_spec, limit=limit)
    )
    mine = next((p for p in prs if p.get("number") == number), None)
    if mine is None:
        raise CapabilityError(f"{repo_spec}#{number} is not among the open PRs read")
    if fetch:
        bases = sorted({p.get("baseRefName") or "main" for p in prs})
        _fetch(repo, *bases)
        absent = [
            p for p in prs if p.get("headRefOid") and _missing(repo, p["headRefOid"])
        ]
        if absent:
            _fetch(repo, *(f"refs/pull/{p['number']}/head" for p in absent))
    changes = list(
        pr_changes(
            repo,
            prs,
            ref_of=lambda pr: pr.get("headRefOid") or f"origin/{pr['headRefName']}",
        )
    )
    me = next(c for c in changes if c.meta.get("number") == number)
    return collisions(repo, me, changes, files_of=files_of)


def describe(report: CollisionReport, *, max_files: int = 5) -> str:
    """The report as a few plain lines, for a person or a session to read.

    >>> describe(CollisionReport('pr1', 'abc', ('a.py',)))
    'pr1 collides with no other open change.'
    """

    def label(c: Collision) -> str:
        number = c.meta.get("number")
        title = c.meta.get("title")
        name = f"#{number}" if number else c.other
        return f"{name} ({title})" if title else name

    def paths(files: Sequence[str]) -> str:
        shown = ", ".join(files[:max_files])
        more = len(files) - max_files
        return shown + (f" and {more} more" if more > 0 else "")

    lines = []
    if report.base_conflict is not None:
        lines.append(
            f"{report.change} does not merge onto its base by itself "
            f"(conflicts on {paths(report.base_conflict) or 'files git did not name'}); "
            "update it from the base first."
        )
    for c in report.conflicts:
        lines.append(f"CONFLICT with {label(c)} on {paths(c.files)}.")
    for c in report.overlaps:
        extra = f" ({c.note})" if c.note else ""
        lines.append(
            f"Shares files with {label(c)}, may interact: {paths(c.files)}{extra}."
        )
    if not lines:
        return f"{report.change} collides with no other open change."
    return "\n".join(lines)


def report_json(report: CollisionReport) -> str:
    """The report as a JSON string."""
    return json.dumps(report.to_jdict(), indent=2)
