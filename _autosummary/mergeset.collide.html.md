# mergeset.collide

Collisions: which other changes one change will run into, and on which files.

The question a change asks when it opens, before anyone has merged anything: \*of
the other changes in flight on this repository, which will I collide with?\* Two
answers are told apart, because one is a fact and the other a warning:

- **conflict** (certain): merging both onto the base is a textual conflict.
  `git merge-tree --write-tree` says so, and names the files.
- **overlap** (may interact): both change the same files and yet merge cleanly.
  Nothing textual stops them; whether the result still works is for a test to
  say (the semantic conflicts the README warns about).

Every merge is chained through the base ([`mergeset.gitops.merge_sequence()`](mergeset.gitops.html.md#mergeset.gitops.merge_sequence),
ADR 0013), never `git merge-tree A B`, so a stale change does not manufacture
conflicts out of the base’s own history. No worktree and no checkout: a pair costs
two `merge-tree` calls of a few milliseconds.

The cases a pairwise answer cannot honestly give are said, not guessed:

- the change does not merge onto its base by itself (`base_conflict`): every
  pairwise conflict would be its own, so only overlaps are reported;
- the other change does not merge onto the base by itself: its collision with this
  one is reported as an overlap with a note, never as a conflict it may not cause;
- the two are stacked (one contains the other): they share files by construction,
  so the pair is skipped, with the reason;
- the other change targets a different base: skipped, with the reason;
- the other change’s commits cannot be read: skipped, with the reason, and the
  rest of the answer stands.

Three callers share this oracle: a warning when a change opens (crowsnest#305),
an overlap check before work is dispatched, from the files a session declares it
will touch ([`declared_overlaps()`](#mergeset.collide.declared_overlaps), crowsnest#306), and a standing lander that
orders its queue (crowsnest#304).

```pycon
>>> Collision('pr7', CONFLICT, ('a.py',), ('a.py', 'b.py')).to_jdict()['kind']
'conflict'
```

### Module Attributes

| [`CONFLICT`](#mergeset.collide.CONFLICT)      | certain.                                                                                                               |
|----------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------|
| [`OVERLAP`](#mergeset.collide.OVERLAP)       | they may interact.                                                                                                     |
| [`STACKED`](#mergeset.collide.STACKED)       | Why a pair was not compared (the values of `CollisionReport.skipped`).                                                 |
| [`FilesOf`](#mergeset.collide.FilesOf)       | `(repo, base, head) -> [path]`.                                                                                        |
| [`FETCH_TIMEOUT`](#mergeset.collide.FETCH_TIMEOUT) | Seconds a `git fetch` may take before [`pr_collisions()`](#mergeset.collide.pr_collisions) gives up on it. |

### Functions

| [`collisions`](#mergeset.collide.collisions)(repo, change, others, \*[, base, ...])   | Which of `others` `change` collides with, and on which files.                                                         |
|------------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------|
| [`declared_overlaps`](#mergeset.collide.declared_overlaps)(repo, files, others, \*[, ...])   | The changes in flight that touch any of `files`: work not yet written.                                                |
| [`describe`](#mergeset.collide.describe)(report, \*[, max_files])                   | The report as a few plain lines, for a person or a session to read.                                                   |
| [`open_changes`](#mergeset.collide.open_changes)(repo_spec, \*[, repo, fetch, ...])     | The open PRs of `repo_spec` as changes whose commits are in `repo`.                                                   |
| [`pr_collisions`](#mergeset.collide.pr_collisions)(repo_spec, number, \*[, repo, ...])   | [`collisions()`](#mergeset.collide.collisions) for one open PR of `repo_spec` against the others open. |
| [`pr_number`](#mergeset.collide.pr_number)(spec)                                     | The PR number in `spec`: `12`, `'#12'`, or a PR url.                                                                  |
| [`report_json`](#mergeset.collide.report_json)(report)                                 | The report as a JSON string.                                                                                          |

### Classes

| [`Collision`](#mergeset.collide.Collision)(other, kind, files[, shared, ...])   | One other change this change will run into.                                              |
|-------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------|
| [`CollisionReport`](#mergeset.collide.CollisionReport)(change, base, files[, ...])    | What [`collisions()`](#mergeset.collide.collisions) found for one change. |

### mergeset.collide.CONFLICT *= 'conflict'*

certain.

* **Type:**
  Merging both onto the base is a textual conflict

### *class* mergeset.collide.Collision(other, kind, files, shared=(), note='', meta=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One other change this change will run into.

`files` is what to look at: the conflicted paths for a `conflict` (git’s
own list), the shared paths for an `overlap`. `shared` is every path both
change, whichever the kind. `note` says when a verdict is weaker than its
kind suggests. `meta` is the other change’s source metadata (a PR’s number,
url, author and head ref).

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *class* mergeset.collide.CollisionReport(change, base, files, collisions=(), base_conflict=None, skipped=dict(), meta=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What [`collisions()`](#mergeset.collide.collisions) found for one change.

`base_conflict` is `None` when the change merges onto its base by itself,
else the files it conflicts on (it needs an update before any pairwise
conflict can be told). `skipped` maps the other changes that were not
compared to the reason.

#### *property* conflicts *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Collision](#mergeset.collide.Collision), ...]*

The certain ones.

#### *property* overlaps *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Collision](#mergeset.collide.Collision), ...]*

The ones that may interact.

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### mergeset.collide.FETCH_TIMEOUT *= 60.0*

Seconds a `git fetch` may take before [`pr_collisions()`](#mergeset.collide.pr_collisions) gives up on it.

### mergeset.collide.FilesOf

`(repo, base, head) -> [path]`.

* **Type:**
  What a change’s files are read with

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.collide.OVERLAP *= 'overlap'*

they may interact.

* **Type:**
  Both change the same files and merge cleanly

### mergeset.collide.STACKED *= 'stacked: one contains the other'*

Why a pair was not compared (the values of `CollisionReport.skipped`).

### mergeset.collide.collisions(repo, change, others, \*, base=None, files_of=<function changed_files>, deadline=None)

Which of `others` `change` collides with, and on which files.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The clone holding every change’s commits and the base.
  * **change** ([`Change`](mergeset.base.html.md#mergeset.base.Change)) – The change asking (a PR that just opened, a branch just pushed).
  * **others** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Change`](mergeset.base.html.md#mergeset.base.Change)]) – The other changes in flight; `change` itself is ignored if listed.
  * **base** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The base to merge onto, for every change. Default: `change.base`,
    and another change is compared only if its own base is the same commit.
  * **files_of** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – How a change’s files are read, `(repo, base, head) -> paths`.
    Default: `git diff --name-only base...head`.
  * **deadline** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – A `time.monotonic()` value; the others not compared by then are
    skipped as `OUT_OF_TIME`, so a caller with a budget gets a partial
    answer rather than none.
* **Return type:**
  [`CollisionReport`](#mergeset.collide.CollisionReport)

Raises [`CapabilityError`](mergeset.base.html.md#mergeset.base.CapabilityError) when the base or `change` itself
cannot be read; an *other* change that cannot be read is skipped as
`UNREADABLE`. Conflicts come first, then overlaps, each in the order
`others` gave them.

### mergeset.collide.declared_overlaps(repo, files, others, \*, base=None, files_of=<function changed_files>)

The changes in flight that touch any of `files`: work not yet written.

For a change that has no commits yet (a task about to be dispatched, from the
files it declares it will touch), only overlap can be known. Each other change
is read against `base` (default: its own base).

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Collision`](#mergeset.collide.Collision), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.collide.describe(report, `*`, max_files=5)

The report as a few plain lines, for a person or a session to read.

```pycon
>>> describe(CollisionReport('pr1', 'abc', ('a.py',)))
'pr1 collides with no other open change.'
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.collide.open_changes(repo_spec, `*`, repo='.', fetch=True, pull_requests=None, remote='origin', limit=200, timeout=None)

The open PRs of `repo_spec` as changes whose commits are in `repo`.

* **Parameters:**
  * **repo_spec** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – GitHub `owner/name`.
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – A local clone of `repo_spec`.
  * **fetch** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Bring the base branches and any missing PR heads into `repo` first.
    The heads are fetched by sha from `refs/pull/N/head` and no local ref
    is written for them; a base updates its remote-tracking branch, as any
    `git fetch` does. Never prompts.
  * **pull_requests** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]]) – The open PRs as `gh pr list --json` records (with
    `headRefOid`). Default: read with `gh`.
  * **remote** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The remote of `repo` that is `repo_spec` (not a fork of it).
  * **limit** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – At most this many open PRs are read.
  * **timeout** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Seconds `gh` may take.
* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Change`](mergeset.base.html.md#mergeset.base.Change)]

Each change’s head is the PR’s `headRefOid`, its base `<remote>/<baseRefName>`.
Drafts are included: a draft is work in flight.

### mergeset.collide.pr_collisions(repo_spec, number, \*, repo='.', head=None, fetch=True, pull_requests=None, remote='origin', files_of=<function changed_files>, limit=200, budget=None)

[`collisions()`](#mergeset.collide.collisions) for one open PR of `repo_spec` against the others open.

`head` is the asking PR’s commit when the caller knows it better than the forge
does (a push GitHub has not caught up with yet): default, its `headRefOid`.
`budget` is the seconds the whole call may take, `gh` and fetches included;
what it leaves no time for is skipped as `OUT_OF_TIME`. The other
arguments are [`open_changes()`](#mergeset.collide.open_changes)’s.

* **Return type:**
  [`CollisionReport`](#mergeset.collide.CollisionReport)

### mergeset.collide.pr_number(spec)

The PR number in `spec`: `12`, `'#12'`, or a PR url.

```pycon
>>> pr_number('https://github.com/o/r/pull/12'), pr_number('#7'), pr_number(3)
(12, 7, 3)
```

* **Return type:**
  [`int`](https://docs.python.org/3/builtins/functions.html#int)

### mergeset.collide.report_json(report)

The report as a JSON string. A byte that is not UTF-8 in a file name is a lone
surrogate there (`\udce9`), from which Python makes the same name again.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)
