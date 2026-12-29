"""Command line surface.

The durable part is ``_dispatch_funcs`` — a plain list of plain functions. Only
the last line binds it to an adapter, so the library stays free of any CLI
library and a second surface (HTTP, MCP) is the same list projected differently.


Note the deliberate absence of ``from __future__ import annotations``: it turns
every hint into a string, and the CLI adapter reads the real annotations to
decide that ``--max-seconds`` is a float rather than the string ``"600"``.
"""

import codecs
import functools
import math
import os
import re
import sys
from types import MappingProxyType
from typing import Callable, Mapping, Optional, Sequence

from mergeset.analysis import analyze as _analyze
from mergeset.analysis import unreadable_log_notes
from mergeset.base import NO_RESOLVER, CapabilityError, MergesetError, Verdict
from mergeset.gitops import create_integration_branch, git, printable
from mergeset.oracle import claude_code_resolver
from mergeset.solve import SHRINKS
from mergeset.log import EvaluationLog, rewriters_recorded
from mergeset.report import (
    REPORT_FORMATS,
    markdown_report,
    stage_breakdown,
    write_reports,
)
from mergeset.tiers import Tier, analyze_tiered as _analyze_tiered
from mergeset.storage import (
    artifact_store,
    evaluation_log_path,
    run_key,
    slash_separated_keys,
)
from mergeset.skills import install_skills as _install_skills
from mergeset.sources import (
    branch_changes,
    fetch_failed_steps,
    fetch_pull_requests,
    local_branch_names,
    pr_changes,
)
from mergeset.validation import (
    ValidationStage,
    command_validation,
    file_fingerprint,
    flake_tolerant,
    merge_only_validation,
    pytest_validation,
    staged_validation,
)


def _split_pair(spec: str, flag: str) -> tuple:
    """``'name:value'`` -> ``('name', 'value')``, with a usable error otherwise."""
    name, sep, value = spec.partition(":")
    if not sep or not name.strip() or not value.strip():
        raise ValueError(
            f"{flag} expects 'name:value', got {spec!r}. "
            f"For example: {flag} 'test:pnpm run test'"
        )
    return name.strip(), value.strip()


def _staged(
    stages: Sequence[str],
    fingerprints: Sequence[str],
    optional: Sequence[str],
    timeout: Optional[float],
    inputs: Sequence[str] = (),
    narrow: Sequence[str] = (),
):
    """Build a staged validator from the repeatable CLI flags.

    This is what lets the CLI reach a real project. A single shell string can
    chain the same commands, but it throws away everything that matters: the
    setup stage stops being skippable (so a dependency install is paid on every
    evaluation), build and test failures collapse into one exit code, and a lint
    pass the project treats as advisory becomes a veto.
    """
    stage_names = [_split_pair(spec, "--validate-stage")[0] for spec in stages]
    fingerprint_paths = dict(
        _split_pair(f, "--validate-fingerprint") for f in fingerprints
    )
    optional_names = {name.strip() for name in optional}
    narrow_templates = {}
    for spec in narrow:
        name, template = _split_pair(spec, "--validate-narrow")
        if name in narrow_templates:
            raise ValueError(f"--validate-narrow names `{name}` twice.")
        narrow_templates[name] = template
    advisory = sorted(set(narrow_templates) & optional_names)
    if advisory:
        raise ValueError(
            f"--validate-narrow names {advisory[0]!r}, an optional stage: its "
            "failure never fails a set, so there is nothing to narrow. Drop it."
        )
    for label, names in (
        ("--validate-fingerprint", set(fingerprint_paths)),
        ("--validate-optional", optional_names),
        ("--validate-narrow", set(narrow_templates)),
    ):
        unknown = names - set(stage_names)
        if unknown:
            raise ValueError(
                f"{label} names no stage: {', '.join(sorted(unknown))}. "
                f"Declared stages are: {', '.join(stage_names) or '(none)'}."
            )
    built = []
    for spec in stages:
        name, command = _split_pair(spec, "--validate-stage")
        path = fingerprint_paths.get(name)
        built.append(
            ValidationStage(
                name,
                command,
                fingerprint=file_fingerprint(path) if path else None,
                timeout=timeout,
                required=name not in optional_names,
                narrow=narrow_templates.get(name),
            )
        )
    return staged_validation(built, inputs=inputs)


def _validator(
    *,
    merge_only: bool,
    validate_command: Optional[str],
    timeout: Optional[float],
    retries: int,
    validate_stage: Sequence[str] = (),
    validate_fingerprint: Sequence[str] = (),
    validate_optional: Sequence[str] = (),
    validate_input: Sequence[str] = (),
    validate_narrow: Sequence[str] = (),
):
    if merge_only:
        if validate_narrow:
            raise ValueError(
                "--validate-narrow says how to rerun only failing tests, but "
                "--merge-only runs no tests. Drop one of them."
            )
        return merge_only_validation()
    if validate_stage:
        validate = _staged(
            validate_stage,
            validate_fingerprint,
            validate_optional,
            timeout,
            inputs=validate_input,
            narrow=validate_narrow,
        )
    elif validate_command:
        if len(validate_narrow) > 1:
            raise ValueError(
                "--validate-narrow takes one template with --validate-command "
                f"(got {len(validate_narrow)}); 'stage:template' pairs are for "
                "--validate-stage."
            )
        validate = command_validation(
            validate_command,
            timeout=timeout,
            inputs=validate_input,
            narrow=validate_narrow[0] if validate_narrow else None,
        )
    else:
        if validate_narrow:
            raise ValueError(
                "--validate-narrow is for --validate-command or --validate-stage; "
                "the default pytest validator already narrows to its failing tests."
            )
        validate = pytest_validation(timeout=timeout, inputs=validate_input)
    return flake_tolerant(validate, retries=retries) if retries else validate


#: What a bare ``--tier NAME`` may look like. Anything with a space in it is far
#: more likely a ``name:command`` that lost its colon than a name.
_BARE_TIER = re.compile(r"^[\w.-]+$")

#: Flags that only mean something across tiers, by the keyword the CLI uses.
_TIER_ONLY_FLAGS = {
    "tier_cost": "--tier-cost",
    "confirm_budget_seconds": "--confirm-budget-seconds",
    "confirm_max_runs": "--confirm-max-runs",
    "confirm_max_sets": "--confirm-max-sets",
    "must_include": "--must-include",
}

#: Flags that describe the one validator a bare ``--tier NAME`` stands for.
_VALIDATOR_FLAGS = {
    "validate_command": "--validate-command",
    "validate_stage": "--validate-stage",
    "validate_fingerprint": "--validate-fingerprint",
    "validate_optional": "--validate-optional",
    "validate_narrow": "--validate-narrow",
    "merge_only": "--merge-only",
}


def _split_narrow(
    tiers: Sequence[str], narrow: Sequence[str], *, stages: Sequence[str] = ()
) -> tuple:
    """``--validate-narrow`` values, as those of tiers with a command, and the rest.

    A bare tier's own name is dropped from its template, since the validator it stands
    for takes a template without one (unless it is staged: then the names are stages').

    >>> _split_narrow(['unit', 'e2e:make e2e'], ['e2e:make e2e T={files}', 'unit:x {files}'])
    ({'e2e': 'make e2e T={files}'}, ['x {files}'])
    """
    flag = "--validate-narrow"
    commands = {
        name.strip(): bool(command.strip())
        for name, _, command in (spec.partition(":") for spec in tiers)
    }
    stage_names = {spec.partition(":")[0].strip() for spec in stages}
    of_tiers, rest = {}, []
    for spec in narrow:
        name = spec.partition(":")[0].strip()
        if commands.get(name):
            if name in stage_names:
                raise ValueError(
                    f"{flag} names `{name}`, which is both a stage and a tier. "
                    "Rename one of them."
                )
            if name in of_tiers:
                raise ValueError(f"{flag} names `{name}` twice.")
            of_tiers[name] = _split_pair(spec, flag)[1]
        elif stages:
            rest.append(spec)
        elif name in commands:
            rest.append(_split_pair(spec, flag)[1])
        elif tiers and _NAMED_TEMPLATE.match(spec):
            raise ValueError(
                f"{flag} names `{name}`, which is not a tier. Declared tiers are: "
                f"{', '.join(commands)}. If `{name}:` is part of the command, write "
                "the tier's name before it."
            )
        else:
            rest.append(spec)
    return of_tiers, rest


#: A template that starts with a name (two characters or more: ``C:\\...`` is a path).
_NAMED_TEMPLATE = re.compile(r"^\s*[\w.-]{2,}:")


def _tiers(
    specs: Sequence[str],
    costs: Sequence[str],
    *,
    make_validator: Callable[[], Callable],
    validator_flags: Sequence[str],
    timeout: Optional[float],
    retries: int,
    inputs: Sequence[str] = (),
    narrow: Mapping[str, str] = MappingProxyType({}),
    is_commit=lambda name: False,
) -> list:
    """Build the ordered tiers from ``--tier`` and ``--tier-cost``.

    ``'name:command'`` is a tier that runs one shell command. A bare ``name`` is
    the tier the ordinary validation flags describe (``--validate-stage`` and
    friends, or the default pytest run), which is how a staged validator becomes
    one rung: the stages compose *inside* a tier, the tiers compose *across*
    validators, each with its own log. At most one tier can be bare, since there
    is only one set of validation flags. ``'name:'`` (empty command) is the same
    bare tier, spelled so that it cannot be mistaken for anything else.
    ``inputs`` (``--validate-input``) joins every tier's fingerprint: a file a
    tier does not run only costs that tier a re-run when it changes.
    ``narrow`` maps a tier with a command to its ``--validate-narrow`` template.
    ``make_validator`` builds the bare tier's validator, and is only called
    when there is one: building it digests the inputs (#42).
    """
    tiers, bare = [], []
    for spec in specs:
        name, sep, command = spec.partition(":")
        explicit_bare = bool(sep) and not command.strip()
        if sep and not explicit_bare:
            name, command = _split_pair(spec, "--tier")
            validate = command_validation(
                command, timeout=timeout, inputs=inputs, narrow=narrow.get(name)
            )
            if retries:
                validate = flake_tolerant(validate, retries=retries)
        else:
            name = name.strip()
            if not _BARE_TIER.match(name):
                raise ValueError(
                    f"--tier expects 'name:command', or a bare name for the tier "
                    f"the --validate-* flags describe; got {spec!r}. For example: "
                    "--tier 'unit:pytest -x' 'e2e:pnpm run e2e'"
                )
            if not explicit_bare and is_commit(name):
                # `--tier` takes every value after it, so a branch, tag or sha
                # typed after the flag lands here instead of among the
                # candidates -- and would silently run as a tier.
                raise ValueError(
                    f"`{name}` names a commit in this repository, so it reads as "
                    "a branch that followed --tier rather than a tier. Put the "
                    f"branch names before --tier. If `{name}` really is the "
                    f"tier's name, spell it --tier '{name}:'."
                )
            bare.append(name)
            validate = None  # built below, once the flags are known to be usable
        tiers.append(Tier(name, validate))
    if len(bare) > 1:
        raise ValueError(
            f"Only one --tier can be a bare name ({', '.join(bare)} are); a bare "
            "tier is the one validator the --validate-* flags describe. Give the "
            "others a command: --tier 'name:command'."
        )
    if validator_flags and not bare:
        # Without a bare tier these flags would describe a validator no tier
        # runs, and dropping an option in silence is worse than refusing it.
        raise ValueError(
            f"{', '.join(validator_flags)} describe one validator, but no tier "
            "runs it. Name the tier it is with a bare --tier NAME, e.g. "
            "--validate-stage 'build:make' 'test:make test' --tier unit "
            "'e2e:make e2e'."
        )
    if bare:
        # Only now: building the validator digests the inputs (#42), which a
        # run about to be refused should not pay for (#51).
        built = make_validator()
        tiers = [
            Tier(t.name, built if t.validate is None else t.validate) for t in tiers
        ]
    declared = {}
    for spec in costs:
        name, value = _split_pair(spec, "--tier-cost")
        try:
            seconds = float(value)
        except ValueError:
            seconds = -1.0
        if not (seconds > 0 and math.isfinite(seconds)):
            raise ValueError(
                f"--tier-cost expects 'name:seconds' with finite seconds > 0, "
                f"got {spec!r}."
            )
        if name in declared:
            raise ValueError(f"--tier-cost names `{name}` twice.")
        declared[name] = seconds
    unknown = set(declared) - {t.name for t in tiers}
    if unknown:
        raise ValueError(
            f"--tier-cost names no tier: {', '.join(sorted(unknown))}. Declared "
            f"tiers are: {', '.join(t.name for t in tiers)}."
        )
    return [Tier(t.name, t.validate, cost=declared.get(t.name)) for t in tiers]


def _progress(event: str, payload: dict) -> None:
    interesting = {
        "merging": lambda p: f"  merging {', '.join(p['subset']) or '(base alone)'}",
        "validating": lambda p: f"  validating {', '.join(p['subset'])}",
        # A cache hit costs nothing; printing it makes a free re-run look like
        # minutes of work, and the shrink walks over the same set repeatedly.
        "evaluated": lambda p: (
            None
            if p.get("cached")
            else f"  -> {p['verdict']}: {', '.join(p['subset']) or '(base alone)'}"
        ),
        "offered": lambda p: (
            None
            if p.get("cached")
            else f"  offered to the resolver -> {p['verdict']}: {', '.join(p['subset'])}"
        ),
        "conflict": lambda p: f"  conflict: {', '.join(p['subset'])}",
        "maximal_good_set": lambda p: f"  MAXIMAL GOOD SET: {', '.join(p['subset'])}",
        "textual_conflict": lambda p: (
            f"  textual conflict: {p['pair'][0]} x {p['pair'][1]}"
        ),
        "component": lambda p: f"component: {', '.join(p['changes'])}",
        "assisted_merge": lambda p: f"  attempting assisted resolution of {p['files']}",
        "tier": lambda p: f"tier {p['name']} ({p['role']})",
        "aborted": lambda p: f"  ABORTED: {p['error']}",
        "tier_skipped": lambda p: f"  tier {p['name']} skipped: {p['why']}",
        "anytime": lambda p: f"  anytime: {p['summary']}",
    }
    render = interesting.get(event)
    if render:
        line = render(payload)
        if line:  # a renderer returns None for events not worth a line
            print(line, file=sys.stderr, flush=True)


def _persistent_worktree(repo: str, base: Optional[str], path: str) -> str:
    """Create the reusable worktree if it is not there yet, and return its path."""
    from mergeset.gitops import persistent_worktree

    return persistent_worktree(
        repo, base or "HEAD", os.path.abspath(os.path.expanduser(path))
    )


def _emit_reports(
    analysis,
    report_dir: Optional[str],
    title: str,
    *,
    formats: Sequence[str] = ("markdown", "html"),
    reports=None,
    run: Optional[str] = None,
) -> list:
    """Write the run's reports and return where they went.

    Naming and placement live in :func:`mergeset.report.write_reports`, so the
    CLI cannot drift from the library on where a report goes. ``report_dir`` is
    the explicit override for "put it right here", and it does overwrite,
    because that is what naming a directory asks for.
    """
    if report_dir:
        text_store, binary_store = (
            _dir_store(report_dir),
            _dir_store(report_dir, binary=True),
        )
        key = ""
    else:
        text_store, binary_store, key = reports, None, run or run_key(analysis.repo)

    written = write_reports(
        analysis,
        title=title,
        formats=formats,
        key=key,
        reports=text_store,
        binary_reports=binary_store,
    )
    store = text_store if text_store is not None else artifact_store("reports")
    return [_where(store, k) for k in written.values()]


def _dir_store(directory: str, *, binary: bool = False):
    """A store rooted at an explicit directory — ``str`` values, or ``bytes``."""
    from dol import Files, TextFiles, mk_dirs_if_missing

    os.makedirs(directory, exist_ok=True)
    # Same slash rule as the artifact store: one key namespace, every platform.
    cls = Files if binary else TextFiles
    return slash_separated_keys(mk_dirs_if_missing(cls(directory)))


def _where(store, key: str) -> str:
    """A human-facing location for ``key`` — a real path when there is one.

    Keys are always ``/``-separated; a path on this platform may not be, so the
    key is translated rather than concatenated.
    """
    rootdir = getattr(store, "rootdir", None)
    if not isinstance(rootdir, str):
        return key
    return os.path.join(rootdir, *key.split("/"))


def _repeatable(*params: str):
    """Make these list flags accumulate across repeats.

    argparse's default for a ``nargs='*'`` option keeps only the *last* use, so
    ``--tier a:x --tier b:y`` would silently be one tier. ``extend`` makes it
    two, and ``--tier a:x b:y`` still works. Declared through cw's plain
    ``_cw`` attribute, so this module still imports no CLI library (``main``
    keeps the type hints on, which a declaration would otherwise switch off).
    """
    params = {p: {"action": "extend", "nargs": "*"} for p in params}

    def mark(func):
        func._cw = {"params": params}
        return func

    return mark


_LIST_FLAGS = (
    "validate_stage",
    "validate_fingerprint",
    "validate_optional",
    "validate_input",
    "validate_narrow",
    "tier",
    "tier_cost",
    "must_include",
    "report_format",
)


@_repeatable(*_LIST_FLAGS)
def branches(
    branch: list[str],
    *,
    repo: str = ".",
    base: str = "HEAD",
    validate_command: Optional[str] = None,
    validate_stage: list = None,
    validate_fingerprint: list = None,
    validate_optional: list = None,
    validate_input: list = None,
    validate_narrow: list = None,
    merge_only: bool = False,
    narrow_to_failing: bool = False,
    tier: list = None,
    tier_cost: list = None,
    timeout: Optional[float] = None,
    retries: int = 0,
    max_evaluations: Optional[int] = None,
    max_seconds: Optional[float] = None,
    max_sets: Optional[int] = None,
    confirm_budget_seconds: Optional[float] = None,
    confirm_max_runs: Optional[int] = None,
    confirm_max_sets: Optional[int] = None,
    must_include: list = None,
    log_path: Optional[str] = None,
    trust_unpinned_log: bool = False,
    report_dir: Optional[str] = None,
    report_format: list = None,
    integration_branches: bool = False,
    reuse_worktree: Optional[str] = None,
    resolver: str = "none",
    no_pairwise: bool = False,
    no_decompose: bool = False,
    quiet: bool = False,
    at_once: int = 1,
    max_batch: Optional[str] = None,
    failure_rate: Optional[float] = None,
    fail_first: bool = False,
    shrink: str = "quickxplain",
    risk_from_history: bool = False,
    no_oracle_delta: bool = False,
) -> str:
    """Find maximal mergeable sets among the given branches.

    Exits 5 when it refused, with no report (the base fails its own check, an option it
    cannot use, a missing capability), and 3 when the run aborted (its report says where).
    0 says that there is a report, not that every change can land: the plan can be
    partial (a spent budget) or not confirmed by a deeper tier, and the report says so.

    Args:
        branch: Branch names, as positional arguments.
        repo: Path to the git repository.
        base: What to merge onto.
        validate_command: Shell command that validates a merged tree.
            Default: a fail-fast pytest run.
        validate_stage: ``'name:command'``, repeatable, in order — the way to
            describe a project whose validation is a sequence rather than one
            command (install, then build, then test, then lint). Each stage
            reports its own exit code, so "failed to build" stays
            distinguishable from "tests failed". Overrides --validate-command.
        validate_fingerprint: ``'stage:path'``, repeatable — skip that stage
            unless the file's contents changed. Point it at a lockfile and a
            slow dependency install is paid once per run instead of once per
            evaluation (pair it with --reuse-worktree).
        validate_optional: Stage name, repeatable — its failure is recorded but
            does not veto the set. Use it for a lint pass the project treats as
            advisory.
        validate_input: Path, repeatable — a file (or directory) outside the
            repository that the validation runs, such as the script in
            ``--validate-command 'python ~/checks/smoke.py'``. Its contents join
            the validator's fingerprint, so editing it retires the verdicts the
            old version gave; without it, only the command's text counts. Files
            inside the repository need no flag: the commits pin them. Applies
            to every tier.
        validate_narrow: Repeatable. With --validate-stage, ``'stage:template'``;
            with --validate-command, one template; for a ``--tier
            'name:command'``, ``'name:template'``. The template reruns only
            what failed, with ``{tests}`` and/or ``{files}``, e.g.
            ``'test:pnpm vitest run {files}'``. Used by --narrow-to-failing; the
            default pytest validator needs none.
        narrow_to_failing: Once a set fails, look for the culprit with only the
            failing tests (or the stages up to the failing one), then confirm
            the conflict with the full check. Narrowed verdicts get their own
            log; a narrowed run that fails differently counts as failing, never
            as passing (i2mint/mergeset#72).
        merge_only: Skip validation entirely; only textual mergeability counts.
        tier: ``'name:command'``, repeatable, ordered cheapest-first — tiered
            validation: the first tier screens every candidate set, and each
            later tier only confirms the sets its predecessor left standing, so
            an expensive suite runs on a handful of sets instead of dozens. A
            tier is ONE validator with its OWN evaluation log (a cheap PASS is
            not evidence about an expensive tier). ``--validate-stage``
            composes stages *inside* one validator; ``--tier`` composes
            validators. To make the staged validator a tier, give its name
            bare: ``--validate-stage 'build:make' 'test:make test' --tier
            unit 'e2e:make e2e'``. Tier logs live in the artifact store next
            to the default log, one per tier, so --log-path is refused here.
            --tier takes every value after it: put branch names first.
        tier_cost: ``'tier:seconds'``, repeatable — the declared cost of one
            run, used until the tier has been timed. Set it for a tier that has
            never run, or it is scheduled as if it were cheap.
        timeout: Seconds allowed per validation run (per tier, with --tier).
        retries: Re-run a failing validation this many times before believing it.
        max_evaluations: Stop after this many expensive evaluations (with
            --tier, these three bound the screening tier).
        max_seconds: Stop after this much wall time.
        max_sets: Stop after finding this many maximal sets.
        confirm_budget_seconds: With --tier: seconds each deeper tier may
            spend. Runs are admitted on the pessimistic estimate, so the budget
            is not overrun on a guess.
        confirm_max_runs: With --tier: at most this many runs per deeper tier;
            wins over the budget when both are given.
        confirm_max_sets: With --tier: stop a deeper tier after confirming this
            many maximal sets (``1``: just the best plan, cheaply).
        must_include: Change id, repeatable (a branch name, or ``pr12`` for
            ``prs``), with --tier — also report the best plan that keeps these
            changes. It answers a different question from the maximal sets and
            is reported alongside them, never instead. A single bare ``--tier
            NAME`` is enough to ask it of the ordinary validator.
        log_path: Evaluation log (JSONL). Default:
            ``~/.local/share/mergeset/evaluations/<repo-slug>.jsonl`` —
            outside the analysed repository, always.
        trust_unpinned_log: Reuse rows of an old log that predate rows
            recording their commits or their validator. Only when no head has
            moved and the validation is unchanged since.
        report_dir: Write ``REPORT.md`` and ``report.html`` into this
            directory. By default they go to the artifact store
            (``<artifact root>/reports/<repo-slug>/``), never into the
            analysed repository — see :mod:`mergeset.storage`.
        integration_branches: Create a local ``integration/*`` branch per maximal set.
        reuse_worktree: Absolute path to one git worktree to check every
            candidate merge out into, instead of a fresh one per evaluation.
            This is what makes a fingerprinted setup stage worth having: the
            install survives between evaluations. It is created if missing.
        resolver: ``none`` (default) or ``claude`` to let a Claude Code
            subagent attempt *mechanical* conflict resolutions. Anything it
            resolves is flagged as assisted and its diff kept — never
            reported as a clean merge.
        no_pairwise: Skip the `git merge-tree` pre-oracle. With a resolver (and
            without this flag) it is used only to offer each textual conflict to
            the resolver once, up front, instead of excluding it.
        no_decompose: Do not split into independent file-overlap components.
        quiet: Suppress progress output.
        at_once: How many sets may be validated at the same time, each in a
            worktree of its own (with --tier, in the first tier). Fewer waits, more
            runs, so with --max-evaluations it may resolve less. Default 1: only you
            know that two runs of the validation do not disturb each other (a port, a
            database, the machine's memory).
        max_batch: Search at most this many changes together, then check the
            batches' answers as one set; ``auto`` sizes them from the failure
            rate and each component's number of changes. Default: no split.
        failure_rate: With --max-batch auto, how often one change breaks the
            integration (0 to 1). Default: what the evaluation log measured.
        fail_first: Before each set's full validation, run the tests the
            failure history predicts for it (per change, file and test), and fail
            the set there when they fail. Needs a rerun-able validator: pytest,
            --validate-command with --validate-narrow, or a stage with a narrow
            template.
        shrink: How a failing set is searched for its culprit: quickxplain
            (default), halve (bisect it, as a merge queue does), or linear.
        risk_from_history: Give each change the failure prior its history in
            the evaluation log says: risky ones run alone first, and it
            decides how a failing set is cut up.
        no_oracle_delta: Judge every set with one test suite: do not treat the
            tests a change adds, edits or removes as part of it, so no base
            version of rewritten tests is run beside it.
    """
    changes = list(branch_changes(repo, branch, base=base))
    return _run(
        repo,
        changes,
        base=base,
        validate_command=validate_command,
        validate_stage=validate_stage or (),
        validate_fingerprint=validate_fingerprint or (),
        validate_optional=validate_optional or (),
        validate_input=validate_input or (),
        validate_narrow=validate_narrow or (),
        merge_only=merge_only,
        narrow_to_failing=narrow_to_failing,
        tier=tier,
        tier_cost=tier_cost,
        timeout=timeout,
        retries=retries,
        max_evaluations=max_evaluations,
        max_seconds=max_seconds,
        max_sets=max_sets,
        confirm_budget_seconds=confirm_budget_seconds,
        confirm_max_runs=confirm_max_runs,
        confirm_max_sets=confirm_max_sets,
        must_include=must_include,
        log_path=log_path,
        trust_unpinned_log=trust_unpinned_log,
        report_dir=report_dir,
        report_format=tuple(report_format) if report_format else None,
        integration_branches=integration_branches,
        reuse_worktree=reuse_worktree,
        resolver=resolver,
        no_pairwise=no_pairwise,
        no_decompose=no_decompose,
        quiet=quiet,
        at_once=at_once,
        max_batch=max_batch,
        failure_rate=failure_rate,
        fail_first=fail_first,
        shrink=shrink,
        risk_from_history=risk_from_history,
        no_oracle_delta=no_oracle_delta,
        title=f"mergeset — branches on {base}",
    )


@_repeatable(*_LIST_FLAGS)
def prs(
    repo_spec: str,
    *,
    repo: str = ".",
    author: Optional[str] = None,
    updated_within_hours: Optional[float] = None,
    base: Optional[str] = None,
    include_drafts: bool = False,
    validate_command: Optional[str] = None,
    validate_stage: list = None,
    validate_fingerprint: list = None,
    validate_optional: list = None,
    validate_input: list = None,
    validate_narrow: list = None,
    merge_only: bool = False,
    narrow_to_failing: bool = False,
    tier: list = None,
    tier_cost: list = None,
    timeout: Optional[float] = None,
    retries: int = 0,
    max_evaluations: Optional[int] = None,
    max_seconds: Optional[float] = None,
    max_sets: Optional[int] = None,
    confirm_budget_seconds: Optional[float] = None,
    confirm_max_runs: Optional[int] = None,
    confirm_max_sets: Optional[int] = None,
    must_include: list = None,
    log_path: Optional[str] = None,
    trust_unpinned_log: bool = False,
    report_dir: Optional[str] = None,
    report_format: list = None,
    integration_branches: bool = False,
    reuse_worktree: Optional[str] = None,
    resolver: str = "none",
    no_pairwise: bool = False,
    no_decompose: bool = False,
    quiet: bool = False,
    trust_green_ci: bool = False,
    green_check: list = None,
    at_once: int = 1,
    max_batch: Optional[str] = None,
    failure_rate: Optional[float] = None,
    fail_first: bool = False,
    shrink: str = "quickxplain",
    risk_from_history: bool = False,
    no_oracle_delta: bool = False,
) -> str:
    """Find maximal mergeable sets among a repository's open pull requests.

    Exits 5 when it refused, with no report (the base fails its own check, an option it
    cannot use, a missing capability), and 3 when the run aborted (its report says where).
    0 says that there is a report, or that no pull request matched. It does not say
    that every change can land: the plan can be
    partial (a spent budget) or not confirmed by a deeper tier, and the report says so.

    Args:
        repo_spec: GitHub ``owner/name``.
        repo: Local clone the PR head refs are fetched into.
        author: Only PRs by this GitHub login.
        updated_within_hours: Only PRs updated this recently.
        base: Override the base commit; default is each PR's own base.
        include_drafts: Include draft PRs (excluded by default).
        trust_green_ci: Take a PR's green CI as a pass of that PR alone, so it is
            not run again. Only when CI checks everything your validation does,
            and only for a PR whose head already contains the base.
        green_check: Check name, repeatable — a check that must have succeeded
            for the CI to count (implies --trust-green-ci). Name your test jobs,
            so that another check passing is not taken for them.
        validate_stage: ``'name:command'``, repeatable and ordered — see
            ``mergeset branches --help``.
        validate_fingerprint: ``'stage:path'``, repeatable — skip a stage unless
            that file changed (a lockfile, typically).
        validate_optional: Stage name, repeatable — recorded, but not a veto.
        validate_input: Path, repeatable — a file outside the repository the
            validation runs; its contents join the fingerprint. See
            ``mergeset branches --help``.
        validate_narrow: Repeatable. With --validate-stage, ``'stage:template'``;
            with --validate-command, one template; for a ``--tier
            'name:command'``, ``'name:template'``. The template reruns only
            what failed, with ``{tests}`` and/or ``{files}``, e.g.
            ``'test:pnpm vitest run {files}'``. Used by --narrow-to-failing; the
            default pytest validator needs none.
        narrow_to_failing: Once a set fails, look for the culprit with only the
            failing tests (or the stages up to the failing one), then confirm
            the conflict with the full check. Narrowed verdicts get their own
            log; a narrowed run that fails differently counts as failing, never
            as passing (i2mint/mergeset#72).
        tier: ``'name:command'``, repeatable, cheapest-first — tiered validation;
            a bare name is the tier the --validate-* flags describe. See
            ``mergeset branches --help`` for how tiers and stages compose.
        tier_cost: ``'tier:seconds'``, repeatable — declared cost per run.
        confirm_budget_seconds: With --tier: seconds each deeper tier may spend.
        confirm_max_runs: With --tier: at most this many runs per deeper tier.
        confirm_max_sets: With --tier: stop a deeper tier after this many sets.
        must_include: PR change id (``pr12``), repeatable, with --tier — also
            report the best plan that keeps these PRs.
        log_path: Evaluation log (JSONL). Default:
            ``~/.local/share/mergeset/evaluations/<repo-slug>.jsonl`` — outside
            the analysed repository, always.
        trust_unpinned_log: Reuse rows of an old log that predate rows
            recording their commits or their validator. Only when no head has
            moved and the validation is unchanged since.
        report_dir: Write ``REPORT.md`` and ``report.html`` into this directory.
            By default they go to the artifact store, under
            ``reports/<repo-slug>/<timestamp>/``, so a re-run never overwrites
            the run before it.
        report_format: Repeatable — ``markdown``, ``html``, ``pdf``. Default:
            markdown and html. ``pdf`` needs ``pip install 'mergeset[pdf]'``.
        at_once: How many sets may be validated at the same time, each in a
            worktree of its own (with --tier, in the first tier). Fewer waits, more
            runs, so with --max-evaluations it may resolve less. Default 1: only you
            know that two runs of the validation do not disturb each other (a port, a
            database, the machine's memory).
        max_batch: Search at most this many changes together, then check the
            batches' answers as one set; ``auto`` sizes them from the failure
            rate and each component's number of changes. Default: no split.
        failure_rate: With --max-batch auto, how often one change breaks the
            integration (0 to 1). Default: what the evaluation log measured.
        fail_first: Before each set's full validation, run the tests the
            failure history predicts for it (per change, file and test), and fail
            the set there when they fail. Needs a rerun-able validator: pytest,
            --validate-command with --validate-narrow, or a stage with a narrow
            template.
        shrink: How a failing set is searched for its culprit: quickxplain
            (default), halve (bisect it, as a merge queue does), or linear.
        risk_from_history: Give each change the failure prior its history in
            the evaluation log says: risky ones run alone first, and it
            decides how a failing set is cut up.
        no_oracle_delta: Judge every set with one test suite: do not treat the
            tests a change adds, edits or removes as part of it, so no base
            version of rewritten tests is run beside it.
    """
    from datetime import datetime, timedelta, timezone

    try:
        pull_requests = fetch_pull_requests(repo_spec, author=author)
    except CapabilityError as e:
        return RefusedReport(f"mergeset cannot run yet:\n\n{e}")
    if not include_drafts:
        pull_requests = [pr for pr in pull_requests if not pr.get("isDraft")]
    if updated_within_hours:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=updated_within_hours)
        pull_requests = [
            pr
            for pr in pull_requests
            if pr.get("updatedAt")
            and datetime.fromisoformat(pr["updatedAt"].replace("Z", "+00:00")) >= cutoff
        ]
    if not pull_requests:
        return "No pull requests matched the filters."
    changes = list(
        pr_changes(repo, pull_requests, base=base, failed_steps=fetch_failed_steps)
    )
    return _run(
        repo,
        changes,
        base=base,
        validate_command=validate_command,
        validate_stage=validate_stage or (),
        validate_fingerprint=validate_fingerprint or (),
        validate_optional=validate_optional or (),
        validate_input=validate_input or (),
        validate_narrow=validate_narrow or (),
        merge_only=merge_only,
        narrow_to_failing=narrow_to_failing,
        tier=tier,
        tier_cost=tier_cost,
        timeout=timeout,
        retries=retries,
        max_evaluations=max_evaluations,
        max_seconds=max_seconds,
        max_sets=max_sets,
        confirm_budget_seconds=confirm_budget_seconds,
        confirm_max_runs=confirm_max_runs,
        confirm_max_sets=confirm_max_sets,
        must_include=must_include,
        log_path=log_path,
        trust_unpinned_log=trust_unpinned_log,
        report_dir=report_dir,
        report_format=tuple(report_format) if report_format else None,
        integration_branches=integration_branches,
        reuse_worktree=reuse_worktree,
        resolver=resolver,
        no_pairwise=no_pairwise,
        no_decompose=no_decompose,
        quiet=quiet,
        at_once=at_once,
        max_batch=max_batch,
        failure_rate=failure_rate,
        fail_first=fail_first,
        shrink=shrink,
        risk_from_history=risk_from_history,
        no_oracle_delta=no_oracle_delta,
        trust_green_ci=tuple(green_check) if green_check else trust_green_ci,
        title=f"mergeset — {repo_spec} PRs",
    )


def _batch_size(text: Optional[str]):
    """``--max-batch`` as :func:`mergeset.analyze` takes it.

    >>> _batch_size('4'), _batch_size('auto'), _batch_size(None)
    (4, 'auto', None)
    """
    if text is None or not text.lstrip("-").isdigit():
        return text
    return int(text)


def _run(
    repo,
    changes,
    *,
    base,
    validate_command,
    validate_stage,
    validate_fingerprint,
    validate_optional,
    validate_input,
    validate_narrow,
    merge_only,
    narrow_to_failing,
    tier,
    tier_cost,
    timeout,
    retries,
    max_evaluations,
    max_seconds,
    max_sets,
    confirm_budget_seconds,
    confirm_max_runs,
    confirm_max_sets,
    must_include,
    log_path,
    trust_unpinned_log,
    report_dir,
    report_format,
    integration_branches,
    reuse_worktree,
    resolver,
    no_pairwise,
    no_decompose,
    quiet,
    title,
    trust_green_ci=False,
    at_once=1,
    max_batch=None,
    failure_rate=None,
    fail_first=False,
    shrink="quickxplain",
    risk_from_history=False,
    no_oracle_delta=False,
) -> str:
    if resolver not in ("none", "claude"):
        return RefusedReport(
            f"Unknown resolver {resolver!r}; expected 'none' or 'claude'."
        )
    given = locals()
    try:
        if validate_narrow and not (narrow_to_failing or fail_first):
            raise ValueError(
                "--validate-narrow says how to rerun only some tests, but nothing "
                "uses it without --narrow-to-failing or --fail-first. Add one, or "
                "drop --validate-narrow."
            )
        if (fail_first or risk_from_history) and tier:
            raise ValueError(
                "--fail-first and --risk-from-history are not supported with --tier "
                "yet. Drop one."
            )
        if shrink not in SHRINKS:
            raise ValueError(
                f"--shrink is one of {', '.join(SHRINKS)}, not {shrink!r}."
            )
        runs_a_command = any(spec.partition(":")[2].strip() for spec in tier or ())
        if narrow_to_failing and merge_only and not runs_a_command:
            raise ValueError(
                "--narrow-to-failing narrows failing tests, and --merge-only runs "
                "none. Drop one of them."
            )
        # A template for a tier with a command of its own; the others describe the
        # validator the --validate-* flags build.
        tier_narrow, validate_narrow = _split_narrow(
            tier or (), validate_narrow or (), stages=validate_stage
        )
        given["validate_narrow"] = validate_narrow
        # Built only when something runs it: a tiered run whose tiers all have
        # a command never does, and building it digests every input (#42).
        make_validator = functools.partial(
            _validator,
            merge_only=merge_only,
            validate_command=validate_command,
            timeout=timeout,
            retries=retries,
            validate_stage=validate_stage,
            validate_fingerprint=validate_fingerprint,
            validate_optional=validate_optional,
            validate_input=validate_input,
            validate_narrow=validate_narrow,
        )
        candidates = {c.id for c in changes}
        missing = [
            p
            for p in validate_input
            if not os.path.exists(os.path.expanduser(p))
            or p in candidates
            or (
                not os.path.isabs(os.path.expanduser(p))
                and git(repo, "rev-parse", "--verify", "--quiet", f"{p}^{{commit}}").ok
            )
        ]
        if missing:
            # `--validate-input` takes every value after it, so a branch typed
            # after it lands here and silently leaves the candidates.
            raise ValueError(
                f"--validate-input names no file, or names a branch: "
                f"{', '.join(missing)}. It takes every value after it, so put "
                "branch names before it; it names files outside the repository "
                "that the validation runs (give a path that is also a branch "
                "name as ./name or an absolute path)."
            )
        if validate_input and merge_only and not tier:
            # Merge-only runs nothing, so the files would be read and ignored.
            raise ValueError(
                "--validate-input names files a validation runs, but --merge-only "
                "runs none. Drop one of them."
            )
        # Built before anything is created (a reused worktree, a resolver), so
        # a bad validation flag is refused first -- and the bare validator only
        # when a tier runs it (#42).
        tiers = None
        if tier:
            tiers = _tiers(
                tier,
                tier_cost or (),
                make_validator=make_validator,
                narrow=tier_narrow,
                validator_flags=[
                    flag for kw, flag in _VALIDATOR_FLAGS.items() if given[kw]
                ],
                timeout=timeout,
                retries=retries,
                inputs=validate_input,
                is_commit=lambda name: (
                    name in {c.id for c in changes}
                    or git(
                        repo,
                        "rev-parse",
                        "--verify",
                        "--quiet",
                        f"{name}^{{commit}}",
                    ).ok
                ),
            )
        validate = None if tier else make_validator()
        for kw, values in (
            ("tier", tier),
            ("tier_cost", tier_cost),
            ("must_include", must_include),
        ):
            if values is not None and not values:
                flag = "--" + kw.replace("_", "-")
                raise ValueError(
                    f"{flag} was given no values. Drop it, or pass at least one "
                    f"(see --help)."
                )
        for kw in ("confirm_budget_seconds", "confirm_max_runs", "confirm_max_sets"):
            if given[kw] is not None and given[kw] < 0:
                raise ValueError(
                    f"{_TIER_ONLY_FLAGS[kw]} cannot be negative (got {given[kw]})."
                )
        unknown_formats = set(report_format or ()) - set(REPORT_FORMATS)
        if unknown_formats:
            # Checked before the run, not when the reports are written after
            # it: a branch name typed after --report-format lands here.
            raise ValueError(
                f"--report-format names no format: "
                f"{', '.join(sorted(unknown_formats))}. Formats are: "
                f"{', '.join(REPORT_FORMATS)}. Put branch names before it."
            )
        if not tier:
            # `is not None`, not truthiness: `--confirm-max-runs 0` is an
            # instruction, and ignoring it would be the silent drop.
            stray = [
                flag for kw, flag in _TIER_ONLY_FLAGS.items() if given[kw] is not None
            ]
            if stray:
                raise ValueError(
                    f"{', '.join(stray)} only mean something with --tier. To ask "
                    "them of the ordinary validator, make it the one tier: "
                    "--tier NAME (a bare name)."
                )
        else:
            unknown = set(must_include or ()) - {c.id for c in changes}
            if unknown:
                raise ValueError(
                    f"--must-include names changes that are not candidates: "
                    f"{', '.join(sorted(unknown))}. The candidates are: "
                    f"{', '.join(sorted(c.id for c in changes)) or '(none)'}."
                )
        if tier and log_path:
            raise ValueError(
                "--log-path cannot be used with --tier: each tier keeps its own "
                "evaluation log, and one path would merge them into the one "
                "shared cache this design exists to prevent. The tier logs sit "
                "next to the default log, one file per tier."
            )
        common = dict(
            base=base,
            resolver=claude_code_resolver() if resolver == "claude" else None,
            trust_unpinned=trust_unpinned_log,
            reuse_worktree=(
                _persistent_worktree(repo, base, reuse_worktree)
                if reuse_worktree
                else None
            ),
            pairwise_preoracle=False if no_pairwise else None,
            decompose=not no_decompose,
            at_once=at_once,
            batch_size=_batch_size(max_batch),
            failure_rate=failure_rate,
            shrink=shrink,
            **({"oracle_classifier": None} if no_oracle_delta else {}),
            max_evaluations=max_evaluations,
            max_seconds=max_seconds,
            max_sets=max_sets,
            narrow_to_failing=narrow_to_failing,
            trust_green_ci=trust_green_ci,
            on_event=None if quiet else _progress,
        )
        if tier:
            tiered = _analyze_tiered(
                repo,
                changes,
                tiers=tiers,
                confirm_budget_seconds=confirm_budget_seconds,
                confirm_max_runs=confirm_max_runs,
                confirm_max_sets=confirm_max_sets,
                must_include=must_include or (),
                **common,
            )
            analysis = tiered.analysis
            # Into the notes, so every report format carries the price list,
            # not only this command's stdout.
            analysis.notes.extend(tiered.cost_lines())
        else:
            analysis = _analyze(
                repo,
                changes,
                validate=validate,
                log_path=log_path,
                fail_first=fail_first or None,
                risk="history" if risk_from_history else None,
                **common,
            )
    except ValueError as e:
        return RefusedReport(f"mergeset could not read that option:\n\n{e}")
    except CapabilityError as e:
        return RefusedReport(f"mergeset cannot run yet:\n\n{e}")
    except MergesetError as e:
        # A refusal is a result, not a crash: it deserves the same shape of
        # message as any other, not a traceback with the reason at the bottom.
        return RefusedReport(f"mergeset refused to run:\n\n{e}")
    if no_oracle_delta:
        analysis.notes.append(
            "ORACLE DELTA OFF: nothing checked whether a change rewrote the tests "
            "it passes under."
        )
    lines = [markdown_report(analysis, title=title)]
    for path in _emit_reports(
        analysis, report_dir, title, formats=report_format or ("markdown", "html")
    ):
        lines.append(f"\nWrote {path}")
    if integration_branches and analysis.aborted and not analysis.aborted_phase:
        lines.append("\n## Integration branches\n\nNot created: the run aborted.")
    elif integration_branches:
        lines.append("\n## Integration branches\n")
        for path in _integration_branches(analysis, unguarded=no_oracle_delta):
            lines.append(f"- {path}")
    report = "\n".join(lines)
    return AbortedReport(report) if analysis.aborted else report


def _integration_branches(analysis, *, unguarded: bool = False) -> list:
    from datetime import date

    by_id = analysis.by_id
    out = []
    for plan in analysis.merge_plan():
        name = f"integration/{date.today().isoformat()}-{plan['rank']}"
        # whoever merges it should see from its name what was not established
        if plan.get("oracle_weakened"):
            name += "-oracle-weakened"
        if unguarded or plan.get("oracle_unguarded"):
            name += "-unguarded"
        if not plan.get("verified", True):
            name += "-unverified"
        created, detail = create_integration_branch(
            analysis.repo,
            name,
            analysis.base_sha,
            # The shas that were validated, not the refs: a branch that moved
            # since would put unvalidated commits on the integration branch.
            [
                (cid, analysis.head_shas.get(cid, by_id[cid].head))
                for cid in plan["changes"]
            ],
        )
        out.append(f"`{name}`: {'created ' + detail[:8] if created else detail}")
    return out


def show_log(
    *,
    log_path: Optional[str] = None,
    repo: str = ".",
    stats: bool = False,
    since: Optional[str] = None,
    until: Optional[str] = None,
) -> str:
    """Print what the evaluation log already knows, without evaluating anything.

    Use this to answer questions about a finished run: the log is the single
    source of truth, so re-deriving what it already says costs a reader's trust.
    (Re-rendering the full Markdown/HTML reports needs the candidate metadata as
    well as the log, so it is a library call — ``markdown_report(analysis)`` —
    not a command that could pretend the log alone is enough.)

    With ``stats=True``, print instead the statistics of the log (integration failure
    rate with a Wilson interval, conflict sizes, durations, flake estimate), over
    ``since`` / ``until`` (ISO dates, both inclusive) when given: the inputs a
    batching policy needs. Every row in the file counts; none is matched to pins.
    """
    log_path = log_path or evaluation_log_path(repo)
    try:
        log = EvaluationLog(log_path)
    except MergesetError as e:
        return RefusedReport(f"mergeset cannot read that log:\n\n{e}")
    skipped = [f"! {note}" for note in unreadable_log_notes(log)]
    # The same rows, knowing which changes rewrote tests: for what is a violation.
    judged = EvaluationLog(log_path, rewrites_oracle=rewriters_recorded(log))
    if stats:
        from mergeset.stats import format_statistics, log_statistics

        statistics = format_statistics(log_statistics(judged, since=since, until=until))
        return "\n\n".join([statistics, *skipped])
    lines = [f"{len(log)} evaluations in {log_path}", *skipped, ""]
    for e in log:
        on = f"@{e.base_sha[:8]}" if e.base_sha else "@unpinned"
        lines.append(
            f"{e.verdict.value:6} {e.duration:7.1f}s {on:9}  "
            f"{', '.join(sorted(e.subset))}"
        )
        if stage_breakdown(e):
            lines.append(f"{'':26}{stage_breakdown(e)}")
    moved = _moved_commits(log)
    if moved:
        lines += [
            "",
            "! The rows below are about different commits, validators or "
            "conflict resolvers ("
            + "; ".join(moved)
            + "), so the sets mix answers to different questions. A run of "
            "`branches`/`prs` pins the log to the current heads and uses only "
            "the rows that match them, its validator and its resolver.",
        ]
    lines += ["", "Maximal passing sets:"]
    lines += [f"  {', '.join(sorted(s))}" for s in log.maximal_passing_sets()]
    lines += ["Minimal failing sets (conflicts):"]
    lines += [f"  {', '.join(sorted(s))}" for s in log.minimal_failing_sets()]
    # One line per pair: the log lists a pair once per row on each side.
    violations, on_a_guess = judged.violations_by_weight()
    guessed = set(on_a_guess)
    for good, bad in violations + on_a_guess:
        apart = _resolved_apart(log, good, bad)
        if apart:
            lines.append(
                f"  ~ {sorted(bad)} bad but {sorted(good)} good: {apart}, so the "
                "rows answer different questions"
            )
        elif (good, bad) in guessed:
            lines.append(
                f"  ~ {sorted(bad)} bad but {sorted(good)} good: the first ran only on "
                "a guess, and no larger set was judged by it. Suspect a flaky test"
            )
        else:
            lines.append(
                f"  ! monotonicity violation: {sorted(bad)} bad but {sorted(good)} good"
            )
    return "\n".join(lines)


def _resolved_apart(log, good, bad) -> str:
    """How ``bad`` failed and ``good`` passed under different conflict
    resolvers, or ``''`` for a violation the rows do not explain.

    Every row on both sides must be one whose outcome a resolver decided
    (ADR 0033: a conflict left standing, an assisted merge), each recording its
    resolver, with none in common: a set one resolver merged and another did
    not says nothing about monotonicity. A row recording no resolver (written
    before #34) may be either side's, so it explains nothing.
    """
    fails = [e for e in log if e.subset == bad and e.verdict is Verdict.FAIL]
    passes = [e for e in log if e.subset == good and e.verdict is Verdict.PASS]
    rows = fails + passes
    if not fails or not passes or not all(e.merge_dependent for e in rows):
        return ""
    failed_with = {e.resolver for e in fails}
    passed_with = {e.resolver for e in passes}
    if None in failed_with | passed_with or failed_with & passed_with:
        return ""
    return f"failed with {_names(failed_with)}, passed with {_names(passed_with)}"


def _names(resolvers) -> str:
    """``'none'`` reads as "no resolvers"; say what it means."""
    return " or ".join(
        "no conflict resolver" if r == NO_RESOLVER else f"resolver {r}"
        for r in sorted(resolvers)
    )


def _moved_commits(log) -> list:
    """What makes the log's rows disagree about commits, one phrase each."""
    bases = {e.base_sha for e in log if e.base_sha}
    heads: dict = {}
    for e in log:
        for cid, sha in e.heads.items():
            heads.setdefault(cid, set()).add(sha)
    out = [f"{len(bases)} bases"] if len(bases) > 1 else []
    out += [
        f"{cid} at {len(shas)} heads"
        for cid, shas in sorted(heads.items())
        if len(shas) > 1
    ]
    # Rows recording no validator count as one more: a mix of old rows and
    # fingerprinted ones is a mix too.
    validators = {e.validator for e in log}
    if len(validators) > 1:
        out.append(f"{len(validators)} validators")
    # Only rows whose outcome a resolver decided are about one (ADR 0033): a
    # clean merge is the same tree whatever resolves conflicts. A row recording
    # none (written before #34) counts as one more, as for validators -- except
    # an old conflict left standing, which answers a run without a resolver
    # exactly like a `none` row. Unless old rows hold an assisted merge too:
    # then a resolver was about, and its declines are old conflicts as well.
    old_assisted = any(
        e.resolver is None and e.merge_dependent and not e.unresolved_conflict
        for e in log
    )
    resolvers = {
        (
            NO_RESOLVER
            if e.resolver is None and e.unresolved_conflict and not old_assisted
            else e.resolver
        )
        for e in log
        if e.merge_dependent
    }
    if len(resolvers) > 1:
        out.append(f"{len(resolvers)} conflict resolvers")
    unpinned = sum(1 for e in log if not e.pinned)
    if unpinned and (bases or heads):
        out.append(f"{unpinned} rows record no commits")
    return out


def collisions(
    repo_spec: str,
    pr: str,
    *,
    repo: str = ".",
    remote: str = "origin",
    no_fetch: bool = False,
    json: bool = False,
) -> str:
    """Which open pull requests one pull request collides with, and on which files.

    A ``conflict`` is certain: merging both onto the base conflicts textually. An
    ``overlap`` shares files and merges cleanly, so the two may still interact.
    Every merge is chained through the base, in the object database: no checkout.

    Args:
        repo_spec: GitHub ``owner/name``.
        pr: The pull request asking: its number, ``#N`` or url.
        repo: Local clone of ``repo_spec``.
        remote: The remote of ``repo`` that is ``repo_spec``, not a fork of it.
        no_fetch: Do not fetch the base and the missing PR heads first.
        json: Print the report as JSON.
    """
    from mergeset.collide import describe, pr_collisions, report_json

    report = pr_collisions(repo_spec, pr, repo=repo, remote=remote, fetch=not no_fetch)
    return report_json(report) if json else describe(report)


def depends(
    pr: str,
    *,
    repo_spec: str = "",
    wait: float = 0.0,
    interval: float = 30.0,
    json: bool = False,
) -> str:
    """Whether a pull request may land: are the changes its description declares ready?

    A line ``Depends-On: owner/name#N`` (or a pull request url, or ``#N``) in the
    description declares a change in another repository that must land first, and
    be in a release when that repository makes releases; ``(landed)`` after the
    reference says merged is enough. Exits 4 when the change must not land yet, so
    a script can refuse on it.

    Args:
        pr: The pull request asking: ``owner/name#N``, its url, or ``N`` with ``--repo-spec``.
        repo_spec: GitHub ``owner/name``, when ``pr`` is a bare number.
        wait: Seconds to keep asking until every dependency is ready (0: ask once).
            A dependency closed without landing, or one that waits for the change in turn,
            ends the wait at once.
        interval: Seconds between two looks while waiting.
        json: Print the report as JSON.
    """
    import json as _json

    from mergeset.depends import check_change, describe, parse_ref, wait_until_ready

    text = pr if ("#" in pr or "/" in pr) else f"#{pr}"
    ref = parse_ref(text, repo=repo_spec or None)

    def ask():
        return check_change(ref)

    report = wait_until_ready(ask, timeout=wait, interval=interval) if wait else ask()
    out = _json.dumps(report.to_jdict(), indent=2) if json else describe(report)
    return out if report.ready else NotReadyReport(out)


def install_skills(
    target: str = "~/.claude/skills", *, copy: bool = False, overwrite: bool = False
) -> str:
    """Install the agent skill bundled in this package into an agent host.

    ``pip install mergeset`` already ships the skill inside the package; agent
    hosts read their own directory, so this links one to the other. A symlink by
    default, so upgrading the package upgrades the skill; ``--copy`` for hosts
    or filesystems that cannot follow one. An existing skill is left alone;
    ``--overwrite`` replaces whatever is at the destination.
    """
    try:
        installed = _install_skills(target, link=not copy, overwrite=overwrite)
    except MergesetError as e:
        # Same shape as every other refusal here: a message, not a traceback.
        return RefusedReport(f"mergeset refused to install:\n\n{e}")
    if not installed:
        return f"Already installed in {target} (nothing to do)."
    return "Installed:\n" + "\n".join(f"  {p}" for p in installed)


#: Exit status of a run that aborted (a search met an ERROR, ADR 0036): the
#: report is printed and is not an answer. 1 and 2 stay with Python and argparse.
EXIT_ABORTED = 3

#: Exit status of ``depends`` when a declared dependency is not ready: the change
#: must not land yet.
EXIT_NOT_READY = 4

#: Exit status of a refusal (a base that fails its own check, an option that cannot
#: be used, a missing capability): there is no report, and what is printed says why.
EXIT_REFUSED = 5


class _Report(str):
    """What a command prints, with the exit status the CLI gives it. A ``str``
    everywhere else."""

    exit_status = 0


class AbortedReport(_Report):
    """The report of a run that aborted, so a script or CI step cannot read it as a
    finished run (#53)."""

    exit_status = EXIT_ABORTED


class NotReadyReport(_Report):
    """A ``depends`` report saying the change must not land yet."""

    exit_status = EXIT_NOT_READY


class RefusedReport(_Report):
    """Why there is no report (ADR 0047)."""

    exit_status = EXIT_REFUSED


def _in_encoding(text: str, encoding: str) -> str:
    """``text``, as it is when ``encoding`` can hold it; else with each character that it
    cannot hold escaped.

    Encoding and decoding the whole is not enough: ``euc-kr`` does not read back all it
    writes.

    >>> _in_encoding('日 café', 'latin-1')
    '\\\\u65e5 café'
    """

    def shown(c: str) -> str:
        try:
            c.encode(encoding)
        except UnicodeEncodeError as exc:
            return codecs.backslashreplace_errors(exc)[0]
        return c

    try:
        text.encode(encoding)
    except UnicodeEncodeError:
        return "".join(map(shown, text))
    return text


def _egress(result, *, out=None, err=None) -> int:
    """cw's default egress, with the exit status a :class:`_Report` carries.

    What the output's encoding cannot hold (``日`` in a Windows console) is escaped.
    """
    import cw

    shown = result
    if isinstance(result, str):
        encoding = getattr(out or sys.stdout, "encoding", None) or "utf-8"
        shown = _in_encoding(printable(result), encoding)
    status = cw.ARGH.egress(shown, out=out, err=err)
    return result.exit_status if isinstance(result, _Report) else status


#: SSOT of the CLI surface. Any adapter (cw, HTTP, MCP) consumes this list.
_dispatch_funcs = [branches, prs, collisions, depends, show_log, install_skills]


def main(argv=None) -> int:
    """Entry point: project ``_dispatch_funcs`` onto a command line parser.

    cw's default convention stops reading a function's annotations as soon as
    it declares any parameter (argh's rule), which would turn ``--max-seconds
    60`` into the string ``"60"``. ``hints_when_declared`` keeps the hints and
    merges the declarations on top.
    """
    import dataclasses

    import cw

    convention = dataclasses.replace(cw.ARGH, hints_when_declared=True, egress=_egress)
    return cw.dispatch(_dispatch_funcs, argv=argv, convention=convention)


if __name__ == "__main__":
    raise SystemExit(main())
