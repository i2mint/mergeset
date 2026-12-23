"""A release judged by the packages the change touched: npm beside Python, workspaces."""

import base64
import io
import json
import re
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from mergeset import depends, releases
from mergeset.base import CapabilityError
from mergeset.depends import (
    READY,
    UNKNOWN,
    WAITING,
    ChangeRef,
    Registry,
    Unreleased,
    dependency_state,
)
from mergeset.releases import NpmPackage, PythonPackage, package_release

LIB = ChangeRef("o/lib", 12)
MERGED = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
NEVER = (
    " (not on npm yet: if it is not released there, write (landed) after the reference)"
)
OURS = ("git+https://github.com/o/lib.git",)


@pytest.fixture(autouse=True)
def _nothing_remembered_between_tests():
    for read in (
        releases.gh_files,
        releases.gh_manifests,
        releases._read_at_commit,
        depends.gh_commit_time,
    ):
        read.cache_clear()


def npm(*uploads, homes=OURS):
    """npm's record: ``(version, hours after the merge)`` pairs."""
    return Registry(
        tuple((version, MERGED + timedelta(hours=hours)) for version, hours in uploads),
        homes,
    )


def ask(
    files,
    *,
    manifests,
    on_npm,
    elsewhere="1.0.1",
    contains=lambda *a: None,
    needs=None,
    now=1,
    on_pypi=None,
    python_contains=lambda *a: None,
):
    """``package_release`` over dicts: ``manifests`` maps a path to its text, or to the
    npm name it publishes; ``python_contains=None`` leaves the default. Returns the answer and how often elsewhere was asked, ``now`` days after the merge."""
    asked = []

    def text(value):
        return value if value[:1] in ("{", "[") else json.dumps({"name": value})

    answer = package_release(
        ChangeRef("o/lib", 12, needs),
        "sha12",
        files_of=lambda ref: files,
        manifests_of=lambda repo, at, files: list(manifests),
        read_file_at=lambda repo, path, at: (
            text(manifests[path]) if path in manifests else None
        ),
        npm_registry_of=on_npm.get,
        npm_contains=contains,
        pypi_registry_of=(on_pypi or {}).get,
        **({"python_contains": python_contains} if python_contains else {}),
        commit_time=lambda repo, sha: MERGED,
        current_name={"o/lib": "o/lib", "o/was": "o/lib"}.get,
        elsewhere=lambda ref, sha: asked.append(ref) or elsewhere,
        now=lambda: MERGED + timedelta(days=now),
    )
    return answer, len(asked)


BESIDE = {"pyproject.toml": "[project]", "js/package.json": "lib-js"}


# --- a Python package in a folder of its own ----------------------------------------


def _pyproject(name):
    return f'[project]\nname = "{name}"\n'


IN_FOLDERS = {
    "pyproject.toml": _pyproject("lib"),
    "py/sub/pyproject.toml": _pyproject("lib-sub"),
}
FIXTURE = "py/sub/tests/data/p/pyproject.toml"
pypi = npm  # an index's record has one form


def test_a_python_subpackage_is_judged_by_its_own_releases():
    """Gates #130: the root's 1.0.1, out since the merge, does not hold this change."""
    files = ["py/sub/lib_sub/core.py"]
    old = {"lib-sub": pypi(("0.1.0", -5))}
    answer, asked = ask(files, manifests=IN_FOLDERS, on_npm={}, on_pypi=old)
    assert answer == Unreleased("lib-sub") and not asked
    new = {"lib-sub": pypi(("0.1.0", -5), ("0.1.1", 3))}
    seen = []

    def contains(ref, sha, package, version):
        seen.append((package.name, package.folder, version))

    answer = ask(
        files, manifests=IN_FOLDERS, on_npm={}, on_pypi=new, python_contains=contains
    )
    assert answer == ("lib-sub@0.1.1", 0)
    assert seen == [("lib-sub", "py/sub", "0.1.1")]


def test_a_change_to_the_root_and_a_subpackage_waits_for_both():
    files = ["lib/core.py", "py/sub/lib_sub/core.py"]
    old, new = ({"lib-sub": pypi(("0.1.1", at))} for at in (-5, 3))
    world = dict(manifests=IN_FOLDERS, on_npm={})
    assert ask(files, on_pypi=new, **world) == ("1.0.1, lib-sub@0.1.1", 1)
    assert ask(files, on_pypi=old, **world) == (Unreleased("lib-sub"), 1)
    answer, _ = ask(files, on_pypi=new, elsewhere=False, **world)
    assert answer == Unreleased("the rest of the repository")


@pytest.mark.parametrize(
    "record",
    [
        None,  # an example, or one that is not out yet
        pypi(("9.0", 3), homes=("https://github.com/someone/else",)),
        pypi(("9.0", 3), homes=()),  # a stranger's, for all PyPI says
    ],
)
def test_a_python_folder_pypi_does_not_tie_to_the_repository_is_the_root_s(record):
    files, on_pypi = ["py/sub/core.py"], {"lib-sub": record} if record else {}
    answer = ask(files, manifests=IN_FOLDERS, on_npm={}, on_pypi=on_pypi)
    assert answer == ("1.0.1", 1)


@pytest.mark.parametrize("inner", ["py/sub/lib_sub/_ext/setup.py", FIXTURE])
def test_a_python_folder_inside_a_published_package_is_part_of_it(inner):
    manifests = {**IN_FOLDERS, inner: _pyproject("ext")}
    path = inner.rpartition("/")[0] + "/x.c"
    for hours, expected in [(3, "lib-sub@0.1.1"), (-3, Unreleased("lib-sub"))]:
        on_pypi = {"lib-sub": pypi(("0.1.1", hours))}
        answer = ask([path], manifests=manifests, on_npm={}, on_pypi=on_pypi)
        assert answer == (expected, 0)


def test_an_npm_package_beside_or_around_a_python_folder_is_not_lost():
    manifests = {
        **IN_FOLDERS,
        "py/sub/ext/pyproject.toml": _pyproject("ext"),
        "py/sub/ext/package.json": "ext-js",
    }
    world = dict(manifests=manifests, on_pypi={"lib-sub": pypi(("0.1.1", 3))})
    for hours, expected in [(3, "ext-js@1.1.0, lib-sub@0.1.1"), (-3, None)]:
        on_npm = {"ext-js": npm(("1.1.0", hours))}
        answer, asked = ask(["py/sub/ext/x.c"], on_npm=on_npm, **world)
        assert answer == (expected or Unreleased("ext-js")) and not asked
    # An npm package is not the Python package around a Python folder.
    manifests = {
        "pyproject.toml": "[project]",
        "js/package.json": "lib-js",
        "js/native/setup.py": "",
    }
    on_npm = {"lib-js": npm(("1.1.0", -3))}
    assert ask(["js/native/x.c"], manifests=manifests, on_npm=on_npm) == ("1.0.1", 1)


def test_a_subpackage_with_only_pre_releases_waits_for_its_first_release():
    files, on_pypi = ["py/sub/core.py"], {"lib-sub": pypi(homes=OURS)}
    answer, asked = ask(files, manifests=IN_FOLDERS, on_npm={}, on_pypi=on_pypi)
    assert not asked and answer.what.startswith(
        "lib-sub (no stable version on PyPI yet"
    )


def test_a_folder_that_holds_an_npm_and_a_python_package_waits_for_both():
    manifests = {
        "b/package.json": "lib-js",
        "b/pyproject.toml": _pyproject("lib-sub"),
    }
    on_npm = {"lib-js": npm(("1.1.0", 3))}
    for hours, expected in [(3, "lib-js@1.1.0, lib-sub@0.1.1"), (-3, None)]:
        on_pypi = {"lib-sub": pypi(("0.1.1", hours))}
        answer, asked = ask(
            ["b/x.ts"], manifests=manifests, on_npm=on_npm, on_pypi=on_pypi
        )
        assert answer == (expected or Unreleased("lib-sub")) and not asked


def _marks(monkeypatch, *, tags={}, commits=(), ahead=(), total=None):
    """GitHub, behind the one function that calls it. ``tags``: tag -> the version that
    ``py/lib.sub/pyproject.toml`` says there (``None``: it is not there; ``""``: it says
    none); ``commits``: ``(sha, subject)`` to that file, newest first; ``ahead``: the tags
    and commits that contain the merge; ``total``: how many tags GitHub counts."""
    calls, manifest = [], "py/lib.sub/pyproject.toml"

    def answer(asked):
        assert (asked["owner"], asked["name"]) == ("o", "lib")
        named = re.findall(
            r'(t\d+): ref\(qualifiedName: "refs/tags/([^"]+)"', asked["query"]
        )
        if named:  # some tags, by their whole names
            return {t: {"name": tag} if tag in tags else None for t, tag in named}
        if "version" not in asked:  # the file at each tag
            files = re.findall(r'(t\d+): object\(expression: "([^"]+)"', asked["query"])
            answers = {}
            for alias, at in files:
                tag, _, path = at.removeprefix("refs/tags/").partition(":")
                assert path == manifest
                said = f'version = "{tags[tag]}"\n' if tags[tag] else ""
                text = _pyproject("Lib_Sub") + said
                answers[alias] = None if tags[tag] is None else {"text": text}
            return answers
        found = [tag for tag in tags if asked["version"] in tag]
        start = int(asked["after"] or 0)  # a page holds one tag here
        info = {"hasNextPage": start + 1 < len(found), "endCursor": str(start + 1)}
        nodes = [{"name": tag} for tag in found[start : start + 1]]
        count = len(found) if total is None else total
        return {"refs": {"nodes": nodes, "pageInfo": info, "totalCount": count}}

    def gh(*args):
        path = args[1]
        calls.append(path)
        if path == "graphql":
            asked = dict(a.split("=", 1) for a in args if re.match(r"\w+=", a))
            return json.dumps({"data": {"repository": answer(asked)}})
        if "/compare/" in path:
            head = path.split("...")[1].split("?")[0]
            assert head in tags or head in dict(commits)
            return "ahead\n" if head in ahead else "diverged\n"
        assert f"/commits?path={manifest}&" in path
        return "".join(f"{sha}\t{subject}\n" for sha, subject in commits)

    monkeypatch.setattr(depends, "_gh", gh)
    return calls


SUB = PythonPackage("Lib_Sub", "py/lib.sub", pypi())


def _holds(version="1.0.1"):
    return releases.gh_python_contains(LIB, SHA, SUB, version)


@pytest.mark.parametrize(
    "tag",
    [
        "lib-sub==1.0.1",  # langchain
        "lib-sub_1.0.1",  # azure
        "Lib.Sub@1.0.1",
        "py-lib-sub/1.0.1",  # its folder's path, as airflow
        "py-1.0.1",  # polars
        "python-v1.0.1",  # autogen
        "v1.0.1",  # safetensors
    ],
)
def test_a_tag_at_which_the_package_says_the_version_is_its_release(monkeypatch, tag):
    others = {"other-v1.0.1": "0.9.0", "older-v1.0.1": None, "lib-sub-1.0.10": "1.0.1"}
    for ahead, expected in [((tag,), True), (tuple(others), False)]:
        _marks(monkeypatch, tags={**others, tag: "1.0.1"}, ahead=ahead)
        assert _holds() is expected


@pytest.mark.parametrize(
    "tag, said, if_ahead, if_not",
    [
        ("lib-sub-v1.0.1", "", True, False),  # its version is set when building
        ("lib-sub-v1.0.1", "0.0.0", True, False),
        ("lib-sub@1.0.1", "0.3.0", None, False),  # perhaps an npm package's
        ("lib-sub@1.0.1", None, None, False),
        ("lib.sub-v1.0.1", "0.3.0", None, False),
        ("v1.0.1", "", None, False),
        ("v1.0.1", "0.3.0", None, None),  # another package's
        ("v1.0.1", None, None, None),
        ("py-1.0.1", "", None, False),  # `apache-arrow-26.0.1` for pyarrow
        ("py-1.0.1", "0.3.0", None, None),
        ("py-1.0.1", None, None, None),
    ],
)
def test_a_tag_the_file_does_not_confirm(monkeypatch, tag, said, if_ahead, if_not):
    _marks(monkeypatch, tags={tag: said}, ahead=(tag,))
    assert _holds() is if_ahead
    _marks(monkeypatch, tags={tag: said})
    assert _holds() is if_not


def test_tags_of_unknown_names_deny_only_when_none_holds_the_merge(monkeypatch):
    tags = {"js-1.0.1": "", "py-1.0.1": ""}
    _marks(monkeypatch, tags=tags, ahead=("js-1.0.1",))
    assert _holds() is None
    _marks(monkeypatch, tags=tags)
    assert _holds() is False


def test_the_nearest_name_decides_and_all_its_tags_must_hold_the_merge(monkeypatch):
    tags = {"v1.0.1": "1.0.1", "lib-sub-v1.0.1": "1.0.1", "x-v1.0.1": "1.0.1"}
    calls = _marks(monkeypatch, tags=tags, ahead=("v1.0.1", "x-v1.0.1"))
    assert _holds() is False
    assert sum("/compare/" in call for call in calls) == 1
    tags = {"lib-sub-v1.0.1": "1.0.1", "lib-sub@1.0.1": "1.0.1"}
    _marks(monkeypatch, tags=tags, ahead=("lib-sub@1.0.1",))
    assert _holds() is False


def test_without_a_tag_the_oldest_bump_of_the_package_decides(monkeypatch):
    commits = (
        ("later", "lib.sub version 1.0.1, again"),
        ("bump", "**CI** lib-sub version 1.0.1 [skip ci]"),
        ("other", "Bump requests from 1.0.0 to 1.0.1"),
    )
    calls = _marks(monkeypatch, commits=commits, ahead=("later", "bump"))
    assert _holds() is True
    assert len(calls) == 3  # the tags, the commits, one comparison
    _marks(monkeypatch, commits=commits, ahead=("later",))
    assert _holds() is False
    _marks(monkeypatch, commits=commits[2:], ahead=("other",))
    assert _holds() is None
    # An npm package's tag, of the same name, says less than the bump.
    _marks(
        monkeypatch, tags={"lib-sub@1.0.1": "0.3.0"}, commits=commits, ahead=("bump",)
    )
    assert _holds() is True


def test_many_tags_are_read_fifty_at_a_time(monkeypatch):
    tags = {f"x{i}-1.0.1": "0.9.0" for i in range(60)}
    calls = _marks(monkeypatch, tags={**tags, "py-1.0.1": "1.0.1"})
    assert _holds() is False
    assert calls.count("graphql") == 61 + 2  # a page a tag here, then two of files


PASSED_OVER = (
    " (0.3.81 is out, but reads as a fix of an older line: if it holds the change, "
    "write (landed) after the reference)"
)


@pytest.mark.parametrize("tagged", [True, False])
def test_a_release_of_an_older_line_does_not_hold_the_change(monkeypatch, tagged):
    """Gates #130 as langchain-core 0.3.81 showed it: out an hour after a merge that
    1.2.6, days later, was the first to contain. With tags, and with no mark at all."""
    tags = {"lib-sub==0.3.81": "0.3.81", "lib-sub==1.2.6": "1.2.6"} if tagged else {}
    _marks(monkeypatch, tags=tags, ahead=("lib-sub==1.2.6",))
    uploads = [("0.3.80", -900), ("1.2.5", -50), ("0.3.81", 1)]
    for later, expected in [
        ([], Unreleased("Lib_Sub" + ("" if tagged else PASSED_OVER))),
        ([("1.2.6", 9 * 24)], "Lib_Sub@1.2.6"),
    ]:
        answer = ask(
            ["py/lib.sub/core.py"],
            manifests={"py/lib.sub/pyproject.toml": _pyproject("Lib_Sub")},
            on_npm={},
            on_pypi={"Lib_Sub": pypi(*uploads, *later)},
            python_contains=None,  # the default, over `_marks`
        )
        assert answer == (expected, 0)


@pytest.mark.parametrize("restarted", [-48, 2])
def test_a_package_that_starts_its_numbers_again_is_not_held_for_ever(restarted):
    uploads = [("2024.1", -24 * 90), ("1.0.0", restarted), ("1.0.1", 3)]
    answer, _ = ask(
        ["py/sub/a.py"],
        manifests=IN_FOLDERS,
        on_npm={},
        on_pypi={"lib-sub": pypi(*uploads)},
    )
    assert answer == ("lib-sub@1.0.0" if restarted > 0 else "lib-sub@1.0.1")


def test_a_subpackage_that_has_not_published_for_long_says_what_to_do():
    on_pypi = {"lib-sub": pypi(("0.1.0", -24 * 90))}
    answer, _ = ask(["py/sub/a.py"], manifests=IN_FOLDERS, on_npm={}, on_pypi=on_pypi)
    assert answer.what.startswith("lib-sub (last on PyPI on 2026-03-03: ")


# --- which package a file belongs to ------------------------------------------------


def test_an_npm_only_change_is_judged_by_npm_not_by_the_python_release():
    old = {"lib-js": npm(("1.0.0", -5))}
    answer, asked = ask(["js/src/a.ts"], manifests=BESIDE, on_npm=old)
    assert answer == Unreleased("lib-js") and not asked  # PyPI's 1.0.1 says nothing
    new = {"lib-js": npm(("1.0.0", -5), ("1.1.0", 3))}
    assert ask(["js/src/a.ts"], manifests=BESIDE, on_npm=new) == ("lib-js@1.1.0", 0)


def test_a_python_only_change_is_judged_as_before():
    on_npm = {"lib-js": npm(("1.0.0", -5))}
    assert ask(["lib/core.py"], manifests=BESIDE, on_npm=on_npm) == ("1.0.1", 1)
    for answer in (None, False, True):
        assert ask(
            ["lib/core.py"], manifests=BESIDE, on_npm=on_npm, elsewhere=answer
        ) == (answer, 1)


def test_a_change_to_both_waits_for_both():
    files = ["js/src/a.ts", "lib/core.py"]
    out = {"lib-js": npm(("1.1.0", 3))}
    not_out = {"lib-js": npm(("1.0.0", -5))}
    answer, _ = ask(files, manifests=BESIDE, on_npm=out)
    assert answer == "1.0.1, lib-js@1.1.0"
    answer, _ = ask(files, manifests=BESIDE, on_npm=not_out)
    assert answer == Unreleased("lib-js")
    answer, _ = ask(files, manifests=BESIDE, on_npm=out, elsewhere=False)
    assert answer == Unreleased("the rest of the repository")


def test_a_repository_with_no_npm_package_is_asked_nothing_more():
    def never(*args):
        raise AssertionError("not to be asked")

    answer = package_release(
        LIB,
        "sha12",
        files_of=lambda ref: ["a.py"],
        manifests_of=lambda repo, at, files: ["pyproject.toml", "sub/setup.py"],
        read_file_at=never,
        npm_registry_of=never,
        npm_contains=never,
        commit_time=never,
        elsewhere=lambda ref, sha: "2.0",
    )
    assert answer == "2.0"


@pytest.mark.parametrize(
    "app",
    [
        '{"name": "app", "private": true}',
        '{"name": "never-published"}',
        '{"name": "strangers"}',
        '{"name": "homeless"}',
        "{}",
        "{ not json",
    ],
)
def test_an_app_that_npm_does_not_publish_counts_for_the_package_holding_it(app):
    manifests = {"pyproject.toml": "[project]", "frontend/package.json": app}
    on_npm = {
        "app": npm(("9.0.0", 1)),
        "strangers": npm(("9.0.0", 1), homes=("https://github.com/x/y",)),
        "homeless": npm(("9.0.0", 1), homes=()),
    }
    assert ask(["frontend/a.ts"], manifests=manifests, on_npm=on_npm) == ("1.0.1", 1)
    inside = {"package.json": "lib-js", "examples/package.json": app}
    on_npm["lib-js"] = npm(("1.1.0", 1))
    answer = ask(["examples/a.ts"], manifests=inside, on_npm=on_npm)
    assert answer == ("lib-js@1.1.0", 0)


WORKSPACE = {
    "package.json": '{"name": "root", "private": true}',
    "packages/a/package.json": "@o/a",
    "packages/ab/package.json": "@o/ab",
    "apps/site/package.json": '{"name": "site", "private": true}',
}


def test_each_package_of_a_workspace_is_judged_on_its_own():
    on_npm = {"@o/a": npm(("1.1.0", 1)), "@o/ab": npm(("1.0.0", -1), homes=())}
    workspace = dict(manifests=WORKSPACE, on_npm=on_npm, elsewhere=None)
    assert ask(["packages/a/x.ts"], **workspace) == ("@o/a@1.1.0", 0)
    assert ask(["packages/ab/x.ts"], **workspace) == (Unreleased("@o/ab"), 0)
    both = ["packages/a/x.ts", "packages/ab/x.ts"]
    assert ask(both, **workspace) == (Unreleased("@o/ab"), 0)


def test_files_outside_any_package_hold_nothing_back_unless_they_are_all_there_is():
    on_npm = {"@o/a": npm(("1.1.0", 1))}
    loose = ["pnpm-lock.yaml", ".github/workflows/ci.yml"]
    workspace = dict(manifests=WORKSPACE, on_npm=on_npm, elsewhere=False)
    assert ask(["packages/a/x.ts", *loose], **workspace) == ("@o/a@1.1.0", 0)
    assert ask(loose, **workspace) == (False, 1)


def test_a_private_package_no_published_one_holds_is_asked_elsewhere_too():
    on_npm = {"@o/a": npm(("1.1.0", 1))}
    files = ["packages/a/x.ts", "apps/site/page.ts"]
    asked = ask(files, manifests=WORKSPACE, on_npm=on_npm, elsewhere=False)
    assert asked == (Unreleased("the rest of the repository"), 1)
    asked = ask(files, manifests=WORKSPACE, on_npm=on_npm, elsewhere=None)
    assert asked == ("@o/a@1.1.0", 1)  # makes no releases: nothing to wait for


# --- a private npm package, inside the published ones that bundle it -------------------


def _part(name, *, private=True, **said):
    return json.dumps({"name": name, "private": private, **said})


def _with_core(**said):
    """A workspace whose private ``@o/core`` is in ``@o/a``, as ``said``, not in ``@o/ab``."""
    core = {"packages/core/package.json": _part("@o/core")}
    holder = {"packages/a/package.json": _part("@o/a", private=False, **said)}
    return {**WORKSPACE, **core, **holder}


CORE = ["packages/core/x.ts"]
OUT = {"@o/a": npm(("1.1.0", 1)), "@o/ab": npm(("1.0.0", -1))}
NOT_OUT = {**OUT, "@o/a": npm(("1.0.0", -1))}


@pytest.mark.parametrize(
    "said",
    [
        {"devDependencies": {"@o/core": "workspace:*"}},
        {"dependencies": {"@o/core": "^1"}, "bundleDependencies": ["@o/core"]},
        {"devDependencies": {"core": "workspace:@o/core@*"}},
    ],
)
def test_a_private_package_waits_for_the_published_one_that_bundles_it(said):
    asked = dict(manifests=_with_core(**said), elsewhere=None)
    assert ask(CORE, **asked, on_npm=OUT) == ("@o/a@1.1.0", 0)
    answer, times = ask(CORE, **asked, on_npm=NOT_OUT)
    assert not answer and times == 0
    assert answer.what.startswith("@o/a (it depends on @o/core, which is private")
    assert "write (landed) after the reference" in answer.what


def test_a_private_package_is_followed_through_private_ones_and_round_a_cycle():
    needs_core = {"dependencies": {"@o/core": "*", "@o/mid": "*"}}
    manifests = {
        **_with_core(devDependencies={"@o/mid": "*"}),
        "packages/mid/package.json": _part("@o/mid", **needs_core),
        "packages/core/package.json": _part("@o/core", dependencies={"@o/mid": "*"}),
        "apps/site/package.json": _part("site", **needs_core),
    }
    asked = dict(manifests=manifests, elsewhere=None)
    assert ask(CORE, **asked, on_npm=OUT) == ("@o/a@1.1.0", 0)
    assert not ask(CORE, **asked, on_npm=NOT_OUT)[0]


def test_a_package_that_the_change_touched_too_is_named_without_a_way_out():
    asked = dict(manifests=_with_core(devDependencies={"@o/core": "*"}), on_npm=NOT_OUT)
    answer = ask([*CORE, "packages/a/x.ts"], **asked, elsewhere=None)
    assert answer == (Unreleased("@o/a"), 0)


@pytest.mark.parametrize(
    "manifests",
    [
        _with_core(),
        _with_core(peerDependencies={"@o/core": "*"}),
        _with_core(devDependencies=["@o/core"]),
        {
            **_with_core(),
            "apps/site/package.json": _part("s", dependencies={"@o/core": ""}),
        },
    ],
)
def test_a_private_package_that_nothing_published_bundles_is_judged_as_before(
    manifests,
):
    assert ask(CORE, manifests=manifests, on_npm=NOT_OUT, elsewhere=None) == (None, 1)
    asked = ask(CORE, manifests=manifests, on_npm=NOT_OUT, elsewhere="v2")
    assert asked == ("v2", 1)


@pytest.mark.parametrize("name", ["@o/eslint-config", "eslint-config-o", "@o/tsconfig"])
def test_the_settings_of_a_tool_are_in_no_release(name):
    manifests = {
        **_with_core(devDependencies={name: "workspace:*"}),
        "packages/core/package.json": _part(name),
    }
    assert ask(CORE, manifests=manifests, on_npm=NOT_OUT, elsewhere=None) == (None, 1)


def test_a_file_belongs_to_the_nearest_package_with_a_name():
    manifests = {
        **_with_core(devDependencies={"@o/core": "*"}),
        "packages/core/cjs/package.json": '{"type": "commonjs"}',
        "packages/core/py/pyproject.toml": "[project]",
        "packages/core/open/package.json": _part("app", private=False),
    }
    asked = dict(manifests=manifests, on_npm=OUT, elsewhere=None)
    assert ask(["packages/core/cjs/x.js"], **asked) == ("@o/a@1.1.0", 0)
    assert ask(["packages/core/py/x.py"], **asked) == (None, 1)
    assert ask(["packages/core/open/x.ts"], **asked) == (None, 1)


def test_a_folder_that_holds_both_manifests_is_asked_both():
    both = {"pyproject.toml": "[project]", "package.json": "lib-js"}
    on_npm = {"lib-js": npm(("1.1.0", 1))}
    assert ask(["src/x"], manifests=both, on_npm=on_npm) == ("1.0.1, lib-js@1.1.0", 1)


_NEEDS = {"devDependencies": {"@o/core": "workspace:*"}}
_NEEDS_LIB = {"dependencies": {"lib": "^1"}}


@pytest.mark.parametrize(
    "beside",
    [
        {"pyproject.toml": "[project]"},
        {"Cargo.toml": ""},
        {"packages/core/Cargo.toml": ""},
        {"packages/core/pyproject.toml": "[project]"},
        {"package.json": _part("root-app", private=False)},
    ],
)
def test_what_else_the_change_is_part_of_is_still_asked(beside):
    asked = dict(manifests={**_with_core(**_NEEDS), **beside}, on_npm=OUT)
    if "packages/core/pyproject.toml" in beside or "packages/core/Cargo.toml" in beside:
        # The nearest manifest is not only npm's: what is bundled is judged all the same.
        assert not ask(CORE, **{**asked, "on_npm": NOT_OUT}, elsewhere="v2")[0]
    assert not ask(CORE, **asked, elsewhere=False)[0]
    assert ask(CORE, **asked, elsewhere="v2")[0] == "v2, @o/a@1.1.0"


@pytest.mark.parametrize(
    "private",
    [
        {"package.json": _part("lib")},  # the root: a lock file would ask for @o/a
        {"fixtures/lib/package.json": _part("lib")},
        {"fixtures/lib/package.json": _part("lib", version="0.0.0")},
    ],
)
def test_a_name_that_is_not_only_the_private_package_s_is_not_followed(private):
    public = {} if "0.0.0" in str(private) else {"packages/lib/package.json": "lib"}
    manifests = {
        **WORKSPACE,
        **private,
        **public,
        "packages/a/package.json": _part("@o/a", private=False, **_NEEDS_LIB),
    }
    on_npm = {**NOT_OUT, "lib": npm(("1.1.0", 1))}
    changed = ["pnpm-lock.yaml", "fixtures/lib/x.ts"]
    answer = ask(changed, manifests=manifests, on_npm=on_npm, elsewhere=None)
    assert answer == (None, 1)


def test_a_dependent_that_npm_does_not_know_is_not_waited_for():
    demo = {"examples/demo/package.json": _part("demo", private=False, **_NEEDS)}
    asked = dict(manifests={**_with_core(**_NEEDS), **demo}, on_npm=OUT)
    assert ask(CORE, **asked, elsewhere="v2", needs=depends.RELEASED) == (
        "@o/a@1.1.0",
        0,
    )


def test_a_package_that_is_not_published_is_followed_though_it_does_not_say_private():
    mid = {"packages/mid/package.json": _part("@o/mid", private=False, **_NEEDS)}
    manifests = {**_with_core(devDependencies={"@o/mid": "*"}), **mid}
    asked = dict(manifests=manifests, elsewhere=None)
    assert ask(CORE, **asked, on_npm=OUT) == ("@o/a@1.1.0", 0)
    assert not ask(CORE, **asked, on_npm=NOT_OUT)[0]


@pytest.mark.parametrize(
    "said",
    [
        {"devDependencies": {"core": "link:../core"}},
        {"devDependencies": {"core": "file:../core"}},
        {"devDependencies": {"core": "workspace:../core"}},
        {"devDependencies": {"core": "npm:@o/core"}},
        {"dependencies": {"@o/core": ">=0.9 <3"}},
    ],
)
def test_a_dependency_is_seen_however_it_is_written(said):
    asked = dict(manifests=_with_core(**said), elsewhere=None)
    assert not ask(CORE, **asked, on_npm=NOT_OUT)[0]


@pytest.mark.parametrize(
    "name, said, waits",
    [
        ("@o/eslint-utils", {"devDependencies": {"@o/eslint-utils": "*"}}, True),
        ("@o/ts-config-loader", {"devDependencies": {"@o/ts-config-loader": "*"}}, True),
        ("@o/eslint-config", {"dependencies": {"@o/eslint-config": "*"}}, True),
        ("@o/eslint-config", {"devDependencies": {"@o/eslint-config": "*"}}, False),
    ],
)
def test_only_the_settings_of_a_tool_that_builds_are_left_out(name, said, waits):
    manifests = {**_with_core(**said), "packages/core/package.json": _part(name)}
    answer, _ = ask(CORE, manifests=manifests, on_npm=NOT_OUT, elsewhere=None)
    assert (answer is not None) == waits


def test_settings_do_not_link_a_private_package_to_a_published_one():
    config = {"packages/config/package.json": _part("@o/eslint-config", **_NEEDS)}
    manifests = {**_with_core(devDependencies={"@o/eslint-config": "*"}), **config}
    assert ask(CORE, manifests=manifests, on_npm=NOT_OUT, elsewhere=None) == (None, 1)


@pytest.mark.parametrize(
    "said",
    [
        "file:../core/dist",
        "link:../core/dist",
        "file:../../dist/core",
        "workspace:packages/core",
        "workspace:./packages/core",
    ],
)
def test_a_path_to_what_a_package_builds_is_that_package(said):
    asked = dict(manifests=_with_core(devDependencies={"@o/core": said}), elsewhere=None)
    assert not ask(CORE, **asked, on_npm=NOT_OUT)[0]


def test_a_path_to_another_package_is_not_this_one():
    holder = _with_core(devDependencies={"@o/core": "file:../ab"})
    assert ask(CORE, manifests=holder, on_npm=NOT_OUT, elsewhere=None) == (None, 1)


def test_a_package_that_goes_to_another_registry_is_still_asked_elsewhere():
    there = {"publishConfig": {"registry": "https://npm.pkg.github.com"}}
    other = {"packages/g/package.json": _part("@o/g", private=False, **_NEEDS, **there)}
    asked = dict(manifests={**_with_core(**_NEEDS), **other}, on_npm=OUT)
    assert not ask(CORE, **asked, elsewhere=False)[0]
    assert ask(CORE, **asked, elsewhere="v2")[0] == "v2, @o/a@1.1.0"


def test_a_copy_of_the_name_that_is_not_published_does_not_end_the_wait():
    copy = {"packages/core/dist/package.json": _part("@o/core", private=False)}
    asked = dict(manifests={**_with_core(**_NEEDS), **copy}, elsewhere=None)
    assert not ask(CORE, **asked, on_npm=NOT_OUT)[0]


def test_npm_is_asked_once_for_each_name():
    asked, on_npm = [], {f"@o/p{i}": npm(("1.1.0", 1)) for i in range(5)}
    private = [f"@o/c{i}" for i in range(3)]
    needs = {"dependencies": dict.fromkeys(private, "*")}
    manifests = {
        **{f"p/{n[-1]}/package.json": _part(n, private=False, **needs) for n in on_npm},
        **{f"c/{n[-1]}/package.json": _part(n, **needs) for n in private},
    }

    class Counted(dict):
        def get(self, name):
            asked.append(name)
            return super().get(name)

    changed = [f"c/{i}/x.ts" for i in range(3)]
    answer, _ = ask(changed, manifests=manifests, on_npm=Counted(on_npm), elsewhere=None)
    assert answer and sorted(asked) == sorted(on_npm)


def test_a_fixture_that_is_not_text_says_nothing(monkeypatch):
    def graphql(query, **_):
        return {"repository": {"t0": {"text": None, "isBinary": True}, "t1": None}}

    monkeypatch.setattr(depends, "_graphql", graphql)
    read = releases.gh_read_file_at.many("o/lib", ["a", "b"], "sha")
    assert read == {"a": "", "b": None}
    assert releases.gh_texts_at("o/lib", "a", ["v1", "v2"]) == {"v1": None, "v2": None}


def test_the_manifests_are_read_together_when_the_reader_can():
    manifests, read, calls = _with_core(**_NEEDS), [], []
    texts = {
        p: t if t[:1] == "{" else json.dumps({"name": t}) for p, t in manifests.items()
    }

    def one(repo, path, at):
        read.append(path)
        return texts.get(path)

    def many(repo, paths, at):
        calls.append(paths)
        return {path: texts[path] for path in paths}

    one.many = many
    answer = package_release(
        ChangeRef("o/lib", 12),
        "sha12",
        files_of=lambda ref: CORE,
        manifests_of=lambda repo, at, files: list(manifests),
        read_file_at=one,
        npm_registry_of=OUT.get,
        npm_contains=lambda *a: None,
        commit_time=lambda repo, sha: MERGED,
        elsewhere=lambda ref, sha: None,
        now=lambda: MERGED + timedelta(days=1),
    )
    assert answer == "@o/a@1.1.0" and len(calls) == 1
    assert "packages/ab/package.json" not in read


# --- which version contains the merge -----------------------------------------------


def test_a_version_built_before_the_merge_and_published_after_it_does_not_count():
    on_npm = {"lib-js": npm(("1.0.1", 1), ("1.0.2", 5))}
    built = {"1.0.1": False, "1.0.2": True}
    answer, _ = ask(
        ["js/a.ts"],
        manifests=BESIDE,
        on_npm=on_npm,
        contains=lambda ref, sha, package, version: built[version],
    )
    assert answer == "lib-js@1.0.2"


@pytest.mark.parametrize(
    "built_from, commits, tags, expected",
    [
        (["att", "head"], {"att": False, "head": True}, {}, False),
        (["att", "head"], {"att": True, "head": False}, {}, False),  # another checkout
        (["gone", "head"], {"head": True}, {}, True),  # a commit never pushed
        ([], {"@o/a@1.1.0": True, "v1.1.0": False}, {}, True),  # the package's own tag
        ([], {"v1.1.0": True}, {"v1.1.0": "1.1.0"}, True),
        ([], {"v1.1.0": True}, {"v1.1.0": "0.3.0"}, None),  # another package's tag
        ([], {"1.1.0": False}, {"1.1.0": "1.1.0"}, False),
        ([], {"v1.1.0": False}, {"v1.1.0": "0.0.0-development"}, False),
        ([], {"v1.1.0": True}, {"v1.1.0": "0.0.0"}, None),
        ([], {"v1.1.0": False}, {"v1.1.0": None}, False),  # no version field
        ([], {}, {}, None),
    ],
)
def test_the_commit_of_a_version(monkeypatch, built_from, commits, tags, expected):
    """``commits``: ref -> contains the merge; ``tags``: tag -> the version its
    package.json says."""
    monkeypatch.setattr(releases, "npm_built_from", lambda name, version: built_from)
    monkeypatch.setattr(
        depends, "_is_ahead", lambda repo, base, head: commits.get(head)
    )
    monkeypatch.setattr(
        releases,
        "gh_read_file_at",
        lambda repo, path, at: (
            json.dumps({"version": tags[at]})
            if path == "packages/a/package.json" and at in tags
            else None
        ),
    )
    package = NpmPackage("@o/a", "packages/a", npm())
    assert releases.gh_npm_contains(LIB, "sha12", package, "1.1.0") is expected


# --- what GitHub and npm answer -----------------------------------------------------


def test_a_renamed_file_counts_under_both_names_and_is_read_once(monkeypatch):
    calls = []
    out = '["js/b.ts","lib/a.py"]\n["README.md"]\n'
    monkeypatch.setattr(depends, "_gh", lambda *args: calls.append(args) or out)
    assert releases.gh_files(LIB) == ("js/b.ts", "lib/a.py", "README.md")
    releases.gh_files(ChangeRef("O/Lib", 12, "released"))
    assert len(calls) == 1


def test_a_list_github_cut_short_is_not_taken_for_the_whole(monkeypatch):
    many = "".join(f'["f{i}"]\n' for i in range(releases.MAX_LISTED_FILES))
    monkeypatch.setattr(depends, "_gh", lambda *args: many)
    assert releases.gh_files(LIB) is None
    monkeypatch.setattr(depends, "_gh", lambda *args: '{"truncated":true,"paths":[]}')
    with pytest.raises(CapabilityError, match="landed"):
        releases.gh_manifests("o/lib", "sha12")


def test_a_repository_too_large_to_list_is_looked_at_folder_by_folder(monkeypatch):
    folders = {
        "": ["js", "pyproject.toml", "README.md"],
        "js": ["package.json", "src"],
        "js/src": ["a.ts"],
    }
    calls = []

    def gh(*args):
        calls.append(args[1])
        if "/git/trees/" in args[1]:
            return '{"truncated":true,"paths":["other/package.json"]}'
        folder = args[1].split("/contents/")[1].split("?ref=")[0]
        if folder not in folders:
            raise CapabilityError("`gh api x` failed: gh: Not Found (HTTP 404)")
        return json.dumps(folders[folder])

    monkeypatch.setattr(depends, "_gh", gh)
    for _ in range(2):  # and once only
        found = releases.gh_manifests("o/lib", SHA, ("js/src/a.ts", "gone/b.py"))
        assert found == ("pyproject.toml", "js/package.json")
    assert len(calls) == 5


OTHER_ROOTS = ["Cargo.toml", "go.mod", "setup.py", "core/Cargo.toml"]


@pytest.mark.parametrize("needs", [None, "released"])
@pytest.mark.parametrize("manifest", OTHER_ROOTS)
def test_code_in_another_language_waits_for_its_own_release(manifest, needs):
    """lib-js is out, the crate beside it is not."""
    manifests = {manifest: "{}", "js/package.json": "lib-js"}
    on_npm = {"lib-js": npm(("1.1.0", 1))}
    asked = dict(manifests=manifests, on_npm=on_npm, elsewhere=False, needs=needs)
    waits = Unreleased("the rest of the repository")
    assert ask(["core/src/lib.rs", "js/index.ts"], **asked) == (waits, 1)
    assert ask(["js/index.ts"], **asked) == ("lib-js@1.1.0", 0)


def test_native_code_inside_an_npm_package_is_that_package_s():
    manifests = {"packages/a/package.json": "@o/a", "packages/a/native/Cargo.toml": ""}
    asked = dict(manifests=manifests, on_npm={"@o/a": npm(("1.1.0", 1))})
    assert ask(["packages/a/native/lib.rs"], **asked) == ("@o/a@1.1.0", 0)


def test_a_root_package_judged_by_the_tags_is_not_dropped_beside_another():
    config = {"registry": "https://npm.pkg.github.com"}
    root = json.dumps({"name": "@o/lib", "publishConfig": config})
    manifests = {"package.json": root, "sdk/package.json": "sdk"}
    asked = dict(manifests=manifests, on_npm={"sdk": npm(("1.1.0", 1))})
    for needs in (None, "released"):
        answer, _ = ask(["src/x.ts", "sdk/y.ts"], **asked, elsewhere=False, needs=needs)
        assert answer == Unreleased("the rest of the repository")


def test_a_change_too_large_to_list_counts_as_touching_every_package():
    on_npm = {"lib-js": npm(("1.0.0", -5))}
    assert ask(None, manifests=BESIDE, on_npm=on_npm) == (Unreleased("lib-js"), 1)
    private = {**BESIDE, "js/package.json": '{"name": "docs", "private": true}'}
    assert ask(None, manifests=private, on_npm={}) == ("1.0.1", 1)


def test_asked_for_a_release_a_package_that_makes_none_is_not_passed_over():
    """@o/new is not on npm: beside a released @o/a it must not read as released."""
    manifests = {**WORKSPACE, "packages/new/package.json": "@o/new"}
    files = ["packages/a/x.ts", "packages/new/x.ts"]
    asked = dict(
        manifests=manifests, on_npm={"@o/a": npm(("1.1.0", 1))}, elsewhere=None
    )
    waits = Unreleased("@o/new" + NEVER)
    assert ask(files, **asked) == ("@o/a@1.1.0", 1)
    for elsewhere in (None, "@o/a@1.1.0"):  # a tag of another package says nothing
        asked["elsewhere"] = elsewhere
        assert ask(files, **asked, needs="released") == (waits, 0)
        assert ask(files[1:], **asked, needs="released") == (waits, 0)


def test_the_tooling_of_a_python_package_is_not_a_package_to_wait_for():
    manifests = {"pyproject.toml": "[project]", "package.json": "lib-tooling"}
    answer = ask(["lib/core.py"], manifests=manifests, on_npm={}, needs="released")
    assert answer == ("1.0.1", 1)


def test_a_private_part_has_no_release_to_wait_for():
    private = {**WORKSPACE, "examples/x/package.json": '{"name": "x", "private": true}'}
    files = ["packages/a/x.ts", "examples/x/i.ts"]
    asked = dict(manifests=private, on_npm={"@o/a": npm(("1.1.0", 1))})
    for needs in (None, "released"):
        answer, _ = ask(files, **asked, elsewhere=None, needs=needs)
        assert answer == "@o/a@1.1.0"
    assert ask(files, **asked, elsewhere=False)[0] == Unreleased(
        "the rest of the repository"
    )


@pytest.mark.parametrize(
    "config", [{"registry": "https://npm.pkg.github.com"}, {"access": "restricted"}]
)
@pytest.mark.parametrize("needs", [None, "released"])
def test_a_package_for_another_registry_is_judged_by_the_tags(config, needs):
    text = json.dumps({"name": "@o/js", "publishConfig": config})
    asked = dict(manifests={"js/package.json": text}, on_npm={}, elsewhere="v2.0.0")
    assert ask(["js/a.ts"], **asked, needs=needs) == ("v2.0.0", 1)


def test_a_listed_manifest_that_cannot_be_read_is_not_an_app():
    with pytest.raises(CapabilityError, match="js/package.json"):
        package_release(
            LIB,
            "sha12",
            files_of=lambda ref: ["js/a.ts"],
            manifests_of=lambda repo, at, files: list(BESIDE),
            read_file_at=lambda repo, path, at: None,
        )


def test_a_file_missing_at_a_commit_is_asked_for_again(monkeypatch):
    answers = iter([None, "text"])
    monkeypatch.setattr(depends, "gh_read_file", lambda *a, at: next(answers))
    assert [releases.gh_read_file_at("o/lib", "x", SHA) for _ in range(3)] == [
        None,
        "text",
        "text",
    ]


def test_a_package_npm_has_not_seen_for_long_waits_and_says_what_to_do():
    on_npm = {"lib-js": npm(("1.0.0", -24 * 700))}
    answer, asked = ask(["js/a.ts"], manifests=BESIDE, on_npm=on_npm)
    assert answer.what.startswith("lib-js (last on npm on 2024-07-01")
    assert "(landed)" in answer.what and not asked
    lately = {"lib-js": npm(("1.0.0", -24 * 10))}
    asked = dict(manifests=BESIDE, on_npm=lately)
    assert ask(["js/a.ts"], **asked)[0] == Unreleased("lib-js")
    assert "(landed)" in ask(["js/a.ts"], **asked, now=45)[0].what


def test_a_name_npm_ties_to_no_repository_is_not_guessed_when_meant_for_npm():
    meant = '{"name": "lib-js", "publishConfig": {}, "version": "1.0.0"}'
    ours = '{"name": "lib-js", "publishConfig": {"access": "public"}}'
    on_npm = {"lib-js": npm(("1.0.0", 1), homes=())}
    asked = dict(on_npm=on_npm)
    assert ask(
        ["js/a.ts"], manifests={**BESIDE, "js/package.json": meant}, **asked
    ) == ("1.0.1", 1)
    for homes in ((), ("github.com/old/lib",)):
        asked["on_npm"] = {"lib-js": npm(("1.0.0", 1), homes=homes)}
        with pytest.raises(CapabilityError, match="lib-js"):
            ask(["js/a.ts"], manifests={**BESIDE, "js/package.json": ours}, **asked)


def test_a_package_that_names_an_old_address_of_the_repository_is_its_own():
    old = ("git+https://github.com/o/was.git",)
    on_npm = {"lib-js": npm(("1.1.0", 3), homes=old)}
    answer = ask(["js/a.ts"], manifests=BESIDE, on_npm=on_npm)
    assert answer == ("lib-js@1.1.0", 0)
    on_pypi = {"lib-sub": pypi(("0.1.1", 3), homes=old)}
    answer = ask(
        ["py/sub/a.py"], manifests=IN_FOLDERS, on_npm={}, on_pypi=on_pypi
    )
    assert answer == ("lib-sub@0.1.1", 0)


def test_a_package_taken_off_npm_is_not_a_published_one():
    on_npm = {"@o/js": npm(homes=())}
    manifests = {**BESIDE, "js/package.json": "@o/js"}
    assert ask(["js/a.ts"], manifests=manifests, on_npm=on_npm) == ("1.0.1", 1)


def test_a_package_meant_for_npm_waits_for_its_first_release():
    new = '{"name": "@o/new", "publishConfig": {"access": "public"}}'
    manifests = {"pyproject.toml": "[project]", "js/package.json": new}
    answer = ask(["js/a.ts"], manifests=manifests, on_npm={})
    assert answer == (Unreleased("@o/new" + NEVER), 0)
    first = {"@o/new": npm(("0.1.0", 2))}
    answer = ask(["js/a.ts"], manifests=manifests, on_npm=first)
    assert answer == ("@o/new@0.1.0", 0)


def _npm_answers(monkeypatch, answers):
    """``urlopen`` over ``{url: object | HTTP status}``."""

    def urlopen(url, timeout=None):
        answer = answers[url]
        if isinstance(answer, int):
            raise urllib.error.HTTPError(url, answer, "", {}, None)
        return io.StringIO(json.dumps(answer))

    monkeypatch.setattr("urllib.request.urlopen", urlopen)


def test_npm_registry_reads_versions_times_and_home(monkeypatch):
    url = "https://registry.npmjs.org/@o%2Fa"
    record = {
        "versions": {"1.0.0": {}, "2.0.0-beta.1": {}, "1.1.0+build-7": {}},
        "time": {
            "created": "2026-01-01T00:00:00.000Z",
            "0.9.0": "2026-01-01T00:00:00.000Z",  # unpublished since
            "1.0.0": "2026-05-01T10:00:00.000Z",
            "1.1.0+build-7": "2026-05-02T10:00:00.000Z",
            "2.0.0-beta.1": "2026-05-03T10:00:00.000Z",
        },
        "repository": {"type": "git", "url": "git@github.com:O/Lib.git"},
    }
    _npm_answers(monkeypatch, {url: record})
    registry = releases.npm_registry("@o/a")
    assert dict(registry.uploads) == {
        "1.0.0": datetime(2026, 5, 1, 10, tzinfo=timezone.utc),
        "1.1.0+build-7": datetime(2026, 5, 2, 10, tzinfo=timezone.utc),
    }
    assert depends.is_home_of(registry, "o/lib")
    here = {"o/lib": "o/lib", "o/li": "o/li"}.get  # neither has moved
    assert not depends.is_home_of(registry, "o/li", current_name=here)
    del record["versions"]["1.0.0"], record["versions"]["1.1.0+build-7"]
    only_beta = releases.npm_registry("@o/a")  # nothing else to install: it counts
    assert [version for version, _at in only_beta.uploads] == ["2.0.0-beta.1"]
    _npm_answers(monkeypatch, {url: 404})
    assert releases.npm_registry("@o/a") is None
    for broken in (503, [], {"versions": ["1.0.0"], "time": {"1.0.0": "soon"}}):
        _npm_answers(monkeypatch, {url: broken})
        with pytest.raises(CapabilityError):
            releases.npm_registry("@o/a")


@pytest.mark.parametrize(
    "record", [404, {"dist": "x"}, {"dist": {"attestations": ["x"]}}]
)
def test_a_version_npm_lists_but_does_not_describe_is_not_no_evidence(
    monkeypatch, record
):
    _npm_answers(monkeypatch, {"https://registry.npmjs.org/lib-js/1.1.0": record})
    with pytest.raises(CapabilityError):
        releases.npm_built_from("lib-js", "1.1.0")


def test_a_git_head_that_is_no_text_is_left_out(monkeypatch):
    odd = {"https://registry.npmjs.org/lib-js/1.1.0": {"gitHead": {"sha": "x"}}}
    _npm_answers(monkeypatch, odd)
    assert releases.npm_built_from("lib-js", "1.1.0") == ()


def _attestation(kind, predicate):
    payload = base64.b64encode(json.dumps({"predicate": predicate}).encode()).decode()
    return {
        "predicateType": kind,
        "bundle": {"dsseEnvelope": {"payload": payload}},
    }


def test_the_attested_commit_comes_before_git_head(monkeypatch):
    url = "https://registry.npmjs.org/lib-js/1.1.0"
    attested = "https://registry.npmjs.org/-/npm/v1/attestations/lib-js@1.1.0"
    v1 = {
        "buildDefinition": {
            "resolvedDependencies": [{"digest": {"gitCommit": "attested"}}]
        }
    }
    v02 = {"materials": [{"digest": {"sha1": "older"}}]}
    _npm_answers(
        monkeypatch,
        {
            url: {"gitHead": "head", "dist": {"attestations": {"url": attested}}},
            attested: {
                "attestations": [
                    _attestation("https://github.com/npm/attestation/publish", {}),
                    _attestation("https://slsa.dev/provenance/v1", v1),
                    _attestation("https://slsa.dev/provenance/v0.2", v02),
                    {"predicateType": "https://slsa.dev/provenance/v9"},
                ]
            },
        },
    )
    assert releases.npm_built_from("lib-js", "1.1.0") == ("attested", "older", "head")


# --- through the dependency's state -------------------------------------------------


@pytest.mark.parametrize(
    "answer, status, reason",
    [
        (Unreleased("lib-js"), WAITING, "landed, not yet in a release: lib-js"),
        (False, WAITING, "landed, not yet in a release"),
        ("lib-js@1.1.0", READY, "landed and released in lib-js@1.1.0"),
    ],
)
def test_the_state_names_what_is_still_to_be_released(answer, status, reason):
    merged = {"state": "MERGED", "merge_commit": "sha12"}
    state = dependency_state(
        LIB, state_of=lambda ref: merged, released=lambda ref, sha: answer
    )
    assert (state.status, state.reason) == (status, reason)
    json.dumps(state.to_jdict())


SHA = "a" * 40  # a merge commit
BUILT = "b" * 40  # the commit npm attests


def _world(monkeypatch, *, contains, tag_version=None, attested=True):
    """GitHub and npm for a repository with an npm package in ``js/``, behind the two
    functions that leave the process. Returns the list of calls to GitHub."""
    calls = []
    merged = datetime.now(timezone.utc) - timedelta(days=1)
    files = {"js/package.json": '{"name": "@o/js"}', "pyproject.toml": "[project]"}

    def gh(*args):
        path = args[2] if args[1] == "--paginate" else args[1]
        calls.append(path)
        jq = args[-1]
        if path == f"repos/o/lib/git/trees/{SHA}?recursive=1":
            assert "package[.]json|pyproject[.]toml|setup[.]py" in jq
            return json.dumps({"truncated": False, "paths": list(files)})
        if path.startswith("repos/o/lib/pulls/12/files?"):
            assert "--paginate" in args and ".previous_filename" in jq
            return '["js/src/a.ts"]\n'
        if "/contents/" in path:
            name, at = path.split("/contents/")[1].split("?ref=")
            text = files.get(name) if at == SHA else None
            if at == "v1.1.0" and tag_version:
                text = json.dumps({"version": tag_version})
            if text is not None:
                return base64.b64encode(text.encode()).decode()
        if path == f"repos/o/lib/commits/{SHA}":
            return merged.isoformat()
        if path.startswith(f"repos/o/lib/compare/{SHA}..."):
            head = path.split("...")[1].split("?")[0]
            if head in contains:
                return "ahead" if contains[head] else "behind"
        raise CapabilityError("`gh api x` failed: gh: Not Found (HTTP 404)")

    monkeypatch.setattr(depends, "_gh", gh)
    npm_url = "https://registry.npmjs.org/@o%2Fjs"
    source = {"resolvedDependencies": [{"digest": {"gitCommit": BUILT}}]}
    proof = _attestation("https://slsa.dev/provenance/v1", {"buildDefinition": source})
    _npm_answers(
        monkeypatch,
        {
            npm_url: {
                "versions": {"1.1.0": {}},
                "time": {"1.1.0": (merged + timedelta(hours=1)).isoformat()},
                "repository": {"url": "git+https://github.com/o/lib.git"},
            },
            f"{npm_url}/1.1.0": {
                "dist": {"attestations": {"url": "https://proof"}} if attested else {}
            },
            "https://proof": {"attestations": [proof]},
        },
    )
    return calls


def _state():
    merged = {"state": "MERGED", "merge_commit": SHA}
    return dependency_state(LIB, state_of=lambda ref: merged)


def test_the_whole_way_from_github_and_npm(monkeypatch):
    calls = _world(monkeypatch, contains={BUILT: True})
    assert _state().release == "@o/js@1.1.0"
    first = len(calls)
    assert _state().ready
    assert len(calls) == first + 1  # the merged commit is read once; the version again
    _world(monkeypatch, contains={BUILT: False})
    assert _state().reason == "landed, not yet in a release: @o/js"


def test_a_tag_pushed_after_the_first_look_is_seen_by_the_next(monkeypatch):
    _world(monkeypatch, contains={}, attested=False)
    assert _state().ready  # nothing says which commit made it: the time decides
    _world(monkeypatch, contains={"v1.1.0": False}, tag_version="1.1.0", attested=False)
    assert _state().status == WAITING


def test_an_unreadable_npm_makes_the_dependency_unknown(monkeypatch):
    _world(monkeypatch, contains={})
    _npm_answers(monkeypatch, {"https://registry.npmjs.org/@o%2Fjs": 503})
    state = _state()
    assert state.status == UNKNOWN and "npm answered 503" in state.reason


# --- rare cases of which release holds the merge ------------------------------------


@pytest.mark.parametrize("tag", ["lib-sub-2026.01.1", "v2026.1.01", "x-2026.01.01"])
def test_a_date_written_with_its_zeros_is_the_version_of_pypi(monkeypatch, tag):
    for ahead, expected in [((tag,), True), ((), False)]:
        _marks(monkeypatch, tags={tag: "2026.01.1"}, ahead=ahead)
        assert _holds("2026.1.1") is expected
    _marks(monkeypatch, tags={tag: "2026.01.1"}, ahead=(tag,))
    assert _holds("2026.1.11") is None
    commits = (("bump", "Bump version to 2026.01.1"),)
    _marks(monkeypatch, commits=commits, ahead=("bump",))
    assert _holds("2026.1.1") is True


def test_a_bump_that_was_reverted_before_the_release_does_not_decide(monkeypatch):
    subject = "Bump version to 1.0.1"
    commits = [
        ("again", subject),
        ("undo", f'Revert "{subject}"'),
        ("aborted", subject),
    ]
    _marks(monkeypatch, commits=commits, ahead=("again",))
    assert _holds() is True
    _marks(monkeypatch, commits=commits)
    assert _holds() is False
    # Reverted after the release, or the revert reverted: it is the release's still.
    _marks(monkeypatch, commits=commits[1:], ahead=("undo",))
    assert _holds() is False
    for again in (f'Revert "Revert "{subject}" (#7)" (#8)', f'Reapply "{subject}"'):
        commits[0] = ("again", again)
        _marks(monkeypatch, commits=commits, ahead=("again",))
        assert _holds() is True


def test_the_package_s_own_tag_may_be_the_eleventh_of_unknown_names(monkeypatch):
    tags = {f"x{i}-1.0.1": "" for i in range(12)}
    calls = _marks(monkeypatch, tags=tags, ahead=("x10-1.0.1",))
    assert _holds() is None
    assert sum("/compare/" in call for call in calls) == 11
    _marks(monkeypatch, tags=tags)
    assert _holds() is False
    monkeypatch.setattr(releases, "_MAX_UNKNOWN_TAGS", 10)
    _marks(monkeypatch, tags=tags, ahead=("x10-1.0.1",))
    assert _holds() is False  # it waits, rather than being released too early


def test_a_commit_about_the_notes_of_a_version_denies_and_never_confirms(monkeypatch):
    notes = ("notes", "Prepare 1.0.1 release notes")
    _marks(monkeypatch, commits=(notes,), ahead=("notes",))
    assert _holds() is None
    _marks(monkeypatch, commits=(notes,))
    assert _holds() is False
    bump = ("bump", "Bump version to 1.0.1")
    _marks(monkeypatch, commits=(bump, notes), ahead=("bump",))
    assert _holds() is True


@pytest.mark.parametrize("said, answer", [("1.0.1", True), ("0.3.0", None)])
def test_no_more_than_ten_tags_of_one_name_are_compared(monkeypatch, said, answer):
    seps = ("-", "_", ".", "/", "@", "=", "==", "--", "__", "-v", "_v", "@v")
    tags = {f"lib-sub{sep}1.0.1": said for sep in seps}
    calls = _marks(monkeypatch, tags=tags, ahead=tuple(tags))
    assert _holds() is answer
    assert sum("/compare/" in call for call in calls) == 10


def test_the_file_is_read_at_the_tag_and_not_at_a_branch_of_its_name(monkeypatch):
    asked = []

    def graphql(query, **_):
        asked.append(query)
        return {"repository": {}}

    monkeypatch.setattr(depends, "_graphql", graphql)
    releases.gh_texts_at("o/lib", "py/pyproject.toml", ["v1"])
    assert 'object(expression: "refs/tags/v1:py/pyproject.toml")' in asked[0]


@pytest.mark.parametrize("own", ["lib-sub_1.0.1", "Lib_Sub-v1.0.1", "Lib_Sub==1.0.1"])
@pytest.mark.parametrize("said", ["1.0.1", ""])
def test_among_very_many_tags_the_package_s_own_is_asked_for_by_name(
    monkeypatch, own, said
):
    tags = {**{f"x{i}-1.0.1": "" for i in range(20)}, own: said}
    calls = _marks(monkeypatch, tags=tags, total=1246)
    assert _holds() is False
    assert len(calls) == 4  # a page of tags, the names, the file, one comparison
    _marks(monkeypatch, tags=tags, ahead=(own,), total=1246)
    assert _holds() is True
    # Written as nobody would guess, it still counts before a release is ruled in.
    tags["LIB-SUB==1.0.1"] = said
    _marks(monkeypatch, tags=tags, ahead=(own,), total=1246)
    assert _holds() is False


def test_the_names_are_asked_for_once_and_in_each_spelling_of_a_date(monkeypatch):
    tags = {"x-2026.1.3": "0.9.0", "x-2026.01.03": "0.9.0"}
    calls = _marks(monkeypatch, tags={**tags, "lib-sub-2026.01.03": "0.3"}, total=999)
    assert _holds("2026.1.3") is False
    # Four spellings, the names and their file; then a file, the commits, a comparison.
    assert len(calls) <= 4 + 2 + 2 + 1 + 1 + 2
    calls = _marks(monkeypatch, tags={**tags, "lib-sub-2026.01.03": ""}, total=999)
    assert _holds("2026.1.3") is False and len(calls) == 4
    assert "totalCount" in releases._TAGS


def test_among_very_many_tags_all_are_read_when_none_has_its_name(monkeypatch):
    tags = {**{f"x{i}-1.0.1": "0.9.0" for i in range(20)}, "odd-v1.0.1": "1.0.1"}
    _marks(monkeypatch, tags=tags, total=1246)
    assert _holds() is False
    # So they are when the file at the tag of its name says another version.
    _marks(
        monkeypatch,
        tags={**tags, "lib-sub-1.0.1": "0.3.0"},
        ahead=("odd-v1.0.1",),
        total=1246,
    )
    assert _holds() is True


SIBLING = (
    "Lib_Sub (1.0.1 is out, but a tag of that number does not hold the change; without "
    "the package's name, it may be another's: if the release does hold it, write (landed) "
    "after the reference)"
)


@pytest.mark.parametrize(
    "tags, what",
    [
        ({"sib-1.0.1": ""}, SIBLING),
        ({"v1.0.1": ""}, SIBLING),
        ({"lib-sub-1.0.1": ""}, "Lib_Sub"),  # its own: nothing to add
        ({"lib-sub-1.0.1": "0.3.0", "sib-1.0.1": ""}, "Lib_Sub"),
        ({"py-lib-sub-1.0.1": "", "v1.0.1": ""}, "Lib_Sub"),
        ({"v1.0.1": "", "sib-1.0.1": "", "ahead": "sib-1.0.1"}, SIBLING),
        ({"v1.0.1": "", "sib-1.0.1": "", "ahead": "v1.0.1"}, SIBLING),
        # One that has its name, and holds the change, is not passed over in silence.
        ({"lib-sub-1.0.1": None, "v1.0.1": "", "ahead": "lib-sub-1.0.1"}, "Lib_Sub"),
        ({"lib-sub-1.0.1": None, "s-1.0.1": "", "ahead": "lib-sub-1.0.1"}, "Lib_Sub"),
    ],
)
def test_a_wait_for_the_tags_of_a_sibling_says_how_to_go_on(monkeypatch, tags, what):
    """At once, and not when it has lasted for a month."""
    tags = dict(tags)
    _marks(monkeypatch, ahead=(tags.pop("ahead", None),), tags=tags)
    manifests = {"py/lib.sub/pyproject.toml": _pyproject("Lib_Sub")}
    answer = package_release(
        LIB,
        SHA,
        files_of=lambda ref: ["py/lib.sub/x.py"],
        manifests_of=lambda repo, at, files: list(manifests),
        read_file_at=lambda repo, path, at: manifests.get(path),
        pypi_registry_of={"Lib_Sub": pypi(("1.0.1", 3), homes=OURS)}.get,
        current_name=lambda repo: repo,
        commit_time=lambda repo, sha: MERGED,
        elsewhere=lambda ref, sha: None,
        now=lambda: MERGED + timedelta(days=1),
    )
    assert answer == Unreleased(what)
