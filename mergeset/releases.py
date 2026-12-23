"""Whether a merged change is released, judged by the packages it touched.

A repository can publish more than one package: a Python one at its root and an npm one
in a folder, or several npm packages. :func:`mergeset.depends.registry_release` asks about
the Python package at the root only, so a change to the npm side read as released with the
next Python release. :func:`package_release`, the default ``released=`` of
:mod:`mergeset.depends`, starts from the files the change touched instead:

1. each file belongs to the nearest folder above it that holds a *published* npm package
   (its ``package.json`` names a package npm knows and that points back to this
   repository; or it waits for its first release, which a ``publishConfig`` or a line that
   asks for a release, ``(released)``, says) or a Python one; a package that is neither
   (an app npm does not know, a crate) is passed over when a published npm package holds
   it, and else judged as in 4. A private npm package counts for the published ones
   whose ``package.json`` depends on it, since they bundle it;
2. an npm package is judged by npm: the first version, published since the merge, that was
   built from a commit containing it. The commit is what the provenance attestation and
   ``gitHead`` name, else the version's tag; when none can be read, the publication time
   decides;
3. a Python package in a folder of its own is judged by PyPI in the same way, when PyPI
   knows the name in its ``pyproject.toml`` and points back to this repository: a tag of
   the version that is the package's, else its bump commit, else the upload time;
4. everything else is judged by ``elsewhere`` (:func:`registry_release`): the Python
   package at the root, or the repository's tags.

The change is released when every package it touched is. Files outside any package (a
workspace's lock file, its workflows) hold nothing back when the change touched a package;
a package is known by its manifest (:data:`MANIFESTS`).

Not told apart yet: a Python subpackage PyPI does not know yet, or whose record there names
no repository or another one; a private npm package that a published one bundles without
naming it, or in a repository too large for GitHub to list whole; and an npm
package without a ``publishConfig`` whose record on npm names another repository, or none
and has no scope. Those are judged as the package that holds them. A repository that moved
is known by the names it had, unless another one has taken the name since.

Every source is a keyword argument with a default that reads GitHub, npm or PyPI, so the rules
are tested without them. What is read at a merged commit never changes and is remembered
for the life of the process: a wait that asks every few seconds reads it once.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from posixpath import basename, dirname, normpath
from typing import (
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)
from urllib.parse import quote

from mergeset import depends as _depends
from mergeset.base import CapabilityError
from mergeset.depends import (
    ChangeRef,
    RELEASED,
    STALE_TAG_DAYS,
    CommitTime,
    Registry,
    RegistryOf,
    Released,
    Unreleased,
    CurrentName,
    first_release_since,
    gh_commit_time,
    gh_current_name,
    if_never_released,
    is_home_of,
    pypi_registry,
    registry_release,
)

NPM_URL = "https://registry.npmjs.org/{name}"
NPM_MANIFEST = "package.json"
PYPROJECT = "pyproject.toml"
PYTHON_MANIFESTS = (PYPROJECT, "setup.py", "setup.cfg")

#: Packages released neither on npm nor on PyPI: their repository's tags judge them.
OTHER_MANIFESTS = ("Cargo.toml", "go.mod", "pom.xml", "composer.json", "mix.exs")
MANIFESTS = (NPM_MANIFEST, *PYTHON_MANIFESTS, *OTHER_MANIFESTS)

#: GitHub lists no more files of one pull request than this.
MAX_LISTED_FILES = 3000

#: The files a merged change touched, new and old names: ``ref -> paths``, or ``None`` when
#: there are too many to list (the change then counts as touching every package).
FilesOf = Callable[[ChangeRef], Optional[Sequence[str]]]

#: The paths of the :data:`MANIFESTS` at a commit: ``(repo, commit, files) -> paths``. Only
#: those in the folders above ``files`` are needed; all of them when ``files`` is ``None``.
ManifestsOf = Callable[[str, str, Optional[Sequence[str]]], Sequence[str]]

#: The text of a file at a commit or tag, ``None`` when absent: ``(repo, path, at)``.
ReadFileAt = Callable[[str, str, str], Optional[str]]


@dataclass(frozen=True)
class Package:
    """A package a repository publishes: its name, its folder ('' at the root), and what
    its index says of it."""

    name: str
    folder: str
    registry: Registry

    index = "npm"
    manifest_name = NPM_MANIFEST

    @property
    def manifest(self) -> str:
        return _in_folder(self.folder, self.manifest_name)


class NpmPackage(Package):
    """A package on npm."""


class PythonPackage(Package):
    """A package on PyPI, in a folder of its own: the one at the root is judged by
    :func:`~mergeset.depends.registry_release`."""

    index = "PyPI"
    manifest_name = PYPROJECT


#: Whether a version of an npm package contains the merge: ``(ref, merge_commit, package,
#: version) -> True | False | None``; ``None`` when nothing says which commit made it.
NpmContains = Callable[[ChangeRef, str, NpmPackage, str], Optional[bool]]

#: The same for a Python package in a folder of its own. An :class:`Unreleased` is a
#: ``False`` that is less sure, with what to say of it.
PythonContains = Callable[
    [ChangeRef, str, PythonPackage, str], Union[bool, None, Unreleased]
]


# --- what GitHub says ---------------------------------------------------------------


@lru_cache(maxsize=256)
def gh_files(ref: ChangeRef) -> Optional[Tuple[str, ...]]:
    """The files of a merged pull request, a renamed one under both its names; ``None``
    when GitHub does not list them all."""
    out = _depends._gh(
        "api",
        "--paginate",
        f"repos/{ref.repo}/pulls/{ref.number}/files?per_page=100",
        "--jq",
        ".[] | [.filename, .previous_filename // empty] | @json",
    )
    rows = [json.loads(line) for line in out.splitlines() if line.strip()]
    if len(rows) >= MAX_LISTED_FILES:
        return None
    return tuple(dict.fromkeys(path for row in rows for path in row))


@lru_cache(maxsize=256)
def gh_manifests(
    repo: str, commit: str, files: Optional[Tuple[str, ...]] = None
) -> Tuple[str, ...]:
    """The :data:`MANIFESTS` of ``repo`` at ``commit``. For a repository too large for
    GitHub to list whole, those in the folders above ``files``, a call for each folder."""
    names = "|".join(name.replace(".", "[.]") for name in MANIFESTS)
    out = _depends._gh(
        "api",
        f"repos/{repo}/git/trees/{commit}?recursive=1",
        "--jq",
        '{truncated, paths: [.tree[] | select(.type == "blob") | .path'
        f' | select(test("(^|/)({names})$"))]}}',
    )
    tree = json.loads(out or "{}")
    if not tree.get("truncated"):
        return tuple(tree.get("paths") or ())
    if files is None:
        raise CapabilityError(
            "neither its files nor the repository's can be listed whole, so which "
            "packages it touched is not known. Write (landed) after the reference once "
            "they are released"
        )
    found = []
    for folder in _folders_above(files):
        here = f"repos/{repo}/contents/{quote(folder)}?ref={commit}"
        try:
            out = _depends._gh("api", here, "--jq", "[.[] | .name] | @json")
        except CapabilityError as exc:
            if not _depends._not_found(exc):
                raise
            continue  # the change removed the folder
        found += [_in_folder(folder, n) for n in json.loads(out) if n in MANIFESTS]
    return tuple(found)


def _folders_above(files: Sequence[str]) -> Sequence[str]:
    """
    >>> _folders_above(['js/src/a.ts', 'js/b.ts', 'c.py'])
    ['', 'js', 'js/src']
    """
    folders = {""}
    for path in files:
        while (path := dirname(path)) and path not in folders:
            folders.add(path)
    return sorted(folders)


@lru_cache(maxsize=1024)
def _read_at_commit(repo: str, path: str, commit: str) -> str:
    text = _depends.gh_read_file(repo, path, at=commit)
    if text is None:
        raise LookupError(path)  # not remembered: it can be a passing 404
    return text


def gh_read_file_at(repo: str, path: str, at: str) -> Optional[str]:
    """``path`` of ``repo`` at the commit or tag ``at``; ``None`` when it has none. Read
    once at a commit; each time at a tag, which may not be there yet."""
    if re.fullmatch(r"[0-9a-f]{40}", at):
        try:
            return _read_at_commit(repo, path, at)
        except LookupError:
            return None
    return _depends.gh_read_file(repo, path, at=at)


#: A reader may offer to read several files of one commit at once: ``many(repo, paths, at)``.
gh_read_file_at.many = lambda repo, paths, at: _gh_texts(
    repo, {path: f"{at}:{path}" for path in paths}, not_text=""
)


def gh_npm_contains(
    ref: ChangeRef, merge_commit: str, package: NpmPackage, version: str
) -> Optional[bool]:
    """Whether ``version`` of ``package`` was built from a commit that contains the merge.

    The commits npm recorded (:func:`npm_built_from`) decide when the repository has them;
    all must contain the merge, since a workflow can attest the branch it ran for and
    build another commit. Failing those, a tag of the version. A tag that does not name
    the package (``v1.2.0``) may be another package's: it counts when the package's own
    ``package.json`` there says ``version``, or says none or a placeholder (``0.0.0``: the
    version is set when publishing) and the tag does not contain the merge.
    """
    verdicts = [
        _depends._is_ahead(ref.repo, merge_commit, commit)
        for commit in npm_built_from(package.name, version)
    ]
    if any(verdict is not None for verdict in verdicts):
        return False not in verdicts
    verdict = _depends._is_ahead(ref.repo, merge_commit, f"{package.name}@{version}")
    if verdict is not None:
        return verdict
    for tag in (f"v{version}", version):
        text = gh_read_file_at(ref.repo, package.manifest, tag)
        there = _version_in(text) or "0.0.0"
        if text is None or (there != version and not _PLACEHOLDER.match(there)):
            continue
        verdict = _depends._is_ahead(ref.repo, merge_commit, tag)
        if verdict is False or there == version:
            return verdict
    return None


def gh_python_contains(
    ref: ChangeRef, merge_commit: str, package: PythonPackage, version: str
) -> Optional[bool]:
    """Whether ``version`` of ``package``, which is not at the root of its repository, was
    built from a commit that contains the merge; ``None`` when the repository cannot say.

    1. A tag of that version, however it is written (``name==1.2.0``, ``py-1.2.0``,
       ``v1.2.0``...), at which the package's own ``pyproject.toml`` says ``version``: the
       same tag may be another package's. One that has the package's name is believed also
       when the file says none, since the version is then set when building.
    2. The oldest of the latest commits to that file whose subject is a bump to
       ``version`` (:func:`_is_bump_of`).
    3. A tag that is probably the package's, but that the file does not confirm, rules the
       release out when it does not contain the merge. It never rules one in. When the file
       says no version, a tag of any name may be the package's (``apache-arrow-26.0.1``
       for ``pyarrow``): they rule the release out when none contains the merge.
    """
    verdict = _python_contains(ref, merge_commit, package, version)
    return False if isinstance(verdict, Unreleased) else verdict


def _python_contains(
    ref: ChangeRef, merge_commit: str, package: PythonPackage, version: str
) -> Union[bool, None, Unreleased]:
    """:func:`gh_python_contains`, whose ``False`` is an :class:`Unreleased` when only
    tags without the package's name say so: they are its own, or a sibling's when it is
    never tagged itself."""

    def contains(commit: str) -> Optional[bool]:
        return _depends._is_ahead(ref.repo, merge_commit, commit)

    def all_contain(tags: Sequence[str]) -> Optional[bool]:
        verdicts = [contains(tag) for tag in tags[:_MAX_TAGS_COMPARED]]
        if any(verdict is not None for verdict in verdicts):
            return False not in verdicts
        return None

    def versions_said(tags: Iterable[str]) -> Dict[str, Optional[str]]:
        """What the package's file says at each tag, ``None`` where it is not there."""
        texts = gh_texts_at(ref.repo, package.manifest, tags)
        return {t: None if s is None else _python_version(s) for t, s in texts.items()}

    def says_it(said: Optional[str]) -> bool:
        return bool(said) and _depends.same_version(said, version)

    called = _called(package)
    likely, others = {}, {}  # tag -> how near its name is to the package's
    spellings = _depends.version_spellings(version)
    found, asked_by_name = {}, False
    for spelling in spellings:
        pages = _tag_pages(ref.repo, spelling)
        found[spelling], count = next(pages)
        if count > _MANY_TAGS and not asked_by_name:
            # One tag of its own can rule the release out; to rule it in takes them all.
            asked_by_name = True
            own = _gh_tags_named(ref.repo, _own_tags(package.name, spellings))
            said = versions_said(own)
            sure = [tag for tag in own if said[tag] == "" or says_it(said[tag])]
            if all_contain(sure) is False:
                return False
        for page, _count in pages:
            found[spelling] += page
    tags_of_it = {
        tag: prefix
        for said, tags in found.items()
        for tag in tags
        if (prefix := _tag_prefix(tag, said)) is not None
    }
    for tag, prefix in tags_of_it.items():
        name = _plain(prefix)
        if name in called:
            likely[tag] = called.index(name)
        elif not name:
            likely[tag] = len(called)
        else:
            others[tag] = 0
    doubtful, unknown = [], []
    for tags in (likely, others):
        said = versions_said(tags)
        for rank in sorted(set(tags.values())):
            sure = []
            for tag in (tag for tag in tags if tags[tag] == rank):
                named = tags is likely and rank == 0
                if says_it(said[tag]) or (named and said[tag] == ""):
                    sure.append(tag)
                elif tags is likely and (named or said[tag] == ""):
                    doubtful.append(tag)
                elif said[tag] == "":
                    unknown.append(tag)
            verdict = all_contain(sure)
            if verdict is not None:
                return verdict
    bumped = _depends._bump_contains(
        ref.repo,
        merge_commit,
        package.manifest,
        lambda subject: any(_is_bump_of(subject, v, called) for v in spellings),
        may_be_bump=lambda subject: any(
            _is_bump_of(subject, v, called, or_notes=True) for v in spellings
        ),
    )
    if bumped is not None:
        return bumped
    unknown = unknown[:_MAX_UNKNOWN_TAGS]
    if not (
        any(contains(tag) is False for tag in doubtful[:_MAX_TAGS_COMPARED])
        or (unknown and all(contains(tag) is False for tag in unknown))
    ):
        return None
    if any(likely[tag] < len(called) for tag in doubtful):
        return False
    return Unreleased(
        f" ({version} is out, but a tag of that number does not hold the change; without "
        "the package's name, it may be another's: if the release does hold it, write "
        "(landed) after the reference)"
    )


#: How many tags of one version are compared with the merge, a call for each.
_MAX_TAGS_COMPARED = 10

#: The same for tags of names that are not the package's: any of them may be its own, and
#: the first that contains the merge ends the search.
_MAX_UNKNOWN_TAGS = 50

#: Above this many tags whose names hold a version, those that would have the package's
#: name are asked for before the rest is listed, a hundred in a call: a change that waits
#: is asked about again and again.
_MANY_TAGS = 300

#: How many files one GraphQL query reads.
_FILES_IN_A_QUERY = 50

_TAGS = """
query($owner: String!, $name: String!, $version: String!, $after: String!) {
  repository(owner: $owner, name: $name) {
    refs(refPrefix: "refs/tags/", query: $version, first: 100, after: $after) {
      totalCount
      nodes { name }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""


def gh_tags_of(repo: str, version: str) -> Sequence[str]:
    """The tags of ``repo`` whose name holds ``version``."""
    return [tag for page, _count in _tag_pages(repo, version) for tag in page]


def _tag_pages(repo: str, version: str) -> Iterator[Tuple[List[str], int]]:
    """:func:`gh_tags_of`, a page for each call, with how many there are in all."""
    owner, name = repo.split("/", 1)
    after = ""
    while True:
        page = _depends._graphql(
            _TAGS, owner=owner, name=name, version=version, after=after
        )
        refs = (page.get("repository") or {}).get("refs") or {}
        yield (
            [node["name"] for node in refs.get("nodes") or ()],
            refs.get("totalCount") or 0,
        )
        info = refs.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return
        after = info["endCursor"]


def _own_tags(name: str, spellings: Iterable[str]) -> Sequence[str]:
    """How the tags of a package called ``name`` are usually written.

    >>> tags = _own_tags('Lib_Sub', ['1.0'])
    >>> {'Lib_Sub-1.0', 'lib-sub==1.0', 'lib_sub/v1.0', 'lib-sub@1.0'} <= set(tags)
    True
    """
    plain = _plain(name)
    names = dict.fromkeys((name, name.lower(), plain, plain.replace("-", "_")))
    joints = ("-", "_", "/", "@", "==", "=", ".")
    return [
        f"{called}{joint}{v}{version}"
        for called in names
        for joint in joints
        for v in ("", "v")
        for version in spellings
    ]


def _gh_tags_named(repo: str, tags: Sequence[str]) -> Sequence[str]:
    """Those of ``tags`` that ``repo`` has, in one call."""
    owner, name = repo.split("/", 1)
    refs = " ".join(
        f"t{i}: ref(qualifiedName: {json.dumps(f'refs/tags/{tag}')}) {{ name }}"
        for i, tag in enumerate(tags)
    )
    query = (
        "query($owner: String!, $name: String!) "
        f"{{ repository(owner: $owner, name: $name) {{ {refs} }} }}"
    )
    found = _depends._graphql(query, owner=owner, name=name).get("repository") or {}
    return [tag for i, tag in enumerate(tags) if found.get(f"t{i}")]


def gh_texts_at(repo: str, path: str, tags: Iterable[str]) -> Dict[str, Optional[str]]:
    """The text of ``path`` at each of ``tags``, ``None`` where it is not there."""
    return _gh_texts(repo, {tag: f"refs/tags/{tag}:{path}" for tag in tags})


def _gh_texts(
    repo: str, objects: Mapping[str, str], *, not_text: Optional[str] = None
) -> Dict[str, Optional[str]]:
    """``{key: text}`` of the files that git names so (``<commit>:<path>``), many in a
    call; ``None`` for one that is not there, ``not_text`` for one that is binary."""
    owner, name = repo.split("/", 1)
    keys, texts = list(objects), {}
    for start in range(0, len(keys), _FILES_IN_A_QUERY):
        some = keys[start : start + _FILES_IN_A_QUERY]
        files = " ".join(
            f"t{i}: object(expression: {json.dumps(objects[key])})"
            " { ... on Blob { text isBinary } }"
            for i, key in enumerate(some)
        )
        query = (
            "query($owner: String!, $name: String!) "
            f"{{ repository(owner: $owner, name: $name) {{ {files} }} }}"
        )
        found = _depends._graphql(query, owner=owner, name=name).get("repository") or {}
        for i, key in enumerate(some):
            blob = found.get(f"t{i}") or {}
            texts[key] = not_text if blob.get("isBinary") else blob.get("text")
    return texts


def _python_version(pyproject: str) -> str:
    """The version a ``pyproject.toml`` says; ``""`` when it says none, or a placeholder.

    >>> _python_version('[project]\\nversion = "1.2.0"'), _python_version('[project]')
    ('1.2.0', '')
    """
    version = _depends._project_field(pyproject, "version") or ""
    return "" if _PLACEHOLDER.match(version) else version


def _tag_prefix(tag: str, version: str) -> Optional[str]:
    """What ``tag`` says before ``version``, or ``None`` when it is not a tag of it.

    >>> [_tag_prefix(t, '1.2.0') for t in ('lib-core==1.2.0', 'lib/v1.2.0', 'v1.2.0')]
    ['lib-core', 'lib', '']
    >>> [_tag_prefix(t, '1.2.0') for t in ('lib-11.2.0', 'lib-1.2.0rc1', 'lib-1.2.0.1')]
    [None, None, None]
    """
    found = re.fullmatch(rf"(?:(.*?)[-_.@/=]+)?v?{re.escape(version)}", tag)
    return (found.group(1) or "") if found else None


def _plain(name: str) -> str:
    """``name`` as PyPI compares names, a folder's slashes taken for dashes.

    >>> _plain('My_Pkg.core'), _plain('providers/amazon')
    ('my-pkg-core', 'providers-amazon')
    """
    return re.sub(r"[-_./]+", "-", name).strip("-").lower()


def _called(package: Package) -> Sequence[str]:
    """What the marks of a release may call ``package``, the surest first: its name, its
    folder's path, its folder's name.

    >>> _called(Package('langchain-core', 'libs/core', Registry()))
    ('langchain-core', 'libs-core', 'core')
    """
    names = (package.name, package.folder, basename(package.folder))
    return tuple(dict.fromkeys(map(_plain, names)))


def _is_bump_of(
    subject: str, version: str, called: Sequence[str], *, or_notes: bool = False
) -> bool:
    """Whether a commit to a package's manifest releases ``version`` of it, by its subject:
    up to the version it says nothing but that, with the package's name or without. One
    about the version's notes does not, unless ``or_notes``.

    >>> called = ('langchain-core', 'libs-core', 'core')
    >>> [_is_bump_of(s, '1.9.6', called) for s in (
    ...     'release(core): 1.9.6', '**CI** langchain_core version 1.9.6 [skip ci]',
    ...     'Bump version to 1.9.6 (#12)', 'Release v1.9.6', 'Python: Prepare 1.9.6 release',
    ...     'Bump core from 1.9.5 to 1.9.6', 'Python Core 1.9.6',
    ...     'Bump version from v1.9.5 to v1.9.6', 'Bump version "1.9.5" => "1.9.6"')]
    [True, True, True, True, True, True, True, True, True]
    >>> [_is_bump_of(s, '1.9.6', called) for s in (
    ...     'Bump requests from 1.9.5 to 1.9.6', 'Require core 1.9.6', 'release(core): 1.9.60',
    ...     'langchain-core-extra version 1.9.6', 'release(openai): 1.9.6',
    ...     'chore(core): bump mypy to 1.9.6', 'Revert "release(core): 1.9.6"', '1.9.6',
    ...     'Bump version from 1.9.6 to 1.9.7', 'Bump version: 1.9.6 \u2192 1.9.7',
    ...     'Update 1.9.6 release notes', 'Prepare 1.9.6 changelog')]
    [False, False, False, False, False, False, False, False, False, False, False, False]
    """
    # `Prepare 1.9.6 release` releases it, `Prepare 1.9.6 release notes` writes of it
    notes = r"(?!\s+(?:release\s+)?(?:notes?|changelog|changes|docs?|documentation)\b)"
    said = re.search(
        rf"(?<![\w.])v?{re.escape(version)}(?!\w)(?![.+-]\S)"
        rf"{_depends.NO_NEXT_NUMBER}{'' if or_notes else f'(?i:{notes})'}",
        subject,
    )
    if not said:
        return False
    before, count = _plain(subject[: said.start()]), 0
    for name in called:
        before, n = re.subn(rf"(?<![\w-]){re.escape(name)}(?![\w-])", " ", before)
        count += n
    act = r"(?:version|releas(?:e|ed|ing)|bump(?:s|ed)?|publish(?:ed)?|prepare)"
    filler = rf"(?:{act}|ci|chore|build|formatted|code|updated?|set|the|new|for|from|to|a|v|python|package)"
    if re.sub(rf"\b{filler}\b|\bv(?=\d)|[\W\d_]+", "", before):
        return False
    return bool(count or re.search(rf"\b{act}\b", _plain(subject)))


#: What a ``package.json`` or a ``pyproject.toml`` says when its version is set only on
#: publishing.
_PLACEHOLDER = re.compile(r"0\.0\.0(?:[-+]|$)")


def _version_in(package_json: Optional[str]) -> Optional[str]:
    try:
        version = json.loads(package_json or "").get("version")
    except (ValueError, AttributeError):
        return None
    return version if isinstance(version, str) else None


# --- what npm says ------------------------------------------------------------------


def _npm_url(name: str) -> str:
    return NPM_URL.format(name=quote(name, safe="@"))


def npm_registry(name: str) -> Optional[Registry]:
    """npm's record of ``name``: its versions with their publication times, and the
    repository it names. ``None`` when npm has no such package. Pre-releases are left out,
    unless there is nothing else: npm then installs the latest of them."""
    data = _depends.registry_json("npm", _npm_url(name))
    if data is None:
        return None
    try:
        times = data.get("time") or {}
        versions = [v for v in data.get("versions") or {} if v in times]
        stable = [v for v in versions if "-" not in v.partition("+")[0]]
        uploads = tuple(
            (version, _depends._parse_time(times[version]))
            for version in stable or versions
        )
        links = [data.get("repository"), data.get("bugs"), data.get("homepage")]
        links = [link.get("url") if isinstance(link, dict) else link for link in links]
        links = [_web_address(link) if isinstance(link, str) else "" for link in links]
        # A project's site says nothing of its repository, unless it is on GitHub.
        homes = tuple(
            filter(None, links[:1])
            if links[0]
            else (link for link in links[1:] if _ON_GITHUB.search(link))
        )
    except (AttributeError, TypeError, ValueError, KeyError) as exc:
        raise CapabilityError(
            f"npm's answer for {name} is not readable: {exc}"
        ) from None
    return Registry(uploads, homes)


_ON_GITHUB = re.compile(r"\bgithub[.]com/[\w.-]+/[\w.-]+")


def _web_address(repository: str) -> str:
    """A ``repository`` of npm as the web address it stands for, lower case.

    >>> _web_address('git+ssh://git@github.com/O/Lib.git')
    'git+ssh://git@github.com/o/lib.git'
    >>> _web_address('git@github.com:o/lib.git'), _web_address('github:o/lib')
    ('git@github.com/o/lib.git', 'github.com/o/lib')
    """
    address = repository.strip().lower().replace("github.com:", "github.com/")
    return re.sub(r"^(?:github:)?([\w.-]+/[\w.-]+)$", r"github.com/\1", address)


def npm_built_from(name: str, version: str) -> Tuple[str, ...]:
    """The commits npm says ``version`` was built from: the provenance attestation's, and
    ``gitHead`` (what the publisher's checkout was on). A version npm lists but does not
    serve yet raises ``CapabilityError``: not knowing is not the same as no evidence."""

    def read(url: str) -> dict:
        data = _depends.registry_json("npm", url)
        if data is None:
            raise CapabilityError(f"npm does not serve {url} yet")
        return data

    record = read(f"{_npm_url(name)}/{quote(version, safe='')}")
    try:
        attestations = (record.get("dist") or {}).get("attestations") or {}
        url = attestations.get("url")
        commits = _attested_commits(read(url)) if url else []
    except (AttributeError, TypeError) as exc:
        raise CapabilityError(
            f"npm's answer for {name}@{version} is not readable: {exc}"
        ) from None
    commits.append(record.get("gitHead"))
    return tuple(dict.fromkeys(c for c in commits if isinstance(c, str) and c))


def _attested_commits(attestations: dict) -> list:
    """The source commits named by npm's provenance attestations (SLSA v1, or v0.2)."""
    import base64

    commits = []
    for attestation in attestations.get("attestations") or ():
        if "slsa.dev/provenance" not in str(attestation.get("predicateType")):
            continue
        try:
            payload = attestation["bundle"]["dsseEnvelope"]["payload"]
            predicate = json.loads(base64.b64decode(payload))["predicate"]
            sources = (predicate.get("buildDefinition") or {}).get(
                "resolvedDependencies"
            ) or predicate.get("materials")
            digests = [source.get("digest") or {} for source in sources or ()]
        except (AttributeError, KeyError, TypeError, ValueError):
            continue  # not a shape this knows: weaker evidence decides
        commits += [
            sha for d in digests if (sha := d.get("gitCommit") or d.get("sha1"))
        ]
    return commits


# --- the strategy -------------------------------------------------------------------


def package_release(
    ref: ChangeRef,
    merge_commit: str,
    *,
    files_of: FilesOf = gh_files,
    manifests_of: ManifestsOf = gh_manifests,
    read_file_at: ReadFileAt = gh_read_file_at,
    npm_registry_of: RegistryOf = npm_registry,
    npm_contains: NpmContains = gh_npm_contains,
    pypi_registry_of: RegistryOf = pypi_registry,
    python_contains: PythonContains = _python_contains,
    commit_time: CommitTime = gh_commit_time,
    current_name: CurrentName = gh_current_name,
    elsewhere: Released = registry_release,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> Union[str, bool, None, Unreleased]:
    """The release of every package the change touched (see the module's docstring).

    Returns the release (``'@scope/lib@1.2.0'``; several are joined by commas), an
    :class:`~mergeset.depends.Unreleased` naming the packages still to be released, or
    ``None`` when nothing the change touched is ever released.

    ``elsewhere`` answers for what is neither an npm package nor a Python one in a folder
    of its own. A repository with no manifest of either kind is asked nothing else. It has
    seams of its own: the ones given here do not reach it.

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
    """
    current_name = lru_cache(maxsize=None)(current_name)  # for this answer only
    npm_registry_of = lru_cache(maxsize=None)(npm_registry_of)
    files = files_of(ref)
    if files is not None:
        files = tuple(files)
    manifests = frozenset(manifests_of(ref.repo, merge_commit, files))
    if not any(
        basename(path) == NPM_MANIFEST
        or (basename(path) == PYPROJECT and dirname(path))
        for path in manifests
    ):
        return elsewhere(ref, merge_commit)

    def manifest(folder: str, name: str = NPM_MANIFEST) -> str:
        path = _in_folder(folder, name)
        text = read_file_at(ref.repo, path, merge_commit)
        if text is None:  # it is listed: an app is not concluded from a failed read
            raise CapabilityError(f"{path} of {ref.repo} could not be read")
        return text

    def named(folder: str) -> bool:
        """Whether its ``package.json`` could be published: not private, and with a name."""
        return npm_name(manifest(folder)) is not None

    def on_npm(folder: str, *, first: bool = True) -> Optional[NpmPackage]:
        """The npm package this repository publishes from ``folder``, if it does. One that
        npm does not know waits for its ``first`` release when the line asks for one."""
        if _in_folder(folder, NPM_MANIFEST) not in manifests:
            return None
        text = manifest(folder)
        name, meant = npm_name(text), _means_to_publish(text)
        if name is None:
            return None
        registry = npm_registry_of(name)
        if registry is None or not registry.uploads:
            # Beside a Python package's own manifest it is that package's tooling.
            asked = (
                first
                and ref.needs == RELEASED
                and not _holds(manifests, folder, PYTHON_MANIFESTS)
            )
            if meant is False or not (meant or asked):
                return None
            registry = Registry()  # its first release is still to come
        elif not _is_ours(name, registry, ref.repo, current_name=current_name):
            if meant:
                raise CapabilityError(
                    f"npm does not say that {name} is published from {ref.repo}: "
                    f"correct the repository field of its {NPM_MANIFEST}, or write "
                    "(landed) after the reference once it is released"
                )
            return None
        return NpmPackage(name, folder, registry)

    def on_pypi(folder: str) -> Optional[PythonPackage]:
        """The Python package this repository publishes from ``folder``, not the root."""
        if not folder or _in_folder(folder, PYPROJECT) not in manifests:
            return None
        name = _depends._project_name(manifest(folder, PYPROJECT))
        registry = pypi_registry_of(name) if name else None
        # An example named `app` is not the `app` of a stranger, who may name no home.
        if registry is None or not registry.homes:
            return None
        ours = is_home_of(registry, ref.repo, current_name=current_name)
        return PythonPackage(name, folder, registry) if ours else None

    @lru_cache(maxsize=None)
    def npm_manifests() -> Dict[str, dict]:
        """``{folder: what its package.json says}``, all of them."""
        paths = sorted(path for path in manifests if basename(path) == NPM_MANIFEST)
        many = getattr(read_file_at, "many", None)
        texts = many(ref.repo, paths, merge_commit) if many else {}
        found = {}
        for path in paths:
            text = texts.get(path)
            found[dirname(path)] = _package_json(
                manifest(dirname(path)) if text is None else text
            )
        return found

    def goes_to_another_registry(folder: str) -> bool:
        """Whether the package in ``folder`` is published, and not on the public npm."""
        return named(folder) and _means_to_publish(manifest(folder)) is False

    def is_part(folder: str) -> bool:
        """Whether what depends on the name of the package in ``folder`` may bundle it: not
        when a published package here has that name too, nor for the root of a workspace,
        which is no part of anything."""
        name = _name_in(npm_manifests()[folder])
        return bool(folder) and not any(
            on_npm(other, first=False) or goes_to_another_registry(other)
            for other, said in npm_manifests().items()
            if other != folder and name and _name_in(said) == name
        )

    @lru_cache(maxsize=None)
    def bundling(part: str) -> Tuple[Dict[NpmPackage, str], bool]:
        """``{published package: name}`` for those that bundle the private package in the
        folder ``part``, directly or through others that are not on npm; and whether one of
        these goes to another registry, for which npm has no answer."""
        found: Dict[NpmPackage, str] = {}
        unanswered = False
        name = _name_in(npm_manifests()[part])
        seen, ahead = {part}, [part]
        while ahead:
            inner = ahead.pop()
            if not is_part(inner):
                continue
            for folder, said in npm_manifests().items():
                if folder in seen or not _may_bundle(
                    said, folder, npm_manifests(), inner
                ):
                    continue
                package = on_npm(folder, first=False)
                if package:
                    found[package] = name
                else:
                    unanswered = unanswered or goes_to_another_registry(folder)
                    seen.add(folder)
                    ahead.append(folder)
        return found, unanswered

    @lru_cache(maxsize=None)
    def published(folder: str) -> Tuple[Package, ...]:
        return tuple(filter(None, (on_npm(folder), on_pypi(folder))))

    touched: Dict[Package, None] = {}  # in order, without repeats
    rest: Dict[str, None] = {}  # the folders elsewhere has to answer for
    bundled: Dict[Package, str] = {}  # a package, and the private one it stands for
    # A change too large to list counts as touching every package.
    for path in manifests if files is None else files:
        packages, others = _owner(path, published, named, manifests)
        touched.update(dict.fromkeys(packages))
        part = _private_package_of(path, manifest, manifests)
        stand_for_it, unanswered = bundling(part) if part else ({}, False)
        bundled.update(stand_for_it)
        if stand_for_it and not unanswered:
            # They answer for the private packages, and not for one in another language,
            # or one that could be published.
            others = [
                f
                for f in others
                if _holds(manifests, f, PYTHON_MANIFESTS + OTHER_MANIFESTS) or named(f)
            ]
        rest.update(dict.fromkeys(others))
    bundled = {p: name for p, name in bundled.items() if p not in touched}
    touched.update(dict.fromkeys(bundled))
    answers = []
    if rest or not touched:
        answer = elsewhere(ref, merge_commit)
        if not touched:
            return answer
        # What is private is never in a release: nothing to require of it.
        private = all(
            not _holds(manifests, folder, PYTHON_MANIFESTS + OTHER_MANIFESTS)
            and not named(folder)
            for folder in rest
        )
        if not (answer is None and private):
            answers.append(("the rest of the repository", answer))

    merged_at = commit_time(ref.repo, merge_commit)
    for package in touched:
        contains = (
            python_contains if isinstance(package, PythonPackage) else npm_contains
        )
        version = first_release_since(
            merged_at,
            package.registry.uploads,
            lambda version: contains(ref, merge_commit, package, version),
        )
        if isinstance(version, Unreleased):
            version, way_out = False, version.what
        else:
            way_out = _way_out(package, merged_at, now())
        if package in bundled:
            way_out = (
                f" (it depends on {bundled[package]}, which is private: if it does not "
                f"bundle it, write (landed) after the reference){way_out}"
            )
        answers.append(
            (package.name + way_out, version and f"{package.name}@{version}")
        )
    return _all_released(answers, every=ref.needs == RELEASED)


def _way_out(package: Package, merged_at: datetime, now: datetime) -> str:
    """:func:`~mergeset.depends.if_never_released` for a package its index has none of, or
    whose last version, or the merge itself, is long past
    (:data:`~mergeset.depends.STALE_TAG_DAYS`); else nothing.

    >>> day = lambda n: datetime(2026, 5, n)
    >>> _way_out(Package('a', '', Registry((('1.0', day(1)),))), day(9), day(10))
    ''
    >>> _way_out(Package('a', '', Registry((('1.0', datetime(2024, 5, 1)),))), day(9), day(10))
    ' (last on npm on 2024-05-01: if it is not released there, write (landed) after the reference)'
    """
    last = max((at for _version, at in package.registry.uploads), default=None)
    if last and max(merged_at - last, now - merged_at).days <= STALE_TAG_DAYS:
        return ""
    return if_never_released(package.index, package.registry)


def _private_package_of(
    path: str, manifest: Callable[[str], str], manifests: frozenset
) -> Optional[str]:
    """The folder of the private npm package that ``path`` belongs to, if it does; not the
    root. A ``package.json`` without a name (``{"type": "commonjs"}``) is passed over."""
    folder = dirname(path)
    while folder:
        if _in_folder(folder, NPM_MANIFEST) in manifests:
            text = manifest(folder)
            if _private_name(text):
                return folder
            if npm_name(text):
                return None
        if _holds(manifests, folder, PYTHON_MANIFESTS + OTHER_MANIFESTS):
            return None
        folder = dirname(folder)
    return None


#: The names that a workspace gives to the settings of its linters and compilers.
_SETS_UP_A_TOOL = re.compile(
    r"(?:^|[/-])(?:(?:eslint|prettier|stylelint|commitlint)-config(?:$|-)"
    r"|(?:typescript-config|ts-?config)$)"
)


def _may_bundle(
    package: dict, folder: str, packages: Mapping[str, dict], part: str
) -> bool:
    """Whether ``package``, the ``package.json`` of ``folder``, may hold a copy of the one in
    the folder ``part`` once it is built: it depends on it, also only to build (a bundler
    takes it from there), and on the one here, not on a stranger of that name on npm. What
    the user brings (``peerDependencies``) is not in it, nor what sets up a tool.

    >>> packages = {'core': {'name': '@o/core', 'version': '1.2.0'}, 'lint': {'name': 'eslint-config'}}
    >>> def bundles(part, said, kind='devDependencies'):
    ...     return _may_bundle({kind: said}, 'lib', packages, part)
    >>> [bundles('core', said) for said in (
    ...     {'@o/core': '^1.0.0'}, {'core': 'workspace:@o/core@*'}, {'core': 'link:../core'})]
    [True, True, True]
    >>> bundles('core', {'@o/core': '^2.0.0'}), bundles('core', {'@o/core': '*'}, 'peerDependencies')
    (False, False)
    >>> bundles('lint', {'eslint-config': '*'}), bundles('lint', {'eslint-config': '*'}, 'dependencies')
    (False, True)
    """
    name = _name_in(packages[part]) or ""
    in_it = (
        package.get("bundleDependencies") or package.get("bundledDependencies") or ()
    )
    in_it = in_it is True or name in (in_it if isinstance(in_it, list) else ())
    for kind in ("dependencies", "optionalDependencies", "devDependencies"):
        wanted = package.get(kind)
        for key, said in wanted.items() if isinstance(wanted, dict) else ():
            if not _is_on(str(key), str(said), folder, packages, part):
                continue
            if in_it or kind != "devDependencies" or not _SETS_UP_A_TOOL.search(name):
                return True
    return False


def _is_on(
    key: str, said: str, folder: str, packages: Mapping[str, dict], part: str
) -> bool:
    """Whether ``"key": "said"`` in ``folder`` is a dependency on the package in ``part``.

    >>> packages = {'': {}, 'p/core': {'name': '@o/core'}, 'p/x': {'name': 'x'}}
    >>> [_is_on('@o/core', said, 'p/lib', packages, 'p/core') for said in (
    ...     'file:../core/dist', 'workspace:p/core', 'file:../../dist/core', 'file:../x')]
    [True, True, True, False]
    """
    name, package = _name_in(packages[part]) or "", packages[part]
    protocol, _, rest = said.rpartition(":") if ":" in said else ("", "", said)
    if protocol in ("link", "file", "portal", "workspace") and "/" in rest:
        # Beside the package that says it or, for a workspace, from the root.
        for path in (normpath(f"{folder}/{rest}"), normpath(rest)):
            while path and path not in packages:
                path = dirname(path)
            if path and path != folder:
                return path == part
    alias = re.fullmatch(r"(@?[^@]+)(?:@(.*))?", rest) if protocol else None
    if alias and protocol in ("npm", "workspace") and re.match(r"@|[a-z]{2}", rest):
        key, rest = alias.group(1), alias.group(2) or "*"
    if key != name:
        return False
    if protocol and protocol != "npm":
        return True
    # A workspace takes the package here when its version will do, else the one on npm: a
    # stranger's, when the one here has another major version.
    ours = re.match(r"(\d+)[.]", str(package.get("version", "")))
    theirs = re.fullmatch(r"[\^~=v]*(\d+)(?:[.][\w.+-]*)?", rest.strip())
    return not (ours and theirs) or ours[1] == theirs[1]


def _python_package_above(
    folder: str, published: Callable[[str], Sequence[Package]]
) -> Sequence[Package]:
    """The nearest published Python package in a folder that holds ``folder``, if any."""
    while folder:
        folder = dirname(folder)
        found = [p for p in published(folder) if isinstance(p, PythonPackage)]
        if found:
            return found
    return ()


def _owner(
    path: str,
    published: Callable[[str], Sequence[Package]],
    named: Callable[[str], bool],
    manifests: frozenset,
) -> Tuple[Sequence[Package], Sequence[str]]:
    """``(the published packages path belongs to, the folders elsewhere answers for)``.

    A folder can hold two packages, an npm one and a Python one. Elsewhere is asked for a
    file of the Python package at the root, and of one that PyPI does not tie to this
    repository and no published Python package holds, with no published npm package
    nearer. It is asked too for a file that no published package holds but another one
    does: one in another language, or an npm one npm does not know. The root of a
    workspace that names no package (``named``) is not one: its lock file and workflows
    are nobody's.
    """
    folder, others = dirname(path), []
    while True:
        packages = published(folder)
        python = _holds(manifests, folder, PYTHON_MANIFESTS)
        if python and not any(isinstance(p, PythonPackage) for p in packages):
            # PyPI does not tie it to this repository: it is part of the one around it.
            around = _python_package_above(folder, published)
            return (*packages, *around), [] if around else [folder]
        if packages:
            return packages, []
        npm = _holds(manifests, folder, (NPM_MANIFEST,)) and (folder or named(folder))
        if npm or _holds(manifests, folder, OTHER_MANIFESTS):
            others.append(folder)
        if not folder:
            return (), others
        folder = dirname(folder)


def _holds(manifests: frozenset, folder: str, names: Sequence[str]) -> bool:
    return any(_in_folder(folder, name) in manifests for name in names)


def _all_released(
    answers: Sequence[tuple], *, every: bool = False
) -> Union[str, bool, None, Unreleased]:
    """One answer from ``[(what, released answer), ...]``: released when each is. One that
    makes no releases (``None``) holds nothing back, unless ``every`` one has to be in a
    release: then it is ``None`` for all.

    >>> _all_released([('a', 'a@1'), ('b', None), ('c', 'c@2')])
    'a@1, c@2'
    >>> _all_released([('a', 'a@1'), ('b', False)])
    Unreleased(what='b')
    >>> hint = 'c (old: write (landed) after the reference)'
    >>> _all_released([('b', False), (hint, False)]).what
    'b, c (old: write (landed) after the reference, once the others are released too)'
    >>> _all_released([('a', None)]) is None
    True
    >>> _all_released([('a', 'a@1'), ('b', None)], every=True) is None
    True
    """
    waiting = [
        (answer.what or what) if isinstance(answer, Unreleased) else what
        for what, answer in answers
        if answer is not None and not answer
    ]
    if waiting:
        what = ", ".join(waiting)
        if len(waiting) > 1:  # (landed) is said of the change, not of one package
            hint = "write (landed) after the reference"
            what = what.replace(hint, f"{hint}, once the others are released too")
        return Unreleased(what)
    if every and any(answer is None for _, answer in answers):
        return None
    names = [answer for _, answer in answers if isinstance(answer, str)]
    if names:
        return ", ".join(names)
    return True if any(answer for _, answer in answers) else None


def _in_folder(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def _is_ours(
    name: str, registry: Registry, repo: str, *, current_name: CurrentName
) -> bool:
    """Whether npm's ``name`` is this repository's: its record points at ``repo``.

    A record that names no repository is taken for a scoped name only: ``frontend`` or
    ``app``, the name of many an unpublished app, belongs to a stranger on npm.
    """
    if not registry.homes:
        return name.startswith("@")
    return is_home_of(registry, repo, current_name=current_name)


def _means_to_publish(package_json: str) -> Optional[bool]:
    """What the ``publishConfig`` of a ``package.json`` says of the public npm: ``True``, it
    is to go there; ``False``, elsewhere (another registry, or for members only);
    ``None``, nothing.

    >>> _means_to_publish('{"publishConfig": {"access": "public"}}')
    True
    >>> _means_to_publish('{"publishConfig": {"registry": "https://npm.pkg.github.com"}}')
    False
    >>> _means_to_publish('{"publishConfig": {"@o:registry": "https://npm.o.org"}}')
    False
    >>> _means_to_publish('{"publishConfig": {"access": "restricted"}}')
    False
    >>> _means_to_publish('{"name": "site"}'), _means_to_publish('[')
    (None, None)
    """
    try:
        config = json.loads(package_json.lstrip("\ufeff")).get("publishConfig")
    except (ValueError, AttributeError):
        return None
    if not config or not isinstance(config, dict):
        return None
    registries = [url for key, url in config.items() if key.endswith("registry")]
    return config.get("access") != "restricted" and all(
        "registry.npmjs.org" in str(url) for url in registries
    )


def npm_name(package_json: str) -> Optional[str]:
    """The name a ``package.json`` publishes under; ``None`` when it is private, has no
    name, or cannot be read.

    >>> npm_name('{"name": "@o/lib", "version": "1.0.0"}')
    '@o/lib'
    >>> npm_name('{"name": "site", "private": true}'), npm_name('{'), npm_name('[]')
    (None, None, None)
    """
    data = _package_json(package_json)
    return None if data.get("private") in _TRUE else _name_in(data)


def _private_name(package_json: str) -> Optional[str]:
    """The name of a ``package.json`` that is private, else ``None``.

    >>> _private_name('{"name": "@o/core", "private": true}')
    '@o/core'
    >>> _private_name('{"name": "@o/lib"}'), _private_name('{"private": true}')
    (None, None)
    """
    data = _package_json(package_json)
    return _name_in(data) if data.get("private") in _TRUE else None


#: How a ``package.json`` says ``private``.
_TRUE = (True, "true")


def _package_json(text: str) -> dict:
    """What a ``package.json`` says; nothing when it cannot be read."""
    try:
        data = json.loads(text.lstrip("\ufeff"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _name_in(package: dict) -> Optional[str]:
    name = package.get("name")
    return name if isinstance(name, str) and name else None
