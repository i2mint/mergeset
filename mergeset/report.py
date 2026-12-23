"""Rendering an :class:`~mergeset.analysis.Analysis` for humans.

Two renderers: a Markdown report meant to be read in a terminal or a PR comment,
and a single self-contained HTML file (no build step, no CDN) meant to be opened
and poked at. Both are pure functions of the analysis, which is itself derived
from the evaluation log — so a report can always be regenerated without
re-running anything expensive.
"""

from __future__ import annotations

import html
import json
from collections.abc import MutableMapping
from typing import Dict, Iterable, Iterator, List, Optional, Sequence

from mergeset.analysis import Analysis, at_tiers
from mergeset.base import (
    NO_RESOLVER,
    CapabilityError,
    ChangeSet,
    Evaluation,
    Stage,
    Verdict,
    set_key,
)
from mergeset.gitops import printable, shown_name


def stage_breakdown(record: Evaluation) -> str:
    """Where an evaluation's time went, stage by stage; ``''`` if not recorded.

    The actionable version of a duration: "33 s of its 51 s installing
    dependencies" says what to fix, "51 s" does not. The remainder of the
    total -- merging, worktree setup -- is shown as ``other``.

    >>> from mergeset.base import StageRun, ValidationOutcome, Verdict
    >>> v = ValidationOutcome(True, duration=48.5, stages=[
    ...     StageRun('setup', 33.0, 0), StageRun('build', 9.0, 0),
    ...     StageRun('test', 6.5, 0)])
    >>> stage_breakdown(Evaluation(frozenset('a'), Verdict.PASS,
    ...                            validation=v, duration=49.0))
    'setup 33.0 · build 9.0 · test 6.5 · other 0.5'
    >>> v = ValidationOutcome(True, stages=[StageRun('setup', skipped=True),
    ...                                     StageRun('test', 6.0, 0)])
    >>> stage_breakdown(Evaluation(frozenset('a'), Verdict.PASS, validation=v,
    ...                            duration=6.0))
    'setup skipped · test 6.0'
    """
    validation = record.validation
    if validation is None or not validation.stages:
        return ""
    parts = [
        f"{s.name} skipped" if s.skipped else f"{s.name} {s.duration:.1f}"
        for s in validation.stages
    ]
    other = (record.duration or 0) - sum(validation.stage_seconds.values())
    if other >= 0.05:
        parts.append(f"other {other:.1f}")
    return " · ".join(parts)


def _fmt_set(subset: Iterable[str]) -> str:
    return ", ".join(f"`{c}`" for c in sorted(subset)) or "_(none)_"


def markdown_report(analysis: Analysis, *, title: str = "mergeset report") -> str:
    """Render the analysis as Markdown.

    Sections, in the order a reader actually wants them: what to merge, what
    stops the rest, and only then the evidence.
    """
    return printable("\n".join(_markdown_lines(analysis, title)))


def _markdown_lines(analysis: Analysis, title: str) -> Iterator[str]:
    by_id = analysis.by_id
    yield f"# {title}"
    yield ""
    yield (
        f"Base `{analysis.base}` (`{analysis.base_sha[:8]}`) · "
        f"{len(analysis.changes)} candidate changes · "
        f"{_spend(analysis)} · "
        f"{_state(analysis)}"
    )
    yield ""
    if analysis.aborted_phase:
        yield (
            f"> **Aborted during {analysis.aborted_phase}:** {analysis.aborted}. "
            "The validation tiers finished, so the plans below stand; only the "
            f"{analysis.aborted_phase} answer is missing. Fix the cause and "
            "re-run: decided rows are kept, the failed one is asked again."
        )
        yield ""
    elif analysis.aborted_tier:
        yield (
            f"> **Aborted at tier `{analysis.aborted_tier}`:** {analysis.aborted}. "
            "The tiers before it finished, so the plans below hold at the depth "
            f"they reached (see the notes). A plan marked NOT VERIFIED was "
            f"**not** confirmed at `{analysis.aborted_tier}`; the notes say which "
            "others were, and whether by an earlier run. Fix the cause and "
            "re-run: decided rows are kept, the failed one is asked again."
        )
        yield ""
    elif analysis.aborted:
        yield (
            f"> **Aborted:** {analysis.aborted}. The run could not do what it was "
            "asked; what follows is only what had been established before that "
            "point, not an answer. Fix the cause and re-run: decided rows are "
            "kept, the failed one is asked again."
        )
        yield ""

    yield "## Recommended merge plans"
    yield ""
    plans = analysis.merge_plan()
    if (
        analysis.aborted
        and not analysis.aborted_tier
        and not analysis.aborted_phase
        and not any(p["merge"] for p in plans)
    ):
        yield "_No plan: the run aborted before any set was established._"
        plans = []
    elif said := _no_good_set(analysis, plans):
        yield f"_{said}_"
        plans = []
    for plan in plans:
        yield (
            f"### Plan {plan['rank']} — merge {plan['size']} of {len(analysis.changes)}"
            + ("" if plan["verified"] else " — NOT VERIFIED")
            + (" — ORACLE WEAKENED" if plan.get("oracle_weakened") else "")
            + (" — NOT GUARDED" if plan.get("oracle_unguarded") else "")
        )
        yield ""
        for found in analysis.weakenings_of(frozenset(plan["changes"])):
            names = ", ".join(f"`{c}`" for c in found.changes)
            paths = ", ".join(f"`{shown_name(p)}`" for p in found.paths)
            alone = (
                "passes on the rewriting change's own code"
                if found.judged_alone
                else "could not be judged on the rewriting change's own code (which "
                "fails by itself)"
            )
            yield (
                f"> This set passes only under the tests {names} rewrote"
                + (" (one of them)" if len(found.changes) > 1 else "")
                + f". The base's version of {paths} {alone} "
                f"and fails on this set{at_tiers(found.tiers)}. Decide whether the edit "
                "is the intended contract, or weakens a test the other changes "
                "need, before merging."
            )
            yield ""
        if plan.get("oracle_unguarded"):
            yield (
                "> This set holds a change that edits or removes tests, and its "
                "PASS comes from a row recorded without the oracle guard, or with "
                "one that did not show that it ran those tests. Whether "
                "the base's version of those tests still passes was not checked"
                + at_tiers(plan["oracle_unguarded_at"])
                + "."
            )
            yield ""
        if not plan["verified"]:
            yield (
                "> This set was **never merged and validated as a whole**. It is a "
                "combination of per-component answers, and a validator that sees the "
                "whole repository can object to a combination it has never seen. "
                + (
                    "Fix the cause of the abort and re-run before acting on it."
                    if analysis.aborted
                    else "Re-run with a larger budget before acting on it."
                )
            )
            yield ""
        yield "Merge in this order:"
        yield ""
        for i, cid in enumerate(plan["merge"], start=1):
            change = by_id.get(cid)
            meta = change.meta if change else {}
            label = meta.get("title") or (change.head if change else "")
            url = meta.get("url")
            name = f"[`{cid}`]({url})" if url else f"`{cid}`"
            yield f"{i}. {name} — {label}"
        yield ""
        if len(plan["merge"]) < len(plan["changes"]):
            brought = sorted(set(plan["changes"]) - set(plan["merge"]))
            yield (
                f"That merges {len(plan['merge'])} refs and lands "
                f"{len(plan['changes'])} changes: {_fmt_set(brought)} come along "
                "as ancestors of the branches above."
            )
            yield ""
        yield f"Dropped: {_fmt_set(plan['dropped'])} (weight {plan['dropped_weight']})"
        yield ""

    yield "## What stops the rest"
    yield ""
    if analysis.singleton_conflicts:
        yield "**Will not merge onto the base at all** (before any test ran):"
        yield ""
        for cid, files in sorted(analysis.singleton_conflicts.items()):
            shown = (
                ", ".join(f"`{shown_name(f)}`" for f in files[:5]) or "_(unattributed)_"
            )
            yield f"- `{cid}` — {shown}"
        yield ""
    if analysis.textual_conflicts:
        yield "**Textual conflicts** (found by `git merge-tree`, before any test ran):"
        yield ""
        yield "| a | b | files |"
        yield "| --- | --- | --- |"
        for a, b, files in analysis.textual_conflicts:
            shown = (
                ", ".join(f"`{shown_name(f)}`" for f in files[:5]) or "_(unattributed)_"
            )
            more = f" (+{len(files) - 5} more)" if len(files) > 5 else ""
            yield f"| `{a}` | `{b}` | {shown}{more} |"
        yield ""
    # A conflict already explained above -- a pair that clashes textually, or a
    # change that will not merge onto the base at all -- must not reappear here
    # as though validation had had an opinion about it. Nothing was ever run on it.
    explained = {frozenset({a, b}) for a, b, _ in analysis.textual_conflicts}
    explained |= {frozenset({cid}) for cid in analysis.singleton_conflicts}
    unexplained = [
        c
        for c in analysis.conflicts
        if c not in explained and not any(known <= c for known in explained)
    ]
    # A set that failed at the merge itself -- found by merging rather than by
    # the pre-oracle, or a conflict a resolver declined (#44) -- did not "merge
    # cleanly", and must not be listed as though it had.
    unmerged = _merge_failures(analysis)
    assisted = _assisted_failures(analysis)
    did_not_merge = [c for c in unexplained if c in unmerged]
    resolved_then_failed = [
        c for c in unexplained if c not in unmerged and c in assisted
    ]
    semantic = [c for c in unexplained if c not in unmerged and c not in assisted]
    if did_not_merge:
        # Only this run's resolver can have declined for this run: a row an
        # earlier run's resolver declined also answers a run with none.
        pins = getattr(analysis.log, "pins", None)
        ours = getattr(pins, "resolver", None)
        declined = ours not in (None, NO_RESOLVER) and any(
            ours in unmerged[c][1] for c in did_not_merge
        )
        why = (
            "found by merging; the resolver declined"
            if declined
            else ("found by merging")
        )
        yield f"**Did not merge** ({why}):"
        yield ""
        for conflict in sorted(did_not_merge, key=lambda s: (len(s), set_key(s))):
            files = unmerged[conflict][0]
            shown = (
                ", ".join(f"`{shown_name(f)}`" for f in files[:5]) or "_(unattributed)_"
            )
            more = f" (+{len(files) - 5} more)" if len(files) > 5 else ""
            yield f"- {_fmt_set(conflict)} — {shown}{more}"
        yield ""
    if resolved_then_failed:
        yield (
            "**Merged only with an assisted resolution, then failed validation** "
            "(the resolution may be the cause):"
        )
        yield ""
        for conflict in sorted(
            resolved_then_failed, key=lambda s: (len(s), set_key(s))
        ):
            evidence = _failure_evidence(analysis, conflict)
            yield f"- {_fmt_set(conflict)}{evidence}"
        yield ""
    if semantic:
        yield "**Conflicts found by validation** (merged cleanly, still failed):"
        yield ""
        for conflict in sorted(semantic, key=lambda s: (len(s), set_key(s))):
            evidence = _failure_evidence(analysis, conflict)
            yield f"- {_fmt_set(conflict)}{evidence}"
        yield ""
    if (
        not analysis.textual_conflicts
        and not unexplained
        and not analysis.singleton_conflicts
    ):
        if analysis.aborted_tier or analysis.aborted_phase:
            yield "_No conflicts found by the tiers that finished._"
        elif analysis.aborted:
            yield (
                "_Nothing found yet: the run aborted before any conflict was "
                "found, so this is not a finding._"
            )
        elif analysis.exhausted or not analysis.searches:
            yield "_Nothing. Every candidate merges and validates together._"
        else:
            yield (
                "_Nothing found yet: the search stopped (budget) before any "
                "conflict was found, so this is not a finding._"
            )
        yield ""

    yield "## Candidates"
    yield ""
    yield "| change | source | head | weight | files | notes |"
    yield "| --- | --- | --- | --- | --- | --- |"
    for change in sorted(analysis.changes, key=lambda c: c.id):
        files = analysis.files_by_change.get(change.id, [])
        notes = []
        if change.id in analysis.stacks:
            notes.append(f"stacked on `{analysis.stacks[change.id]}`")
        if change.meta.get("draft"):
            notes.append("draft")
        if change.meta.get("ci"):
            notes.append(f"CI {change.meta['ci']}")
        delta = analysis.oracle_deltas.get(change.id)
        if delta:
            notes.append(
                f"oracle: {delta.summary()}" + (" (rewrites)" if delta.rewrites else "")
            )
        yield (
            f"| `{change.id}` | {change.source} | `{change.head}` | "
            f"{analysis.weights.get(change.id, 1.0):.2f} | {len(files)} | "
            f"{'; '.join(notes)} |"
        )
    yield ""

    if len(analysis.components) > 1:
        yield "## Independent components"
        yield ""
        if analysis.components_combined:
            yield (
                "These groups touch no common file, and the validator declared "
                "itself component-local, so they were solved separately and "
                "their answers combine freely."
            )
        else:
            yield (
                "These groups touch no common file, so they were searched "
                "separately to find conflicts cheaply. Their answers were then "
                "**verified globally**: a whole-repo validator can fail on "
                "changes that share no file — a test reading a generated "
                "artifact, a barrel export, a snapshot, a project-wide lint — so "
                "component results are not assumed to combine."
            )
        yield ""
        for i, component in enumerate(analysis.components, start=1):
            yield f"{i}. {_fmt_set(component)}"
        yield ""

    if analysis.notes:
        yield "## Notes"
        yield ""
        for note in analysis.notes:
            yield f"- {note}"
        yield ""

    yield "## Evaluation log"
    yield ""
    if not analysis.tier_logs:
        yield from _log_table(analysis.log or [])
        return
    # One table per tier: the deep tier's runs are where a screen-accepted set
    # was refuted, and a table of the screen alone cannot show that (#29).
    for name, log in analysis.tier_logs.items():
        yield f"### Tier `{name}`"
        yield ""
        yield from _log_table(log)
        yield ""


def _state(analysis: Analysis) -> str:
    """The header's verdict on the run: complete, aborted, or stopped on budget."""
    if analysis.aborted_phase:
        return f"ABORTED during {analysis.aborted_phase}"
    if analysis.aborted_tier:
        return f"ABORTED at tier `{analysis.aborted_tier}`"
    if analysis.aborted:
        return "ABORTED"
    return "complete" if analysis.exhausted else "partial (budget reached)"


def _spend(analysis: Analysis) -> str:
    """The header's account of what the analysis cost, per tier when tiered."""
    by_tier = analysis.evaluations_by_tier
    if not by_tier:
        return f"{analysis.evaluations} expensive evaluations spent"
    per_tier = ", ".join(f"`{name}` {n}" for name, n in by_tier.items())
    return f"{sum(by_tier.values())} expensive evaluations spent ({per_tier})"


def _log_table(log: Iterable[Evaluation]) -> Iterator[str]:
    rows = list(log)
    undecided = sum(1 for r in rows if r.verdict is Verdict.ERROR)
    yield (
        f"{len(rows)} rows. Every decided row (pass, fail) is re-usable: a re-run "
        "costs nothing for sets already decided."
        + (
            f" {undecided} `error` row(s) decided nothing and are asked again."
            if undecided
            else ""
        )
    )
    yield ""
    yield "| set | verdict | stage | seconds | detail |"
    yield "| --- | --- | --- | --- | --- |"
    for record in rows:
        detail = ""
        if record.verdict is Verdict.ERROR:
            detail = record.note or (record.merge.detail if record.merge else "")
        elif record.merge and not record.merge.ok:
            detail = "conflict: " + ", ".join(
                f"`{shown_name(f)}`" for f in record.merge.conflicting_files[:3]
            )
        elif record.validation and not record.validation.ok:
            detail = ", ".join(f"`{t}`" for t in record.validation.failing_tests[:3])
        if record.merge and record.merge.assisted:
            detail += " **(assisted resolution — review the diff)**"
        yield (
            f"| {_fmt_set(record.subset)} | {record.verdict.value} | "
            f"{record.stage.value if record.stage else ''} | "
            f"{record.duration:.1f}{_in_parens(stage_breakdown(record))} | {detail} |"
        )


def _in_parens(text: str) -> str:
    return f" ({text})" if text else ""


def _fail_rows(analysis: Analysis) -> Iterator[Evaluation]:
    """Every FAIL row the analysis rests on, across tiers."""
    logs = list(analysis.tier_logs.values()) or [analysis.log or []]
    return (r for log in logs for r in log if r.verdict is Verdict.FAIL)


def _merge_failures(analysis: Analysis) -> Dict[ChangeSet, tuple]:
    """Each set whose FAIL came from the merge -> (its files, resolvers recorded)."""
    out: Dict[ChangeSet, tuple] = {}
    for record in _fail_rows(analysis):
        if record.stage == Stage.MERGE:
            files, resolvers = out.get(record.subset, ([], set()))
            merge_files = record.merge.conflicting_files if record.merge else ()
            out[record.subset] = (
                files or list(merge_files),
                resolvers | {record.resolver},
            )
    return out


def _assisted_failures(analysis: Analysis) -> set:
    """Sets that merged only with an assisted resolution, then failed validation."""
    return {
        record.subset
        for record in _fail_rows(analysis)
        if record.stage == Stage.VALIDATE and record.merge and record.merge.assisted
    }


def _failure_evidence(analysis: Analysis, conflict: ChangeSet) -> str:
    """Which tests, if we know — the difference between a report and an oracle."""
    logs = list(analysis.tier_logs.values()) or [analysis.log or []]
    for record in (r for log in logs for r in log):
        # A FAIL only: across tiers the same set can PASS the screen with an
        # advisory stage's failures listed, and FAIL deeper for a real reason.
        if (
            record.subset == conflict
            and record.verdict is Verdict.FAIL
            and record.validation
        ):
            tests = record.validation.failing_tests[:3]
            if tests:
                return (
                    " — failing: "
                    + ", ".join(f"`{t}`" for t in tests)
                    + _direction_of(analysis, conflict)
                )
    return _direction_of(analysis, conflict)


def _direction_of(analysis: Analysis, conflict: ChangeSet) -> str:
    """ " — A's test fails on B's code: ..." when the conflict has a direction."""
    for d in getattr(analysis, "directions", ()):
        if frozenset(conflict) == d.others | {d.owner}:
            return " — " + d.reading
    return ""


def html_report(analysis: Analysis, *, title: str = "mergeset") -> str:
    """Render the analysis as one self-contained HTML file.

    No build step, no CDN, no network: a single file that can be opened from
    disk or attached to an issue. It draws the conflict graph (nodes = changes,
    edges = conflicts, textual vs validation distinguished), the maximal sets,
    and the evaluation timeline.
    """
    data = _analysis_jdict(analysis)
    # `</` escaped: a tier name, a note or a test id holding `</script>` would
    # otherwise end the script and the rest of it would run as markup.
    payload = json.dumps(_all_printable(data)).replace("</", "<\\/")
    return _HTML_TEMPLATE.replace("__TITLE__", html.escape(title)).replace(
        "__DATA__", payload
    )


def _all_printable(data):
    """JSON ``data`` with every string in it :func:`printable`."""
    if isinstance(data, str):
        return printable(data)
    if isinstance(data, dict):
        return {_all_printable(k): _all_printable(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [_all_printable(v) for v in data]
    return data


def _no_good_set(analysis: Analysis, plans: Sequence[dict]) -> Optional[str]:
    """What to say when no plan merges anything, else ``None``: only a search that finished
    has an answer."""
    if any(plan["changes"] for plan in plans) or (plans and not analysis.changes):
        return None
    if analysis.pre_existing:
        return "No set was judged: the base fails by itself, so no change is blamed."
    alone = {
        c for conflict in analysis.conflicts if len(conflict) == 1 for c in conflict
    }
    alone.update(analysis.singleton_conflicts)
    if alone.issuperset(c.id for c in analysis.changes):
        return "No good set was found. Every candidate conflicts."
    if analysis.answered:
        if any(analysis.log.passing):
            return (
                "No good set is left. Some passed when they ran and were ruled out "
                "after: the notes say why."
            )
        return "No good set was found. Every candidate conflicts."
    return (
        "No good set was found yet: the search stopped before it had tried them all, so "
        "this is not a finding."
    )


def _analysis_jdict(analysis: Analysis) -> dict:
    """The whole analysis as JSON, which is what the HTML page renders."""
    textual_pairs = {frozenset({a, b}) for a, b, _ in analysis.textual_conflicts}
    plans = analysis.merge_plan()
    unmerged = _merge_failures(analysis)
    assisted = _assisted_failures(analysis)

    def kind(c: ChangeSet) -> str:
        if c in unmerged:
            return "textual"
        return "assisted" if c in assisted else "validation"

    return {
        "base": analysis.base,
        "base_sha": analysis.base_sha,
        "exhausted": analysis.exhausted,
        "no_good_set": _no_good_set(analysis, plans),
        "aborted": analysis.aborted,
        "aborted_tier": analysis.aborted_tier,
        "aborted_phase": analysis.aborted_phase,
        "evaluations": analysis.evaluations,
        "changes": [
            {
                **c.to_jdict(),
                "weight": analysis.weights.get(c.id, 1.0),
                "files": analysis.files_by_change.get(c.id, []),
                "stacked_on": analysis.stacks.get(c.id),
                "oracle_delta": (
                    analysis.oracle_deltas[c.id].to_jdict()
                    if c.id in analysis.oracle_deltas
                    else None
                ),
                "component": next(
                    (i for i, comp in enumerate(analysis.components) if c.id in comp), 0
                ),
            }
            for c in analysis.changes
        ],
        "edges": [
            {"a": a, "b": b, "kind": "textual", "files": files}
            for a, b, files in analysis.textual_conflicts
        ]
        + [
            {
                "a": sorted(c)[0],
                "b": sorted(c)[1],
                "kind": kind(c),
                "files": unmerged[c][0] if c in unmerged else [],
            }
            for c in analysis.conflicts
            if len(c) == 2 and c not in textual_pairs
        ],
        "big_conflicts": [list(set_key(c)) for c in analysis.conflicts if len(c) > 2],
        "directions": [d.to_jdict() for d in analysis.directions],
        "plans": plans,
        "components": [list(set_key(c)) for c in analysis.components],
        "singleton_conflicts": {k: v for k, v in analysis.singleton_conflicts.items()},
        "stacks": dict(analysis.stacks),
        "notes": analysis.notes,
        "log": [e.to_jdict() for e in (analysis.log or [])],
        "evaluations_by_tier": analysis.evaluations_by_tier,
        "tier_logs": [
            {"name": name, "log": [e.to_jdict() for e in log]}
            for name, log in analysis.tier_logs.items()
        ],
    }


_HTML_TEMPLATE = r"""<!doctype html>
<meta charset="utf-8">
<title>__TITLE__</title>
<style>
  :root { color-scheme: light dark;
    --bg:#fbfbfa; --fg:#1a1a19; --muted:#6b6b66; --line:#dedcd6;
    --card:#ffffff; --good:#2f7d4f; --bad:#b3452e; --warn:#8a6a1f; --accent:#3b5b9e; }
  @media (prefers-color-scheme: dark) { :root {
    --bg:#161614; --fg:#eceae4; --muted:#9a978e; --line:#33312c;
    --card:#1f1e1b; --good:#6fbf8b; --bad:#e08a72; --warn:#d8b45c; --accent:#8fa9dd; } }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--fg);
    font:15px/1.55 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif; }
  .wrap { max-width: 1100px; margin: 0 auto; padding: 32px 20px 80px; }
  h1 { font-size: 24px; margin: 0 0 4px; letter-spacing: -0.01em; }
  h2 { font-size: 15px; text-transform: uppercase; letter-spacing: .08em;
       color: var(--muted); margin: 36px 0 12px; font-weight: 600; }
  .sub { color: var(--muted); margin-bottom: 8px; }
  .card { background: var(--card); border: 1px solid var(--line);
          border-radius: 10px; padding: 16px 18px; margin-bottom: 12px; }
  code, .mono { font-family: ui-monospace,SFMono-Regular,Menlo,monospace; font-size: 13px; }
  .pill { display:inline-block; padding:1px 8px; border-radius:999px;
          border:1px solid var(--line); font-size:12px; margin-right:6px; }
  .good { color: var(--good); } .bad { color: var(--bad); } .warn { color: var(--warn); }
  table { border-collapse: collapse; width: 100%; font-size: 13px; }
  th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid var(--line);
           vertical-align: top; }
  th { color: var(--muted); font-weight: 600; }
  .scroll { overflow-x: auto; }
  svg { width: 100%; height: auto; display: block; }
  .node { cursor: default; }
  .edge-textual { stroke: var(--bad); stroke-width: 2; }
  .edge-validation { stroke: var(--warn); stroke-width: 2; stroke-dasharray: 5 4; }
  .edge-assisted { stroke: var(--warn); stroke-width: 2; stroke-dasharray: 1 4; }
  .legend { color: var(--muted); font-size: 12px; margin-top: 8px; }
  ol { margin: 6px 0 0 20px; padding: 0; }
</style>
<div class="wrap">
  <h1>__TITLE__</h1>
  <div class="sub" id="summary"></div>
  <div class="card" id="abort" style="display:none"></div>
  <h2>Conflict graph</h2>
  <div class="card"><div id="graph"></div>
    <div class="legend">Solid red = textual conflict (found by <code>git merge-tree</code> or by merging; no test run).
      Dashed amber = found by validation. Dotted amber = merged only with an assisted resolution, then failed validation. Node size = weight. Colour = component.</div>
  </div>
  <h2>Merge plans</h2><div id="plans"></div>
  <h2>Candidates</h2><div class="card scroll"><table id="changes"></table></div>
  <h2>Notes</h2><div class="card" id="notes"></div>
  <h2>Evaluation log</h2><div id="logs"></div>
</div>
<script>
const DATA = __DATA__;
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function spend() {
  const tiers = Object.entries(DATA.evaluations_by_tier || {});
  if (!tiers.length) return `${DATA.evaluations} evaluations`;
  const total = tiers.reduce((t, [, n]) => t + n, 0);
  return `${total} evaluations (` +
    tiers.map(([name, n]) => `<code>${esc(name)}</code> ${n}`).join(', ') + ')';
}
const COLORS = ['#3b5b9e','#2f7d4f','#8a6a1f','#7a3f8f','#b3452e','#2f7d7d'];

document.getElementById('summary').innerHTML =
  `base <code>${esc(DATA.base)}</code> (<code>${esc(DATA.base_sha.slice(0,8))}</code>) · ` +
  `${DATA.changes.length} changes · ${spend()} · ` +
  (DATA.aborted ? `<span class="bad">ABORTED${DATA.aborted_phase ? ' during ' + esc(DATA.aborted_phase) : ''}${DATA.aborted_tier ? ' at tier <code>' + esc(DATA.aborted_tier) + '</code>' : ''}</span> — ${esc(DATA.aborted)}`
   : DATA.exhausted ? '<span class="good">complete</span>'
                  : '<span class="warn">partial (budget reached)</span>');

if (DATA.aborted) {
  const banner = document.getElementById('abort');
  banner.style.display = 'block';
  banner.innerHTML = '<b class="bad">Aborted.</b> ' + esc(DATA.aborted) +
    (DATA.aborted_phase
      ? ` The validation tiers finished; the plans stand, only the ${esc(DATA.aborted_phase)} answer is missing.`
      : DATA.aborted_tier
      ? ` The tiers before <code>${esc(DATA.aborted_tier)}</code> finished; the plans were not confirmed there.`
      : ' The plans are only what had been established before the abort, not an answer.') +
    ' Fix the cause and re-run: decided rows are kept, the failed one is asked again.';
}

// --- conflict graph: changes on a circle, conflicts as chords -------------
(function drawGraph(){
  const n = DATA.changes.length, W = 900, H = Math.max(320, 60 + n * 26);
  const cx = W/2, cy = H/2, R = Math.min(W, H)/2 - 90;
  const pos = {};
  DATA.changes.forEach((c, i) => {
    const a = (i / n) * 2 * Math.PI - Math.PI/2;
    pos[c.id] = { x: cx + R*Math.cos(a), y: cy + R*Math.sin(a), a };
  });
  const maxW = Math.max(1, ...DATA.changes.map(c => c.weight || 1));
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="conflict graph">`;
  DATA.edges.forEach(e => {
    const p = pos[e.a], q = pos[e.b];
    if (!p || !q) return;
    svg += `<path class="edge-${e.kind}" fill="none" d="M${p.x} ${p.y} Q ${cx} ${cy} ${q.x} ${q.y}">` +
           `<title>${esc(e.a)} × ${esc(e.b)}${e.files.length ? ': ' + esc(e.files.slice(0,6).join(', ')) : ''}</title></path>`;
  });
  DATA.changes.forEach(c => {
    const p = pos[c.id], r = 6 + 8 * ((c.weight || 1) / maxW);
    const color = COLORS[(c.component || 0) % COLORS.length];
    const right = Math.cos(p.a) > -0.01;
    svg += `<circle class="node" cx="${p.x}" cy="${p.y}" r="${r}" fill="${color}" opacity="0.85">` +
           `<title>${esc(c.id)} — ${esc((c.meta && c.meta.title) || c.head)}\n${c.files.length} files</title></circle>`;
    svg += `<text x="${p.x + (right ? r+6 : -r-6)}" y="${p.y+4}" font-size="12" ` +
           `text-anchor="${right ? 'start' : 'end'}" fill="currentColor">${esc(c.id)}</text>`;
  });
  document.getElementById('graph').innerHTML = svg + '</svg>';
})();

const atTiers = names => (names || []).length ? ' at tier ' + names.map(esc).join(', ') : '';
document.getElementById('plans').innerHTML = !DATA.no_good_set ? DATA.plans.map(p =>
  `<div class="card"><b>Plan ${p.rank}</b> — merge ${p.size} of ${DATA.changes.length}
   <span class="pill">dropped weight ${p.dropped_weight}</span>
   ${p.verified === false ? '<span class="pill" style="background:#b3261e;color:#fff">NOT VERIFIED — never validated as a whole</span>' : ''}
   ${(p.oracle_weakened || []).length ? `<span class="pill" style="background:#b3261e;color:#fff">ORACLE WEAKENED — passes only under ${p.oracle_weakenings.map(w => `${w.changes.map(esc).join(', ')}'s rewritten tests${atTiers(w.tiers)}`).join('; ')}</span>` : ''}
   ${p.oracle_unguarded ? `<span class="pill" style="background:#b3261e;color:#fff">NOT GUARDED — edits or removes tests, and the base's version of them was not checked${atTiers(p.oracle_unguarded_at)}</span>` : ''}
   <ol>${p.changes.map(id => {
     const c = DATA.changes.find(x => x.id === id) || {};
     const t = (c.meta && c.meta.title) || c.head || '';
     const u = c.meta && c.meta.url;
     return `<li>${u ? `<a href="${esc(u)}">` : ''}<code>${esc(id)}</code>${u ? '</a>' : ''} — ${esc(t)}</li>`;
   }).join('')}</ol>
   <div class="sub">drops: ${p.dropped.length ? p.dropped.map(d => `<code>${esc(d)}</code>`).join(' ') : '<i>nothing</i>'}</div>
   </div>`).join('') : `<div class="card">${esc(DATA.no_good_set)}</div>`;

document.getElementById('changes').innerHTML =
  '<tr><th>change</th><th>source</th><th>head</th><th>weight</th><th>files</th><th>notes</th></tr>' +
  DATA.changes.map(c => {
    const notes = [];
    if (c.stacked_on) notes.push(`stacked on <code>${esc(c.stacked_on)}</code>`);
    if (c.meta && c.meta.draft) notes.push('draft');
    if (c.meta && c.meta.ci) notes.push('CI ' + esc(c.meta.ci));
    return `<tr><td><code>${esc(c.id)}</code></td><td>${esc(c.source)}</td>` +
      `<td><code>${esc(c.head)}</code></td><td>${(c.weight||1).toFixed(2)}</td>` +
      `<td>${c.files.length}</td><td>${notes.join('; ')}</td></tr>`;
  }).join('');

document.getElementById('notes').innerHTML = DATA.notes.length
  ? '<ul>' + DATA.notes.map(n => `<li>${esc(n)}</li>`).join('') + '</ul>'
  : '<i>none</i>';

// Where the time went, stage by stage (#17); same text as the Markdown report.
function stages(e) {
  const st = e.validation_stages || [];
  if (!st.length) return '';
  const parts = st.map(s => s.skipped ? `${s.name} skipped` : `${s.name} ${(s.duration||0).toFixed(1)}`);
  const ran = st.filter(s => !s.skipped).reduce((t, s) => t + (s.duration||0), 0);
  const other = (e.duration||0) - ran;
  if (other >= 0.05) parts.push(`other ${other.toFixed(1)}`);
  return ` <small>(${esc(parts.join(' · '))})</small>`;
}

const logTable = rows =>
  '<div class="card scroll"><table>' +
  '<tr><th>set</th><th>verdict</th><th>stage</th><th>s</th><th>detail</th></tr>' +
  rows.map(e => {
    let detail = '';
    if (e.verdict === 'error') detail = esc(e.note || (e.merge && e.merge.detail) || '');
    else if (e.merge && !e.merge.ok) detail = 'conflict: ' + esc(e.merge.conflicting_files.slice(0,3).join(', '));
    else if (e.validation && !e.validation.ok) detail = esc(e.validation.failing_tests.slice(0,3).join(', '));
    if (e.merge && e.merge.assisted) detail += ' <b class="warn">(assisted)</b>';
    const cls = e.verdict === 'pass' ? 'good' : e.verdict === 'fail' ? 'bad' : 'warn';
    return `<tr><td><code>${esc(e.subset.join(', '))}</code></td>` +
      `<td class="${cls}">${esc(e.verdict)}</td><td>${esc(e.stage || '')}</td>` +
      `<td>${(e.duration||0).toFixed(1)}${stages(e)}</td><td>${detail}</td></tr>`;
  }).join('') + '</table></div>';

// One table per tier when validation was tiered: a deep tier's refutations are
// in its own log, and a table of the screen alone cannot show them.
document.getElementById('logs').innerHTML = (DATA.tier_logs || []).length
  ? DATA.tier_logs.map(t =>
      `<h3>Tier <code>${esc(t.name)}</code></h3>` + logTable(t.log)).join('')
  : logTable(DATA.log);
</script>
"""


# -- PDF, and writing a whole run's reports through the artifact store -------

#: What ``write_reports`` can produce: format name -> (key suffix, is it bytes).
REPORT_FORMATS = {
    "markdown": ("REPORT.md", False),
    "html": ("report.html", False),
    "pdf": ("report.pdf", True),
}


def pdf_report(analysis: Analysis, *, title: str = "mergeset report") -> bytes:
    """Render the analysis as a PDF, for the reader who wants one file to keep.

    Rendered from the **Markdown**, not the HTML. The HTML report draws its
    conflict graph and tables from an embedded JSON blob at load time, so a
    print pipeline that does not execute JavaScript would render a blank page —
    a PDF that looks fine until someone opens it. The Markdown is static, so
    what is printed is what the report says.

    Needs ``pdfdol``; ``pip install 'mergeset[pdf]'``. The error says so rather
    than surfacing an ImportError from three frames down.
    """
    try:
        from pdfdol import get_pdf
    except ImportError as e:  # pragma: no cover - exercised by hand, not in CI
        raise CapabilityError(
            "PDF output needs the 'pdfdol' package, which is not installed. "
            "Install it with:  pip install 'mergeset[pdf]'  (or: pip install pdfdol). "
            "Markdown and HTML reports need nothing extra."
        ) from e
    # `encoding: UTF-8` is not optional: without it wkhtmltopdf reads the page
    # as latin-1 and every non-ASCII character in the report — the `·`
    # separators, the em dashes — comes out as mojibake in a PDF that otherwise
    # looks fine. Verified by extracting the text back out, not by eye.
    return get_pdf(
        markdown_report(analysis, title=title),
        src_kind="markdown",
        options={"encoding": "UTF-8"},
    )


def write_reports(
    analysis: Analysis,
    *,
    title: str = "mergeset report",
    formats: Iterable[str] = ("markdown", "html"),
    key: Optional[str] = None,
    reports: Optional[MutableMapping] = None,
    binary_reports: Optional[MutableMapping] = None,
    rootdir: Optional[str] = None,
) -> dict:
    """Render a run's reports into the artifact store; return ``{format: key}``.

    The single place that knows how a run's reports are named and where they
    go, so the CLI, the library and any future surface cannot drift apart on it.

    ``key`` defaults to ``<repo-slug>/<timestamp>`` — per run, so re-analysing a
    repository never overwrites the answer you are comparing against. Nothing is
    written into the analysed repository, ever: see :mod:`mergeset.storage`.

    >>> from mergeset.analysis import Analysis
    >>> a = Analysis(repo='/x/y/proj', base='main', base_sha='0'*40, changes=[])
    >>> text, binary = {}, {}
    >>> written = write_reports(a, key='run-1', reports=text, binary_reports=binary)
    >>> sorted(written)
    ['html', 'markdown']
    >>> sorted(text)
    ['run-1/REPORT.md', 'run-1/report.html']
    """
    from mergeset.storage import artifact_store, run_key

    unknown = sorted(set(formats) - set(REPORT_FORMATS))
    if unknown:
        raise ValueError(
            f"Unknown report format(s): {', '.join(unknown)}. "
            f"Known: {', '.join(sorted(REPORT_FORMATS))}."
        )
    # `is not None`, not truthiness: `key=""` means "no prefix, write straight
    # into the store", which an explicit --report-dir asks for. `key or ...`
    # silently turned that into a fresh per-run subdirectory.
    key = key if key is not None else run_key(analysis.repo)
    prefix = f"{key}/" if key else ""
    renderers = {"markdown": markdown_report, "html": html_report, "pdf": pdf_report}

    written = {}
    for fmt in formats:
        name, is_binary = REPORT_FORMATS[fmt]
        if is_binary:
            store = binary_reports
            if store is None:
                store = artifact_store("reports", rootdir=rootdir, binary=True)
        else:
            store = reports
            if store is None:
                store = artifact_store("reports", rootdir=rootdir)
        store[prefix + name] = renderers[fmt](analysis, title=title)
        written[fmt] = prefix + name
    return written
