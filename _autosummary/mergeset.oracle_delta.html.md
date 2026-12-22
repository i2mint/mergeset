# mergeset.oracle_delta

The oracle is part of each change: the tests a change adds, edits or removes.

Most of `mergeset` reads as one oracle judging many changes. In a real
repository each change also brings its own tests: it adds some, edits some,
removes some, touches a `conftest.py` or a fixture. The suite that judges a
set is the merged tree’s, so it is the base’s tests with every change’s
additions, edits and removals applied. That is many-to-many, and three things
follow from it (ADRs 0043-0046):

- **The closure.** “A passing set’s subsets pass” assumes the subsets are judged
  by the same tests. A subset that leaves out a change which edited or removed
  tests runs the *stronger* base version, so its PASS is not inferred
  ([`mergeset.log.EvaluationLog`](mergeset.log.html.md#mergeset.log.EvaluationLog), `rewrites_oracle`).
- **The guard.** A passing set holding such a change is also run with the base’s
  version of what it rewrote ([`guard_paths()`](#mergeset.oracle_delta.guard_paths), used by
  [`mergeset.oracle.git_oracle()`](mergeset.oracle.html.md#mergeset.oracle.git_oracle)), so “C weakens a test B needs” is found
  > rather than passed.
- **The direction.** A conflict whose failing test belongs to one change’s delta
  is “A’s test fails on B’s code”, and is probed on base+B
  ([`mergeset.attribution`](mergeset.attribution.html.md#module-mergeset.attribution)).

This module computes the delta from a change’s diff. Which paths count as
oracle is a seam, `classify`: `path -> 'test' | 'config' | 'fixture' | None`.
The default knows the common test runners’ discovery rules and config files;
pass your own for a repository whose tests live elsewhere.

### Module Attributes

| [`Classifier`](#mergeset.oracle_delta.Classifier)   | not oracle).   |
|---------------------------------------------------------------|----------------|

### Functions

| [`blamed_paths`](#mergeset.oracle_delta.blamed_paths)(outcome, paths)                    | Which of `paths` the failure names.                                         |
|--------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------|
| [`default_oracle_classifier`](#mergeset.oracle_delta.default_oracle_classifier)(path)                 | What `path` is to the test suite, by the common runners' conventions.       |
| [`focused`](#mergeset.oracle_delta.focused)(validate, paths, kinds)                 | The cheapest run that judges `paths`: only those test files, or everything. |
| [`git_oracle_deltas`](#mergeset.oracle_delta.git_oracle_deltas)(repo, base, heads, \*[, ...]) | Each change's oracle delta, from `git diff --name-status base...head`.      |
| [`guard_paths`](#mergeset.oracle_delta.guard_paths)(run, candidates, kinds, \*[, ...])  | Split a change's rewritten paths into `(guardable, skipped)`.               |
| [`oracle_delta`](#mergeset.oracle_delta.oracle_delta)(name_status, \*[, classify])       | The oracle delta of a diff given as `(status, path)` rows (`A`/`M`/`D`).    |
| [`overlay`](#mergeset.oracle_delta.overlay)(worktree, commit, paths)                | Make each of `paths` in `worktree` what it is in `commit`.                  |
| [`rewriters`](#mergeset.oracle_delta.rewriters)(deltas)                               | The changes whose absence leaves a set judged by different base tests.      |
| [`rewritten_paths`](#mergeset.oracle_delta.rewritten_paths)(deltas)                         | `{change id: what it rewrote}`, for the changes that rewrite the oracle.    |
| [`run_overlaid`](#mergeset.oracle_delta.run_overlaid)(repo, base, heads, \*, ...[, ...]) | Merge `heads` onto `base`, take `paths` from `overlay_from`, judge them.    |

### Classes

| [`OracleDelta`](#mergeset.oracle_delta.OracleDelta)([added, edited, removed, kinds])   | What one change does to the oracle: the oracle paths it adds, edits, removes.   |
|-------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------|

### mergeset.oracle_delta.Classifier

not oracle).

* **Type:**
  `path -> 'test' | 'config' | 'fixture' | None` (`None`

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### *class* mergeset.oracle_delta.OracleDelta(added=(), edited=(), removed=(), kinds=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What one change does to the oracle: the oracle paths it adds, edits, removes.

`kinds` says what each path is (`'test'`, `'config'`, `'fixture'`).
Granularity is the file: an edit to a test file is an edit, even one that
only appends a test, because appending a line can also skip or short-cut
an existing test.

```pycon
>>> d = OracleDelta(added=('tests/test_new.py',), edited=('tests/test_old.py',),
...                 kinds={'tests/test_new.py': 'test', 'tests/test_old.py': 'test'})
>>> d.rewrites, d.rewritten, d.own_tests
(True, ('tests/test_old.py',), ('tests/test_new.py', 'tests/test_old.py'))
>>> d.summary()
'tests +1 ~1'
>>> OracleDelta(added=('tests/test_new.py',), kinds={'tests/test_new.py': 'test'}).rewrites
False
```

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](#mergeset.oracle_delta.OracleDelta.to_jdict).

* **Return type:**
  [`OracleDelta`](#mergeset.oracle_delta.OracleDelta)

#### kind(path)

What `path` is, as classified.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### *property* own_tests *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

The test files whose version in the merged tree is this change’s.

#### *property* rewrites *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff a set without this change is judged by different base tests.

#### *property* rewritten *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

Paths whose base version this change replaces or takes away.

Edits and removals, and an *added* configuration file: a new
`conftest.py` changes how the base’s own tests run.

#### summary()

A short line for a report: `tests +2 ~1 -1; config ~1`; `''` when empty.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### mergeset.oracle_delta.blamed_paths(outcome, paths)

Which of `paths` the failure names.

```pycon
>>> blamed_paths(ValidationOutcome(False, failing_tests=['tests/test_x.py::t']),
...              ['tests/test_x.py', 'tests/test_y.py'])
['tests/test_x.py']
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.oracle_delta.default_oracle_classifier(path)

What `path` is to the test suite, by the common runners’ conventions.

`pyproject.toml` and `setup.cfg` can hold pytest settings, and are not
classified: most edits to them are not about tests, and calling every one
an oracle rewrite would cost the closure for nothing. A repository that
keeps its test settings there passes a classifier that says so.

```pycon
>>> [default_oracle_classifier(p) for p in (
...     'tests/test_api.py', 'src/app.test.ts', 'tests/conftest.py',
...     'tests/fixtures/a.json', 'tests/helpers.py', 'src/app.py')]
['test', 'test', 'config', 'fixture', 'fixture', None]
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.oracle_delta.focused(validate, paths, kinds)

The cheapest run that judges `paths`: only those test files, or everything.

When every path is a test file and the validator can run only some files
(its `rerun`, [`mergeset.validation.rerun_validation()`](mergeset.validation.html.md#mergeset.validation.rerun_validation), the seam the
fail-first probe uses), only they run, after any stage they need (a staged
validator’s install); else, when it can narrow itself to failing *files*
([`mergeset.validation.narrowed_validation()`](mergeset.validation.html.md#mergeset.validation.narrowed_validation)), that. A staged validator
is reached only through `rerun`: its `narrow` needs a real failure that
names the stage. The files are offered as files, never as test ids: a
template such as `go test -run {tests}` given file paths would run nothing
and pass. The one exception is pytest, whose test ids are file paths. A
configuration or fixture file affects tests it does not name, so the full
validator runs; so it does when the validator cannot narrow. Both are sound
here: the trees this runs on passed the full validator without the overlay,
so any new failure is the overlaid paths’.

A template belongs to one runner, and nothing says which files are its own: vitest
given a Python test finds nothing to run, and fails, or passes. So the narrower run
answers only when it is pytest itself, which fails on a file it cannot run, when
what it printed shows that it ran every path (`_ran()`), or when its failure
names one; else the full validator runs too, and answers.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.oracle_delta.git_oracle_deltas(repo, base, heads, \*, classify=<function default_oracle_classifier>)

Each change’s oracle delta, from `git diff --name-status base...head`.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`OracleDelta`](#mergeset.oracle_delta.OracleDelta)]

### mergeset.oracle_delta.guard_paths(run, candidates, kinds, \*, passes_alone=<function <lambda>>)

Split a change’s rewritten paths into `(guardable, skipped)`.

`run(paths)` judges the base’s version of `paths` on the change’s own
code (base + the change). A path whose base version fails there is a
deliberate change of contract: the change meant its test to check
something else, and the base’s version cannot guard any set holding it.
The rest pass there, so a failure of theirs on a larger set is the larger
set’s doing.

Paths are dropped as the failures name them; a failure that names none of
them drops the non-test paths first (a restored fixture or config breaking
the change’s own new tests), then everything. At most one run per path.

A failure that names none of them may not be theirs at all: a change that needs
another one fails by itself. `passes_alone` says whether it passes with nothing
restored; it is asked once, and only then. If it does not, nothing was learned of
the paths left, and they are kept: a larger set is still checked against them.

```pycon
>>> def run(paths):  # the base's test_b fails on this change's code
...     bad = [p for p in paths if p == 'tests/test_b.py']
...     return ValidationOutcome(not bad, failing_files=bad)
>>> guard_paths(run, ['tests/test_a.py', 'tests/test_b.py'],
...             {'tests/test_a.py': 'test', 'tests/test_b.py': 'test'})
(('tests/test_a.py',), ('tests/test_b.py',))
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]]

### mergeset.oracle_delta.oracle_delta(name_status, \*, classify=<function default_oracle_classifier>)

The oracle delta of a diff given as `(status, path)` rows (`A`/`M`/`D`).

```pycon
>>> oracle_delta([('M', 'src/a.py'), ('A', 'tests/test_a.py'),
...               ('D', 'tests/test_b.py')]).summary()
'tests +1 -1'
```

* **Return type:**
  [`OracleDelta`](#mergeset.oracle_delta.OracleDelta)

### mergeset.oracle_delta.overlay(worktree, commit, paths)

Make each of `paths` in `worktree` what it is in `commit`.

A path `commit` does not have is taken out of the tree: the base’s
version of a test file a change added is no file at all. Paths are
literal (a `[` in a file name is not a glob), and a path that cannot be
restored raises: a guard run on an unrestored tree would pass for nothing.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.oracle_delta.rewriters(deltas)

The changes whose absence leaves a set judged by different base tests.

```pycon
>>> d = {'a': OracleDelta(edited=('t/test_a.py',), kinds={'t/test_a.py': 'test'}),
...      'b': OracleDelta()}
>>> sorted(rewriters(d))
['a']
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.oracle_delta.rewritten_paths(deltas)

`{change id: what it rewrote}`, for the changes that rewrite the oracle.

What [`mergeset.log.EvaluationLog.pin()`](mergeset.log.html.md#mergeset.log.EvaluationLog.pin) takes as `rewrites_oracle`.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)]

### mergeset.oracle_delta.run_overlaid(repo, base, heads, `*`, overlay_from, paths, validate, kinds, worktree_root=None, reuse_worktree=None)

Merge `heads` onto `base`, take `paths` from `overlay_from`, judge them.

`None` when the heads do not merge (nothing was run).

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]
