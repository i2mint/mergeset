# mergeset.depends

Cross-repo dependencies: a change that needs changes in other repositories.

A change in one repository can need a change in another: a consumer calls a function
its library gains in a change of its own. Land the consumer first and its CI runs
against the old library and fails, or, worse, passes against a stale copy and breaks
after landing. Git cannot see this: the two changes live in different object
databases. So the change says it, the way Zuul’s `Depends-On` does [1]: one line
in its description per change it needs:

```default
Depends-On: https://github.com/owner/lib/pull/12
Depends-On: owner/lib#12
Depends-On: #12                       (this repository: landing is enough)
Depends-On: owner/lib#12 (landed)     (merged is enough: no release needed)
- **Depends-On:** owner/lib#12        (bold, or a list item, a task included)
```

A dependency is **ready** when it has landed and, where consumers install releases
rather than the default branch, when a release contains it. That second half is what
makes a cross-repo order more than “merge A before C”: a package consumer installs
`lib` from its registry, so C’s CI sees A only once A is *published*. Unless a line
says `(landed)` or `(released)`, [`check()`](#mergeset.depends.check) asks the `released` strategy, and
a repository that makes no releases needs only the merge. A dependency in the declaring
change’s own repository needs only the merge too ([`declared()`](#mergeset.depends.declared), given `repo`): the change is
built on that repository’s default branch, never on a release of itself.

Four facts are told apart, because each wants a different action:

- **waiting**: open, or landed and not yet released. Time fixes it; land later
  ([`wait_until_ready()`](#mergeset.depends.wait_until_ready)) or let a sweep come back.
- **blocked**: closed without landing, or waiting in turn for the change that declares it
  ([`check_change()`](#mergeset.depends.check_change) names the cycle). Time will not fix it; a person re-points or
  removes a line. A dependency held by a cycle of other changes is waiting, and its
  reason names that cycle.
- **unknown**: its state could not be read. Never taken as ready.
- **ready**: landed (and released where that is asked).

Nothing here merges anything. A lander (a person, a hook before a merge, a sweep)
asks [`check()`](#mergeset.depends.check) and refuses or waits; [`landing_order()`](#mergeset.depends.landing_order) orders a set of changes
across repositories so each lands after what it needs.

Lines inside fenced code blocks and quoted lines are not declarations: a description
that *explains* `Depends-On` does not depend on its example.

### References

1. Zuul project. Cross-project dependencies (`Depends-On`).
   [https://zuul-ci.org/docs/zuul/latest/gating.html#cross-project-dependencies](https://zuul-ci.org/docs/zuul/latest/gating.html#cross-project-dependencies)

```pycon
>>> declared('Fixes the reader.\nDepends-On: owner/lib#12', repo='owner/app')
(ChangeRef(repo='owner/lib', number=12, needs=None),)
```

### Module Attributes

| [`TRAILER`](#mergeset.depends.TRAILER)        | The trailer a description declares a dependency with (Zuul's word).                                                                                                                                                                                                         |
|-----------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`LANDED`](#mergeset.depends.LANDED)         | merged is enough, or a release must contain it.                                                                                                                                                                                                                             |
| [`READY`](#mergeset.depends.READY)          | The four states a dependency is reported in.                                                                                                                                                                                                                                |
| [`CALL_TIMEOUT`](#mergeset.depends.CALL_TIMEOUT)   | Seconds one `gh` call may take.                                                                                                                                                                                                                                             |
| [`FOLLOW`](#mergeset.depends.FOLLOW)         | each is a `gh` call, and the answer without them is already "not yet".                                                                                                                                                                                                      |
| [`POLL_SECONDS`](#mergeset.depends.POLL_SECONDS)   | Default seconds between two looks in [`wait_until_ready()`](#mergeset.depends.wait_until_ready).                                                                                                                                                                   |
| [`StateOf`](#mergeset.depends.StateOf)        | 'OPEN'|'MERGED'|'CLOSED', 'merge_commit': sha | None, 'title': str, 'body': str, 'base': branch, 'default_branch': branch, 'repo': 'owner/name'}\`\` (the last three optional; `repo` is the name the repository has now); raises `CapabilityError` when it cannot be read. |
| [`Released`](#mergeset.depends.Released)       | `(ref, merge_commit) -> str | bool | None`.                                                                                                                                                                                                                                 |
| [`STALE_TAG_DAYS`](#mergeset.depends.STALE_TAG_DAYS) | A newest tag older than the merge by more than this many days says the repository no longer tags its releases (it publishes without a tag), so a tag cannot tell.                                                                                                           |
| [`ReadFile`](#mergeset.depends.ReadFile)       | The text of a file at a repository's default branch, or `None` when it has none: `(repo, path) -> str | None`.                                                                                                                                                              |
| [`CommitTime`](#mergeset.depends.CommitTime)     | `(repo, sha) -> datetime`.                                                                                                                                                                                                                                                  |
| [`CurrentName`](#mergeset.depends.CurrentName)    | `repo -> str | None`.                                                                                                                                                                                                                                                       |
| [`RegistryOf`](#mergeset.depends.RegistryOf)     | What PyPI says of a package, or `None` when it has no such package: `name -> Registry`.                                                                                                                                                                                     |
| [`Contains`](#mergeset.depends.Contains)       | `(ref, merge_commit, version) -> True | False | None`; `None` when nothing in the repository can say.                                                                                                                                                                       |
| [`NO_NEXT_NUMBER`](#mergeset.depends.NO_NEXT_NUMBER) | `1.0.1 to 1.0.2`, `1.0.1 => 1.0.2`, `"1.0.1" to version "1.0.2"` release the second.                                                                                                                                                                                        |

### Functions

| [`check`](#mergeset.depends.check)(refs, \*[, change, repo, state_of, ...])    | Whether a change that declares `refs` may land now.                                                                                                                                                                                                          |
|----------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`check_change`](#mergeset.depends.check_change)(ref, \*[, body, state_of, ...])      | Read change `ref`'s description (or take `body`) and check what it declares: the one entry point a lander asks.                                                                                                                                              |
| [`declared`](#mergeset.depends.declared)(text, \*[, repo])                        | The changes a description declares it depends on, in order, without repeats.                                                                                                                                                                                 |
| [`default_released`](#mergeset.depends.default_released)(ref, merge_commit)               | The default `released`: [`mergeset.releases.package_release()`](mergeset.releases.html.md#mergeset.releases.package_release), which judges each package the change touched (imported when asked: it is built on this module).              |
| [`dependency_state`](#mergeset.depends.dependency_state)(ref, \*[, state_of, released])   | Where one dependency stands, under the name its repository has now.                                                                                                                                                                                          |
| [`describe`](#mergeset.depends.describe)(report)                                  | The report in a few lines, for a person or a model.                                                                                                                                                                                                          |
| [`first_release_since`](#mergeset.depends.first_release_since)(merged_at, uploads, contains) | The first version uploaded at or after `merged_at` that contains the merge; `False` when there is none, or an [`Unreleased`](#mergeset.depends.Unreleased) that says which one was passed over and how to go on if it does contain the merge. |
| [`gh_commit_time`](#mergeset.depends.gh_commit_time)(repo, sha)                         | When the commit was committed, from the GitHub API.                                                                                                                                                                                                          |
| [`gh_current_name`](#mergeset.depends.gh_current_name)(repo)                             | The name `repo` has now: GitHub answers for a repository under the names it had, until another one takes the name.                                                                                                                                           |
| [`gh_read_file`](#mergeset.depends.gh_read_file)(repo, path, \*[, at])                | `path` of `repo` at a commit or tag (default: its default branch), or `None` when there is none.                                                                                                                                                             |
| [`gh_release_contains`](#mergeset.depends.gh_release_contains)(ref, merge_commit, version)   | Whether release `version` contains the merge, from the repository's own marks of that release, strongest first.                                                                                                                                              |
| [`gh_state`](#mergeset.depends.gh_state)(ref)                                     | The default `state_of`: the pull request and its repository's default branch, in one GraphQL call.                                                                                                                                                           |
| [`if_never_released`](#mergeset.depends.if_never_released)(index, registry)                | What to add to the name of a package that may never be released on `index`, so that nobody waits for it for ever.                                                                                                                                            |
| [`is_home_of`](#mergeset.depends.is_home_of)(registry, repo, \*[, current_name])    | Whether the package's own links point at `repo` (a name PyPI gives to a stranger is not this repository's release), under the name it has or one it had: a release keeps the address of the day it was made.                                                 |
| [`landing_order`](#mergeset.depends.landing_order)(needs)                              | Every change in `needs` (and every change they need), each after what it needs.                                                                                                                                                                              |
| [`parse_ref`](#mergeset.depends.parse_ref)(text, \*[, repo])                       | One reference: a PR url, `owner/name#N`, or `#N` in `repo`.                                                                                                                                                                                                  |
| [`pypi_registry`](#mergeset.depends.pypi_registry)(name, \*[, timeout])                | PyPI's record of `name`: released versions with upload times (yanked files and pre-releases left out, which a plain `pip install` would not take) and the project's home links.                                                                              |
| [`registry_json`](#mergeset.depends.registry_json)(registry, url, \*[, timeout])       | The JSON object a package registry serves at `url`, `None` for a 404.                                                                                                                                                                                        |
| [`registry_release`](#mergeset.depends.registry_release)(ref, merge_commit, \*[, ...])    | The registry's first release of the root Python package that holds the merge.                                                                                                                                                                                |
| [`same_version`](#mergeset.depends.same_version)(one, other)                          | Whether two texts say the same numbers: zeros before a number, or at the end, and a `v` say nothing.                                                                                                                                                         |
| [`tag_release`](#mergeset.depends.tag_release)(ref, merge_commit)                    | The newest tag (by commit date) contains the merge: the fallback of [`registry_release()`](#mergeset.depends.registry_release).                                                                                                                     |
| [`version_spellings`](#mergeset.depends.version_spellings)(version)                        | How a repository may write a `version` of its index, as it is there first: PyPI drops the zeros that a date (a year and a month) is written with.                                                                                                            |
| [`wait_until_ready`](#mergeset.depends.wait_until_ready)(ask, \*, timeout[, ...])         | Ask again every `interval` seconds until ready, blocked, or `timeout`.                                                                                                                                                                                       |

### Classes

| [`ChangeRef`](#mergeset.depends.ChangeRef)(repo, number[, needs])            | A change in a repository on the forge, as a dependency names it.                |
|----------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------|
| [`DependencyState`](#mergeset.depends.DependencyState)(ref, status, reason[, ...]) | One declared dependency, and whether the change that declares it may land.      |
| [`DependsReport`](#mergeset.depends.DependsReport)(change[, dependencies, ...])  | Every declared dependency of one change, and whether it may land now.           |
| [`Registry`](#mergeset.depends.Registry)([uploads, homes])                  | What a package index says of one package.                                       |
| [`Unreleased`](#mergeset.depends.Unreleased)(what)                            | Falsy: landed, and `what` (the packages, for a person) is not yet in a release. |

### mergeset.depends.CALL_TIMEOUT *= 30.0*

Seconds one `gh` call may take.

### *class* mergeset.depends.ChangeRef(repo, number, needs=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A change in a repository on the forge, as a dependency names it.

`needs` is what the declaring line asked: [`LANDED`](#mergeset.depends.LANDED), `RELEASED`, or
`None` (let the `released` strategy decide). The repository is compared without
case, as the forge does.

```pycon
>>> str(ChangeRef('Owner/Lib', 12))
'owner/lib#12'
>>> ChangeRef('owner/lib', 12).url
'https://github.com/owner/lib/pull/12'
```

### mergeset.depends.CommitTime

`(repo, sha) -> datetime`.

* **Type:**
  When a commit was made

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], `datetime`]

### mergeset.depends.Contains

`(ref, merge_commit, version) ->
True | False | None`; `None` when nothing in the repository can say.

* **Type:**
  Whether the release `version` contains the merge

alias of `Callable`[[[`ChangeRef`](#mergeset.depends.ChangeRef), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`bool`](https://docs.python.org/3/builtins/functions.html#bool) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### mergeset.depends.CurrentName

`repo -> str | None`.

* **Type:**
  The name a repository has now, given one it has or had

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### *class* mergeset.depends.DependencyState(ref, status, reason, title='', merge_commit=None, release=None, also_named=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One declared dependency, and whether the change that declares it may land.

#### also_named *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[ChangeRef](#mergeset.depends.ChangeRef), ...]* *= ()*

`ref` as the lines that declare it name it, where that is an older name of its
repository.

### *class* mergeset.depends.DependsReport(change, dependencies=(), errors=(), ref=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Every declared dependency of one change, and whether it may land now.

#### errors *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]* *= ()*

the change must not land on them unread.

* **Type:**
  Declarations that could not be read

#### ref *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[ChangeRef](#mergeset.depends.ChangeRef)]* *= None*

The change asking, under the name its repository has now ([`check_change()`](#mergeset.depends.check_change)).

### mergeset.depends.FOLLOW *= 20*

each is
a `gh` call, and the answer without them is already “not yet”.

* **Type:**
  How many changes, besides a change’s own dependencies, are read to find a cycle

### mergeset.depends.LANDED *= 'landed'*

merged is enough, or a
release must contain it. Absent, the `released` strategy decides.

* **Type:**
  What a line may ask of a dependency, after the reference

### mergeset.depends.NO_NEXT_NUMBER *= '(?![\\\\"\\'\`]?\\\\s\*(?:[Tt][Oo]\\\\b|[-=]>|\\\\u2192)\\\\s\*(?:[Vv]ersion\\\\s+)?[\\\\"\\'\`]?[Vv]?\\\\d)'*

`1.0.1 to 1.0.2`, `1.0.1 =>
1.0.2`, `"1.0.1" to version "1.0.2"` release the second.

* **Type:**
  Not before another number that the subject goes on to

### mergeset.depends.POLL_SECONDS *= 30.0*

Default seconds between two looks in [`wait_until_ready()`](#mergeset.depends.wait_until_ready).

### mergeset.depends.READY *= 'ready'*

The four states a dependency is reported in.

### mergeset.depends.ReadFile

The text of a file at a repository’s default branch, or `None` when it has none:
`(repo, path) -> str | None`.

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### *class* mergeset.depends.Registry(uploads=(), homes=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What a package index says of one package.

#### homes *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]* *= ()*

its own,
from the project URLs, or empty when it names none.

* **Type:**
  The repository addresses the package names as its home (lower case)

#### uploads *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [datetime](https://docs.python.org/3/library/datetime.html#datetime.datetime)], ...]* *= ()*

`[(version, uploaded_at)]` for released (not yanked, not pre-release) versions.

### mergeset.depends.RegistryOf

What PyPI says of a package, or `None` when it has no such package:
`name -> Registry`.

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Registry`](#mergeset.depends.Registry) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### mergeset.depends.Released

`(ref, merge_commit) -> str | bool | None`.
A release name (a tag, a version, `name@version`, or several joined by commas) or
`True`: released. `False` or `''`: the repository
makes releases and none contains it yet. `None`: the repository makes no
releases, so landing is all a consumer can wait for. `ref` has the name its repository
has now, whatever the line that declares it says. An [`Unreleased`](#mergeset.depends.Unreleased) is a
`False` that says what is still to be released.

* **Type:**
  Whether a landed change is released

alias of `Callable`[[[`ChangeRef`](#mergeset.depends.ChangeRef), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`bool`](https://docs.python.org/3/builtins/functions.html#bool) | [`None`](https://docs.python.org/3/builtins/constants.html#None) | [`Unreleased`](#mergeset.depends.Unreleased)]

### mergeset.depends.STALE_TAG_DAYS *= 30*

A newest tag older than the merge by more than this many days says the repository
no longer tags its releases (it publishes without a tag), so a tag cannot tell.

### mergeset.depends.StateOf

‘OPEN’|’MERGED’|’CLOSED’,
‘merge_commit’: sha | None, ‘title’: str, ‘body’: str, ‘base’: branch,
‘default_branch’: branch, ‘repo’: ‘owner/name’}\`\` (the last three optional; `repo` is
the name the repository has now); raises `CapabilityError` when it cannot be read.

* **Type:**
  Where a change’s state comes from
* **Type:**
  ```
  ``
  ```

  ref -> {‘state’

alias of `Callable`[[[`ChangeRef`](#mergeset.depends.ChangeRef)], [`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)]

### mergeset.depends.TRAILER *= 'Depends-On'*

The trailer a description declares a dependency with (Zuul’s word).

### *class* mergeset.depends.Unreleased(what)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Falsy: landed, and `what` (the packages, for a person) is not yet in a release.

```pycon
>>> bool(Unreleased('lib-js'))
False
```

### mergeset.depends.check(refs, \*, change='', repo=None, state_of=<function gh_state>, released=<function default_released>, workers=8)

Whether a change that declares `refs` may land now. The dependencies are read
in parallel (`workers` at a time), and reported in the order given, each once and
under the name its repository has now. `repo` is the one the change is in, for a
dependency that is there too but was written with an older name (`_in_place()`).

```pycon
>>> states = {1: 'MERGED', 2: 'OPEN'}
>>> state_of = lambda r: {'state': states[r.number], 'merge_commit': 'c'}
>>> r = check([ChangeRef('a/b', 1), ChangeRef('a/b', 2)], change='me/app#5',
...           state_of=state_of, released=lambda ref, sha: None)
>>> r.ready, [str(d.ref) for d in r.waiting]
(False, ['a/b#2'])
```

* **Return type:**
  [`DependsReport`](#mergeset.depends.DependsReport)

### mergeset.depends.check_change(ref, \*, body=None, state_of=<function gh_state>, released=<function default_released>, follow=20)

Read change `ref`’s description (or take `body`) and check what it declares:
the one entry point a lander asks.

Reading the change itself raises (`CapabilityError`): its caller decides what an
unreadable change means. The report’s `ref` is the change under the name its
repository has now; with `body`, `state_of` is asked about it as well, unless
`body` declares nothing. A declaration that cannot be read is in the report’s
`errors`, and the report is not ready.

A dependency that is still open may wait for `ref` in turn. To see it, what the open
changes declare is read too, each once: those of the report, `ref`, and at most
`follow` others.

```pycon
>>> check_change(ChangeRef('o/app', 5), body='Depends-On: the library').errors
("cannot read 'the library' in a Depends-On line: write a pull request url, owner/name#N or #N, optionally followed by (landed) or (released), one or more per line separated by commas",)
```

* **Return type:**
  [`DependsReport`](#mergeset.depends.DependsReport)

### mergeset.depends.declared(text, `*`, repo=None)

The changes a description declares it depends on, in order, without repeats.

`repo` (`owner/name`) is the repository the description belongs to, for `#N`.
A reference that cannot be read raises `ValueError`: a declaration nobody can
check must not pass as no declaration. Lines in HTML comments, code blocks and
quotes are examples, not declarations. A line may be bold or a list item, and an
empty one may be followed by a list of what it names. Declared twice, a change keeps
its strongest ask.
A change in `repo` itself that asks nothing needs only to land
(`_in_place()`): the declaring change is built on that repository’s default
branch. Without `repo`, every dependency follows the release rule.

```pycon
>>> declared('''Body.
... Depends-On: a/b#1, https://github.com/c/d/pull/2
... depends-on: #3 and e/f#4.
... > Depends-On: q/q#9
... <!-- Depends-On: q/q#8 -->
... ````
... ```
... Depends-On: x/y#4
... ````
... Depends-On: a/b#1 (released)''', repo='me/app')
(ChangeRef(repo='a/b', number=1, needs='released'),
 ChangeRef(repo='c/d', number=2, needs=None),
 ChangeRef(repo='me/app', number=3, needs='landed'),
 ChangeRef(repo='e/f', number=4, needs=None))
>>> declared('Depends-On: a/b#1 (follows a/b#0)')
Traceback (most recent call last):
  ...
ValueError: cannot read '(follows a/b#0)' in a Depends-On line: write a pull request url, owner/name#N or #N, optionally followed by (landed) or (released), one or more per line separated by commas
>>> [str(r) for r in declared('''- [ ] **Depends-On:** a/b#1
... - Depends-On:
...   - c/d#2
...   - e/f#3
... ''')]
['a/b#1', 'c/d#2', 'e/f#3']
>>> declared(None)
()
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`ChangeRef`](#mergeset.depends.ChangeRef), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.depends.default_released(ref, merge_commit)

The default `released`: [`mergeset.releases.package_release()`](mergeset.releases.html.md#mergeset.releases.package_release), which judges
each package the change touched (imported when asked: it is built on this module).

* **Return type:**
  [`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`None`](https://docs.python.org/3/builtins/constants.html#None), [`Unreleased`](#mergeset.depends.Unreleased)]

### mergeset.depends.dependency_state(ref, \*, state_of=<function gh_state>, released=<function default_released>)

Where one dependency stands, under the name its repository has now. Never raises
for a dependency it cannot read: that is `UNKNOWN`, which is not ready.

```pycon
>>> merged = lambda ref: {'state': 'MERGED', 'merge_commit': 'abc', 'title': 't'}
>>> dependency_state(ChangeRef('a/b', 1), state_of=merged,
...                  released=lambda ref, sha: None).status
'ready'
>>> dependency_state(ChangeRef('a/b', 1), state_of=merged,
...                  released=lambda ref, sha: False).reason
'landed, not yet in a release'
```

* **Return type:**
  [`DependencyState`](#mergeset.depends.DependencyState)

### mergeset.depends.describe(report)

The report in a few lines, for a person or a model.

```pycon
>>> print(describe(DependsReport('me/app#5')))
me/app#5 declares no dependency (no Depends-On line): nothing to wait for.
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.depends.first_release_since(merged_at, uploads, contains)

The first version uploaded at or after `merged_at` that contains the merge;
`False` when there is none, or an [`Unreleased`](#mergeset.depends.Unreleased) that says which one was passed
over and how to go on if it does contain the merge.

A version nobody can place (`contains` answers `None`) is taken to contain it,
unless it continues an older line (`_continues_an_older_line()`), which is built
from a branch of its own. `contains` can also answer an [`Unreleased`](#mergeset.depends.Unreleased): no, as
far as it can tell, with what to say of it.

```pycon
>>> uploads = [('2.0', 2), ('1.8', 1), ('1.9', 5), ('2.1', 6)]
>>> first_release_since(3, uploads, {}.get)
'2.1'
>>> first_release_since(3, uploads, {'1.9': True}.get)
'1.9'
>>> first_release_since(3, uploads, {'2.1': False}.get).what
' (1.9 is out, but reads as a fix of an older line: if it holds the change, write (landed) after the reference)'
>>> first_release_since(3, uploads, {'1.9': False, '2.1': False}.get)
False
>>> first_release_since(3, uploads, {'1.9': False, '2.1': Unreleased(' (?)')}.get)
Unreleased(what=' (?)')
```

* **Return type:**
  [`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`Unreleased`](#mergeset.depends.Unreleased)]

### mergeset.depends.gh_commit_time(repo, sha)

When the commit was committed, from the GitHub API.

* **Return type:**
  [`datetime`](https://docs.python.org/3/library/datetime.html#datetime.datetime)

### mergeset.depends.gh_current_name(repo)

The name `repo` has now: GitHub answers for a repository under the names it had,
until another one takes the name. `None` when there is none by that name, or GitHub
shows it to nobody (HTTP 451, a takedown). Not remembered: it may change.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.depends.gh_read_file(repo, path, `*`, at=None)

`path` of `repo` at a commit or tag (default: its default branch), or `None`
when there is none.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.depends.gh_release_contains(ref, merge_commit, version)

Whether release `version` contains the merge, from the repository’s own marks of
that release, strongest first.

1. A tag named `X` or `vX`: it names the commit that was built (a bump commit that
   was replayed onto a branch that moved during the run sits above the merge without
   containing it, so the commit alone cannot be trusted).
2. Failing a tag, the oldest of the latest commits touching `pyproject.toml` whose
   subject is a bump to `X` (`Updated version to X`, `Bump version to X`).

`None` when neither exists: the repository cannot say.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]

### mergeset.depends.gh_state(ref)

The default `state_of`: the pull request and its repository’s default branch,
in one GraphQL call.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### mergeset.depends.if_never_released(index, registry)

What to add to the name of a package that may never be released on `index`, so
that nobody waits for it for ever.

```pycon
>>> from datetime import datetime
>>> if_never_released("PyPI", Registry((("1.0", datetime(2024, 5, 1)),)))
' (last on PyPI on 2024-05-01: if it is not released there, write (landed) after the reference)'
>>> if_never_released("npm", Registry())
' (not on npm yet: if it is not released there, write (landed) after the reference)'
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.depends.is_home_of(registry, repo, \*, current_name=<function gh_current_name>)

Whether the package’s own links point at `repo` (a name PyPI gives to a stranger
is not this repository’s release), under the name it has or one it had: a release
keeps the address of the day it was made. A package that names no home at all is taken.
When a link cannot be read and no other one is `repo`, that is an error, not a “no”.

```pycon
>>> moved = {'old/lib': 'new/lib', 'new/lib': 'new/lib'}.get
>>> record = Registry(homes=('https://github.com/old/lib/issues',))
>>> is_home_of(record, 'new/lib', current_name=moved)
True
>>> is_home_of(record, 'new/other', current_name=moved)
False
```

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### mergeset.depends.landing_order(needs)

Every change in `needs` (and every change they need), each after what it needs.

`needs` maps a change to the changes it declares. They are told apart by their
names, so take both from the reports of [`check_change()`](#mergeset.depends.check_change) (`ref`, and that of each
dependency), which have the name of now for a repository that moved. A cycle cannot be
landed in any order; it raises a `MergesetError` naming it.

```pycon
>>> a, b, c = ChangeRef('o/a', 1), ChangeRef('o/b', 2), ChangeRef('o/c', 3)
>>> [str(r) for r in landing_order({c: [a, b], b: [a]})]
['o/a#1', 'o/b#2', 'o/c#3']
>>> landing_order({a: [b], b: [a]})
Traceback (most recent call last):
  ...
mergeset.base.MergesetError: these changes depend on each other in a cycle, so no order lands them: o/a#1 -> o/b#2 -> o/a#1
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`ChangeRef`](#mergeset.depends.ChangeRef), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.depends.parse_ref(text, `*`, repo=None)

One reference: a PR url, `owner/name#N`, or `#N` in `repo`.

```pycon
>>> parse_ref('https://github.com/a/b/pull/7')
ChangeRef(repo='a/b', number=7, needs=None)
>>> parse_ref('#7', repo='a/b')
ChangeRef(repo='a/b', number=7, needs=None)
>>> parse_ref('#7')
Traceback (most recent call last):
  ...
ValueError: '#7' names no repository; write owner/name#7
```

* **Return type:**
  [`ChangeRef`](#mergeset.depends.ChangeRef)

### mergeset.depends.pypi_registry(name, `*`, timeout=30.0)

PyPI’s record of `name`: released versions with upload times (yanked files and
pre-releases left out, which a plain `pip install` would not take) and the project’s
home links. `None` when PyPI has no such package; `CapabilityError` when it
cannot be read or answers in a shape this does not know.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Registry`](#mergeset.depends.Registry)]

### mergeset.depends.registry_json(registry, url, `*`, timeout=30.0)

The JSON object a package registry serves at `url`, `None` for a 404.
`CapabilityError`, naming `registry`, when it cannot be read.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

### mergeset.depends.registry_release(ref, merge_commit, \*, read_file=<function gh_read_file>, commit_time=<functools._lru_cache_wrapper object>, registry_of=<function pypi_registry>, contains=<function gh_release_contains>, current_name=<function gh_current_name>, fallback=None)

The registry’s first release of the root Python package that holds the merge.

For a repository that publishes a Python package (a `[project].name` in its default
branch’s `pyproject.toml`, that PyPI knows and whose project links point back to the
repository), the candidates are the released versions (no pre-releases, no yanked
files) uploaded at or after the merge commit’s time. Time only picks candidates: a
release built before the merge can be uploaded after it (queued publish runs, a hotfix
from another branch), so each one is confirmed by `contains` where the repository
says which commit made it (its bump commit, or a tag). Where it cannot say, the upload
time decides. The first confirmed version’s name is returned; `False` when none was
published since.

`fallback` (default [`tag_release()`](#mergeset.depends.tag_release)) decides for a repository that is not a
published Python package: no `pyproject.toml` or `[project]` name, a name PyPI does
not know or one that belongs to another project, or a package whose last upload is
more than [`STALE_TAG_DAYS`](#mergeset.depends.STALE_TAG_DAYS) older than the merge (perhaps it no longer publishes
there). When a package that PyPI ties to this repository is in that last case and the
repository has no tag either, its next release is not out yet: it waits, and says so.
A registry that cannot be read raises `CapabilityError` (the dependency is then
unknown, never ready).

Only the root package is asked: [`mergeset.releases.package_release()`](mergeset.releases.html.md#mergeset.releases.package_release) is built on
this one and tells apart a change to another package of the same repository.

* **Return type:**
  [`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`None`](https://docs.python.org/3/builtins/constants.html#None), [`Unreleased`](#mergeset.depends.Unreleased)]

### mergeset.depends.same_version(one, other)

Whether two texts say the same numbers: zeros before a number, or at the end, and
a `v` say nothing. What follows the numbers (`rc1`, `.post1`) is compared as text.

```pycon
>>> same_version('2026.01.1', '2026.1.1'), same_version('v1.2', '1.2.0')
(True, True)
>>> same_version('1.2', '1.2.1'), same_version('1.2.0rc1', '1.2.0')
(False, False)
```

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### mergeset.depends.tag_release(ref, merge_commit)

The newest tag (by commit date) contains the merge: the fallback of [`registry_release()`](#mergeset.depends.registry_release).

A repository with no tags makes no releases (`None`). Otherwise its newest tag
either contains the merge commit (its name is returned) or does not (`False`):
a release made after the merge contains it, one made before does not.

This reads a tag as a release, which a release workflow that tags what it
publishes makes true. Two cases it cannot tell, and says so rather than guess: a
newest tag much older than the merge ([`STALE_TAG_DAYS`](#mergeset.depends.STALE_TAG_DAYS)), from a repository
that publishes without tagging, raises `ValueError` (the dependency is then
unknown, never ready). A repository holding several packages, tagged per package
(`name@1.2.3`), reads any package’s later release as one; both need a
registry-aware `released=` that asks for the package’s version.

* **Return type:**
  [`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### mergeset.depends.version_spellings(version)

How a repository may write a `version` of its index, as it is there first: PyPI
drops the zeros that a date (a year and a month) is written with.

```pycon
>>> version_spellings('1.2.0')
('1.2.0',)
>>> version_spellings('2026.1.3')
('2026.1.3', '2026.01.3', '2026.1.03', '2026.01.03')
>>> version_spellings('2026.11.3'), version_spellings('24.4')
(('2026.11.3', '2026.11.03'), ('24.4', '24.04'))
>>> version_spellings('75.3.2'), version_spellings('26.0.1')
(('75.3.2',), ('26.0.1',))
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.depends.wait_until_ready(ask, \*, timeout, interval=30.0, sleep=<built-in function sleep>, clock=<built-in function monotonic>)

Ask again every `interval` seconds until ready, blocked, or `timeout`.

A blocked dependency ends the wait at once: no amount of time lands a change that
was closed, or waits for the change in turn. The last report is returned either way; read its `ready`.

```pycon
>>> answers = iter([False, False, True])
>>> ask = lambda: DependsReport('x', (DependencyState(
...     ChangeRef('a/b', 1), READY if next(answers) else WAITING, ''),))
>>> wait_until_ready(ask, timeout=60, interval=1, sleep=lambda s: None).ready
True
```

* **Return type:**
  [`DependsReport`](#mergeset.depends.DependsReport)
