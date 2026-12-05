"""The agent-facing documents must name only commands, flags and functions that exist.

An agent runs what its skill says, verbatim. When a flag is renamed or a keyword
argument dropped, the code's own tests stay green while every agent that reads
the old instruction fails, or worse, runs something that quietly means another
thing. These tests read the documents as an agent would and check each command
against the CLI's own ``--help`` and each library call against the function's
signature, so the documents cannot drift from the code without a red test.

What is checked, in every document of :data:`AGENT_DOCS` (the skill, the
analyst agent and the README):

- every ``mergeset <subcommand> ...`` command, in a fenced block or an inline
  code span (line continuations joined): the subcommand exists, and every flag
  it passes is one that subcommand accepts;
- every flag-only fragment (a fenced line or an inline span starting with
  ``--``): some subcommand accepts it;
- every fenced ``python`` block: it parses, each name imported from
  ``mergeset`` exists, and each keyword passed to one of those names is a
  parameter of it.

More documents (a reference kept in another repository, say) are checked when
their paths are listed in the ``MERGESET_EXTRA_AGENT_DOCS`` environment
variable, separated by ``os.pathsep``.
"""

import ast
import contextlib
import io
import inspect
import os
import re
import shlex
from pathlib import Path

import pytest

import mergeset
import mergeset.cli as cli

REPO = Path(__file__).resolve().parent.parent

AGENT_DOCS = [
    REPO / "mergeset" / "data" / "skills" / "mergeset" / "SKILL.md",
    REPO / ".claude" / "agents" / "mergeset-analyst.md",
    REPO / "README.md",  # agents read it too, and copy its commands
]

_EXTRA = [
    Path(p).expanduser()
    for p in os.environ.get("MERGESET_EXTRA_AGENT_DOCS", "").split(os.pathsep)
    if p.strip()
]

_FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.M | re.S)
_INLINE = re.compile(r"`([^`\n]+)`")
_COMMAND = re.compile(
    r"(?<![/\w-])mergeset\s+([a-z][a-z-]*)"
)  # not a path like owner/mergeset
_FLAG = re.compile(r"^--?[A-Za-z][\w-]*")


def _subcommands():
    return {f.__name__.replace("_", "-") for f in cli._dispatch_funcs}


@pytest.fixture(scope="module")
def cli_flags():
    """Flags per subcommand, read once from ``mergeset <subcommand> --help``."""
    flags = {}
    for sub in sorted(_subcommands()):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
            cli.main([sub, "--help"])  # argparse may exit or the dispatcher return
        flags[sub] = set(re.findall(r"(?<![\w-])(--?[A-Za-z][\w-]*)", out.getvalue()))
    return flags


def _code_texts(markdown):
    """Fenced blocks (language, joined text) and inline spans, as an agent reads them."""
    fenced = [
        (lang, body.replace("\\\n", " ")) for lang, body in _FENCE.findall(markdown)
    ]
    prose = _FENCE.sub("", markdown)
    return fenced, _INLINE.findall(prose)


def _tokens(text):
    try:
        return shlex.split(text, comments=True)
    except ValueError:  # an unbalanced quote in an illustrative fragment
        return text.split()


def _flag_tokens(tokens):
    return [_FLAG.match(t).group(0) for t in tokens if _FLAG.match(t)]


def _problems(path, cli_flags):
    """Every command, flag and call in one document that the code does not have."""
    markdown = path.read_text()
    fenced, inline = _code_texts(markdown)
    every_flag = set().union(*cli_flags.values())
    problems = []

    def check_line(line, where):
        m = _COMMAND.search(line)
        if m:
            sub = m.group(1)
            if sub not in cli_flags:
                problems.append(f"{where}: no subcommand {sub!r} in {line!r}")
                return
            for flag in _flag_tokens(_tokens(line[m.end() :])):
                if flag not in cli_flags[sub]:
                    problems.append(f"{where}: `mergeset {sub}` has no {flag}")
        elif line.lstrip().startswith("--"):
            for flag in _flag_tokens(_tokens(line)):
                if flag not in every_flag:
                    problems.append(f"{where}: no subcommand accepts {flag}")

    for lang, body in fenced:
        if lang == "python":
            problems.extend(f"{path.name}: {p}" for p in _python_problems(body))
            continue
        for line in body.splitlines():
            check_line(line, f"{path.name} (fenced)")
    for span in inline:
        check_line(span, f"{path.name} (inline)")
    return problems


def _python_problems(source):
    """Names imported from ``mergeset`` exist, and calls to them pass real keywords."""
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [f"python block does not parse: {e}"]
    imported = {
        alias.asname or alias.name: alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "mergeset"
        for alias in node.names
    }
    problems = [
        f"mergeset has no {name!r}"
        for name in imported.values()
        if not hasattr(mergeset, name)
    ]
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        name = imported.get(node.func.id)
        if not name or not hasattr(mergeset, name):
            continue
        params = inspect.signature(getattr(mergeset, name)).parameters
        if any(p.kind is p.VAR_KEYWORD for p in params.values()):
            continue
        problems.extend(
            f"{name}() has no keyword {kw.arg!r}"
            for kw in node.keywords
            if kw.arg and kw.arg not in params
        )
    return problems


@pytest.mark.parametrize("path", AGENT_DOCS, ids=lambda p: p.name)
def test_bundled_agent_documents_match_the_code(path, cli_flags):
    assert path.is_file(), f"agent document moved or missing: {path}"
    assert _problems(path, cli_flags) == []


@pytest.mark.skipif(not _EXTRA, reason="MERGESET_EXTRA_AGENT_DOCS not set")
@pytest.mark.parametrize("path", _EXTRA, ids=lambda p: p.name)
def test_extra_agent_documents_match_the_code(path, cli_flags):
    assert path.is_file(), f"MERGESET_EXTRA_AGENT_DOCS names a missing file: {path}"
    assert _problems(path, cli_flags) == []


def test_the_checker_catches_a_renamed_flag(tmp_path, cli_flags):
    """The check must be able to fail, or it is not a check."""
    doc = tmp_path / "stale.md"
    doc.write_text(
        "```bash\n"
        "python -m mergeset prs OWNER/REPO --repo . \\\n"
        "    --validate-stage 'test:pytest --strict' --merge-ony\n"
        "```\n"
        "Then `mergeset branches a b --base main --old-flag`, and `--nope`.\n"
        "```python\n"
        "from mergeset import analyze, no_such_thing\n"
        "analyze('.', [], bse='main')\n"
        "```\n"
    )
    found = "\n".join(_problems(doc, cli_flags))
    assert "--merge-ony" in found
    assert "--old-flag" in found
    assert "--nope" in found
    assert "no_such_thing" in found
    assert "'bse'" in found
    assert "--strict" not in found  # inside a quoted stage: not mergeset's flag
