"""The oracle is part of each change: the tests a change adds, edits or removes.

Most of ``mergeset`` reads as one oracle judging many changes. In a real
repository each change also brings its own tests: it adds some, edits some,
removes some, touches a ``conftest.py`` or a fixture. The suite that judges a
set is the merged tree's, so it is the base's tests with every change's
additions, edits and removals applied. That is many-to-many, and three things
follow from it (ADRs 0043-0046):

- **The closure.** "A passing set's subsets pass" assumes the subsets are judged
  by the same tests. A subset that leaves out a change which edited or removed
  tests runs the *stronger* base version, so its PASS is not inferred
  (:class:`mergeset.log.EvaluationLog`, ``rewrites_oracle``).
- **The guard.** A passing set holding such a change is also run with the base's
  version of what it rewrote (:func:`guard_paths`, used by
  :func:`mergeset.oracle.git_oracle`), so "C weakens a test B needs" is found
  rather than passed.
- **The direction.** A conflict whose failing test belongs to one change's delta
  is "A's test fails on B's code", and is probed on base+B
  (:mod:`mergeset.attribution`).

This module computes the delta from a change's diff. Which paths count as
oracle is a seam, ``classify``: ``path -> 'test' | 'config' | 'fixture' | None``.
The default knows the common test runners' discovery rules and config files;
pass your own for a repository whose tests live elsewhere.
"""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass, field
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from mergeset.base import ChangeId, MergesetError, ValidationOutcome, _same_path

#: ``path -> 'test' | 'config' | 'fixture' | None`` (``None``: not oracle).
Classifier = Callable[[str], Optional[str]]

TEST, CONFIG, FIXTURE = "test", "config", "fixture"

#: Test modules, by the discovery rules of pytest, jest/vitest, go and rspec.
_TEST_MODULE = re.compile(
    r"(?:^|/)(?:test_[^/]*\.py|[^/]*_test\.py|[^/]*\.(?:test|spec)\.[cm]?[jt]sx?"
    r"|[^/]*_test\.go|[^/]*_spec\.rb)$"
)
#: Files that change how *every* test runs, wherever they sit.
_CONFIG_NAME = re.compile(
    r"(?:^|/)(?:conftest\.py|pytest\.ini|tox\.ini|noxfile\.py|\.coveragerc"
    r"|(?:jest|vitest|playwright|cypress)\.config\.[cm]?[jt]s|karma\.conf\.[cm]?js"
    r"|\.mocharc\.[a-z]+)$"
)
#: Data tests read: fixtures, snapshots, golden files.
_FIXTURE = re.compile(
    r"(?:^|/)(?:fixtures?|testdata|test_data|__snapshots__|snapshots)/|\.snap$"
)
#: A test directory: anything in it that is not a test module supports tests.
_TEST_DIR = re.compile(r"(?:^|/)(?:tests?|__tests__|spec)/")


def default_oracle_classifier(path: str) -> Optional[str]:
    """What ``path`` is to the test suite, by the common runners' conventions.

    ``pyproject.toml`` and ``setup.cfg`` can hold pytest settings, and are not
    classified: most edits to them are not about tests, and calling every one
    an oracle rewrite would cost the closure for nothing. A repository that
    keeps its test settings there passes a classifier that says so.

    >>> [default_oracle_classifier(p) for p in (
    ...     'tests/test_api.py', 'src/app.test.ts', 'tests/conftest.py',
    ...     'tests/fixtures/a.json', 'tests/helpers.py', 'src/app.py')]
    ['test', 'test', 'config', 'fixture', 'fixture', None]
    """
    if _CONFIG_NAME.search(path):
        return CONFIG
    if _TEST_MODULE.search(path):
        return TEST
    if _FIXTURE.search(path) or _TEST_DIR.search(path):
        return FIXTURE
    return None


@dataclass(frozen=True)
class OracleDelta:
    """What one change does to the oracle: the oracle paths it adds, edits, removes.

    ``kinds`` says what each path is (``'test'``, ``'config'``, ``'fixture'``).
    Granularity is the file: an edit to a test file is an edit, even one that
    only appends a test, because appending a line can also skip or short-cut
    an existing test.

    >>> d = OracleDelta(added=('tests/test_new.py',), edited=('tests/test_old.py',),
    ...                 kinds={'tests/test_new.py': 'test', 'tests/test_old.py': 'test'})
    >>> d.rewrites, d.rewritten, d.own_tests
    (True, ('tests/test_old.py',), ('tests/test_new.py', 'tests/test_old.py'))
    >>> d.summary()
    'tests +1 ~1'
    >>> OracleDelta(added=('tests/test_new.py',), kinds={'tests/test_new.py': 'test'}).rewrites
    False
    """

    added: Tuple[str, ...] = ()
    edited: Tuple[str, ...] = ()
    removed: Tuple[str, ...] = ()
    kinds: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        for name in ("added", "edited", "removed"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        object.__setattr__(self, "kinds", dict(self.kinds))

    def __bool__(self) -> bool:
        return bool(self.added or self.edited or self.removed)

    @property
    def rewritten(self) -> Tuple[str, ...]:
        """Paths whose base version this change replaces or takes away.

        Edits and removals, and an *added* configuration file: a new
        ``conftest.py`` changes how the base's own tests run.
        """
        added_config = tuple(p for p in self.added if self.kinds.get(p) == CONFIG)
        return self.edited + self.removed + added_config

    @property
    def rewrites(self) -> bool:
        """True iff a set without this change is judged by different base tests."""
        return bool(self.rewritten)

    @property
    def own_tests(self) -> Tuple[str, ...]:
        """The test files whose version in the merged tree is this change's."""
        return tuple(p for p in self.added + self.edited if self.kinds.get(p) == TEST)

    def kind(self, path: str) -> Optional[str]:
        """What ``path`` is, as classified."""
        return self.kinds.get(path)

    def summary(self) -> str:
        """A short line for a report: ``tests +2 ~1 -1; config ~1``; ``''`` when empty."""
        parts = []
        for kind, label in ((TEST, "tests"), (CONFIG, "config"), (FIXTURE, "fixtures")):
            counts = [
                f"{sign}{n}"
                for sign, paths in (
                    ("+", self.added),
                    ("~", self.edited),
                    ("-", self.removed),
                )
                if (n := sum(1 for p in paths if self.kinds.get(p) == kind))
            ]
            if counts:
                parts.append(f"{label} {' '.join(counts)}")
        return "; ".join(parts)

    def to_jdict(self) -> dict:
        """JSON-able view."""
        return {
            "added": list(self.added),
            "edited": list(self.edited),
            "removed": list(self.removed),
            "kinds": dict(self.kinds),
        }

    @classmethod
    def from_jdict(cls, d: Mapping[str, Any]) -> "OracleDelta":
        """Inverse of :meth:`to_jdict`."""
        return cls(
            added=d.get("added") or (),
            edited=d.get("edited") or (),
            removed=d.get("removed") or (),
            kinds=d.get("kinds") or {},
        )


def oracle_delta(
    name_status: Iterable[Tuple[str, str]],
    *,
    classify: Classifier = default_oracle_classifier,
) -> OracleDelta:
    """The oracle delta of a diff given as ``(status, path)`` rows (``A``/``M``/``D``).

    >>> oracle_delta([('M', 'src/a.py'), ('A', 'tests/test_a.py'),
    ...               ('D', 'tests/test_b.py')]).summary()
    'tests +1 -1'
    """
    buckets: Dict[str, List[str]] = {"A": [], "M": [], "D": []}
    kinds: Dict[str, str] = {}
    for status, path in name_status:
        kind = classify(path)
        if kind is None:
            continue
        if kind not in (TEST, CONFIG, FIXTURE):
            raise ValueError(
                f"An oracle classifier returns 'test', 'config', 'fixture' or "
                f"None; it returned {kind!r} for {path!r}."
            )
        kinds[path] = kind
        # Copies, type changes and the like are edits as far as a runner cares.
        buckets.get(status, buckets["M"]).append(path)
    return OracleDelta(buckets["A"], buckets["M"], buckets["D"], kinds)


def git_oracle_deltas(
    repo: str,
    base: str,
    heads: Mapping[ChangeId, str],
    *,
    classify: Classifier = default_oracle_classifier,
) -> Dict[ChangeId, OracleDelta]:
    """Each change's oracle delta, from ``git diff --name-status base...head``."""
    from mergeset.gitops import changed_paths_status

    return {
        cid: oracle_delta(changed_paths_status(repo, base, head), classify=classify)
        for cid, head in heads.items()
    }


def rewriters(deltas: Mapping[ChangeId, OracleDelta]) -> frozenset:
    """The changes whose absence leaves a set judged by different base tests.

    >>> d = {'a': OracleDelta(edited=('t/test_a.py',), kinds={'t/test_a.py': 'test'}),
    ...      'b': OracleDelta()}
    >>> sorted(rewriters(d))
    ['a']
    """
    return frozenset(cid for cid, delta in deltas.items() if delta.rewrites)


def rewritten_paths(deltas: Mapping[ChangeId, OracleDelta]) -> Dict[ChangeId, tuple]:
    """``{change id: what it rewrote}``, for the changes that rewrite the oracle.

    What :meth:`mergeset.log.EvaluationLog.pin` takes as ``rewrites_oracle``.
    """
    return {cid: d.rewritten for cid, d in deltas.items() if d.rewrites}


# --- running a tree with some paths taken from another commit ---------------


def overlay(worktree: str, commit: str, paths: Iterable[str]) -> None:
    """Make each of ``paths`` in ``worktree`` what it is in ``commit``.

    A path ``commit`` does not have is taken out of the tree: the base's
    version of a test file a change added is no file at all. Paths are
    literal (a ``[`` in a file name is not a glob), and a path that cannot be
    restored raises: a guard run on an unrestored tree would pass for nothing.
    """
    from mergeset.gitops import git

    for path in paths:
        if git(worktree, "cat-file", "-e", f"{commit}:{path}").ok:
            done = git(worktree, "--literal-pathspecs", "checkout", commit, "--", path)
            if not done.ok:
                raise MergesetError(
                    f"Could not put {path!r} from {commit[:12]} into {worktree}: "
                    f"{done.stderr.strip()}"
                )
        else:
            full = os.path.join(worktree, path)
            if os.path.isfile(full):
                os.remove(full)  # a throwaway tree: the next checkout restores it


def focused(
    validate: Callable[[str], ValidationOutcome],
    paths: Sequence[str],
    kinds: Mapping[str, str],
) -> Callable[[str], ValidationOutcome]:
    """The cheapest run that judges ``paths``: only those test files, or everything.

    When every path is a test file and the validator can run only some files
    (its ``rerun``, :func:`mergeset.validation.rerun_validation`, the seam the
    fail-first probe uses), only they run, after any stage they need (a staged
    validator's install); else, when it can narrow itself to failing *files*
    (:func:`mergeset.validation.narrowed_validation`), that. A staged validator
    is reached only through ``rerun``: its ``narrow`` needs a real failure that
    names the stage. The files are offered as files, never as test ids: a
    template such as ``go test -run {tests}`` given file paths would run nothing
    and pass. The one exception is pytest, whose test ids are file paths. A
    configuration or fixture file affects tests it does not name, so the full
    validator runs; so it does when the validator cannot narrow. Both are sound
    here: the trees this runs on passed the full validator without the overlay,
    so any new failure is the overlaid paths'.

    A template belongs to one runner, and nothing says which files are its own: vitest
    given a Python test finds nothing to run, and fails, or passes. So the narrower run
    answers only when it is pytest itself, which fails on a file it cannot run, when
    what it printed shows that it ran every path (:func:`_ran`), or when its failure
    names one; else the full validator runs too, and answers.
    """
    from mergeset.validation import (
        fingerprint_of,
        narrowed_validation,
        rerun_validation,
    )

    tests = [p for p in paths if kinds.get(p) == TEST]
    if tests and len(tests) == len(list(paths)):
        some = rerun_validation(validate, files=tests)
        if some is not None:
            return _or_in_full(some, validate, tests)
        as_ids = (fingerprint_of(validate) or "").startswith("pytest:")
        narrowed = narrowed_validation(
            validate,
            ValidationOutcome(
                False, failing_tests=tests if as_ids else (), failing_files=tests
            ),
        )
        if narrowed is not None:
            return _or_in_full(narrowed, validate, tests)
    return validate


def _or_in_full(
    some: Callable[[str], ValidationOutcome],
    validate: Callable[[str], ValidationOutcome],
    paths: Sequence[str],
) -> Callable[[str], ValidationOutcome]:
    """``some``, which should run only ``paths``; ``validate`` when it does not show it did."""

    from mergeset.validation import RUNS_WHAT_IT_NAMES

    def check(worktree: str) -> ValidationOutcome:
        outcome = some(worktree)
        if not outcome.ok:
            shown = blamed_paths(outcome, paths)
        else:
            shown = getattr(some, RUNS_WHAT_IT_NAMES, False) or _ran(
                outcome, paths, worktree
            )
        return outcome if shown else validate(worktree)

    return check


#: pytest's own last line, and no other runner's count (``5 passed (3.2s)``).
_PYTEST_PASSED = re.compile(r"\b[1-9]\d* passed\b[^;\n]* in \d[\d.]*s\b")
#: The line vitest and jest print for a test file that passed.
_FILE_PASSED = re.compile(
    r"(?:^|\s)(?:\u2713|\u2714|\u221a|PASS)[ \t]+(?:\|[^|\n]+\|[ \t]+)?(\S+)(?=\s*$|\s+\()",
    re.M,
)
_COLOUR = re.compile(r"\x1b\[[\d;]*m")


def _ran(outcome: ValidationOutcome, paths: Sequence[str], worktree: str) -> bool:
    """Whether what a passing check printed shows that it ran the tests in ``paths``.

    Only a result counts: pytest's count of what passed, or a JavaScript runner's line
    for the file. A name alone may be the echo of the command, or a warning. A runner in
    a package prints the path from there; it counts when one file of the tree ends so.
    When in doubt, ``False``: the full check then costs a run.

    >>> def ran(printed, *paths):
    ...     return _ran(ValidationOutcome(True, stdout_tail=printed), paths, '.')
    >>> ran('..  [100%]\\n2 passed in 0.1s', 'tests/test_a.py')
    True
    >>> ran('Tests  2 passed (2)', 'tests/test_a.py')
    False
    >>> ran(' \u2713 src/a.test.ts (2 tests) 3ms', 'src/a.test.ts')
    True
    >>> ran(' \u2713 src/a.test.ts (2 tests) 3ms', 'src/a.test.ts', 'tests/test_a.py')
    False
    >>> ran('vitest run src/a.test.ts', 'src/a.test.ts')
    False
    """
    printed = _COLOUR.sub("", outcome.stdout_tail or "")
    if all(path.endswith(".py") for path in paths) and _PYTEST_PASSED.search(printed):
        return True
    named = {name.replace("\\", "/") for name in _FILE_PASSED.findall(printed)}
    if not named:
        return False
    root = os.path.realpath(worktree).replace("\\", "/") + "/"
    named = {posixpath.normpath(name.removeprefix(root)) for name in named}
    tree = {*_files_in(worktree), *paths}
    ran = set()
    for name in named:
        ending_so = [f for f in tree if f == name or f.endswith("/" + name)]
        if len(ending_so) == 1:
            ran.add(ending_so[0])
    return ran.issuperset(paths)


def _files_in(worktree: str) -> List[str]:
    """What git tracks in ``worktree``; nothing when it is no repository."""
    from mergeset.gitops import git

    listed = git(worktree, "ls-files", "-z")
    return [f for f in listed.stdout.split("\0") if f] if listed.ok else []


def blamed_paths(outcome: ValidationOutcome, paths: Iterable[str]) -> List[str]:
    """Which of ``paths`` the failure names.

    >>> blamed_paths(ValidationOutcome(False, failing_tests=['tests/test_x.py::t']),
    ...              ['tests/test_x.py', 'tests/test_y.py'])
    ['tests/test_x.py']
    """
    named = [
        *outcome.failing_files,
        *(t.split("::", 1)[0] for t in outcome.failing_tests),
    ]
    return [p for p in paths if any(_same_path(p, f) for f in named)]


def run_overlaid(
    repo: str,
    base: str,
    heads: Sequence[Tuple[ChangeId, str]],
    *,
    overlay_from: str,
    paths: Sequence[str],
    validate: Callable[[str], ValidationOutcome],
    kinds: Mapping[str, str],
    worktree_root: Optional[str] = None,
    reuse_worktree: Optional[str] = None,
) -> Optional[ValidationOutcome]:
    """Merge ``heads`` onto ``base``, take ``paths`` from ``overlay_from``, judge them.

    ``None`` when the heads do not merge (nothing was run).
    """
    from mergeset.gitops import merged_worktree

    with merged_worktree(
        repo, base, heads, root=worktree_root, reuse=reuse_worktree
    ) as (worktree, _):
        if worktree is None:
            return None
        overlay(worktree, overlay_from, paths)
        return focused(validate, paths, kinds)(worktree)


def guard_paths(
    run: Callable[[Sequence[str]], Optional[ValidationOutcome]],
    candidates: Sequence[str],
    kinds: Mapping[str, str],
    *,
    passes_alone: Callable[[], bool] = lambda: True,
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """Split a change's rewritten paths into ``(guardable, skipped)``.

    ``run(paths)`` judges the base's version of ``paths`` on the change's own
    code (base + the change). A path whose base version fails there is a
    deliberate change of contract: the change meant its test to check
    something else, and the base's version cannot guard any set holding it.
    The rest pass there, so a failure of theirs on a larger set is the larger
    set's doing.

    Paths are dropped as the failures name them; a failure that names none of
    them drops the non-test paths first (a restored fixture or config breaking
    the change's own new tests), then everything. At most one run per path.

    A failure that names none of them may not be theirs at all: a change that needs
    another one fails by itself. ``passes_alone`` says whether it passes with nothing
    restored; it is asked once, and only then. If it does not, nothing was learned of
    the paths left, and they are kept: a larger set is still checked against them.

    >>> def run(paths):  # the base's test_b fails on this change's code
    ...     bad = [p for p in paths if p == 'tests/test_b.py']
    ...     return ValidationOutcome(not bad, failing_files=bad)
    >>> guard_paths(run, ['tests/test_a.py', 'tests/test_b.py'],
    ...             {'tests/test_a.py': 'test', 'tests/test_b.py': 'test'})
    (('tests/test_a.py',), ('tests/test_b.py',))
    """
    keep = list(candidates)
    skipped: List[str] = []
    alone: Optional[bool] = None
    while keep:
        outcome = run(keep)
        if outcome is None or outcome.ok:
            if outcome is None:
                skipped.extend(keep)
                keep = []
            break
        blamed = blamed_paths(outcome, keep)
        if not blamed:
            if alone is None:
                alone = passes_alone()
            if not alone:
                break
            blamed = [p for p in keep if kinds.get(p) != TEST] or list(keep)
        skipped.extend(blamed)
        keep = [p for p in keep if p not in blamed]
    return tuple(keep), tuple(skipped)
