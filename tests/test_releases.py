"""A release judged by the packages the change touched: npm beside Python, workspaces."""

import base64
import io
import json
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
from mergeset.releases import NpmPackage, package_release

LIB = ChangeRef("o/lib", 12)
MERGED = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
OURS = ("git+https://github.com/o/lib.git",)


@pytest.fixture(autouse=True)
def _nothing_remembered_between_tests():
    for read in (
        releases.gh_files,
        releases.gh_manifests,
        releases.gh_read_file_at,
        releases.npm_built_from,
    ):
        read.cache_clear()


def npm(*uploads, homes=OURS):
    """npm's record: ``(version, hours after the merge)`` pairs."""
    return Registry(
        tuple((version, MERGED + timedelta(hours=hours)) for version, hours in uploads),
        homes,
    )


def ask(files, *, manifests, on_npm, elsewhere="1.0.1", contains=lambda *a: None):
    """``package_release`` over dicts: ``manifests`` maps a path to its text, or to the
    npm name it publishes. Returns the answer and how often elsewhere was asked."""
    asked = []

    def text(value):
        return value if value[:1] in ("{", "[") else json.dumps({"name": value})

    answer = package_release(
        LIB,
        "sha12",
        files_of=lambda ref: files,
        manifests_of=lambda repo, at: list(manifests),
        read_file=lambda repo, path, at: text(manifests[path]),
        npm_registry_of=on_npm.get,
        npm_contains=contains,
        commit_time=lambda repo, sha: MERGED,
        elsewhere=lambda ref, sha: asked.append(ref) or elsewhere,
    )
    return answer, len(asked)


BESIDE = {"pyproject.toml": "[project]", "js/package.json": "lib-js"}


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
        files_of=never,
        manifests_of=lambda repo, at: ["pyproject.toml", "sub/pyproject.toml"],
        read_file=never,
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


def test_a_folder_that_holds_both_manifests_is_asked_both():
    both = {"pyproject.toml": "[project]", "package.json": "lib-js"}
    on_npm = {"lib-js": npm(("1.1.0", 1))}
    assert ask(["src/x"], manifests=both, on_npm=on_npm) == ("1.0.1, lib-js@1.1.0", 1)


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
        (["att", "head"], {"att": False, "head": True}, {}, False),  # attested first
        (["gone", "head"], {"head": True}, {}, True),  # a commit never pushed
        ([], {"@o/a@1.1.0": True, "v1.1.0": False}, {}, True),  # the package's own tag
        ([], {"v1.1.0": True}, {"v1.1.0": "1.1.0"}, True),
        ([], {"v1.1.0": True}, {"v1.1.0": "0.3.0"}, None),  # another package's tag
        ([], {"1.1.0": False}, {"1.1.0": "1.1.0"}, False),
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
    with pytest.raises(CapabilityError, match="landed"):
        releases.gh_files(LIB)
    monkeypatch.setattr(depends, "_gh", lambda *args: '{"truncated":true,"paths":[]}')
    with pytest.raises(CapabilityError, match="landed"):
        releases.gh_manifests("o/lib", "sha12")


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
    assert not depends.is_home_of(registry, "o/li")
    _npm_answers(monkeypatch, {url: 404})
    assert releases.npm_registry("@o/a") is None
    for broken in (503, [], {"versions": ["1.0.0"], "time": {"1.0.0": "soon"}}):
        _npm_answers(monkeypatch, {url: broken})
        with pytest.raises(CapabilityError):
            releases.npm_registry("@o/a")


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
        (Unreleased(), WAITING, "landed, not yet in a release"),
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


def test_an_unreadable_npm_makes_the_dependency_unknown(monkeypatch):
    def broken(repo, commit):
        raise CapabilityError("npm could not be read")

    monkeypatch.setattr(releases, "gh_manifests", broken)
    merged = {"state": "MERGED", "merge_commit": "sha12"}
    state = dependency_state(LIB, state_of=lambda ref: merged)
    assert state.status == UNKNOWN and "npm could not be read" in state.reason
