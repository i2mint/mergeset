"""Cross-repo dependencies: the declaration, each dependency's state, waiting, order."""

import pytest

from mergeset.base import CapabilityError, MergesetError
from mergeset.cli import EXIT_NOT_READY, NotReadyReport, _egress
from mergeset.depends import (
    BLOCKED,
    LANDED,
    READY,
    RELEASED,
    UNKNOWN,
    WAITING,
    ChangeRef,
    check,
    check_change,
    declared,
    dependency_state,
    describe,
    landing_order,
    registry_release,
    wait_until_ready,
)

LIB = ChangeRef("o/lib", 12)


def forge(states, *, bodies=None):
    """A ``state_of`` over a dict ``number -> state``; a missing number cannot be read."""

    def state_of(ref):
        if ref.number not in states:
            raise CapabilityError(f"no such change {ref}")
        state = states[ref.number]
        return {
            "state": state,
            "merge_commit": f"sha{ref.number}" if state == "MERGED" else None,
            "title": f"change {ref.number}",
            "body": (bodies or {}).get(ref.number, ""),
        }

    return state_of


def releases(answer):
    return lambda ref, sha: answer


# --- the declaration --------------------------------------------------------------


def test_every_reference_form_is_read():
    text = (
        "Depends-On: https://github.com/o/lib/pull/12\n"
        "Depends-On: o/other#3\n"
        "Depends-On: #4\n"
    )
    assert [str(r) for r in declared(text, repo="o/app")] == [
        "o/lib#12",
        "o/other#3",
        "o/app#4",
    ]


def test_examples_in_code_blocks_and_quotes_are_not_declarations():
    text = "How to declare:\n```\nDepends-On: o/lib#1\n```\n> Depends-On: o/lib#2\n"
    assert declared(text) == ()


def test_a_reference_nobody_can_check_raises_rather_than_passing():
    with pytest.raises(ValueError):
        declared("Depends-On: the library change")
    with pytest.raises(ValueError, match="names no repository"):
        declared("Depends-On: #12")


def test_the_line_can_say_what_it_needs():
    (landed,), (released,) = (
        declared("Depends-On: o/lib#1 (landed)"),
        declared("Depends-On: o/lib#1 (Released)"),
    )
    assert (landed.needs, released.needs) == (LANDED, RELEASED)


# --- one dependency's state ---------------------------------------------------------


@pytest.mark.parametrize(
    "state, release, status",
    [
        ("OPEN", None, WAITING),
        ("CLOSED", None, BLOCKED),
        ("MERGED", None, READY),  # the repository makes no releases
        ("MERGED", "1.2.0", READY),
        ("MERGED", False, WAITING),  # releases exist, none contains it yet
    ],
)
def test_state(state, release, status):
    got = dependency_state(LIB, state_of=forge({12: state}), released=releases(release))
    assert got.status == status
    assert got.ready == (status == READY)


def test_a_release_is_named_when_known():
    got = dependency_state(LIB, state_of=forge({12: "MERGED"}), released=releases("v2"))
    assert got.release == "v2" and "v2" in got.reason


def test_landed_means_the_release_is_not_asked():
    def never(ref, sha):
        raise AssertionError("the release was asked")

    ref = ChangeRef("o/lib", 12, LANDED)
    assert dependency_state(ref, state_of=forge({12: "MERGED"}), released=never).ready


def test_released_asked_of_a_repository_with_no_releases_is_not_ready():
    ref = ChangeRef("o/lib", 12, RELEASED)
    got = dependency_state(ref, state_of=forge({12: "MERGED"}), released=releases(None))
    assert got.status == UNKNOWN


def test_what_cannot_be_read_is_unknown_and_never_ready():
    got = dependency_state(LIB, state_of=forge({}))
    assert got.status == UNKNOWN and not got.ready

    def broken(ref, sha):
        raise CapabilityError("gh failed")

    got = dependency_state(LIB, state_of=forge({12: "MERGED"}), released=broken)
    assert got.status == UNKNOWN and not got.ready


# --- a change's report ----------------------------------------------------------------


def test_a_change_with_no_declaration_may_land():
    report = check([], change="o/app#5")
    assert report.ready
    assert "declares no dependency" in describe(report)


def test_check_change_reads_the_description():
    state_of = forge(
        {5: "OPEN", 12: "MERGED", 13: "OPEN"},
        bodies={5: "Depends-On: o/lib#12\nDepends-On: o/lib#13"},
    )
    report = check_change(
        ChangeRef("o/app", 5), state_of=state_of, released=releases(None)
    )
    assert not report.ready
    assert [str(d.ref) for d in report.waiting] == ["o/lib#13"]
    text = describe(report)
    assert "must not land yet" in text and "o/lib#13" in text
    assert report.to_jdict()["ready"] is False


def test_a_dependency_in_the_same_repository_needs_only_to_land():
    """crowsnest#603: a same-repository `Depends-On: #N` waited for a release forever in a
    repository that tags without releasing; the change is built on the default branch,
    which holds #N once it lands."""
    state_of = forge(
        {5: "OPEN", 12: "MERGED", 13: "MERGED"},
        bodies={5: "Depends-On: #12\nDepends-On: o/lib#13"},
    )
    report = check_change(
        ChangeRef("o/app", 5), state_of=state_of, released=releases(False)
    )
    assert [(str(d.ref), d.status) for d in report.dependencies] == [
        ("o/app#12", "ready"),
        ("o/lib#13", "waiting"),  # another repository still waits for its release
    ]
    # A line that asks for a release still gets one asked.
    asked = check_change(
        ChangeRef("o/app", 5),
        body="Depends-On: #12 (released)",
        state_of=state_of,
        released=releases(False),
    )
    assert [d.status for d in asked.dependencies] == ["waiting"]
    # Every path that reads a declaration agrees: the rule is in `declared` itself.
    assert [r.needs for r in declared("Depends-On: #12, o/lib#13", repo="o/app")] == [
        "landed",
        None,
    ]


# --- waiting ----------------------------------------------------------------------------


def _ticking():
    now = [0.0]

    def sleep(s):
        now[0] += s

    return sleep, (lambda: now[0])


def test_wait_returns_once_ready():
    states = iter(["OPEN", "OPEN", "MERGED"])
    sleep, clock = _ticking()

    def ask():
        return check([LIB], state_of=forge({12: next(states)}), released=releases(None))

    assert wait_until_ready(
        ask, timeout=100, interval=10, sleep=sleep, clock=clock
    ).ready
    assert clock() == 20


def test_wait_gives_up_at_the_timeout():
    sleep, clock = _ticking()

    def ask():
        return check([LIB], state_of=forge({12: "OPEN"}))

    report = wait_until_ready(ask, timeout=25, interval=10, sleep=sleep, clock=clock)
    assert not report.ready and clock() <= 25


def test_a_closed_dependency_ends_the_wait_at_once():
    sleep, clock = _ticking()

    def ask():
        return check([LIB], state_of=forge({12: "CLOSED"}))

    report = wait_until_ready(ask, timeout=1000, interval=10, sleep=sleep, clock=clock)
    assert report.blocked and clock() == 0


# --- order --------------------------------------------------------------------------------


def test_landing_order_puts_each_change_after_what_it_needs():
    a, b, c = ChangeRef("o/a", 1), ChangeRef("o/b", 2), ChangeRef("o/c", 3)
    order = landing_order({c: [b], b: [a]})
    assert order.index(a) < order.index(b) < order.index(c)


def test_a_cycle_is_named():
    a, b = ChangeRef("o/a", 1), ChangeRef("o/b", 2)
    with pytest.raises(MergesetError, match="cycle"):
        landing_order({a: [b], b: [a]})


# --- the command line's exit status -------------------------------------------------------


def test_not_ready_exits_with_its_own_status(capsys):
    assert _egress(NotReadyReport("must not land yet")) == EXIT_NOT_READY
    assert _egress("may land") == 0


# --- what the adversarial review found ----------------------------------------------------


def test_a_pr_template_comment_and_indented_code_declare_nothing():
    template = (
        "<!--\nIf this needs a change elsewhere, add:\nDepends-On: owner/repo#123\n-->\n"
        "Example:\n\n    Depends-On: x/y#4\n"
    )
    assert declared(template) == ()


def test_a_longer_fence_is_closed_only_by_its_own_kind():
    text = "````\n```\nDepends-On: x/y#4\n```\n````\nDepends-On: o/lib#1"
    assert [str(r) for r in declared(text)] == ["o/lib#1"]


def test_every_reference_on_a_line_is_read_and_leftovers_refuse():
    assert [str(r) for r in declared("Depends-On: o/lib#12 and o/lib#13; o/x#1.")] == [
        "o/lib#12",
        "o/lib#13",
        "o/x#1",
    ]
    with pytest.raises(ValueError):
        declared("Depends-On: o/lib#12 (follows https://github.com/o/lib/pull/11)")
    with pytest.raises(ValueError):
        declared("Depends-On: o/lib#12 o/other#3 because of the reader")


def test_the_same_change_twice_keeps_the_strongest_ask_and_ignores_case():
    (ref,) = declared("Depends-On: O/Lib#1 (landed)\nDepends-On: o/lib#1 (released)")
    assert (str(ref), ref.needs) == ("o/lib#1", RELEASED)


def test_an_unreadable_declaration_is_not_ready():
    report = check_change(
        ChangeRef("o/app", 5), body="Depends-On: o/lib#12 o/x#3 later"
    )
    assert not report.ready and report.errors
    assert "cannot be read" in describe(report)


def test_merged_into_another_branch_has_not_landed():
    def stacked(ref):
        return {
            "state": "MERGED",
            "merge_commit": "c",
            "base": "lib-11",
            "default_branch": "main",
        }

    got = dependency_state(
        ChangeRef("o/lib", 12, LANDED), state_of=stacked, released=releases(None)
    )
    assert got.status == WAITING and "lib-11" in got.reason


def test_a_release_strategy_that_cannot_tell_makes_the_dependency_unknown():
    def cannot_tell(ref, sha):
        raise ValueError("its newest tag is 140 days older than the merge")

    got = dependency_state(LIB, state_of=forge({12: "MERGED"}), released=cannot_tell)
    assert got.status == UNKNOWN and "140 days" in got.reason


def test_many_dependencies_are_reported_in_the_order_given():
    refs = [ChangeRef("o/lib", n) for n in range(20, 0, -1)]
    states = {n: "OPEN" for n in range(1, 21)}
    report = check(refs, state_of=forge(states))
    assert [d.ref.number for d in report.dependencies] == list(range(20, 0, -1))


# --- the registry's release (issue #116) ---------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

MERGED_AT = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
PYPROJECT = '[project]\nname = "lib-pkg"\nversion = "1.0.0"\n'


def _registry(uploads, *, pyproject=PYPROJECT, tags=None):
    """The three readers ``registry_release`` takes, over fake data; ``tags`` is the
    answer the tag fallback gives (and ``calls`` records that it was asked)."""
    calls = []

    def fallback(ref, sha):
        calls.append((ref, sha))
        return tags

    return dict(
        read_file=lambda repo, path: pyproject,
        commit_time=lambda repo, sha: MERGED_AT,
        upload_times=lambda name: uploads if name == "lib-pkg" else None,
        fallback=fallback,
    ), calls


def test_a_repository_with_no_recent_tag_is_released_when_its_package_was_published_after_the_merge():
    later = MERGED_AT + timedelta(hours=2)
    seams, calls = _registry(
        [("0.9.0", MERGED_AT - timedelta(days=60)), ("1.0.1", later)]
    )
    assert registry_release(LIB, "sha12", **seams) == "1.0.1"
    assert calls == []  # the tags were not asked


def test_the_first_version_after_the_merge_is_named_and_earlier_ones_do_not_count():
    seams, _ = _registry(
        [
            ("1.0.2", MERGED_AT + timedelta(days=3)),
            ("1.0.1", MERGED_AT + timedelta(hours=1)),
            ("1.0.0", MERGED_AT - timedelta(minutes=1)),
        ]
    )
    assert registry_release(LIB, "sha12", **seams) == "1.0.1"


def test_nothing_published_since_the_merge_is_waiting():
    seams, _ = _registry([("1.0.0", MERGED_AT - timedelta(days=1))])
    assert registry_release(LIB, "sha12", **seams) is False


@pytest.mark.parametrize(
    "pyproject", [None, "[tool.x]\nname = 'no'\n", "[project]\nversion = '1'\n"]
)
def test_a_repository_that_is_not_a_python_package_falls_back_to_its_tags(pyproject):
    seams, calls = _registry([], pyproject=pyproject, tags="v2")
    assert registry_release(LIB, "sha12", **seams) == "v2"
    assert calls == [(LIB, "sha12")]


def test_a_package_the_registry_does_not_know_falls_back_to_its_tags():
    seams, calls = _registry(None, tags=None)
    assert registry_release(LIB, "sha12", **seams) is None
    assert len(calls) == 1


def test_a_dependency_on_a_stale_tag_repository_reads_ready_through_the_default_strategy():
    seams, _ = _registry([("1.0.1", MERGED_AT + timedelta(hours=2))])
    state = dependency_state(
        LIB,
        state_of=forge({12: "MERGED"}),
        released=lambda ref, sha: registry_release(ref, sha, **seams),
    )
    assert state.status == READY and state.release == "1.0.1"


def test_an_unreadable_registry_makes_the_dependency_unknown():
    seams, _ = _registry([])

    def broken(name):
        raise CapabilityError("PyPI could not be read")

    state = dependency_state(
        LIB,
        state_of=forge({12: "MERGED"}),
        released=lambda ref, sha: registry_release(
            ref, sha, **{**seams, "upload_times": broken}
        ),
    )
    assert state.status == UNKNOWN


def test_the_default_released_strategy_is_the_registry_one():
    import inspect

    assert (
        inspect.signature(dependency_state).parameters["released"].default
        is registry_release
    )
