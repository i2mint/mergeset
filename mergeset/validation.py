"""Validation functions: does this merged tree actually work?

A validator is any callable ``(worktree_path) -> ValidationOutcome``. Four are
shipped — a pytest runner (the default), an arbitrary shell command, a local CI
run via ``act``, and "merge-only" — and a user-supplied Python callable is a
first-class fifth option, because the interesting projects always have one more
step than a test command.

Every validator returns a *structured* result, not a bit: which tests failed,
which files they live in, how long it took. The solver uses that to aim its
conflict shrinking at the changes actually implicated, rather than halving
blindly.

A validator may also say *what* it runs: a ``validator_fingerprint`` attribute,
a short digest of its command, stages, timeout and environment. Every shipped
validator carries one, and the evaluation log stamps it on each row, so a row
recorded by ``pytest -x`` never answers a question asked of ``pytest -m e2e``
(i2mint/mergeset#32). A user callable has none unless it sets one, since only its
author knows what changes its verdicts:
``my_validator.validator_fingerprint = 'smoke-v2'``. Its rows are stamped
:data:`UNKNOWN_FINGERPRINT`, which matches only other such rows. A wrapper made
with ``functools.wraps`` copies the wrapped validator's fingerprint along with
its ``__dict__``; a wrapper that changes what is checked must set its own.

A validator may also know how to **narrow** itself (i2mint/mergeset#72): a
``narrow`` attribute, ``outcome -> validator or None``, returning the cheapest
check that reproduces one failure -- only the failing tests, only the stages up
to the one that failed. :func:`narrowed_validation` asks for it. The narrowed
check carries its own fingerprint, so its verdicts are never mistaken for the
full validator's: a narrowed PASS says only that *this* failure is absent.

A fingerprint covers the command's *text*. When the command runs a script that
lives outside the analysed repository (``python ~/checks/smoke.py``), the
script's contents are not in it: files inside the repository are pinned by the
commits, files outside it are not. Name such files with ``inputs=`` and their
contents join the fingerprint, so editing the script retires the verdicts it
gave (i2mint/mergeset#39).
"""

from __future__ import annotations

import errno
import functools
import hashlib
import json
import locale
import os
import re
import shlex
import string
import shutil
import subprocess
import tempfile
import threading
import time
import dataclasses
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from stat import S_ISDIR, S_ISREG
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from mergeset.base import (
    UNKNOWN_FINGERPRINT,
    CapabilityError,
    StageRun,
    ValidationOutcome,
)

#: Fail-fast by default: the answer we need is a bit, and the first failure has it.
DEFAULT_PYTEST_ARGS = ("-x", "-q", "--tb=short", "-p", "no:cacheprovider")

#: pytest's summary line. A test id (``path::name``) may hold spaces, in a parameter's
#: name, and ends at the `` - `` before the message.
_FAILED_LINE = re.compile(
    r"^(?:FAILED|ERROR)\s+((?:(?! - )[^:\n])+::.+?(?= - |\s*$)|\S+)", re.MULTILINE
)

#: A JavaScript test runner's failing-file line (vitest, jest): ``FAIL  path``.
#: ``FAIL`` then whitespace, so pytest's ``FAILED`` never matches.
_JS_FAIL_LINE = re.compile(
    r"^\s*FAIL\s+(\S+\.(?:test|spec)\.[cm]?[jt]sx?)\b", re.MULTILINE
)

#: The attribute a validator carries when it can narrow itself (#72). The shipped ones
#: build it from their ``rerun`` (:data:`RERUN_ATTR`), the one thing each has to define.
NARROW_ATTR = "narrow"

#: The attribute a validator carries when it can run only some of its checks:
#: ``rerun(tests=..., files=..., stages=...) -> validator or None`` (i2mint/mergeset#81).
#: ``tests`` and ``files`` are sequences, or ``{stage name: sequence}`` (``""``: any
#: stage); ``stages`` names whole stages of a staged validator to run. The fail-first
#: probe (``analyze(fail_first=True)``) is built with it.
RERUN_ATTR = "rerun"

#: Set on a check that fails when it cannot run a file it was given, so that its PASS
#: needs no other sign that it ran them (:func:`mergeset.oracle_delta.focused`).
RUNS_WHAT_IT_NAMES = "runs_what_it_names"


#: Files that *identify* an ecosystem, in decreasing order of how much they
#: prove. A bare ``tests/`` directory proves nothing -- every language has one --
#: so it must never outrank a manifest.
_RUNNER_EVIDENCE = (
    ("pytest", ("pytest.ini", "tox.ini")),
    ("pytest", ("pyproject.toml", "setup.cfg", "setup.py")),
    ("npm", ("package.json",)),
    ("make", ("Makefile",)),
)


#: The attribute a validator carries to say what it runs (i2mint/mergeset#32).
FINGERPRINT_ATTR = "validator_fingerprint"


def fingerprint_of(validate: Optional[Callable]) -> Optional[str]:
    """What ``validate`` runs, as a short string -- or ``None`` when it cannot say.

    Two validators with the same fingerprint give the same verdict on the same
    tree, so an evaluation log may answer one with the other's rows. ``None``
    means unknown: such a validator's rows are recorded as
    :data:`UNKNOWN_FINGERPRINT` (see :func:`recorded_fingerprint`), and answer
    only other validators that cannot say what they run either.

    >>> fingerprint_of(command_validation('make test')) == fingerprint_of(
    ...     command_validation('make test'))
    True
    >>> fingerprint_of(command_validation('make test')) == fingerprint_of(
    ...     command_validation('make check'))
    False
    >>> fingerprint_of(command_validation('make test')).startswith('command:')
    True
    >>> fingerprint_of(lambda worktree: True) is None
    True
    """
    value = getattr(validate, FINGERPRINT_ATTR, None)
    # A blank fingerprint says nothing either, and must not become a real one
    # when wrapped (``flake_tolerant`` digests what it wraps).
    return str(value) if value not in (None, "") else None


def recorded_fingerprint(validate: Optional[Callable]) -> str:
    """The fingerprint a log row records for ``validate``: never ``None``.

    >>> recorded_fingerprint(lambda worktree: True)
    'unknown'
    """
    return fingerprint_of(validate) or UNKNOWN_FINGERPRINT


#: How old a file's last change must be before its stat may vouch for its
#: contents. An edit within one timestamp tick of a read leaves size and mtime
#: as they were (git's "racy clean" problem); 2 s covers the coarsest common
#: filesystem timestamps (FAT). Younger files are always read.
RACY_SECONDS = 2.0

#: How many file digests :data:`FILE_DIGESTS` holds before it starts over:
#: about 110 MiB, room for a large virtual environment.
MAX_CACHED_DIGESTS = 250_000

#: Content digests of input files, keyed by the file's path and stat (#42).
#: Reading an 8.5 GB tree takes about a minute; stat-ing it, seconds. A run
#: digests its inputs once per validator built and twice around every
#: evaluation, so all but the first read come from here.
FILE_DIGESTS: Dict[tuple, str] = {}


class _Shared:
    """The `cache=` default: :data:`FILE_DIGESTS`, read when called."""

    def __repr__(self) -> str:
        return "FILE_DIGESTS"


_SHARED = _Shared()


def _stat_key(path: str, stat: os.stat_result) -> tuple:
    """What a cached file digest is keyed on: the path and the file's stat."""
    return (
        path,
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
    )


def inputs_digest(
    paths: Iterable[str], *, cache: Optional[Dict[tuple, str]] = _SHARED
) -> Dict[str, str]:
    """A digest of each path's current contents, keyed by its real path.

    These are the files a validator runs that its command text does not
    capture: a script outside the analysed repository, a config it reads. A
    directory is digested over every file under it (names and contents,
    following symlinks, each directory once; ``__pycache__``, ``*.pyc`` and
    dot-directories such as ``.git`` are left out, since running the inputs
    writes them), a missing path as ``'missing'``
    -- so creating it later changes the digest too -- and one that cannot be
    read as ``'unreadable'``. Relative paths are resolved against the current
    directory, *not* the worktree: files inside the repository are already
    pinned by the commits. ``paths`` is a collection of paths: a lone string is
    refused, since it would be read one character at a time.

    A file whose path, inode, size, mtime and ctime match an earlier read is
    not read again: its digest comes from ``cache`` (default
    :data:`FILE_DIGESTS`), but only once its last change (mtime, or ctime,
    which no tool can set back outside Windows) is :data:`RACY_SECONDS` older
    than that read.
    ``cache=None`` reads every file.

    Trusting a stat is what ``make`` and ``git`` do, with their blind spots: a
    second write through a shared ``mmap`` to an already-dirty page changes
    no timestamp, and a network filesystem may serve cached attributes (NFS,
    for up to a minute) or stamp times from a clock behind this one. For inputs
    edited that way, or on Windows, where a file's ``ctime`` is its creation, with a tool
    that keeps both the size and the mtime, pass ``cache=None``, or set
    ``mergeset.validation.FILE_DIGESTS = None`` to turn the cache off for every
    validator (ADR 0035).

    >>> import tempfile
    >>> with tempfile.NamedTemporaryFile('w', suffix='.py', delete=False) as f:
    ...     _ = f.write('print(1)')
    >>> before = inputs_digest([f.name])
    >>> with open(f.name, 'w') as g:
    ...     _ = g.write('print(2)')
    >>> inputs_digest([f.name]) == before
    False
    >>> os.remove(f.name)
    >>> list(inputs_digest([f.name]).values())
    ['missing']
    """

    if cache is _SHARED:
        cache = FILE_DIGESTS
    if isinstance(paths, (str, bytes, os.PathLike)):
        raise TypeError(
            f"inputs is a collection of paths, got the single path {paths!r}: "
            f"wrap it in a list, inputs=[{paths!r}]."
        )

    def file_digest(path: str, stat: os.stat_result) -> str:
        key = _stat_key(path, stat)
        if cache is not None and (known := cache.get(key)) is not None:
            return known
        reading_from = time.time_ns()
        # Open without blocking, then look at what was opened: between the
        # `stat` and here the path may have become a FIFO, and a plain `open`
        # of one waits for a writer that never comes (#51). The key is the
        # opened file's own stat, so it names what was read.
        fd = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0),
        )
        try:
            opened = os.fstat(fd)
            if not S_ISREG(opened.st_mode):
                return "missing"
            key = _stat_key(path, opened)
            digest = hashlib.sha256()
            with os.fdopen(fd, "rb", closefd=False) as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    digest.update(chunk)
        finally:
            os.close(fd)
        value = digest.hexdigest()[:16]
        changed = max(opened.st_mtime_ns, opened.st_ctime_ns)
        if cache is not None and changed < reading_from - RACY_SECONDS * 1e9:
            # Any later edit stamps a time after `reading_from`, so the key it
            # leaves behind cannot be this one.
            if len(cache) >= MAX_CACHED_DIGESTS:
                cache.clear()
            cache[key] = value
        return value

    def tree_digest(path: str) -> str:
        digest = hashlib.sha256()
        seen = set()

        def unreadable(error: OSError) -> None:
            digest.update(f"unreadable:{error.filename}".encode() + b"\0")

        for root, dirs, files in os.walk(path, followlinks=True, onerror=unreadable):
            real = os.path.realpath(root)
            if real in seen:  # a symlink loop, or the same directory twice
                dirs[:] = []
                continue
            seen.add(real)
            # What running the inputs writes beside them (a bytecode cache, a
            # tool's cache directory) is not what they are: counting it would
            # stop the first run of a script that imports a sibling.
            dirs[:] = sorted(
                d for d in dirs if d != "__pycache__" and not d.startswith(".")
            )
            files = [f for f in files if not f.endswith((".pyc", ".pyo"))]
            for name in sorted(files):
                full = os.path.join(root, name)
                digest.update(os.path.relpath(full, path).encode() + b"\0")
                digest.update(digest_of(full).encode())
        return digest.hexdigest()[:16]

    def digest_of(path: str) -> str:
        try:
            stat = os.stat(path)
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "unreadable"
        try:
            if S_ISREG(stat.st_mode):
                return file_digest(path, stat)
            if S_ISDIR(stat.st_mode):
                return tree_digest(path)
        except OSError:
            return "unreadable"
        return "missing"

    real = (os.path.realpath(os.path.expanduser(os.fspath(p))) for p in paths)
    return {path: digest_of(path) for path in sorted(set(real))}


def _same_verdicts(**spec: Any) -> Dict[str, Any]:
    """``spec`` with the spellings that run identically made identical.

    ``env=None`` and ``env={}`` run the same command, and so do ``timeout=60``
    and ``timeout=60.0``; a fingerprint that told them apart would only cost a
    re-run.
    """
    if "env" in spec:
        spec["env"] = spec["env"] or None
    if spec.get("timeout") is not None:
        spec["timeout"] = float(spec["timeout"])
    if "inputs" in spec:
        # No inputs digests like before they existed, so naming none never
        # retires a log's rows.
        inputs = spec.pop("inputs")
        if isinstance(inputs, (str, bytes, os.PathLike)) or inputs:
            spec["inputs"] = inputs_digest(inputs)
    return spec


def _fingerprinted(validate: Callable, kind: str, **spec: Any) -> Callable:
    """Attach the fingerprint of ``kind`` and ``spec`` to ``validate``; return it.

    The digest is over everything that can change a verdict: the command, the
    timeout (a timeout is a FAIL), the environment, the retries, and the
    contents of the ``inputs`` the command runs (see :func:`inputs_digest`),
    read now, when the validator is made. ``kind`` stays
    readable in front of it, for a person looking at a log row.
    """
    inputs = spec.get("inputs") or ()
    if not isinstance(inputs, (str, bytes, os.PathLike)):
        # Read once: a generator digested here would be empty when the
        # validator checks its inputs again around each run.
        inputs = spec["inputs"] = list(inputs)
    spec = _same_verdicts(**spec)
    payload = json.dumps({"kind": kind, **spec}, sort_keys=True, default=str)
    digest = hashlib.sha256(payload.encode()).hexdigest()[:16]
    if "inputs" in spec:
        validate = _inputs_held(validate, inputs, spec["inputs"])
    setattr(validate, FINGERPRINT_ATTR, f"{kind}:{digest}")
    return validate


def _inputs_held(
    validate: Callable, inputs: Sequence[str], digested: Dict[str, str]
) -> Callable:
    """``validate``, refusing to run once ``inputs`` differ from ``digested``.

    The fingerprint is made once, from the inputs as they were; the command
    reads them afresh on every run. An input edited mid-run would be judged
    by the new script and recorded under the old one's fingerprint, so that
    reverting the edit later would let those rows answer the old script. A
    verdict reached either side of the edit is refused instead, and the run
    stops with the reason: the next run digests the new contents. The inputs
    are digested twice per evaluation, before and after, re-reading only files
    whose stat changed (ADR 0035).
    """

    def check(when: str) -> None:
        if inputs_digest(inputs) != digested:
            changed = sorted(
                p for p, d in inputs_digest(inputs).items() if digested.get(p) != d
            )
            raise CapabilityError(
                f"A validation input changed {when} ({', '.join(changed)}). "
                "Verdicts are recorded under the inputs as they were when the "
                "validator was made, so this run cannot record any more of them. "
                "Run again: the new contents get their own fingerprint."
            )

    @functools.wraps(validate)
    def validate_with_inputs(worktree: str) -> ValidationOutcome:
        check("since the validator was made")
        outcome = validate(worktree)
        check("while it ran")
        return outcome

    return validate_with_inputs


def detect_runner(path: str) -> Optional[str]:
    """Guess how this project is tested; ``None`` if nothing is recognizable.

    Ordering matters more than it looks. An earlier version checked for a
    ``tests/`` directory in the same breath as ``pyproject.toml``, and so
    classified a TypeScript repository as pytest and ran pytest in it for a
    dozen evaluations before anyone noticed. Manifests decide; a ``tests/``
    directory is not evidence of a language.

    >>> detect_runner('/definitely/not/a/project') is None
    True
    """
    if not os.path.isdir(path):
        return None
    names = set(os.listdir(path))
    for runner, markers in _RUNNER_EVIDENCE:
        if names & set(markers):
            return runner
    return None


def check_validation_capability(path: str, runner: str = "pytest") -> None:
    """Raise a *fixable* error if ``runner`` cannot work on ``path``."""
    if runner == "pytest":
        if shutil.which("pytest") is None:
            raise CapabilityError(
                "pytest is not on PATH. `pip install pytest` in the environment "
                "mergeset runs in, or pass a different validator "
                "(e.g. `--validate-command 'make test'`)."
            )
        detected = detect_runner(path)
        if detected != "pytest":
            found = (
                f"it looks like a {detected} project"
                if detected
                else "no project manifest was found there"
            )
            raise CapabilityError(
                f"The default validator runs pytest, but {found} ({path}). "
                "Running the wrong test command produces confident nonsense, so "
                "mergeset refuses to guess. Pass the project's real command "
                "(--validate-command 'pnpm run test', or staged_validation([...]) "
                "from the library), or --merge-only to check mergeability alone."
            )
    elif runner == "act":
        if shutil.which("act") is None:
            raise CapabilityError(
                "`act` is not installed; it is what runs GitHub Actions locally. "
                "Install it (https://github.com/nektos/act) or use "
                "--validate-command / the default pytest validator."
            )


def _failing_test_ids(output: str) -> list:
    """Test ids pytest reported as failed or errored.

    >>> _failing_test_ids('FAILED tests/test_a.py::test_x - AssertionError\\n')
    ['tests/test_a.py::test_x']
    >>> _failing_test_ids('FAILED tests/test_a.py::test_x[a b] - assert 1 == 2\\n')
    ['tests/test_a.py::test_x[a b]']
    """
    return list(dict.fromkeys(_FAILED_LINE.findall(output)))


def _js_failing_files(output: str) -> list:
    """Test files a vitest or jest run reported as failing.

    >>> _js_failing_files(' FAIL  src/a.test.ts > suite > case\\nFAILED x.py::t')
    ['src/a.test.ts']
    """
    return list(dict.fromkeys(_JS_FAIL_LINE.findall(output)))


_NARROW_FIELDS = ("tests", "files")


def check_narrow_template(template: str) -> str:
    """``template`` if it names only ``{tests}`` and ``{files}``; else ``ValueError``.

    Checked when the validator is made, not at the first failure mid-run.
    Literal braces are written doubled, as in :meth:`str.format`.

    >>> check_narrow_template('pnpm vitest run {files}')
    'pnpm vitest run {files}'
    >>> check_narrow_template('pytest {test}')
    Traceback (most recent call last):
    ...
    ValueError: A narrow template may name only {tests} and {files}; 'pytest {test}' names {test}. Write a literal brace as {{ or }}.
    """
    try:
        named = [
            f for _, f, _, _ in string.Formatter().parse(template) if f is not None
        ]
    except ValueError as error:
        raise ValueError(
            f"Narrow template {template!r} is not a valid format string ({error}). "
            "Write a literal brace as {{ or }}."
        ) from None
    unknown = [f for f in named if f not in _NARROW_FIELDS]
    if unknown:
        raise ValueError(
            "A narrow template may name only {tests} and {files}; "
            f"{template!r} names {{{unknown[0]}}}. Write a literal brace as {{{{ or }}}}."
        )
    return template


def _narrow_by_rerun(
    validate: Callable, rerun: Callable, *, narrow: Optional[Callable] = None
) -> None:
    """Give ``validate`` its ``rerun``, and a ``narrow`` that is a ``rerun`` of what failed.

    ``narrow``: which rerun that is, when it is not simply the failing tests and files.
    """

    def rerun_failing(outcome: ValidationOutcome) -> Optional[Callable]:
        # In a fixed order, so that one fingerprint is one run.
        return rerun(
            tests=sorted(outcome.failing_tests), files=sorted(outcome.failing_files)
        )

    setattr(validate, NARROW_ATTR, narrow or rerun_failing)
    setattr(validate, RERUN_ATTR, rerun)


def _bind_narrow(validate: Callable) -> Callable:
    """Tie ``validate``'s ``narrow`` and ``rerun`` to its own fingerprint; return ``validate``.

    A wrapper that copies ``__dict__`` (``functools.wraps`` does) inherits
    ``narrow``; if it then sets a fingerprint of its own, it checks something
    else, and narrowing to the inner validator's tests would be wrong.
    :func:`narrowed_validation` and :func:`rerun_validation` refuse in that case.
    """
    for attr in (NARROW_ATTR, RERUN_ATTR):
        method = getattr(validate, attr, None)
        if method is not None:
            method.made_for = fingerprint_of(validate)
    return validate


def _flat(items) -> list:
    """A ``rerun`` argument as one list, whatever stage it was keyed by.

    >>> _flat({'test': ['a'], '': ['b', 'a']}), _flat(('x',))
    (['a', 'b'], ['x'])
    """
    if (
        isinstance(items, dict)
        or hasattr(items, "values")
        and not isinstance(items, (list, tuple))
    ):
        return list(dict.fromkeys(i for group in items.values() for i in group))
    return list(dict.fromkeys(items or ()))


def _for_stage(items, stage: str) -> list:
    """What of a ``rerun`` argument applies to ``stage``.

    A mapping gives its ``stage`` entry plus its ``""`` one; a sequence applies to
    every stage, but an id prefixed ``"other: "`` only to that other stage.

    >>> _for_stage({'test': ['a'], '': ['b'], 'lint': ['c']}, 'test')
    ['a', 'b']
    >>> _for_stage(['build: x', 'y', 'test: z'], 'test')
    ['y', 'z']
    """
    if hasattr(items, "get") and not isinstance(items, (list, tuple)):
        return list(dict.fromkeys([*items.get(stage, ()), *items.get("", ())]))
    out = []
    for item in items or ():
        head, sep, rest = item.partition(": ")
        if sep and " " not in head and "/" not in head:
            if head == stage:
                out.append(rest)
            continue
        out.append(item)
    return list(dict.fromkeys(out))


def rerun_validation(
    validate: Optional[Callable],
    *,
    tests=(),
    files=(),
    stages: Sequence[str] = (),
) -> Optional[Callable[[str], ValidationOutcome]]:
    """``validate`` running only ``tests``, ``files`` and whole ``stages``; ``None`` if it cannot.

    ``None`` when the validator has no ``rerun``, when its ``rerun`` was inherited by
    a wrapper that checks something else, or when nothing asked for is something it
    can run alone. The result is a *screen*: its FAIL means the set fails those
    checks, its PASS says nothing about the rest.

    >>> rerun_validation(lambda worktree: None, files=['a.test.ts']) is None
    True
    """
    rerun = getattr(validate, RERUN_ATTR, None)
    if rerun is None:
        return None
    made_for = getattr(rerun, "made_for", None)
    if made_for is not None and made_for != fingerprint_of(validate):
        return None
    return rerun(tests=tests, files=files, stages=tuple(stages))


#: What ``cmd.exe`` acts on outside double quotes. Every one is escaped, the quotes
#: included, so that for ``cmd`` no part of the argument is quoted.
_CMD_SPECIAL = re.compile(r'([()%!^"<>&|])')
#: The arguments that need no quotes on Windows.
_PLAIN_ARGUMENT = re.compile(r"[\w@+:./\\-]+")


def shell_quote(argument: str, *, windows: bool = os.name == "nt") -> str:
    """``argument`` as one word of a shell command, for the shell stages run in.

    ``cmd.exe`` knows no single quotes. There the argument is quoted for the program that
    will split its own command line, then each character special to ``cmd`` is escaped.
    The double quotes that are left are for a program that is itself a ``.cmd`` file
    (``npx``, ``pnpm``), which hands its arguments to ``cmd`` a second time; an argument
    with a double quote in it may still be cut there.

    >>> shell_quote('t.py::a b', windows=False)
    "'t.py::a b'"
    >>> print(shell_quote('t.py::a', windows=True), shell_quote('t.py::a b', windows=True))
    t.py::a ^"t.py::a b^"
    >>> print(shell_quote('app/(auth)/a&b.ts', windows=True))
    ^"app/^(auth^)/a^&b.ts^"
    """
    if not windows:
        return shlex.quote(argument)
    if _PLAIN_ARGUMENT.fullmatch(argument):
        return argument
    # A backslash is only special before a double quote, the closing one included.
    escaped = re.sub(r'(\\*)"', r'\1\1\\"', argument)
    escaped = re.sub(r"(\\+)$", r"\1\1", escaped)
    return _CMD_SPECIAL.sub(r"^\1", f'"{escaped}"')


#: The longest line ``cmd.exe`` takes, less its own ``cmd.exe /c``. A longer one is an
#: error that exits with 1, like a failing check.
_LONGEST_CMD_LINE = 8191 - 40
#: The longest command ``sh -c`` can be given, in bytes: Linux takes 128 KiB for one
#: argument, whatever the length of all of them, and refuses to start a longer one.
_LONGEST_SH_COMMAND = 128 * 1024 - 1024
#: The longest list of arguments a program can be started with, less some room: 32,767
#: characters on Windows, and 1 MiB on macOS (more on Linux), the environment included.
_LONGEST_ARGUMENTS = 32_000 if os.name == "nt" else 800_000


def _length(text: str) -> int:
    """How long the system finds ``text``: characters on Windows, bytes elsewhere."""
    return len(text) if os.name == "nt" else len(os.fsencode(text))


def _fill(
    template: str,
    *,
    tests: Sequence[str],
    files: Sequence[str],
    longest: int = _LONGEST_CMD_LINE if os.name == "nt" else _LONGEST_SH_COMMAND,
) -> Optional[str]:
    """``template`` with ``{tests}`` and ``{files}`` filled, shell-quoted; ``None`` if one it names is empty.

    ``None`` too when the command is longer than ``longest``, what the shell takes: with
    that many failing tests there is nothing to narrow to.

    >>> _fill('pytest {tests}', tests=['t.py::a', 't.py::b'], files=[])
    'pytest t.py::a t.py::b'
    >>> _fill('vitest run {files}', tests=['x'], files=[]) is None
    True
    >>> _fill('pytest {tests}', tests=['t.py::a'] * 9, files=[], longest=70) is None
    True
    """
    values = {"tests": tests, "files": files}
    for name, items in values.items():
        if "{" + name + "}" in template and not items:
            return None
    command = template.format(
        **{
            name: " ".join(shell_quote(i) for i in items)
            for name, items in values.items()
        }
    )
    return command if _length(command) <= longest else None


def narrowed_validation(
    validate: Optional[Callable], outcome: Optional[ValidationOutcome]
) -> Optional[Callable[[str], ValidationOutcome]]:
    """The cheapest check that reproduces the failure in ``outcome``, or ``None``.

    ``None`` when the validator cannot narrow itself (it has no ``narrow``
    attribute), when there is no failure, or when nothing narrower than the
    full check exists for it. A narrowed check is a *screen* for one failure:
    its FAIL means the set is bad, its PASS only that this failure is absent,
    which is why it has its own fingerprint and why a conflict found with it
    is confirmed with the full validator before it is believed.

    >>> narrowed_validation(lambda worktree: None, ValidationOutcome(False)) is None
    True
    """
    narrow = getattr(validate, NARROW_ATTR, None)
    if narrow is None or outcome is None or outcome.ok:
        return None
    made_for = getattr(narrow, "made_for", None)
    if made_for is not None and made_for != fingerprint_of(validate):
        return None  # inherited by a wrapper that checks something else
    return narrow(outcome)


def _files_of(test_ids: Iterable[str]) -> list:
    """The files the failing tests live in.

    >>> _files_of(['tests/test_a.py::test_x', 'tests/test_a.py::test_y'])
    ['tests/test_a.py']
    """
    return list(dict.fromkeys(t.split("::", 1)[0] for t in test_ids))


#: Seconds a timed-out command's process group gets between SIGTERM and SIGKILL,
#: and again for its output pipes to close after the SIGKILL.
KILL_GRACE_S = 10.0


def run_tree(
    cmd,
    *,
    cwd: str,
    timeout: Optional[float],
    env: Optional[dict] = None,
    shell: bool = False,
    grace: float = KILL_GRACE_S,
    input: Optional[str] = None,
    encoding: Optional[str] = None,
) -> "tuple[str, int, bool]":
    """Run ``cmd`` and return ``(output, returncode, timed_out)``, stdout then stderr.

    ``input`` is what the command reads on its standard input (nothing by default), and
    ``encoding`` the one of all three streams (the machine's own by default). It is given
    as a file, so that a command that never reads it is still timed out (on Windows a pipe
    is written before the time is counted).

    The command runs in a process group of its own (a session on POSIX), and a
    timeout ends **the whole group**: SIGTERM, ``grace`` seconds, then SIGKILL.
    ``subprocess.run(timeout=)`` kills only the process it started: the shell of a
    ``sh -c 'npm ci && npm run gate'``, while its grandchildren (a test runner, a
    preview server) ran on as orphans, loading the machine and holding the port the
    next run's ``--strictPort`` smoke needs (on Windows it then also waited on the
    pipes they held). If a descendant left the group and still holds a
    pipe after the SIGKILL, the call stops waiting after ``grace`` and returns the
    output read so far: on POSIX it ends within ``timeout + 2 * grace``. On Windows
    ``taskkill /T`` ends the tree it can still find (not a grandchild whose parent
    already exited).
    A timed-out run's ``returncode`` is -1. An interrupt (Ctrl-C) ends the group too: the
    terminal sends it to this process's group only.

    >>> run_tree("echo hi", cwd=".", timeout=30, shell=True)
    ('hi\\n', 0, False)
    """
    posix = os.name == "posix"
    group = (
        {"start_new_session": True}
        if posix
        else {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    )
    with _as_file(input, encoding) as stdin:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            shell=shell,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding=encoding,
            errors="replace",
            **group,
        )
    try:
        out, err = _communicate(proc, timeout)
        return (out or "") + (err or ""), proc.returncode, False
    except subprocess.TimeoutExpired:
        pass
    except BaseException:
        _end_group(proc, grace=grace, posix=posix)
        raise
    _end_group(proc, grace=grace, posix=posix)
    try:
        out, err = proc.communicate(timeout=grace)
    except subprocess.TimeoutExpired as late:
        # A descendant that left the group still holds a pipe: keep what was read and
        # stop waiting on it. On POSIX the pipes are closed; on Windows the reader
        # threads are left to end with the pipe (closing would wait on their lock).
        out, err = _text(late.stdout), _text(late.stderr)
        if posix:
            for pipe in (proc.stdout, proc.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass
    return (out or "") + (err or ""), -1, True


class Stop:
    """Says to the commands of other threads that they must end (:func:`ended_by`).

    ``asked``: end as by Ctrl-C, with the usual grace. ``now``: the grace is over too.
    """

    def __init__(self) -> None:
        self.asked, self.now = threading.Event(), threading.Event()


#: What ends the commands of the current thread, besides an interrupt.
_ENDED_BY: "ContextVar[Tuple[Stop, ...]]" = ContextVar("mergeset_ended_by", default=())

#: How often a command that may be ended from another thread looks whether it is.
_LOOK_EVERY_S = 0.25


@contextmanager
def ended_by(stop: Stop):
    """Commands run in this block end, as by Ctrl-C, once ``stop`` is asked for.

    For :func:`run_tree` in a thread: Python interrupts the main thread only. Within
    another such block, either one ends them.

    >>> stop = Stop()
    >>> stop.asked.set()
    >>> try:
    ...     with ended_by(stop):
    ...         run_tree("sleep 60", cwd=".", timeout=None, shell=True)
    ... except KeyboardInterrupt:
    ...     print("ended")
    ended
    """
    token = _ENDED_BY.set((*_ENDED_BY.get(), stop))
    try:
        yield
    finally:
        _ENDED_BY.reset(token)


def _communicate(proc: subprocess.Popen, timeout: Optional[float]):
    """``proc.communicate(timeout=)``, interrupted when :func:`ended_by` says so."""
    stops = _ENDED_BY.get()
    if not stops:
        return proc.communicate(timeout=timeout)
    deadline = None if timeout is None else time.monotonic() + timeout
    while not any(stop.asked.is_set() for stop in stops):
        left = None if deadline is None else deadline - time.monotonic()
        wait = _LOOK_EVERY_S if left is None else max(0.0, min(_LOOK_EVERY_S, left))
        try:  # what was read is kept from one call to the next
            return proc.communicate(timeout=wait)
        except subprocess.TimeoutExpired:
            if left is not None and left <= wait:
                raise
    raise KeyboardInterrupt


@contextmanager
def _as_file(text: Optional[str], encoding: Optional[str]):
    """What a command reads ``text`` from: an open file, or nothing for ``None``."""
    if text is None:
        yield subprocess.DEVNULL
        return
    encoding = encoding or locale.getpreferredencoding(False)
    try:  # a file name that is not text is given as its own bytes
        data = text.encode(encoding, "surrogateescape")
    except UnicodeEncodeError:
        data = text.encode(encoding, "replace")
    with tempfile.TemporaryFile() as f:
        f.write(data)
        f.seek(0)
        yield f


def _text(data) -> str:
    if data is None:
        return ""
    return data if isinstance(data, str) else data.decode(errors="replace")


def _end_group(proc: subprocess.Popen, *, grace: float, posix: bool) -> None:
    """SIGTERM ``proc``'s process group, then SIGKILL it if the leader outlives ``grace``.

    On Windows, ``taskkill /T /F`` ends the process and its descendants."""
    if not posix:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    import signal

    def signal_group(sig):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass

    # The leader is not reaped until after the SIGKILL (``communicate`` reaps it): its
    # pid, and so the group's id, cannot be reused by an unrelated process meanwhile.
    try:
        signal_group(signal.SIGTERM)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline and not any(
            stop.now.is_set() for stop in _ENDED_BY.get()
        ):
            try:
                os.killpg(proc.pid, 0)
            except (ProcessLookupError, PermissionError):
                return
            if _only_zombies(proc.pid):
                break
            time.sleep(0.1)
        signal_group(signal.SIGKILL)
    except BaseException:  # another Ctrl-C: the grace ends, not the kill
        signal_group(signal.SIGKILL)
        raise


def _only_zombies(pgid: int) -> bool:
    """Whether every process left in group ``pgid`` has exited (a zombie): then waiting
    out the grace is pointless. ``False`` when ``ps`` cannot tell."""
    try:
        states = subprocess.run(
            ["ps", "-A", "-o", "pgid=,stat="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.split("\n")
    except (OSError, subprocess.SubprocessError):
        return False
    mine = [line.split()[1] for line in states if line.split()[:1] == [str(pgid)]]
    return bool(mine) and all(state.startswith("Z") for state in mine)


#: Windows' errors for a file that is no program: ``ERROR_BAD_EXE_FORMAT``, and
#: ``ERROR_EXE_MACHINE_TYPE_MISMATCH``.
_NOT_A_WINDOWS_PROGRAM = (193, 216)


def _could_not_start(error: OSError) -> bool:
    """Whether ``error`` says that the program is missing, or is not one.

    >>> _could_not_start(FileNotFoundError()), _could_not_start(PermissionError())
    (True, False)
    """
    return (
        isinstance(error, FileNotFoundError)
        or error.errno == errno.ENOEXEC  # a script with no `#!` line
        or getattr(error, "winerror", None) in _NOT_A_WINDOWS_PROGRAM
    )


def _environment(env: Optional[dict], *, windows: bool = os.name == "nt") -> dict:
    """This process's environment, with ``env`` on top.

    On Windows names have no case, and ``os.environ`` holds them in capitals.

    >>> _environment({'Path': 'x'}, windows=True)['PATH']
    'x'
    """
    own = {(k.upper() if windows else k): v for k, v in (env or {}).items()}
    return {**os.environ, **own}


#: What Windows starts, in the order it prefers them.
_WINDOWS_PROGRAMS = (".com", ".exe", ".bat", ".cmd")
_WINDOWS_LAUNCHERS = (".bat", ".cmd")
#: A launcher puts paths of its own before its arguments: room for two.
_LAUNCHER_ROOM = 2 * 260


def _windows_program(program: str, *, env: dict, cwd: str) -> Optional[str]:
    """The absolute path of ``program`` for a check run in ``cwd`` with ``env``, or ``None``.

    As on POSIX, only the check's own ``PATH`` and folder count. Windows itself would look
    in *this* process's folder and on *its* ``PATH``, and find only ``.exe`` files;
    ``shutil.which`` also looks in this folder, and finds files that cannot be started.
    """
    named = program.lower().endswith(_WINDOWS_PROGRAMS)
    suffixes = ("",) if named else _WINDOWS_PROGRAMS
    on_path = [f.strip('"') for f in env.get("PATH", "").split(os.pathsep)]
    folders = ["."] if os.path.dirname(program) else filter(None, on_path)
    for folder in folders:
        for suffix in suffixes:
            path = os.path.abspath(os.path.join(cwd, folder, program + suffix))
            if os.path.isfile(path):
                return path
    return None


def _windows_command(
    cmd: Sequence[str], *, env: dict, cwd: str
) -> Tuple[Union[str, List[str]], bool]:
    """What to give :func:`run_tree` for ``cmd`` on Windows, and whether it is for a shell.

    ``cmd.exe`` runs a ``.cmd`` or ``.bat`` file, started from a shell or not, so its
    arguments are quoted for that. The program's own quotes are not escaped: they hold
    the spaces of its path.
    """
    program = _windows_program(cmd[0], env=env, cwd=cwd)
    if program is None:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), cmd[0])
    if not program.lower().endswith(_WINDOWS_LAUNCHERS):
        return [program, *cmd[1:]], False
    line = " ".join([f'"{program}"', *(shell_quote(a, windows=True) for a in cmd[1:])])
    _refuse_a_long_cmd_line(line, limit=_LONGEST_CMD_LINE - _LAUNCHER_ROOM)
    return line, True


def run_program(
    cmd: Sequence[str], *, cwd: str, env: Optional[dict] = None, **options: Any
) -> "tuple[str, int, bool]":
    """:func:`run_tree` for a program found by its name on every system: on Windows npm's
    are ``.cmd`` files, which only a shell starts."""
    in_shell = False
    if os.name == "nt":
        full_env = _environment(env)
        cmd, in_shell = _windows_command(cmd, env=full_env, cwd=cwd)
    return run_tree(cmd, cwd=cwd, env=env, shell=in_shell, **options)


def _refuse_a_long_cmd_line(line: str, *, limit: int = _LONGEST_CMD_LINE) -> None:
    """Refuse what ``cmd.exe`` cannot take, before it reads as a failing check."""
    if len(line) > limit:
        raise CapabilityError(
            f"The check's command line has {len(line)} characters, and Windows' shell "
            f"takes {limit}. Name fewer or shorter paths, or pass a validator that reads "
            "them from a file."
        )


#: How long a program gets to say its version. One that takes longer did start.
_VERSION_TIMEOUT_S = 60.0


#: What pytest reads before it says its version: it may name what the project defines.
_PYTEST_OPTIONS = frozenset({"PYTEST_ADDOPTS", "PYTEST_PLUGINS"})


def _why_it_does_not_run(
    cmd: Sequence[str], said: str, returncode: int, *, env: dict, cwd: str
) -> Optional[str]:
    """Why the program of ``cmd``, which failed on Windows with this ``returncode`` and
    ``said`` this, does not run at all; or ``None`` when it does, or cannot be told.

    A launcher whose own program is gone (the ``pytest.exe`` of an environment whose Python
    was moved, a ``.cmd`` file) starts there, and exits with 1 as a failing check does.
    It says the same whatever it is asked, so it is asked for its ``--version``, from an
    empty folder and without the options of its environment. A program that runs may fail
    there too (a version read from the project's folder), but not with what the check said.
    One that lives in the check's own folder ``cwd`` is not asked, since a change may have
    broken it.
    """

    def without(text: str, arguments: Sequence[str]) -> str:
        # Without quotes: ``cmd.exe`` is given more of them than a program needs.
        asked = subprocess.list2cmdline(arguments).replace('"', "")
        return " ".join(text.replace('"', "").replace(asked, "").split())

    path = _windows_program(cmd[0], env=env, cwd=cwd)
    own = os.path.join(os.path.realpath(cwd), "")
    if path is None or os.path.realpath(path).startswith(own):
        return None
    env = {name: value for name, value in env.items() if name not in _PYTEST_OPTIONS}
    folder = tempfile.mkdtemp()
    try:
        command, in_shell = _windows_command([path, "--version"], env=env, cwd=folder)
        output, code, timed_out = run_tree(
            command, cwd=folder, timeout=_VERSION_TIMEOUT_S, env=env, shell=in_shell
        )
    finally:  # a process that outlived its time may still hold it
        shutil.rmtree(folder, ignore_errors=True)
    answer = without(output, ["--version"])
    if timed_out or code != returncode or answer != without(said, cmd[1:]):
        return None
    answer = answer[-300:] or f"exit code {returncode}"
    return f"`{path}` does not run: `--version` fails in the same way ({answer})."


def _run(
    cmd: Sequence[str],
    cwd: str,
    *,
    timeout: Optional[float],
    env: Optional[dict],
    shell: bool = False,
    has_version: bool = False,
    tail_chars: int = 4000,
) -> ValidationOutcome:
    """Run a check. ``has_version``: the program knows ``--version``, so a failure that
    names no test can be told from a program that does not run at all."""
    started = time.time()
    full_env = _environment(env)
    on_windows = os.name == "nt"
    try:
        command, in_shell = (" ".join(cmd) if shell else cmd), shell
        if on_windows and shell:
            _refuse_a_long_cmd_line(command)
        elif on_windows:
            command, in_shell = _windows_command(cmd, env=full_env, cwd=cwd)
        output, returncode, timed_out = run_tree(
            command, cwd=cwd, timeout=timeout, env=full_env, shell=in_shell
        )
        if timed_out:
            output += f"\n[mergeset] timed out after {timeout}s"
    except OSError as e:
        # A program that cannot be started is a refusal with a fix, not a
        # traceback (ADR 0023) -- and not a FAIL: it says nothing about the
        # changes (ADR 0017). CPython names the directory when it is the
        # `chdir` that failed (a vanished worktree, a different error), and
        # the program when the `exec` did; Windows names neither, and has errors of
        # its own for a missing directory and for a file that is no program.
        if on_windows and not os.path.isdir(cwd):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), cwd) from e
        if shell or not _could_not_start(e) or e.filename == cwd:
            raise
        if on_windows:
            found = _windows_program(cmd[0], env=full_env, cwd=cwd)
        else:
            found = shutil.which(cmd[0], path=full_env.get("PATH"))
        if found is None:
            fix = (
                f"Install it in the environment mergeset runs in"
                f"{' (`pip install pytest`)' if cmd[0] == 'pytest' else ''}"
            )
            why = f"`{cmd[0]}` is not on PATH, so the validator cannot run."
        else:
            fix = "Reinstall it"
            if not on_windows:
                fix += ", or fix its `#!` interpreter (a rebuilt virtual environment)"
            why = f"`{found}` was found but could not be started."
        raise CapabilityError(
            f"{why} {fix}, or pass a different validator "
            "(e.g. `--validate-command 'make test'`)."
        ) from e
    duration = time.time() - started
    failing = _failing_test_ids(output)
    if on_windows and has_version and returncode != 0 and not (timed_out or failing):
        why = _why_it_does_not_run(cmd, output, returncode, env=full_env, cwd=cwd)
        if why is not None:
            raise CapabilityError(
                f"{why} Reinstall it (a moved or rebuilt virtual environment leaves such "
                "a launcher), or pass a different validator "
                "(e.g. `--validate-command 'make test'`)."
            )
    return ValidationOutcome(
        ok=returncode == 0,
        failing_tests=failing,
        failing_files=list(
            dict.fromkeys(_files_of(failing) + _js_failing_files(output))
        ),
        duration=duration,
        stdout_tail=output[-tail_chars:],
        returncode=returncode,
    )


def pytest_validation(
    *,
    args: Sequence[str] = DEFAULT_PYTEST_ARGS,
    timeout: Optional[float] = None,
    env: Optional[dict] = None,
    select_paths: Optional[Callable[[str], Sequence[str]]] = None,
    inputs: Sequence[str] = (),
) -> Callable[[str], ValidationOutcome]:
    """A validator that runs the project's pytest suite, fail-fast by default.

    Args:
        args: Passed to pytest. Fail-fast (``-x``) is the default because the
            oracle only needs to know *whether* the set is good.
        timeout: Seconds before the run is declared failed.
        env: Extra environment variables.
        select_paths: ``worktree -> test paths`` — the seam for test-impact
            selection. Return only the tests the merged changes can affect and
            each evaluation gets dramatically cheaper. Default: run everything.
        inputs: Files outside the repository whose contents change verdicts
            (a shared ``conftest.py``, a plugin); see :func:`inputs_digest`.
    """

    def run(arguments: Sequence[str], worktree: str) -> ValidationOutcome:
        return _run(
            ["pytest", *arguments], worktree, timeout=timeout, env=env, has_version=True
        )

    def validate(worktree: str) -> ValidationOutcome:
        paths = list(select_paths(worktree)) if select_paths else []
        return run([*args, *paths], worktree)

    def only(kind: str, targets: Sequence[str]) -> Optional[Callable]:
        targets = list(dict.fromkeys(targets))
        if not targets:
            return None
        if _length(subprocess.list2cmdline(["pytest", *args, *targets])) > (
            _LONGEST_ARGUMENTS
        ):
            return None  # with that many failing tests there is nothing to narrow to

        def validate_some(worktree: str) -> ValidationOutcome:
            return run([*args, *targets], worktree)

        # pytest fails on a file it does not find, or finds no test in.
        setattr(validate_some, RUNS_WHAT_IT_NAMES, True)
        return _fingerprinted(
            validate_some,
            kind,
            args=list(args),
            tests=targets,
            timeout=timeout,
            env=env,
            inputs=inputs,
        )

    def rerun(*, tests=(), files=(), stages=()) -> Optional[Callable]:
        """Only ``tests`` and the tests in ``files`` (the fail-first probe)."""
        return only("pytest-rerun", [*_flat(tests), *_flat(files)])

    def narrow(outcome: ValidationOutcome) -> Optional[Callable]:
        """Only the failing tests; their files are where they live, and need not run whole."""
        return only("pytest-narrowed", sorted(outcome.failing_tests))

    _narrow_by_rerun(validate, rerun, narrow=narrow)
    if select_paths is not None:
        # Which tests run is now decided by a callable, and a callable's name
        # says nothing about what it selects: leave the fingerprint unknown.
        if inputs:
            raise ValueError(
                "pytest_validation(select_paths=...) has no fingerprint (only "
                "its author knows what the callable selects), so inputs= would "
                "be ignored. Drop inputs, or set validator_fingerprint on the "
                "returned validator yourself."
            )
        return validate
    return _bind_narrow(
        _fingerprinted(
            validate, "pytest", args=list(args), timeout=timeout, env=env, inputs=inputs
        )
    )


def command_validation(
    command: str,
    *,
    timeout: Optional[float] = None,
    env: Optional[dict] = None,
    inputs: Sequence[str] = (),
    narrow: Optional[str] = None,
) -> Callable[[str], ValidationOutcome]:
    """A validator that runs an arbitrary shell command in the merged worktree.

    ``inputs`` names the files outside the repository the command runs, such as
    the script in ``python ~/checks/smoke.py``: their contents join the
    validator's fingerprint, so an edited script is not answered by the old
    script's verdicts (see :func:`inputs_digest`).

    ``narrow``: a command template that reruns only what failed, with
    ``{tests}`` and/or ``{files}`` (shell-quoted failing test ids and files),
    e.g. ``'pnpm vitest run {files}'``. It lets a culprit search narrow to the
    failing tests (i2mint/mergeset#72); without it this validator cannot narrow.
    """

    def validate(worktree: str) -> ValidationOutcome:
        return _run([command], worktree, timeout=timeout, env=env, shell=True)

    if narrow is not None:
        check_narrow_template(narrow)
        _narrow_by_rerun(
            validate,
            lambda *, tests=(), files=(), stages=(): _narrowed_command(
                narrow,
                tests=_flat(tests),
                files=_flat(files),
                timeout=timeout,
                env=env,
                inputs=inputs,
            ),
        )
    return _bind_narrow(
        _fingerprinted(
            validate,
            "command",
            command=command,
            timeout=timeout,
            env=env,
            inputs=inputs,
        )
    )


def _narrowed_command(
    template: str,
    *,
    tests: Sequence[str],
    files: Sequence[str],
    timeout: Optional[float],
    env: Optional[dict],
    inputs: Sequence[str],
) -> Optional[Callable[[str], ValidationOutcome]]:
    command = _fill(template, tests=list(tests), files=list(files))
    if command is None:
        return None

    def validate_failing(worktree: str) -> ValidationOutcome:
        return _run([command], worktree, timeout=timeout, env=env, shell=True)

    return _fingerprinted(
        validate_failing,
        "command-narrowed",
        command=command,
        timeout=timeout,
        env=env,
        inputs=inputs,
    )


def act_validation(
    *,
    job: Optional[str] = None,
    timeout: Optional[float] = None,
    env: Optional[dict] = None,
    inputs: Sequence[str] = (),
) -> Callable[[str], ValidationOutcome]:
    """A validator that runs the repository's GitHub Actions locally with ``act``.

    ``inputs``: files outside the repository that change verdicts (an
    ``.actrc``, a secrets file); see :func:`inputs_digest`.
    """

    def validate(worktree: str) -> ValidationOutcome:
        check_validation_capability(worktree, "act")
        cmd = ["act", "-q"] + (["-j", job] if job else [])
        return _run(cmd, worktree, timeout=timeout, env=env, has_version=True)

    return _fingerprinted(
        validate, "act", job=job, timeout=timeout, env=env, inputs=inputs
    )


def callable_validation(
    func: Callable[[str], object],
) -> Callable[[str], ValidationOutcome]:
    """Adapt a plain user callable into a validator.

    The callable may return a :class:`ValidationOutcome` (used as-is) or
    anything truthy/falsy (interpreted as pass/fail).
    """

    def validate(worktree: str) -> ValidationOutcome:
        started = time.time()
        result = func(worktree)
        if isinstance(result, ValidationOutcome):
            return result
        return ValidationOutcome(ok=bool(result), duration=time.time() - started)

    # The adapter changes how the verdict is read, not what is checked, so a
    # fingerprint the user put on ``func`` is the adapter's too.
    fingerprint = fingerprint_of(func)
    if fingerprint is not None:
        setattr(validate, FINGERPRINT_ATTR, fingerprint)
    return validate


def merge_only_validation() -> Callable[[str], ValidationOutcome]:
    """A validator that accepts anything that merged cleanly.

    Useful as a first pass: it costs nothing and still finds every textual
    conflict, which on real branch sets is most of them.
    """

    def validate(worktree: str) -> ValidationOutcome:
        return ValidationOutcome(ok=True, stdout_tail="(merge-only: not validated)")

    # Nothing but the merge itself is inspected, and a textual conflict cannot
    # span changes that share no file. So file-overlap components genuinely do
    # combine freely here -- which is exactly the claim a whole-repo test run
    # cannot make. See `analyze(component_local=...)`.
    validate.component_local = True
    return _fingerprinted(validate, "merge-only")


def flake_tolerant(
    validate: Callable[[str], ValidationOutcome], *, retries: int = 1
) -> Callable[[str], ValidationOutcome]:
    """Re-run a failing validation ``retries`` times before believing it.

    Monotonicity is a prior, not a law, and flaky tests are the usual way it
    breaks. This is the whole-run paranoia option: it runs every genuine
    failure ``retries`` extra times. The default defence in a search is cheaper
    (``analyze(confirm_conflicts=True)`` confirms each conflict once, and
    records the ones that do not reproduce); the honest report is
    ``EvaluationLog.monotonicity_violations``.
    """

    def validate_with_retries(worktree: str) -> ValidationOutcome:
        outcome = validate(worktree)
        for _ in range(retries):
            if outcome.ok:
                return outcome
            outcome = validate(worktree)
        return outcome

    def retrying(some: Optional[Callable]) -> Optional[Callable]:
        """``some`` with the retries too, and what it says of itself."""
        if some is None:
            return None
        retried = flake_tolerant(some, retries=retries)
        if hasattr(some, "narrowed_stages"):
            retried.narrowed_stages = some.narrowed_stages
        return retried

    if getattr(validate, NARROW_ATTR, None) is not None:
        # The narrowed check is retried too: a flake while narrowing would
        # otherwise record a conflict the full, retried check never would.
        def narrow_with_retries(outcome: ValidationOutcome):
            return retrying(narrowed_validation(validate, outcome))

        setattr(validate_with_retries, NARROW_ATTR, narrow_with_retries)

    if getattr(validate, RERUN_ATTR, None) is not None:
        # A probe that flakes would start a culprit search on a good set.
        def rerun_with_retries(**which):
            return retrying(rerun_validation(validate, **which))

        setattr(validate_with_retries, RERUN_ATTR, rerun_with_retries)

    if hasattr(validate, RUNS_WHAT_IT_NAMES):
        setattr(
            validate_with_retries,
            RUNS_WHAT_IT_NAMES,
            getattr(validate, RUNS_WHAT_IT_NAMES),
        )
    inner = fingerprint_of(validate)
    if inner is None:
        return validate_with_retries
    return _bind_narrow(
        _fingerprinted(validate_with_retries, "retried", inner=inner, retries=retries)
    )


# --------------------------------------------------------------------------
# Staged validation
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ValidationStage:
    """One step of a staged validation.

    Args:
        name: What this step is (``setup``, ``build``, ``test``, ``lint``...).
            It ends up in the log and in the report, which is the whole point:
            "failed to build" and "tests failed" are different facts and a
            single pass/fail bit throws away the one you need.
        command: Shell command, run in the merged worktree.
        fingerprint: Optional ``worktree -> str``. When given, the stage is
            skipped if it already ran in this worktree with the same value —
            this is how an expensive dependency install is amortized across
            evaluations instead of being paid every time (keyed on, say, the
            hash of the lockfile).
        timeout: Seconds before the stage is declared failed.
        required: A failing required stage fails the whole validation and stops
            the sequence (the default). A non-required stage's failure is
            recorded in ``failing_tests`` and the set still counts as good —
            for an advisory pass, such as a lint the project runs as a separate
            CI job rather than a gate.
        narrow: A command template that reruns only what failed in this
            stage, with ``{tests}`` and/or ``{files}``, e.g.
            ``'pnpm vitest run {files}'`` (i2mint/mergeset#72). Without it a
            narrowed check still stops after this stage when it is the one that
            failed, but reruns it whole.
    """

    name: str
    command: str
    fingerprint: Optional[Callable[[str], str]] = None
    timeout: Optional[float] = None
    required: bool = True
    narrow: Optional[str] = None

    def __post_init__(self):
        if self.narrow is not None:
            check_narrow_template(self.narrow)


def file_fingerprint(*paths: str) -> Callable[[str], str]:
    """A fingerprint function over the contents of the given repo-relative files.

    The canonical use is a lockfile: install dependencies again only when
    ``pnpm-lock.yaml`` actually changed between two candidate merges.
    """
    import hashlib

    def fingerprint(worktree: str) -> str:
        digest = hashlib.sha256()
        for rel in paths:
            full = os.path.join(worktree, rel)
            digest.update(rel.encode())
            if os.path.exists(full):
                with open(full, "rb") as f:
                    digest.update(f.read())
        return digest.hexdigest()[:16]

    return fingerprint


def staged_validation(
    stages: Sequence[ValidationStage],
    *,
    env: Optional[dict] = None,
    inputs: Sequence[str] = (),
) -> Callable[[str], ValidationOutcome]:
    """Run an ordered list of :class:`ValidationStage` steps, reporting which one failed.

    Real projects do not have "the test command"; they have a sequence, and the
    steps are not equally interesting. A JS repo may need
    ``pnpm install`` (slow, only when the lockfile moved), then a build (a
    *prerequisite* of testing — without it the tests do not even collect, and a
    validator that skipped it would report a false failure), then the tests,
    then a lint pass.

    The failing stage's name is prefixed onto every reported failure id, so the
    log distinguishes ``build: ...`` from ``test: tests/x.ts::y``.

    ``inputs`` names files outside the repository that any stage runs; their
    contents join the fingerprint (see :func:`inputs_digest`).
    """
    done: Dict[str, Dict[str, str]] = {}

    def run_stages(
        stages: Sequence[ValidationStage], worktree: str
    ) -> ValidationOutcome:
        started = time.time()
        failures: List[str] = []
        files: List[str] = []
        tail = ""
        ok = True
        runs: List[StageRun] = []
        for stage in stages:
            if stage.fingerprint is not None:
                value = stage.fingerprint(worktree)
                if done.get(worktree, {}).get(stage.name) == value:
                    runs.append(StageRun(stage.name, skipped=True))
                    continue
            stage_started = time.time()
            outcome = _run(
                [stage.command], worktree, timeout=stage.timeout, env=env, shell=True
            )
            runs.append(
                StageRun(
                    stage.name,
                    time.time() - stage_started,
                    outcome.returncode,
                    failing_files=() if outcome.ok else tuple(outcome.failing_files),
                )
            )
            tail = f"[{stage.name}]\n{outcome.stdout_tail}"
            if outcome.ok:
                if stage.fingerprint is not None:
                    done.setdefault(worktree, {})[stage.name] = stage.fingerprint(
                        worktree
                    )
                continue
            found = outcome.failing_tests or [f"<{stage.name} failed>"]
            failures += [f"{stage.name}: {f}" for f in found]
            files += outcome.failing_files
            if stage.required:
                ok = False
                break
            # A non-required stage is *recorded* and does not veto. Otherwise the
            # flag would be nearly pointless: an advisory lint pass would exclude
            # every change set, and a project whose lint is a separate CI job
            # could not be described at all.
        return ValidationOutcome(
            ok=ok,
            failing_tests=failures,
            failing_files=list(dict.fromkeys(files)),
            duration=time.time() - started,
            stdout_tail=tail,
            returncode=0 if ok else 1,
            stages=runs,
        )

    def validate(worktree: str) -> ValidationOutcome:
        return run_stages(stages, worktree)

    def spec_of(stage_list: Sequence[ValidationStage]) -> list:
        # A stage's own `fingerprint` is left out: it decides whether a setup
        # step that already ran in this worktree runs again, not the verdict.
        return [
            [
                s.name,
                s.command,
                _same_verdicts(timeout=s.timeout)["timeout"],
                s.required,
            ]
            for s in stage_list
        ]

    def rerun(*, tests=(), files=(), stages=()) -> Optional[Callable]:
        """The stages a full run would reach, narrowed where it can, up to the last one asked for.

        A stage with a ``narrow`` template runs only the tests and files meant for it
        (``{stage: ...}``; ``""`` entries go to it only when it is the one narrowable
        stage, since a file means nothing to another runner), and is left out when
        nothing is meant for it. A stage named in ``stages`` runs whole. Every other
        stage before the last one picked runs as it does in the full check (a build
        the tests need, an install), so the probe judges the tree the full check
        would; stages after it are left out. ``None`` when no check would run. The
        result's ``narrowed_stages`` names the stages it narrowed.
        """
        return rerun_among(stages_, tests=tests, files=files, stages=stages)

    def rerun_among(
        among: Sequence[ValidationStage], *, tests=(), files=(), stages=()
    ) -> Optional[Callable]:
        """:func:`rerun`, as if ``among`` were all the stages there are."""
        wanted = set(stages)
        narrowable = [s.name for s in among if s.narrow]
        shared = len(narrowable) == 1

        def meant_for(items, stage):
            if hasattr(items, "get") and not isinstance(items, (list, tuple)):
                return list(
                    dict.fromkeys(
                        [*items.get(stage, ()), *(items.get("", ()) if shared else ())]
                    )
                )
            if shared:
                return _for_stage(items, stage)
            prefix = f"{stage}: "
            return [i[len(prefix) :] for i in items or () if i.startswith(prefix)]

        plan: List[ValidationStage] = []
        narrowed: List[str] = []
        last = -1
        for stage in among:
            if stage.name in wanted:
                plan.append(stage)
                last = len(plan) - 1
                continue
            if stage.narrow:
                command = _fill(
                    stage.narrow,
                    tests=meant_for(tests, stage.name),
                    files=meant_for(files, stage.name),
                )
                if command:
                    plan.append(
                        dataclasses.replace(stage, command=command, fingerprint=None)
                    )
                    narrowed.append(stage.name)
                    last = len(plan) - 1
                continue
            plan.append(stage)
        if last < 0:
            return None
        picked = plan[: last + 1]

        def validate_some(worktree: str) -> ValidationOutcome:
            return run_stages(picked, worktree)

        some = _fingerprinted(
            validate_some,
            "staged-rerun",
            stages=spec_of(picked),
            env=env,
            inputs=inputs,
        )
        some.narrowed_stages = tuple(narrowed)
        return some

    def narrow(outcome: ValidationOutcome) -> Optional[Callable]:
        """The stages up to the one that failed, that one narrowed if it can be (#72).

        The setup stage's fingerprint cache is shared with the full check, so a
        narrowed run in a reused worktree does not reinstall.
        """
        reached = stages_[: len(outcome.stages)]
        if not reached or [s.name for s in reached] != [r.name for r in outcome.stages]:
            return None  # an outcome that does not say, or from some other stages
        failed, prefix = outcome.stages[-1], f"{reached[-1].name}: "
        before = tuple(s.name for s in reached[:-1])
        tests = [
            t[len(prefix) :] for t in outcome.failing_tests if t.startswith(prefix)
        ]
        files = failed.failing_files
        if not any(run.failing_files for run in outcome.stages):
            files = outcome.failing_files  # a row from before they were kept
        some = rerun_among(
            reached,
            # Sorted, so that one fingerprint is one run. ``<test failed>`` is no test.
            tests={failed.name: sorted(t for t in tests if not t.startswith("<"))},
            files={failed.name: sorted(files)},
            stages=before,
        )
        if failed.name in getattr(some, "narrowed_stages", ()):
            return some
        if len(reached) == len(stages_):
            return None  # nothing narrower than the full check exists
        return rerun_among(reached, stages=(*before, failed.name))

    stages_ = list(stages)
    _narrow_by_rerun(validate, rerun, narrow=narrow)
    return _bind_narrow(
        _fingerprinted(
            validate, "staged", stages=spec_of(stages), env=env, inputs=inputs
        )
    )


def js_validation(
    *,
    install: str = "pnpm install --frozen-lockfile",
    build: Optional[str] = None,
    test: str = "pnpm run test",
    lint: Optional[str] = None,
    lockfile: str = "pnpm-lock.yaml",
    timeout: Optional[float] = None,
    inputs: Sequence[str] = (),
) -> Callable[[str], ValidationOutcome]:
    """A staged validator shaped like a JavaScript project.

    Install is fingerprinted on the lockfile so it runs only when dependencies
    actually changed; the build, when given, is a required prerequisite of the
    tests rather than part of them. ``inputs``: files outside the repository
    that any step runs (see :func:`inputs_digest`).
    """
    stages = [
        ValidationStage(
            "setup", install, fingerprint=file_fingerprint(lockfile), timeout=timeout
        )
    ]
    if build:
        stages.append(ValidationStage("build", build, timeout=timeout))
    stages.append(ValidationStage("test", test, timeout=timeout))
    if lint:
        stages.append(ValidationStage("lint", lint, timeout=timeout, required=False))
    return staged_validation(stages, inputs=inputs)
