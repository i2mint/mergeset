# mergeset.gitops

Git primitives: the cheap pre-oracles and the isolated merge.

Two very different costs live here, and keeping them apart is the point:

- **Cheap** (milliseconds, no working tree): `git merge-tree --write-tree`
  answers “do these two changes conflict textually?” and `git diff --name-only`
  answers “which files does this change touch?”. Everything these two can decide
  must never reach the expensive oracle.
- **Expensive** (seconds to minutes): actually materializing a merged tree in a
  throwaway worktree so a test suite can run on it.

### Module Attributes

| [`MIN_GIT_VERSION`](#mergeset.gitops.MIN_GIT_VERSION)   | `git merge-tree --write-tree` needs this; it is also when `--merge-base` landed.   |
|--------------------------------------------------------------------|------------------------------------------------------------------------------------|
| [`OWN_GROUP`](#mergeset.gitops.OWN_GROUP)         | How a process is started that a Ctrl-C in the terminal must not reach.             |
| [`TEMP_ROOT_PREFIX`](#mergeset.gitops.TEMP_ROOT_PREFIX)  | Prefix of the temporary folder made to hold one worktree.                          |

### Functions

| [`add_worktree`](#mergeset.gitops.add_worktree)(repo, path, commit, \*[, check])     | A detached worktree of `commit` at `path`; [`git()`](#mergeset.gitops.git)'s result.                                                                                                     |
|----------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`branch_names`](#mergeset.gitops.branch_names)(repo, ref)                           | The name of the branch that `ref` names, its own or a remote's (`origin/main` names `main`), and `ref` as given.                                                                                                |
| [`changed_files`](#mergeset.gitops.changed_files)(repo, base, head)                   | Files a change touches, as `git diff --name-only base...head`.                                                                                                                                                  |
| [`changed_paths_status`](#mergeset.gitops.changed_paths_status)(repo, base, head)            | `(status, path)` for each file a change touches: `A`, `M` or `D`.                                                                                                                                               |
| [`check_git_capability`](#mergeset.gitops.check_git_capability)()                            | Raise a fixable error if git is missing or too old for `merge-tree`.                                                                                                                                            |
| [`create_integration_branch`](#mergeset.gitops.create_integration_branch)(repo, name, base, ...)  | Create a local branch holding `base` + all heads, for manual testing.                                                                                                                                           |
| [`git`](#mergeset.gitops.git)(repo, \*args[, check, timeout, input, apart]) | Run `git -C repo *args`, reading `input`, and capture its output.                                                                                                                                               |
| [`git_names`](#mergeset.gitops.git_names)(repo, \*args)                           | What `git -C repo *args -z` lists, each entry as it is; empty when it fails.                                                                                                                                    |
| [`git_version`](#mergeset.gitops.git_version)()                                     | The installed git version as a tuple, e.g. `(2, 50, 1)`.                                                                                                                                                        |
| [`is_ancestor`](#mergeset.gitops.is_ancestor)(repo, ancestor, descendant)           | True iff `ancestor` is reachable from `descendant` (or equal to it).                                                                                                                                            |
| [`merge_base`](#mergeset.gitops.merge_base)(repo, a, b)                            | Best common ancestor of `a` and `b`.                                                                                                                                                                            |
| [`merge_sequence`](#mergeset.gitops.merge_sequence)(repo, base, heads)                 | Merge every head onto `base`, one at a time, without any worktree.                                                                                                                                              |
| [`merged_worktree`](#mergeset.gitops.merged_worktree)(repo, base, heads, \*[, ...])     | Materialize `base` plus every head in a worktree, ready for validation.                                                                                                                                         |
| [`pairwise_textual_conflicts`](#mergeset.gitops.pairwise_textual_conflicts)(repo, base, heads)     | Yield `(id_a, id_b, files)` for every pair that conflicts textually.                                                                                                                                            |
| [`persistent_worktree`](#mergeset.gitops.persistent_worktree)(repo, base, path)             | Create (once) a worktree meant to be reused across many evaluations.                                                                                                                                            |
| [`printable`](#mergeset.gitops.printable)(text)                                   | `text` as any UTF-8 file or terminal takes it: a byte that was not UTF-8 in a file name (see [`git()`](#mergeset.gitops.git)) is written `\xe9`, any other half of a character `\ud83d`. |
| [`remove_if_empty`](#mergeset.gitops.remove_if_empty)(folder)                           | Remove `folder` if nothing is in it; leave it alone otherwise.                                                                                                                                                  |
| [`remove_worktree`](#mergeset.gitops.remove_worktree)(repo, path)                       | Remove the worktree at `path`, and what git keeps about it.                                                                                                                                                     |
| [`resolve`](#mergeset.gitops.resolve)(repo, rev)                                | Full sha of `rev`.                                                                                                                                                                                              |
| [`shown_name`](#mergeset.gitops.shown_name)(name)                                  | A file name for a person to read, on one line: [`printable()`](#mergeset.gitops.printable), and what a terminal or a page would obey rather than show (a newline, an escape) is escaped.       |
| [`singleton_textual_conflicts`](#mergeset.gitops.singleton_textual_conflicts)(repo, base, heads)    | Yield `(id, files)` for every change that will not even merge onto base.                                                                                                                                        |
| [`textual_conflict`](#mergeset.gitops.textual_conflict)(repo, base, head_a, head_b)      | Conflicting files if merging both heads onto `base` clashes textually.                                                                                                                                          |

### Classes

| [`GitResult`](#mergeset.gitops.GitResult)(returncode, stdout, stderr)   | Raw result of one git invocation.                                      |
|------------------------------------------------------------------------------------------|------------------------------------------------------------------------|
| [`SequenceMerge`](#mergeset.gitops.SequenceMerge)(ok[, commit, ...])        | Result of merging changes onto a base entirely in the object database. |

### *class* mergeset.gitops.GitResult(returncode, stdout, stderr)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Raw result of one git invocation.

#### *property* ok *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff git exited 0.

### mergeset.gitops.MIN_GIT_VERSION *= (2, 38)*

`git merge-tree --write-tree` needs this; it is also when `--merge-base` landed.

### mergeset.gitops.OWN_GROUP *= {'start_new_session': True}*

How a process is started that a Ctrl-C in the terminal must not reach.

### *class* mergeset.gitops.SequenceMerge(ok, commit=None, conflicting_files=(), order=(), detail='')

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Result of merging changes onto a base entirely in the object database.

#### commit *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Commit holding base + every merged head, when the whole sequence was clean.

#### order *: [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= ()*

The changes merged so far; the last one is the one that conflicted.

### mergeset.gitops.TEMP_ROOT_PREFIX *= 'mergeset-'*

Prefix of the temporary folder made to hold one worktree.

### mergeset.gitops.add_worktree(repo, path, commit, `*`, check=False)

A detached worktree of `commit` at `path`; [`git()`](#mergeset.gitops.git)’s result.

### mergeset.gitops.branch_names(repo, ref)

The name of the branch that `ref` names, its own or a remote’s (`origin/main`
names `main`), and `ref` as given. `HEAD`, `@{u}` and a sha name no branch,
even when one is there.

```pycon
>>> sorted(branch_names('.', 'no-such-ref'))
['no-such-ref']
```

* **Return type:**
  [`FrozenSet`](https://docs.python.org/3/library/typing.html#typing.FrozenSet)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.gitops.changed_files(repo, base, head)

Files a change touches, as `git diff --name-only base...head`.

The three-dot form is deliberate: it compares against the merge base, so a
change is measured by what *it* did, not by what happened on base meanwhile.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.gitops.changed_paths_status(repo, base, head)

`(status, path)` for each file a change touches: `A`, `M` or `D`.

Three-dot, like [`changed_files()`](#mergeset.gitops.changed_files), and without rename detection: a
renamed file is the old path removed and the new one added, which is what
it is to a test runner (the old test id is gone).

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.gitops.check_git_capability()

Raise a fixable error if git is missing or too old for `merge-tree`.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.gitops.create_integration_branch(repo, name, base, heads, `*`, force=False)

Create a local branch holding `base` + all heads, for manual testing.

Only ever creates *new* local branches. Never touches an existing branch
unless `force` is passed explicitly, and never pushes anything.

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]
* **Returns:**
  `(created, message)`.

### mergeset.gitops.git(repo, \*args, check=False, timeout=None, input=None, apart=False)

Run `git -C repo *args`, reading `input`, and capture its output.

The output is git’s own, line endings included. A file name can hold bytes that are not
UTF-8: they come back as lone surrogates, and are the same bytes again in a path or an
argument ([`shown_name()`](#mergeset.gitops.shown_name) or [`printable()`](#mergeset.gitops.printable) before writing one).
A Ctrl-C in the terminal reaches git too, unless it runs `apart`.

```pycon
>>> git('.', 'rev-parse', '--git-dir').ok in (True, False)
True
```

* **Return type:**
  [`GitResult`](#mergeset.gitops.GitResult)

### mergeset.gitops.git_names(repo, \*args)

What `git -C repo *args -z` lists, each entry as it is; empty when it fails.

Without `-z`, git quotes a name that holds a quote or a letter outside ASCII, and
the quoted form names no file; and a name can hold a space, or even a newline. `-z` goes before a `--`.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.gitops.git_version()

The installed git version as a tuple, e.g. `(2, 50, 1)`.

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`int`](https://docs.python.org/3/builtins/functions.html#int), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.gitops.is_ancestor(repo, ancestor, descendant)

True iff `ancestor` is reachable from `descendant` (or equal to it).

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### mergeset.gitops.merge_base(repo, a, b)

Best common ancestor of `a` and `b`.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.gitops.merge_sequence(repo, base, heads)

Merge every head onto `base`, one at a time, without any worktree.

The mechanic, which is the cheap heart of the whole tool:

```default
acc = base
for each head:
    tree = git merge-tree --write-tree acc head   # conflict -> non-zero
    acc  = git commit-tree tree -p acc -p head
```

`n` `merge-tree` calls of a few milliseconds each, no checkout, no
working tree, and — when it comes out clean — a real commit that a worktree
can be checked out from only if we actually intend to run tests on it.

Every merge is measured against the accumulated result rather than pairwise,
which is what keeps a stale branch from manufacturing false conflicts.

* **Return type:**
  [`SequenceMerge`](#mergeset.gitops.SequenceMerge)

### mergeset.gitops.merged_worktree(repo, base, heads, `*`, root=None, keep=False, reuse=None)

Materialize `base` plus every head in a worktree, ready for validation.

The merge itself happens in the object database ([`merge_sequence()`](#mergeset.gitops.merge_sequence)), so
a conflicted set costs milliseconds and never touches the filesystem at all.
Only a *clean* set gets checked out — which is the only case where anything
wanted to run tests anyway.

Yields `(worktree_path, outcome)`. On a conflict the path is `None` and
the outcome names the change that failed (`outcome.order[-1]`) and the
conflicting files — that attribution is what lets the solver shrink straight
to the suspects instead of halving blindly.

* **Parameters:**
  **reuse** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – An existing worktree to check the merge commit out into, instead
  of creating a fresh one. This is the seam that makes expensive
  per-tree setup (`npm install`, a virtualenv, a build cache)
  survive across evaluations; see
  [`mergeset.validation.staged_validation()`](mergeset.validation.html.md#mergeset.validation.staged_validation).
* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`MergeOutcome`](mergeset.base.html.md#mergeset.base.MergeOutcome)]]

### mergeset.gitops.pairwise_textual_conflicts(repo, base, heads)

Yield `(id_a, id_b, files)` for every pair that conflicts textually.

`heads` maps change id -> commit-ish. This is the pre-oracle that buys the
most: every pair it finds is a size-2 conflict known before any test runs.
Each pair is merged *onto base*, never against each other — see
[`textual_conflict()`](#mergeset.gitops.textual_conflict) for why that distinction is not cosmetic. Each change is put
on the base once, and all its pairs then cost one git process: starting processes is
most of the time here, above all on Windows. A head that is no commit raises before
the first pair.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]

### mergeset.gitops.persistent_worktree(repo, base, path)

Create (once) a worktree meant to be reused across many evaluations.

Reusing one tree is what makes an expensive setup step amortizable: install
dependencies once, then check out each candidate merge into the same
directory. Returns `path`.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.gitops.printable(text)

`text` as any UTF-8 file or terminal takes it: a byte that was not UTF-8 in a
file name (see [`git()`](#mergeset.gitops.git)) is written `\xe9`, any other half of a character
`\ud83d`.

```pycon
>>> print(printable(b'caf\xe9 or caf\xc3\xa9'.decode('utf-8', 'surrogateescape')))
caf\xe9 or café
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.gitops.remove_if_empty(folder)

Remove `folder` if nothing is in it; leave it alone otherwise.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.gitops.remove_worktree(repo, path)

Remove the worktree at `path`, and what git keeps about it.

To the end, also when Ctrl-C is pressed meanwhile: whoever presses it once to stop a
check often presses it again, and git stopped half-way leaves the folder.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.gitops.resolve(repo, rev)

Full sha of `rev`.

* **Raises:**
  [**CapabilityError**](mergeset.html.md#mergeset.CapabilityError) – if the revision cannot be resolved in `repo`.
* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.gitops.shown_name(name)

A file name for a person to read, on one line: [`printable()`](#mergeset.gitops.printable), and what a
terminal or a page would obey rather than show (a newline, an escape) is escaped.

```pycon
>>> print(shown_name('café.txt'), shown_name('a\n## b\x1b[2J.txt'))
café.txt a\n## b\x1b[2J.txt
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.gitops.singleton_textual_conflicts(repo, base, heads)

Yield `(id, files)` for every change that will not even merge onto base.

The cheapest check there is, and on real PR sets it fires more than you would
expect: a PR opened against a base branch that has since moved on is green on
GitHub and still unmergeable onto the base you actually care about.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]

### mergeset.gitops.textual_conflict(repo, base, head_a, head_b)

Conflicting files if merging both heads onto `base` clashes textually.

\*\*This chains through `base` on purpose.\*\* Plain `git merge-tree A B`
merges using `merge-base(A, B)`, which is *not* `base` whenever the two
branches were cut at different times — and then it reports base’s own
commits as conflicts. On a real 15-PR set that mistake produced 13
“conflicting” pairs where only 2 were real (measured by TEST on
a real trial). So we merge A onto base first, in the object database, and ask
whether B then conflicts with *that*.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]
* **Returns:**
  `None` when the merge is clean, otherwise the list of conflicted paths
  (possibly empty if git reported a conflict it could not attribute).
