"""Cross-repo dependencies: the declaration, each dependency's state, waiting, order."""

import time

import pytest

from mergeset.base import CapabilityError, MergesetError
from mergeset.cli import EXIT_NOT_READY, NotReadyReport, _egress
from mergeset.depends import (
    BLOCKED,
    FOLLOW,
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
    Registry,
    registry_release,
    wait_until_ready,
    is_home_of,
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


@pytest.mark.parametrize(
    "text",
    [
        "- Depends-On: o/lib#1",
        "* Depends-On: o/lib#1",
        "2. Depends-On: o/lib#1",
        "**Depends-On:** o/lib#1",
        "**Depends-On**: o/lib#1",
        "**Depends-On: o/lib#1**",
        "- [ ] **Depends-On:** o/lib#1",
        "- [x] __Depends-On:__ o/lib#1",
        "- Needs:\n    - Depends-On: o/lib#1",  # an item in an item, not code
        "- Needs:\n\n    Depends-On: o/lib#1",  # a paragraph of the item
        "Depends-On:\n- o/lib#1",
        "Depends-On:\n\n* [ ] https://github.com/o/lib/pull/1",
        "- **Depends-On:**\n  - o/lib#1",
        "**Depends-On:** **o/lib#1**",
        "**Depends-On: o/lib#1**.",
        "**Depends-On:** `o/lib#1`",
        "`Depends-On:` o/lib#1",
        "### Depends-On: o/lib#1",
        "## Depends-On\n\n- o/lib#1",
        "**Depends-On**\n- o/lib#1",
        "- - Depends-On: o/lib#1",
        "Needs the library.\n    Depends-On: o/lib#1",  # four spaces go on with a line
        # An empty line, and what it names in another shape
        "Depends-On:\no/lib#1",
        "**Depends-On:**\nhttps://github.com/o/lib/pull/1",
        "Depends-On:\n    - o/lib#1",
        "- [ ] **Depends-On:**\n      - o/lib#1",
        "- Depends-On:\n- o/lib#1",
        "Depends-On:\n- the library, not open yet\n- o/lib#1",
        "Depends-On:\n- the library:\n  - o/lib#1",
        "Depends-On:\r\n- o/lib#1\r\n",
        "-\tDepends-On: o/lib#1",
        "__Depends-On: o/lib#1__",
        "## Depends-On: o/lib#1 ##",
        "## Depends-On ##\n\n- o/lib#1",
        "Depends-On:\n---\n- o/lib#1",  # a heading, underlined
        "Depends-On:\n\n- \n- o/lib#1",
        "Depends-On:\n- o/lib#1\n- ",
        "Depends-On:\n- o/lib#1\nCloses #3",
        "**Depends-On** o/lib#1",
        "Needs:\n    ---\n    Depends-On: o/lib#1",
        "Needs:\n    <!-- a hint -->\n    Depends-On: o/lib#1",
    ],
)
def test_a_line_may_be_bold_or_in_a_list(text):
    """Each was passed over in silence, so the change could land first."""
    assert [str(r) for r in declared(text)] == ["o/lib#1"]


@pytest.mark.parametrize(
    "text",
    [
        "1. Write:\n\n       Depends-On: o/lib#1\n",  # code, inside the item
        "1. Write:\n\n    ```\n    Depends-On: o/lib#1\n    ```\n",
        "- > Depends-On: o/lib#1",
        "- `Depends-On: o/lib#1` is how",
        "- item\n\nThen:\n\n    Depends-On: o/lib#1",  # the list has ended
        "- Depends-On:\n- Fixes: #3",  # an empty line of a template, and its neighbour
        "Depends-On:\n- [ ] tests pass\n- [ ] docs",
        "Depends-On:\n\nBody.\n- o/lib#1",
        "Depends-On:\n\n## Changes\n- Adds the reader (#12)",
        "Depends-On:\n\n---\n- #12",
        "`Depends-On:` lines are read (#12)",
        "Depends-On is read (#12)",
        "Body.\n<!--\nDepends-On: o/lib#1",
        "- ```\n  Depends-On: o/lib#1\n  ```",
        "- Depends-On: none",
        "**Depends-On:** N/A",
        "**Depends-On:** _none_",
        "Depends-On: None (docs only)",
        "Depends-On: \u2014",
        "- <!-- e.g.\n  Depends-On: o/lib#1\n  -->",
        "It has a\nDepends-On\n\n- o/lib#1",  # the end of a sentence
    ],
)
def test_what_is_beside_a_declaration_or_shows_one_declares_nothing(text):
    assert declared(text) == ()


@pytest.mark.parametrize(
    "text",
    [
        "Depends-On:\n- o/lib#1\n- the reader of o/lib#2",
        "Depends-On:\n- o/lib#1\n  the reader\n- o/lib#2",
        "Depends-On:\n- [ ] tests pass\n- closes o/lib#1",
        "- Depends-On:\n- o/lib#1\n  the reader",
        "Depends-On:\n- https://github.com/o/lib/issues/1",
        "## Depends-On\n\no/lib#1 must land first.",
        "Depends-On:\no/lib#1 (the reader)",
        "Depends-On:\n[o/lib#1](https://github.com/o/lib/pull/1)",
        "Depends-On:\no/lib#1,\no/lib#2 (the docs)",
        "Depends-On:\no/lib#1\no/lib#2 (the docs)",
        "Depends-On:\n[Add the reader](https://github.com/o/lib/pull/1)",
        # After one that was read
        "Depends-On:\no/lib#1\n\no/lib#2 must land first.",
        "Depends-On:\n- o/lib#1\n\no/lib#2 must land first.",
        "## Depends-On\n\no/lib#1\n\no/lib#2 must land first.",
        "Depends-On: o/lib#1\n- o/lib#2 (the docs)",
        "Depends-On: o/lib#1\n- o/lib#2 (the docs)\n- o/lib#3",
        "Depends-On: o/lib#1\n- o/lib#2\n- o/lib#3 (the docs)",
        "Depends-On: o/lib#1\no/lib#2 must land first.",
        # With the word before it
        "Depends-On:\n\nPR o/lib#1",
        "## Depends-On\n\nPull request #1",
        "Depends-On:\nPR: https://github.com/o/lib/pull/1",
        "Depends-On:\nPR#1",
        "Depends-On:\n(o/lib#1)",
        "Depends-On:\ngithub.com/o/lib/pull/1",
        "Depends-On:\nwww.github.com/o/lib/pull/1",
        "- Depends-On:\n- o/lib#1 (the docs)",
        "Depends-On: o/lib#1\n- PR#2",
        "Depends-On: o/lib#1\nand o/lib#2 (the docs)",
        "Depends-On: o/lib#1\n- o/lib#2\n\n- o/lib#3 (the docs)",
    ],
)
def test_a_change_named_among_other_words_refuses(text):
    """To pass over it could land a change too early; to refuse it costs one edit."""
    with pytest.raises(ValueError, match="Depends-On line above it"):
        declared(text)


@pytest.mark.parametrize(
    "text",
    [
        "Depends-On:\n- o/lib#1\n- o/lib#2",
        "Depends-On:\n- o/lib#1\n  - the reader\n- o/lib#2",
        "Depends-On:\n- o/lib#1\n\n  The reader.\n- o/lib#2",
        "Depends-On: o/lib#1,\n  o/lib#2",
        "Depends-On: o/lib#1\n- o/lib#2",
        "Depends-On:\n\n- o/lib#1\n\n  One line.\n  And another.\n\n- o/lib#2",
        "Depends-On:\n- o/lib#1\nDepends-On: o/lib#2",
        "Depends-On: o/lib#1.\no/lib#2",
        "Depends-On: o/lib#1. o/lib#2.",
        "Depends-On:\n- o/lib#1\n\n- o/lib#2",
        "Depends-On: o/lib#1\n\n- o/lib#3 (the docs)\n\nDepends-On: o/lib#2",
        # What is not of it
        "- Depends-On: o/lib#1, o/lib#2\n- #12 is fixed by this",
        "- **Depends-On:** o/lib#1, o/lib#2\n- #12: the follow-up\n- tests: yes",
        "* x\n  Depends-On: o/lib#1, o/lib#2\n* #3 y",
        "Depends-On: o/lib#1, o/lib#2\n\no/lib#3 is another matter.",
        "Depends-On: o/lib#1, o/lib#2\n\n- o/lib#3 (the docs)",
        "Depends-On: o/lib#1, o/lib#2\n- closes o/lib#3",
        "- Depends-On:\n  - o/lib#1\n  - o/lib#2\n\n***\n- o/lib#3 (the docs)",
        "  - Depends-On:\n    - o/lib#1\n    - o/lib#2\n- closes o/lib#3",
        "- Depends-On:\n  - the reader:\n    Depends-On: o/lib#1\n- Depends-On: o/lib#2",
    ],
)
def test_a_list_is_read_to_its_end(text):
    assert [str(r) for r in declared(text)] == ["o/lib#1", "o/lib#2"]


def test_what_a_reference_asks_may_be_on_the_next_line_of_its_item():
    first, second = declared("Depends-On:\n- o/lib#1\n  (landed)\n- o/lib#2")
    assert (first.needs, second.needs) == ("landed", None)


@pytest.mark.parametrize(
    "code",
    [
        "10. ```\n    pip install x\n    ```",  # opened on the line of the number
        "1.  ```\n    pip install x\n    ```",
        "- ```\n  pip install x\n  ```",
        "- run:\n    - ```\n      pip install x\n      ```",
        "- run:\n\n    ```pip install x```",  # code in a line of text
        "```pip install x```",
        "1. run:\n\n    ```\n    pip install x",  # never closed: ends with its item
        "- run:\n  ```\n  x\n      ```",
        "- run:\n\n  ~~~\n  ```\n  ~~~",
        "It strips `<!--` from text.",
        "- run:\n\n\t```\n\tx\n\t```",  # a tab is four spaces
        "- ```\n  x\n     ```",  # closed within three of the text of its item
    ],
)
def test_code_in_a_list_does_not_hide_what_is_declared_after_it(code):
    text = f"{code}\n\nDepends-On: o/lib#1"
    assert [str(r) for r in declared(text)] == ["o/lib#1"]


@pytest.mark.parametrize(
    "before",
    [
        "Run this:\n    ```\n    x\n    ```",  # deeper than a block may start: text
        "Run this:\n\t~~~\n\tx\n\t~~~",
        "- run:\n        ```\n        x\n        ```",
        "```html\n<!-- a hint\n```",
        "    <!-- a hint",
        "The `<!--` mark.\n\nAnd `-->`.",
        "text <!-- not closed in its paragraph",
        "- item\n  <!-- not closed in its item",
        "- item\n<!-- not in it\n```\n-->",
        "- <!-- in it\n  ```\n  x\n  -->",
        "Run this:\n    ---\n    and:\n",
    ],
)
@pytest.mark.parametrize("after", ["", "\n\n<!-- a comment -->"])
def test_what_only_looks_like_a_block_does_not_hide_what_follows(before, after):
    text = f"{before}\n\nDepends-On: o/lib#1{after}"
    assert [str(r) for r in declared(text)] == ["o/lib#1"]


def test_a_hostile_description_is_read_at_once():
    size = 65_000  # what GitHub takes
    for text in (
        "Depends-On: x" + "\t" * size + "x",
        "Depends-On:\n" + "`" * size + "x",
        "- " * (size // 2) + "x",
        "**Depends-On" + "*" * size + "x",
        "<!--" * (size // 4),
        "`<!--" * (size // 5),
        "Depends-On: " + "_" * size + "(" * 9 + "x",
        "Depends-On:\n" + "- #1\n" * (size // 5),
    ):
        started = time.monotonic()
        try:
            declared(text)
        except ValueError:
            pass
        assert time.monotonic() - started < 10


def test_a_reference_nobody_can_check_raises_rather_than_passing():
    with pytest.raises(ValueError):
        declared("Depends-On: the library change")
    with pytest.raises(ValueError):
        declared("Depends-On: none of the others, only the library change")
    with pytest.raises(ValueError):
        declared("Depends-On: none, or o/lib#1")
    with pytest.raises(ValueError):
        declared("Depends-On: none (but see o/lib#1)")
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


# --- cycles -------------------------------------------------------------------------------


def _one_forge(bodies, **states):
    """Every change in one repository, open unless ``states`` says; ``asked`` counts reads."""
    asked = []

    def state_of(ref):
        asked.append(ref.number)
        if states.get(f"n{ref.number}") == "unreadable":
            raise CapabilityError("no access")
        return {
            "state": states.get(f"n{ref.number}", "OPEN"),
            "merge_commit": "c",
            "body": bodies.get(ref.number, ""),
        }

    return state_of, asked


@pytest.mark.parametrize(
    "bodies, status, named",
    [
        (
            {5: "Depends-On: #6", 6: "Depends-On: #5"},
            BLOCKED,
            "o/a#5 -> o/a#6 -> o/a#5",
        ),
        ({5: "Depends-On: #5"}, BLOCKED, "o/a#5 -> o/a#5"),
        (  # the cycle this change is in, not the other one its dependency is in
            {5: "Depends-On: #6", 6: "Depends-On: #7, #5", 7: "Depends-On: #6"},
            BLOCKED,
            "o/a#5 -> o/a#6 -> o/a#5",
        ),
        (  # the way round, which two changes cannot show
            {5: "Depends-On: #6", 6: "Depends-On: #7", 7: "Depends-On: #5"},
            BLOCKED,
            "o/a#5 -> o/a#6 -> o/a#7 -> o/a#5",
        ),
        (
            {
                5: "Depends-On: #6",
                6: "Depends-On: #7",
                7: "Depends-On: #8",
                8: "Depends-On: #9",
                9: "Depends-On: #7",
            },
            WAITING,
            "o/a#7 -> o/a#8 -> o/a#9 -> o/a#7",
        ),
        (  # not in it: held for as long as it lasts, and free when it ends
            {5: "Depends-On: #6", 6: "Depends-On: #7", 7: "Depends-On: #6"},
            WAITING,
            None,
        ),
    ],
)
def test_a_cycle_that_holds_a_change_is_named(bodies, status, named):
    state_of, asked = _one_forge(bodies)
    report = check_change(ChangeRef("o/a", 5), state_of=state_of)
    (dep,) = report.dependencies
    assert dep.status == status and not report.ready
    assert (named or "o/a#7 -> o/a#6") in dep.reason and "is a cycle" in dep.reason
    assert dep.reason in describe(report)
    assert len(asked) == len(set(asked))  # each change is read once


def test_every_dependency_a_cycle_holds_says_so():
    bodies = {
        5: "Depends-On: #6, #8",
        6: "Depends-On: #7",
        7: "Depends-On: #6",
        8: "Depends-On: #6",
    }
    report = check_change(ChangeRef("o/a", 5), state_of=_one_forge(bodies)[0])
    assert all("is a cycle" in d.reason for d in report.dependencies)


def test_a_change_that_has_landed_holds_nothing():
    """5 is in, so 6, which declares it, can land."""
    bodies = {5: "Depends-On: #6", 6: "Depends-On: #5"}
    state_of, _ = _one_forge(bodies, n5="MERGED")
    for body in (None, bodies[5]):
        (dep,) = check_change(
            ChangeRef("o/a", 5), body=body, state_of=state_of
        ).dependencies
        assert (dep.status, dep.reason) == (WAITING, "still open")


def test_the_description_given_is_the_one_followed():
    """The forge may still hold the text from before an edit."""
    state_of, _ = _one_forge({6: "Depends-On: #5"})
    report = check_change(ChangeRef("o/a", 5), body="Depends-On: #6", state_of=state_of)
    assert [d.status for d in report.dependencies] == [BLOCKED]


def test_a_line_nobody_can_read_in_a_dependency_is_not_an_error_here():
    bodies = {5: "Depends-On: #6", 6: "Depends-On: the library"}
    report = check_change(ChangeRef("o/a", 5), state_of=_one_forge(bodies)[0])
    assert [d.status for d in report.dependencies] == [WAITING] and not report.errors


def test_looking_for_a_cycle_reads_a_limited_number_of_changes():
    chain = {n: f"Depends-On: #{n + 1}" for n in range(5, 3000)}
    state_of, asked = _one_forge(chain)
    report = check_change(ChangeRef("o/a", 5), state_of=state_of, follow=7)
    assert [d.status for d in report.dependencies] == [WAITING]
    assert len(asked) == 1 + 1 + 7  # itself, its dependency, and the limit
    # As long as a caller asks for, and no deeper in Python's stack for it
    assert check_change(ChangeRef("o/a", 5), state_of=state_of, follow=2500).waiting


def test_the_change_that_asks_is_not_counted_in_the_limit():
    """More than are followed by default, and the way back after them."""
    others = ", ".join(f"#{n}" for n in range(100, 100 + FOLLOW + 5))
    bodies = {5: "Depends-On: #6", 6: f"Depends-On: {others}, #5"}
    state_of, asked = _one_forge(bodies)
    report = check_change(ChangeRef("o/a", 5), state_of=state_of)
    assert report.blocked and len(asked) == 1 + 1 + FOLLOW


def test_the_nearest_changes_are_followed_first():
    """A long branch does not use up the limit before a cycle two steps away."""
    bodies = {n: f"Depends-On: #{n + 1}" for n in range(100, 500)}
    bodies |= {
        5: "Depends-On: #6",
        6: "Depends-On: #100, #7, #300",
        7: "Depends-On: #5",
    }
    state_of, _ = _one_forge(bodies)
    report = check_change(ChangeRef("o/a", 5), state_of=state_of, follow=3)
    assert report.blocked


def test_many_ways_to_the_same_changes_are_followed_once():
    layers = {5: "Depends-On: #100, #101"}
    for n in range(100, 160, 2):
        layers[n] = layers[n + 1] = f"Depends-On: #{n + 2}, #{n + 3}"
    state_of, asked = _one_forge(layers)
    report = check_change(ChangeRef("o/a", 5), state_of=state_of, follow=1000)
    assert len(report.waiting) == 2 and len(asked) == len(set(asked))


def test_a_change_that_cannot_be_read_is_asked_for_once():
    bodies = {5: "Depends-On: #6, #7", 6: "Depends-On: #7"}
    state_of, asked = _one_forge(bodies, n7="unreadable")
    report = check_change(ChangeRef("o/a", 5), state_of=state_of)
    assert [d.status for d in report.dependencies] == [WAITING, UNKNOWN]
    assert asked.count(7) == 1


@pytest.mark.parametrize("state", ["MERGED", "CLOSED", "unreadable"])
def test_only_open_changes_make_a_cycle(state):
    """6 waits for 7, which would close the cycle if what it declared still held."""
    bodies = {5: "Depends-On: #6", 6: "Depends-On: #7", 7: "Depends-On: #5"}
    state_of, _ = _one_forge(bodies, n7=state)
    (dep,) = check_change(ChangeRef("o/a", 5), state_of=state_of).dependencies
    assert (dep.status, dep.reason) == (WAITING, "still open")


def test_two_ways_to_the_same_change_are_not_a_cycle():
    bodies = {5: "Depends-On: #6, #7", 6: "Depends-On: #8", 7: "Depends-On: #8"}
    report = check_change(ChangeRef("o/a", 5), state_of=_one_forge(bodies)[0])
    assert [d.status for d in report.dependencies] == [WAITING, WAITING]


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

from mergeset.depends import _PRE_RELEASE, _project_name  # noqa: E402

MERGED_AT = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
PYPROJECT = '[project]\nname = "lib-pkg"\nversion = "1.0.0"\n'
HOME = "https://github.com/o/lib"
try:
    import tomllib as _TOML
except ImportError:
    try:
        import tomli as _TOML
    except ImportError:
        _TOML = None


def _uploads(*pairs):
    return tuple((v, MERGED_AT + timedelta(hours=h)) for v, h in pairs)


def _registry(
    uploads,
    *,
    pyproject=PYPROJECT,
    homes=(HOME,),
    contains=lambda ref, sha, version: None,
    tags=None,
    names={"o/lib": "O/Lib", "old/lib": "O/Lib"},
):
    """The readers ``registry_release`` takes, over fake data; ``calls`` records the
    tag-fallback questions."""
    calls = []

    def fallback(ref, sha):
        calls.append((ref, sha))
        return tags

    registry = None if uploads is None else Registry(uploads, homes)
    return dict(
        read_file=lambda repo, path: pyproject,
        commit_time=lambda repo, sha: MERGED_AT,
        registry_of=lambda name: registry if name == "lib-pkg" else None,
        contains=contains,
        current_name=names.get,
        fallback=fallback,
    ), calls


def test_a_repository_with_no_recent_tag_is_released_when_its_package_was_published_after_the_merge():
    seams, calls = _registry(_uploads(("0.9.0", -24 * 5), ("1.0.1", 2)))
    assert registry_release(LIB, "sha12", **seams) == "1.0.1"
    assert calls == []  # the tags were not asked


def test_the_first_version_after_the_merge_is_named_and_earlier_ones_do_not_count():
    seams, _ = _registry(_uploads(("1.0.2", 72), ("1.0.1", 1), ("1.0.0", -0.01)))
    assert registry_release(LIB, "sha12", **seams) == "1.0.1"


def test_nothing_published_since_the_merge_is_waiting():
    seams, _ = _registry(_uploads(("1.0.0", -24)))
    assert registry_release(LIB, "sha12", **seams) is False


def test_a_release_built_before_the_merge_but_uploaded_after_it_does_not_count():
    """Queued publish runs: 1.0.1 was built from the commit before the merge."""
    verdicts = {"1.0.1": False, "1.0.2": True}
    seams, _ = _registry(
        _uploads(("1.0.1", 1), ("1.0.2", 5)),
        contains=lambda ref, sha, version: verdicts[version],
    )
    assert registry_release(LIB, "sha12", **seams) == "1.0.2"
    only_old, _ = _registry(
        _uploads(("1.0.1", 1)), contains=lambda ref, sha, version: False
    )
    assert registry_release(LIB, "sha12", **only_old) is False


def test_a_version_the_repository_cannot_place_is_taken_on_its_upload_time():
    seams, _ = _registry(_uploads(("1.0.1", 1)), contains=lambda *a: None)
    assert registry_release(LIB, "sha12", **seams) == "1.0.1"


@pytest.mark.parametrize(
    "version",
    ["2.0.0rc1", "2.0.0a3", "2.0.0b1", "2.0.0.dev4", "2.0.0-beta.2", "2.0.0pre1"],
)
def test_pre_releases_are_recognised(version):
    assert _PRE_RELEASE.search(version)


@pytest.mark.parametrize("version", ["1.0.0", "0.2.15", "2024.1", "1.2.3.post1"])
def test_released_versions_are_not_taken_for_pre_releases(version):
    assert not _PRE_RELEASE.search(version)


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


def test_a_package_whose_links_point_elsewhere_is_a_stranger_and_falls_back():
    seams, calls = _registry(
        _uploads(("1.0.1", 1)), homes=("https://github.com/someone/else",), tags="v9"
    )
    assert registry_release(LIB, "sha12", **seams) == "v9"
    assert len(calls) == 1
    named, _ = _registry(_uploads(("1.0.1", 1)), homes=("https://GitHub.com/O/Lib/",))
    assert registry_release(LIB, "sha12", **named) == "1.0.1"


def test_a_package_that_names_an_old_address_of_the_repository_is_its_own():
    """Gates #130: it was judged by the repository's tags, as a stranger's."""
    old = ("https://github.com/Old/Lib.git",)
    seams, calls = _registry(_uploads(("1.0.1", 1)), homes=old, tags="v9")
    assert registry_release(LIB, "sha12", **seams) == "1.0.1" and not calls
    # The line may name the old address, and the package the new one.
    line = ChangeRef("old/lib", 12)
    seams, _ = _registry(_uploads(("1.0.1", 1)), tags="v9")
    assert registry_release(line, "sha12", **seams) == "1.0.1"


def test_another_repository_is_not_this_one_whatever_its_name():
    """The costly error: a stranger's release read as this repository's."""
    homes = Registry(homes=("https://github.com/old/lib",))
    # Its name was taken by another repository since, or it is a fork.
    taken = {"old/lib": "old/lib", "new/lib": "new/lib"}.get
    assert not is_home_of(homes, "new/lib", current_name=taken)
    # Two that nobody can read are not the same one.
    assert not is_home_of(homes, "new/lib", current_name=lambda repo: None)


def test_a_link_that_cannot_be_read_does_not_hide_the_right_one():
    def current_name(repo):
        if repo == "busy/dep":
            raise CapabilityError("`gh api x` failed: gh: oh (HTTP 502)")
        return {"o/lib": "o/lib", "old/lib": "o/lib"}.get(repo)

    links = [f"https://github.com/{repo}" for repo in ("busy/dep", "old/lib", "x/y")]
    homes = Registry(homes=tuple(links))
    assert is_home_of(homes, "o/lib", current_name=current_name)
    with pytest.raises(CapabilityError):  # not known is not "no"
        is_home_of(
            Registry(homes=(links[0], links[2])), "o/lib", current_name=current_name
        )


def test_the_name_a_repository_has_now(monkeypatch):
    from mergeset import depends

    def gh(*args):
        if "old/lib" in args[1]:
            return "o/lib\n"
        status = next((n for n in (404, 451) if str(n) in args[1]), 502)
        raise CapabilityError(f"`gh api x` failed: gh: oh (HTTP {status})")

    monkeypatch.setattr(depends, "_gh", gh)
    assert depends.gh_current_name("old/lib") == "o/lib"
    assert depends.gh_current_name("o/gone-404") is None
    assert depends.gh_current_name("o/blocked-451") is None
    with pytest.raises(CapabilityError):  # not knowing is not "another repository"
        depends.gh_current_name("o/busy")


def test_a_package_that_has_not_published_for_long_is_judged_by_tags_or_waits():
    long_ago = _uploads(("0.1.0", -24 * 900))
    seams, calls = _registry(long_ago, tags="v2")
    assert registry_release(LIB, "sha12", **seams) == "v2"
    assert len(calls) == 1
    # A package that names no home may be a stranger's: the tags alone judge.
    assert (
        registry_release(LIB, "sha12", **_registry(long_ago, tags=None, homes=())[0])
        is None
    )
    # No tag either: it has published, so its next release is not out yet (#130).
    seams, _ = _registry(long_ago, tags=None)
    answer = registry_release(LIB, "sha12", **seams)
    assert not answer and answer is not None
    assert answer.what.startswith("lib-pkg (last on PyPI on ")
    assert "write (landed) after the reference" in answer.what


def test_a_version_passed_over_as_an_older_line_is_named_with_the_way_out():
    """1.90 was a slip for 1.9: with no tag, nothing tells 1.9 from a fix of an old line."""
    slip = _uploads(("1.8", -48), ("1.90", -24), ("1.9", 1), ("1.10", 2))
    seams, _ = _registry(slip)
    answer = registry_release(LIB, "sha12", **seams)
    assert not answer and answer.what.startswith("lib-pkg (1.10 is out, but reads as")
    assert "write (landed) after the reference" in answer.what
    placed, _ = _registry(slip, contains=lambda ref, sha, version: version == "1.9")
    assert registry_release(LIB, "sha12", **placed) == "1.9"


def test_a_line_left_behind_after_the_merge_is_an_older_line_too():
    uploads = _uploads(("1.8", -48), ("2.0", 1), ("1.9", 2), ("2.1", 3))
    seams, _ = _registry(
        uploads, contains=lambda ref, sha, version: False if version == "2.0" else None
    )
    assert registry_release(LIB, "sha12", **seams) == "2.1"


def test_a_version_uploaded_at_the_very_moment_of_the_merge_counts():
    seams, _ = _registry(_uploads(("1.0", -1), ("1.1", 0)))
    assert registry_release(LIB, "sha12", **seams) == "1.1"


def test_a_dependency_on_a_stale_tag_repository_reads_ready_through_the_default_strategy():
    seams, _ = _registry(_uploads(("1.0.1", 2)))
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
            ref, sha, **{**seams, "registry_of": broken}
        ),
    )
    assert state.status == UNKNOWN


def test_the_default_released_strategy_judges_the_packages_touched(monkeypatch):
    from mergeset import releases

    asked = []
    monkeypatch.setattr(
        releases, "package_release", lambda *args: asked.append(args) or "1.0"
    )
    state = dependency_state(LIB, state_of=forge({12: "MERGED"}))
    assert state.release == "1.0" and asked == [(LIB, "sha12")]


@pytest.mark.parametrize(
    "text, name",
    [
        ('[project]  # the package\nname = "a-b"\n', "a-b"),
        ('\ufeff[project]\nname = "a-b"\n', "a-b"),
        pytest.param(
            '[project]\ndescription = """\nname = "fake"\n"""\nname = "real"\n',
            "real",
            marks=pytest.mark.skipif(
                _TOML is None, reason="needs a TOML parser (tomllib or tomli)"
            ),
        ),
        ("[project]\nname = 'single'\n", "single"),
        ('[project]\ndependencies = [\n  "x",\n]\nname = "after-list"\n', "after-list"),
        ("not toml [[[", None),
    ],
)
def test_the_project_name_is_read_from_real_toml(text, name):
    assert _project_name(text) == name


# --- gh_release_contains and the registry parsing, over a fake `gh` ------------------


def _fake_gh(monkeypatch, *, tags=(), commits=(), ahead=()):
    """``tags``: names that exist; ``commits``: ``(sha, subject)`` newest first; ``ahead``:
    the refs (tag names or shas) that contain the merge. Records the compare calls."""
    from mergeset import depends

    calls = []

    def gh(*args, **kwargs):
        path = args[1]
        if "/compare/" in path:
            head = path.split("...")[1].split("?")[0]
            calls.append(head)
            if head not in tags and not any(head == sha for sha, _s in commits):
                raise CapabilityError(
                    "`gh api repos/x/compare` failed: gh: Not Found (HTTP 404)"
                )
            return "ahead\n" if head in ahead else "diverged\n"
        assert "/commits?path=pyproject.toml&" in path
        return "".join(f"{sha}\t{subject}\n" for sha, subject in commits)

    monkeypatch.setattr(depends, "_gh", gh)
    return calls


def test_a_tag_decides_before_a_bump_commit_which_a_replay_may_have_moved(monkeypatch):
    from mergeset.depends import gh_release_contains

    calls = _fake_gh(
        monkeypatch,
        tags=("v1.0.1",),
        commits=(
            ("replayed", "**CI** Formatted code + Updated version to 1.0.1 [skip ci]"),
        ),
        ahead=("replayed",),  # the replayed commit sits above the merge ...
    )  # ... but the tag, the commit that was built, does not contain it
    assert gh_release_contains(LIB, "sha12", "1.0.1") is False
    assert calls == [
        "1.0.1",
        "v1.0.1",
    ]  # the bare name is a miss, then the v-tag decides


def test_without_a_tag_the_oldest_bump_commit_decides_not_a_later_mention(monkeypatch):
    from mergeset.depends import gh_release_contains

    _fake_gh(
        monkeypatch,
        commits=(
            ("later", "fix the regression from 1.0.1"),
            ("bump", "**CI** Formatted code + Updated version to 1.0.1 [skip ci]"),
            ("earlier", "Updated version to 1.0.0"),
        ),
        ahead=("later", "bump"),
    )
    assert gh_release_contains(LIB, "sha12", "1.0.1") is True
    assert gh_release_contains(LIB, "sha12", "1.0.10") is None  # not a prefix match


def test_a_release_the_repository_cannot_place_is_none(monkeypatch):
    from mergeset.depends import gh_release_contains

    _fake_gh(monkeypatch, commits=(("a", "unrelated"),))
    assert gh_release_contains(LIB, "sha12", "9.9.9") is None


def test_a_package_with_only_pre_releases_falls_back_to_tags():
    seams, calls = _registry((), tags="v3")
    assert registry_release(LIB, "sha12", **seams) == "v3"
    assert len(calls) == 1


def test_a_link_to_a_longer_repository_name_is_not_this_repository():
    seams, calls = _registry(
        _uploads(("1.0.1", 1)), homes=("https://github.com/o/libx",), tags="v9"
    )
    assert registry_release(LIB, "sha12", **seams) == "v9"
    ok, _ = _registry(_uploads(("1.0.1", 1)), homes=("https://github.com/o/lib.git",))
    assert registry_release(LIB, "sha12", **ok) == "1.0.1"


def test_pypi_registry_reads_files_homes_and_skips_yanked_and_pre_releases(monkeypatch):
    import io
    import json as json_

    from mergeset import depends

    body = {
        "info": {
            "home_page": "",
            "project_urls": {"Source": "https://github.com/o/lib"},
        },
        "releases": {
            "1.0.0": [{"upload_time_iso_8601": "2026-05-01T10:00:00.000000Z"}],
            "1.0.1": [
                {"upload_time_iso_8601": "2026-06-02T10:00:00Z", "yanked": True},
                {"upload_time_iso_8601": "2026-06-03T10:00:00Z"},
                {"upload_time_iso_8601": "2026-06-02T11:00:00Z"},
            ],
            "2.0.0rc1": [{"upload_time_iso_8601": "2026-06-04T10:00:00Z"}],
            "0.0.1": [],
        },
    }
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda url, timeout=None: io.StringIO(json_.dumps(body)),
    )
    registry = depends.pypi_registry("lib-pkg")
    assert dict(registry.uploads) == {
        "1.0.0": datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc),
        "1.0.1": datetime(
            2026, 6, 2, 11, 0, tzinfo=timezone.utc
        ),  # earliest unyanked file
    }
    assert registry.homes == ("https://github.com/o/lib",)


@pytest.mark.parametrize("failure", [OSError("down"), ValueError("bad json")])
def test_pypi_failures_are_capability_errors(monkeypatch, failure):
    from mergeset import depends

    def boom(url, timeout=None):
        raise failure

    monkeypatch.setattr("urllib.request.urlopen", boom)
    with pytest.raises(CapabilityError):
        depends.pypi_registry("lib-pkg")


@pytest.mark.parametrize(
    "subject, version, matches",
    [
        (
            "**CI** Formatted code + Updated version to 0.2.125 [skip ci]",
            "0.2.125",
            True,
        ),
        ("Bump version to v1.2", "1.2", True),
        ("Bumped version to 1.2", "1.2", True),
        ("Updated version to 0.2.10 [skip ci]", "0.2.1", False),
        ("Updated version to 0.2.1.post1", "0.2.1", False),
        ("Updated version to 0.2.1-rc1", "0.2.1", False),
        ("Updated version to 1.0.0", "1.0", False),
        ("fix the regression from 1.0.1", "1.0.1", False),
    ],
)
def test_the_bump_subject_names_exactly_one_version(
    monkeypatch, subject, version, matches
):
    from mergeset.depends import gh_release_contains

    _fake_gh(monkeypatch, commits=(("bump", subject),), ahead=("bump",))
    assert gh_release_contains(LIB, "sha12", version) is (True if matches else None)


def test_a_404_is_read_from_gh_s_message_not_from_the_commit_hash(monkeypatch):
    from mergeset import depends

    def gh(*args, **kwargs):
        raise CapabilityError(
            f"`gh {args[0]} {args[1]}` failed: gh: Bad Gateway (HTTP 502)"
        )

    monkeypatch.setattr(depends, "_gh", gh)
    with pytest.raises(CapabilityError):  # not mistaken for "no such tag"
        depends._is_ahead("o/lib", "ab404cd", "v1.0.1")


# --- a repository that moved ---------------------------------------------------------------


def _moved_forge(bodies, *, state="OPEN", moved=(("old/", "new/"),)):
    """As GitHub: a change is read under its repository's old name and its new one."""
    asked = []

    def state_of(ref):
        asked.append(str(ref))
        name = ref.repo
        for old, new in moved:
            name = name.replace(old, new)
        now = f"{name}#{ref.number}"
        return {
            "state": "OPEN" if now == "new/app#5" else state,
            "merge_commit": "c",
            "body": bodies.get(now, ""),
            "repo": name.title(),
        }

    return state_of, asked


@pytest.mark.parametrize("asking", ["new/app", "old/app"])
@pytest.mark.parametrize("named", ["new/app", "old/app"])
def test_a_dependency_in_the_same_repository_under_another_name(asking, named):
    bodies = {"new/app#5": f"Depends-On: {named}#3"}
    state_of, _ = _moved_forge(bodies, state="MERGED")
    for body in (None, bodies["new/app#5"]):
        report = check_change(
            ChangeRef(asking, 5), body=body, state_of=state_of, released=releases(False)
        )
        assert report.ready and report.change == "new/app#5"
        assert [str(d.ref) for d in report.dependencies] == ["new/app#3"]


@pytest.mark.parametrize("asking", ["new/app", "old/app"])
def test_a_cycle_through_an_old_name_is_one(asking):
    bodies = {
        "new/app#5": "Depends-On: old/lib#1",
        "new/lib#1": "Depends-On: old/app#5",
    }
    state_of, asked = _moved_forge(bodies)
    report = check_change(ChangeRef(asking, 5), state_of=state_of)
    assert "new/app#5 -> new/lib#1 -> new/app#5 is a cycle" in report.blocked[0].reason
    assert len(asked) == len(set(asked))
    # And when the forge has the text from before an edit
    bodies["new/app#5"] = ""
    body = "Depends-On: new/lib#1"
    assert check_change(ChangeRef(asking, 5), body=body, state_of=state_of).blocked


def test_what_was_read_under_another_name_is_not_read_again():
    """So it is followed past the limit too, which is on what is read."""
    bodies = {
        "new/app#5": "Depends-On: new/lib#1",
        "new/lib#1": "Depends-On: old/app#5",
    }
    state_of, asked = _moved_forge(bodies)
    assert check_change(ChangeRef("old/app", 5), state_of=state_of, follow=0).blocked
    assert asked == ["old/app#5", "new/lib#1"]


def test_the_order_of_changes_asked_for_by_their_old_names():
    bodies = {
        "new/app#5": "Depends-On: old/lib#1",
        "new/lib#1": "Depends-On: old/core#2",
        "new/core#2": "",
    }
    asked = [ChangeRef("old/app", 5), ChangeRef("old/lib", 1), ChangeRef("old/core", 2)]

    def order():
        state_of, _ = _moved_forge(bodies)
        reports = [check_change(ref, state_of=state_of) for ref in asked]
        assert [r.change for r in reports] == [str(r.ref) for r in reports]
        return landing_order({r.ref: [d.ref for d in r.dependencies] for r in reports})

    assert list(map(str, order())) == ["new/core#2", "new/lib#1", "new/app#5"]
    bodies["new/core#2"] = "Depends-On: old/app#5"
    with pytest.raises(MergesetError, match="cycle"):
        order()


def test_the_report_keeps_the_older_names_that_were_written():
    text = "Depends-On: old/lib#1, new/lib#1, new/lib#2, Old/Lib#1"
    state_of, _ = _moved_forge({"new/app#5": text})
    report = check_change(ChangeRef("new/app", 5), state_of=state_of)
    assert [list(map(str, d.also_named)) for d in report.dependencies] == [
        ["old/lib#1"],
        [],
    ]
    assert report.to_jdict()["dependencies"][0]["also_named"] == ["old/lib#1"]
    # And a line that cannot be read is said of the change by its name of now
    state_of, _ = _moved_forge({"new/app#5": "Depends-On: the library"})
    report = check_change(ChangeRef("old/app", 5), state_of=state_of)
    assert report.errors and report.change == "new/app#5"


def test_a_cycle_of_others_through_an_old_name_is_one():
    bodies = {
        "new/app#5": "Depends-On: new/lib#1",
        "new/lib#1": "Depends-On: old/lib#2",
        "new/lib#2": "Depends-On: old/lib#1",
    }
    report = check_change(ChangeRef("new/app", 5), state_of=_moved_forge(bodies)[0])
    assert "is a cycle" in report.waiting[0].reason


def test_two_names_of_one_change_are_reported_once_with_the_strongest_ask():
    refs = declared("Depends-On: old/lib#1, new/lib#1 (released), old/lib#2 (landed)")
    asked = []

    def released(ref, sha):
        asked.append(str(ref))
        return None

    report = check(
        refs, state_of=_moved_forge({}, state="MERGED")[0], released=released
    )
    assert [(str(d.ref), d.status) for d in report.dependencies] == [
        ("new/lib#1", UNKNOWN),  # it makes no release, and one is asked for
        ("new/lib#2", READY),
    ]
    assert asked == ["new/lib#1"]
    needs = {ChangeRef("new/app", 5): [d.ref for d in report.dependencies]}
    assert len(landing_order(needs)) == 3


def test_the_name_of_now_is_read_with_the_state(monkeypatch):
    from mergeset import depends

    answer = {
        "nameWithOwner": "New/Lib",
        "defaultBranchRef": {"name": "main"},
        "pullRequest": {"state": "OPEN", "baseRefName": "main"},
    }
    monkeypatch.setattr(depends, "_graphql", lambda query, **_: {"repository": answer})
    assert "nameWithOwner" in depends._PR_STATE
    assert str(dependency_state(ChangeRef("old/lib", 1)).ref) == "new/lib#1"


@pytest.mark.parametrize("tag", ["2026.01.3", "v2026.01.03"])
def test_a_root_package_s_date_may_be_tagged_with_its_zeros(monkeypatch, tag):
    from mergeset.depends import gh_release_contains

    named = f"refs/tags/{tag}"  # a branch may have the bare name
    _fake_gh(monkeypatch, tags=(named,), ahead=(named,))
    assert gh_release_contains(LIB, "sha12", "2026.1.3") is True
    assert gh_release_contains(LIB, "sha12", "2026.1.30") is None
    commits = (("bump", f"Bump version to {tag}"),)
    _fake_gh(monkeypatch, commits=commits, ahead=("bump",))
    assert gh_release_contains(LIB, "sha12", "2026.1.3") is True


def test_a_subject_that_reverts_and_bumps_is_a_bump(monkeypatch):
    from mergeset.depends import gh_release_contains

    commits = (("bump", 'Revert "feat: x" and bump version to 1.0.1 (#12)'),)
    _fake_gh(monkeypatch, commits=commits)
    assert gh_release_contains(LIB, "sha12", "1.0.1") is False


def test_a_bump_of_something_else_is_not_the_package_s_and_is_read_fast(monkeypatch):
    import time

    from mergeset.depends import gh_release_contains

    subjects = ("Bump version boto3 to 1.0.1", "bump version " + "1" * 30_000)
    commits = tuple((f"c{i}", subject) for i, subject in enumerate(subjects))
    _fake_gh(monkeypatch, commits=commits, ahead=("c0", "c1"))
    start = time.perf_counter()
    assert gh_release_contains(LIB, "sha12", "1.0.1") is None
    assert time.perf_counter() - start < 1


@pytest.mark.parametrize(
    "subject",
    [
        "Bump version from 1.0.1 to 1.0.2",
        "Bump version: 1.0.1 \u2192 1.0.2",
        "Bump version 1.0.1 => 1.0.2",
        'Bump version "1.0.1" to version "1.0.2"',
        "Bump version from v1.0.1 To v1.0.2",
    ],
)
def test_a_bump_from_one_version_to_another_releases_the_second(monkeypatch, subject):
    from mergeset.depends import gh_release_contains

    _fake_gh(monkeypatch, commits=(("bump", subject),), ahead=("bump",))
    assert gh_release_contains(LIB, "sha12", "1.0.1") is None
    assert gh_release_contains(LIB, "sha12", "1.0.2") is True


def test_a_root_bump_reverted_before_the_release_does_not_decide(monkeypatch):
    from mergeset.depends import gh_release_contains

    subject = "Updated version to 1.0.1"
    commits = (("again", subject), ("undo", f'Revert "{subject}"'), ("old", subject))
    _fake_gh(monkeypatch, commits=commits, ahead=("again",))
    assert gh_release_contains(LIB, "sha12", "1.0.1") is True


def test_a_root_package_with_only_pre_releases_and_no_tag_waits():
    seams, _ = _registry((), tags=None)
    answer = registry_release(LIB, "sha12", **seams)
    assert not answer and answer is not None and "no stable version on PyPI" in answer.what


def test_the_revert_of_a_root_bump_alone_denies_and_never_confirms(monkeypatch):
    from mergeset.depends import gh_release_contains

    commits = (("undo", 'Revert "Bump version to 1.0.1"'),)
    _fake_gh(monkeypatch, commits=commits)
    assert gh_release_contains(LIB, "sha12", "1.0.1") is False
    _fake_gh(monkeypatch, commits=commits, ahead=("undo",))
    assert gh_release_contains(LIB, "sha12", "1.0.1") is None
