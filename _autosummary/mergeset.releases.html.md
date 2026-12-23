# mergeset.releases

Whether a merged change is released, judged by the packages it touched.

A repository can publish more than one package: a Python one at its root and an npm one
in a folder, or several npm packages. [`mergeset.depends.registry_release()`](mergeset.depends.html.md#mergeset.depends.registry_release) asks about
the Python package at the root only, so a change to the npm side read as released with the
next Python release. [`package_release()`](#mergeset.releases.package_release), the default `released=` of
[`mergeset.depends`](mergeset.depends.html.md#module-mergeset.depends), starts from the files the change touched instead:

1. each file belongs to the nearest folder above it that holds a *published* npm package
   (its `package.json` names a package npm knows and that points back to this
   repository; or it waits for its first release, which a `publishConfig` or a line that
   asks for a release, `(released)`, says) or a Python one; a package that is neither
   (an app npm does not know, a crate) is passed over when a published npm package holds
   it, and else judged as in 4. A private npm package counts for the published ones
   whose `package.json` depends on it, since they bundle it;
2. an npm package is judged by npm: the first version, published since the merge, that was
   built from a commit containing it. The commit is what the provenance attestation and
   `gitHead` name, else the version’s tag; when none can be read, the publication time
   decides;
3. a Python package in a folder of its own is judged by PyPI in the same way, when PyPI
   knows the name in its `pyproject.toml` and points back to this repository: a tag of
   the version that is the package’s, else its bump commit, else the upload time;
4. everything else is judged by `elsewhere` (`registry_release()`): the Python
   package at the root, or the repository’s tags.

The change is released when every package it touched is. Files outside any package (a
workspace’s lock file, its workflows) hold nothing back when the change touched a package;
a package is known by its manifest (`MANIFESTS`).

Not told apart yet: a Python subpackage PyPI does not know yet, or whose record there names
no repository or another one; a private npm package that a published one bundles without
naming it, or in a repository too large for GitHub to list whole; and an npm
package without a `publishConfig` whose record on npm names another repository, or none
and has no scope. Those are judged as the package that holds them. A repository that moved
is known by the names it had, unless another one has taken the name since.

Every source is a keyword argument with a default that reads GitHub, npm or PyPI, so the rules
are tested without them. What is read at a merged commit never changes and is remembered
for the life of the process: a wait that asks every few seconds reads it once.

### Module Attributes

| [`OTHER_MANIFESTS`](#mergeset.releases.OTHER_MANIFESTS)   | their repository's tags judge them.                                                                            |
|--------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------|
| [`MAX_LISTED_FILES`](#mergeset.releases.MAX_LISTED_FILES)  | GitHub lists no more files of one pull request than this.                                                      |
| [`FilesOf`](#mergeset.releases.FilesOf)           | `ref -> paths`, or `None` when there are too many to list (the change then counts as touching every package).  |
| [`ManifestsOf`](#mergeset.releases.ManifestsOf)       | `(repo, commit, files) -> paths`.                                                                              |
| [`ReadFileAt`](#mergeset.releases.ReadFileAt)        | `(repo, path, at)`.                                                                                            |
| [`NpmContains`](#mergeset.releases.NpmContains)       | `(ref, merge_commit, package, version) -> True | False | None`; `None` when nothing says which commit made it. |
| [`PythonContains`](#mergeset.releases.PythonContains)    | The same for a Python package in a folder of its own.                                                          |

### Functions

| [`gh_files`](#mergeset.releases.gh_files)(ref)                                    | The files of a merged pull request, a renamed one under both its names; `None` when GitHub does not list them all.                                                  |
|---------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`gh_manifests`](#mergeset.releases.gh_manifests)(repo, commit[, files])              | The `MANIFESTS` of `repo` at `commit`.                                                                                                                              |
| [`gh_npm_contains`](#mergeset.releases.gh_npm_contains)(ref, merge_commit, package, ...) | Whether `version` of `package` was built from a commit that contains the merge.                                                                                     |
| [`gh_python_contains`](#mergeset.releases.gh_python_contains)(ref, merge_commit, ...)       | Whether `version` of `package`, which is not at the root of its repository, was built from a commit that contains the merge; `None` when the repository cannot say. |
| [`gh_read_file_at`](#mergeset.releases.gh_read_file_at)(repo, path, at)                  | `path` of `repo` at the commit or tag `at`; `None` when it has none.                                                                                                |
| [`gh_tags_of`](#mergeset.releases.gh_tags_of)(repo, version)                        | The tags of `repo` whose name holds `version`.                                                                                                                      |
| [`gh_texts_at`](#mergeset.releases.gh_texts_at)(repo, path, tags)                    | The text of `path` at each of `tags`, `None` where it is not there.                                                                                                 |
| [`npm_built_from`](#mergeset.releases.npm_built_from)(name, version)                    | The commits npm says `version` was built from: the provenance attestation's, and `gitHead` (what the publisher's checkout was on).                                  |
| [`npm_name`](#mergeset.releases.npm_name)(package_json)                           | The name a `package.json` publishes under; `None` when it is private, has no name, or cannot be read.                                                               |
| [`npm_registry`](#mergeset.releases.npm_registry)(name)                               | npm's record of `name`: its versions with their publication times, and the repository it names.                                                                     |
| [`package_release`](#mergeset.releases.package_release)(ref, merge_commit, \*[, ...])    | The release of every package the change touched (see the module's docstring).                                                                                       |

### Classes

| [`NpmPackage`](#mergeset.releases.NpmPackage)(name, folder, registry)    | A package on npm.                                                                                                                                                                  |
|----------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`Package`](#mergeset.releases.Package)(name, folder, registry)       | A package a repository publishes: its name, its folder ('' at the root), and what its index says of it.                                                                            |
| [`PythonPackage`](#mergeset.releases.PythonPackage)(name, folder, registry) | A package on PyPI, in a folder of its own: the one at the root is judged by [`registry_release()`](mergeset.depends.html.md#mergeset.depends.registry_release). |

### mergeset.releases.FilesOf

`ref -> paths`, or `None` when
there are too many to list (the change then counts as touching every package).

* **Type:**
  The files a merged change touched, new and old names

alias of `Callable`[[[`ChangeRef`](mergeset.depends.html.md#mergeset.depends.ChangeRef)], [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)] | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### mergeset.releases.MAX_LISTED_FILES *= 3000*

GitHub lists no more files of one pull request than this.

### mergeset.releases.ManifestsOf

`(repo, commit, files) -> paths`. Only
those in the folders above `files` are needed; all of them when `files` is `None`.

* **Type:**
  The paths of the `MANIFESTS` at a commit

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)] | [`None`](https://docs.python.org/3/builtins/constants.html#None)], [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.releases.NpmContains

`(ref, merge_commit, package,
version) -> True | False | None`; `None` when nothing says which commit made it.

* **Type:**
  Whether a version of an npm package contains the merge

alias of `Callable`[[[`ChangeRef`](mergeset.depends.html.md#mergeset.depends.ChangeRef), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`NpmPackage`](#mergeset.releases.NpmPackage), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`bool`](https://docs.python.org/3/builtins/functions.html#bool) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### *class* mergeset.releases.NpmPackage(name, folder, registry)

Bases: [`Package`](#mergeset.releases.Package)

A package on npm.

### mergeset.releases.OTHER_MANIFESTS *= ('Cargo.toml', 'go.mod', 'pom.xml', 'composer.json', 'mix.exs')*

their repository’s tags judge them.

* **Type:**
  Packages released neither on npm nor on PyPI

### *class* mergeset.releases.Package(name, folder, registry)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A package a repository publishes: its name, its folder (’’ at the root), and what
its index says of it.

### mergeset.releases.PythonContains

The same for a Python package in a folder of its own. An `Unreleased` is a
`False` that is less sure, with what to say of it.

alias of `Callable`[[[`ChangeRef`](mergeset.depends.html.md#mergeset.depends.ChangeRef), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`PythonPackage`](#mergeset.releases.PythonPackage), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`bool`](https://docs.python.org/3/builtins/functions.html#bool) | [`None`](https://docs.python.org/3/builtins/constants.html#None) | [`Unreleased`](mergeset.depends.html.md#mergeset.depends.Unreleased)]

### *class* mergeset.releases.PythonPackage(name, folder, registry)

Bases: [`Package`](#mergeset.releases.Package)

A package on PyPI, in a folder of its own: the one at the root is judged by
[`registry_release()`](mergeset.depends.html.md#mergeset.depends.registry_release).

### mergeset.releases.ReadFileAt

`(repo, path, at)`.

* **Type:**
  The text of a file at a commit or tag, `None` when absent

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### mergeset.releases.gh_files(ref)

The files of a merged pull request, a renamed one under both its names; `None`
when GitHub does not list them all.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]]

### mergeset.releases.gh_manifests(repo, commit, files=None)

The `MANIFESTS` of `repo` at `commit`. For a repository too large for
GitHub to list whole, those in the folders above `files`, a call for each folder.

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.releases.gh_npm_contains(ref, merge_commit, package, version)

Whether `version` of `package` was built from a commit that contains the merge.

The commits npm recorded ([`npm_built_from()`](#mergeset.releases.npm_built_from)) decide when the repository has them;
all must contain the merge, since a workflow can attest the branch it ran for and
build another commit. Failing those, a tag of the version. A tag that does not name
the package (`v1.2.0`) may be another package’s: it counts when the package’s own
`package.json` there says `version`, or says none or a placeholder (`0.0.0`: the
version is set when publishing) and the tag does not contain the merge.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]

### mergeset.releases.gh_python_contains(ref, merge_commit, package, version)

Whether `version` of `package`, which is not at the root of its repository, was
built from a commit that contains the merge; `None` when the repository cannot say.

1. A tag of that version, however it is written (`name==1.2.0`, `py-1.2.0`,
   `v1.2.0`…), at which the package’s own `pyproject.toml` says `version`: the
   same tag may be another package’s. One that has the package’s name is believed also
   when the file says none, since the version is then set when building.
2. The oldest of the latest commits to that file whose subject is a bump to
   `version` (`_is_bump_of()`).
3. A tag that is probably the package’s, but that the file does not confirm, rules the
   release out when it does not contain the merge. It never rules one in. When the file
   says no version, a tag of any name may be the package’s (`apache-arrow-26.0.1`
   for `pyarrow`): they rule the release out when none contains the merge.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]

### mergeset.releases.gh_read_file_at(repo, path, at)

`path` of `repo` at the commit or tag `at`; `None` when it has none. Read
once at a commit; each time at a tag, which may not be there yet.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.releases.gh_tags_of(repo, version)

The tags of `repo` whose name holds `version`.

* **Return type:**
  [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.releases.gh_texts_at(repo, path, tags)

The text of `path` at each of `tags`, `None` where it is not there.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.releases.npm_built_from(name, version)

The commits npm says `version` was built from: the provenance attestation’s, and
`gitHead` (what the publisher’s checkout was on). A version npm lists but does not
serve yet raises `CapabilityError`: not knowing is not the same as no evidence.

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.releases.npm_name(package_json)

The name a `package.json` publishes under; `None` when it is private, has no
name, or cannot be read.

```pycon
>>> npm_name('{"name": "@o/lib", "version": "1.0.0"}')
'@o/lib'
>>> npm_name('{"name": "site", "private": true}'), npm_name('{'), npm_name('[]')
(None, None, None)
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.releases.npm_registry(name)

npm’s record of `name`: its versions with their publication times, and the
repository it names. `None` when npm has no such package. Pre-releases are left out,
unless there is nothing else: npm then installs the latest of them.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Registry`](mergeset.depends.html.md#mergeset.depends.Registry)]

### mergeset.releases.package_release(ref, merge_commit, \*, files_of=<functools._lru_cache_wrapper object>, manifests_of=<functools._lru_cache_wrapper object>, read_file_at=<function gh_read_file_at>, npm_registry_of=<function npm_registry>, npm_contains=<function gh_npm_contains>, pypi_registry_of=<function pypi_registry>, python_contains=<function \_python_contains>, commit_time=<functools._lru_cache_wrapper object>, current_name=<function gh_current_name>, elsewhere=<function registry_release>, now=<function <lambda>>)

The release of every package the change touched (see the module’s docstring).

Returns the release (`'@scope/lib@1.2.0'`; several are joined by commas), an
[`Unreleased`](mergeset.depends.html.md#mergeset.depends.Unreleased) naming the packages still to be released, or
`None` when nothing the change touched is ever released.

`elsewhere` answers for what is neither an npm package nor a Python one in a folder
of its own. A repository with no manifest of either kind is asked nothing else. It has
seams of its own: the ones given here do not reach it.

```pycon
>>> day = lambda n: datetime(2026, 1, n, tzinfo=timezone.utc)
>>> texts = {'js/package.json': '{"name": "lib-js"}', 'pyproject.toml': ''}
>>> npm = Registry((('1.0.0', day(1)), ('1.1.0', day(9))), ('https://github.com/o/lib',))
>>> ask = lambda files: package_release(
...     ChangeRef('o/lib', 1), 'sha',
...     files_of=lambda ref: files, manifests_of=lambda repo, at, files: list(texts),
...     read_file_at=lambda repo, path, at: texts.get(path),
...     npm_registry_of=lambda name: npm, npm_contains=lambda *a: None,
...     commit_time=lambda repo, sha: day(5), elsewhere=lambda ref, sha: False,
...     now=lambda: day(10))
>>> ask(['js/src/index.ts'])
'lib-js@1.1.0'
>>> ask(['js/src/index.ts', 'lib/core.py']).what
'the rest of the repository'
```

* **Return type:**
  [`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`None`](https://docs.python.org/3/builtins/constants.html#None), [`Unreleased`](mergeset.depends.html.md#mergeset.depends.Unreleased)]
