---
name: mergeset
description: >-
  Work out which changes (commits, branches, pull requests, stacks) can be merged together, and in what order. Use when several changes are in flight on one repository and someone asks which of them can land together, what conflicts with what and why, whether a set of branches can be merged, why two changes cannot go together, or for a landing plan and integration branches. Also the specialist for a merge queue or lander: batching pending PRs (whole set first, then bisecting to the culprits), fail-fast validation (running the checks and tests likeliest to fail first, from the failure history per change, file and test), and choosing the batch size; use it before writing any batching, bisection, test-ordering or merge-train logic, and before configuring a lander. Also use when a pull request says Depends-On, or someone asks whether a change may land before another repository's change lands or is released. Also use to read or explain an existing mergeset report or evaluation log.
license: mit
metadata:
  audience: users
---

# mergeset

Finds the maximal sets of changes that merge cleanly and still validate, and the minimal conflicts that stop the rest: merge all, validate once, and search only on failure [1]. A failure is shrunk to a minimal conflict [2], and each plan is the complement of a cheapest hitting set of the conflicts found [3]; delta debugging [4] is the same shrinking, and the reason a monotonicity violation matters.

**A change** is the unit at every grain, as in Gerrit and Zuul: a commit (`commit_changes`), a branch (`branch_changes`), a pull request, meaning a branch plus the forge's review, CI and base (`pr_changes`), or a stack of them, which lands bottom-up. Say "PR" only for the forge object. A hunk is where git reports a textual conflict. Changes spanning repositories are declared and ordered (below), not yet validated together. The pictures: [the explainer](https://i2mint.github.io/mergeset/explainer/).

## Do the cheap thing first

Every expensive step is a merge plus a test run. The order below is the order of cost, and skipping ahead wastes minutes per step.

```bash
# 1. free: textual conflicts, stacks, changes that cannot merge onto base at all
python -m mergeset branches feat-a feat-b feat-c --base main --merge-only

# 2. the same for a repository's open pull requests, with the forge metadata
python -m mergeset prs OWNER/REPO --repo . --author USER --updated-within-hours 48 --merge-only

# 3. only now, with the project's real command and a budget
python -m mergeset prs OWNER/REPO --repo . --validate-command 'pnpm run test' \
    --max-seconds 3600 --integration-branches

# ...or, when validation is a sequence rather than one command (it usually is)
python -m mergeset prs OWNER/REPO --repo . \
    --validate-stage 'setup:pnpm install --frozen-lockfile' \
                     'build:pnpm run build' 'test:pnpm run test' 'lint:pnpm run lint' \
    --validate-fingerprint 'setup:pnpm-lock.yaml' \
    --validate-optional lint \
    --reuse-worktree /tmp/mergeset-wt --max-seconds 3600
```

A verdict is reused only for the same commits and the same validator *text*. If the command runs a script outside the repository, name it with `--validate-input PATH` (library: `inputs=[PATH]`), or editing the script reuses the old script's verdicts.

When the decisive check is too slow to run on every set (browser tests, a container build), make it a deeper tier: the first tier screens, later tiers confirm only what survived, each with its own log.

```bash
python -m mergeset prs OWNER/REPO --repo . \
    --validate-stage 'setup:pnpm install --frozen-lockfile' 'test:pnpm run test' \
    --tier unit 'e2e:pnpm run e2e' --tier-cost 'e2e:300' \
    --confirm-budget-seconds 1800 --must-include pr42
```

A bare `--tier NAME` is the validator the `--validate-*` flags describe; `'name:command'` is a one-command tier. `--must-include` adds "the best plan that keeps this change" alongside the main answer: it is how you keep a change the weights would drop. `--log-path` is refused with `--tier` (each tier has its own log).

Read a tiered report by its labels. The deepest tier runs every set it recommends, so a plan is either verified at a named tier or marked **NOT VERIFIED** (the budget could not afford the run). A tier that aborted "was not reached": only the tier before it is claimed, and nothing it did not finish counts against a set.

When a failing set is being shrunk, a full suite per step is mostly spent on tests that passed. Add `--narrow-to-failing`: the culprit search reruns only the failing tests and records a conflict only after the full check confirms it. The default pytest validator needs nothing more; another runner needs a template with `{tests}` or `{files}`, such as `--validate-narrow 'test:pnpm vitest run {files}'` beside `--validate-stage` (or one template with `--validate-command`). With `--tier`, every tier that can narrow shrinks its own failures that way; give a one-command tier its template by name (`--validate-narrow 'e2e:pnpm e2e {files}'`). It is refused with `--merge-only` alone.

Each change also brings its own tests, so the suite that judges a set is the base's with every change's *oracle delta* applied (the candidates table shows it: `oracle: tests +1 ~1 (rewrites)`). Four labels follow from it. **ORACLE WEAKENED** on a plan, and **NOT GUARDED** (on a plan, or `ORACLE NOT GUARDED` in the notes): see "Stop and say so when". **ORACLE REWRITE** in the notes: a subset failed and a passing superset adds a change that edits tests, so the two were judged by different tests (not a monotonicity violation). A conflict reading **"A's test fails on B's code"** says which way it points and what A's test did on base+B; it is an interaction for the two authors, not a verdict. `analyze(oracle_classifier=None)` turns this off.

Do not chain a sequence into one `--validate-command` string. It costs you the three things that matter: the setup stage stops being skippable (a dependency install on every evaluation), build and test failures collapse into one exit code, and an advisory lint becomes a veto.

**One change against the others in flight** (a PR that just opened, a branch just pushed) is a smaller question with its own command: which open PRs it will collide with, and on which files. A `conflict` is certain (merging both onto the base conflicts textually); an `overlap` shares files and merges cleanly, so the two may still interact and only a test can say. A change that does not merge onto its base by itself is said first, and its pairwise answers drop to overlaps. Stacked PRs and PRs on another base are skipped with the reason.

```bash
python -m mergeset collisions OWNER/REPO 123 --repo .          # or the PR's url; --json for the record
```

In Python: `collisions(repo, change, others)` for any changes, `pr_collisions(spec, n, repo=...)` for a forge's open PRs, and `declared_overlaps(repo, files, others)` for work not yet written (the files a task says it will touch).

`--merge-only` costs seconds and usually finds most of the conflicts. Read that report before spending anything.

## When the check is slow: fail first, whole set first

When one full validation takes many minutes (a gate that replays CI, builds before tests), two flags change what a failing set costs:

```bash
python -m mergeset prs OWNER/REPO --repo . \
    --validate-stage 'setup:npm ci' 'gate:npm run gate' \
    --validate-fingerprint 'setup:package-lock.json' \
    --validate-narrow 'gate:npx vitest run {files}' \
    --fail-first --risk-from-history --no-decompose
```

- `--fail-first` runs, before each set's full check, the tests the evaluation log's history predicts will fail for that set (per change, per file, per test, and cheap stages that failed before). A set failing them fails in minutes; one passing them gets the full check. It needs a narrow template (or pytest).
- `--risk-from-history` runs changes with a bad record alone first, and uses the records to decide how a failing set is cut up.
- `--no-decompose` validates the whole pending set first. mergeset then searches only on failure, by recursive halving (QuickXplain; `--shrink halve` is plain bisection and costs the same); after the second broken change it looks for the others all at once, except with `--fail-first`. Do not cap the set from outside (a lander's fixed batch of 4 or 12): pass every ready change, and `--max-batch auto` if the measured failure rate is high.

- `--at-once 3` validates up to three sets side by side, each in its own worktree: fewer waits, more runs, the same conflicts. It pays with `--no-decompose` or changes that share files (a fifth to a third fewer waits), and next to nothing for changes checked one by one. Only when two runs of the check do not disturb each other (a port, a database, memory). Not with `--fail-first`, `--reuse-worktree` or a resolver, which need one set at a time.

The CLI refuses `--fail-first` with `--tier` for now.

## Use the library when the project needs more than one command

```python
from mergeset import (
    analyze,
    fetch_failed_steps,
    fetch_pull_requests,
    pr_changes,
    staged_validation,
    ValidationStage,
    file_fingerprint,
    markdown_report,
    html_report,
)

validate = staged_validation(
    [
        ValidationStage(
            "setup",
            "pnpm install --frozen-lockfile",
            fingerprint=file_fingerprint("pnpm-lock.yaml"),
        ),
        ValidationStage("build", "pnpm run build"),  # a prerequisite, not a test
        ValidationStage("test", "pnpm run test"),
        ValidationStage("lint", "pnpm run lint", required=False),
    ]
)

prs = fetch_pull_requests("owner/repo", author="someone")
analysis = analyze(
    ".",
    list(pr_changes(".", prs, failed_steps=fetch_failed_steps)),
    base="origin/main",
    validate=validate,
    reuse_worktree="/tmp/mergeset-wt",  # install paid once, not per evaluation
    max_seconds=3600,
)
print(markdown_report(analysis))
```

`analysis.merge_plan()` gives, per set: `merge` (the refs to actually merge — stack tips only), `changes` (everything that lands), `dropped`, and the weights.

## Changes that need another repository's change

Git cannot see that an app's change needs a library's change: they are in different repositories. The change says it in its description, one line per change it needs, as in Zuul: `Depends-On: owner/lib#12` (or the pull request url, or `#12` for the same repository). Add `(landed)` when merged is enough, because the consumer installs from the default branch; by default a dependency must also be in a release when its repository makes releases, since a consumer that installs from a registry sees nothing before that. A dependency in the change's own repository (`#12`) needs only to land, since that change is built on the same default branch; in a repository of several packages where one installs a sibling from the registry, write `(released)`.

```bash
python -m mergeset depends OWNER/REPO#N               # exits 4 if it must not land yet
python -m mergeset depends OWNER/REPO#N --wait 1800   # ask every 30 s, up to 30 minutes
python -m mergeset depends OWNER/REPO#N --json
```

Before landing a change that declares one, ask; when the answer is not ready, do not merge: wait (`--wait`, run in the background, since a foreground tool call is cut off after minutes), or leave the change open: its `Depends-On` line is itself the hold a sweep reads, and it lifts when the dependency is in. A line that cannot be read, a dependency merged into a branch other than the default, and a repository whose newest tag is much older than the merge (it publishes without tagging) all read as not ready, with the reason. **waiting** (open, or landed and not yet released) is fixed by time; **blocked** (closed without landing, or waiting for this change in turn: the reason names the cycle) needs a person to re-point or remove a line; a dependency held by a cycle of other changes is waiting, and its reason names that cycle; **unknown** is never ready. For a set of changes across repositories, `landing_order` gives an order that lands each after what it needs, and names a cycle. Validating the set together before any of it lands is not built yet.

## Let it resolve only what is mechanical

`--resolver claude` lets a Claude Code subagent attempt a conflicted merge: both sides adding imports, both appending to a changelog, adjacent independent edits, a regenerable lockfile. It refuses whenever resolving means choosing which behaviour is right; never widen that. Each textual conflict is offered once, up front; a resolution is checked (it may differ from git's own merge only in the conflicted files), recorded on the log row, kept under the hidden ref `refs/mergeset/resolved/<sha>`, and reused by the deeper tiers and by larger sets holding the same conflict. The report flags every such set as assisted.

## Never do

Merge into a default branch, push to an existing branch, force-push, or delete a remote ref. `mergeset` only ever creates *new local* branches (`--integration-branches`) and the hidden `refs/mergeset/resolved/` refs above; keep it that way. It hands back a plan. Landing it is a separate step: each change on its own, in the plan's order, through the repository's usual gate, by whoever lands there. An integration branch is evidence, never something to merge.

**And never commit a run's output to a repository.** Reports, evaluation logs, raw build/test output and captured fixtures all go to the artifact store by default — `~/.local/share/mergeset/{reports,evaluations,logs,fixtures}/` — and they belong there.

Everything `mergeset` produces is captured from the repository it analysed: source paths, symbol names, stack traces printing verbatim code, branch names, PR titles, commit SHAs. So before you `git add` any of it, ask two questions in this order:

1. **Is the destination repository public?** `gh repo view <owner>/<repo> --json visibility -q .visibility`
2. **Is the analysed repository private?** `gh repo view <owner>/<analysed> --json visibility -q .visibility`

Public destination + private source → it does not go in the repo. Cite it by store path instead. This holds for a report that is the deliverable, for logs kept as evidence and for fixtures kept as tests. Removing a file from HEAD later does not unpublish it: it stays in the history, and in every release already built that contains it.

## Stop and say so when

- The report says **ABORTED** (the CLI exits **3**; read the report, do not treat it as a crash), or a note says an evaluation could not be performed — the run did not fail, it did not happen. Usually a bad `reuse_worktree` path or a wrong validation command.
- The CLI exits **5**: it **refused**, and there is no report. The message says why: the base fails its own check, an option it cannot use, a commit git does not know, a missing tool. Fix that and run again; never read it as "no conflicts". And 0 says only that there is a report, or that no pull request matched: conflicts exit 0, and so does a plan that is partial (a spent budget) or not confirmed by a deeper tier.
- The **base does not validate on its own** — `analyze` refuses to start. Fix the base or the command; do not pass `check_base=False` to get past it. To get a result instead of an error, pass `base_failure="report"`: the run returns `analysis.pre_existing` (the failure is the base's, no change is blamed, no culprit search runs).
- A **monotonicity violation** is reported — a flaky test, or a change that fixes another. The conclusions are not trustworthy until it is understood.
- The plan you would hand back is **ORACLE WEAKENED**: it passes only under tests one of its changes edited or removed, and the base's version of them fails on the merged tree (in a tiered run, at the tier the note names, which need not be the deepest). Hand it back as a decision ("is C's test edit the intended contract for B?"), never as a clean pass.
- The plan you would hand back is **NOT GUARDED**: a change in it edits or removes tests, and the base's version of them was not checked, or fails on that change's own code. Read the edit before handing the plan back as clean.
- A conflict is **NOT CONFIRMED**: it failed only the narrowed check or the fail-first probe, never the full one. Run again (with more budget) before excluding a change for it.
- The plan you would hand back is **NOT VERIFIED** at the tier that matters. Raise `--confirm-budget-seconds` or `--confirm-max-runs`, or say plainly that it was not run.

## Read, do not re-run

The evaluation log is the single source of truth and everything regenerates from it. It lives at `~/.local/share/mergeset/evaluations/<repo-slug>.jsonl`.

```bash
python -m mergeset show-log --repo .
```

Answer questions about an existing analysis from the log. A second run over the same sets costs nothing, but re-deriving what the log already says costs a reader's trust. A note that some lines "could not be read" (a run was killed while it wrote) needs no repair: they are skipped as if they had not been written, and a set is run again when no other row answers for it.

## What the output does not mean

- A green CI badge is against the PR's **own** base branch. If that is not the base you are merging onto, it says nothing — the report will say it is being ignored.
- "Mergeable with assisted resolution" is **not** a clean merge. Show the saved resolution diff and let a human decide.
- File-overlap components find conflicts cheaply; they do not prove two changes are independent. A whole-repo test run can fail on changes that share no file.

## Sources

Why the search is shaped this way:

1. Dorfman R. The detection of defective members of large populations. *Ann. Math. Statist.* 1943;14(4):436-440. [Project Euclid](https://projecteuclid.org/journals/annals-of-mathematical-statistics/volume-14/issue-4/The-Detection-of-Defective-Members-of-Large-Populations/10.1214/aoms/1177731363.full) (test the pool, split only when it fails)
2. Junker U. QUICKXPLAIN. In: *Proc. AAAI-04*. 2004:167-172. [AAAI](https://cdn.aaai.org/AAAI/2004/AAAI04-027.pdf) (a failure shrunk to a minimal conflict in O(k log(n/k)) runs)
3. Reiter R. A theory of diagnosis from first principles. *Artificial Intelligence*. 1987;32(1):57-95. [ScienceDirect](https://www.sciencedirect.com/science/article/pii/0004370287900622) (plans are complements of minimal hitting sets of the conflicts)
4. Zeller A, Hildebrandt R. Simplifying and isolating failure-inducing input. *IEEE TSE*. 2002;28(2):183-200. [The Debugging Book](https://www.debuggingbook.org/html/DeltaDebugger.html) (the same shrinking, robust when monotonicity fails)

Measured on real repositories of 15 to 18 changes (the design records in `docs/adr/`): a pairwise `merge-tree` sweep reported 13 conflicting pairs where 2 were real (ADR 0013); four stacks of 15 changes leave 576 valid sets of 32,768 (ADR 0015).
