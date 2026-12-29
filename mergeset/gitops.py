"""Git primitives: the cheap pre-oracles and the isolated merge.

Two very different costs live here, and keeping them apart is the point:

- **Cheap** (milliseconds, no working tree): ``git merge-tree --write-tree``
  answers "do these two changes conflict textually?" and ``git diff --name-only``
  answers "which files does this change touch?". Everything these two can decide
  must never reach the expensive oracle.
- **Expensive** (seconds to minutes): actually materializing a merged tree in a
  throwaway worktree so a test suite can run on it.
"""

from __future__ import annotations

import itertools
import os
import re
import shutil
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import (
    Callable,
    FrozenSet,
    Iterable,
    Iterator,
    List,
    Optional,
    Sequence,
    Tuple,
)

from mergeset.base import CapabilityError, ChangeId, MergeOutcome

#: ``git merge-tree --write-tree`` needs this; it is also when ``--merge-base`` landed.
MIN_GIT_VERSION = (2, 38)


#: What writes to a repository is done by one thread at a time. git's processes trip over
#: one another there, if rarely: ``worktree prune`` reads the entry that an ``add`` is
#: writing, and Windows refuses the second of two that write the same object.
_WRITING = threading.Lock()


#: How a process is started that a Ctrl-C in the terminal must not reach.
OWN_GROUP = (
    {"start_new_session": True}
    if os.name == "posix"
    else {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
)


@dataclass(frozen=True)
class GitResult:
    """Raw result of one git invocation."""

    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        """True iff git exited 0."""
        return self.returncode == 0


def git(
    repo: str,
    *args: str,
    check: bool = False,
    timeout: Optional[float] = None,
    input: Optional[str] = None,
    apart: bool = False,
) -> GitResult:
    """Run ``git -C repo *args``, reading ``input``, and capture its output.

    The output is git's own, line endings included. A file name can hold bytes that are not
    UTF-8: they come back as lone surrogates, and are the same bytes again in a path or an
    argument (:func:`shown_name` or :func:`printable` before writing one).
    A Ctrl-C in the terminal reaches git too, unless it runs ``apart``.

    >>> git('.', 'rev-parse', '--git-dir').ok in (True, False)
    True
    """
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=None if input is None else input.encode(),
        capture_output=True,
        timeout=timeout,
        **(OWN_GROUP if apart else {}),
    )
    result = GitResult(proc.returncode, _text(proc.stdout), _text(proc.stderr))
    if check and not result.ok:
        raise CapabilityError(
            f"git {' '.join(args)} failed in {repo}:\n{result.stderr.strip()}"
        )
    return result


def git_names(repo: str, *args: str) -> List[str]:
    """What ``git -C repo *args -z`` lists, each entry as it is; empty when it fails.

    Without ``-z``, git quotes a name that holds a quote or a letter outside ASCII, and
    the quoted form names no file; and a name can hold a space, or even a newline. ``-z`` goes before a ``--``.
    """
    cut = args.index("--") if "--" in args else len(args)
    proc = subprocess.run(
        ["git", "-C", str(repo), *args[:cut], "-z", *args[cut:]], capture_output=True
    )
    if proc.returncode:
        return []
    return [name for name in _text(proc.stdout).split("\0") if name]


def _text(output: bytes) -> str:
    return output.decode("utf-8", "surrogateescape")


def printable(text: str) -> str:
    """``text`` as any UTF-8 file or terminal takes it: a byte that was not UTF-8 in a
    file name (see :func:`git`) is written ``\\xe9``, any other half of a character
    ``\\ud83d``.

    >>> print(printable(b'caf\\xe9 or caf\\xc3\\xa9'.decode('utf-8', 'surrogateescape')))
    caf\\xe9 or café
    """
    text = re.sub("[\udc80-\udcff]", lambda m: f"\\x{ord(m[0]) - 0xDC00:02x}", text)
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def shown_name(name: str) -> str:
    """A file name for a person to read, on one line: :func:`printable`, and what a
    terminal or a page would obey rather than show (a newline, an escape) is escaped.

    >>> print(shown_name('café.txt'), shown_name('a\\n## b\\x1b[2J.txt'))
    café.txt a\\n## b\\x1b[2J.txt
    """

    def shown(c: str) -> str:
        if c.isprintable() and c != "\\":
            return c
        if "\ud800" <= c <= "\udfff":
            return printable(c)
        if "\x80" <= c <= "\xff":  # not ``\\xa0``, which is a byte that is not UTF-8
            return f"\\u{ord(c):04x}"
        return c.encode("unicode_escape").decode("ascii")

    return "".join(map(shown, name))


def git_version() -> Tuple[int, ...]:
    """The installed git version as a tuple, e.g. ``(2, 50, 1)``."""
    out = subprocess.run(
        ["git", "--version"], capture_output=True, text=True
    ).stdout.strip()
    digits = out.split()[2].split(".")
    version: List[int] = []
    for part in digits:
        if part.isdigit():
            version.append(int(part))
        else:
            break
    return tuple(version)


def check_git_capability() -> None:
    """Raise a fixable error if git is missing or too old for ``merge-tree``."""
    if shutil.which("git") is None:
        raise CapabilityError(
            "git is not on PATH. Install it (https://git-scm.com/downloads) "
            "or add it to PATH, then re-run."
        )
    version = git_version()
    if version < MIN_GIT_VERSION:
        raise CapabilityError(
            f"git {'.'.join(map(str, version))} is too old: "
            f"mergeset needs >= {'.'.join(map(str, MIN_GIT_VERSION))} for "
            "`git merge-tree --write-tree` (the pre-oracle that finds textual "
            "conflicts without touching a worktree). Upgrade git, or pass "
            "pairwise_preoracle=False to skip it."
        )


def resolve(repo: str, rev: str) -> str:
    """Full sha of ``rev``.

    Raises:
        CapabilityError: if the revision cannot be resolved in ``repo``.
    """
    return git(
        repo, "rev-parse", "--verify", f"{rev}^{{commit}}", check=True
    ).stdout.strip()


def branch_names(repo: str, ref: str) -> FrozenSet[str]:
    """The name of the branch that ``ref`` names, its own or a remote's (``origin/main``
    names ``main``), and ``ref`` as given. Only a name ``ref`` ends with: ``HEAD`` names
    whatever is checked out, which is no branch's name.

    >>> sorted(branch_names('.', 'no-such-ref'))
    ['no-such-ref']
    """
    full = git(repo, "rev-parse", "--symbolic-full-name", ref).stdout.strip()
    names = {ref}
    if full.startswith("refs/heads/"):
        names.add(full[len("refs/heads/") :])
    elif full.startswith("refs/remotes/"):
        rest = full[len("refs/remotes/") :]
        # A remote's name can hold a slash; of one no longer configured, say it has none.
        remotes = [
            r for r in git(repo, "remote").stdout.split() if rest.startswith(f"{r}/")
        ] or [rest.split("/", 1)[0]]
        names |= {rest[len(r) + 1 :] for r in remotes}
    return frozenset(name for name in names if ref.endswith(name))


def _resolve_all(repo: str, revs: Sequence[str]) -> List[str]:
    """:func:`resolve` of each of ``revs``, from one git process when all are commits."""
    shas = git(repo, "rev-parse", *(f"{rev}^{{commit}}" for rev in revs)).stdout.split()
    # What is no commit is printed as it was given.
    if len(shas) == len(revs) and all(re.fullmatch("[0-9a-f]+", s) for s in shas):
        return shas
    return [resolve(repo, rev) for rev in revs]  # says which one is wrong


def _commit_merge(repo: str, tree: str, onto: str, head: str, change: ChangeId) -> str:
    """A commit of ``tree``, the merge of ``head`` onto ``onto``."""
    message = f"mergeset: merge {change}"
    args = ("commit-tree", tree, "-p", onto, "-p", head, "-m", message)
    return git(repo, *args, check=True).stdout.strip()


def is_ancestor(repo: str, ancestor: str, descendant: str) -> bool:
    """True iff ``ancestor`` is reachable from ``descendant`` (or equal to it)."""
    return git(repo, "merge-base", "--is-ancestor", ancestor, descendant).ok


def merge_base(repo: str, a: str, b: str) -> str:
    """Best common ancestor of ``a`` and ``b``."""
    return git(repo, "merge-base", a, b, check=True).stdout.strip()


def changed_files(repo: str, base: str, head: str) -> List[str]:
    """Files a change touches, as ``git diff --name-only base...head``.

    The three-dot form is deliberate: it compares against the merge base, so a
    change is measured by what *it* did, not by what happened on base meanwhile.
    """
    return git_names(repo, "diff", "--name-only", f"{base}...{head}")


def changed_paths_status(repo: str, base: str, head: str) -> List[Tuple[str, str]]:
    """``(status, path)`` for each file a change touches: ``A``, ``M`` or ``D``.

    Three-dot, like :func:`changed_files`, and without rename detection: a
    renamed file is the old path removed and the new one added, which is what
    it is to a test runner (the old test id is gone).
    """
    result = git(
        repo, "diff", "--name-status", "-z", "--no-renames", f"{base}...{head}"
    )
    if not result.ok:
        return []
    # NUL-separated ``status, path`` pairs: no quoting of unusual names.
    fields = result.stdout.split("\0")
    return [
        (fields[i][:1], fields[i + 1])
        for i in range(0, len(fields) - 1, 2)
        if fields[i] and fields[i + 1]
    ]


def textual_conflict(
    repo: str, base: str, head_a: str, head_b: str
) -> Optional[List[str]]:
    """Conflicting files if merging both heads onto ``base`` clashes textually.

    **This chains through ``base`` on purpose.** Plain ``git merge-tree A B``
    merges using ``merge-base(A, B)``, which is *not* ``base`` whenever the two
    branches were cut at different times — and then it reports base's own
    commits as conflicts. On a real 15-PR set that mistake produced 13
    "conflicting" pairs where only 2 were real (measured by TEST on
    a real trial). So we merge A onto base first, in the object database, and ask
    whether B then conflicts with *that*.

    Returns:
        ``None`` when the merge is clean, otherwise the list of conflicted paths
        (possibly empty if git reported a conflict it could not attribute).
    """
    conflict = merge_sequence(repo, base, [("a", head_a), ("b", head_b)])
    return None if conflict.ok else list(conflict.conflicting_files)


@dataclass(frozen=True)
class SequenceMerge:
    """Result of merging changes onto a base entirely in the object database."""

    ok: bool
    #: Commit holding base + every merged head, when the whole sequence was clean.
    commit: Optional[str] = None
    conflicting_files: Sequence[str] = ()
    #: The changes merged so far; the last one is the one that conflicted.
    order: Sequence[ChangeId] = ()
    detail: str = ""


def merge_sequence(
    repo: str, base: str, heads: Sequence[Tuple[ChangeId, str]]
) -> SequenceMerge:
    """Merge every head onto ``base``, one at a time, without any worktree.

    The mechanic, which is the cheap heart of the whole tool::

        acc = base
        for each head:
            tree = git merge-tree --write-tree acc head   # conflict -> non-zero
            acc  = git commit-tree tree -p acc -p head

    ``n`` ``merge-tree`` calls of a few milliseconds each, no checkout, no
    working tree, and — when it comes out clean — a real commit that a worktree
    can be checked out from only if we actually intend to run tests on it.

    Every merge is measured against the accumulated result rather than pairwise,
    which is what keeps a stale branch from manufacturing false conflicts.
    """
    with _WRITING:
        acc = resolve(repo, base)
        merged: List[ChangeId] = []
        for change_id, head in heads:
            merged.append(change_id)
            head_sha = resolve(repo, head)
            tree, files, detail = _merge_tree(repo, acc, head_sha)
            if tree is None:
                return SequenceMerge(
                    ok=False, conflicting_files=files, order=merged, detail=detail
                )
            acc = _commit_merge(repo, tree, acc, head_sha, change_id)
        return SequenceMerge(ok=True, commit=acc, order=merged)


def _merge_tree(
    repo: str, onto: str, head: str
) -> Tuple[Optional[str], List[str], str]:
    """The tree of ``head`` merged onto ``onto``, or ``None``, the conflicting files and
    what git said of them."""
    result = git(repo, "merge-tree", "--write-tree", "-z", onto, head)
    if result.ok:
        return result.stdout.split("\0")[0].strip(), [], ""
    files, messages = _parse_merge_tree_conflicts(result.stdout)
    return None, files, (result.stderr or messages).strip()[-2000:]


def _merge_trees(
    repo: str, onto: str, heads: Sequence[str]
) -> List[Tuple[Optional[str], List[str]]]:
    """What :func:`_merge_tree` says of each head merged onto ``onto`` alone, the tree or
    ``None`` and the conflicting files, from one git process.

    Where git cannot do them all in one (before 2.39, or a merge it cannot try, which ends
    the others too), each is asked for on its own.
    """
    if len(heads) > 1:
        lines = "".join(f"{onto} {head}\n" for head in heads)
        result = git(repo, "merge-tree", "--write-tree", "--stdin", input=lines)
        if result.ok:
            merges = list(_parse_merge_trees(result.stdout))
            if len(merges) == len(heads):
                return merges
    return [_merge_tree(repo, onto, head)[:2] for head in heads]


def _parse_merge_trees(stdout: str) -> Iterator[Tuple[Optional[str], List[str]]]:
    r"""``(tree or None, conflicting files)`` for each merge of ``merge-tree --stdin``.

    Each merge is what it is on its own (:func:`_parse_merge_tree_conflicts`), between
    whether it is clean (``1``) or not (``0``) and one NUL more.

    >>> list(_parse_merge_trees(
    ...     '1\0abc\0' '\0'
    ...     '0\0def\0' '100644 aaa 2\ta b.txt\0' '\0'
    ...     '1\0a b.txt\0Auto-merging\0Auto-merging a b.txt\n\0' '\0'
    ...     '1\0fed\0' '\0'))
    [('abc', []), (None, ['a b.txt']), ('fed', [])]
    """
    fields = iter(stdout.split("\0"))
    for clean in fields:
        if clean not in ("0", "1"):
            return  # the end, or nothing this knows how to read
        tree = next(fields, "")
        if clean == "1":
            next(fields, "")
            yield tree, []
        else:
            files, _messages = _read_conflicts(fields)
            yield None, files


def _parse_merge_tree_conflicts(stdout: str) -> Tuple[List[str], str]:
    """The conflicted paths, and git's messages, in ``merge-tree --write-tree -z`` output.

    The format is NUL-separated: the tree's oid, ``<mode> <object> <stage>\\t<path>``
    entries, an empty one, then for each message the number of paths, the paths, the kind
    and the text. Without ``-z``, git quotes a path like ``café``, and the quoted form
    names no file. The messages are for a person, so they hold each :func:`shown_name`.

    >>> _parse_merge_tree_conflicts(
    ...     'abc123\\0' '100644 aaa 1\\tfoo.py\\0' '100644 bbb 2\\tfoo.py\\0' '\\0'
    ...     '1\\0foo.py\\0Auto-merging\\0Auto-merging foo.py\\n\\0'
    ... )
    (['foo.py'], 'Auto-merging foo.py\\n')
    """
    _tree, *fields = stdout.split("\0")
    return _read_conflicts(iter(fields))


#: The conflicts for which git keeps a file as ``name~<commit>``, and names both names.
_KEEPS_UNDER_ANOTHER_NAME = frozenset(
    {"CONFLICT (file/directory)", "CONFLICT (distinct modes)"}
)


def _read_conflicts(fields: Iterator[str]) -> Tuple[List[str], str]:
    """The conflicted paths and the messages of one merge, read from ``fields``, and the
    field after them.

    Git keeps a file that has a folder in its way as ``name~<commit>``. No change has a
    file of that name, and the commit is another one each time: the path is ``name``.

    >>> _read_conflicts(iter((
    ...     '100644 aaa 1\\tb~3f2a\\0' '\\0'
    ...     '2\\0b~3f2a\\0b\\0CONFLICT (file/directory)\\0b is in the way\\n\\0'
    ... ).split('\\0')))
    (['b'], 'b is in the way\\n')
    """
    paths = [entry.split("\t", 1)[1] for entry in iter(lambda: next(fields, ""), "")]
    messages, kept_as = [], {}
    for count in fields:
        if not count.isdigit():
            break
        *named, kind, text = itertools.islice(fields, int(count) + 2)
        if kind in _KEEPS_UNDER_ANOTHER_NAME:
            kept_as.update(
                (new, name)
                for new, name in itertools.permutations(named, 2)
                if new.startswith(f"{name}~")
            )
        # In one pass, the longest first: a name may hold another one.
        names = "|".join(map(re.escape, sorted(named, key=len, reverse=True)))
        messages.append(re.sub(names, lambda m: shown_name(m[0]), text))
    return list(dict.fromkeys(kept_as.get(p, p) for p in paths)), "".join(messages)


def pairwise_textual_conflicts(
    repo: str, base: str, heads: dict
) -> Iterator[Tuple[ChangeId, ChangeId, List[str]]]:
    """Yield ``(id_a, id_b, files)`` for every pair that conflicts textually.

    ``heads`` maps change id -> commit-ish. This is the pre-oracle that buys the
    most: every pair it finds is a size-2 conflict known before any test runs.
    Each pair is merged *onto base*, never against each other — see
    :func:`textual_conflict` for why that distinction is not cosmetic. Each change is put
    on the base once, and all its pairs then cost one git process: starting processes is
    most of the time here, above all on Windows. A head that is no commit raises before
    the first pair.
    """
    ids = sorted(heads)
    onto, *shas = _resolve_all(repo, [base, *(heads[i] for i in ids)])
    on_base = _merge_trees(repo, onto, shas[:-1])
    for i, (a, (tree, files)) in enumerate(zip(ids, on_base)):
        others = range(i + 1, len(ids))
        if tree is None:
            merges = [(None, files)] * len(others)
        else:
            commit = _commit_merge(repo, tree, onto, shas[i], a)
            merges = _merge_trees(repo, commit, [shas[j] for j in others])
        for j, (merged, conflicting) in zip(others, merges):
            if merged is None:
                yield a, ids[j], list(conflicting)


def singleton_textual_conflicts(
    repo: str, base: str, heads: dict
) -> Iterator[Tuple[ChangeId, List[str]]]:
    """Yield ``(id, files)`` for every change that will not even merge onto base.

    The cheapest check there is, and on real PR sets it fires more than you would
    expect: a PR opened against a base branch that has since moved on is green on
    GitHub and still unmergeable onto the base you actually care about.
    """
    ids = sorted(heads)
    onto, *shas = _resolve_all(repo, [base, *(heads[i] for i in ids)])
    for change_id, (tree, files) in zip(ids, _merge_trees(repo, onto, shas)):
        if tree is None:
            yield change_id, files


@contextmanager
def merged_worktree(
    repo: str,
    base: str,
    heads: Sequence[Tuple[ChangeId, str]],
    *,
    root: Optional[str] = None,
    keep: bool = False,
    reuse: Optional[str] = None,
) -> Iterator[Tuple[Optional[str], MergeOutcome]]:
    """Materialize ``base`` plus every head in a worktree, ready for validation.

    The merge itself happens in the object database (:func:`merge_sequence`), so
    a conflicted set costs milliseconds and never touches the filesystem at all.
    Only a *clean* set gets checked out — which is the only case where anything
    wanted to run tests anyway.

    Yields ``(worktree_path, outcome)``. On a conflict the path is ``None`` and
    the outcome names the change that failed (``outcome.order[-1]``) and the
    conflicting files — that attribution is what lets the solver shrink straight
    to the suspects instead of halving blindly.

    Args:
        reuse: An existing worktree to check the merge commit out into, instead
            of creating a fresh one. This is the seam that makes expensive
            per-tree setup (``npm install``, a virtualenv, a build cache)
            survive across evaluations; see
            :func:`mergeset.validation.staged_validation`.
    """
    merged = merge_sequence(repo, base, heads)
    if not merged.ok:
        yield (
            None,
            MergeOutcome(
                ok=False,
                conflicting_files=merged.conflicting_files,
                order=merged.order,
                detail=merged.detail,
            ),
        )
        return
    outcome = MergeOutcome(ok=True, order=merged.order, detail=merged.commit or "")

    if reuse:
        reuse = os.path.abspath(os.path.expanduser(str(reuse)))
        if not os.path.isdir(reuse) or not git(reuse, "rev-parse", "--git-dir").ok:
            yield (
                None,
                MergeOutcome(
                    ok=False,
                    reason="error",
                    order=merged.order,
                    detail=(
                        f"reuse_worktree={reuse!r} is not a git worktree. Create one "
                        "with mergeset.gitops.persistent_worktree(repo, base, path), "
                        "and pass an absolute path (it must be a str, not True)."
                    ),
                ),
            )
            return
        checkout = git(reuse, "checkout", "--force", "--detach", merged.commit)
        if not checkout.ok:
            yield (
                None,
                MergeOutcome(
                    ok=False,
                    reason="error",
                    order=merged.order,
                    detail=f"could not check out into {reuse}: {checkout.stderr.strip()}",
                ),
            )
            return
        git(reuse, "clean", "-fd")
        yield reuse, outcome
        return

    made_root = not root
    root = root or tempfile.mkdtemp(prefix=TEMP_ROOT_PREFIX)
    os.makedirs(root, exist_ok=True)
    path = tempfile.mkdtemp(prefix="wt-", dir=root)
    os.rmdir(path)  # `git worktree add` wants to create it
    added = False
    try:
        add = add_worktree(repo, path, merged.commit)
        if not add.ok:
            yield (
                None,
                MergeOutcome(
                    ok=False,
                    reason="error",
                    order=merged.order,
                    detail=f"could not create worktree: {add.stderr.strip()}",
                ),
            )
            return
        added = True
        yield path, outcome
    finally:
        try:
            if added and not keep:
                remove_worktree(repo, path)
        finally:  # an interrupt is raised once the worktree is gone
            if made_root and not (added and keep):
                remove_if_empty(root)


def add_worktree(repo: str, path: str, commit: str, *, check: bool = False):
    """A detached worktree of ``commit`` at ``path``; :func:`git`'s result."""
    with _WRITING:
        return git(repo, "worktree", "add", "--detach", path, commit, check=check)


#: A signal can still end a process that has only begun to be one of its :data:`OWN_GROUP`.
_TRIES_TO_REMOVE = 3


def remove_worktree(repo: str, path: str) -> None:
    """Remove the worktree at ``path``, and what git keeps about it.

    To the end, also when Ctrl-C is pressed meanwhile: whoever presses it once to stop a
    check often presses it again, and git stopped half-way leaves the folder.
    """

    def remove():
        with _WRITING:
            for _ in range(_TRIES_TO_REMOVE):
                removal = git(repo, "worktree", "remove", "--force", path, apart=True)
                if removal.returncode >= 0:  # else a signal ended it
                    break
            git(repo, "worktree", "prune", apart=True)

    _to_the_end(remove)


def _to_the_end(work: Callable[[], object]) -> None:
    """Do ``work``, and raise a Ctrl-C that comes meanwhile once it is done.

    In a thread: Python interrupts the main one only. One that comes in the moment
    before the thread runs is raised at once, and so is what another signal's handler
    raises: ``work`` then goes on by itself, if it has begun.
    """
    failed: List[BaseException] = []
    done = threading.Event()  # `Thread.join` takes an interrupted wait for the end

    def run():
        try:
            work()
        except BaseException as exc:  # noqa: BLE001 - raised again below
            failed.append(exc)
        finally:
            done.set()

    threading.Thread(target=run, name="mergeset-to-the-end").start()
    interrupt = None
    while not done.is_set():
        try:
            done.wait()
        except KeyboardInterrupt as exc:
            interrupt = exc
    if interrupt or failed:
        raise interrupt or failed[0]


#: Prefix of the temporary folder made to hold one worktree.
TEMP_ROOT_PREFIX = "mergeset-"


def remove_if_empty(folder: str) -> None:
    """Remove ``folder`` if nothing is in it; leave it alone otherwise."""
    try:
        os.rmdir(folder)
    except OSError:
        pass


def persistent_worktree(repo: str, base: str, path: str) -> str:
    """Create (once) a worktree meant to be reused across many evaluations.

    Reusing one tree is what makes an expensive setup step amortizable: install
    dependencies once, then check out each candidate merge into the same
    directory. Returns ``path``.
    """
    if not os.path.isdir(os.path.join(path, ".git")) and not os.path.exists(path):
        add_worktree(repo, path, base, check=True)
    return path


def create_integration_branch(
    repo: str,
    name: str,
    base: str,
    heads: Sequence[Tuple[ChangeId, str]],
    *,
    force: bool = False,
) -> Tuple[bool, str]:
    """Create a local branch holding ``base`` + all heads, for manual testing.

    Only ever creates *new* local branches. Never touches an existing branch
    unless ``force`` is passed explicitly, and never pushes anything.

    Returns:
        ``(created, message)``.
    """
    exists = git(repo, "rev-parse", "--verify", f"refs/heads/{name}").ok
    if exists and not force:
        return False, f"branch {name} already exists; refusing to touch it"
    with merged_worktree(repo, base, heads) as (path, outcome):
        if path is None:
            return False, f"merge failed: {outcome.detail or 'conflict'}"
        sha = git(path, "rev-parse", "HEAD", check=True).stdout.strip()
    res = git(repo, "branch", "--force" if force else "--no-track", name, sha)
    if not res.ok:
        return False, res.stderr.strip()
    return True, sha
