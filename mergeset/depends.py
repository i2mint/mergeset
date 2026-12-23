"""Cross-repo dependencies: a change that needs changes in other repositories.

A change in one repository can need a change in another: a consumer calls a function
its library gains in a change of its own. Land the consumer first and its CI runs
against the old library and fails, or, worse, passes against a stale copy and breaks
after landing. Git cannot see this: the two changes live in different object
databases. So the change says it, the way Zuul's ``Depends-On`` does [1]: one line
in its description per change it needs::

    Depends-On: https://github.com/owner/lib/pull/12
    Depends-On: owner/lib#12
    Depends-On: #12                       (this repository: landing is enough)
    Depends-On: owner/lib#12 (landed)     (merged is enough: no release needed)
    - **Depends-On:** owner/lib#12        (bold, or a list item, a task included)

A dependency is **ready** when it has landed and, where consumers install releases
rather than the default branch, when a release contains it. That second half is what
makes a cross-repo order more than "merge A before C": a package consumer installs
``lib`` from its registry, so C's CI sees A only once A is *published*. Unless a line
says ``(landed)`` or ``(released)``, :func:`check` asks the ``released`` strategy, and
a repository that makes no releases needs only the merge. A dependency in the declaring
change's own repository needs only the merge too (:func:`declared`, given ``repo``): the change is
built on that repository's default branch, never on a release of itself.

Four facts are told apart, because each wants a different action:

- **waiting**: open, or landed and not yet released. Time fixes it; land later
  (:func:`wait_until_ready`) or let a sweep come back.
- **blocked**: closed without landing, or waiting in turn for the change that declares it
  (:func:`check_change` names the cycle). Time will not fix it; a person re-points or
  removes a line. A dependency held by a cycle of other changes is waiting, and its
  reason names that cycle.
- **unknown**: its state could not be read. Never taken as ready.
- **ready**: landed (and released where that is asked).

Nothing here merges anything. A lander (a person, a hook before a merge, a sweep)
asks :func:`check` and refuses or waits; :func:`landing_order` orders a set of changes
across repositories so each lands after what it needs.

Lines inside fenced code blocks and quoted lines are not declarations: a description
that *explains* ``Depends-On`` does not depend on its example.

References:
    1. Zuul project. Cross-project dependencies (``Depends-On``).
       https://zuul-ci.org/docs/zuul/latest/gating.html#cross-project-dependencies

>>> declared('Fixes the reader.\\nDepends-On: owner/lib#12', repo='owner/app')
(ChangeRef(repo='owner/lib', number=12, needs=None),)
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import timedelta
from dataclasses import dataclass, field, replace
from functools import lru_cache
from graphlib import CycleError, TopologicalSorter
from typing import (
    TYPE_CHECKING,
    Callable,
    Dict,
    Iterable,
    Iterator,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)
from urllib.parse import quote

from mergeset.base import CapabilityError, MergesetError

if TYPE_CHECKING:  # pragma: no cover
    from datetime import datetime

#: The trailer a description declares a dependency with (Zuul's word).
TRAILER = "Depends-On"

#: What a line may ask of a dependency, after the reference: merged is enough, or a
#: release must contain it. Absent, the ``released`` strategy decides.
LANDED = "landed"
RELEASED = "released"
NEEDS = (LANDED, RELEASED)

#: The four states a dependency is reported in.
READY = "ready"
WAITING = "waiting"
BLOCKED = "blocked"
UNKNOWN = "unknown"

#: Seconds one ``gh`` call may take.
CALL_TIMEOUT = 30.0

#: How many changes, besides a change's own dependencies, are read to find a cycle: each is
#: a ``gh`` call, and the answer without them is already "not yet".
FOLLOW = 20

#: Default seconds between two looks in :func:`wait_until_ready`.
POLL_SECONDS = 30.0

#: The line, bold or not: ``Depends-On: x``, ``**Depends-On:** x``, ``**Depends-On: x**``.
_LINE = re.compile(
    rf"(?P<open>[*_`]{{0,3}}){TRAILER}(?P<close>[*_`]*\s*(?P<colon>:?)\s*[*_`]*)(?P<refs>.*)",
    re.IGNORECASE,
)
#: A bullet or a number; and a checkbox, which says nothing about landing, so a ticked one
#: declares as much as an empty one.
_BULLET = re.compile(r"(?:[-*+]|\d{1,9}[.)])(?:\s+|$)")
_CHECKBOX = re.compile(r"\[[ xX]\](?:\s+|$)")
_HEADING = re.compile(r"#{1,6}(?:\s+|$)")
_RULE = re.compile(r"([-*_])(?:\s*\1){2,}\s*")
#: Under a line of text, either makes it a heading.
_UNDERLINE = re.compile(r"=+|-+")
_NAMES_A_CHANGE = re.compile(r"#\d|/(?:pull|issues)/\d")
#: What begins with a change, or a link to one, whatever comes after. "and" or "PR" may be
#: said before it.
_LEADS_WITH_A_CHANGE = re.compile(
    r"(?:and\s+)?(?:(?:PRs?|pull requests?)[\s:]*)?\(?(?:<|\[(?:[^\]]*\]\()?)?"
    r"(?:(?:https?://|(?:www\.)?github\.com/)\S+/(?:pull|issues)/\d|(?:[\w.-]+/[\w.-]+)?#\d)",
    re.IGNORECASE,
)
#: How a template's line is filled in when there is nothing to name.
_NOTHING = frozenset({"", "none", "nothing", "no", "n/a", "na"})
#: One piece of a ``Depends-On`` line: a reference, what it needs, or a separator.
_TOKEN = re.compile(
    r"""\s*(?:
      (?P<url>https?://(?:www\.)?github\.com/(?P<urepo>[\w.-]+/[\w.-]+)/pull/(?P<un>\d+)/?)
     |(?P<short>(?P<srepo>[\w.-]+/[\w.-]+)?\#(?P<sn>\d+))
     |\(\s*(?P<needs>landed|released)\s*\)
     |(?P<sep>,|;|\band\b)
     |(?P<end>\.(?=\s|$))
    )""",
    re.IGNORECASE | re.VERBOSE,
)
_FENCE = re.compile(r"`{3,}|~{3,}")
#: Stronger asks win when one change is declared twice.
_STRENGTH = {LANDED: 0, None: 1, RELEASED: 2}


@dataclass(frozen=True)
class ChangeRef:
    """A change in a repository on the forge, as a dependency names it.

    ``needs`` is what the declaring line asked: :data:`LANDED`, :data:`RELEASED`, or
    ``None`` (let the ``released`` strategy decide). The repository is compared without
    case, as the forge does.

    >>> str(ChangeRef('Owner/Lib', 12))
    'owner/lib#12'
    >>> ChangeRef('owner/lib', 12).url
    'https://github.com/owner/lib/pull/12'
    """

    repo: str
    number: int
    needs: Optional[str] = field(default=None, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "repo", self.repo.lower())

    def __str__(self) -> str:
        return f"{self.repo}#{self.number}"

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}/pull/{self.number}"


def _refs_in(text: str, *, repo: Optional[str]) -> Tuple[ChangeRef, ...]:
    """Every reference in the text of one ``Depends-On`` line, in order. Anything that
    is neither a reference, a ``(landed)``/``(released)`` after one, nor a separator
    raises ``ValueError``: a reference nobody can check must not pass unread."""
    refs: list = []
    at = 0
    while at < len(text):
        if not text[at:].strip():
            break
        m = _TOKEN.match(text, at)
        if not m or m.end() == at:
            raise ValueError(
                f"cannot read {text[at:].strip()!r} in a {TRAILER} line: write a pull "
                "request url, owner/name#N or #N, optionally followed by (landed) or "
                "(released), one or more per line separated by commas"
            )
        at = m.end()
        if m.group("needs"):
            if not refs:
                raise ValueError(
                    f"({m.group('needs')}) follows no reference in {text!r}"
                )
            last = refs[-1]
            refs[-1] = ChangeRef(last.repo, last.number, m.group("needs").lower())
        elif m.group("url") or m.group("short"):
            owner_repo = m.group("urepo") or m.group("srepo") or repo
            if not owner_repo:
                raise ValueError(
                    f"{m.group(0).strip()!r} names no repository; write owner/name"
                    f"{m.group(0).strip()}"
                )
            refs.append(ChangeRef(owner_repo, int(m.group("un") or m.group("sn"))))
    return tuple(refs)


def parse_ref(text: str, *, repo: Optional[str] = None) -> ChangeRef:
    """One reference: a PR url, ``owner/name#N``, or ``#N`` in ``repo``.

    >>> parse_ref('https://github.com/a/b/pull/7')
    ChangeRef(repo='a/b', number=7, needs=None)
    >>> parse_ref('#7', repo='a/b')
    ChangeRef(repo='a/b', number=7, needs=None)
    >>> parse_ref('#7')
    Traceback (most recent call last):
      ...
    ValueError: '#7' names no repository; write owner/name#7
    """
    refs = _refs_in(text.strip(), repo=repo)
    if len(refs) != 1:
        raise ValueError(f"{text!r} is not one change reference")
    return refs[0]


@dataclass(frozen=True)
class _Prose:
    """A line of a description that a person meant as text."""

    #: Without its bullet or number, its checkbox and its ``##``.
    text: str
    indent: int
    is_item: bool = False
    #: A heading, or a rule: what is under it is another part of the description.
    is_break: bool = False
    #: Right under a line of text, with no blank line between.
    adjacent: bool = False

    @property
    def wraps(self) -> bool:
        """Whether it goes on with the paragraph above it."""
        return self.adjacent and not (self.is_item or self.is_break)


def _code_spans_and_comments(text: str) -> Iterator[Tuple[int, int]]:
    """Where each ``<!--`` that is not in a code span of ``text`` starts, and its comment
    ends: -1 when it is not closed there."""
    marks = list(re.finditer(r"`+|<!--", text))
    last = {m.group(): m.start() for m in marks}  # of each length of backticks
    code, upto = "", 0
    for mark in marks:
        if mark.start() < upto:
            continue
        if code:
            code = "" if mark.group() == code else code
        elif mark.group() != "<!--":
            code = mark.group() if last[mark.group()] > mark.start() else ""
        else:
            end = text.find("-->", mark.start())
            upto = end + len("-->") if end >= 0 else 0
            yield mark.start(), upto or -1


def _without_comments(
    text: str, *, closed_below: bool, in_text: bool = False
) -> Tuple[str, bool]:
    """A line without its HTML comments, and whether one goes on below it.

    One that begins the line hides all until it is closed. One in a line of text, or in a
    line that only goes on with one (``in_text``), must be closed in the same paragraph
    (``closed_below``), and is text otherwise.

    >>> _without_comments('a <!-- b --> c, `<!--` d', closed_below=False)
    ('a  c, `<!--` d', False)
    >>> _without_comments('- <!-- a', closed_below=False)
    ('- ', True)
    >>> _without_comments('a <!-- b', closed_below=False)
    ('a <!-- b', False)
    """
    kept, at = [], 0
    for start, end in _code_spans_and_comments(text):
        if end < 0:
            before = "".join([*kept, text[at:start]])
            rest = before
            while bullet := _BULLET.match(rest):
                rest = rest[bullet.end() :]
            if closed_below or not (in_text or rest.strip()):
                return before, True
            break
        kept.append(text[at:start])
        at = end
    return "".join([*kept, text[at:]]), False


def _starts_a_block(text: str) -> bool:
    """Whether a line of ``text`` cannot go on with the paragraph above it."""
    return text.startswith((">", "<!--")) or any(
        kind.match(text) for kind in (_BULLET, _FENCE, _HEADING)
    )


def _prose(description: str) -> Iterator[_Prose]:
    """The lines of a description that are not in an HTML comment, a fenced or indented
    code block, or a quote, as GitHub reads them.

    A block taken for open hides every line after it, so its ends are those of CommonMark:
    a fence or a comment closes with the list item it is in, a fence may open on the line
    of the bullet, and a ``<!--`` in a fence is text.
    """
    lines = description.expandtabs(4).splitlines()
    closed_below = [False] * (len(lines) + 1)  # a comment, before the paragraph ends
    for at in range(len(lines) - 1, -1, -1):
        closed_below[at] = "-->" in lines[at] or (
            bool(lines[at].strip()) and closed_below[at + 1]
        )
    fence, in_comment = "", False
    fenced_from = comment_from = 0  # the least indent of a line that is still in it
    items: list = []  # where the text starts, for each list item this line is inside
    in_paragraph, depth = False, 0  # and how many items that paragraph is in
    for at, line in enumerate(lines):
        indent = len(line) - len(line.lstrip())
        if in_comment and line.strip() and indent < comment_from:
            in_comment = False  # with the list item it is in
        was_comment = in_comment
        if in_comment:
            _, closed, line = line.partition("-->")
            in_comment = not closed
        text = line.strip()
        if not text:
            in_paragraph = in_paragraph and was_comment
            continue
        indent = len(line) - len(line.lstrip())
        if fence and indent >= fenced_from:
            closes = set(text) == {fence[0]} and len(text) >= len(fence)
            if closes and indent < fenced_from + 4:
                fence = ""
            continue
        fence = ""
        adjacent, in_paragraph = in_paragraph, False
        if not adjacent or _starts_a_block(text) or _RULE.fullmatch(text):
            while items and indent < items[-1]:
                items.pop()
        inside = items[-1] if items else 0
        # Indented by four from the text it is in, a line is code, or goes on with the
        # line of text above it: it opens no block.
        deep = indent >= inside + 4
        if deep and not adjacent or text.startswith(">") and not deep:
            continue
        underlines = adjacent and len(items) == depth and indent >= inside
        if underlines and not deep and _UNDERLINE.fullmatch(text):
            continue
        if _RULE.fullmatch(text) and not deep:
            yield _Prose("", indent, is_break=True, adjacent=adjacent)
            continue
        text, in_comment = _without_comments(
            text, closed_below=closed_below[at + 1], in_text=deep
        )
        starts, is_item = indent, False
        while bullet := _BULLET.match(text):
            text = text[bullet.end() :]
            alone = not text and not bullet.group()[-1].isspace()
            is_item, starts = True, starts + bullet.end() + alone
            if not deep:
                items.append(starts)
        text = text.strip()
        comment_from = items[-1] if items and not text else 0
        opens = _FENCE.match(text)
        # Backticks that close on their own line are code in a line of text.
        if opens and not deep and not (text[0] == "`" and "`" in text[opens.end() :]):
            fence, fenced_from = opens.group(), items[-1] if items else 0
            continue
        if text.startswith(">") or not (text or is_item):
            in_paragraph = adjacent and deep
            continue
        if box := is_item and _CHECKBOX.match(text):
            text = text[box.end() :]
        heading = _HEADING.match(text)
        if heading:
            text = text[heading.end() :]
            closers = text.rstrip("#")
            text = closers.rstrip() if closers[-1:] in ("", " ") else text
        in_paragraph, depth = bool(text) and not heading, len(items)
        yield _Prose(text, indent, is_item, is_break=bool(heading), adjacent=adjacent)


def _plain(refs: str) -> str:
    """``refs`` without the marks of bold and code: neither is in a reference."""
    return re.sub("[*`]", "", refs).strip()


def _only_refs(text: str, *, after: str = "") -> bool:
    """Whether nothing but references is in ``text``, which follows ``after``."""
    try:
        return bool(_plain(text) and _refs_in(after + _plain(text), repo="any/repo"))
    except ValueError:
        return False


def _says_nothing(text: str) -> bool:
    """Whether a template's line was filled in to say that there is nothing to name.

    >>> [_says_nothing(t) for t in ('None (docs only)', '_n/a_.', 'none of the others')]
    [True, True, False]
    """
    around = " _.()-\u2013\u2014"
    said = text.casefold().strip(around)
    word, _, remark = said.partition("(")
    return said in _NOTHING or (
        word.strip(around) in _NOTHING - {""} and not _NAMES_A_CHANGE.search(remark)
    )


def _named_on(line: _Prose) -> Optional[str]:
    """What a ``Depends-On`` line names, maybe nothing; ``None`` when it is not one.

    In code it is an example, unless only the word is and references follow. The colon may
    be missing when only references follow, or nothing does.
    """
    match = _LINE.match(line.text)
    if not match:
        return None
    refs, marks = match.group("refs").strip(), match.group("open")
    if "`" in marks and not ("`" in match.group("close") and _only_refs(refs)):
        return None
    if marks and not match.group("close").strip(" :"):
        refs = refs.removesuffix(marks[::-1])
    if not match.group("colon") and not _only_refs(refs):
        in_a_sentence = line.wraps and not marks
        if refs.strip() or in_a_sentence:
            return None
    return _plain(refs)


def _declarations(description: str) -> Iterator[Tuple[str, bool]]:
    """What each ``Depends-On`` line names, and whether something under it does.

    The two errors do not cost the same. A declaration passed over in silence lets a
    change land before what it needs; a line refused holds it back with a message. So
    under a line with nothing after its colon, or after its last comma:

    - what is only references is read, in any shape;
    - a list item that names a change and says more is refused, and so is a paragraph
      that begins with one; an item that names none is skipped;
    - a heading, or another paragraph that is not in the list, ends it.

    Right under a line that does name something, references alone are read, and so are
    the items after them, up to one that is no change; what begins with one and says more
    is refused, but for an item that is beside that line or further out.
    """
    lines = list(_prose(description))
    at = 0

    def with_what_wraps(line: _Prose, named: str, *, deeper: bool) -> str:
        """``named`` and the lines that go on with it: more references, one that leads
        with a change where more is expected, or, ``deeper``, what is indented under it."""
        nonlocal at
        parts = [named] if named else []
        while at < len(lines) and lines[at].wraps and _named_on(lines[at]) is None:
            text = _plain(lines[at].text)
            more = deeper or not named or parts[-1].endswith(",")
            if not (
                _only_refs(text, after="any/repo#1 ")
                or (more and _LEADS_WITH_A_CHANGE.match(text))
                or (deeper and lines[at].indent > line.indent)
            ):
                break
            parts.append(text)
            at += 1
        return " ".join(parts)

    head: Optional[_Prose] = None  # the last ``Depends-On`` line, while it goes on
    is_open = False  # whether that line leaves something to name
    list_from = 0  # the least indent of an item of its list
    in_list = False  # whether an item was read under a line that names something
    while at < len(lines):
        line, at = lines[at], at + 1
        named = _named_on(line)
        if named is not None:
            whole = with_what_wraps(line, named, deeper=False)
            if whole and _says_nothing(whole):
                head = None
                continue
            head, is_open = line, not named or whole.endswith(",")
            list_from, in_list = line.indent + line.is_item, False
            if whole:
                yield whole, whole != named
            continue
        if head is None:
            continue
        whole = with_what_wraps(line, _plain(line.text), deeper=line.is_item)
        within = line.indent >= list_from
        under = line.adjacent or (in_list and line.is_item and within)
        if _only_refs(line.text) and (is_open or under):
            list_from, in_list = min(list_from, line.indent), line.is_item
        elif (
            under
            and (within or is_open or not line.is_item)
            and not line.is_break
            and _LEADS_WITH_A_CHANGE.match(whole)
        ):
            pass  # refused
        elif not is_open or line.is_break:
            head = None
            continue
        elif line.is_item:
            if not within:
                head = None
                continue
            if not _NAMES_A_CHANGE.search(whole):
                continue
        elif not _LEADS_WITH_A_CHANGE.match(whole):
            if line.indent <= head.indent:
                head = None
            continue
        yield whole, True


def declared(
    text: Optional[str], *, repo: Optional[str] = None
) -> Tuple[ChangeRef, ...]:
    """The changes a description declares it depends on, in order, without repeats.

    ``repo`` (``owner/name``) is the repository the description belongs to, for ``#N``.
    A reference that cannot be read raises ``ValueError``: a declaration nobody can
    check must not pass as no declaration. Lines in HTML comments, code blocks and
    quotes are examples, not declarations. A line may be bold or a list item, and an
    empty one may be followed by a list of what it names. Declared twice, a change keeps
    its strongest ask.
    A change in ``repo`` itself that asks nothing needs only to land
    (:func:`_in_place`): the declaring change is built on that repository's default
    branch. Without ``repo``, every dependency follows the release rule.

    >>> declared('''Body.
    ... Depends-On: a/b#1, https://github.com/c/d/pull/2
    ... depends-on: #3 and e/f#4.
    ... > Depends-On: q/q#9
    ... <!-- Depends-On: q/q#8 -->
    ... ````
    ... ```
    ... Depends-On: x/y#4
    ... ````
    ... Depends-On: a/b#1 (released)''', repo='me/app')  # doctest: +NORMALIZE_WHITESPACE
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
    """
    refs: list = []
    for named, under in _declarations(text or ""):
        try:
            refs += _refs_in(named, repo=repo)
        except ValueError as exc:
            if not under:
                raise
            raise ValueError(
                f"{exc}. {named!r} is read as named by the {TRAILER} line above it; if it "
                f"is not, put a heading between them, or remove that {TRAILER} line"
            ) from None
    return tuple(_in_place(ref, repo) if repo else ref for ref in _strongest(refs))


# --- the state of a dependency --------------------------------------------------------

#: Where a change's state comes from: ``ref -> {'state': 'OPEN'|'MERGED'|'CLOSED',
#: 'merge_commit': sha | None, 'title': str, 'body': str, 'base': branch,
#: 'default_branch': branch, 'repo': 'owner/name'}`` (the last three optional; ``repo`` is
#: the name the repository has now); raises ``CapabilityError`` when it cannot be read.
StateOf = Callable[[ChangeRef], Mapping]

#: Whether a landed change is released: ``(ref, merge_commit) -> str | bool | None``.
#: A release name (a tag, a version, ``name@version``, or several joined by commas) or
#: ``True``: released. ``False`` or ``''``: the repository
#: makes releases and none contains it yet. ``None``: the repository makes no
#: releases, so landing is all a consumer can wait for. ``ref`` has the name its repository
#: has now, whatever the line that declares it says. An :class:`Unreleased` is a
#: ``False`` that says what is still to be released.
Released = Callable[[ChangeRef, str], Union[str, bool, None, "Unreleased"]]


@dataclass(frozen=True)
class Unreleased:
    """Falsy: landed, and ``what`` (the packages, for a person) is not yet in a release.

    >>> bool(Unreleased('lib-js'))
    False
    """

    what: str

    def __bool__(self) -> bool:
        return False


def default_released(
    ref: ChangeRef, merge_commit: str
) -> Union[str, bool, None, Unreleased]:
    """The default ``released``: :func:`mergeset.releases.package_release`, which judges
    each package the change touched (imported when asked: it is built on this module)."""
    from mergeset.releases import package_release

    return package_release(ref, merge_commit)


def _gh(*args: str, timeout: float = CALL_TIMEOUT) -> str:
    try:
        proc = subprocess.run(
            ["gh", *args], capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError:
        raise CapabilityError(
            "The GitHub CLI (`gh`) is not installed; it is how a dependency's state "
            "is read. Install it (https://cli.github.com/) and run `gh auth login`."
        ) from None
    except subprocess.TimeoutExpired:
        raise CapabilityError(f"`gh {args[0]}` took longer than {timeout}s") from None
    if proc.returncode != 0:
        raise CapabilityError(
            f"`gh {' '.join(args[:2])}` failed: {proc.stderr.strip()}"
        )
    return proc.stdout


_PR_STATE = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    defaultBranchRef { name }
    pullRequest(number: $number) {
      state title body baseRefName mergeCommit { oid }
    }
  }
}
"""


def _graphql(query: str, **variables) -> dict:
    args = ["api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        # -F types its value (a number stays a number); -f keeps a string a string,
        # so a repository named "2048" is not sent as an Int.
        args += ["-F" if isinstance(value, int) else "-f", f"{key}={value}"]
    data = json.loads(_gh(*args) or "{}")
    if data.get("errors"):
        raise CapabilityError(data["errors"][0].get("message", "GraphQL error"))
    return data.get("data") or {}


def gh_state(ref: ChangeRef) -> dict:
    """The default ``state_of``: the pull request and its repository's default branch,
    in one GraphQL call."""
    owner, name = ref.repo.split("/", 1)
    repo = (
        _graphql(_PR_STATE, owner=owner, name=name, number=ref.number).get("repository")
        or {}
    )
    pr = repo.get("pullRequest")
    if not pr:
        raise CapabilityError(f"{ref} is not a pull request this account can read")
    return {
        "state": (pr.get("state") or "").upper(),
        "merge_commit": (pr.get("mergeCommit") or {}).get("oid"),
        "title": pr.get("title") or "",
        "body": pr.get("body") or "",
        "base": pr.get("baseRefName") or "",
        "default_branch": (repo.get("defaultBranchRef") or {}).get("name") or "",
        "repo": repo.get("nameWithOwner") or "",
    }


def _now_named(ref: ChangeRef, info: Mapping) -> ChangeRef:
    """``ref`` under the name its repository has now, as ``info`` (:data:`StateOf`) gives
    it: one that moved answers to its old name too, and the two are one change.

    >>> str(_now_named(ChangeRef('old/lib', 1), {'repo': 'New/Lib'}))
    'new/lib#1'
    """
    return replace(ref, repo=info.get("repo") or ref.repo)


_NEWEST_TAG = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    refs(refPrefix: "refs/tags/", first: 1,
         orderBy: {field: TAG_COMMIT_DATE, direction: DESC}) {
      nodes { name }
    }
  }
}
"""

#: A newest tag older than the merge by more than this many days says the repository
#: no longer tags its releases (it publishes without a tag), so a tag cannot tell.
STALE_TAG_DAYS = 30


def tag_release(ref: ChangeRef, merge_commit: str) -> Union[str, bool, None]:
    """The newest tag (by commit date) contains the merge: the fallback of :func:`registry_release`.

    A repository with no tags makes no releases (``None``). Otherwise its newest tag
    either contains the merge commit (its name is returned) or does not (``False``):
    a release made after the merge contains it, one made before does not.

    This reads a tag as a release, which a release workflow that tags what it
    publishes makes true. Two cases it cannot tell, and says so rather than guess: a
    newest tag much older than the merge (:data:`STALE_TAG_DAYS`), from a repository
    that publishes without tagging, raises ``ValueError`` (the dependency is then
    unknown, never ready). A repository holding several packages, tagged per package
    (``name@1.2.3``), reads any package's later release as one; both need a
    registry-aware ``released=`` that asks for the package's version.
    """
    from datetime import datetime

    owner, name = ref.repo.split("/", 1)
    repo = _graphql(_NEWEST_TAG, owner=owner, name=name).get("repository") or {}
    nodes = (repo.get("refs") or {}).get("nodes") or []
    if not nodes:
        return None
    tag = nodes[0]["name"]
    out = _gh(
        "api",
        f"repos/{ref.repo}/compare/{merge_commit}...{tag}?per_page=1",
        "--jq",
        "[.status, .base_commit.commit.committer.date,"
        " (.merge_base_commit.commit.committer.date)] | @tsv",
    ).strip()
    status, merged_at, base_at = (out.split("\t") + ["", "", ""])[:3]
    if status in ("ahead", "identical"):
        return tag
    try:
        gap = datetime.fromisoformat(
            merged_at.replace("Z", "+00:00")
        ) - datetime.fromisoformat(base_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if gap.days > STALE_TAG_DAYS:
        raise ValueError(
            f"its newest tag, {tag}, is {gap.days} days older than the merge, so this "
            "repository's tags may not be its releases: check the registry, then write "
            "(landed) after the reference once the release is out"
        )
    return False


# --- the registry's release ---------------------------------------------------------

#: The text of a file at a repository's default branch, or ``None`` when it has none:
#: ``(repo, path) -> str | None``.
ReadFile = Callable[[str, str], Optional[str]]

#: When a commit was made: ``(repo, sha) -> datetime``.
CommitTime = Callable[[str, str], "datetime"]

#: The name a repository has now, given one it has or had: ``repo -> str | None``.
CurrentName = Callable[[str], Optional[str]]

#: What PyPI says of a package, or ``None`` when it has no such package:
#: ``name -> Registry``.
RegistryOf = Callable[[str], Optional["Registry"]]

#: Whether the release ``version`` contains the merge: ``(ref, merge_commit, version) ->
#: True | False | None``; ``None`` when nothing in the repository can say.
Contains = Callable[[ChangeRef, str, str], Optional[bool]]

PYPI_URL = "https://pypi.org/pypi/{name}/json"


@dataclass(frozen=True)
class Registry:
    """What a package index says of one package."""

    #: ``[(version, uploaded_at)]`` for released (not yanked, not pre-release) versions.
    uploads: Tuple[Tuple[str, "datetime"], ...] = ()
    #: The repository addresses the package names as its home (lower case): its own,
    #: from the project URLs, or empty when it names none.
    homes: Tuple[str, ...] = ()


_PRE_RELEASE = re.compile(
    r"(a|b|rc|alpha|beta|c|pre|preview|dev)[.\-_]?\d*$|\.dev|\.post0?\.dev"
)


def _is_pre_release(version: str) -> bool:
    """Whether pip skips ``version`` by default: ``packaging``'s verdict when it is
    installed (it knows ``1.0rc1.post1``), else a pattern for the common spellings."""
    try:
        from packaging.version import InvalidVersion, Version
    except ImportError:
        return bool(_PRE_RELEASE.search(version.lower()))
    try:
        return Version(version).is_prerelease
    except InvalidVersion:
        return bool(_PRE_RELEASE.search(version.lower()))


def _parse_time(text: str) -> "datetime":
    from datetime import datetime, timezone

    moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _not_found(exc: CapabilityError) -> bool:
    """Whether a failed ``gh`` call was a 404, judged by gh's own message only: the call's
    path (a commit hash may hold "404") is not part of it."""
    text = str(exc).split(" failed: ", 1)[-1]
    return "HTTP 404" in text or "Not Found" in text


@lru_cache(maxsize=256)
def gh_commit_time(repo: str, sha: str) -> "datetime":
    """When the commit was committed, from the GitHub API."""
    return _parse_time(
        _gh("api", f"repos/{repo}/commits/{sha}", "--jq", ".commit.committer.date")
    )


def gh_current_name(repo: str) -> Optional[str]:
    """The name ``repo`` has now: GitHub answers for a repository under the names it had,
    until another one takes the name. ``None`` when there is none by that name, or GitHub
    shows it to nobody (HTTP 451, a takedown). Not remembered: it may change."""
    try:
        return _gh("api", f"repos/{repo}", "--jq", ".full_name").strip() or None
    except CapabilityError as exc:
        if _not_found(exc) or "HTTP 451" in str(exc).split(" failed: ", 1)[-1]:
            return None
        raise


def gh_read_file(repo: str, path: str, *, at: Optional[str] = None) -> Optional[str]:
    """``path`` of ``repo`` at a commit or tag (default: its default branch), or ``None``
    when there is none."""
    import base64
    from urllib.parse import quote

    where = f"?ref={quote(at, safe='')}" if at else ""
    try:
        out = _gh(
            "api", f"repos/{repo}/contents/{quote(path)}{where}", "--jq", ".content"
        )
    except CapabilityError as exc:
        if _not_found(exc):
            return None
        raise
    try:
        return base64.b64decode(out).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def registry_json(
    registry: str, url: str, *, timeout: float = CALL_TIMEOUT
) -> Optional[dict]:
    """The JSON object a package registry serves at ``url``, ``None`` for a 404.
    ``CapabilityError``, naming ``registry``, when it cannot be read."""
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise CapabilityError(f"{registry} answered {exc.code} for {url}") from None
    except Exception as exc:  # URLError, timeouts, IncompleteRead, bad JSON...
        raise CapabilityError(f"{registry} could not be read at {url}: {exc}") from None
    if not isinstance(data, dict):
        raise CapabilityError(f"{registry}'s answer at {url} is not readable")
    return data


def pypi_registry(name: str, *, timeout: float = CALL_TIMEOUT) -> Optional[Registry]:
    """PyPI's record of ``name``: released versions with upload times (yanked files and
    pre-releases left out, which a plain ``pip install`` would not take) and the project's
    home links. ``None`` when PyPI has no such package; ``CapabilityError`` when it
    cannot be read or answers in a shape this does not know."""
    data = registry_json("PyPI", PYPI_URL.format(name=name), timeout=timeout)
    if data is None:
        return None
    try:
        versions = []
        for version, files in (data.get("releases") or {}).items():
            if _is_pre_release(version):
                continue
            times = [
                _parse_time(f["upload_time_iso_8601"])
                for f in files
                if not f.get("yanked") and f.get("upload_time_iso_8601")
            ]
            if times:
                versions.append((version, min(times)))
        info = data.get("info") or {}
        links = [info.get("home_page"), *(info.get("project_urls") or {}).values()]
        homes = tuple(str(link).lower() for link in links if link)
    except (AttributeError, TypeError, ValueError, KeyError) as exc:
        raise CapabilityError(
            f"PyPI's answer for {name} is not readable: {exc}"
        ) from None
    return Registry(tuple(versions), homes)


def _project_name(pyproject: str) -> Optional[str]:
    return _project_field(pyproject, "name")


def _project_field(pyproject: str, key: str) -> Optional[str]:
    """``[project].<key>`` of a ``pyproject.toml`` text, when it is a text, or ``None``.

    >>> _project_field('[build-system]\\nrequires = []\\n[project]\\nname = "my-pkg"\\n', 'name')
    'my-pkg'
    >>> _project_field('[tool.x]\\nname = "no"\\n', 'name') is None
    True
    """
    try:
        import tomllib
    except ImportError:  # Python 3.10
        try:
            import tomli as tomllib
        except ImportError:  # no parser: read the one key by hand
            tomllib = None
    if tomllib is not None:
        try:
            project = tomllib.loads(pyproject.lstrip("\ufeff")).get("project") or {}
            value = project.get(key)
        except (ValueError, AttributeError):
            return None
        return value if isinstance(value, str) and value else None
    match = re.search(
        r"^\[project\]\s*(?:#.*)?$(?P<body>(?:(?!^\[).*\n?)*)",
        pyproject.lstrip("\ufeff"),
        re.MULTILINE,
    )
    if not match:
        return None
    value = re.search(
        rf"^\s*{key}\s*=\s*[\"']([^\"']+)[\"']", match.group("body"), re.MULTILINE
    )
    return value.group(1) if value else None


def _is_ahead(repo: str, base: str, head: str) -> Optional[bool]:
    """Whether ``head`` contains ``base`` (GitHub's compare), ``None`` when ``head`` is
    not a ref of the repository."""
    try:
        status = _gh(
            "api", f"repos/{repo}/compare/{base}...{head}?per_page=1", "--jq", ".status"
        ).strip()
    except CapabilityError as exc:
        if _not_found(exc):
            return None
        raise
    return status in ("ahead", "identical")


def gh_release_contains(
    ref: ChangeRef, merge_commit: str, version: str
) -> Optional[bool]:
    """Whether release ``version`` contains the merge, from the repository's own marks of
    that release, strongest first.

    1. A tag named ``X`` or ``vX``: it names the commit that was built (a bump commit that
       was replayed onto a branch that moved during the run sits above the merge without
       containing it, so the commit alone cannot be trusted).
    2. Failing a tag, the oldest of the latest commits touching ``pyproject.toml`` whose
       subject is a bump to ``X`` (``Updated version to X``, ``Bump version to X``).

    ``None`` when neither exists: the repository cannot say.
    """
    spellings = version_spellings(version)
    # A branch may be named as a date is: `refs/tags/` keeps to the tags.
    dated = [f"refs/tags/{v}{said}" for said in spellings[1:] for v in ("", "v")]
    for tag in (version, f"v{version}", *dated):
        verdict = _is_ahead(ref.repo, merge_commit, tag)
        if verdict is not None:
            return verdict
    said = "|".join(map(re.escape, spellings))
    bump = re.compile(
        r"\b(?:updated|bump(?:ed)?)\s+(?:the\s+)?version:?\s+"
        r"(?:(?:from\s+)?[\"'`]?v?\d\S*\s+(?:to|[-=]>|\u2192)\s+(?:version\s+)?|to\s+)?"
        rf"[\"'`]?v?(?:{said})(?!\w)(?![.+-]\S){NO_NEXT_NUMBER}",
        re.IGNORECASE,
    )
    return _bump_contains(
        ref.repo,
        merge_commit,
        "pyproject.toml",
        bump.search,
        may_be_bump=bump.search,  # its revert may be all that is left of it
    )


#: Not before another number that the subject goes on to: ``1.0.1 to 1.0.2``, ``1.0.1 =>
#: 1.0.2``, ``"1.0.1" to version "1.0.2"`` release the second.
NO_NEXT_NUMBER = (
    r"(?![\"'`]?\s*(?:[Tt][Oo]\b|[-=]>|\u2192)\s*(?:[Vv]ersion\s+)?[\"'`]?[Vv]?\d)"
)


def version_spellings(version: str) -> Tuple[str, ...]:
    """How a repository may write a ``version`` of its index, as it is there first: PyPI
    drops the zeros that a date (a year and a month) is written with.

    >>> version_spellings('1.2.0')
    ('1.2.0',)
    >>> version_spellings('2026.1.3')
    ('2026.1.3', '2026.01.3', '2026.1.03', '2026.01.03')
    >>> version_spellings('2026.11.3'), version_spellings('24.4')
    (('2026.11.3', '2026.11.03'), ('24.4', '24.04'))
    >>> version_spellings('75.3.2'), version_spellings('26.0.1')
    (('75.3.2',), ('26.0.1',))
    """
    parts = version.split(".")
    if not re.match(r"(?:(?:19|20)\d\d|[23]\d)\.(?:[1-9]|1[0-2])(?:\.|$)", version):
        return (version,)
    dated = [i for i in (1, 2) if i < len(parts) and re.fullmatch("[1-9]", parts[i])]
    spellings = [parts]
    for i in dated:
        spellings += [[*s[:i], f"0{s[i]}", *s[i + 1 :]] for s in spellings]
    return tuple(".".join(s) for s in spellings)


def same_version(one: str, other: str) -> bool:
    """Whether two texts say the same numbers: zeros before a number, or at the end, and
    a ``v`` say nothing. What follows the numbers (``rc1``, ``.post1``) is compared as text.

    >>> same_version('2026.01.1', '2026.1.1'), same_version('v1.2', '1.2.0')
    (True, True)
    >>> same_version('1.2', '1.2.1'), same_version('1.2.0rc1', '1.2.0')
    (False, False)
    """

    def plain(version: str) -> str:
        version = re.sub(
            r"(?<!\d)0+(?=\d)", "", version.strip().lower().removeprefix("v")
        )
        numbers = re.match(r"[\d.]*", version).group()
        return re.sub(r"(?:\.0)+$", "", numbers) + version[len(numbers) :]

    return plain(one) == plain(other)


def _bump_contains(
    repo: str,
    merge_commit: str,
    path: str,
    is_bump: Callable[[str], object],
    *,
    may_be_bump: Callable[[str], object] = lambda subject: False,
) -> Optional[bool]:
    """Whether the oldest of the latest commits touching ``path`` whose subject
    ``is_bump`` contains the merge; ``None`` when there is none. A bump that was reverted
    before another one released nothing, or not what was released in the end.

    Without one, a commit whose subject only ``may_be_bump`` rules the release out when it
    does not contain the merge, and never in."""
    out = _gh(
        "api",
        f"repos/{repo}/commits?path={quote(path)}&per_page=100",
        "--jq",
        '.[] | [.sha, (.commit.message | split("\\n")[0])] | @tsv',
    )
    found = perhaps = None
    for line in out.splitlines():  # the newest first
        sha, _, subject = line.partition("\t")
        undone = 0
        while quoted := re.fullmatch(
            r'(Revert|Reapply) "(.*)"(?:\s*\(#\d+\))*\s*', subject
        ):
            undone, subject = undone + (quoted[1] == "Revert"), quoted[2]
        if may_be_bump(subject):
            perhaps = sha
        if not is_bump(subject):
            continue
        if not undone % 2:
            found = sha
        elif found:
            break
    if found:
        return _is_ahead(repo, merge_commit, found)
    denied = perhaps and _is_ahead(repo, merge_commit, perhaps) is False
    return False if denied else None


def registry_release(
    ref: ChangeRef,
    merge_commit: str,
    *,
    read_file: ReadFile = gh_read_file,
    commit_time: CommitTime = gh_commit_time,
    registry_of: RegistryOf = pypi_registry,
    contains: Contains = gh_release_contains,
    current_name: CurrentName = gh_current_name,
    fallback: Optional[Released] = None,
) -> Union[str, bool, None, Unreleased]:
    """The registry's first release of the root Python package that holds the merge.

    For a repository that publishes a Python package (a ``[project].name`` in its default
    branch's ``pyproject.toml``, that PyPI knows and whose project links point back to the
    repository), the candidates are the released versions (no pre-releases, no yanked
    files) uploaded at or after the merge commit's time. Time only picks candidates: a
    release built before the merge can be uploaded after it (queued publish runs, a hotfix
    from another branch), so each one is confirmed by ``contains`` where the repository
    says which commit made it (its bump commit, or a tag). Where it cannot say, the upload
    time decides. The first confirmed version's name is returned; ``False`` when none was
    published since.

    ``fallback`` (default :func:`tag_release`) decides for a repository that is not a
    published Python package: no ``pyproject.toml`` or ``[project]`` name, a name PyPI does
    not know or one that belongs to another project, or a package whose last upload is
    more than :data:`STALE_TAG_DAYS` older than the merge (perhaps it no longer publishes
    there). When a package that PyPI ties to this repository is in that last case and the
    repository has no tag either, its next release is not out yet: it waits, and says so.
    A registry that cannot be read raises ``CapabilityError`` (the dependency is then
    unknown, never ready).

    Only the root package is asked: :func:`mergeset.releases.package_release` is built on
    this one and tells apart a change to another package of the same repository.
    """
    fallback = fallback or tag_release
    pyproject = read_file(ref.repo, "pyproject.toml")
    name = _project_name(pyproject) if pyproject else None
    registry = registry_of(name) if name else None
    if registry is None or not is_home_of(
        registry, ref.repo, current_name=current_name
    ):
        return fallback(ref, merge_commit)
    merged_at = commit_time(ref.repo, merge_commit) if registry.uploads else None
    # None: only pre-releases or yanked files
    if merged_at is None or max(at for _v, at in registry.uploads) < (
        merged_at - timedelta(days=STALE_TAG_DAYS)
    ):
        answer = fallback(ref, merge_commit)  # tags may still tell
        if answer is None and registry.homes:  # else it may be a stranger's
            return Unreleased(name + if_never_released("PyPI", registry))
        return answer
    version = first_release_since(
        merged_at,
        registry.uploads,
        lambda version: contains(ref, merge_commit, version),
    )
    if isinstance(version, Unreleased):
        return Unreleased(name + version.what)
    return version


def if_never_released(index: str, registry: Registry) -> str:
    """What to add to the name of a package that may never be released on ``index``, so
    that nobody waits for it for ever.

    >>> from datetime import datetime
    >>> if_never_released("PyPI", Registry((("1.0", datetime(2024, 5, 1)),)))
    ' (last on PyPI on 2024-05-01: if it is not released there, write (landed) after the reference)'
    >>> if_never_released("npm", Registry())
    ' (not on npm yet: if it is not released there, write (landed) after the reference)'
    """
    last = max((at for _version, at in registry.uploads), default=None)
    if last:
        known = f"last on {index} on {last:%Y-%m-%d}"
    else:
        known = f"{'no stable version' if registry.homes else 'not'} on {index} yet"
    return (
        f" ({known}: if it is not released there, write (landed) after the reference)"
    )


def first_release_since(
    merged_at: "datetime",
    uploads: Iterable[Tuple[str, "datetime"]],
    contains: Callable[[str], Union[bool, None, Unreleased]],
) -> Union[str, bool, Unreleased]:
    """The first version uploaded at or after ``merged_at`` that contains the merge;
    ``False`` when there is none, or an :class:`Unreleased` that says which one was passed
    over and how to go on if it does contain the merge.

    A version nobody can place (``contains`` answers ``None``) is taken to contain it,
    unless it continues an older line (:func:`_continues_an_older_line`), which is built
    from a branch of its own. ``contains`` can also answer an :class:`Unreleased`: no, as
    far as it can tell, with what to say of it.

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
    """
    passed_over = None
    uploads = sorted((at, version) for version, at in uploads)
    for i, (at, version) in enumerate(uploads):
        if at < merged_at:
            continue
        verdict = contains(version)
        if isinstance(verdict, Unreleased):
            passed_over = verdict
        elif verdict is None and _continues_an_older_line(
            version, [earlier for _at, earlier in uploads[:i]]
        ):
            passed_over = Unreleased(
                f" ({version} is out, but reads as a fix of an older line: if it holds "
                "the change, write (landed) after the reference)"
            )
        elif verdict is not False:
            return version
    return False if passed_over is None else passed_over


def _continues_an_older_line(version: str, before: Sequence[str]) -> bool:
    """Whether ``version`` fixes an older line, given those out ``before`` it, in order:
    a higher one is out, and its own line (the same first number) is older than that one.
    A package that starts its numbers again, with a first number it never had, has no
    such line. One that then goes back to its old numbers has one, and waits: its versions
    look like the fixes of an older line, and those do not hold the merge.

    >>> _continues_an_older_line('0.3.81', ['0.3.79', '1.2.5', '0.3.80'])
    True
    >>> _continues_an_older_line('1.0.1', ['2024.1', '1.0.0'])
    False
    >>> _continues_an_older_line('1.1', ['1.0', '2024.1'])
    True
    >>> _continues_an_older_line('1.10', ['1.8', '1.9'])
    False
    """
    highest = max(before, key=_numbers, default=version)
    if _numbers(highest) <= _numbers(version):
        return False
    line = _numbers(version)[:1]
    return any(_numbers(v)[:1] == line for v in before[: before.index(highest)])


def _numbers(version: str) -> Tuple[int, ...]:
    """
    >>> _numbers('v1.10.0-rc.1'), _numbers('0.0'), _numbers('dev')
    ((1, 10), (0,), ())
    """
    numbers = re.match(r"v?(\d+(?:\.\d+)*)", version)
    values = [int(n) for n in numbers.group(1).split(".")] if numbers else []
    while len(values) > 1 and not values[-1]:
        values.pop()
    return tuple(values)


def is_home_of(
    registry: Registry, repo: str, *, current_name: CurrentName = gh_current_name
) -> bool:
    """Whether the package's own links point at ``repo`` (a name PyPI gives to a stranger
    is not this repository's release), under the name it has or one it had: a release
    keeps the address of the day it was made. A package that names no home at all is taken.
    When a link cannot be read and no other one is ``repo``, that is an error, not a "no".

    >>> moved = {'old/lib': 'new/lib', 'new/lib': 'new/lib'}.get
    >>> record = Registry(homes=('https://github.com/old/lib/issues',))
    >>> is_home_of(record, 'new/lib', current_name=moved)
    True
    >>> is_home_of(record, 'new/other', current_name=moved)
    False
    """
    if not registry.homes:
        return True
    linked = dict.fromkeys(  # in order: the answer must not depend on a set's
        match.group("repo").casefold().removesuffix(".git")
        for home in registry.homes
        for match in _GITHUB_REPO.finditer(home)
    )
    if repo.casefold() in linked:
        return True
    now = current_name(repo) if linked else None
    if now is None:
        return False
    unread = None
    for other in linked:
        try:
            if (current_name(other) or "").casefold() == now.casefold():
                return True
        except CapabilityError as exc:  # one of the others may still be this one
            unread = unread or exc
    if unread is not None:
        raise unread
    return False


_GITHUB_REPO = re.compile(r"github\.com/(?P<repo>[\w.-]+/[\w.-]+)", re.IGNORECASE)


@dataclass(frozen=True)
class DependencyState:
    """One declared dependency, and whether the change that declares it may land."""

    ref: ChangeRef
    status: str  # READY | WAITING | BLOCKED | UNKNOWN
    reason: str
    title: str = ""
    merge_commit: Optional[str] = None
    release: Optional[str] = None  # as ``released`` names it (see :data:`Released`)
    #: ``ref`` as the lines that declare it name it, where that is an older name of its
    #: repository.
    also_named: Tuple[ChangeRef, ...] = ()

    @property
    def ready(self) -> bool:
        return self.status == READY

    def to_jdict(self) -> dict:
        return {
            "ref": str(self.ref),
            "url": self.ref.url,
            "needs": self.ref.needs,
            "status": self.status,
            "reason": self.reason,
            "title": self.title,
            "merge_commit": self.merge_commit,
            "release": self.release,
            "also_named": list(map(str, self.also_named)),
        }


def dependency_state(
    ref: ChangeRef,
    *,
    state_of: StateOf = gh_state,
    released: Released = default_released,
) -> DependencyState:
    """Where one dependency stands, under the name its repository has now. Never raises
    for a dependency it cannot read: that is :data:`UNKNOWN`, which is not ready.

    >>> merged = lambda ref: {'state': 'MERGED', 'merge_commit': 'abc', 'title': 't'}
    >>> dependency_state(ChangeRef('a/b', 1), state_of=merged,
    ...                  released=lambda ref, sha: None).status
    'ready'
    >>> dependency_state(ChangeRef('a/b', 1), state_of=merged,
    ...                  released=lambda ref, sha: False).reason
    'landed, not yet in a release'
    """
    [state] = check([ref], state_of=state_of, released=released).dependencies
    return state


def _read(ref: ChangeRef, state_of: StateOf) -> Mapping:
    """What ``state_of`` says of ``ref``, or ``{'unread': why}``."""
    try:
        return state_of(ref)
    except (CapabilityError, OSError, ValueError, KeyError) as exc:
        return {"unread": exc}


def _judged(ref: ChangeRef, info: Mapping, released: Released) -> DependencyState:
    """:func:`dependency_state`, given what was :func:`_read`."""
    if "unread" in info:
        return DependencyState(
            ref, UNKNOWN, f"its state could not be read: {info['unread']}"
        )
    state, title = info.get("state", ""), info.get("title", "")
    commit = info.get("merge_commit")
    if state == "OPEN":
        return DependencyState(ref, WAITING, "still open", title)
    if state == "CLOSED":
        return DependencyState(
            ref, BLOCKED, "closed without landing: re-point or remove the line", title
        )
    if state != "MERGED":
        return DependencyState(ref, UNKNOWN, f"unexpected state {state!r}", title)
    base, default = info.get("base"), info.get("default_branch")
    if base and default and base != default:
        return DependencyState(
            ref,
            WAITING,
            f"merged into {base}, not into {default}: waits until {base} lands",
            title,
            commit,
        )
    if ref.needs == LANDED:
        return DependencyState(ref, READY, "landed", title, commit)
    if not commit:
        return DependencyState(
            ref, UNKNOWN, "landed, but its merge commit is unknown", title
        )
    try:
        release = released(ref, commit)
    except (CapabilityError, OSError, ValueError, KeyError) as exc:
        return DependencyState(
            ref, UNKNOWN, f"landed; its release could not be read: {exc}", title, commit
        )
    if release is None:
        if ref.needs == RELEASED:
            return DependencyState(
                ref,
                UNKNOWN,
                "landed; the line asks for a release and none can be "
                "read from this repository",
                title,
                commit,
            )
        return DependencyState(
            ref, READY, "landed (the repository makes no releases)", title, commit
        )
    if release:
        name = release if isinstance(release, str) else None
        how = f"released in {name}" if name else "released"
        return DependencyState(ref, READY, f"landed and {how}", title, commit, name)
    what = release.what if isinstance(release, Unreleased) else ""
    reason = "landed, not yet in a release" + (f": {what}" if what else "")
    return DependencyState(ref, WAITING, reason, title, commit)


@dataclass(frozen=True)
class DependsReport:
    """Every declared dependency of one change, and whether it may land now."""

    change: str  # the change asking, as ``owner/name#N`` or any label
    dependencies: Tuple[DependencyState, ...] = ()
    #: Declarations that could not be read: the change must not land on them unread.
    errors: Tuple[str, ...] = ()
    #: The change asking, under the name its repository has now (:func:`check_change`).
    ref: Optional[ChangeRef] = None

    @property
    def ready(self) -> bool:
        return not self.errors and all(d.ready for d in self.dependencies)

    @property
    def waiting(self) -> Tuple[DependencyState, ...]:
        return tuple(d for d in self.dependencies if d.status in (WAITING, UNKNOWN))

    @property
    def blocked(self) -> Tuple[DependencyState, ...]:
        return tuple(d for d in self.dependencies if d.status == BLOCKED)

    def to_jdict(self) -> dict:
        return {
            "change": self.change,
            "ready": self.ready,
            "dependencies": [d.to_jdict() for d in self.dependencies],
            "errors": list(self.errors),
        }


def check(
    refs: Iterable[ChangeRef],
    *,
    change: str = "",
    repo: Optional[str] = None,
    state_of: StateOf = gh_state,
    released: Released = default_released,
    workers: int = 8,
) -> DependsReport:
    """Whether a change that declares ``refs`` may land now. The dependencies are read
    in parallel (``workers`` at a time), and reported in the order given, each once and
    under the name its repository has now. ``repo`` is the one the change is in, for a
    dependency that is there too but was written with an older name (:func:`_in_place`).

    >>> states = {1: 'MERGED', 2: 'OPEN'}
    >>> state_of = lambda r: {'state': states[r.number], 'merge_commit': 'c'}
    >>> r = check([ChangeRef('a/b', 1), ChangeRef('a/b', 2)], change='me/app#5',
    ...           state_of=state_of, released=lambda ref, sha: None)
    >>> r.ready, [str(d.ref) for d in r.waiting]
    (False, ['a/b#2'])
    """
    from concurrent.futures import ThreadPoolExecutor

    refs = list(refs)

    def each(judge, items):
        if len(items) <= 1 or workers <= 1:
            return tuple(map(judge, items))
        with ThreadPoolExecutor(min(workers, len(items))) as pool:
            return tuple(pool.map(judge, items))

    infos = each(lambda ref: _read(ref, state_of), refs)
    named = [_now_named(ref, info) for ref, info in zip(refs, infos)]
    info_of = dict(zip(named, infos))
    older: Dict[ChangeRef, Dict[ChangeRef, None]] = {ref: {} for ref in named}
    for now, ref in zip(named, refs):
        if ref != now:
            older[now][ref] = None

    def judged(ref: ChangeRef) -> DependencyState:
        state = _judged(ref, info_of[ref], released)
        return replace(state, also_named=tuple(older[ref]))

    once = _strongest(_in_place(ref, repo) if repo else ref for ref in named)
    return DependsReport(change, each(judged, once))


def _strongest(refs: Iterable[ChangeRef]) -> Tuple[ChangeRef, ...]:
    """Each change once, in order, with the strongest of what its lines ask.

    >>> lib = ChangeRef('a/lib', 1)
    >>> [ref.needs for ref in _strongest([lib, replace(lib, needs=RELEASED)])]
    ['released']
    """
    kept: Dict[ChangeRef, ChangeRef] = {}
    for ref in refs:
        if ref not in kept or _STRENGTH[ref.needs] > _STRENGTH[kept[ref].needs]:
            kept[ref] = ref
    return tuple(kept.values())


def check_change(
    ref: ChangeRef,
    *,
    body: Optional[str] = None,
    state_of: StateOf = gh_state,
    released: Released = default_released,
    follow: int = FOLLOW,
) -> DependsReport:
    """Read change ``ref``'s description (or take ``body``) and check what it declares:
    the one entry point a lander asks.

    Reading the change itself raises (``CapabilityError``): its caller decides what an
    unreadable change means. The report's ``ref`` is the change under the name its
    repository has now; with ``body``, ``state_of`` is asked about it as well, unless
    ``body`` declares nothing. A declaration that cannot be read is in the report's
    ``errors``, and the report is not ready.

    A dependency that is still open may wait for ``ref`` in turn. To see it, what the open
    changes declare is read too, each once: those of the report, ``ref``, and at most
    ``follow`` others.

    >>> check_change(ChangeRef('o/app', 5), body='Depends-On: the library').errors
    ("cannot read 'the library' in a Depends-On line: write a pull request url, owner/name#N or #N, optionally followed by (landed) or (released), one or more per line separated by commas",)
    """
    read: Dict[ChangeRef, Union[Mapping, Exception]] = {}

    def read_once(change: ChangeRef) -> Mapping:
        if change not in read:
            try:
                read[change] = state_of(change)
            except (CapabilityError, OSError) as exc:
                read[change] = exc  # it may have taken half a minute to fail
        if isinstance(read[change], Exception):
            raise read[change]
        read.setdefault(_now_named(change, read[change]), read[change])
        return read[change]

    if body is None:
        body = read_once(ref).get("body") or ""
    try:
        refs = declared(body, repo=ref.repo)
    except ValueError as exc:
        now = _now_named(ref, read.get(ref, {}))
        return DependsReport(str(now), (), (str(exc),), ref=now)
    now = _now_named(ref, _read(ref, read_once) if refs else read.get(ref, {}))
    report = check(
        refs, change=str(now), repo=now.repo, state_of=read_once, released=released
    )
    return _with_cycles_named(
        now,
        replace(report, ref=now),
        state_of=read_once,
        already_read=read,
        follow=follow,
    )


def _with_cycles_named(
    ref: ChangeRef,
    report: DependsReport,
    *,
    state_of: StateOf,
    already_read: Mapping,
    follow: int,
) -> DependsReport:
    """``report`` with the cycles its waiting dependencies are held by named.

    A dependency that waits for ``ref`` in turn is blocked: only a person ends that. One
    held by a cycle of others is still waiting, for them. Only open changes are followed:
    what a landed one declared holds nothing any more. One that cannot be read ends its
    branch, as does the limit ``follow`` on those not ``already_read``: nothing is named
    that was not seen. A change
    counts under the name its repository has now, whatever the line that names it says.
    """
    now: Dict[ChangeRef, ChangeRef] = {}

    def needs(change: ChangeRef) -> Tuple[ChangeRef, ...]:
        info = _read(change, state_of)
        now[change] = _now_named(change, info)
        if info.get("state") != "OPEN":
            return ()
        if now[change] == ref:
            return tuple(dep.ref for dep in report.dependencies)
        try:
            return declared(info.get("body"), repo=now[change].repo)
        except ValueError:
            return ()

    waiting = [dep.ref for dep in report.dependencies if dep.status == WAITING]
    graph: Dict[ChangeRef, Tuple[ChangeRef, ...]] = {}
    ahead = list(waiting)
    for change in ahead:  # grows as it goes: the nearest first
        if change in graph:
            continue
        if change not in already_read:
            if follow <= 0:
                continue
            follow -= 1
        graph[change] = needs(change)
        ahead += graph[change]
    graph = {
        now[change]: tuple(now.get(need, need) for need in needed)
        for change, needed in graph.items()
    }

    def cycle(start: ChangeRef) -> Tuple[ChangeRef, ...]:
        """The shortest one through ``start`` and ``ref``, else any that holds ``start``."""
        came_from = {start: start}
        reached = [start]
        for change in reached:
            for need in graph.get(change, ()):
                if need not in came_from:
                    came_from[need] = change
                    reached.append(need)
        if ref in came_from and graph.get(ref):
            path = [ref]
            while path[-1] != start:
                path.append(came_from[path[-1]])
            return (ref, *reversed(path))
        try:
            TopologicalSorter({c: graph.get(c, ()) for c in reached}).prepare()
        except CycleError as exc:
            return tuple(reversed(exc.args[1]))
        return ()

    def judged(dep: DependencyState) -> DependencyState:
        found = cycle(dep.ref) if dep.status == WAITING else ()
        if not found:
            return dep
        never = f"{' -> '.join(map(str, found))} is a cycle, so none of these can land"
        return replace(
            dep,
            status=BLOCKED if ref in found else WAITING,
            reason=f"{dep.reason}, and {never} until one of their {TRAILER} lines is "
            "removed",
        )

    return replace(report, dependencies=tuple(map(judged, report.dependencies)))


def _in_place(dep: ChangeRef, repo: str) -> ChangeRef:
    """``dep`` as a change in ``repo`` needs it: a dependency in the same repository needs
    only to land, unless its line asks for a release. The declaring change is built on
    that repository's default branch, which holds the dependency once it lands; waiting
    for a release of itself would hold it until the next tag, or forever in a repository
    that tags without releasing.

    >>> _in_place(ChangeRef('Me/App', 3), 'me/app').needs
    'landed'
    >>> _in_place(ChangeRef('me/app', 3, RELEASED), 'me/app').needs
    'released'
    >>> _in_place(ChangeRef('a/lib', 3), 'me/app').needs is None
    True
    """
    if dep.needs is None and dep.repo.casefold() == repo.casefold():
        return replace(dep, needs=LANDED)
    return dep


def wait_until_ready(
    ask: Callable[[], DependsReport],
    *,
    timeout: float,
    interval: float = POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> DependsReport:
    """Ask again every ``interval`` seconds until ready, blocked, or ``timeout``.

    A blocked dependency ends the wait at once: no amount of time lands a change that
    was closed, or waits for the change in turn. The last report is returned either way; read its ``ready``.

    >>> answers = iter([False, False, True])
    >>> ask = lambda: DependsReport('x', (DependencyState(
    ...     ChangeRef('a/b', 1), READY if next(answers) else WAITING, ''),))
    >>> wait_until_ready(ask, timeout=60, interval=1, sleep=lambda s: None).ready
    True
    """
    deadline = clock() + timeout
    report = ask()
    while not report.ready and not report.blocked and clock() + interval <= deadline:
        sleep(interval)
        report = ask()
    return report


def describe(report: DependsReport) -> str:
    """The report in a few lines, for a person or a model.

    >>> print(describe(DependsReport('me/app#5')))
    me/app#5 declares no dependency (no Depends-On line): nothing to wait for.
    """
    if report.errors:
        return "\n".join(
            [f"{report.change} must not land yet: a {TRAILER} line cannot be read."]
            + [f"  {e}" for e in report.errors]
        )
    if not report.dependencies:
        return f"{report.change} declares no dependency (no {TRAILER} line): nothing to wait for."
    head = (
        f"{report.change} may land: every declared dependency is ready."
        if report.ready
        else f"{report.change} must not land yet: "
        f"{len(report.dependencies) - sum(d.ready for d in report.dependencies)} of "
        f"{len(report.dependencies)} declared dependencies not ready."
    )
    lines = [head]
    for d in report.dependencies:
        title = f" ({d.title})" if d.title else ""
        lines.append(f"  {d.status:<8} {d.ref}{title}: {d.reason}")
    return "\n".join(lines)


# --- order across repositories --------------------------------------------------------


def landing_order(
    needs: Mapping[ChangeRef, Sequence[ChangeRef]],
) -> Tuple[ChangeRef, ...]:
    """Every change in ``needs`` (and every change they need), each after what it needs.

    ``needs`` maps a change to the changes it declares. They are told apart by their
    names, so take both from the reports of :func:`check_change` (``ref``, and that of each
    dependency), which have the name of now for a repository that moved. A cycle cannot be
    landed in any order; it raises a ``MergesetError`` naming it.

    >>> a, b, c = ChangeRef('o/a', 1), ChangeRef('o/b', 2), ChangeRef('o/c', 3)
    >>> [str(r) for r in landing_order({c: [a, b], b: [a]})]
    ['o/a#1', 'o/b#2', 'o/c#3']
    >>> landing_order({a: [b], b: [a]})
    Traceback (most recent call last):
      ...
    mergeset.base.MergesetError: these changes depend on each other in a cycle, so no order lands them: o/a#1 -> o/b#2 -> o/a#1
    """
    sorter: TopologicalSorter = TopologicalSorter()
    for change, deps in needs.items():
        sorter.add(change, *deps)
    try:
        return tuple(sorter.static_order())
    except CycleError as exc:
        cycle = exc.args[1]
        raise MergesetError(
            "these changes depend on each other in a cycle, so no order lands them: "
            + " -> ".join(str(r) for r in reversed(cycle))
        ) from None
