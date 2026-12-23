"""The oracle: turn a change set into a verdict by merging, then validating.

This is the expensive seam of the whole package, and it is assembled from two
injected pieces — a *merge function* and a *validation function* — so that every
part of it can be replaced without touching the search.

The default merge is a plain sequential ``git merge`` in a throwaway worktree:
any textual conflict is a failure, and the conflicting files are recorded. An
**AI-assisted** mode is available (and is intended as the default when running
inside a Claude Code subagent): on a textual conflict a resolver may attempt a
fix under a strict policy — mechanical conflicts only, never a semantic guess —
and the result is *flagged* as "mergeable with assisted resolution" with the
resolution diff saved. It is never silently reported as a clean merge.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Dict, Iterable, Mapping, Optional, Sequence, Tuple

from mergeset.base import (
    Change,
    ChangeId,
    ChangeSet,
    Evaluation,
    NO_RESOLVER,
    UNKNOWN_FINGERPRINT,
    MergeOutcome,
    OracleGuard,
    Stage,
    ValidationOutcome,
    Verdict,
    set_key,
)
from mergeset.gitops import (
    TEMP_ROOT_PREFIX,
    add_worktree,
    git,
    git_names,
    is_ancestor,
    merged_worktree,
    remove_if_empty,
    remove_worktree,
    resolve,
)
from mergeset.oracle_delta import (
    OracleDelta,
    focused,
    guard_paths,
    overlay,
    run_overlaid,
)
from mergeset.stacks import Dependencies, tips
from mergeset.validation import pytest_validation, run_program

#: Where a resolved merge commit is kept reachable (``<prefix><sha>``), so a
#: log that outlives ``git gc``'s grace period can still be confirmed.
RESOLVED_REF_PREFIX = "refs/mergeset/resolved/"

#: A resolver: ``(worktree, conflicting_files) -> (resolved?, diff)``.
Resolver = Callable[[str, Sequence[str]], Tuple[bool, str]]

#: The attribute a resolver carries to say how it resolves (i2mint/mergeset#34).
RESOLVER_FINGERPRINT_ATTR = "resolver_fingerprint"


def resolver_fingerprint_of(resolver: Optional[Resolver]) -> str:
    """How ``resolver`` resolves conflicts, as the string a log row records.

    A row whose outcome a resolver decided (an assisted merge, or a conflict
    left standing) answers only runs that resolve the same way: see
    :attr:`mergeset.base.Evaluation.merge_dependent`. ``None`` resolves
    nothing (:data:`~mergeset.base.NO_RESOLVER`); a resolver that cannot say
    how it resolves records :data:`~mergeset.base.UNKNOWN_FINGERPRINT`, which
    matches only other such rows. A user resolver may set
    ``resolver.resolver_fingerprint = 'my-resolver-v2'``.

    >>> resolver_fingerprint_of(None)
    'none'
    >>> resolver_fingerprint_of(lambda worktree, files: (False, ''))
    'unknown'
    >>> resolver_fingerprint_of(claude_code_resolver()).startswith('claude-code:')
    True
    """
    if resolver is None:
        return NO_RESOLVER
    value = getattr(resolver, RESOLVER_FINGERPRINT_ATTR, None)
    return str(value) if value not in (None, "") else UNKNOWN_FINGERPRINT


def merge_order(
    subset: ChangeSet, changes: Dict[ChangeId, Change]
) -> Sequence[ChangeId]:
    """A deterministic merge order for a change set.

    Order should not matter when merges are clean; when it does, the run is
    recorded with the order that was used so the result stays reproducible.
    Stacked changes are merged parent-first; otherwise smallest-first, which
    surfaces the cheap conflicts early.

    >>> merge_order(frozenset({'b', 'a'}), {})
    ['a', 'b']
    """

    def sort_key(cid: ChangeId):
        change = changes.get(cid)
        meta = change.meta if change else {}
        stacked_on = meta.get("stacked_on")
        return (1 if stacked_on else 0, meta.get("additions") or 0, cid)

    return sorted(subset, key=sort_key)


def git_oracle(
    repo: str,
    base: str,
    changes: Iterable[Change],
    *,
    validate: Optional[Callable[[str], ValidationOutcome]] = None,
    resolver: Optional[Resolver] = None,
    resolution: Optional[Callable[[ChangeSet], Optional[MergeOutcome]]] = None,
    answers: Optional[dict] = None,
    depends_on: Optional[Dependencies] = None,
    reuse_worktree: Optional[str] = None,
    worktree_root: Optional[str] = None,
    keep_worktrees: bool = False,
    oracle_deltas: Optional[Mapping[ChangeId, OracleDelta]] = None,
    on_event: Optional[Callable[[str, dict], None]] = None,
) -> Callable[[ChangeSet], Evaluation]:
    """Build the evaluator: merge the set onto ``base``, then validate the tree.

    Args:
        repo: Path to the git repository (worktrees are created off it).
        base: The commit everything is merged onto.
        changes: The changes in play; only their ids are passed around later.
        validate: ``worktree -> ValidationOutcome``. Defaults to a fail-fast
            pytest run; see :mod:`mergeset.validation` for the alternatives.
        resolver: Optional AI-assisted conflict resolver. When given, a textual
            conflict is offered to it; a success is recorded with
            ``merge.assisted = True``, the diff kept, and the resolved merge
            commit kept as ``merge.resolved_commit``.
        resolution: ``subset -> MergeOutcome`` of an earlier assisted
            resolution of that set, or ``None`` -- the alternative to
            ``resolver`` for a deeper tier (i2mint/mergeset#30). A conflicting
            set is then not resolved again: the recorded commit is checked out,
            once it is shown to hold the base and every head, so every tier
            validates the very tree the first one did and the resolver is paid
            once. A conflict with no usable recorded resolution is an
            ``ERROR``, never a guess.
        answers: What ``resolver`` did with each conflict so far, by content.
            Give several oracles one dict and a conflict is offered to the
            resolver once for all of them, and resolved the same way in each
            (i2mint/mergeset#81). Default: this oracle's own.
        depends_on: ``child -> parent`` for stacked changes. Only the *tips* of
            a set are merged, because merging a tip already brings its
            ancestors; merging them explicitly is wasted work and perturbs the
            merge order for no reason.
        reuse_worktree: An existing worktree to check every candidate merge out
            into, instead of a fresh one per evaluation. This is what makes an
            expensive per-tree setup (dependency install, build cache)
            amortizable across the whole run.
        worktree_root: Where throwaway worktrees go. Default: a temp dir.
        keep_worktrees: Keep them for inspection (they add up fast).
        oracle_deltas: Each change's oracle delta
            (:func:`mergeset.oracle_delta.git_oracle_deltas`). When given, a
            set of two or more that passes and holds a change that edits or
            removes tests is run again with the base's version of what it
            rewrote, and the result is kept as ``Evaluation.oracle_guard``
            (ADR 0045). The verdict stays the merged tree's; the guard is a
            flag, like an assisted merge, never a silent pass.
        on_event: ``(event, payload)`` progress callback.

    Returns:
        ``evaluate(subset) -> Evaluation``. Wrap it in
        ``EvaluationLog.caching`` before handing it to the solver.
    """
    if resolver is not None and resolution is not None:
        raise ValueError(
            "Pass `resolver` (resolve conflicts now) or `resolution` (reuse "
            "resolutions recorded earlier), not both."
        )
    by_id = {c.id: c for c in changes}
    parents = dict(depends_on or {})
    validate = validate or pytest_validation()
    emit = on_event or (lambda name, payload: None)
    # The resolver's answer to a conflict: a superset meets the same conflict
    # again and must not pay for it again.
    answers = {} if answers is None else answers
    deltas = {cid: d for cid, d in (oracle_deltas or {}).items() if d.rewrites}
    # change id -> (guardable paths, skipped paths): judged once per change,
    # on the change's own code, and reused by every set that holds it.
    guardable: Dict[ChangeId, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {}
    unjudged: set = set()  # the changes that do not pass alone
    guarding = threading.Lock()

    reused = (
        os.path.abspath(os.path.expanduser(reuse_worktree)) if reuse_worktree else None
    )

    def guardable_of(
        cid: ChangeId, holding: str
    ) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
        """Judged once per change, and only once a set holding it has passed.

        ``holding`` is the worktree the passing set is in: when it is the
        reused one, the baseline gets a fresh worktree rather than take it.
        """
        if cid not in guardable:
            delta = deltas[cid]
            emit("oracle_baseline", {"change": cid, "paths": list(delta.rewritten)})

            def run(paths):
                return run_overlaid(
                    repo,
                    base,
                    [(cid, by_id[cid].head)],
                    overlay_from=base,
                    paths=paths,
                    validate=validate,
                    kinds=delta.kinds,
                    worktree_root=worktree_root,
                    reuse_worktree=None if reused == holding else reuse_worktree,
                )

            fails_alone = []

            def passes_alone() -> bool:
                if not run(()).ok:
                    fails_alone.append(cid)
                return not fails_alone

            guardable[cid] = guard_paths(
                run, delta.rewritten, delta.kinds, passes_alone=passes_alone
            )
            if fails_alone:
                unjudged.add(cid)
        return guardable[cid]

    def guard(worktree: str, rewriting) -> OracleGuard:
        """Run the base's version of what the set's rewriters rewrote."""
        plan = {cid: guardable_of(cid, worktree) for cid in rewriting}
        # A path some rewriter here could not guard (its own code changes what
        # the base's version checks) is restored for none of them.
        unusable = {p for _, skipped in plan.values() for p in skipped}
        restored, skipped, kinds = {}, {}, {}
        for cid, (paths, lost) in plan.items():
            kinds.update(deltas[cid].kinds)
            keep = tuple(p for p in paths if p not in unusable)
            dropped = tuple(lost) + tuple(p for p in paths if p in unusable)
            if keep:
                restored[cid] = keep
            if dropped:
                skipped[cid] = dropped
        paths = sorted({p for ps in restored.values() for p in ps})
        if not paths:
            return OracleGuard(restored={}, skipped=skipped, shown=True)
        emit("oracle_guard", {"paths": paths})
        overlay(worktree, base, paths)
        result = focused(validate, paths, kinds)(worktree)
        return OracleGuard(
            restored=restored,
            skipped=skipped,
            ok=result.ok,
            failing_tests=result.failing_tests,
            failing_files=result.failing_files,
            detail="" if result.ok else (result.stdout_tail or "")[-1500:],
            shown=True,  # `focused` answers with nothing else
            unjudged={cid: ps for cid, ps in restored.items() if cid in unjudged},
        )

    def evaluate(subset: ChangeSet) -> Evaluation:
        started = time.time()
        subset = frozenset(subset)
        # The empty set is not "trivially good": it is the base, and running
        # the validator on it is how a broken base or a wrong test command
        # becomes a refusal instead of n confident failures.
        order: Sequence[ChangeId] = ()
        if subset:
            to_merge = tips(subset, parents) if parents else subset
            order = merge_order(to_merge, by_id)
        heads = [(cid, by_id[cid].head) for cid in order]
        # Guarded only after it passes: a set that fails pays for no baseline.
        rewriting = sorted(subset & deltas.keys()) if len(subset) >= 2 else []
        oracle_guard = None
        emit("merging", {"subset": set_key(subset), "order": list(order)})
        with merged_worktree(
            repo,
            base,
            heads,
            root=worktree_root,
            keep=keep_worktrees,
            reuse=reuse_worktree,
        ) as (worktree, outcome):
            assisted_tree = None
            if worktree is None and outcome.conflicting_files:
                if resolver is not None:
                    worktree, outcome = _try_assisted(
                        repo,
                        base,
                        heads,
                        outcome,
                        resolver,
                        worktree_root,
                        emit,
                        answers,
                    )
                elif resolution is not None:
                    worktree, outcome = _reuse_resolution(
                        repo,
                        base,
                        heads,
                        outcome,
                        resolution(subset),
                        worktree_root=worktree_root,
                        reuse=reused,
                    )
                # Ours to remove: `merged_worktree` only cleans up its own.
                if worktree is not None and worktree != reused:
                    assisted_tree = worktree
            if worktree is None:
                failed = outcome.reason == "conflict"
                return Evaluation(
                    subset=subset,
                    verdict=Verdict.FAIL if failed else Verdict.ERROR,
                    stage=Stage.MERGE,
                    merge=outcome,
                    duration=time.time() - started,
                    note=(
                        "textual merge conflict"
                        if failed
                        else f"could not evaluate: {outcome.detail}"
                    ),
                )
            emit("validating", {"subset": set_key(subset)})
            try:
                validation = validate(worktree)
                if validation.ok and rewriting:
                    with guarding:  # the baselines are judged once for all sets
                        oracle_guard = guard(worktree, rewriting)
            finally:
                if assisted_tree is not None and not keep_worktrees:
                    _remove_worktree(repo, assisted_tree)
        return Evaluation(
            subset=subset,
            verdict=Verdict.PASS if validation.ok else Verdict.FAIL,
            stage=Stage.VALIDATE,
            merge=outcome,
            validation=validation,
            oracle_guard=oracle_guard,
            duration=time.time() - started,
            note=(
                "assisted resolution"
                if outcome.assisted
                else "base alone"
                if not subset
                else ""
            ),
        )

    return evaluate


def oracle_resolving_as(
    oracle: Callable[..., Callable[[ChangeSet], Evaluation]],
    *,
    resolver: Optional[Resolver],
    answers: dict,
    recorded: Callable[[ChangeSet], Optional[Evaluation]],
) -> Callable[[ChangeSet], Evaluation]:
    """An oracle that merges each set as another one did, or would.

    ``oracle(**merging)`` builds it (:func:`git_oracle` with everything but how
    conflicts are settled); ``recorded(subset)`` is the other oracle's row for that very
    set, and ``answers`` the resolver's answers it shares. A set the resolver has settled
    before is checked on that same tree, or fails as it did; any other is offered to the
    resolver, whose answer the other oracle then finds in ``answers``.
    """
    if resolver is None:
        return oracle()
    resolving = oracle(resolver=resolver, answers=answers)

    def merge_of(subset: ChangeSet) -> Optional[MergeOutcome]:
        row = recorded(subset)
        return row.merge if row is not None else None

    reusing = oracle(resolution=merge_of)

    def evaluate(subset: ChangeSet) -> Evaluation:
        merge = merge_of(subset)
        if merge is not None and not merge.ok and merge.reason == "conflict":
            return Evaluation(
                subset=frozenset(subset),
                verdict=Verdict.FAIL,
                stage=Stage.MERGE,
                merge=merge,
                note="textual merge conflict",
            )
        if merge is not None and merge.resolved_commit:
            result = reusing(subset)
            if result.verdict is not Verdict.ERROR:  # else the commit is gone
                return result
        return resolving(subset)

    return evaluate


def _conflict_key(path) -> tuple:
    """What the resolver is shown, by content: per conflicted file its base, ours and theirs blob ids."""
    rows = git_names(path, "ls-files", "-u")
    stages: dict = {}
    for row in rows:
        meta, _, name = row.partition("\t")
        _, oid, stage = meta.split()
        stages.setdefault(name, {})[stage] = oid
    return tuple(
        sorted((name, tuple(sorted(st.items()))) for name, st in stages.items())
    )


def _resolved_blobs(path, files) -> dict:
    """``{file: (mode, blob id) | None}`` of the files in the resolver's commit (``None`` = deleted)."""
    out = {}
    for name in files:
        listed = git_names(path, "--literal-pathspecs", "ls-tree", "HEAD", "--", name)
        mode_type_oid = listed[0].split()[:3] if listed else None
        out[name] = (mode_type_oid[0], mode_type_oid[2]) if mode_type_oid else None
    return out


def _replay_resolution(path, blobs) -> bool:
    """Apply stored resolved files to the conflicted merge in ``path`` and commit it."""
    for name, blob in blobs.items():
        if blob is None:
            done = git(path, "--literal-pathspecs", "rm", "-f", "-q", "--", name).ok
        else:
            mode, oid = blob
            done = (
                git(
                    path, "update-index", "--add", "--cacheinfo", f"{mode},{oid},{name}"
                ).ok
                and git(path, "checkout-index", "-f", "--", name).ok
            )
        if not done:
            return False
    return git(
        path,
        "-c",
        "user.email=mergeset@localhost",
        "-c",
        "user.name=mergeset",
        "commit",
        "--no-edit",
    ).ok


def _try_assisted(
    repo, base, heads, outcome, resolver, worktree_root, emit, answers=None
):
    """Second attempt at a conflicted merge, offering each conflict to ``resolver``.

    Every head is merged, in order, and each one that conflicts is offered to
    the resolver in turn. An earlier version stopped at the first conflict and
    handed that half-merged tree to the resolver: the heads after it were never
    merged, yet the row claimed the whole set. The resolved merge commit is
    kept, so a deeper tier can validate the same tree (#30).

    ``answers`` remembers, by the content of the conflict, what the resolver did
    with it (a resolution or a decline), so the same conflict met again inside a
    superset is answered without calling the resolver. A replayed resolution is
    vouched for like a fresh one; a resolver that raised is never remembered.
    """
    answers = {} if answers is None else answers
    emit("assisted_merge", {"files": list(outcome.conflicting_files)})
    path = _new_worktree(repo, base, worktree_root)
    if path is None:
        return None, outcome
    diffs = []
    merged = [base]
    for _, head in heads:
        merged.append(head)
        before = resolve(path, "HEAD")
        if _merge_into(path, head):
            continue
        conflicted = git_names(path, "diff", "--name-only", "--diff-filter=U")
        key = _conflict_key(path)
        known = answers.get(key) if key else None
        if known is not None and known[0] == "declined":
            emit("assisted_reuse", {"files": conflicted, "declined": True})
            _remove_worktree(repo, path)
            return None, outcome
        if known is not None and _replay_resolution(path, known[1]):
            emit("assisted_reuse", {"files": conflicted, "declined": False})
            if not _vouches_for(path, before, head, merged, conflicted):
                _remove_worktree(repo, path)
                return None, outcome
            diffs.append(known[2])
            continue
        if known is not None:  # the stored answer no longer applies: ask again
            git(path, "reset", "--hard", "-q", before)
            if _merge_into(path, head):
                continue
        try:
            resolved, diff = resolver(
                path, conflicted or list(outcome.conflicting_files)
            )
        except Exception as exc:  # noqa: BLE001 - any failure of the resolver
            # The experiment could not be run (ADR 0017, 0036): a timeout says
            # nothing about whether the conflict is resolvable, and a FAIL row
            # would be reused by every later run, which would never ask again.
            _remove_worktree(repo, path)
            return None, MergeOutcome(
                ok=False,
                reason="error",
                conflicting_files=outcome.conflicting_files,
                order=outcome.order,
                detail=f"the conflict resolver raised {type(exc).__name__}: {exc}",
            )
        if not (resolved and _vouches_for(path, before, head, merged, conflicted)):
            if key:
                answers[key] = ("declined",)
            _remove_worktree(repo, path)
            return None, outcome
        if key:
            answers[key] = ("resolved", _resolved_blobs(path, conflicted), diff)
        diffs.append(diff)
    sha = resolve(path, "HEAD")
    # Reachable from a ref, or `git gc` prunes it once the worktree is gone and
    # every deep tier after that refuses the set. A new hidden ref, never a
    # branch, and never one that existed before (D12, widened by ADR 0031).
    git(repo, "update-ref", f"{RESOLVED_REF_PREFIX}{sha}", sha, "")
    return path, MergeOutcome(
        ok=True,
        conflicting_files=outcome.conflicting_files,
        assisted=True,
        assist_diff="\n".join(diffs),
        order=outcome.order,
        detail="conflict resolved by assisted merge; review the diff",
        resolved_commit=sha,
    )


def _vouches_for(path, before, head, merged, conflicted) -> bool:
    """Whether the resolver's commit is a resolution of *this* conflict, and only that.

    What gets validated must be exactly the commit that is recorded, holding
    everything merged so far, and differing from git's own merge of ``head``
    only in the files that conflicted. A resolver that took one side wholesale
    (dropping earlier heads, or ``merge -s ours`` keeping a head's commit but
    not its work) or left the merge unfinished has declined, whatever it says.
    Files it left outside the commit (``__pycache__``, a build) are not a
    decline -- they are removed, ignored ones too, so the tree validated here
    is the one a deeper tier checks out.
    """
    unfinished = git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD").ok
    tracked = git(path, "status", "--porcelain", "--untracked-files=no").stdout
    if unfinished or tracked.strip() or _missing(path, "HEAD", merged):
        return False
    auto = git(path, "merge-tree", "--write-tree", before, head).stdout.split()
    if not auto:
        return False
    changed = git_names(path, "diff", "--name-only", auto[0], "HEAD")
    if not set(changed) <= set(conflicted):
        return False
    git(path, "clean", "-fdxq")
    return True


def _missing(repo, commit, revs) -> list:
    """The revisions in ``revs`` that ``commit`` does not hold."""
    return [rev for rev in revs if not is_ancestor(repo, rev, commit)]


def _reuse_resolution(repo, base, heads, outcome, recorded, *, worktree_root, reuse):
    """Check out a recorded assisted resolution, once it is shown to still apply.

    It applies when the commit still exists and holds the base and every head
    being merged now: then it is the merge of exactly this set, conflicts
    resolved the way the first tier's resolver resolved them. Anything else is
    refused as an ``error`` -- a set that was never validated has told us
    nothing, and resolving it again would validate a different tree.
    """
    sha = recorded.resolved_commit if recorded is not None else None

    def refuse(why: str):
        return None, MergeOutcome(
            ok=False,
            reason="error",
            conflicting_files=outcome.conflicting_files,
            order=outcome.order,
            detail=f"conflict, and {why}",
        )

    if not sha:
        return refuse(
            "no assisted resolution of it was recorded to reuse (rows written "
            "before resolutions were kept record none; re-run the first tier "
            "with a fresh log)"
        )
    exists = git(repo, "cat-file", "-e", f"{sha}^{{commit}}").ok
    if not exists:
        return refuse(f"its recorded resolution {sha[:8]} no longer exists")
    missing = _missing(repo, sha, [base, *(h for _, h in heads)])
    if missing:
        return refuse(
            f"its recorded resolution {sha[:8]} no longer applies: it does not "
            f"hold {', '.join(m[:8] for m in missing)}"
        )
    if reuse:
        if not git(reuse, "checkout", "--force", "--detach", sha).ok:
            return refuse(f"{sha[:8]} could not be checked out into {reuse}")
        git(reuse, "clean", "-fd")
        path = reuse
    else:
        path = _new_worktree(repo, sha, worktree_root)
        if path is None:
            return refuse(f"no worktree could be created at {sha[:8]}")
    return path, replace(
        recorded,
        order=outcome.order,
        detail=f"reused the assisted resolution {sha[:8]} recorded earlier",
    )


def _new_worktree(repo, commit, worktree_root) -> Optional[str]:
    """A fresh detached worktree at ``commit``, under ``worktree_root``."""
    import tempfile

    root = worktree_root or tempfile.mkdtemp(prefix=TEMP_ROOT_PREFIX)
    os.makedirs(root, exist_ok=True)
    path = tempfile.mkdtemp(prefix="assist-", dir=root)
    os.rmdir(path)
    if not add_worktree(repo, path, commit).ok:
        return None
    return path


def _merge_into(path, head) -> bool:
    """Merge ``head`` into the worktree at ``path``; False leaves it conflicted."""
    return git(
        path,
        "-c",
        "user.email=mergeset@localhost",
        "-c",
        "user.name=mergeset",
        "merge",
        "--no-edit",
        "--no-ff",
        head,
    ).ok


def _remove_worktree(repo, path) -> None:
    """Remove a worktree, and the temporary folder made to hold it."""
    import tempfile

    try:
        remove_worktree(repo, path)
    finally:  # an interrupt is raised once the worktree is gone
        parent = os.path.dirname(path)
        if os.path.basename(parent).startswith(TEMP_ROOT_PREFIX) and os.path.samefile(
            os.path.dirname(parent), tempfile.gettempdir()
        ):
            remove_if_empty(parent)


def _names_on_one_line(files: Iterable[str]) -> str:
    """``files`` as a JSON list with no line break of any kind: one in a name must not add
    a line to the policy it is written in.

    >>> print(_names_on_one_line(['café', 'a\\nb', 'c\\u2028d']))
    ["café", "a\\nb", "c\\u2028d"]
    """
    listed = json.dumps(list(files), ensure_ascii=False)
    # JSON escapes the breaks below U+0020; these three are the others.
    return re.sub("[\x85\u2028\u2029]", lambda m: f"\\u{ord(m[0]):04x}", listed)


def claude_code_resolver(
    *, timeout: float = 300.0, command: str = "claude"
) -> Resolver:
    """Resolve conflicts with a Claude Code subagent, under a strict policy.

    The policy is in the prompt and is deliberately narrow: mechanical conflicts
    only (import blocks, changelog entries, adjacent independent edits, lockfile
    regeneration), and an explicit refusal whenever the resolution requires
    guessing intent. Anything it does resolve is flagged and its diff kept.

    ``command`` is the program's name or path. It is run as ``command -p`` in the worktree
    and reads the prompt on its standard input, not as an argument: on Windows npm installs
    ``claude`` as a ``.cmd`` file, and ``cmd.exe`` would cut it at its first line break.
    """
    policy = (
        "You are resolving a git merge conflict inside a throwaway worktree.\n"
        "POLICY — follow exactly:\n"
        "1. Resolve ONLY mechanical conflicts: both sides added imports, both "
        "appended to a list/changelog, edits to adjacent but independent lines, "
        "regenerable lockfiles.\n"
        "2. NEVER guess intent. If resolving requires deciding which behaviour is "
        "correct, STOP and print exactly: UNRESOLVED\n"
        "3. Do not modify anything that is not conflicted.\n"
        "4. When done, `git add` the resolved files and `git commit --no-edit`, "
        "then print exactly: RESOLVED\n"
        "Conflicted files: {files}\n"
    )

    def resolve(worktree: str, files: Sequence[str]) -> Tuple[bool, str]:
        output, _, timed_out = run_program(
            [command, "-p"],
            cwd=worktree,
            timeout=timeout,
            input=policy.format(files=_names_on_one_line(files)),
            encoding="utf-8",
        )
        if timed_out:
            raise subprocess.TimeoutExpired([command, "-p"], timeout, output)
        if "UNRESOLVED" in output or "RESOLVED" not in output:
            return False, output[-2000:]
        unmerged = git(
            worktree, "diff", "--name-only", "--diff-filter=U"
        ).stdout.strip()
        if unmerged:
            return False, f"resolver claimed success but left conflicts: {unmerged}"
        diff = git(worktree, "show", "--stat", "--patch", "HEAD").stdout
        return True, diff[:20000]

    # What decides which conflicts it resolves: the policy, the command that
    # runs it, and how long it may take. A timeout is an ERROR now (ADR 0036) and
    # never a recorded row, but the timeout stays in the spec: dropping it would
    # change every existing fingerprint and orphan the logs pinned to it.
    spec = json.dumps([policy, command, float(timeout)])
    digest = hashlib.sha256(spec.encode()).hexdigest()[:16]
    setattr(resolve, RESOLVER_FINGERPRINT_ATTR, f"claude-code:{digest}")
    return resolve
