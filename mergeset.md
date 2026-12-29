> built 2026-12-29 15:55 UTC from fc54573 (main) · mergeset 0.0.108. Details: build_info.json

# index.html.md

# mergeset

Which of these branches can be merged together?

Given a base commit and *n* candidate **changes** — commits, branches, pull requests, stacks of them — `mergeset` finds the **maximal sets** that merge cleanly and still pass validation, and the minimal **conflicts** that stop the rest. It merges everything and validates once; only when that fails does it search, at as few test runs as it can.

**[See how it works, in pictures →](https://i2mint.github.io/mergeset/explainer/)** the mechanisms, the dependency situations it handles, and the integration modes built on it ([source](docs/explainer/index.html)).

```bash
pip install mergeset
python -m mergeset branches feat-a feat-b feat-c --base main
```

**Driving it from an agent?** `mergeset` ships the skill an agent needs to drive it well — ask the free oracles before spending a test run, what a green report does *not* mean, and why a run’s output never goes into a repository.

```bash
gh skill install i2mint/mergeset mergeset --agent claude-code   # or copilot, cursor, codex, gemini
```

The same skill is inside the wheel, so `pip install mergeset` already has it — `mergeset install-skills` links it into an agent’s directory, offline.

```python
from mergeset import analyze, branch_changes, markdown_report

changes = list(branch_changes(".", ["feat-a", "feat-b", "feat-c"], base="main"))
print(markdown_report(analyze(".", changes)))
```

You get a merge plan: merge these, in this order, and here is what you lose — plus, for everything dropped, whether it was a textual conflict (and in which files) or a test failure (and which tests).

In a script, read the exit status: 0 says there is a report (or that no pull request matched), 3 that the run aborted, 5 that it refused and made none (a base that fails its own tests, an option that cannot be used). 0 is not “all of it can land”: read the plan, which can be partial (a spent budget) or not confirmed by a deeper tier. (`mergeset depends` has 4: must not land yet.)

## What a change is

The unit is a **change**, as Gerrit [1] and Zuul [2] use the word: something proposed for the base that is kept or dropped as a whole. What finally merges is always commits; the word stays the same at every grain.

| grain                 | what it is                                                                          | source in `mergeset`                                                                                |
|-----------------------|-------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------|
| hunk                  | a contiguous run of changed lines in one file; where git reports a textual conflict | (found by the merge, not a unit yet)                                                                |
| commit                | one or more hunks with a parent and a message; what actually merges                 | `commit_changes`                                                                                    |
| branch                | an ordered line of commits with a name                                              | `branch_changes`                                                                                    |
| pull request          | a branch plus what a forge adds: description, review, CI status, target base        | `pr_changes`                                                                                        |
| stack                 | changes built on one another, landing bottom-up; it can fork, so it is a forest     | detected from the changes’ ancestry                                                                 |
| cross-repo change set | changes in several repositories that only work together (Zuul’s `Depends-On` [2])   | declared with `Depends-On:`, checked and ordered by `mergeset.depends`; validated together: not yet |

“PR” in these docs means the forge object and nothing else.

## Why it is not just “try every subset”

Evaluating a subset means merging it and running a test suite. That is minutes, and there are `2**n` subsets. So `mergeset` spends its evaluations the way a person would if each one cost real money.

**Ask the cheap oracles first.** Nothing expensive runs until everything free has had its say: a change whose own CI is red (from a test, build, lint or typecheck step) is a conflict of size one (and with `trust_green_ci`, for a CI that checks all your validation does, a green change already holding the base needs no run of its own); `git merge-tree --write-tree` [3] finds textual conflicts in milliseconds without ever creating a working tree; and changes touching disjoint files form independent subproblems that are solved separately and combined.

**Never evaluate the same set twice.** Every evaluation is appended to `~/.local/share/mergeset/evaluations/<repo>.jsonl`, which is the single source of truth. Each row records the base and head shas it was merged at, and only rows about the current commits are reused, so rewriting a branch never answers from its old tree. Re-running is nearly free, a crashed run resumes, and reports regenerate without re-running anything. The log also propagates monotonicity: a passing set marks all its subsets good, a failing set marks all its supersets bad.

**Search like a SAT solver, not like a loop** (the MARCO scheme [4]). A failure is shrunk to a minimal conflict by QuickXplain [5] (`O(k log(n/k))` evaluations instead of `O(n)`; about 6 instead of 15 for a 2-change conflict among 15 [6]), and the next candidate to try is the complement of the cheapest minimal hitting set of all conflicts found so far — Reiter’s hitting-set duality [7], which says exactly that complements of maximal good sets *are* the minimal hitting sets of the conflicts. Delta debugging [8] solves the same shrinking problem; it is the fallback when monotonicity fails. Once two changes were found broken on their own, the others are looked for all at once, by generalised binary splitting ([culpa](https://github.com/i2mint/culpa)): about 20% fewer runs when 30 changes are searched together and a fifth are broken, and no gain when they are searched in small groups. A failure that already gives a clue is not split, since following the clue is cheaper; nor is a set holding a change that edits existing tests, nor, by default, anything under `--fail-first`. A change that passes only beside another it needs is more often reported as failing alone, so stack such changes; `split_failures=False` turns splitting off.

**Merge all, validate once, split only on failure.** This is group testing [9]: when failures are rare, one run of the union replaces many runs of single changes, and the union run is the only one that sees two changes that pass alone but fail together. Merge queues batch the same way (bors, GitLab merge trains, Uber’s SubmitQueue [10]); when batching pays, measured against real failure rates, is in [the explainer](https://i2mint.github.io/mergeset/explainer/#mechanisms).

**Weights mean “cost of dropping this”.** When something has to go, the tool drops the cheapest work, not the first thing it thought of.

## Across repositories: `Depends-On`

A change in one repository can need a change in another: an app calls a function its library gains in a change of its own. Git cannot see that, because the two changes live in different repositories, and nothing in either one’s CI says “wait”. Land the app first and its CI runs against the old library and fails; worse, it passes against a stale copy and breaks after landing. And when the app installs the library from a package registry, *landed* is not enough: the app sees the library’s change only once a release contains it.

So the change says it, as Zuul does [2]: one line in its description per change it needs.

```default
Depends-On: https://github.com/owner/lib/pull/12
Depends-On: owner/lib#12
Depends-On: #12
Depends-On: owner/lib#12 (landed)
```

`#12` is in the same repository. A dependency is ready when it has landed and, if its repository makes releases, when one contains it; a dependency in the declaring change’s own repository needs only to land, since that change is built on the same default branch (in a repository of several packages where one installs a sibling from its registry, write `(released)`); `(landed)` says merged is enough (the consumer installs from the default branch), `(released)` insists on a release. A line may be bold or a list item, and an empty `Depends-On:` may head a list of changes: an item there that names a change and says more is refused, as is a paragraph that begins with one, since it cannot be told from a dependency. `Depends-On: none` declares nothing. Lines in code blocks or quotes are examples, not declarations.

```default
mergeset depends owner/app#5            # may it land? exits 4 if not
mergeset depends owner/app#5 --wait 1800  # ask every 30 s for up to 30 minutes
```

```python
from mergeset import ChangeRef, check_change_dependencies, landing_order

changes = [ChangeRef("owner/app", 5), ChangeRef("owner/lib", 12)]
reports = [check_change_dependencies(change) for change in changes]
order = landing_order(
    {report.ref: [dep.ref for dep in report.dependencies] for report in reports}
)  # each change after what it needs
```

Each dependency is **ready**, **waiting** (open, or landed and not yet released: time fixes it), **blocked** (closed without landing, or waiting for this change in turn, a cycle that is named: a person re-points or removes a line) or **unknown** (its state could not be read, never taken as ready). A dependency merged into a branch other than the default (a stack) is waiting until that branch lands, and a `Depends-On` line that cannot be read is never taken as no line.

**Released** means that every package the change touched is out:

| The change touched                                                         | Judged by                                                                                                                                                                                                                                          |
|----------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| an npm package that the repository publishes                               | npm: the first version since the merge that was built from a commit containing it (the commit npm recorded, else the version’s tag, else the publication time)                                                                                     |
| a Python package that the repository publishes, at the root or in a folder | PyPI, the same way (a tag, else the commit that says `Updated version to X`, else the upload time). For a package in a folder, a tag of that version counts, however it is written, when the package’s own `pyproject.toml` there says the version |
| a private npm package                                                      | the published ones here that depend on it, directly or through others that are not published, since they bundle it; when there are none, as an app                                                                                                 |
| an app that npm does not know                                              | the package that holds it. With `(released)` in the line, or a `publishConfig`, a package npm does not know waits for its first release                                                                                                            |
| a package in another language (`Cargo.toml`, `go.mod`…), or anything else  | the repository’s newest tag; no tags means it makes no releases, and landing is enough                                                                                                                                                             |

A package whose record names an old address of its repository is still that repository’s own, unless another repository has taken the address since.

A file outside any package (a lock file, a workflow) holds nothing back when the change also touched a package; with a package at the root there is no such file, since everything belongs to it. What this cannot tell, so check by hand and write `(landed)` after the reference once it is out:

- a Python package in a folder that is not on PyPI yet, whose project links there do not name this repository, or whose `pyproject.toml` has no `[project]` name, is judged as the Python package that holds it. When none does, the repository’s tags judge it, and without tags landing is enough;
- when neither a tag nor a commit tells what a version was built from, the first one uploaded after the merge reads as holding it, even if it was built just before. A fix of an older line (0.3.81 when 1.2.5 is out) does not count. After a high version uploaded by mistake, or numbers tried and given up (1.0, 2024.1, then 1.1), the normal ones read as such fixes too: the message names the one passed over;
- a Python package whose version is set while it is built, and that is never tagged, is judged by the tags of a package beside it that have the same numbers. When these rule the release out, the message says so;
- a private npm package is followed to every published one that depends on it, also when it only helps to build or test it: such a line waits for a release that is not needed, and its message says so. Not followed: the settings of a linter or a compiler (`eslint-config`, `tsconfig`…) that are only a `devDependencies`, a private package whose name one that is not private has here too, and `peerDependencies`. In a repository too large for GitHub to list whole, only the packages in the folders above the changed files are seen. The published package answers alone: a private app that uses the same package, and is released by tags, is not waited for;
- an npm package whose record on npm names another repository, or none and has no scope, is judged as the package that holds it; with a `publishConfig` it is **unknown** instead;
- a repository whose newest tag is much older than the merge is **unknown**, and one that tags each package (`name@1.2.3`) reads any package’s later tag as this one’s.

Two keyword arguments say where the answers come from: `state_of=` (default: GitHub, through `gh`) and `released=` (default: `mergeset.releases.package_release`, on top of `registry_release` for PyPI and `tag_release` for tags).

Nothing here merges anything: a lander (a hook before a merge, a merge queue, a sweep of open changes) asks and refuses or waits. Validating the set together, each consumer installed against the others’ heads before any of them lands, is the next step ([crowsnest#314](https://github.com/thorwhalen/crowsnest/issues/314)).

## Where the output goes

Reports, evaluation logs, raw validation output and captured fixtures all land in an **artifact store**, never in a repository:

```default
~/.local/share/mergeset/            # $MERGESET_DATA_DIR overrides the root
    reports/<repo>/<timestamp>/     # REPORT.md, report.html — one key per run
    evaluations/<repo>.jsonl        # the append-only log — the source of truth
    logs/                           # raw build/test/lint output
    fixtures/                       # captured failures kept as regression tests
```

This is not tidiness. Everything `mergeset` produces is **captured from the repository it analysed** — source paths, symbol names, stack traces with verbatim code, branch names, PR metadata. Written into that repository (or into `mergeset`’s own), one `git add .` publishes it. So the default is a location no `git add` can reach.

Each kind is a plain `MutableMapping[str, str]`, so the backend is one keyword argument:

```python
from mergeset import analyze, artifact_mall

# Local files, the default:
analyze(repo, changes)

# The same run, with every artifact in S3 — one keyword argument, no other change:
s3 = artifact_mall(store_factory=lambda kind, root: S3Store(bucket, prefix=kind))
analyze(repo, changes, artifacts=s3)
```

A factory is handed the **kind and the root separately**, never a joined filesystem path: a backend with no filesystem should not have to parse one out.

`--report-dir` still writes wherever you point it — an explicit choice, not a default. Without it, each run gets its own key, so re-analysing a repository never overwrites the answer you are comparing against.

Reports render as Markdown and HTML by default, and PDF on request:

```bash
python -m mergeset prs OWNER/REPO --report-format markdown html pdf   # needs mergeset[pdf]
```

The PDF is rendered from the Markdown, not the HTML — the HTML report draws itself from an embedded JSON blob at load time, so a print pipeline that does not run JavaScript would give you a blank page that looks fine until someone opens it.

## Progressive disclosure

The call above takes no configuration and works. Every piece of it is one keyword argument away from being replaced.

| you want to change           | keyword                                                                                                                                                                      |
|------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| where changes come from      | `mergeset.sources` — `branch_changes`, `pr_changes`, `commit_changes`, or any iterable of `Change`                                                                           |
| where artifacts are kept     | `mergeset.storage` — `artifact_store(kind, store_factory=...)`; local files by default, S3 by passing a different factory                                                    |
| what counts as “works”       | `validate=` — `pytest_validation()`, `command_validation('make test')`, `js_validation(...)`, `staged_validation([...])`, `act_validation()`, `callable_validation(my_func)` |
| how much it may spend        | `max_evaluations=`, `max_seconds=`, `max_sets=` — partial results are always returned and labelled partial                                                                   |
| what dropping a change costs | `weight=` — any `Change -> float`                                                                                                                                            |
| where the log lives          | `log=` / `log_path=` — anything with `append` and `__iter__`                                                                                                                 |
| conflict resolution          | `resolver=claude_code_resolver()` — flagged, never silent                                                                                                                    |

## Real repositories are messier than the theory

Three things break the clean picture, and `mergeset` handles each explicitly rather than pretending.

**Stacked changes.** A change cut from another change’s branch already contains it, so subsets are not free: a valid set must be *downward-closed* under the parent relation — and stacks branch, so this is a forest, not a chain. `mergeset` closes sets before evaluating them, merges only the *tips* (merging a tip brings its ancestors), and charges the cost of a change’s whole descendant cone when deciding what to drop. On 15 changes in four stacks this also cuts the search space from 32768 subsets to 576 [11].

**A green PR that will not land.** GitHub’s `mergeable` and CI status are computed against the PR’s *own* base branch (measured once: a pairwise sweep that trusted stale bases reported 13 conflicting pairs where 2 were real [12]). If that branch has moved on, a PR can be green and “CLEAN” on GitHub and still refuse to merge onto `main`. `mergeset` ignores the forge’s verdict whenever the bases disagree, and checks by actually merging.

**Monotonicity is a prior, not a law.** A change can contain the fix that makes another one work, and flaky tests break closure outright. Violations are detected and reported loudly rather than silently trusted; the default defence is to **confirm each minimal conflict once** before recording it (`analyze(confirm_conflicts=True)`): under monotone validation only a FAIL can be a flake, and only the conflict that drops a change matters, so this costs one extra run per conflict, where retrying every failure runs every genuine failure twice. A conflict that does not reproduce is not recorded; it is listed in `Analysis.suspected_flakes`, noted, and its failing set is searched again, and the log keeps both rows (so `show-log --stats` counts it in the flake estimate). `flake_tolerant(validate, retries=1)` stays for whole-run paranoia. Large CI systems treat the same noise statistically: probabilistic bisection [13] and Google’s flake-aware culprit finding [14] weigh repeated noisy answers instead of trusting one, against a backdrop where very few tests ever fail [15].

## When each change brings its own tests

Everything above reads as one oracle judging many changes, and that is the right first picture. In practice a change also adds, edits or removes tests, so the suite that judges a set is the base’s tests with every change’s *oracle delta* applied: their union.

|                      | t1   | t2           | t3   | tA      |
|----------------------|------|--------------|------|---------|
| base                 | t1   | t2           | t3   |         |
| change A             |      |              |      | **+tA** |
| change B (code only) |      |              |      |         |
| change C             |      | **t2 → t2′** |      |         |
| judges `{A, B, C}`   | t1   | t2′          | t3   | tA      |

`mergeset` computes each change’s delta from its diff (`analyze(oracle_classifier=...)`, a seam; the default knows the common runners’ test files and config) and uses it three ways:

- **The closure holds back.** `{B, C}` passing says nothing about `{B}` when C edited `t2`: `{B}` runs the stronger base version. No PASS is inferred for a subset that leaves out a change which edits or removes tests ([ADR 0044](docs/adr/0044-no-pass-is-inferred-across-an-oracle-rewrite.md)).
- **The guard.** A passing set holding such a change is run again with the base’s version of what it rewrote. If that fails, the plan is flagged `ORACLE WEAKENED`: C’s rewrite may hide what B breaks ([ADR 0045](docs/adr/0045-a-rewritten-test-is-also-judged-by-the-base-s-version.md)).
- **The direction.** A conflict whose failing test one change brought reads “A’s test fails on B’s code”, and A’s test is run on base+B to say whether B breaks it or the test needs A’s own code. An interaction to decide, not a verdict ([ADR 0046](docs/adr/0046-a-conflict-says-which-way-it-points.md)).

Pictures: [the explainer’s many-to-many section](https://i2mint.github.io/mergeset/explainer/#oracle). `oracle_classifier=None` turns all of it off.

## Validation is a sequence, not a command

Real projects do not have “the test command”. They have an install step (slow, and only needed when the lockfile moved), a build step that is a *prerequisite* of testing rather than part of it, then tests, then lint. A single pass/fail bit throws away the distinction you most need — “failed to build” is not “tests failed”.

From the CLI, the same thing, repeatable and ordered:

```bash
python -m mergeset prs OWNER/REPO --repo . \
    --validate-stage 'setup:pnpm install --frozen-lockfile' \
                     'build:pnpm run build' \
                     'test:pnpm run test' \
                     'lint:pnpm run lint' \
    --validate-fingerprint 'setup:pnpm-lock.yaml' \
    --validate-optional lint \
    --reuse-worktree /tmp/mergeset-wt
```

An optional stage’s failure is recorded but does not veto the set — for a lint the project runs as a separate job rather than a gate.

The evaluation log reuses a verdict only when the commits and the validator are the same, and “the validator” means its command text. When the command runs a script that lives outside the repository (`--validate-command 'python ~/checks/smoke.py'`), add `--validate-input ~/checks/smoke.py` (repeatable; a directory works too): the script’s contents then join the validator’s fingerprint, and editing it re-runs the sets instead of reusing the old script’s verdicts. In the library, `command_validation`, `pytest_validation`, `act_validation`, `staged_validation` and `js_validation` take `inputs=[...]`. The contents are read when the validator is made and checked again around every run: an input edited mid-run stops the run instead of recording a verdict under the old fingerprint.

From the library:

```python
from mergeset import ValidationStage, staged_validation, file_fingerprint

validate = staged_validation(
    [
        ValidationStage(
            "setup",
            "pnpm install --frozen-lockfile",
            fingerprint=file_fingerprint("pnpm-lock.yaml"),
        ),
        ValidationStage("build", "pnpm run build"),
        ValidationStage("test", "pnpm run test"),
        ValidationStage("lint", "pnpm run lint", required=False),
    ]
)
analyze(repo, changes, validate=validate, reuse_worktree="/tmp/scratch-wt")
```

The fingerprinted stage runs only when its inputs actually change, and `reuse_worktree` keeps one tree across the whole run — so an expensive install is paid once, not once per evaluation.

## Tiered validation: screen cheaply, confirm expensively

When the real check is too slow to run on every candidate set (a browser suite, a container build), give `mergeset` a ladder of validators, cheapest first. The first tier screens every set the search touches; each later tier only confirms the sets its predecessor left standing, so the expensive suite runs on a handful of sets instead of dozens. Each tier keeps its own evaluation log, because a cheap PASS is not evidence about an expensive tier.

```bash
python -m mergeset prs OWNER/REPO --repo . \
    --validate-stage 'setup:pnpm install --frozen-lockfile' 'test:pnpm run test' \
    --validate-fingerprint 'setup:pnpm-lock.yaml' \
    --tier unit 'e2e:pnpm run e2e' \
    --tier-cost 'e2e:300' \
    --confirm-budget-seconds 1800 \
    --must-include pr42
```

`--tier 'name:command'` is a tier that runs one command. A bare name (`unit` above) is the tier the `--validate-*` flags describe: stages compose *inside* a validator, tiers compose *across* validators. `--tier-cost` declares what an untimed tier costs per run, so it is not scheduled as if it were cheap; `--confirm-budget-seconds` and `--confirm-max-runs` bound what the deeper tiers may spend, admitting runs on the pessimistic estimate. `--must-include` also reports the best plan that keeps a given change, which is a different question from the maximal sets and is answered alongside them. The report says how deep validation got, what each tier spent, and whether each price was measured or declared. The library entry point is `analyze_tiered`.

## Narrowing: rerun only what failed

Once a set fails, finding the culprit means running the check again on smaller sets, and a full suite each time is mostly spent on tests that already passed. `--narrow-to-failing` makes the culprit search rerun only the failing tests (or the stages up to the failing one), and records a conflict only once the full check confirms it minimal. A narrowed check is used only if it fails on the set and passes on the base, and a narrowed run that fails differently counts as failing, never as passing. Narrowed verdicts have their own fingerprint and their own log.

```bash
# the default pytest validator needs no template
python -m mergeset branches feat-a feat-b feat-c --base main --narrow-to-failing

# any other runner: say how to rerun a subset, with {tests} and/or {files}
python -m mergeset prs OWNER/REPO --repo . \
    --validate-stage 'setup:pnpm install --frozen-lockfile' 'test:pnpm vitest run' \
    --validate-narrow 'test:pnpm vitest run {files}' \
    --narrow-to-failing
```

With `--validate-command`, give one template. In the library: `analyze(..., narrow_to_failing=True)`, with the template on `ValidationStage(..., narrow=...)` or `command_validation(..., narrow=...)`; `narrowed_validation` builds the narrowed check from a failed outcome. With `--tier`, every tier that can narrow (the default pytest validator, or one with a template) shrinks its own failures that way, which pays most where a run is dearest; a tier with a command takes its template by name (`--tier unit "e2e:pnpm e2e" --validate-narrow "e2e:pnpm e2e {files}"`). `--merge-only` alone has nothing to narrow, `--validate-narrow` without `--narrow-to-failing` is refused, and with `--resolver` a narrowed check shares the resolver’s answers with the full check, so a run asks about each conflict once (again only when the resolver raised).

## Fail first: run the likeliest failures before the full check

A full validation can spend most of an hour on builds before it reaches the test that fails. `--fail-first` reads the evaluation log as a failure history and, before each set’s full validation, runs only the tests most likely to fail for that set (a *probe*, through the same `{tests}`/`{files}` template narrowing uses). The prediction weighs:

- **per test and file**: what failed before, recent failures more (a half-life of 14 days);
- **per change**: failures that held one of the changes being judged, less when they were about an older head of it;
- **per changed file**: the test files the changes edit, and failing tests named like a changed source file;
- **per stage**: a cheap stage (median under 5 minutes) that failed before runs whole.

The probe only steers the search. A set that fails it fails there, in the time of those tests, when the run names one of the predicted tests as failing and the same probe passes on the base; anything else (a runner that found no such test, a failure the base shares) is inconclusive and the full check answers. Only files that exist on the base and that the set does not delete are probed, a staged probe runs every stage the full check runs before the tests (an install, a build), and a test the base fails too is set aside. A set that passes the probe gets the full check. The probes’ verdicts go to their own log, never the full check’s, and every conflict is confirmed by a real run of the full check before it is recorded: a wrong probe costs runs, never a wrong plan. When the budget runs out before that, a `NOT CONFIRMED` note names the conflict.

```bash
python -m mergeset prs OWNER/REPO --repo . \
    --validate-stage 'setup:npm ci' 'gate:npm run gate' \
    --validate-fingerprint 'setup:package-lock.json' \
    --validate-narrow 'gate:npx vitest run {files}' \
    --fail-first --risk-from-history --no-decompose
```

`--risk-from-history` gives each change the failure prior its history says (blame shared over the members of each failing set, against the base rate): risky changes run alone first, and every failing set is split with the riskiest changes in its first half. On random worlds that cuts runs by about a third when the priors are informative. `--shrink halve` names merge-queue bisection; inside mergeset’s search it costs the same runs as the default QuickXplain (which is recursive halving too), so it is there to compare, not to switch to. `--no-decompose` validates the whole set first instead of each file-overlap component: with a slow whole-repository check and fail-first on, a failing whole set costs minutes, so the whole set first is the cheap bet.

In the library: `analyze(..., fail_first=True, risk="history")`; `FailureHistory.from_rows(log.rows)` is the history, `FailFirst(...)` tunes it, and a validator’s `rerun(tests=, files=, stages=)` (`rerun_validation`) runs only some of its checks.

### Several sets at the same time: `--at-once`

`--at-once 3` validates up to three sets side by side, each in a worktree of its own. While a failure is shrunk to its conflict, the sets that may be needed next are run together: fewer waits, for more runs. How many waits, in simulations of 16 changes that share no file (a wait is one run, or several at the same time; runs in parentheses):

|                                                                  |   one at a time | `--at-once 3`   | `--at-once 7`   |
|------------------------------------------------------------------|-----------------|-----------------|-----------------|
| one change broken on its own and one pair, with `--no-decompose` |              21 | 14 (29 runs)    | 11 (42 runs)    |
| the same, by default                                             |              30 | 26 (35 runs)    | 24 (43 runs)    |
| three changes broken on their own, with `--no-decompose`         |              22 | 18 (29 runs)    | 16 (38 runs)    |
| the same, by default                                             |              20 | 20 (20 runs)    | 20 (20 runs)    |

So it is for `--no-decompose`, or changes that share files: only the full checks that shrink a failure run together. By default changes that share no file are first checked one by one, and those runs, a set that passes, the runs that confirm a conflict and narrowed checks still take one wait each.

Once two changes were found broken on their own, the others are looked for in two rounds ([culpa](https://github.com/i2mint/culpa)’s `two_round_split`): every change in a few pools, run together, then every change no passing pool cleared, alone, run together. With 16 changes, five of them broken, and `--no-decompose`: 30 waits one at a time, 23 with `--at-once 4` and splitting one set at a time, 17 with the two rounds (for 30, 35 and 37 runs). The two rounds trade runs for waits, so under a budget of runs they can resolve less: `split_failures=split_culprits` keeps the split one set at a time.

The default is 1, because only you know that two runs of your check do not disturb each other: a port, a shared database, the machine’s memory. An interrupt ends all of them (a check of your own in Python is waited for, unless it starts its programs through `mergeset.validation.run_tree`). The sets still run one at a time with `--reuse-worktree`, a resolver or `--fail-first`, and in the deeper tiers of `--tier`. In the library: `analyze(..., at_once=3)`.

The conflicts found are the same, except where one change repairs another, or a budget ends the search: some of it then went to sets that were not needed. A set run only on a guess may fail by chance like any other; that failure is marked `guessed` in the log, is not taken to hold for larger sets, and is run again before a conflict is made of it. Durations in the log are those of checks that ran side by side, so `show-log --stats` shows them longer than they are alone.

## Measuring the log: `show-log --stats`

Whether to batch changes, and how many at a time, depends on how often integration fails, whether failures are single changes or interactions, how much sooner failing runs end, and how flaky the tests are. The log already holds all four:

```bash
python -m mergeset show-log --stats [--since 2026-12-01 --until 2026-12-05]
```

prints the integration failure rate (p-hat, with a Wilson interval, over searches on distinct commits; textual conflicts found while searching are counted apart, exclusions known up front are not in the log), conflict sizes and the interaction share, median passing and failing durations (per stage when recorded), and a flake estimate (sets re-evaluated against the same commits that disagreed with themselves, plus monotonicity violations). In Python: `mergeset.stats.log_statistics(log.rows, since=..., until=...)`.

## Output

- **Markdown report** — the merge plans first, then what stops the rest, then the evidence.
- **Self-contained HTML** — one file, no build step, no network: the conflict graph (textual vs validation conflicts distinguished), the plans, and the evaluation log.
- **Exit status** — `0` when the run finished or stopped on its budget; `3` when a search aborted (the report says `ABORTED` and why, and is still printed in full: it is what was established, not an answer). It exits `5` when it refused, and there is no report.
- **Integration branches** — `--integration-branches` creates a local `integration/<date>-<k>` per maximal set so you can test one by hand. It only ever creates *new local* branches; it never touches an existing branch and never pushes.

## Requirements

- Python ≥ 3.10, git ≥ 2.38 (for `git merge-tree --write-tree`; checked at startup with a message telling you how to fix it).
- `gh`, authenticated, only if you use the pull-request source.
- Whatever your validation command needs. Capabilities are checked up front rather than failing halfway through a long run.

## Reading further

[The explainer](https://i2mint.github.io/mergeset/explainer/) draws the mechanisms and modes. [`docs/adr/`](docs/adr/README.md) records every non-obvious design choice and why — one numbered ADR per decision, with an index. [`docs/RESEARCH.md`](docs/RESEARCH.md) covers the MUS/MSS literature this is built on, the merge-queue prior art, and what was deliberately not depended on.

## References

1. Gerrit Code Review. Changes. [Gerrit documentation](https://gerrit-review.googlesource.com/Documentation/concept-changes.html)
2. Zuul project. Project gating, and cross-project dependencies (`Depends-On`). [Zuul documentation](https://zuul-ci.org/docs/zuul/latest/gating.html)
3. Git project. git-merge-tree(1). [git-scm.com](https://git-scm.com/docs/git-merge-tree)
4. Liffiton MH, Previti A, Malik A, Marques-Silva J. Fast, flexible MUS enumeration. *Constraints*. 2016;21(2):223-250. [Springer](https://link.springer.com/article/10.1007/s10601-015-9183-0)
5. Junker U. QUICKXPLAIN: preferred explanations and relaxations for over-constrained problems. In: *Proc. AAAI-04*. 2004:167-172. [AAAI](https://cdn.aaai.org/AAAI/2004/AAAI04-027.pdf)
6. mergeset. Research notes: MUS/MSS enumeration and merge-queue prior art. [docs/RESEARCH.md](docs/RESEARCH.md)
7. Reiter R. A theory of diagnosis from first principles. *Artificial Intelligence*. 1987;32(1):57-95. [ScienceDirect](https://www.sciencedirect.com/science/article/pii/0004370287900622)
8. Zeller A, Hildebrandt R. Simplifying and isolating failure-inducing input. *IEEE Trans. Software Engineering*. 2002;28(2):183-200. [The Debugging Book](https://www.debuggingbook.org/html/DeltaDebugger.html)
9. Dorfman R. The detection of defective members of large populations. *Annals of Mathematical Statistics*. 1943;14(4):436-440. [Project Euclid](https://projecteuclid.org/journals/annals-of-mathematical-statistics/volume-14/issue-4/The-Detection-of-Defective-Members-of-Large-Populations/10.1214/aoms/1177731363.full)
10. Ananthanarayanan S, Ardekani MS, Haenikel D, et al. Keeping master green at scale. In: *Proc. EuroSys 2019*. [ACM](https://dl.acm.org/doi/pdf/10.1145/3302424.3303970)
11. mergeset. ADR 0015: stacks are a forest and the constraint lives in the core. [docs/adr/0015](docs/adr/0015-stacks-are-a-forest-and-the-constraint-lives-in-the-core.md)
12. mergeset. ADR 0013: git merge-tree is always chained through base. [docs/adr/0013](docs/adr/0013-git-merge-tree-is-always-chained-through-base.md)
13. Waeber R, Frazier PI, Henderson SG. Bisection search with noisy responses. *SIAM J. Control and Optimization*. 2013;51(3):2261-2279. [SIAM](https://epubs.siam.org/doi/10.1137/120861898)
14. Henderson TAD, Dorward B, Nickell E, Johnston C, Kondareddy A. Flake aware culprit finding. In: *Proc. ICST 2023, Industry track*. [Google Research](https://research.google/pubs/flake-aware-culprit-finding/)
15. Memon A, Gao Z, Nguyen B, Dhanda S, Nickell E, Siemborski R, Micco J. Taming Google-scale continuous testing. In: *Proc. ICSE-SEIP 2017*:233-242. [Google Research](https://research.google/pubs/taming-google-scale-continuous-testing/)


# api.html.md

# API reference

| [`mergeset`](_autosummary/mergeset.html.md#module-mergeset)   | Which of these branches can be merged together?   |
|-----------------------------------------------------------------------------|---------------------------------------------------|


# _autosummary/mergeset.html.md

# mergeset

Which of these branches can be merged together?

Given a base commit and *n* candidate changes (branches, PRs, commits),
`mergeset` finds the **maximal sets** that merge cleanly and still pass
validation — and the minimal **conflicts** that stop the rest.

The simple case is one call:

```default
from mergeset import analyze, branch_changes, markdown_report

changes = list(branch_changes('.', ['feature-a', 'feature-b'], base='main'))
analysis = analyze('.', changes)
print(markdown_report(analysis))
```

Everything expensive is cached in an append-only JSONL log, so a second run
costs nothing for sets already decided, and the cheap oracles (per-change CI
status, `git merge-tree` textual conflicts, file-overlap decomposition) run
first so that most answers never cost a test run at all.

Every piece is one keyword argument away from being replaced: where changes come
from (`mergeset.sources`), how a set is merged and validated
(`mergeset.oracle`, `mergeset.validation`), how the search spends its budget
(`mergeset.solve`), how results are rendered (`mergeset.report`), and where
artifacts are kept (`mergeset.storage`).

Everything mergeset produces — reports, evaluation logs, captured validation
output, fixtures — is derived from whatever repository was analysed, so it goes
to an artifact store rooted at `~/.local/share/mergeset/<kind>/` and **never**
into a repository. Point that store at S3 with one keyword argument; no caller
changes.

### Functions

| [`collisions`](_autosummary/mergeset.html.md#mergeset.collisions)(repo, change, others, \*[, base, ...])   | Which of `others` `change` collides with, and on which files.                                                              |
|------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------|
| [`declared_overlaps`](_autosummary/mergeset.html.md#mergeset.declared_overlaps)(repo, files, others, \*[, ...])   | The changes in flight that touch any of `files`: work not yet written.                                                     |
| [`pr_collisions`](_autosummary/mergeset.html.md#mergeset.pr_collisions)(repo_spec, number, \*[, repo, ...])   | [`collisions()`](_autosummary/mergeset.html.md#mergeset.collisions) for one open PR of `repo_spec` against the others open.      |
| [`analyze`](_autosummary/mergeset.html.md#mergeset.analyze)(repo, changes, \*[, base, validate, ...])   | Find the maximal sets of `changes` that merge and validate on `base`.                                                      |
| [`skills_dir`](_autosummary/mergeset.html.md#mergeset.skills_dir)()                                        | The directory of skills bundled inside the installed package.                                                              |
| [`install_skills`](_autosummary/mergeset.html.md#mergeset.install_skills)([target, skills_root, link, ...])    | Put the bundled skills where an agent host will find them.                                                                 |
| [`bundled_skills`](_autosummary/mergeset.html.md#mergeset.bundled_skills)([skills_root])                       | Yield the directory of every bundled skill (each holding a `SKILL.md`).                                                    |
| [`analyze_tiered`](_autosummary/mergeset.html.md#mergeset.analyze_tiered)(repo, changes, \*, tiers[, ...])     | Screen with the cheap tier, confirm the frontier with the expensive ones.                                                  |
| [`anytime_answer`](_autosummary/mergeset.html.md#mergeset.anytime_answer)(change_ids, conflicts, \*, ...)      | The best validated set so far, plus a sound bound on what is being missed.                                                 |
| [`best_set_including`](_autosummary/mergeset.html.md#mergeset.best_set_including)(change_ids, evaluate, \*, ...)   | The heaviest validated set that **contains** every change in `must_include`.                                               |
| [`chained_evaluate`](_autosummary/mergeset.html.md#mergeset.chained_evaluate)(evaluators)                        | Compose per-tier evaluators into one, short-circuiting on the first failure.                                               |
| [`tier_lines`](_autosummary/mergeset.html.md#mergeset.tier_lines)(repo, tier, \*[, store])                 | The append-only lines object backing one tier's evaluation log.                                                            |
| [`cost_from_log`](_autosummary/mergeset.html.md#mergeset.cost_from_log)(log, \*, tier[, declared, ...])       | Seed a cost model from an existing evaluation log — the real default.                                                      |
| [`set_cost`](_autosummary/mergeset.html.md#mergeset.set_cost)(cost_model, tiers, subset, \*[, ...])      | What it costs to take `subset` all the way down `tiers`.                                                                   |
| [`change_set`](_autosummary/mergeset.html.md#mergeset.change_set)(ids)                                     | Normalize any iterable of change ids into a `frozenset`.                                                                   |
| [`set_key`](_autosummary/mergeset.html.md#mergeset.set_key)(ids)                                        | A stable, hashable, JSON-friendly key for a change set.                                                                    |
| [`branch_changes`](_autosummary/mergeset.html.md#mergeset.branch_changes)(repo, branches, \*[, base, prefix])  | Changes from local or remote branches.                                                                                     |
| [`commit_changes`](_autosummary/mergeset.html.md#mergeset.commit_changes)(repo, commits, \*[, base])           | Changes from an explicit list of commit-ishes, one change per commit.                                                      |
| [`pr_changes`](_autosummary/mergeset.html.md#mergeset.pr_changes)(repo, pull_requests, \*[, base, ...])    | Turn `gh pr list` records into changes.                                                                                    |
| [`fetch_pull_requests`](_autosummary/mergeset.html.md#mergeset.fetch_pull_requests)(repo_spec, \*[, author, ...])   | Raw `gh pr list` records for `repo_spec` (`owner/name`).                                                                   |
| [`fetch_failed_steps`](_autosummary/mergeset.html.md#mergeset.fetch_failed_steps)(checks, \*[, timeout])           | Names of the failed steps behind a PR's failed checks, read with `gh`.                                                     |
| [`local_branch_names`](_autosummary/mergeset.html.md#mergeset.local_branch_names)(repo, \*[, pattern, exclude])    | Local branch names, optionally filtered by a glob `pattern`.                                                               |
| [`detect_stacks`](_autosummary/mergeset.html.md#mergeset.detect_stacks)(changes)                              | Map change id -> the change id it is stacked on, for PR stacks.                                                            |
| [`pytest_validation`](_autosummary/mergeset.html.md#mergeset.pytest_validation)(\*[, args, timeout, env, ...])    | A validator that runs the project's pytest suite, fail-fast by default.                                                    |
| [`command_validation`](_autosummary/mergeset.html.md#mergeset.command_validation)(command, \*[, timeout, ...])     | A validator that runs an arbitrary shell command in the merged worktree.                                                   |
| [`act_validation`](_autosummary/mergeset.html.md#mergeset.act_validation)(\*[, job, timeout, env, inputs])     | A validator that runs the repository's GitHub Actions locally with `act`.                                                  |
| [`callable_validation`](_autosummary/mergeset.html.md#mergeset.callable_validation)(func)                           | Adapt a plain user callable into a validator.                                                                              |
| [`merge_only_validation`](_autosummary/mergeset.html.md#mergeset.merge_only_validation)()                             | A validator that accepts anything that merged cleanly.                                                                     |
| [`flake_tolerant`](_autosummary/mergeset.html.md#mergeset.flake_tolerant)(validate, \*[, retries])             | Re-run a failing validation `retries` times before believing it.                                                           |
| [`narrowed_validation`](_autosummary/mergeset.html.md#mergeset.narrowed_validation)(validate, outcome)              | The cheapest check that reproduces the failure in `outcome`, or `None`.                                                    |
| [`staged_validation`](_autosummary/mergeset.html.md#mergeset.staged_validation)(stages, \*[, env, inputs])        | Run an ordered list of [`ValidationStage`](_autosummary/mergeset.html.md#mergeset.ValidationStage) steps, reporting which one failed. |
| [`js_validation`](_autosummary/mergeset.html.md#mergeset.js_validation)(\*[, install, build, test, ...])      | A staged validator shaped like a JavaScript project.                                                                       |
| [`file_fingerprint`](_autosummary/mergeset.html.md#mergeset.file_fingerprint)(\*paths)                           | A fingerprint function over the contents of the given repo-relative files.                                                 |
| [`inputs_digest`](_autosummary/mergeset.html.md#mergeset.inputs_digest)(paths, \*[, cache])                   | A digest of each path's current contents, keyed by its real path.                                                          |
| [`tips`](_autosummary/mergeset.html.md#mergeset.tips)(subset, parents)                               | The members of `subset` that nothing else in `subset` is stacked on.                                                       |
| [`close_down`](_autosummary/mergeset.html.md#mergeset.close_down)(subset, parents)                         | Add every ancestor, so the set becomes a valid thing to ask for.                                                           |
| [`close_up`](_autosummary/mergeset.html.md#mergeset.close_up)(subset, parents)                           | Add every descendant — what dropping these changes actually costs.                                                         |
| [`largest_closed_subset`](_autosummary/mergeset.html.md#mergeset.largest_closed_subset)(subset, parents)              | Drop members whose ancestors are missing — the set you can actually merge.                                                 |
| [`cone_weights`](_autosummary/mergeset.html.md#mergeset.cone_weights)(weights, parents)                      | Re-weight each change by the cost of dropping its whole descendant cone.                                                   |
| [`ancestors`](_autosummary/mergeset.html.md#mergeset.ancestors)(change, parents)                          | Every change `change` is stacked on, transitively.                                                                         |
| [`descendants`](_autosummary/mergeset.html.md#mergeset.descendants)(change, parents)                        | Every change stacked on `change`, transitively — its *cone*.                                                               |
| [`count_closed_subsets`](_autosummary/mergeset.html.md#mergeset.count_closed_subsets)(parents, changes)              | How many downward-closed subsets exist — the size of the real search space.                                                |
| [`git_oracle`](_autosummary/mergeset.html.md#mergeset.git_oracle)(repo, base, changes, \*[, ...])          | Build the evaluator: merge the set onto `base`, then validate the tree.                                                    |
| [`merge_order`](_autosummary/mergeset.html.md#mergeset.merge_order)(subset, changes)                        | A deterministic merge order for a change set.                                                                              |
| [`claude_code_resolver`](_autosummary/mergeset.html.md#mergeset.claude_code_resolver)(\*[, timeout, command])        | Resolve conflicts with a Claude Code subagent, under a strict policy.                                                      |
| [`find_maximal_good_sets`](_autosummary/mergeset.html.md#mergeset.find_maximal_good_sets)(changes, evaluate, \*)       | Enumerate maximal good subsets of `changes`, cheapest-dropped first.                                                       |
| [`quickxplain`](_autosummary/mergeset.html.md#mergeset.quickxplain)(evaluate, candidates, \*[, ...])        | Shrink a known-bad set to one minimal conflict, in O(k log n) evaluations.                                                 |
| [`minimal_hitting_sets`](_autosummary/mergeset.html.md#mergeset.minimal_hitting_sets)(conflicts, \*[, weight, ...])  | Yield each minimal hitting set of `conflicts`, cheapest total weight first.                                                |
| [`independent_components`](_autosummary/mergeset.html.md#mergeset.independent_components)(changes, files_of)           | Split changes into groups that cannot possibly interact via files.                                                         |
| [`combine_components`](_autosummary/mergeset.html.md#mergeset.combine_components)(per_component)                   | Cartesian-combine per-component maximal sets into global ones.                                                             |
| [`textual_conflict`](_autosummary/mergeset.html.md#mergeset.textual_conflict)(repo, base, head_a, head_b)        | Conflicting files if merging both heads onto `base` clashes textually.                                                     |
| [`pairwise_textual_conflicts`](_autosummary/mergeset.html.md#mergeset.pairwise_textual_conflicts)(repo, base, heads)       | Yield `(id_a, id_b, files)` for every pair that conflicts textually.                                                       |
| [`singleton_textual_conflicts`](_autosummary/mergeset.html.md#mergeset.singleton_textual_conflicts)(repo, base, heads)      | Yield `(id, files)` for every change that will not even merge onto base.                                                   |
| [`changed_files`](_autosummary/mergeset.html.md#mergeset.changed_files)(repo, base, head)                     | Files a change touches, as `git diff --name-only base...head`.                                                             |
| [`merge_sequence`](_autosummary/mergeset.html.md#mergeset.merge_sequence)(repo, base, heads)                   | Merge every head onto `base`, one at a time, without any worktree.                                                         |
| [`merged_worktree`](_autosummary/mergeset.html.md#mergeset.merged_worktree)(repo, base, heads, \*[, ...])       | Materialize `base` plus every head in a worktree, ready for validation.                                                    |
| [`persistent_worktree`](_autosummary/mergeset.html.md#mergeset.persistent_worktree)(repo, base, path)               | Create (once) a worktree meant to be reused across many evaluations.                                                       |
| [`create_integration_branch`](_autosummary/mergeset.html.md#mergeset.create_integration_branch)(repo, name, base, ...)    | Create a local branch holding `base` + all heads, for manual testing.                                                      |
| [`markdown_report`](_autosummary/mergeset.html.md#mergeset.markdown_report)(analysis, \*[, title])              | Render the analysis as Markdown.                                                                                           |
| [`html_report`](_autosummary/mergeset.html.md#mergeset.html_report)(analysis, \*[, title])                  | Render the analysis as one self-contained HTML file.                                                                       |
| [`artifact_store`](_autosummary/mergeset.html.md#mergeset.artifact_store)(kind, \*[, rootdir, ...])            | A store for one kind of artifact — `str` values, or `bytes`.                                                               |
| [`artifact_mall`](_autosummary/mergeset.html.md#mergeset.artifact_mall)(\*[, rootdir, store_factory, ...])    | All the artifact stores, keyed by kind — a *mall*, in `dol` terms.                                                         |
| [`artifact_path`](_autosummary/mergeset.html.md#mergeset.artifact_path)(kind[, key, rootdir, app_name])       | Filesystem path for `kind`/`key` under the *local* artifact root.                                                          |
| [`app_data_rootdir`](_autosummary/mergeset.html.md#mergeset.app_data_rootdir)(\*[, app_name, envvar])            | The artifact root for `app_name`, honouring `$MERGESET_DATA_DIR`.                                                          |
| [`evaluation_log_path`](_autosummary/mergeset.html.md#mergeset.evaluation_log_path)(repo, \*[, rootdir, app_name])  | Default evaluation-log path for `repo` — in the artifact store.                                                            |
| [`evaluation_lines`](_autosummary/mergeset.html.md#mergeset.evaluation_lines)(repo, \*[, store, rootdir, ...])   | The append-only lines object backing this repo's evaluation log.                                                           |
| [`run_key`](_autosummary/mergeset.html.md#mergeset.run_key)(repo, \*[, at])                             | A key naming one run of one repository: `<repo-slug>/<timestamp>`.                                                         |
| [`slash_separated_keys`](_autosummary/mergeset.html.md#mergeset.slash_separated_keys)(store, \*[, sep])              | Make `/` the key separator whatever the platform's is.                                                                     |

### Classes

| [`Collision`](_autosummary/mergeset.html.md#mergeset.Collision)(other, kind, files[, shared, ...])      | One other change this change will run into.                                                           |
|----------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------|
| [`CollisionReport`](_autosummary/mergeset.html.md#mergeset.CollisionReport)(change, base, files[, ...])       | What [`collisions()`](_autosummary/mergeset.html.md#mergeset.collisions) found for one change.              |
| [`Analysis`](_autosummary/mergeset.html.md#mergeset.Analysis)(repo, base, base_sha, changes[, ...])    | Everything a run learned.                                                                             |
| [`TieredAnalysis`](_autosummary/mergeset.html.md#mergeset.TieredAnalysis)(tiers, analysis, logs, cost_model) | Result of a tiered run.                                                                               |
| [`Tier`](_autosummary/mergeset.html.md#mergeset.Tier)(name, validate[, cost, available])           | One rung of validation, from cheapest to dearest.                                                     |
| [`AnytimeAnswer`](_autosummary/mergeset.html.md#mergeset.AnytimeAnswer)(best, best_weight, best_tier, ...)  | The best answer so far, and how much better an answer could still be.                                 |
| [`CostModel`](_autosummary/mergeset.html.md#mergeset.CostModel)(\*args, \*\*kwargs)                     | What the scheduler needs to know about price.                                                         |
| [`MeasuredCost`](_autosummary/mergeset.html.md#mergeset.MeasuredCost)([declared, per_change, ...])         | A per-tier cost model fitted to observations, backed by declarations.                                 |
| [`Change`](_autosummary/mergeset.html.md#mergeset.Change)(id, head, base[, source, weight, meta])    | One candidate change: everything between `base` and `head`.                                           |
| [`ChangeSet`](_autosummary/mergeset.html.md#mergeset.ChangeSet)                                         |                                                                                                       |
| [`Evaluation`](_autosummary/mergeset.html.md#mergeset.Evaluation)(subset, verdict[, stage, merge, ...])  | One row of the evaluation log — the single source of truth.                                           |
| [`Verdict`](_autosummary/mergeset.html.md#mergeset.Verdict)(\*values)                                 | Outcome of evaluating a set.                                                                          |
| [`MergeOutcome`](_autosummary/mergeset.html.md#mergeset.MergeOutcome)(ok[, reason, ...])                   | Result of merging a change set onto its base.                                                         |
| [`ValidationOutcome`](_autosummary/mergeset.html.md#mergeset.ValidationOutcome)(ok[, failing_tests, ...])       | Result of validating a merged tree.                                                                   |
| [`StageRun`](_autosummary/mergeset.html.md#mergeset.StageRun)(name[, duration, returncode, ...])       | What one stage of a staged validation did, and what it cost.                                          |
| [`EvaluationLog`](_autosummary/mergeset.html.md#mergeset.EvaluationLog)([store, pins, trust_unpinned, ...]) | Append-only record of evaluations, plus the monotone closure over it.                                 |
| [`JsonlLines`](_autosummary/mergeset.html.md#mergeset.JsonlLines)(path)                                  | Append-only sequence of JSON objects backed by one file.                                              |
| [`MemoryLines`](_autosummary/mergeset.html.md#mergeset.MemoryLines)([iterable])                           | In-memory stand-in for [`JsonlLines`](_autosummary/mergeset.html.md#mergeset.JsonlLines) (tests, dry runs). |
| [`ValidationStage`](_autosummary/mergeset.html.md#mergeset.ValidationStage)(name, command[, ...])             | One step of a staged validation.                                                                      |
| [`StoreLines`](_autosummary/mergeset.html.md#mergeset.StoreLines)(store, key)                            | Lines backed by one key of a `MutableMapping` — the non-file backend.                                 |

### Exceptions

| [`MergesetError`](_autosummary/mergeset.html.md#mergeset.MergesetError)                                    | Base class for errors this package raises deliberately.                    |
|---------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------|
| [`EvaluationAborted`](_autosummary/mergeset.html.md#mergeset.EvaluationAborted)(why[, conflicts, best_so_far]) | An evaluation could not be performed (`Verdict.ERROR`, ADR 0017).          |
| [`CapabilityError`](_autosummary/mergeset.html.md#mergeset.CapabilityError)                                  | A required external capability is missing; the message says how to fix it. |

### *class* mergeset.Analysis(repo, base, base_sha, changes, head_shas=dict(), maximal_sets=list(), conflicts=list(), textual_conflicts=list(), components=list(), files_by_change=dict(), oracle_deltas=dict(), directions=list(), stacks=dict(), merged_through=dict(), weights=dict(), own_weights=dict(), singleton_conflicts=dict(), components_combined=False, aborted_tier=None, aborted_phase=None, unverified_sets=list(), log=None, tier_logs=dict(), narrowed_log=None, resolver_answers=dict(), uncounted_narrowed=0, probing=None, probe_log=None, searches=list(), notes=list(), pre_existing=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Everything a run learned. Every field is derivable from `log` + git.

#### *property* aborted *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

Why a search stopped on an `ERROR`, or `None`.

An abort is not a budget stop (ADR 0017, 0036): the run could not do
what it was asked, and what it reports is only what it had established.

#### aborted_phase *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

the tiers’
results are complete, only that phase’s answer is missing.

* **Type:**
  A phase after the tiers that aborted (`"--must-include"`)

#### aborted_tier *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

The confirm tier whose search aborted, when one did after the screen
finished (`None`: the screen itself aborted, or nothing did).

#### *property* answered *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

the one across the batches
when there was one, whatever the searches before it.

* **Type:**
  Whether the search that gives the answer finished

#### *property* by_id *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Change](_autosummary/mergeset.base.html.md#mergeset.base.Change)]*

Changes keyed by id.

#### components_combined *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

Whether the per-component answers were trusted to combine, or whether a
global search had to verify them. See `analyze(component_local=...)`.

#### directions *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Direction](_autosummary/mergeset.attribution.html.md#mergeset.attribution.Direction)]*

Conflicts whose failing test belongs to one of their changes, with
which way they point (“A’s test fails on B’s code”, ADR 0046).

#### *property* evaluations *: [int](https://docs.python.org/3/builtins/functions.html#int)*

How many expensive evaluations this analysis rests on.

In a tiered run, those of the first tier (`log`); every tier’s count
is [`evaluations_by_tier`](_autosummary/mergeset.html.md#mergeset.Analysis.evaluations_by_tier), which is what the reports show.

Counted from the **log**, which is the source of truth, not from the
search state, which only knows what *this process* ran. Regenerating a
report from a complete log spends nothing, and the search-state number
then reads 0 — so the better the cache worked, the more the archived
report understated the work. A real 18-candidate run that cost 9
evaluations and 344 s reported “0 expensive evaluations spent”.

Rows are counted when they decided something about this candidate set:
a recorded PASS or FAIL (an ERROR established nothing) over a subset of
the changes in play (so an older run’s rows for a different candidate
set in the same log are not claimed as this analysis’s work). The base
check counts — it is an evaluation, and on a real project it is one of
the slowest.

#### *property* evaluations_by_tier *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [int](https://docs.python.org/3/builtins/functions.html#int)]*

[`evaluations`](_autosummary/mergeset.html.md#mergeset.Analysis.evaluations), per tier, cheapest first; empty when untiered.

#### *property* evaluations_this_run *: [int](https://docs.python.org/3/builtins/functions.html#int)*

How many expensive evaluations *this process* spent.

The number a progress display wants — 0 on a re-run is correct here and
misleading in a report. See [`evaluations`](_autosummary/mergeset.html.md#mergeset.Analysis.evaluations).

#### *property* exhausted *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff every component’s search finished rather than hit a budget.

#### head_shas *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

Full head sha of each change, resolved once at the start. Everything that
merges uses these, never the refs, so what is recorded is what was merged.

#### logs_deepest_first()

Every tier’s log by name, or the one log under `""` when not tiered.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)]

#### merge_plan()

One entry per maximal set: what to merge, in what order, what it drops.

This is the deliverable — “merge these, in this order, and you lose these”.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

#### merged_through *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

The `stacks` edges whose child head really contains the parent’s head,
so merging the child brings the parent along. Only these let the oracle
merge a tip alone; any other parent is merged explicitly, or the row
would name a parent head that was never in the tree (#23).

#### *property* narrowed_evaluations *: [int](https://docs.python.org/3/builtins/functions.html#int)*

Evaluations this run that ran only a narrowed check (the failing tests).

Not part of [`evaluations`](_autosummary/mergeset.html.md#mergeset.Analysis.evaluations), which counts full validations.

#### narrowed_log *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[EvaluationLog](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)]* *= None*

The narrowed checks’ own log, when the search narrowed failures to the
failing tests (`analyze(narrow_to_failing=True)`, i2mint/mergeset#72).
Kept apart from `log`: a narrowed PASS is no answer to the full check.
With tiers, one log for all of them, each row pinned to its own check.

#### oracle_deltas *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [OracleDelta](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta)]*

the tests, test configuration and
fixtures it adds, edits or removes (ADR 0043). Empty when the analysis
was run with `oracle_classifier=None`.

* **Type:**
  What each change does to the oracle

#### oracle_guard_of(subset)

The one guard to show for `subset`: the deepest that failed, else the deepest.

`None` when that PASS row carries none, or nothing passed `subset` exactly.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`OracleGuard`](_autosummary/mergeset.base.html.md#mergeset.base.OracleGuard)]

#### oracle_guards_of(subset)

The oracle guard of each tier that passed exactly `subset`, deepest first.

Keyed by tier name (`""` when validation was not tiered); `None` where that
tier’s PASS row carries no guard. A guard speaks only for the tests its own tier
runs, so one that held at a deep tier does not answer for a cheaper one
(ADR 0045, i2mint/mergeset#145).

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`OracleGuard`](_autosummary/mergeset.base.html.md#mergeset.base.OracleGuard)]]

#### own_weights *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

Cost of the change on its own, before the cone is accounted for.

#### parts_of(subset)

What `subset` has in each of the components; itself when there are none.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### *property* pinned_changes *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Change](_autosummary/mergeset.base.html.md#mergeset.base.Change)]*

The changes with `head` replaced by the sha it resolved to.

A branch that moves mid-run must not have its new commits merged under
a row pinned to the old ones; merging the resolved shas rules that out.

#### pre_existing *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Why the base itself failed validation, when it did and the run was asked
to report that (`analyze(base_failure="report")`). `None` otherwise.
A failure here is *pre-existing*: it belongs to the base, no change is
blamed for it, and no culprit search ran (i2mint/mergeset#68).

#### probe_log *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[EvaluationLog](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)]* *= None*

their FAILs steer the search and are never the full
check’s answer, so they are kept apart from `log`.

* **Type:**
  The probes’ own log

#### probing *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[Probing](_autosummary/mergeset.probe.html.md#mergeset.probe.Probing)]* *= None*

What the fail-first probe did (`analyze(fail_first=...)`), when it was on.

#### resolver_answers *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)*

What the resolver did with each conflict this run, shared by every oracle so that
a conflict is paid for once (`git_oracle(answers=)`).

#### singleton_conflicts *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [List](https://docs.python.org/3/library/typing.html#typing.List)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]]*

Changes that will not even merge onto base alone -> conflicting files.

#### *property* suspected_flakes *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Failing sets that passed when run again, over every search (#76).

#### tier_logs *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [EvaluationLog](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)]*

Each tier’s log, cheapest first, when validation was tiered
([`mergeset.analyze_tiered()`](_autosummary/mergeset.html.md#mergeset.analyze_tiered)); `log` is then the first of them.
Empty otherwise. What reports read to show every tier’s work, not only
the screen’s (i2mint/mergeset#29).

#### uncounted_narrowed *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Narrowed runs that a deeper tier’s search did not count against its budget.

#### unguarded_tiers_of(subset)

The tiers whose PASS of `subset` should carry a guard to rely on, and does not.

Such a row was written without one (an older release, or a run with no
classifier), or its guard did not show that it ran the tests: never guarded is
not “guard held”. A guard with nothing to run is neither:
`note_oracle_rewrites()` says that one. `[""]` for the one log of an
untiered run, and when nothing passed `subset` exactly.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### unverified_sets *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Sets reported without ever having been evaluated as a whole. Empty is the
normal case. See [`merge_plan()`](_autosummary/mergeset.html.md#mergeset.Analysis.merge_plan)’s `verified` and ADR 0025.

#### weakenings_of(subset)

What the guards of every tier that passed `subset` found, once each.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Weakening`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Weakening)]

#### weights *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

Cost of dropping each change *including its descendant cone*.

### *class* mergeset.AnytimeAnswer(best, best_weight, best_tier, full_depth, bound, bound_set, gap, optimal, pending=(), spent=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The best answer so far, and how much better an answer could still be.

`bound` is a genuine upper bound, not a hope. Every conflict — found at
any tier, by any pre-oracle — refutes a real set, so the heaviest set that
no known conflict forbids is the heaviest set that *could* still pass. Its
weight is therefore an upper bound on the optimum, and `gap` is what is
still unknown.

`gap <= 0` together with full tier depth is a **certificate**: the
heaviest set nothing refutes has itself been validated, so nothing better
exists. That is a stopping rule rather than a budget running out.

#### best

Heaviest set validated so far, at `best_tier`.

* **Type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### best_weight

Its weight (the sum of its changes’ weights).

* **Type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### best_tier

Deepest tier that actually ran on `best`; `None` when
nothing has been validated yet.

* **Type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### full_depth

True iff every tier ran on `best`. When False, `best` is
a partial claim however good `gap` looks.

* **Type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### bound, bound_set

The upper bound and the set that realizes it.

#### gap

`bound - best_weight` — what might still be being missed.

* **Type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### optimal

`gap <= 0 and full_depth`; nothing better exists.

* **Type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### pending

`(set, estimated seconds to confirm)` for candidates not yet
taken to full depth. The answer to “what would closing the gap
cost”.

* **Type:**
  [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]

#### spent

Seconds spent, per tier.

* **Type:**
  [`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`float`](https://docs.python.org/3/builtins/functions.html#float)]

#### summary()

One line a progress display or a report can print.

```pycon
>>> AnytimeAnswer(frozenset({'a'}), 1.0, 'unit', False, 2.0,
...               frozenset({'a', 'b'}), 1.0, False).summary()
'best 1 change (weight 1.0, confirmed to tier `unit`); bound 2.0; gap 1.0'
>>> AnytimeAnswer(frozenset({'a', 'b'}), 2.0, 'e2e', True, 2.0,
...               frozenset({'a', 'b'}), 0.0, True).summary()
'best 2 changes (weight 2.0, all tiers); provably maximal'
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### *exception* mergeset.CapabilityError

Bases: [`MergesetError`](_autosummary/mergeset.base.html.md#mergeset.base.MergesetError)

A required external capability is missing; the message says how to fix it.

### *class* mergeset.Change(id, head, base, source='branch', weight=None, meta=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One candidate change: everything between `base` and `head`.

* **Parameters:**
  * **id** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Short stable identifier, used everywhere else (log, report, CLI).
  * **head** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Commit-ish holding the change (branch name, sha, PR head).
  * **base** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Commit-ish the change is measured against.
  * **source** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Which source produced it (`'branch'`, `'pr'`, `'commit'`).
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Cost of *dropping* this change. The solver drops the cheapest
    changes it can when it must drop something, so a high weight means
    “keep me”. `None` means “let the weighting policy decide”.
  * **meta** ([`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]) – Source-specific extras (PR number, author, CI status, draft flag…).

```pycon
>>> c = Change(id='fix-a', head='origin/fix-a', base='origin/main')
>>> c.id, c.source
('fix-a', 'branch')
```

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](_autosummary/mergeset.html.md#mergeset.Change.to_jdict).

* **Return type:**
  [`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)

#### to_jdict()

JSON-able view of the change.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

#### with_weight(weight)

A copy of this change carrying `weight`.

* **Return type:**
  [`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)

### mergeset.ChangeSet

alias of [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### *class* mergeset.Collision(other, kind, files, shared=(), note='', meta=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One other change this change will run into.

`files` is what to look at: the conflicted paths for a `conflict` (git’s
own list), the shared paths for an `overlap`. `shared` is every path both
change, whichever the kind. `note` says when a verdict is weaker than its
kind suggests. `meta` is the other change’s source metadata (a PR’s number,
url, author and head ref).

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *class* mergeset.CollisionReport(change, base, files, collisions=(), base_conflict=None, skipped=dict(), meta=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What [`collisions()`](_autosummary/mergeset.html.md#mergeset.collisions) found for one change.

`base_conflict` is `None` when the change merges onto its base by itself,
else the files it conflicts on (it needs an update before any pairwise
conflict can be told). `skipped` maps the other changes that were not
compared to the reason.

#### *property* conflicts *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Collision](_autosummary/mergeset.collide.html.md#mergeset.collide.Collision), ...]*

The certain ones.

#### *property* overlaps *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Collision](_autosummary/mergeset.collide.html.md#mergeset.collide.Collision), ...]*

The ones that may interact.

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *class* mergeset.CostModel(\*args, \*\*kwargs)

Bases: [`Protocol`](https://docs.python.org/3/library/typing.html#typing.Protocol)

What the scheduler needs to know about price.

Any object with these four methods is a cost model: a table of declared
constants, a model fitted to the log, or something that queries a CI
provider’s historical timings.

#### estimate(tier, subset)

Central estimate, in seconds. Used to *order* candidate work.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### is_measured(tier)

Whether this tier’s estimate rests on observation or on a guess.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### observe(tier, subset, seconds)

Record what an evaluation cost, so the next estimate is better.

`seconds` is a total, or a per-stage mapping that is summed.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

#### pessimistic(tier, subset)

Upper estimate, in seconds. Used to *admit* work against a budget.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### *class* mergeset.Evaluation(subset, verdict, stage=None, merge=None, validation=None, duration=0.0, at=None, note='', base_sha=None, heads=dict(), validator=None, resolver=None, oracle_guard=None, guessed=False, cached=False)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One row of the evaluation log — the single source of truth.

Everything else (conflict set, known-good/known-bad closure, merge plan,
reports) is *derived* from a sequence of these and is re-derivable.

A row is about the commits that were actually merged, not about the ids:
`base_sha` and `heads` (change id -> head sha) pin it to them, so a row
written before a branch was rewritten is never mistaken for an answer about
the rewritten branch (i2mint/mergeset#23). Rows written before pinning
existed carry neither and read back as *unpinned*; see
[`mergeset.log.EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog). `validator` pins it to what was run
on that tree, the same way (i2mint/mergeset#32): the same commits under a
different test command are a different question.

#### base_sha *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Full sha of the base the set was merged onto. `None` on unpinned rows.

#### cached *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

True when this came from the log rather than from a real run. Not
serialized: it is a fact about *this* lookup, not about the evaluation.

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](_autosummary/mergeset.html.md#mergeset.Evaluation.to_jdict).

* **Return type:**
  [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)

#### guessed *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

True on the failure of a set run only because the search might have asked for it
next (`at_once`). Nobody ran it again, so it speaks for this very set and not for
larger ones, and it is run again before a conflict is made of it.

#### heads *: [Mapping](https://docs.python.org/3/library/typing.html#typing.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

Full head sha of each change in `subset` when it was evaluated.

#### *property* merge_dependent *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff how conflicts were resolved decided this row’s outcome.

An assisted merge exists only because a resolver resolved it; a
textual conflict stands only because none did. A clean merge is the
same tree whatever the resolver, so its verdict answers any of them.

```pycon
>>> Evaluation(frozenset('a'), Verdict.PASS).merge_dependent
False
>>> Evaluation(frozenset('a'), Verdict.PASS,
...            merge=MergeOutcome(True, assisted=True)).merge_dependent
True
>>> Evaluation(frozenset('ab'), Verdict.FAIL,
...            merge=MergeOutcome(False, 'conflict')).merge_dependent
True
```

#### *property* ok *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff the set evaluated as good.

#### oracle_guard *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[OracleGuard](_autosummary/mergeset.base.html.md#mergeset.base.OracleGuard)]* *= None*

The base’s version of the tests this set’s changes rewrote, run on the
merged tree after it passed (ADR 0045). `None` when nothing was
rewritten, the set failed, or the row predates the guard.

#### *property* pinned *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff the row records which commits it was evaluated against.

#### resolver *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Fingerprint of how conflicts were resolved when the set was merged
(`NO_RESOLVER`, or [`mergeset.oracle.resolver_fingerprint_of()`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.resolver_fingerprint_of)).
`None` on rows written before i2mint/mergeset#34. It matters only on a
row whose outcome the resolver decided: see [`merge_dependent`](_autosummary/mergeset.html.md#mergeset.Evaluation.merge_dependent).

#### *property* suspects *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

The changes a failed merge names, which the search shrinks within first.

A textual merge failure stops at the change it choked on: `merge.order`
holds the changes merged up to it. The generic search (`culpa`) reads this
attribute from any outcome that has it.

#### to_jdict()

JSON-able view; `subset` becomes a sorted list.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

#### *property* unresolved_conflict *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff the row is a textual conflict that no resolver resolved.

#### validator *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Fingerprint of the validator that judged the tree (see
[`mergeset.validation.fingerprint_of()`](_autosummary/mergeset.validation.html.md#mergeset.validation.fingerprint_of)). `None` on rows written
before fingerprints, and on rows judged by a validator that has none.

### *exception* mergeset.EvaluationAborted(why, conflicts=(), best_so_far=None)

Bases: [`MergesetError`](_autosummary/mergeset.base.html.md#mergeset.base.MergesetError)

An evaluation could not be performed (`Verdict.ERROR`, ADR 0017).

Raised by searches that return a plain answer and so have no room to say
“unfinished” (`best_set_including`): returning `None` there would read
as a finding (“no set keeps X”) when the experiment never ran. `why` is
the evaluation’s note; `conflicts` are the (sound) conflicts established
before it.

#### best_so_far

A set that was validated before the abort (and keeps what was asked),
not proven the heaviest; `None` when there is none.

### *class* mergeset.EvaluationLog(store=None, `*`, pins=None, trust_unpinned=False, rewrites_oracle=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Append-only record of evaluations, plus the monotone closure over it.

* **Parameters:**
  * **store** ([`Any`](https://docs.python.org/3/library/typing.html#typing.Any)) – Persistence seam. A path (str/PathLike) is wrapped in
    [`JsonlLines`](_autosummary/mergeset.html.md#mergeset.JsonlLines); pass [`StoreLines`](_autosummary/mergeset.html.md#mergeset.StoreLines) to put the log in an
    artifact store (S3 and friends), or [`MemoryLines`](_autosummary/mergeset.html.md#mergeset.MemoryLines) for an
    ephemeral log. With no argument at all the log goes to the artifact
    store’s `evaluations/adhoc.jsonl` — never the working directory.
  * **pins** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Pins`](_autosummary/mergeset.log.html.md#mergeset.log.Pins)]) – The commits the questions are about (see `Pins` and
    [`pin()`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.pin)). Unpinned, every row counts, as before pinning existed;
    [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze) always pins.
  * **trust_unpinned** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Let rows that record no commits at all (written before
    i2mint/mergeset#23, or by an unpinned log), or no validator while
    the pins name one (written before i2mint/mergeset#32), count as
    matches once the log is pinned. Off by default, because such a row
    may be about a head that has since moved, or judged by a command
    that has since changed — which is the defect pinning exists to
    close. Turn it on only when you know neither has changed since those
    rows were written; it is the migration path for an old log. A row
    whose recorded commits or validator differ never counts.

```pycon
>>> log = EvaluationLog(MemoryLines())
>>> from mergeset.base import Evaluation, Verdict
>>> _ = log.record(Evaluation(frozenset({'a', 'b'}), Verdict.PASS))
>>> bool(log.known(frozenset({'a'})))          # subset of a passing set
True
>>> log.known(frozenset({'a'})).verdict.value
'pass'
>>> _ = log.record(Evaluation(frozenset({'c', 'd'}), Verdict.FAIL))
>>> log.known(frozenset({'a', 'c', 'd'})).verdict.value   # superset of a failing set
'fail'
>>> log.known(frozenset({'a', 'c'})).verdict is None
True
```

A subset that leaves out a change which edits or removes tests is judged
by the base’s version of them, so its PASS is not inferred:

```pycon
>>> log = EvaluationLog(MemoryLines(), rewrites_oracle={'c'})
>>> _ = log.record(Evaluation(frozenset({'b', 'c'}), Verdict.PASS))
>>> log.known(frozenset({'b'})).verdict is None, log.known(frozenset({'c'})).verdict.value
(True, 'pass')
```

#### caching(evaluate, `*`, infer_pass=True)

Wrap `evaluate` so known sets are answered from the log.

The returned callable is what the solver should be handed: it never
spends a real evaluation on a set the log can already decide.

`infer_pass=False` runs a set whose PASS would only be *inferred*
from a passing superset, and records it: for a caller that needs an
exact PASS behind every claim (a cheaper tier on the way to a deeper
one). Exact rows and inferred FAILs are still answered from the log.

```pycon
>>> log = EvaluationLog(MemoryLines())
>>> _ = log.record(Evaluation(frozenset('ab'), Verdict.PASS))
>>> runs = []
>>> def run(s):
...     runs.append(set_key(s))
...     return Evaluation(s, Verdict.PASS)
>>> log.caching(run)(frozenset('a')).cached, runs
(True, [])
>>> log.caching(run, infer_pass=False)(frozenset('a')).cached, runs
(False, [('a',)])
```

#### exact(subset)

The most recent evaluation of exactly this set, if any.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]

#### *property* failing *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Sets recorded as bad, smallest first (smallest are the most useful).

#### known(subset)

What we know about `subset` without evaluating it.

Exact hits win; otherwise the monotone closure decides, preferring the
cheapest witness (the largest passing superset, the smallest failing
subset). A passing superset is a witness only when every change it
holds beyond `subset` leaves the oracle alone: leaving out a change
that edits or removes tests brings back the base’s version of them,
which `good` was never judged by (ADR 0044). A failing subset is one only
when the search needed it: a set run on a guess may have failed by chance,
and nothing was built on it that would have shown so.

```pycon
>>> log = EvaluationLog(MemoryLines())
>>> _ = log.record(Evaluation(frozenset("a"), Verdict.FAIL, guessed=True))
>>> log.known(frozenset("a")).verdict.value, log.known(frozenset("ab")).verdict
('fail', None)
```

* **Return type:**
  [`Known`](_autosummary/mergeset.log.html.md#mergeset.log.Known)

#### maximal_passing_sets()

Recorded passing sets with no recorded passing proper superset.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### minimal_failing_sets()

Recorded failing sets with no recorded failing proper subset.

These are the *conflicts* the solver hits. They are minimal with respect
to what has been observed, which is not necessarily globally minimal —
the solver shrinks them further with QuickXplain as it goes. A set run on a
guess that failed inside one that passed is left out: a chance failure, which
nobody had a reason to run again.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### monotonicity_violations()

`(good, bad)` pairs where a *subset* of a good set was seen failing.

A non-empty result means the downward-closure assumption broke here:
a flaky test, a non-deterministic build, or a change that *fixes*
another. Reported, never silently smoothed over.

A pair whose difference holds a change that rewrote the tests the
smaller set failed is not one: the two sets were judged by different
tests. See [`oracle_rewrite_pairs()`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.oracle_rewrite_pairs). A rewrite of other tests
explains nothing, and the pair is still reported.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]

#### oracle_rewrite_pairs()

`(good, bad, rewriters)`: a subset failed, a superset passed, and
the superset adds changes that edit or remove tests.

Not a monotonicity violation: the superset was judged by the rewritten
tests, the subset by the base’s. Either the added change fixes the
subset, or its rewrite hides what the subset fails. The oracle guard
(ADR 0045) is what tells them apart.

```pycon
>>> log = EvaluationLog(MemoryLines(), rewrites_oracle={'c'})
>>> _ = log.record(Evaluation(frozenset('b'), Verdict.FAIL))
>>> _ = log.record(Evaluation(frozenset('bc'), Verdict.PASS))
>>> log.monotonicity_violations(), [set_key(r) for *_, r in log.oracle_rewrite_pairs()]
([], [('c',)])
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]

#### *property* other_resolver *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]*

The [`stale`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.stale) rows whose outcome another resolver decided.

An assisted PASS read by a run without the resolver, or a conflict
recorded without one read by a run with one (i2mint/mergeset#34).

#### *property* other_validator *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]*

The [`stale`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.stale) rows judged by a validator other than the pinned one.

Usually a tier or `--validate-command` whose command was edited.

#### *property* passing *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Sets recorded as good, largest first.

#### pin(`*`, base, heads, validator=None, resolver=None, rewrites_oracle=None)

Scope *this* log to `base`, these heads and `validator`; returns `self`.

`validator` is the fingerprint of what the questions will be asked of
([`mergeset.validation.fingerprint_of()`](_autosummary/mergeset.validation.html.md#mergeset.validation.fingerprint_of)); `None` matches rows on
commits alone. `resolver` is how their sets are merged
([`mergeset.oracle.resolver_fingerprint_of()`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.resolver_fingerprint_of)): rows whose outcome a
different resolver decided stop counting; `None` ignores it.
`rewrites_oracle`: the changes in play that edit or remove tests,
as ids or as `{id: rewritten paths}`
([`mergeset.oracle_delta.rewritten_paths()`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.rewritten_paths)); a fact about these
heads, so it is given with them. `None` keeps the current set.

[`pinned()`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.pinned) is the same without changing this object.

From here on, reading ([`known()`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.known), [`exact()`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.exact), the closure,
iteration, `len`) sees only rows evaluated against these commits, and
[`record()`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.record) stamps new rows with them. Nothing is removed: the other
rows stay in the store and in [`rows`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.rows), and are reported by
[`stale`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.stale) and [`unpinned`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.unpinned).

```pycon
>>> from mergeset.base import Evaluation, Verdict
>>> log = EvaluationLog(MemoryLines()).pin(base='B', heads={'a': 'A1'})
>>> _ = log.record(Evaluation(frozenset('a'), Verdict.PASS))
>>> log.known(frozenset('a')).verdict.value
'pass'
>>> _ = log.pin(base='B', heads={'a': 'A2'})   # branch a was rewritten
>>> log.known(frozenset('a')).verdict is None, len(log.rows), len(log.stale)
(True, 1, 1)
```

* **Return type:**
  [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)

#### pinned(`*`, base, heads, validator=None, resolver=None, trust_unpinned=None, rewrites_oracle=None)

A view of this log scoped to `base`, these heads and `validator`.

Same store, same rows; this log itself is left as it was, so a caller
that hands one log to two analyses keeps its own view of it.

```pycon
>>> from mergeset.base import Evaluation, Verdict
>>> log = EvaluationLog(MemoryLines())
>>> view = log.pinned(base='B', heads={'a': 'A1'})
>>> _ = view.record(Evaluation(frozenset('a'), Verdict.PASS))
>>> log.pins is None, len(log), len(view)
(True, 1, 1)
>>> len(log.pinned(base='B', heads={'a': 'A2'}))
0
```

* **Return type:**
  [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)

#### record(evaluation)

Append `evaluation` and return it.

`at` is stamped if absent, and so are the pinned commits: a row that
does not say what it was run against cannot be told apart from one
about a branch that has since been rewritten.

* **Return type:**
  [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)

#### *property* rows *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]*

Every row in the log, matching the pins or not, in log order.

#### *property* stale *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]*

Rows evaluated against other commits, or by another validator.

Not wrong — about a different question — so kept, and not matched.

#### *property* trust_unpinned *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

Whether rows recording no commits count once the log is pinned.

#### *property* unpinned *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]*

Rows recording too little to match that a pinned log is not counting.

No commits (written before #23), or no validator while the pins name
one (written before #32). All of them by default; with
`trust_unpinned`, only those holding a change that is not in play.
Empty when the log is unpinned.

#### unreadable *: [int](https://docs.python.org/3/builtins/functions.html#int)*

How many lines were skipped because they hold no evaluation.

#### violations_by_weight()

[`monotonicity_violations()`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.monotonicity_violations), each pair once, in two groups: those that
put the results in doubt, and those whose smaller set failed only when it ran on
a guess. No larger set was judged by such a failure ([`known()`](_autosummary/mergeset.html.md#mergeset.EvaluationLog.known)), so it says
no more than that the check may be flaky.

```pycon
>>> log = EvaluationLog(MemoryLines())
>>> for failed, guessed in ("a", True), ("b", False):
...     _ = log.record(Evaluation(frozenset(failed), Verdict.FAIL, guessed=guessed))
>>> _ = log.record(Evaluation(frozenset("ab"), Verdict.PASS))
>>> [[set_key(bad) for _, bad in pairs] for pairs in log.violations_by_weight()]
[[('b',)], [('a',)]]
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]], [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]]

### *class* mergeset.JsonlLines(path)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Append-only sequence of JSON objects backed by one file.

The default persistence seam of [`EvaluationLog`](_autosummary/mergeset.html.md#mergeset.EvaluationLog). Any object with
`append(jdict)` and `__iter__() -> Iterable[jdict]` can replace it (an
in-memory list, a `dol` store, a database table).

```pycon
>>> import tempfile, os
>>> path = os.path.join(tempfile.mkdtemp(), 'x.jsonl')
>>> lines = JsonlLines(path)
>>> lines.append({'a': 1}); lines.append({'a': 2})
>>> [d['a'] for d in lines]
[1, 2]
```

A line that holds no JSON object is left out, and is in the list `unreadable`
until the next reading. A backend built on this one hands that list on, or the log
cannot say what was skipped; one that skips nothing needs no such attribute.

#### append(jdict)

Append one record, flushing immediately (crash-safe enough).

On a line of its own: a file that ends inside a line, as a killed run or a full
disk leaves it, gets a new line first, so that the cut row takes no other with it.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### *class* mergeset.MeasuredCost(declared=dict(), per_change=dict(), unmeasured_seconds=60.0)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A per-tier cost model fitted to observations, backed by declarations.

* **Parameters:**
  * **declared** ([`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`float`](https://docs.python.org/3/builtins/functions.html#float)]) – `tier -> seconds`, used until that tier has been observed.
    This is how a tier nobody has ever run gets a sane price: the person
    adding it usually knows roughly what it costs.
  * **per_change** ([`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`float`](https://docs.python.org/3/builtins/functions.html#float)]) – `change id -> extra seconds` this change adds to any
    evaluation containing it. The per-change half of the model, for the
    case where one candidate is known to be much heavier than the rest.
    Default: nothing, and the fitted slope carries the average
    per-change cost instead.
  * **unmeasured_seconds** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Price of a tier with neither observations nor a
    declaration. See `UNMEASURED_TIER_SECONDS`.

```pycon
>>> cost = MeasuredCost(declared={'e2e': 300.0})
>>> cost.estimate('e2e', frozenset({'a'}))
300.0
>>> cost.is_measured('e2e')
False
>>> cost.observe('unit', frozenset({'a'}), 10.0)
>>> cost.observe('unit', frozenset({'a', 'b', 'c'}), 20.0)
>>> cost.observe('unit', frozenset({'a', 'b', 'c', 'd', 'e'}), 30.0)
>>> cost.estimate('unit', frozenset({'a', 'b', 'c', 'd'}))
25.0
>>> cost.is_measured('unit')
True
```

An unknown tier is priced, not free — otherwise a cost-ordered scheduler
would run it first, precisely because nobody has ever timed it:

```pycon
>>> cost.estimate('nobody-timed-this', frozenset({'a'}))
60.0
```

The base check is read from its own regime rather than extrapolated:

```pycon
>>> cold = MeasuredCost()
>>> cold.observe('unit', frozenset(), 51.2)                  # base, cold
>>> for n in range(1, 10):
...     cold.observe('unit', frozenset(range(n)), 30.0 + n / 10)
>>> round(cold.estimate('unit', frozenset()), 1)             # its own regime
51.2
>>> round(cold.estimate('unit', frozenset(range(9))), 1)     # the body's
30.9
```

#### central(tier, size)

Seconds for a set of `size` at `tier`, before per-change extras.

The one place the model lives, so [`estimate()`](_autosummary/mergeset.html.md#mergeset.MeasuredCost.estimate) and
[`pessimistic()`](_autosummary/mergeset.html.md#mergeset.MeasuredCost.pessimistic) cannot drift apart.

Never below the fastest run ever observed for the tier. An evaluation
that has never taken less than 27 s will not take 0 s, and a floor of
zero is not merely inaccurate: it makes a budget check divide by nothing
and conclude the tier is unlimited.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### estimate(tier, subset)

Central estimate of what evaluating `subset` at `tier` will cost.

```pycon
>>> cost = MeasuredCost(declared={'unit': 10.0}, per_change={'x': -50.0})
>>> cost.estimate('unit', frozenset({'x'}))
0.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### forget(tier)

Drop this tier’s observations, so a caller can re-ingest a log.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

#### is_measured(tier)

True iff this tier’s estimate comes from observations.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### observe(tier, subset, seconds)

Record one real timing, as a total or a per-stage breakdown.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

#### pessimistic(tier, subset)

Upper estimate: the central one plus the worst residual ever seen.

With no observations there is no residual to add and this is the central
estimate — the honest position, not an optimistic one: the declared or
unmeasured number is already the only thing known.

Note what this is *not* doing. The cold base check is priced by its own
regime (see [`central()`](_autosummary/mergeset.html.md#mergeset.MeasuredCost.central)), so it contributes no residual here. What
this carries is the spread *within* a regime, which is the variance no
candidate set predicts. The expensive regime is reserved explicitly by
the scheduler instead of being smuggled in as a hedge.

```pycon
>>> cost = MeasuredCost()
>>> cost.observe('unit', frozenset({'a'}), 45.0)
>>> cost.observe('unit', frozenset({'a'}), 80.0)   # the lockfile moved
>>> round(cost.estimate('unit', frozenset({'a'})), 1)
62.5
>>> round(cost.pessimistic('unit', frozenset({'a'})), 1)
80.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### runs(tier)

How many timings this tier’s estimate rests on.

* **Return type:**
  [`int`](https://docs.python.org/3/builtins/functions.html#int)

#### summary()

Per-tier view of the model, for a report to print.

Says what the number is *and where it came from*, because an estimate
with no provenance is indistinguishable from a magic constant. This is
the published view of the evidence; the observation list itself is
private, so its shape can change without breaking callers.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

### *class* mergeset.MemoryLines(iterable=(), `/`)

Bases: [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)

In-memory stand-in for [`JsonlLines`](_autosummary/mergeset.html.md#mergeset.JsonlLines) (tests, dry runs).

#### append(jdict)

Append object to the end of the list.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### *class* mergeset.MergeOutcome(ok, reason='conflict', conflicting_files=(), assisted=False, assist_diff=None, order=(), detail='', resolved_commit=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Result of merging a change set onto its base.

`reason` is load-bearing. “These changes conflict with each other” and “we
could not run the experiment” are completely different facts, and conflating
them is how a run reports *0 of 15 mergeable, complete* with total
confidence when the real problem was a bad worktree path. Only
`reason == 'conflict'` may ever enter the conflict set; an `'error'`
aborts, because a set that was never tested has told us nothing.

#### reason *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)* *= 'conflict'*

`'conflict'` (a real textual conflict) or `'error'` (the merge could
not be attempted: bad path, missing ref, unusable worktree).

#### resolved_commit *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

base plus every head,
conflicts resolved. A deeper tier checks this commit out instead of
asking the resolver again (i2mint/mergeset#30). Not in [`to_jdict()`](_autosummary/mergeset.html.md#mergeset.MergeOutcome.to_jdict):
[`Evaluation.to_jdict()`](_autosummary/mergeset.html.md#mergeset.Evaluation.to_jdict) stores it beside `merge`, because releases
before #30 build `MergeOutcome(**merge)` and would refuse the log.

* **Type:**
  The merge commit an assisted resolution produced

#### to_jdict()

JSON-able view (without [`resolved_commit`](_autosummary/mergeset.html.md#mergeset.MergeOutcome.resolved_commit); see there).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *exception* mergeset.MergesetError

Bases: [`Exception`](https://docs.python.org/3/builtins/exceptions.html#Exception)

Base class for errors this package raises deliberately.

### *class* mergeset.StageRun(name, duration=0.0, returncode=None, skipped=False, failing_files=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What one stage of a staged validation did, and what it cost.

A stage skipped because its fingerprint matched (an install whose lockfile
did not change) is recorded too, with `skipped=True` and no time: that
skip is often the largest term in what an evaluation costs, and a log that
cannot show it cannot confirm it (i2mint/mergeset#17).

```pycon
>>> StageRun.from_jdict(StageRun('setup', 33.0, 0).to_jdict())
StageRun(name='setup', duration=33.0, returncode=0, skipped=False)
```

#### failing_files *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]* *= ()*

The files *this* stage’s failure named, for narrowing it (#81).

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](_autosummary/mergeset.html.md#mergeset.StageRun.to_jdict).

* **Return type:**
  [`StageRun`](_autosummary/mergeset.base.html.md#mergeset.base.StageRun)

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *class* mergeset.StoreLines(store, key)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Lines backed by one key of a `MutableMapping` — the non-file backend.

[`JsonlLines`](_autosummary/mergeset.html.md#mergeset.JsonlLines) is the right thing over a filesystem: `open(..., 'a')`
is a true append. An object store has no append, so this reads, concatenates
and writes back. That is honest about the cost rather than pretending, and it
is what lets the evaluation log — the source of truth — reach S3 through the
same seam as everything else.

A missing key reads as empty rather than raising, so a first run works.

```pycon
>>> backing = {}
>>> lines = StoreLines(backing, 'run.jsonl')
>>> list(lines)
[]
>>> lines.append({'a': 1}); lines.append({'a': 2})
>>> [d['a'] for d in lines]
[1, 2]
>>> backing['run.jsonl']
'{"a": 1}\n{"a": 2}\n'
```

#### append(jdict)

Append one record by rewriting the value (no append primitive here).

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### *class* mergeset.Tier(name, validate, cost=None, available=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One rung of validation, from cheapest to dearest.

* **Parameters:**
  * **name** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – What this tier is (`unit`, `integration`, `e2e`). It names
    the tier’s own evaluation log and appears in every claim the report
    makes, because “passed the unit tier” and “passed everything” are
    different facts.
  * **validate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]) – `worktree -> ValidationOutcome` — the same contract as every
    validator in [`mergeset.validation`](_autosummary/mergeset.validation.html.md#module-mergeset.validation), so
    [`staged_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.staged_validation) and friends drop
    straight in. A tier is *one* validator; the stages *within* it are
    that validator’s own business.
  * **cost** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Declared seconds per run, used until the tier has been timed.
    Worth setting for a tier nobody has run yet: it is what stops a
    cost-ordered scheduler treating an unmeasured tier as cheap.
  * **available** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[], [`bool`](https://docs.python.org/3/builtins/functions.html#bool)]]) – `() -> bool` — is the infrastructure this tier needs up?
    The honest reason a tier gets skipped is usually not budget but
    absence: no daemon, no display, no credentials. `None` means
    always available, which is the truth for a unit-test tier.

```pycon
>>> from mergeset.validation import merge_only_validation
>>> tier = Tier('merge', merge_only_validation(), cost=0.5)
>>> tier.name, tier.is_available()
('merge', True)
>>> Tier('e2e', merge_only_validation(), available=lambda: False).is_available()
False
```

#### is_available()

Whether this tier can run right now.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### *class* mergeset.TieredAnalysis(tiers, analysis, logs, cost_model, depth_reached=None, skipped=dict(), spent=dict(), runs=dict(), answer=None, must_include=frozenset({}), best_including=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Result of a tiered run.

`analysis` is an ordinary [`Analysis`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis) whose
`maximal_sets`, `unverified_sets` and `notes` have been updated to the
depth validation actually reached — so every existing report renders it
unchanged and says the right thing about tiers.

#### best_including *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]* *= None*

Heaviest validated set containing every change in `must_include`.
`None` when they cannot all be kept together. A second, differently
constrained answer – never a replacement for the first.

#### cost_lines()

One line per tier: what its log records, and how the tier is priced.

Runs and seconds are read from the tier’s log, so they include earlier
invocations against the same commits, and the line says so. The price
says where it came from – `measured` from the log, `declared` by
the caller, or neither, in which case the model’s default is shown –
because an estimate with no provenance reads as a fact.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### credited_tier(subset, `*`, entered=None)

[`verified_tier()`](_autosummary/mergeset.html.md#mergeset.TieredAnalysis.verified_tier), crediting a tier deeper than `entered` (one this
run did not enter, so its rows come from an earlier run) only when its exact
PASS records the commits and a known validator, and the tier was not skipped
for failing on the base alone (#36). A row that pins less (a Python callable’s
`unknown` validator, a row adopted by `trust_unpinned`) is no evidence that
a run here would pass.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### depth_reached *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

How deep validation actually got, as a tier name.

#### *property* maximal_sets *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

maximal sets at the depth reached.

* **Type:**
  The answer

#### must_include *: [frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)* *= frozenset({})*

Changes the caller required in the answer, if any.

#### runs *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [int](https://docs.python.org/3/builtins/functions.html#int)]*

Evaluations actually performed, per tier.

#### skipped *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

`tier -> why it did not run`. Empty is the normal case.

#### spent *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

Seconds spent per tier, measured from that tier’s log.

#### verified_tier(subset)

The deepest tier that recorded an exact PASS for `subset`.

Inference across the monotone closure deliberately does not count. A
passing *superset* is what makes a subset good by inference, and if such
a superset existed it would be the answer instead — so for the purpose
of “was this claim actually run”, only an exact recorded PASS counts.
D25’s rule, applied per tier.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### *class* mergeset.ValidationOutcome(ok, failing_tests=(), failing_files=(), duration=0.0, stdout_tail='', returncode=None, stages=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Result of validating a merged tree.

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](_autosummary/mergeset.html.md#mergeset.ValidationOutcome.to_jdict); rows without `stages` read as none.

Keys it does not know are ignored, so a log written by a later version
still loads here instead of failing on its first new field.

* **Return type:**
  [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)

#### *property* stage_seconds *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

`{stage name: seconds}` for the stages that ran (skips excluded).

The shape `mergeset.cost.Seconds` accepts as a breakdown. Two
stages sharing a name are summed, never overwritten.

```pycon
>>> ValidationOutcome(True, stages=[StageRun('setup', skipped=True),
...                                 StageRun('test', 6.0, 0)]).stage_seconds
{'test': 6.0}
```

#### stages *: [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[StageRun](_autosummary/mergeset.base.html.md#mergeset.base.StageRun)]* *= ()*

Per-stage breakdown, in run order, for a staged validator; empty for a
single-command one and on rows written before stages were recorded.

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *class* mergeset.ValidationStage(name, command, fingerprint=None, timeout=None, required=True, narrow=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One step of a staged validation.

* **Parameters:**
  * **name** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – What this step is (`setup`, `build`, `test`, `lint`…).
    It ends up in the log and in the report, which is the whole point:
    “failed to build” and “tests failed” are different facts and a
    single pass/fail bit throws away the one you need.
  * **command** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Shell command, run in the merged worktree.
  * **fingerprint** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – Optional `worktree -> str`. When given, the stage is
    skipped if it already ran in this worktree with the same value —
    this is how an expensive dependency install is amortized across
    evaluations instead of being paid every time (keyed on, say, the
    hash of the lockfile).
  * **timeout** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Seconds before the stage is declared failed.
  * **required** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – A failing required stage fails the whole validation and stops
    the sequence (the default). A non-required stage’s failure is
    recorded in `failing_tests` and the set still counts as good —
    for an advisory pass, such as a lint the project runs as a separate
    CI job rather than a gate.
  * **narrow** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – A command template that reruns only what failed in this
    stage, with `{tests}` and/or `{files}`, e.g.
    `'pnpm vitest run {files}'` (i2mint/mergeset#72). Without it a
    narrowed check still stops after this stage when it is the one that
    failed, but reruns it whole.

### *class* mergeset.Verdict(\*values)

Bases: [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Enum`](https://docs.python.org/3/library/enum.html#enum.Enum)

Outcome of evaluating a set.

### mergeset.act_validation(`*`, job=None, timeout=None, env=None, inputs=())

A validator that runs the repository’s GitHub Actions locally with `act`.

`inputs`: files outside the repository that change verdicts (an
`.actrc`, a secrets file); see [`inputs_digest()`](_autosummary/mergeset.html.md#mergeset.inputs_digest).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.analyze(repo, changes, \*, base=None, validate=None, resolver=None, log=None, log_path=None, trust_unpinned=None, artifacts=None, weight=None, pairwise_preoracle=None, decompose=True, batch_size=None, failure_rate=None, component_local=None, use_ci_status=True, trust_green_ci=False, check_base=True, base_failure='raise', narrow_to_failing=False, narrowed_log=None, shrink=<function quickxplain>, split_failures=None, risk=None, risk_threshold=0.3, fail_first=None, history=None, confirm_conflicts=True, max_evaluations=None, max_seconds=None, max_sets=None, at_once=1, worktree_root=None, reuse_worktree=None, oracle_classifier=<function default_oracle_classifier>, on_event=None)

Find the maximal sets of `changes` that merge and validate on `base`.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Path to the git repository.
  * **changes** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]) – Candidate changes (see [`mergeset.sources`](_autosummary/mergeset.sources.html.md#module-mergeset.sources)).
  * **base** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – What to merge onto. Default: the merge base of every change’s own
    base, which is the only choice that is fair to all of them.
  * **validate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]]) – `worktree -> ValidationOutcome`; default is a fail-fast
    pytest run. Pass `merge_only_validation()` for a free first pass.
  * **resolver** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – Optional AI-assisted conflict resolver (results are flagged).
  * **artifacts** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)]]) – The artifact stores, as a `{kind: MutableMapping}` mall (see
    [`mergeset.storage.artifact_mall()`](_autosummary/mergeset.storage.html.md#mergeset.storage.artifact_mall)). This is the storage seam:
    pass a mall over S3 and the evaluation log goes to S3 with no other
    change. Default: local files under `~/.local/share/mergeset/`.
  * **log_path** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The evaluation log — the single source of truth. Defaults
    to `<artifact root>/evaluations/<repo-slug>.jsonl` (see
    [`mergeset.storage`](_autosummary/mergeset.storage.html.md#module-mergeset.storage)), *outside* the analysed repository. Reusing
    an existing one makes a re-run nearly free. Only rows evaluated
    against the same base and heads, by the same validator, are reused
    (see ADR 0028 and [`mergeset.validation.fingerprint_of()`](_autosummary/mergeset.validation.html.md#mergeset.validation.fingerprint_of)).
  * **trust_unpinned** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]) – Reuse log rows written before rows recorded their
    commits or their validator (an old log). Default: the log’s own
    setting, which is off. Only when neither the heads nor the
    validator have changed since those rows were written.
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `Change -> cost of dropping it`; default is size-based.
  * **pairwise_preoracle** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]) – Use `git merge-tree` to find textual conflicts for
    free before spending any evaluation, and exclude them. `None` (the
    default) means on, unless a `resolver` is given: those conflicts
    are what it is for, so each is offered to it once, up front, and
    only the ones it declines are excluded (ADRs 0034, 0042). Pass
    `True` to exclude them all even then, `False` to skip the
    pre-oracle.
  * **decompose** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Use file-overlap components to find conflicts cheaply. The
    components are always searched first, because a conflict found
    inside a small component is a conflict found for a fraction of the
    price; whether their answers are then *trusted* to combine is
    `component_local`.
  * **component_local** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]) – Assert that the validator cannot see across
    components — i.e. that two changes touching disjoint files can never
    fail together. True for a merge-only or per-file validator; **false
    for any whole-repo test run**, which can fail on generated
    artifacts, barrel exports, snapshots, type checks or project-wide
    lint that no changed-file overlap predicts. When false (the
    default), the combined result is verified by a global search seeded
    with every conflict the components found. `None` (the default)
    asks the validator: one may set `validate.component_local = True`
    to declare it, as [`merge_only_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.merge_only_validation)
    does.
  * **check_base** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Evaluate the base commit on its own before anything else, so
    a broken base or a misconfigured validator is a refusal rather than
    15 confident failures.
  * **base_failure** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – What to do when the base fails its own check: `"raise"`
    (default) refuses with an error; `"report"` returns an analysis
    with [`Analysis.pre_existing`](_autosummary/mergeset.html.md#mergeset.Analysis.pre_existing) set, blames no change, runs no
    culprit search, and leaves the base row in the evaluation log
    (i2mint/mergeset#68).
  * **confirm_conflicts** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Run each minimal conflict once more, for real
    (never from the log), before recording it (i2mint/mergeset#76).
    Under monotone validation only a FAIL can be a flake, and only a
    failure that decides something (the conflict that drops a change)
    matters, so this costs one run per conflict where retrying every
    failure ([`flake_tolerant()`](_autosummary/mergeset.validation.html.md#mergeset.validation.flake_tolerant), kept for
    whole-run paranoia) runs every genuine failure twice. A conflict
    that does not reproduce is not recorded: it is listed in
    [`Analysis.suspected_flakes`](_autosummary/mergeset.html.md#mergeset.Analysis.suspected_flakes), noted, and its failing set is
    searched again. `False` records a conflict on its first failure.
  * **narrow_to_failing** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Once a set fails, shrink it to a conflict with
    only the check that reproduces that failure (the failing tests;
    the stages up to the failing one), when the validator can narrow
    itself ([`narrowed_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.narrowed_validation)). Each
    narrowed check is first run on the base (a test that fails alone
    is no culprit test); the conflict it finds is confirmed with the
    full validator before it is recorded, and the recommended sets are
    always full validations. Narrowed verdicts go to their own log
    ([`Analysis.narrowed_log`](_autosummary/mergeset.html.md#mergeset.Analysis.narrowed_log)). A narrowed run that fails with
    *other* tests is a failure, never a pass, and is noted
    (i2mint/mergeset#72).
  * **narrowed_log** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)]) – Where narrowed verdicts are kept. Default: beside the
    evaluation log, or in memory when `log` is given.
  * **batch_size** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`int`](https://docs.python.org/3/builtins/functions.html#int), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Search at most this many changes together, then validate
    the batches’ answers as a whole (i2mint/mergeset#73). `None`
    (default) does not split. `'auto'` takes about
    `1/sqrt(failure_rate)`, one at a time past the break-even, and leaves a
    component whole below 5% or while at most one of its changes is expected to
    fail ([`mergeset.batching.batch_size_for()`](_autosummary/mergeset.batching.html.md#mergeset.batching.batch_size_for)). Components are searched apart
    either way, unless `decompose=False`. A stack is never cut.
  * **failure_rate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – How often one change breaks the integration, for
    `batch_size='auto'`. Default: what the log has measured
    for this validator ([`mergeset.stats.log_statistics()`](_autosummary/mergeset.stats.html.md#mergeset.stats.log_statistics)); under
    `mergeset.batching.MIN_CHANGES_MEASURED` changes, no split.
    When split, `max_evaluations` and `max_seconds` are shared by
    the batches and the final check.
  * **shrink** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]) – `(evaluate, candidates) -> a minimal conflict`: how a
    failing set is narrowed, or the name of one in
    `mergeset.solve.SHRINKS`. Default
    [`quickxplain()`](_autosummary/mergeset.solve.html.md#mergeset.solve.quickxplain); `'halve'`
    ([`halve_first()`](_autosummary/mergeset.solve.html.md#mergeset.solve.halve_first)) bisects the failing set as a
    merge queue does, and leaves QuickXplain only the failures that need
    both halves (i2mint/mergeset#74). With a `risk`, any shrink splits
    the riskiest changes into the first half
    ([`ordered()`](_autosummary/mergeset.solve.html.md#mergeset.solve.ordered)). With tiers, it is the screen’s.
  * **split_failures** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), `Split`]]) – Once two changes were found failing on their own, look for the
    others all at once, by group testing the next failing set
    ([`split_culprits()`](_autosummary/mergeset.solve.html.md#mergeset.solve.split_culprits)), instead of one conflict at a
    time (i2mint/mergeset#127). About 20% fewer runs when 30 changes are
    searched together and a fifth are broken; no gain when they are searched
    in small groups (`decompose`, `batch_size`) or few are broken. What it
    saves is failing runs, so the default (`None`) is on, but off when
    `fail_first` makes those cheap. Not split: a failure with a clue to
    follow (`narrow_to_failing`, or, except in a deeper tier, output that
    names suspects), and a set with a change that rewrites tests. Splitting
    runs more changes without the others, so one that passes only beside a
    change it needs is reported as failing alone more often than one at a
    time: stack such changes, or give `False`. A callable replaces
    `split_culprits` and is called like it (with `risk=` too, when there
    is a `risk`). With tiers, it is every tier’s. With `at_once`, on is
    [`two_round_split()`](_autosummary/mergeset.solve.html.md#mergeset.solve.two_round_split): each of its two rounds runs as
    batches of `at_once` sets, for fewer waits and more runs (so under
    `max_evaluations` it may resolve less); give `split_culprits` to
    split one set at a time.
  * **risk** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `change -> probability that it breaks the integration` (not
    `weight`, which is the cost of dropping it). Changes at or above
    `risk_threshold` are run alone before the search, riskiest first,
    so a bad one is excluded at the price of one run instead of a
    culprit search (i2mint/mergeset#75). Pays when risks differ a lot.
    One that fails alone is excluded, even if it would pass beside a
    change it needs: leave such changes out of `risk`, or stack them.
    `'history'`: the failure prior the log’s history gives each
    change ([`mergeset.history.FailureHistory.change_risk()`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory.change_risk)).
    Default: no change is singled out.
  * **fail_first** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`FailFirst`](_autosummary/mergeset.history.html.md#mergeset.history.FailFirst)]) – Before each set’s full validation, run the tests and files
    the failure history predicts for it, through the validator’s
    `rerun` ([`mergeset.probe`](_autosummary/mergeset.probe.html.md#module-mergeset.probe)): a set that fails them fails in
    the time of those tests, not of the whole validation; a set that
    passes them is validated in full. `True` for the defaults, or a
    [`FailFirst`](_autosummary/mergeset.history.html.md#mergeset.history.FailFirst) to tune them. Needs a
    validator that can rerun some of its checks (pytest, a command with
    a `narrow` template, a staged validator with a `narrow` stage);
    otherwise a note says so and nothing changes. A probe only steers
    the search: its FAILs are kept in their own log (never the full
    check’s), and every conflict is confirmed by the full check, or
    named in a `NOT CONFIRMED` note when the budget ran out first. A set
    caught by a probe counts as one evaluation against
    `max_evaluations` (probe runs are reported apart, in
    [`Analysis.probing`](_autosummary/mergeset.html.md#mergeset.Analysis.probing)); `max_seconds` sees every run. Off,
    with a note, when a `resolver` is in use.
  * **history** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`FailureHistory`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory)]) – The [`FailureHistory`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory) that
    `fail_first` and `risk='history'` read. Default: every row of
    the log, whatever base, heads or validator it was about.
  * **use_ci_status** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Treat a change whose own CI is red as a size-1 conflict.
  * **trust_green_ci** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`Collection`](https://docs.python.org/3/library/typing.html#typing.Collection)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – Also take a change’s green CI as a PASS of that change
    alone, so the search never pays to run it
    (i2mint/mergeset#78). Off by default: turn it on only when the
    forge’s CI checks everything `validate` checks. Pass the names of
    the checks that must have succeeded, so that a green run of some
    other check (a labeler, a preview) is not taken for the tests.
    Even then the verdict is taken only when it is about the very tree
    this run would build (see `green_ci_changes()`), is never
    written to the log, yields to any row the log holds, and a set
    recommended on it alone is run once for real.
  * **max_evaluations** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets; partial results are
    always returned. Narrowed runs count against them.
  * **max_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Budgets; partial results are
    always returned. Narrowed runs count against them.
  * **max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets; partial results are
    always returned. Narrowed runs count against them.
  * **at_once** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many sets may be validated at the same time, each in a
    worktree of its own. While a failure is shrunk to a conflict, the sets
    that may be needed next are run together: fewer waits, more runs, the
    same conflict (a budget may end on runs that were not needed). It helps
    most with `decompose=False`. The search for the other changes that fail
    on their own (`split_failures`) runs its rounds together too;
    everything else still runs one at a time. Default 1, since only you know
    that two runs of `validate` do not disturb each other (a port, a
    database, the machine’s memory). `validate` and `on_event` are then
    called from several threads, and an interrupt waits for a `validate` that starts its
    programs other than through [`mergeset.validation.run_tree()`](_autosummary/mergeset.validation.html.md#mergeset.validation.run_tree). One at a
    time in any case, with a note, with `reuse_worktree`, a `resolver` or
    `fail_first`.
  * **reuse_worktree** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Reuse one worktree for every evaluation instead of a
    fresh one, so an expensive setup step (`npm install`, a build
    cache) is paid once rather than per evaluation. Pair it with
    [`mergeset.validation.staged_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.staged_validation).
  * **oracle_classifier** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – `path -> 'test' | 'config' | 'fixture' | None`:
    which files are the oracle. Each change’s diff is classified into
    the tests it adds, edits and removes ([`Analysis.oracle_deltas`](_autosummary/mergeset.html.md#mergeset.Analysis.oracle_deltas)),
    and that delta is used three ways: no PASS is inferred for a
    subset that leaves out a change which edits or removes tests; a
    passing set holding such a change is also run with the base’s
    version of them (`Evaluation.oracle_guard`); a conflict whose
    failing test one change brought is reported with its direction
    ([`Analysis.directions`](_autosummary/mergeset.html.md#mergeset.Analysis.directions)). See ADRs 0043-0046. Default: the
    common runners’ discovery rules
    ([`mergeset.oracle_delta.default_oracle_classifier()`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.default_oracle_classifier)). `None`
    turns all of it off: one oracle for every set, as before.
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event, payload)` progress callback.
* **Return type:**
  [`Analysis`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis)
* **Returns:**
  An [`Analysis`](_autosummary/mergeset.html.md#mergeset.Analysis).

### mergeset.analyze_tiered(repo, changes, `*`, tiers, cost_model=None, confirm_budget_seconds=None, confirm_max_runs=None, confirm_max_sets=None, must_include=(), on_event=None, \*\*analyze_kwargs)

Screen with the cheap tier, confirm the frontier with the expensive ones.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – As [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze).
  * **changes** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]) – As [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze).
  * **tiers** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Tier`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.Tier)]) – Ordered cheapest-first. The first is the **screen** and pays for
    the whole search interior; each later one confirms what its
    predecessor left standing. One tier reproduces today’s behaviour
    exactly.
  * **cost_model** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`CostModel`](_autosummary/mergeset.cost.html.md#mergeset.cost.CostModel)]) – The price list — a seam. Default:
    [`MeasuredCost`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost) seeded from each tier’s
    declared `cost`, then fitted to the durations the tier’s own
    evaluation log records. Measurements from one run price the next.
  * **confirm_budget_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Wall-clock a deep tier may spend. Admission uses
    the model’s *pessimistic* estimate, because overrunning a budget is
    worse than deferring one evaluation.
  * **confirm_max_runs** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Cap on evaluations per deep tier, narrowed ones
    (`narrow_to_failing`) included. Checked between candidates, so
    shrinking a failure can pass it by some runs. Takes
    precedence over the budget when both are given.
  * **confirm_max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Stop a deep tier after this many confirmed maximal
    sets. `1` is “just tell me the single best plan, cheaply”.
  * **must_include** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Changes that must be in the answer. Answers a *different*
    question alongside the main one — “the best plan that keeps this” —
    and the two can be far apart when the required change conflicts with
    members of the unconstrained best plan. Reported as
    `TieredAnalysis.best_including`; see [`best_set_including()`](_autosummary/mergeset.html.md#mergeset.best_set_including).
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event, payload)`. Adds `tier`, `tier_skipped` and
    `anytime` on top of the events [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze) emits, so
    a caller can display the best-so-far after every deep run.
  * **\*\*analyze_kwargs** – Everything else goes to [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze)
    unchanged (`base`, `decompose`, `max_evaluations`, …). Not
    `validate` and not `log`: the tiers own both.
* **Return type:**
  [`TieredAnalysis`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.TieredAnalysis)
* **Returns:**
  A [`TieredAnalysis`](_autosummary/mergeset.html.md#mergeset.TieredAnalysis).

### mergeset.ancestors(change, parents)

Every change `change` is stacked on, transitively.

```pycon
>>> set_key(ancestors('c', {'c': 'b', 'b': 'a'}))
('a', 'b')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.anytime_answer(change_ids, conflicts, `*`, weight, verified, tiers, cost_model=None, remaining_tiers=(), depends_on=None, spent=None, pending_limit=5, bound_search_limit=64)

The best validated set so far, plus a sound bound on what is being missed.

* **Parameters:**
  * **change_ids** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The universe.
  * **conflicts** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Every refuted set, from any tier or pre-oracle.
  * **weight** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]) – `change id -> weight`; a set’s weight is the sum of its own.
  * **verified** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – `(set, deepest tier that ran on it)` pairs.
  * **tiers** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Tier`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.Tier)]) – The tier chain, which is what “full depth” means.
  * **cost_model** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`CostModel`](_autosummary/mergeset.cost.html.md#mergeset.cost.CostModel)]) – Used to price `pending`.
  * **remaining_tiers** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Used to price `pending`.
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – `child -> parent` for stacked changes. Without it the
    bound names sets that could never land — a child without its parent
    — so `optimal` never becomes true however much is validated, and
    `pending` prices candidates nobody can run.
  * **bound_search_limit** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many minimal hitting sets to consider when
    tightening the bound under stack closure. Closure can only shrink a
    complement, so it breaks the weight ordering the enumeration relies
    on; past this many, the loose-but-sound unclosed bound is used.
  * **spent** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – Seconds per tier, carried through for reporting.
  * **pending_limit** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many unconfirmed candidates to price.
* **Return type:**
  [`AnytimeAnswer`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.AnytimeAnswer)

```pycon
>>> tiers = [Tier('unit', lambda w: None), Tier('e2e', lambda w: None)]
>>> answer = anytime_answer(
...     ['a', 'b', 'c'], [frozenset({'a', 'b'})], weight=lambda c: 1.0,
...     verified=[(frozenset({'a', 'c'}), 'e2e')], tiers=tiers)
>>> answer.best_weight, answer.bound, answer.optimal
(2.0, 2.0, True)
```

Same conflicts, but the deep tier never ran. The bound is unchanged and the
answer is explicitly *not* optimal, because a tier that did not run is not a
tier that passed:

```pycon
>>> partial = anytime_answer(
...     ['a', 'b', 'c'], [frozenset({'a', 'b'})], weight=lambda c: 1.0,
...     verified=[(frozenset({'a', 'c'}), 'unit')], tiers=tiers)
>>> partial.optimal, partial.full_depth, partial.best_tier
(False, False, 'unit')
```

### mergeset.app_data_rootdir(`*`, app_name='mergeset', envvar='MERGESET_DATA_DIR')

The artifact root for `app_name`, honouring `$MERGESET_DATA_DIR`.

It is a *root*, not a leaf: artifacts always go in a per-kind subfolder of
it (see [`artifact_store()`](_autosummary/mergeset.html.md#mergeset.artifact_store)), so a new kind never needs a migration.

```pycon
>>> import os, tempfile
>>> d = tempfile.mkdtemp()
>>> os.environ['MERGESET_DATA_DIR'] = d
>>> app_data_rootdir() == d
True
>>> del os.environ['MERGESET_DATA_DIR']
>>> app_data_rootdir().endswith('mergeset')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.artifact_mall(`*`, rootdir=None, store_factory=None, kinds=('reports', 'evaluations', 'logs', 'fixtures'), app_name='mergeset', binary=False)

All the artifact stores, keyed by kind — a *mall*, in `dol` terms.

Stores are built lazily, so asking for the mall never creates a directory
for a kind you do not use.

```pycon
>>> import tempfile
>>> mall = artifact_mall(rootdir=tempfile.mkdtemp())
>>> mall['evaluations']['a.jsonl'] = '{}\n'
>>> list(mall['evaluations'])
['a.jsonl']
```

* **Return type:**
  [`Mapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)]

### mergeset.artifact_path(kind, key='', `*`, rootdir=None, app_name='mergeset')

Filesystem path for `kind`/`key` under the *local* artifact root.

The escape hatch for the things that genuinely need a path rather than a
store — the append-only evaluation log, and a subprocess told where to write
its own output. Everything else should go through [`artifact_store()`](_autosummary/mergeset.html.md#mergeset.artifact_store),
because a path is exactly the coupling the store exists to remove.

```pycon
>>> import tempfile
>>> root = tempfile.mkdtemp()
>>> artifact_path('evaluations', 'x.jsonl', rootdir=root) == \
...     __import__('os').path.join(root, 'evaluations', 'x.jsonl')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.artifact_store(kind, `*`, rootdir=None, store_factory=None, app_name='mergeset', binary=False)

A store for one kind of artifact — `str` values, or `bytes`.

* **Parameters:**
  * **kind** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – One of `ARTIFACT_KINDS` (any name works; the tuple is the
    set mergeset itself uses).
  * **rootdir** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Artifact root. Defaults to [`app_data_rootdir()`](_autosummary/mergeset.html.md#mergeset.app_data_rootdir).
  * **store_factory** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)]]) – The backend seam —
    `(kind, rootdir, *, binary) -> MutableMapping`, defaulting to
    `dol` files under `<rootdir>/<kind>/`. Swap it for S3, a
    database, or a dict without touching a single caller.
  * **binary** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Values are `bytes` rather than `str`. A run’s PDF and its
    Markdown share one directory and differ only in this flag.
* **Return type:**
  [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)

```pycon
>>> import tempfile
>>> store = artifact_store('logs', rootdir=tempfile.mkdtemp())
>>> store['run-1.log'] = 'all green'
>>> store['run-1.log']
'all green'
```

### mergeset.best_set_including(change_ids, evaluate, \*, must_include, conflicts=(), weight=None, depends_on=None, max_evaluations=None, shrink=<function quickxplain>, confirm=None)

The heaviest validated set that **contains** every change in `must_include`.

This is a different question from “the heaviest validated set”, and on real
data the two answers can be far apart. A change that must land — because it
is the one the expensive tier exists for, or because someone has decided it
ships — may conflict with several members of the unconstrained best plan; the
best plan that keeps it is then not a superset of that plan, not a subset,
and not reachable by adding anything to it. It is the complement of a minimal
hitting set that *avoids* the required changes, which is what this
enumerates.

* **Parameters:**
  * **change_ids** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The universe.
  * **evaluate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]) – The (chained, log-cached) oracle.
  * **must_include** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Changes the answer must contain. With stacked changes the
    set is closed downward first, since keeping a change means keeping
    what it is built on.
  * **conflicts** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflicts already known — the point of the exercise is to
    reuse everything the unconstrained search learned.
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `id -> weight`; candidates are proposed heaviest-first.
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – `child -> parent` for stacked changes.
  * **max_evaluations** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budget, in real (uncached) evaluations.
  * **shrink** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflict-minimization strategy.
  * **confirm** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]]) – An oracle that really runs a set (never answered from the log). Each
    minimal conflict found is run once with it before it is recorded, as
    [`mergeset.solve.find_maximal_good_sets()`](_autosummary/mergeset.solve.html.md#mergeset.solve.find_maximal_good_sets) does (#92, #93); stops once
    `max_evaluations` is spent. `None` records a conflict on its first
    failure.
* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`int`](https://docs.python.org/3/builtins/functions.html#int)]
* **Returns:**
  `(best set or None, the conflicts now known, evaluations spent)`.
  `None` means the required changes cannot all be kept: every way of
  resolving the known conflicts drops one of them.
* **Raises:**
  [**EvaluationAborted**](_autosummary/mergeset.html.md#mergeset.EvaluationAborted) – an evaluation could not be performed (`ERROR`).
      That is not an answer; the exception carries the conflicts known
      so far.

```pycon
>>> from mergeset.base import Evaluation, Verdict
>>> def oracle(subset):                      # 'h' conflicts with 'a' and 'b'
...     bad = {'h', 'a'} <= subset or {'h', 'b'} <= subset
...     return Evaluation(subset, Verdict.FAIL if bad else Verdict.PASS)
>>> best, _, _ = best_set_including('abch', oracle, must_include=['h'])
>>> set_key(best)
('c', 'h')
```

Unconstrained, the answer would have been the three changes that exclude
`h` — bigger, and not an answer to the question that was asked.

### mergeset.branch_changes(repo, branches, `*`, base='HEAD', prefix='')

Changes from local or remote branches.

```pycon
>>> list(branch_changes('.', []))
[]
```

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]

### mergeset.bundled_skills(skills_root=None)

Yield the directory of every bundled skill (each holding a `SKILL.md`).

`skills_root` is resolved, so a relative one still yields links that work
from anywhere.

```pycon
>>> [p.name for p in bundled_skills()]
['mergeset']
```

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)]

### mergeset.callable_validation(func)

Adapt a plain user callable into a validator.

The callable may return a [`ValidationOutcome`](_autosummary/mergeset.html.md#mergeset.ValidationOutcome) (used as-is) or
anything truthy/falsy (interpreted as pass/fail).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.chained_evaluate(evaluators)

Compose per-tier evaluators into one, short-circuiting on the first failure.

This is the lever. A set the cheap tier refutes never reaches the expensive
one, so the search’s interior — every hitting-set probe, every QuickXplain
step — is paid at cheap-tier prices, and the expensive tier is spent only on
sets that survived.

```pycon
>>> def cheap(s):
...     return Evaluation(s, Verdict.FAIL if 'bad' in s else Verdict.PASS)
>>> deep_calls = []
>>> def deep(s):
...     deep_calls.append(set_key(s))
...     return Evaluation(s, Verdict.PASS)
>>> evaluate = chained_evaluate([cheap, deep])
>>> evaluate(frozenset({'bad', 'x'})).verdict.value
'fail'
>>> deep_calls
[]
>>> evaluate(frozenset({'x'})).verdict.value
'pass'
>>> deep_calls
[('x',)]
```

### mergeset.change_set(ids)

Normalize any iterable of change ids into a `frozenset`.

```pycon
>>> change_set(['b', 'a', 'b']) == frozenset({'a', 'b'})
True
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.changed_files(repo, base, head)

Files a change touches, as `git diff --name-only base...head`.

The three-dot form is deliberate: it compares against the merge base, so a
change is measured by what *it* did, not by what happened on base meanwhile.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.claude_code_resolver(`*`, timeout=300.0, command='claude')

Resolve conflicts with a Claude Code subagent, under a strict policy.

The policy is in the prompt and is deliberately narrow: mechanical conflicts
only (import blocks, changelog entries, adjacent independent edits, lockfile
regeneration), and an explicit refusal whenever the resolution requires
guessing intent. Anything it does resolve is flagged and its diff kept.

`command` is the program’s name or path. It is run as `command -p` in the worktree
and reads the prompt on its standard input, not as an argument: on Windows npm installs
`claude` as a `.cmd` file, and `cmd.exe` would cut it at its first line break.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.close_down(subset, parents)

Add every ancestor, so the set becomes a valid thing to ask for.

```pycon
>>> set_key(close_down({'c'}, {'c': 'b', 'b': 'a'}))
('a', 'b', 'c')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.close_up(subset, parents)

Add every descendant — what dropping these changes actually costs.

```pycon
>>> set_key(close_up({'a'}, {'c': 'b', 'b': 'a'}))
('a', 'b', 'c')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.collisions(repo, change, others, \*, base=None, files_of=<function changed_files>, deadline=None)

Which of `others` `change` collides with, and on which files.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The clone holding every change’s commits and the base.
  * **change** ([`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)) – The change asking (a PR that just opened, a branch just pushed).
  * **others** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]) – The other changes in flight; `change` itself is ignored if listed.
  * **base** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The base to merge onto, for every change. Default: `change.base`,
    and another change is compared only if its own base is the same commit.
  * **files_of** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – How a change’s files are read, `(repo, base, head) -> paths`.
    Default: `git diff --name-only base...head`.
  * **deadline** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – A `time.monotonic()` value; the others not compared by then are
    skipped as `OUT_OF_TIME`, so a caller with a budget gets a partial
    answer rather than none.
* **Return type:**
  [`CollisionReport`](_autosummary/mergeset.collide.html.md#mergeset.collide.CollisionReport)

Raises [`CapabilityError`](_autosummary/mergeset.base.html.md#mergeset.base.CapabilityError) when the base or `change` itself
cannot be read; an *other* change that cannot be read is skipped as
`UNREADABLE`. Conflicts come first, then overlaps, each in the order
`others` gave them.

### mergeset.combine_components(per_component)

Cartesian-combine per-component maximal sets into global ones.

```pycon
>>> [set_key(s) for s in combine_components([[frozenset('a')], [frozenset('c')]])]
[('a', 'c')]
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.command_validation(command, `*`, timeout=None, env=None, inputs=(), narrow=None)

A validator that runs an arbitrary shell command in the merged worktree.

`inputs` names the files outside the repository the command runs, such as
the script in `python ~/checks/smoke.py`: their contents join the
validator’s fingerprint, so an edited script is not answered by the old
script’s verdicts (see [`inputs_digest()`](_autosummary/mergeset.html.md#mergeset.inputs_digest)).

`narrow`: a command template that reruns only what failed, with
`{tests}` and/or `{files}` (shell-quoted failing test ids and files),
e.g. `'pnpm vitest run {files}'`. It lets a culprit search narrow to the
failing tests (i2mint/mergeset#72); without it this validator cannot narrow.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.commit_changes(repo, commits, `*`, base='HEAD')

Changes from an explicit list of commit-ishes, one change per commit.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]

### mergeset.cone_weights(weights, parents)

Re-weight each change by the cost of dropping its whole descendant cone.

Dropping a stack’s root drops the stack. The hitting set has to know that,
or it will pick the “cheapest” change and take eight thousand lines with it.

```pycon
>>> cone_weights({'a': 1.0, 'b': 2.0}, {'b': 'a'})
{'a': 3.0, 'b': 2.0}
```

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`float`](https://docs.python.org/3/builtins/functions.html#float)]

### mergeset.cost_from_log(log, `*`, tier, declared=None, per_change=None, unmeasured_seconds=60.0)

Seed a cost model from an existing evaluation log — the real default.

Every row of the log already carries `subset` and `duration`, so the
price of the tier that produced that log is not a thing anyone needs to
declare: it has been measured, repeatedly, and thrown away. This reads it
back.

`tier` names which tier those rows belong to, because the log itself does
not say — one log holds one tier’s rows by construction
(see mergeset’s `tiers` module).

```pycon
>>> from culpa.base import Outcome, Verdict
>>> rows = [Outcome(frozenset({'a'}), Verdict.PASS, duration=40.0),
...         Outcome(frozenset({'a', 'b', 'c'}), Verdict.FAIL, duration=60.0)]
>>> cost = cost_from_log(rows, tier='unit')
>>> cost.estimate('unit', frozenset({'a', 'b'}))
50.0
```

* **Return type:**
  [`MeasuredCost`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost)

### mergeset.count_closed_subsets(parents, changes)

How many downward-closed subsets exist — the size of the real search space.

Worth reporting: on a 15-change forest of four stacks this is 576 rather
than 32768, which is the difference between “enumerate carefully” and
“hopeless”.

```pycon
>>> count_closed_subsets({'b': 'a'}, ['a', 'b'])
3
```

* **Return type:**
  [`int`](https://docs.python.org/3/builtins/functions.html#int)

### mergeset.create_integration_branch(repo, name, base, heads, `*`, force=False)

Create a local branch holding `base` + all heads, for manual testing.

Only ever creates *new* local branches. Never touches an existing branch
unless `force` is passed explicitly, and never pushes anything.

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]
* **Returns:**
  `(created, message)`.

### mergeset.declared_overlaps(repo, files, others, \*, base=None, files_of=<function changed_files>)

The changes in flight that touch any of `files`: work not yet written.

For a change that has no commits yet (a task about to be dispatched, from the
files it declares it will touch), only overlap can be known. Each other change
is read against `base` (default: its own base).

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Collision`](_autosummary/mergeset.collide.html.md#mergeset.collide.Collision), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.descendants(change, parents)

Every change stacked on `change`, transitively — its *cone*.

```pycon
>>> set_key(descendants('a', {'c': 'b', 'b': 'a', 'd': 'a'}))
('b', 'c', 'd')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.detect_stacks(changes)

Map change id -> the change id it is stacked on, for PR stacks.

A PR whose base ref is another candidate’s head ref is *stacked*: only
prefixes of the chain make sense as a merge set, because the child contains
the parent. Recorded so the report can say so and the solver can be told.

```pycon
>>> a = Change(id='pr1', head='origin/a', base='origin/main', source='pr',
...            meta={'head_ref': 'a', 'base_ref': 'main'})
>>> b = Change(id='pr2', head='origin/b', base='origin/a', source='pr',
...            meta={'head_ref': 'b', 'base_ref': 'a'})
>>> detect_stacks([a, b])
{'pr2': 'pr1'}
```

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.evaluation_lines(repo, `*`, store=None, rootdir=None, app_name='mergeset')

The append-only lines object backing this repo’s evaluation log.

With no `store`, the local filesystem backend is used directly, because
`open(path, 'a')` is a *true* append and re-writing a growing log on every
evaluation is not. With a `store` (S3, a database, a dict), the log goes
through it like every other artifact — the source of truth is not allowed to
be the one thing that cannot leave the filesystem.

```pycon
>>> import tempfile
>>> lines = evaluation_lines('/x/proj/widget', rootdir=tempfile.mkdtemp())
>>> lines.append({'a': 1}); [d['a'] for d in lines]
[1]
```

```pycon
>>> backing = {}
>>> lines = evaluation_lines('/x/proj/widget', store=backing)
>>> lines.append({'a': 1}); list(backing)[0].endswith('.jsonl')
True
```

### mergeset.evaluation_log_path(repo, `*`, rootdir=None, app_name='mergeset')

Default evaluation-log path for `repo` — in the artifact store.

Deliberately **not** `<repo>/.mergeset/evaluations.jsonl`: that writes a
file capturing one repository’s internals into that same repository, which
is how derived data ends up committed.

`repo` is resolved to an absolute path first, so `'.'` names the current
directory rather than collapsing every project into one `repo.jsonl`.

```pycon
>>> import tempfile, os
>>> p = evaluation_log_path('/x/proj/widget', rootdir=tempfile.mkdtemp())
>>> os.path.basename(p).startswith('proj-widget-')
True
>>> os.path.basename(p).endswith('.jsonl')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.fetch_failed_steps(checks, `*`, timeout=30)

Names of the failed steps behind a PR’s failed checks, read with `gh`.

`None` when they cannot be told: a check that is not a GitHub Actions job,
or a job `gh` cannot read. Steps found before that still count.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.fetch_pull_requests(repo_spec, `*`, author=None, state='open', limit=100, extra_args=(), timeout=None)

Raw `gh pr list` records for `repo_spec` (`owner/name`).

`timeout` is the seconds `gh` may take; past it, a [`CapabilityError`](_autosummary/mergeset.html.md#mergeset.CapabilityError).

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

### mergeset.file_fingerprint(\*paths)

A fingerprint function over the contents of the given repo-relative files.

The canonical use is a lockfile: install dependencies again only when
`pnpm-lock.yaml` actually changed between two candidate merges.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.find_maximal_good_sets(changes, evaluate, \*, evaluate_many=None, at_once=None, known_conflicts=(), depends_on=None, weight=None, max_evaluations=None, max_seconds=None, max_sets=None, finish_shrink=True, max_checks=5000000, shrink=<function quickxplain>, suspects=None, narrow=None, confirm=None, split=None, split_after=1, on_event=None)

Enumerate maximal good subsets of `changes`, cheapest-dropped first.

* **Parameters:**
  * **changes** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]) – The change ids in play.
  * **evaluate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], `OutcomeLike`]) – The (cached, log-backed) oracle: a set in, an outcome or a plain
    `True`/`False` out.
  * **evaluate_many** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]], [`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[`OutcomeLike`]]]) – The same oracle for a batch of sets, `[set, ...] -> [outcome,
    ...]`, for machines that are idle (`culpa.in_threads(evaluate,
    workers=8)`). A failure is then shrunk with the sets it may need next run
    together (`culpa.ahead`): the same conflict, for fewer waits
    (`SearchState.rounds`) and more runs. A `split` that takes an
    `evaluate_many` is given it too: every set of its batches is needed,
    where only the first of a shrink’s is (the others are guesses). Sets the
    search has already run are asked again: the oracle answers them from its
    own memory (`localize`’s and mergeset’s do). Everything else goes through
    `evaluate`: the next set to try, a `narrow` check, `confirm`. Every run
    counts against the budgets. Under `max_evaluations`, sets are guessed at
    only with the runs left beyond what a pair may still take (`4 log2(n)`). The
    answer can still be less than one set at a time finds: with 16 at once, it was
    in 87 of 750 random searches with 5 to 90 runs (55 with 7 at once).
    An oracle whose passes take more `runs` than its failures can also pass the
    budget by most of a batch: what a pass costs is not known until the first one.
    An `ERROR` for a set only guessed at ends nothing (an exception does). Not
    used with a `shrink` that is not known to choose by the answers alone
    (picire’s): one of yours that does says `shrink.asks_in_turn = True`.
    Choosing a batch replays the shrink from its start, which is nothing beside a
    run, but for `shrink_linear()` on many hundreds of changes: minutes in all.
  * **at_once** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – The most sets in one batch. Default: what `evaluate_many.at_once` says
    (`in_threads` says its `workers`), else `culpa.ahead.AT_ONCE`.
  * **known_conflicts** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflicts already known for free — e.g. textual
    `git merge-tree` conflicts and singletons whose own CI is red.
    These cost zero evaluations and prune enormously.
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]]) – `child -> parent` for stacked changes. When given, only
    downward-closed sets are ever proposed (a change is never evaluated
    without the changes it is built on) and dropping a change implicitly
    drops everything stacked on it. See `culpa.prereq`.
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `id -> cost of dropping it`. Higher means “keep me”.
  * **max_evaluations** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets. Whichever trips first
    stops the search; partial results are always returned. Seconds are also
    looked at while choosing the next set to run, never during a run.
  * **max_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Budgets. Whichever trips first
    stops the search; partial results are always returned. Seconds are also
    looked at while choosing the next set to run, never during a run.
  * **max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets. Whichever trips first
    stops the search; partial results are always returned. Seconds are also
    looked at while choosing the next set to run, never during a run.
  * **finish_shrink** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Whether a failure being shrunk to a conflict when a budget runs
    out is shrunk to the end (default), which takes a few runs more: about
    `2 log2(n)` for each change in the conflict. `False` stops before the
    next run (a set for which `evaluate.remembers(set)` is true, when it has
    that attribute, takes none), and that failure is in no conflict: a caller must then not take
    the set it was seen in for a good one.
  * **max_checks** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Work the whole search may spend on comparing ways to resolve the
    conflicts, to try the cheapest first (`culpa.hitting`); past it, a cheap
    one is tried and `cheapest_proven` is `False`. `None`: no limit.
  * **shrink** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflict-minimization strategy ([`quickxplain()`](_autosummary/mergeset.html.md#mergeset.quickxplain) by default).
  * **suspects** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`Outcome`, [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]) – `(failed evaluation, the set) -> the changes it implicates`.
    Lets the search shrink within the implicated changes instead of
    halving the whole set. A wrong hint costs one wasted check and then
    falls back. An outcome’s own `suspects` attribute, when
    present, is tried first.
  * **narrow** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`Outcome`, [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], `OutcomeLike`]]]]) – `(failed evaluation, the set) -> a cheaper oracle, or None`.
    The cheaper oracle checks only what reproduces that failure (the
    failing tests); the failure is shrunk with it, and the conflict it
    finds is recorded only once `evaluate` confirms it is a minimal
    conflict (it fails, and every set one change smaller passes). The
    narrowed check is used only if it fails on the set and passes on
    the base; otherwise, or if the confirmation fails, the failure is
    shrunk with `evaluate` (i2mint/mergeset#72). So it is after an
    `ERROR` in any of these runs: narrowing tries sets the plain search
    may never need, so one that cannot be run ends the shortcut, not the
    search. Sets of two changes or fewer are never narrowed: there is
    nothing to save.
  * **confirm** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], `OutcomeLike`]]) – An oracle that really runs the set (never answered from the
    log), used to confirm each minimal conflict once before it is
    recorded (i2mint/mergeset#76). Only a FAIL can be a flake under
    monotone validation, and only a conflict decides anything, so one
    extra run per conflict does what retrying every failure does at a
    fraction of the cost. A conflict that passes the second time is
    *not* recorded: it goes to `SearchState.suspected_flakes`, and the
    failing set it came from is run again, so the supersets are
    searched afresh (if that passes too, it is a good set; if it fails
    again the failure was real and is shrunk with fresh runs). `None`
    (the default here) records a conflict on its first failure.
  * **split** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), `Split`]]) – How to look for several broken changes at once:
    `culpa.split.split_culprits()`, a `partial` of it with another
    `pool_size=`, or any function that takes the items, the oracle, and
    `depends_on`, `suspects`, `confirm`, `max_runs`, `max_seconds` and
    `on_event` by name, and returns a `culpa.split.Split`. The first failure after
    `split_after` changes were found failing on their own is split, once, and
    what is left is searched as usual. A failure that `suspects` or `narrow`
    has a clue for is not: following the clue is cheaper (unless a narrowed
    check could not be run). A splitter whose signature names `evaluate_many`
    (`culpa.rounds.two_round_split()`, a `partial` of it, or a wrapper
    made with [`functools.wraps()`](https://docs.python.org/3/library/functools.html#functools.wraps), which shows the wrapped signature) is
    given this search’s, when it has one: its runs are counted and budgeted as
    the others are, and a batch of up to `at_once` sets is one wait
    (`SearchState.rounds`). A wrapper that only takes `**options` is not. `None`
    (default): one conflict at a time.
  * **split_after** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many changes the search must have found failing on their own
    before it splits (default 1, so one broken change costs what it did).
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event_name, payload)` progress callback.
* **Return type:**
  [`SearchState`](_autosummary/mergeset.solve.html.md#mergeset.solve.SearchState)
* **Returns:**
  A `SearchState`. `exhausted` says whether the answer is
  complete or merely the best found within budget.

```pycon
>>> bad = [{'a', 'c'}]
>>> def ev(s):
...     ok = not any(p <= set(s) for p in bad)
...     return Outcome(s, Verdict.PASS if ok else Verdict.FAIL)
>>> state = find_maximal_good_sets(['a', 'b', 'c'], ev)
>>> [set_key(s) for s in state.maximal_good_sets]
[('a', 'b'), ('b', 'c')]
>>> [set_key(c) for c in state.conflicts]
[('a', 'c')]
```

### mergeset.flake_tolerant(validate, `*`, retries=1)

Re-run a failing validation `retries` times before believing it.

Monotonicity is a prior, not a law, and flaky tests are the usual way it
breaks. This is the whole-run paranoia option: it runs every genuine
failure `retries` extra times. The default defence in a search is cheaper
(`analyze(confirm_conflicts=True)` confirms each conflict once, and
records the ones that do not reproduce); the honest report is
`EvaluationLog.monotonicity_violations`.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.git_oracle(repo, base, changes, `*`, validate=None, resolver=None, resolution=None, answers=None, depends_on=None, reuse_worktree=None, worktree_root=None, keep_worktrees=False, oracle_deltas=None, on_event=None)

Build the evaluator: merge the set onto `base`, then validate the tree.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Path to the git repository (worktrees are created off it).
  * **base** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The commit everything is merged onto.
  * **changes** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]) – The changes in play; only their ids are passed around later.
  * **validate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]]) – `worktree -> ValidationOutcome`. Defaults to a fail-fast
    pytest run; see [`mergeset.validation`](_autosummary/mergeset.validation.html.md#module-mergeset.validation) for the alternatives.
  * **resolver** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – Optional AI-assisted conflict resolver. When given, a textual
    conflict is offered to it; a success is recorded with
    `merge.assisted = True`, the diff kept, and the resolved merge
    commit kept as `merge.resolved_commit`.
  * **resolution** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`MergeOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.MergeOutcome)]]]) – `subset -> MergeOutcome` of an earlier assisted
    resolution of that set, or `None` – the alternative to
    `resolver` for a deeper tier (i2mint/mergeset#30). A conflicting
    set is then not resolved again: the recorded commit is checked out,
    once it is shown to hold the base and every head, so every tier
    validates the very tree the first one did and the resolver is paid
    once. A conflict with no usable recorded resolution is an
    `ERROR`, never a guess.
  * **answers** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]) – What `resolver` did with each conflict so far, by content.
    Give several oracles one dict and a conflict is offered to the
    resolver once for all of them, and resolved the same way in each
    (i2mint/mergeset#81). Default: this oracle’s own.
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]]) – `child -> parent` for stacked changes. Only the *tips* of
    a set are merged, because merging a tip already brings its
    ancestors; merging them explicitly is wasted work and perturbs the
    merge order for no reason.
  * **reuse_worktree** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – An existing worktree to check every candidate merge out
    into, instead of a fresh one per evaluation. This is what makes an
    expensive per-tree setup (dependency install, build cache)
    amortizable across the whole run.
  * **worktree_root** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Where throwaway worktrees go. Default: a temp dir.
  * **keep_worktrees** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Keep them for inspection (they add up fast).
  * **oracle_deltas** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`OracleDelta`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta)]]) – Each change’s oracle delta
    ([`mergeset.oracle_delta.git_oracle_deltas()`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.git_oracle_deltas)). When given, a
    set of two or more that passes and holds a change that edits or
    removes tests is run again with the base’s version of what it
    rewrote, and the result is kept as `Evaluation.oracle_guard`
    (ADR 0045). The verdict stays the merged tree’s; the guard is a
    flag, like an assisted merge, never a silent pass.
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event, payload)` progress callback.
* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]
* **Returns:**
  `evaluate(subset) -> Evaluation`. Wrap it in
  `EvaluationLog.caching` before handing it to the solver.

### mergeset.html_report(analysis, `*`, title='mergeset')

Render the analysis as one self-contained HTML file.

No build step, no CDN, no network: a single file that can be opened from
disk or attached to an issue. It draws the conflict graph (nodes = changes,
edges = conflicts, textual vs validation distinguished), the maximal sets,
and the evaluation timeline.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.independent_components(changes, files_of)

Split changes into groups that cannot possibly interact via files.

Two changes touching disjoint file sets cannot conflict textually, and (as a
working assumption worth stating out loud) rarely conflict semantically.
Connected components of the file-overlap graph are therefore independent
subproblems: solve each separately and combine the answers freely, which
turns one `2**n` search into several much smaller ones.

```pycon
>>> files = {'a': ['x.py'], 'b': ['x.py'], 'c': ['y.py']}
>>> [set_key(g) for g in independent_components(files, files.get)]
[('a', 'b'), ('c',)]
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.inputs_digest(paths, `*`, cache=FILE_DIGESTS)

A digest of each path’s current contents, keyed by its real path.

These are the files a validator runs that its command text does not
capture: a script outside the analysed repository, a config it reads. A
directory is digested over every file under it (names and contents,
following symlinks, each directory once; `__pycache__`, `*.pyc` and
dot-directories such as `.git` are left out, since running the inputs
writes them), a missing path as `'missing'`
– so creating it later changes the digest too – and one that cannot be
read as `'unreadable'`. Relative paths are resolved against the current
directory, *not* the worktree: files inside the repository are already
pinned by the commits. `paths` is a collection of paths: a lone string is
refused, since it would be read one character at a time.

A file whose path, inode, size, mtime and ctime match an earlier read is
not read again: its digest comes from `cache` (default
`FILE_DIGESTS`), but only once its last change (mtime, or ctime,
which no tool can set back outside Windows) is `RACY_SECONDS` older
than that read.
`cache=None` reads every file.

Trusting a stat is what `make` and `git` do, with their blind spots: a
second write through a shared `mmap` to an already-dirty page changes
no timestamp, and a network filesystem may serve cached attributes (NFS,
for up to a minute) or stamp times from a clock behind this one. For inputs
edited that way, or on Windows, where a file’s `ctime` is its creation, with a tool
that keeps both the size and the mtime, pass `cache=None`, or set
`mergeset.validation.FILE_DIGESTS = None` to turn the cache off for every
validator (ADR 0035).

```pycon
>>> import tempfile
>>> with tempfile.NamedTemporaryFile('w', suffix='.py', delete=False) as f:
...     _ = f.write('print(1)')
>>> before = inputs_digest([f.name])
>>> with open(f.name, 'w') as g:
...     _ = g.write('print(2)')
>>> inputs_digest([f.name]) == before
False
>>> os.remove(f.name)
>>> list(inputs_digest([f.name]).values())
['missing']
```

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.install_skills(target='~/.claude/skills', `*`, skills_root=None, link=True, overwrite=False)

Put the bundled skills where an agent host will find them.

Returns the destination path of every skill installed. A destination that
already holds a skill is left alone, so re-running is safe and an edited
skill is never silently replaced — and anything *else* sitting in the way
(a file, a stale broken link) raises rather than being reported as fine.

`overwrite=True` is the escape hatch, and it is not gentle: it deletes
whatever is at the destination, including a directory someone kept notes in.

```pycon
>>> import tempfile
>>> dest = tempfile.mkdtemp()
>>> installed = install_skills(dest)
>>> [Path(p).name for p in installed]
['mergeset']
>>> Path(installed[0], 'SKILL.md').read_text().startswith('---')
True
>>> install_skills(dest)          # already there, nothing to do
[]
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.js_validation(`*`, install='pnpm install --frozen-lockfile', build=None, test='pnpm run test', lint=None, lockfile='pnpm-lock.yaml', timeout=None, inputs=())

A staged validator shaped like a JavaScript project.

Install is fingerprinted on the lockfile so it runs only when dependencies
actually changed; the build, when given, is a required prerequisite of the
tests rather than part of them. `inputs`: files outside the repository
that any step runs (see [`inputs_digest()`](_autosummary/mergeset.html.md#mergeset.inputs_digest)).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.largest_closed_subset(subset, parents)

Drop members whose ancestors are missing — the set you can actually merge.

This is the *other* way to make a set valid, and it is the one the solver
needs: when the search decides to drop a parent, the descendants have to go
too, and no amount of wanting them back changes that.

```pycon
>>> set_key(largest_closed_subset({'b', 'c'}, {'c': 'b', 'b': 'a'}))
()
>>> set_key(largest_closed_subset({'a', 'b', 'd'}, {'c': 'b', 'b': 'a'}))
('a', 'b', 'd')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.local_branch_names(repo, `*`, pattern=None, exclude=())

Local branch names, optionally filtered by a glob `pattern`.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.markdown_report(analysis, `*`, title='mergeset report')

Render the analysis as Markdown.

Sections, in the order a reader actually wants them: what to merge, what
stops the rest, and only then the evidence.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.merge_only_validation()

A validator that accepts anything that merged cleanly.

Useful as a first pass: it costs nothing and still finds every textual
conflict, which on real branch sets is most of them.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.merge_order(subset, changes)

A deterministic merge order for a change set.

Order should not matter when merges are clean; when it does, the run is
recorded with the order that was used so the result stays reproducible.
Stacked changes are merged parent-first; otherwise smallest-first, which
surfaces the cheap conflicts early.

```pycon
>>> merge_order(frozenset({'b', 'a'}), {})
['a', 'b']
```

* **Return type:**
  [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.merge_sequence(repo, base, heads)

Merge every head onto `base`, one at a time, without any worktree.

The mechanic, which is the cheap heart of the whole tool:

```default
acc = base
for each head:
    tree = git merge-tree --write-tree acc head   # conflict -> non-zero
    acc  = git commit-tree tree -p acc -p head
```

`n` `merge-tree` calls of a few milliseconds each, no checkout, no
working tree, and — when it comes out clean — a real commit that a worktree
can be checked out from only if we actually intend to run tests on it.

Every merge is measured against the accumulated result rather than pairwise,
which is what keeps a stale branch from manufacturing false conflicts.

* **Return type:**
  [`SequenceMerge`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.SequenceMerge)

### mergeset.merged_worktree(repo, base, heads, `*`, root=None, keep=False, reuse=None)

Materialize `base` plus every head in a worktree, ready for validation.

The merge itself happens in the object database ([`merge_sequence()`](_autosummary/mergeset.html.md#mergeset.merge_sequence)), so
a conflicted set costs milliseconds and never touches the filesystem at all.
Only a *clean* set gets checked out — which is the only case where anything
wanted to run tests anyway.

Yields `(worktree_path, outcome)`. On a conflict the path is `None` and
the outcome names the change that failed (`outcome.order[-1]`) and the
conflicting files — that attribution is what lets the solver shrink straight
to the suspects instead of halving blindly.

* **Parameters:**
  **reuse** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – An existing worktree to check the merge commit out into, instead
  of creating a fresh one. This is the seam that makes expensive
  per-tree setup (`npm install`, a virtualenv, a build cache)
  survive across evaluations; see
  [`mergeset.validation.staged_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.staged_validation).
* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`MergeOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.MergeOutcome)]]

### mergeset.minimal_hitting_sets(conflicts, `*`, weight=None, limit=None, max_checks=None)

Yield each minimal hitting set of `conflicts`, cheapest total weight first.

A hitting set touches every conflict; its complement is therefore a set with
no known conflict inside it. Enumerating hitting sets cheapest-first means
the solver proposes dropping the *least valuable* changes first.

* **Parameters:**
  * **conflicts** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – The sets to hit.
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `item -> cost of having it in the hitting set`, 0 or more (default 1).
  * **limit** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Stop after this many.
  * **max_checks** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Work allowed before the order is given up. `None` (default) never gives it up, however long it takes: the
    first answer is the cheapest. With a limit, use `HittingSets`, which
    says whether the order still holds.
* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

```pycon
>>> hs = minimal_hitting_sets([frozenset({'a', 'b'}), frozenset({'b', 'c'})])
>>> [sorted(h) for h in itertools.islice(hs, 3)]
[['b'], ['a', 'c']]
```

### mergeset.narrowed_validation(validate, outcome)

The cheapest check that reproduces the failure in `outcome`, or `None`.

`None` when the validator cannot narrow itself (it has no `narrow`
attribute), when there is no failure, or when nothing narrower than the
full check exists for it. A narrowed check is a *screen* for one failure:
its FAIL means the set is bad, its PASS only that this failure is absent,
which is why it has its own fingerprint and why a conflict found with it
is confirmed with the full validator before it is believed.

```pycon
>>> narrowed_validation(lambda worktree: None, ValidationOutcome(False)) is None
True
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]]

### mergeset.pairwise_textual_conflicts(repo, base, heads)

Yield `(id_a, id_b, files)` for every pair that conflicts textually.

`heads` maps change id -> commit-ish. This is the pre-oracle that buys the
most: every pair it finds is a size-2 conflict known before any test runs.
Each pair is merged *onto base*, never against each other — see
[`textual_conflict()`](_autosummary/mergeset.html.md#mergeset.textual_conflict) for why that distinction is not cosmetic. Each change is put
on the base once, and all its pairs then cost one git process: starting processes is
most of the time here, above all on Windows. A head that is no commit raises before
the first pair.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]

### mergeset.persistent_worktree(repo, base, path)

Create (once) a worktree meant to be reused across many evaluations.

Reusing one tree is what makes an expensive setup step amortizable: install
dependencies once, then check out each candidate merge into the same
directory. Returns `path`.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.pr_changes(repo, pull_requests, `*`, base=None, ref_of=None, failed_steps=None)

Turn `gh pr list` records into changes.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Local clone the refs live in.
  * **pull_requests** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]) – Records as produced by [`fetch_pull_requests()`](_autosummary/mergeset.html.md#mergeset.fetch_pull_requests).
  * **base** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Override base for every change. Default: each PR’s own base ref,
    which is what makes stacked PRs visible rather than silently wrong.
  * **failed_steps** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]]) – `checks -> names of the failed steps` (or `None`),
    asked only about a red PR: [`fetch_failed_steps()`](_autosummary/mergeset.html.md#mergeset.fetch_failed_steps). The result
    decides `meta['ci_from_code']`; without it every red is taken to
    be the code’s.
  * **ref_of** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – How to name a PR’s head ref locally. Default `origin/<headRef>`.
* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]

### mergeset.pr_collisions(repo_spec, number, \*, repo='.', head=None, fetch=True, pull_requests=None, remote='origin', files_of=<function changed_files>, limit=200, budget=None)

[`collisions()`](_autosummary/mergeset.html.md#mergeset.collisions) for one open PR of `repo_spec` against the others open.

`head` is the asking PR’s commit when the caller knows it better than the forge
does (a push GitHub has not caught up with yet): default, its `headRefOid`.
`budget` is the seconds the whole call may take, `gh` and fetches included;
what it leaves no time for is skipped as `OUT_OF_TIME`. The other
arguments are `open_changes()`’s.

* **Return type:**
  [`CollisionReport`](_autosummary/mergeset.collide.html.md#mergeset.collide.CollisionReport)

### mergeset.pytest_validation(`*`, args=('-x', '-q', '--tb=short', '-p', 'no:cacheprovider'), timeout=None, env=None, select_paths=None, inputs=())

A validator that runs the project’s pytest suite, fail-fast by default.

* **Parameters:**
  * **args** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Passed to pytest. Fail-fast (`-x`) is the default because the
    oracle only needs to know *whether* the set is good.
  * **timeout** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Seconds before the run is declared failed.
  * **env** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]) – Extra environment variables.
  * **select_paths** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – `worktree -> test paths` — the seam for test-impact
    selection. Return only the tests the merged changes can affect and
    each evaluation gets dramatically cheaper. Default: run everything.
  * **inputs** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Files outside the repository whose contents change verdicts
    (a shared `conftest.py`, a plugin); see [`inputs_digest()`](_autosummary/mergeset.html.md#mergeset.inputs_digest).
* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.quickxplain(evaluate, candidates, `*`, background=frozenset({}))

Shrink a known-bad set to one minimal conflict, in O(k log n) evaluations.

Junker’s QuickXplain: recursive halving that costs `O(k log(n/k))`
evaluations for a conflict of size `k` among `n` candidates, rather than
the `O(n)` of naive one-at-a-time removal.

* **Parameters:**
  * **evaluate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], `OutcomeLike`]) – The (cached) oracle.
  * **candidates** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]) – Members that may be part of the conflict.
  * **background** ([`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)) – Members always present and assumed not, on their own, bad.
* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)
* **Returns:**
  A minimal subset `C` of `candidates` with `background | C` bad.

```pycon
>>> bad_pairs = [{'a', 'c'}]
>>> def ev(s):
...     ok = not any(p <= set(s) for p in bad_pairs)
...     return Outcome(s, Verdict.PASS if ok else Verdict.FAIL)
>>> sorted(quickxplain(ev, ['a', 'b', 'c', 'd']))
['a', 'c']
```

### mergeset.run_key(repo, `*`, at=None)

A key naming one run of one repository: `<repo-slug>/<timestamp>`.

Reports are keyed by run, not by repository, so a second analysis of the
same repo does not overwrite the first. The 18-PR re-run of an earlier
analysis is exactly the case that made this necessary: the interesting thing
about it is the *diff* against the previous run, and there is no diff if the
previous run was clobbered.

```pycon
>>> key = run_key('/x/proj/widget', at='2026-09-09T14-00-00Z')
>>> key.endswith('/2026-09-09T14-00-00Z')
True
>>> key.startswith('proj-widget-')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.set_cost(cost_model, tiers, subset, `*`, pessimistic=False)

What it costs to take `subset` all the way down `tiers`.

The tiers run in order and every one of them runs, so the price of a full
verdict is their sum — which is exactly what makes a cheap first tier worth
having: most sets never reach the second term.

```pycon
>>> cost = MeasuredCost(declared={'unit': 45.0, 'e2e': 300.0})
>>> set_cost(cost, ['unit', 'e2e'], frozenset({'a'}))
345.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### mergeset.set_key(ids)

A stable, hashable, JSON-friendly key for a change set.

```pycon
>>> set_key({'b', 'a'})
('a', 'b')
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)

### mergeset.singleton_textual_conflicts(repo, base, heads)

Yield `(id, files)` for every change that will not even merge onto base.

The cheapest check there is, and on real PR sets it fires more than you would
expect: a PR opened against a base branch that has since moved on is green on
GitHub and still unmergeable onto the base you actually care about.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]

### mergeset.skills_dir()

The directory of skills bundled inside the installed package.

```pycon
>>> skills_dir().name
'skills'
```

* **Return type:**
  [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)

### mergeset.slash_separated_keys(store, `*`, sep='/')

Make `/` the key separator whatever the platform’s is.

Keys are a store’s public namespace, so they must not change shape with the
operating system: a report written under `'run-a/REPORT.md'` has to read
back under that key on Windows too, and an S3 backend uses `/` regardless.
Without this the same key is two different keys on two machines — the
filesystem leaking through the abstraction the store exists to provide.

A no-op where the separator is already `/`.

```pycon
>>> store = slash_separated_keys({}, sep='/')
>>> store['a/b'] = 1; dict(store)
{'a/b': 1}
```

On a backslash platform the *backing* store sees native separators while
callers keep using `/`:

```pycon
>>> backing = {}
>>> store = slash_separated_keys(backing, sep='\\')
>>> store['a/b'] = 1
>>> list(backing)
['a\\b']
>>> list(store), store['a/b']
(['a/b'], 1)
```

* **Return type:**
  [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)

### mergeset.staged_validation(stages, `*`, env=None, inputs=())

Run an ordered list of [`ValidationStage`](_autosummary/mergeset.html.md#mergeset.ValidationStage) steps, reporting which one failed.

Real projects do not have “the test command”; they have a sequence, and the
steps are not equally interesting. A JS repo may need
`pnpm install` (slow, only when the lockfile moved), then a build (a
*prerequisite* of testing — without it the tests do not even collect, and a
validator that skipped it would report a false failure), then the tests,
then a lint pass.

The failing stage’s name is prefixed onto every reported failure id, so the
log distinguishes `build: ...` from `test: tests/x.ts::y`.

`inputs` names files outside the repository that any stage runs; their
contents join the fingerprint (see [`inputs_digest()`](_autosummary/mergeset.html.md#mergeset.inputs_digest)).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.textual_conflict(repo, base, head_a, head_b)

Conflicting files if merging both heads onto `base` clashes textually.

\*\*This chains through `base` on purpose.\*\* Plain `git merge-tree A B`
merges using `merge-base(A, B)`, which is *not* `base` whenever the two
branches were cut at different times — and then it reports base’s own
commits as conflicts. On a real 15-PR set that mistake produced 13
“conflicting” pairs where only 2 were real (measured by TEST on
a real trial). So we merge A onto base first, in the object database, and ask
whether B then conflicts with *that*.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]
* **Returns:**
  `None` when the merge is clean, otherwise the list of conflicted paths
  (possibly empty if git reported a conflict it could not attribute).

### mergeset.tier_lines(repo, tier, `*`, store=None)

The append-only lines object backing one tier’s evaluation log.

One log per tier, in the same artifact store as everything else, keyed by
repository *and* tier. Sharing one log between tiers would make a cheap
PASS answer an expensive question, which is the one thing this module
exists to prevent — so both halves of the key are slugified.

```pycon
>>> backing = {}
>>> lines = tier_lines('/x/proj/widget', 'e2e', store=backing)
>>> lines.append({'a': 1}); list(backing)[0].endswith('.e2e.jsonl')
True
```

### mergeset.tips(subset, parents)

The members of `subset` that nothing else in `subset` is stacked on.

Merging these brings the rest along for free.

```pycon
>>> set_key(tips({'a', 'b', 'c'}, {'c': 'b', 'b': 'a'}))
('c',)
>>> set_key(tips({'a', 'b', 'd'}, {'b': 'a', 'd': 'a'}))
('b', 'd')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### Modules

| [`analysis`](_autosummary/mergeset.analysis.html.md#module-mergeset.analysis)         | The facade: one call that goes from a repository to a merge plan.                                             |
|--------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------|
| [`attribution`](_autosummary/mergeset.attribution.html.md#module-mergeset.attribution)   | From a failure to the changes that probably caused it.                                                        |
| [`base`](_autosummary/mergeset.base.html.md#module-mergeset.base)                 | Core data structures and vocabulary of `mergeset`.                                                            |
| [`batching`](_autosummary/mergeset.batching.html.md#module-mergeset.batching)         | How many changes to search together, given how often integration fails.                                       |
| [`cli`](_autosummary/mergeset.cli.html.md#module-mergeset.cli)                   | Command line surface.                                                                                         |
| [`collide`](_autosummary/mergeset.collide.html.md#module-mergeset.collide)           | Collisions: which other changes one change will run into, and on which files.                                 |
| [`confirm`](_autosummary/mergeset.confirm.html.md#module-mergeset.confirm)           | The one rule for confirming a failure: rerun it for real, unless this run did not see it.                     |
| [`cost`](_autosummary/mergeset.cost.html.md#module-mergeset.cost)                 | What an evaluation costs — per validation tier, and per change.                                               |
| [`depends`](_autosummary/mergeset.depends.html.md#module-mergeset.depends)           | Cross-repo dependencies: a change that needs changes in other repositories.                                   |
| [`gitops`](_autosummary/mergeset.gitops.html.md#module-mergeset.gitops)             | Git primitives: the cheap pre-oracles and the isolated merge.                                                 |
| [`history`](_autosummary/mergeset.history.html.md#module-mergeset.history)           | Failure history: which checks and tests fail, read from the evaluation log, so the likeliest run first.       |
| [`log`](_autosummary/mergeset.log.html.md#module-mergeset.log)                   | The evaluation log: append-only JSONL, and the single source of truth.                                        |
| [`oracle`](_autosummary/mergeset.oracle.html.md#module-mergeset.oracle)             | The oracle: turn a change set into a verdict by merging, then validating.                                     |
| [`oracle_delta`](_autosummary/mergeset.oracle_delta.html.md#module-mergeset.oracle_delta) | The oracle is part of each change: the tests a change adds, edits or removes.                                 |
| [`probe`](_autosummary/mergeset.probe.html.md#module-mergeset.probe)               | The fail-first probe: run the checks likeliest to fail before a set's full validation.                        |
| [`releases`](_autosummary/mergeset.releases.html.md#module-mergeset.releases)         | Whether a merged change is released, judged by the packages it touched.                                       |
| [`report`](_autosummary/mergeset.report.html.md#module-mergeset.report)             | Rendering an [`Analysis`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis) for humans. |
| [`skills`](_autosummary/mergeset.skills.html.md#module-mergeset.skills)             | The agent skill that ships inside the package, and how to install it.                                         |
| [`solve`](_autosummary/mergeset.solve.html.md#module-mergeset.solve)               | The search: from expensive yes/no evaluations to maximal good sets.                                           |
| [`sources`](_autosummary/mergeset.sources.html.md#module-mergeset.sources)           | Change sources: where the candidate changes come from.                                                        |
| [`stacks`](_autosummary/mergeset.stacks.html.md#module-mergeset.stacks)             | Stacked changes: when the candidates are not independent.                                                     |
| [`stats`](_autosummary/mergeset.stats.html.md#module-mergeset.stats)               | Statistics of an evaluation log: the inputs a batching policy needs, measured.                                |
| [`storage`](_autosummary/mergeset.storage.html.md#module-mergeset.storage)           | Where mergeset's artifacts live, and how code reaches them.                                                   |
| [`tiers`](_autosummary/mergeset.tiers.html.md#module-mergeset.tiers)               | Tiered validation: a cheap oracle screens, an expensive one confirms.                                         |
| [`together`](_autosummary/mergeset.together.html.md#module-mergeset.together)         | Several checks at the same time, each in a working copy of its own.                                           |
| [`validation`](_autosummary/mergeset.validation.html.md#module-mergeset.validation)     | Validation functions: does this merged tree actually work?                                                    |


# _autosummary/mergeset.analysis.html.md

# mergeset.analysis

The facade: one call that goes from a repository to a merge plan.

`analyze` is the “simple thing made simple” entry point. It wires together the
pieces — sources, cheap pre-oracles, file-overlap decomposition, the expensive
oracle, the log, the search — with defaults that work out of the box, and every
piece stays replaceable by one keyword argument.

The order of operations is the whole point, because it is the order of *cost*:

1. free: per-change CI status (a red singleton is a conflict of size one);
2. milliseconds: pairwise `git merge-tree` textual conflicts;
3. milliseconds: file-overlap components — independent subproblems;
4. minutes each: the real merge-and-test oracle, only on what is left.

### Module Attributes

| [`HISTORY`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.HISTORY)             | each change's failure prior from the log's history.                               |
|----------------------------------------------------------------------|-----------------------------------------------------------------------------------|
| [`DFLT_RISK_THRESHOLD`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.DFLT_RISK_THRESHOLD) | Failure probability from which a change is worth running alone first (#70).       |
| [`NARROWED_LOG_KEY`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.NARROWED_LOG_KEY)    | The artifact-store key of the narrowed checks' log.                               |
| [`PROBE_LOG_KEY`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.PROBE_LOG_KEY)       | The artifact-store key of the fail-first probes' log (`analyze(fail_first=...)`). |

### Functions

| [`analyze`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.analyze)(repo, changes, \*[, base, validate, ...])   | Find the maximal sets of `changes` that merge and validate on `base`.                    |
|------------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------|
| [`at_tiers`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.at_tiers)(names)                                     | Where, for a reader: nothing for the unnamed tier of an untiered run.                    |
| [`base_failure_of`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.base_failure_of)(evaluate)                           | Run `evaluate` on the base alone (the empty change set).                                 |
| [`direct_conflicts`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.direct_conflicts)(analysis, log, validate, \*)       | Give each conflict found by `log`'s validator its direction (ADR 0046).                  |
| [`files_on_base`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.files_on_base)(repo, base_sha)                       | `(path, changed files) -> whether the base has that file`.                               |
| [`green_ci_changes`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.green_ci_changes)(repo, changes, \*, base, ...)      | The changes whose green forge CI judged the tree this analysis would build.              |
| [`guard_unguarded`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.guard_unguarded)(analysis, log, oracle)              | Run once more, guarded, each recommended set whose PASS carries no guard to rely on.     |
| [`narrowing`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.narrowing)(analysis, validate, \*, log, ...[, ...])  | `(failed evaluation, set) -> a cached oracle running only the failing check`, or `None`. |
| [`note_narrowing`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.note_narrowing)(analysis, \*narrowings, logs)        | Say how many runs checked only the failing tests, replacing what was said before.        |
| [`note_on_guesses`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.note_on_guesses)(pairs)                              | What to say of the guessed pairs of `EvaluationLog.violations_by_weight()`.              |
| [`note_oracle_rewrites`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.note_oracle_rewrites)(analysis, \*[, also])          | Say where a recommended set passes only under tests its changes rewrote.                 |
| [`unmatched_log_notes`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.unmatched_log_notes)(log, \*[, label])               | Say how many rows a pinned log is keeping but not using, and why.                        |
| [`unreadable_log_notes`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.unreadable_log_notes)(log, \*[, label])              | Say how many lines of a log were skipped, when there are any.                            |

### Classes

| [`Analysis`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis)(repo, base, base_sha, changes[, ...])   | Everything a run learned.                                                       |
|---------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------|
| [`Weakening`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Weakening)(changes, paths, judged_alone, tiers)   | Rewritten tests whose base version fails on a set that passes with the rewrite. |

### *class* mergeset.analysis.Analysis(repo, base, base_sha, changes, head_shas=dict(), maximal_sets=list(), conflicts=list(), textual_conflicts=list(), components=list(), files_by_change=dict(), oracle_deltas=dict(), directions=list(), stacks=dict(), merged_through=dict(), weights=dict(), own_weights=dict(), singleton_conflicts=dict(), components_combined=False, aborted_tier=None, aborted_phase=None, unverified_sets=list(), log=None, tier_logs=dict(), narrowed_log=None, resolver_answers=dict(), uncounted_narrowed=0, probing=None, probe_log=None, searches=list(), notes=list(), pre_existing=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Everything a run learned. Every field is derivable from `log` + git.

#### *property* aborted *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

Why a search stopped on an `ERROR`, or `None`.

An abort is not a budget stop (ADR 0017, 0036): the run could not do
what it was asked, and what it reports is only what it had established.

#### aborted_phase *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

the tiers’
results are complete, only that phase’s answer is missing.

* **Type:**
  A phase after the tiers that aborted (`"--must-include"`)

#### aborted_tier *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

The confirm tier whose search aborted, when one did after the screen
finished (`None`: the screen itself aborted, or nothing did).

#### *property* answered *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

the one across the batches
when there was one, whatever the searches before it.

* **Type:**
  Whether the search that gives the answer finished

#### *property* by_id *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Change](_autosummary/mergeset.base.html.md#mergeset.base.Change)]*

Changes keyed by id.

#### components_combined *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

Whether the per-component answers were trusted to combine, or whether a
global search had to verify them. See `analyze(component_local=...)`.

#### directions *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Direction](_autosummary/mergeset.attribution.html.md#mergeset.attribution.Direction)]*

Conflicts whose failing test belongs to one of their changes, with
which way they point (“A’s test fails on B’s code”, ADR 0046).

#### *property* evaluations *: [int](https://docs.python.org/3/builtins/functions.html#int)*

How many expensive evaluations this analysis rests on.

In a tiered run, those of the first tier (`log`); every tier’s count
is [`evaluations_by_tier`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.evaluations_by_tier), which is what the reports show.

Counted from the **log**, which is the source of truth, not from the
search state, which only knows what *this process* ran. Regenerating a
report from a complete log spends nothing, and the search-state number
then reads 0 — so the better the cache worked, the more the archived
report understated the work. A real 18-candidate run that cost 9
evaluations and 344 s reported “0 expensive evaluations spent”.

Rows are counted when they decided something about this candidate set:
a recorded PASS or FAIL (an ERROR established nothing) over a subset of
the changes in play (so an older run’s rows for a different candidate
set in the same log are not claimed as this analysis’s work). The base
check counts — it is an evaluation, and on a real project it is one of
the slowest.

#### *property* evaluations_by_tier *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [int](https://docs.python.org/3/builtins/functions.html#int)]*

[`evaluations`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.evaluations), per tier, cheapest first; empty when untiered.

#### *property* evaluations_this_run *: [int](https://docs.python.org/3/builtins/functions.html#int)*

How many expensive evaluations *this process* spent.

The number a progress display wants — 0 on a re-run is correct here and
misleading in a report. See [`evaluations`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.evaluations).

#### *property* exhausted *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff every component’s search finished rather than hit a budget.

#### head_shas *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

Full head sha of each change, resolved once at the start. Everything that
merges uses these, never the refs, so what is recorded is what was merged.

#### logs_deepest_first()

Every tier’s log by name, or the one log under `""` when not tiered.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)]

#### merge_plan()

One entry per maximal set: what to merge, in what order, what it drops.

This is the deliverable — “merge these, in this order, and you lose these”.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

#### merged_through *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

The `stacks` edges whose child head really contains the parent’s head,
so merging the child brings the parent along. Only these let the oracle
merge a tip alone; any other parent is merged explicitly, or the row
would name a parent head that was never in the tree (#23).

#### *property* narrowed_evaluations *: [int](https://docs.python.org/3/builtins/functions.html#int)*

Evaluations this run that ran only a narrowed check (the failing tests).

Not part of [`evaluations`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.evaluations), which counts full validations.

#### narrowed_log *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[EvaluationLog](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)]* *= None*

The narrowed checks’ own log, when the search narrowed failures to the
failing tests (`analyze(narrow_to_failing=True)`, i2mint/mergeset#72).
Kept apart from `log`: a narrowed PASS is no answer to the full check.
With tiers, one log for all of them, each row pinned to its own check.

#### oracle_deltas *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [OracleDelta](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta)]*

the tests, test configuration and
fixtures it adds, edits or removes (ADR 0043). Empty when the analysis
was run with `oracle_classifier=None`.

* **Type:**
  What each change does to the oracle

#### oracle_guard_of(subset)

The one guard to show for `subset`: the deepest that failed, else the deepest.

`None` when that PASS row carries none, or nothing passed `subset` exactly.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`OracleGuard`](_autosummary/mergeset.base.html.md#mergeset.base.OracleGuard)]

#### oracle_guards_of(subset)

The oracle guard of each tier that passed exactly `subset`, deepest first.

Keyed by tier name (`""` when validation was not tiered); `None` where that
tier’s PASS row carries no guard. A guard speaks only for the tests its own tier
runs, so one that held at a deep tier does not answer for a cheaper one
(ADR 0045, i2mint/mergeset#145).

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`OracleGuard`](_autosummary/mergeset.base.html.md#mergeset.base.OracleGuard)]]

#### own_weights *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

Cost of the change on its own, before the cone is accounted for.

#### parts_of(subset)

What `subset` has in each of the components; itself when there are none.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### *property* pinned_changes *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Change](_autosummary/mergeset.base.html.md#mergeset.base.Change)]*

The changes with `head` replaced by the sha it resolved to.

A branch that moves mid-run must not have its new commits merged under
a row pinned to the old ones; merging the resolved shas rules that out.

#### pre_existing *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Why the base itself failed validation, when it did and the run was asked
to report that (`analyze(base_failure="report")`). `None` otherwise.
A failure here is *pre-existing*: it belongs to the base, no change is
blamed for it, and no culprit search ran (i2mint/mergeset#68).

#### probe_log *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[EvaluationLog](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)]* *= None*

their FAILs steer the search and are never the full
check’s answer, so they are kept apart from `log`.

* **Type:**
  The probes’ own log

#### probing *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[Probing](_autosummary/mergeset.probe.html.md#mergeset.probe.Probing)]* *= None*

What the fail-first probe did (`analyze(fail_first=...)`), when it was on.

#### resolver_answers *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)*

What the resolver did with each conflict this run, shared by every oracle so that
a conflict is paid for once (`git_oracle(answers=)`).

#### singleton_conflicts *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [List](https://docs.python.org/3/library/typing.html#typing.List)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]]*

Changes that will not even merge onto base alone -> conflicting files.

#### *property* suspected_flakes *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Failing sets that passed when run again, over every search (#76).

#### tier_logs *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [EvaluationLog](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)]*

Each tier’s log, cheapest first, when validation was tiered
([`mergeset.analyze_tiered()`](_autosummary/mergeset.html.md#mergeset.analyze_tiered)); `log` is then the first of them.
Empty otherwise. What reports read to show every tier’s work, not only
the screen’s (i2mint/mergeset#29).

#### uncounted_narrowed *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Narrowed runs that a deeper tier’s search did not count against its budget.

#### unguarded_tiers_of(subset)

The tiers whose PASS of `subset` should carry a guard to rely on, and does not.

Such a row was written without one (an older release, or a run with no
classifier), or its guard did not show that it ran the tests: never guarded is
not “guard held”. A guard with nothing to run is neither:
[`note_oracle_rewrites()`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.note_oracle_rewrites) says that one. `[""]` for the one log of an
untiered run, and when nothing passed `subset` exactly.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### unverified_sets *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Sets reported without ever having been evaluated as a whole. Empty is the
normal case. See [`merge_plan()`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.merge_plan)’s `verified` and ADR 0025.

#### weakenings_of(subset)

What the guards of every tier that passed `subset` found, once each.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Weakening`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Weakening)]

#### weights *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

Cost of dropping each change *including its descendant cone*.

### mergeset.analysis.DFLT_RISK_THRESHOLD *= 0.3*

Failure probability from which a change is worth running alone first (#70).

### mergeset.analysis.HISTORY *= 'history'*

each change’s failure prior from the log’s history.

* **Type:**
  `analyze(risk=HISTORY)`

### mergeset.analysis.NARROWED_LOG_KEY *= 'narrowed-checks'*

The artifact-store key of the narrowed checks’ log. Not a valid tier name
(tiers are identifiers), so it cannot collide with one.

### mergeset.analysis.PROBE_LOG_KEY *= 'fail-first-probes'*

The artifact-store key of the fail-first probes’ log (`analyze(fail_first=...)`).

### *class* mergeset.analysis.Weakening(changes, paths, judged_alone, tiers)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Rewritten tests whose base version fails on a set that passes with the rewrite.

#### changes *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

The rewriting changes; the failure is of one of them when it names no file.

#### judged_alone *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

Whether that version is known to pass on the rewriting change’s own code.

#### paths *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

The paths whose base version was put back.

#### tiers *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

The tiers that found it, deepest first; `("",)` when not tiered.

### mergeset.analysis.analyze(repo, changes, \*, base=None, validate=None, resolver=None, log=None, log_path=None, trust_unpinned=None, artifacts=None, weight=None, pairwise_preoracle=None, decompose=True, batch_size=None, failure_rate=None, component_local=None, use_ci_status=True, trust_green_ci=False, check_base=True, base_failure='raise', narrow_to_failing=False, narrowed_log=None, shrink=<function quickxplain>, split_failures=None, risk=None, risk_threshold=0.3, fail_first=None, history=None, confirm_conflicts=True, max_evaluations=None, max_seconds=None, max_sets=None, at_once=1, worktree_root=None, reuse_worktree=None, oracle_classifier=<function default_oracle_classifier>, on_event=None)

Find the maximal sets of `changes` that merge and validate on `base`.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Path to the git repository.
  * **changes** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]) – Candidate changes (see [`mergeset.sources`](_autosummary/mergeset.sources.html.md#module-mergeset.sources)).
  * **base** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – What to merge onto. Default: the merge base of every change’s own
    base, which is the only choice that is fair to all of them.
  * **validate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]]) – `worktree -> ValidationOutcome`; default is a fail-fast
    pytest run. Pass `merge_only_validation()` for a free first pass.
  * **resolver** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – Optional AI-assisted conflict resolver (results are flagged).
  * **artifacts** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)]]) – The artifact stores, as a `{kind: MutableMapping}` mall (see
    [`mergeset.storage.artifact_mall()`](_autosummary/mergeset.storage.html.md#mergeset.storage.artifact_mall)). This is the storage seam:
    pass a mall over S3 and the evaluation log goes to S3 with no other
    change. Default: local files under `~/.local/share/mergeset/`.
  * **log_path** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The evaluation log — the single source of truth. Defaults
    to `<artifact root>/evaluations/<repo-slug>.jsonl` (see
    [`mergeset.storage`](_autosummary/mergeset.storage.html.md#module-mergeset.storage)), *outside* the analysed repository. Reusing
    an existing one makes a re-run nearly free. Only rows evaluated
    against the same base and heads, by the same validator, are reused
    (see ADR 0028 and [`mergeset.validation.fingerprint_of()`](_autosummary/mergeset.validation.html.md#mergeset.validation.fingerprint_of)).
  * **trust_unpinned** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]) – Reuse log rows written before rows recorded their
    commits or their validator (an old log). Default: the log’s own
    setting, which is off. Only when neither the heads nor the
    validator have changed since those rows were written.
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `Change -> cost of dropping it`; default is size-based.
  * **pairwise_preoracle** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]) – Use `git merge-tree` to find textual conflicts for
    free before spending any evaluation, and exclude them. `None` (the
    default) means on, unless a `resolver` is given: those conflicts
    are what it is for, so each is offered to it once, up front, and
    only the ones it declines are excluded (ADRs 0034, 0042). Pass
    `True` to exclude them all even then, `False` to skip the
    pre-oracle.
  * **decompose** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Use file-overlap components to find conflicts cheaply. The
    components are always searched first, because a conflict found
    inside a small component is a conflict found for a fraction of the
    price; whether their answers are then *trusted* to combine is
    `component_local`.
  * **component_local** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]) – Assert that the validator cannot see across
    components — i.e. that two changes touching disjoint files can never
    fail together. True for a merge-only or per-file validator; **false
    for any whole-repo test run**, which can fail on generated
    artifacts, barrel exports, snapshots, type checks or project-wide
    lint that no changed-file overlap predicts. When false (the
    default), the combined result is verified by a global search seeded
    with every conflict the components found. `None` (the default)
    asks the validator: one may set `validate.component_local = True`
    to declare it, as [`merge_only_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.merge_only_validation)
    does.
  * **check_base** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Evaluate the base commit on its own before anything else, so
    a broken base or a misconfigured validator is a refusal rather than
    15 confident failures.
  * **base_failure** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – What to do when the base fails its own check: `"raise"`
    (default) refuses with an error; `"report"` returns an analysis
    with [`Analysis.pre_existing`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.pre_existing) set, blames no change, runs no
    culprit search, and leaves the base row in the evaluation log
    (i2mint/mergeset#68).
  * **confirm_conflicts** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Run each minimal conflict once more, for real
    (never from the log), before recording it (i2mint/mergeset#76).
    Under monotone validation only a FAIL can be a flake, and only a
    failure that decides something (the conflict that drops a change)
    matters, so this costs one run per conflict where retrying every
    failure ([`flake_tolerant()`](_autosummary/mergeset.validation.html.md#mergeset.validation.flake_tolerant), kept for
    whole-run paranoia) runs every genuine failure twice. A conflict
    that does not reproduce is not recorded: it is listed in
    [`Analysis.suspected_flakes`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.suspected_flakes), noted, and its failing set is
    searched again. `False` records a conflict on its first failure.
  * **narrow_to_failing** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Once a set fails, shrink it to a conflict with
    only the check that reproduces that failure (the failing tests;
    the stages up to the failing one), when the validator can narrow
    itself ([`narrowed_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.narrowed_validation)). Each
    narrowed check is first run on the base (a test that fails alone
    is no culprit test); the conflict it finds is confirmed with the
    full validator before it is recorded, and the recommended sets are
    always full validations. Narrowed verdicts go to their own log
    ([`Analysis.narrowed_log`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.narrowed_log)). A narrowed run that fails with
    *other* tests is a failure, never a pass, and is noted
    (i2mint/mergeset#72).
  * **narrowed_log** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)]) – Where narrowed verdicts are kept. Default: beside the
    evaluation log, or in memory when `log` is given.
  * **batch_size** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`int`](https://docs.python.org/3/builtins/functions.html#int), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Search at most this many changes together, then validate
    the batches’ answers as a whole (i2mint/mergeset#73). `None`
    (default) does not split. `'auto'` takes about
    `1/sqrt(failure_rate)`, one at a time past the break-even, and leaves a
    component whole below 5% or while at most one of its changes is expected to
    fail ([`mergeset.batching.batch_size_for()`](_autosummary/mergeset.batching.html.md#mergeset.batching.batch_size_for)). Components are searched apart
    either way, unless `decompose=False`. A stack is never cut.
  * **failure_rate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – How often one change breaks the integration, for
    `batch_size='auto'`. Default: what the log has measured
    for this validator ([`mergeset.stats.log_statistics()`](_autosummary/mergeset.stats.html.md#mergeset.stats.log_statistics)); under
    `mergeset.batching.MIN_CHANGES_MEASURED` changes, no split.
    When split, `max_evaluations` and `max_seconds` are shared by
    the batches and the final check.
  * **shrink** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]) – `(evaluate, candidates) -> a minimal conflict`: how a
    failing set is narrowed, or the name of one in
    `mergeset.solve.SHRINKS`. Default
    [`quickxplain()`](_autosummary/mergeset.solve.html.md#mergeset.solve.quickxplain); `'halve'`
    ([`halve_first()`](_autosummary/mergeset.solve.html.md#mergeset.solve.halve_first)) bisects the failing set as a
    merge queue does, and leaves QuickXplain only the failures that need
    both halves (i2mint/mergeset#74). With a `risk`, any shrink splits
    the riskiest changes into the first half
    ([`ordered()`](_autosummary/mergeset.solve.html.md#mergeset.solve.ordered)). With tiers, it is the screen’s.
  * **split_failures** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), `Split`]]) – Once two changes were found failing on their own, look for the
    others all at once, by group testing the next failing set
    ([`split_culprits()`](_autosummary/mergeset.solve.html.md#mergeset.solve.split_culprits)), instead of one conflict at a
    time (i2mint/mergeset#127). About 20% fewer runs when 30 changes are
    searched together and a fifth are broken; no gain when they are searched
    in small groups (`decompose`, `batch_size`) or few are broken. What it
    saves is failing runs, so the default (`None`) is on, but off when
    `fail_first` makes those cheap. Not split: a failure with a clue to
    follow (`narrow_to_failing`, or, except in a deeper tier, output that
    names suspects), and a set with a change that rewrites tests. Splitting
    runs more changes without the others, so one that passes only beside a
    change it needs is reported as failing alone more often than one at a
    time: stack such changes, or give `False`. A callable replaces
    `split_culprits` and is called like it (with `risk=` too, when there
    is a `risk`). With tiers, it is every tier’s. With `at_once`, on is
    [`two_round_split()`](_autosummary/mergeset.solve.html.md#mergeset.solve.two_round_split): each of its two rounds runs as
    batches of `at_once` sets, for fewer waits and more runs (so under
    `max_evaluations` it may resolve less); give `split_culprits` to
    split one set at a time.
  * **risk** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `change -> probability that it breaks the integration` (not
    `weight`, which is the cost of dropping it). Changes at or above
    `risk_threshold` are run alone before the search, riskiest first,
    so a bad one is excluded at the price of one run instead of a
    culprit search (i2mint/mergeset#75). Pays when risks differ a lot.
    One that fails alone is excluded, even if it would pass beside a
    change it needs: leave such changes out of `risk`, or stack them.
    `'history'`: the failure prior the log’s history gives each
    change ([`mergeset.history.FailureHistory.change_risk()`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory.change_risk)).
    Default: no change is singled out.
  * **fail_first** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`FailFirst`](_autosummary/mergeset.history.html.md#mergeset.history.FailFirst)]) – Before each set’s full validation, run the tests and files
    the failure history predicts for it, through the validator’s
    `rerun` ([`mergeset.probe`](_autosummary/mergeset.probe.html.md#module-mergeset.probe)): a set that fails them fails in
    the time of those tests, not of the whole validation; a set that
    passes them is validated in full. `True` for the defaults, or a
    [`FailFirst`](_autosummary/mergeset.history.html.md#mergeset.history.FailFirst) to tune them. Needs a
    validator that can rerun some of its checks (pytest, a command with
    a `narrow` template, a staged validator with a `narrow` stage);
    otherwise a note says so and nothing changes. A probe only steers
    the search: its FAILs are kept in their own log (never the full
    check’s), and every conflict is confirmed by the full check, or
    named in a `NOT CONFIRMED` note when the budget ran out first. A set
    caught by a probe counts as one evaluation against
    `max_evaluations` (probe runs are reported apart, in
    [`Analysis.probing`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.probing)); `max_seconds` sees every run. Off,
    with a note, when a `resolver` is in use.
  * **history** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`FailureHistory`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory)]) – The [`FailureHistory`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory) that
    `fail_first` and `risk='history'` read. Default: every row of
    the log, whatever base, heads or validator it was about.
  * **use_ci_status** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Treat a change whose own CI is red as a size-1 conflict.
  * **trust_green_ci** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`Collection`](https://docs.python.org/3/library/typing.html#typing.Collection)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – Also take a change’s green CI as a PASS of that change
    alone, so the search never pays to run it
    (i2mint/mergeset#78). Off by default: turn it on only when the
    forge’s CI checks everything `validate` checks. Pass the names of
    the checks that must have succeeded, so that a green run of some
    other check (a labeler, a preview) is not taken for the tests.
    Even then the verdict is taken only when it is about the very tree
    this run would build (see [`green_ci_changes()`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.green_ci_changes)), is never
    written to the log, yields to any row the log holds, and a set
    recommended on it alone is run once for real.
  * **max_evaluations** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets; partial results are
    always returned. Narrowed runs count against them.
  * **max_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Budgets; partial results are
    always returned. Narrowed runs count against them.
  * **max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets; partial results are
    always returned. Narrowed runs count against them.
  * **at_once** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many sets may be validated at the same time, each in a
    worktree of its own. While a failure is shrunk to a conflict, the sets
    that may be needed next are run together: fewer waits, more runs, the
    same conflict (a budget may end on runs that were not needed). It helps
    most with `decompose=False`. The search for the other changes that fail
    on their own (`split_failures`) runs its rounds together too;
    everything else still runs one at a time. Default 1, since only you know
    that two runs of `validate` do not disturb each other (a port, a
    database, the machine’s memory). `validate` and `on_event` are then
    called from several threads, and an interrupt waits for a `validate` that starts its
    programs other than through [`mergeset.validation.run_tree()`](_autosummary/mergeset.validation.html.md#mergeset.validation.run_tree). One at a
    time in any case, with a note, with `reuse_worktree`, a `resolver` or
    `fail_first`.
  * **reuse_worktree** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Reuse one worktree for every evaluation instead of a
    fresh one, so an expensive setup step (`npm install`, a build
    cache) is paid once rather than per evaluation. Pair it with
    [`mergeset.validation.staged_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.staged_validation).
  * **oracle_classifier** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – `path -> 'test' | 'config' | 'fixture' | None`:
    which files are the oracle. Each change’s diff is classified into
    the tests it adds, edits and removes ([`Analysis.oracle_deltas`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.oracle_deltas)),
    and that delta is used three ways: no PASS is inferred for a
    subset that leaves out a change which edits or removes tests; a
    passing set holding such a change is also run with the base’s
    version of them (`Evaluation.oracle_guard`); a conflict whose
    failing test one change brought is reported with its direction
    ([`Analysis.directions`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.directions)). See ADRs 0043-0046. Default: the
    common runners’ discovery rules
    ([`mergeset.oracle_delta.default_oracle_classifier()`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.default_oracle_classifier)). `None`
    turns all of it off: one oracle for every set, as before.
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event, payload)` progress callback.
* **Return type:**
  [`Analysis`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis)
* **Returns:**
  An [`Analysis`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis).

### mergeset.analysis.at_tiers(names)

Where, for a reader: nothing for the unnamed tier of an untiered run.

```pycon
>>> at_tiers([""]), at_tiers(["deep", "unit"])
('', ' at tier `deep`, `unit`')
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.analysis.base_failure_of(evaluate)

Run `evaluate` on the base alone (the empty change set).

Returns `None` when the base passes, otherwise the most specific detail
of why it does not: that failure is *pre-existing*, the base’s, never a
change’s. The row lands in the evaluation log like any other. This is the
base check [`analyze()`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.analyze) makes, callable on its own (i2mint/mergeset#68).

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.analysis.direct_conflicts(analysis, log, validate, `*`, worktree_root=None, reuse_worktree=None)

Give each conflict found by `log`’s validator its direction (ADR 0046).

A conflict whose failing tests belong to one change’s oracle delta reads
“A’s test fails on B’s code”. A’s version of those tests is then run on
base+B and, if it fails there, on the base, so the report can say whether
B breaks it, or the test needs A’s own code. At most two checks
per directed conflict, narrowed where the validator can, each followed by a full run
when the narrowed one does not show what it ran; the base run is shared by conflicts with the same
owner and tests. Appended to [`Analysis.directions`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis.directions) and returned.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Direction`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.Direction)]

### mergeset.analysis.files_on_base(repo, base_sha)

`(path, changed files) -> whether the base has that file`.

`path` as a runner prints it, which may be from a package’s directory. The file a
change names in full is that very file; else any file of the base that ends so counts.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`bool`](https://docs.python.org/3/builtins/functions.html#bool)]

### mergeset.analysis.green_ci_changes(repo, changes, `*`, base, base_sha, head_shas, skip=frozenset({}), required=())

The changes whose green forge CI judged the tree this analysis would build.

All of these must hold: `meta['ci_green']`, with every check named in
`required` among `meta['ci_succeeded']`; the CI ran on the head being
merged (`meta['head_sha']`) for this base branch (ADR 0016) and this base
commit (`meta['base_sha']`, which a local ref that was not fetched does
not match); and the head already contains `base_sha`, so merging it alone
gives exactly the head’s tree. `skip` leaves out changes that need a run
of their own anyway (stacked ones, and those that rewrite tests, ADR 0045).

* **Return type:**
  [`FrozenSet`](https://docs.python.org/3/library/typing.html#typing.FrozenSet)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.analysis.guard_unguarded(analysis, log, oracle)

Run once more, guarded, each recommended set whose PASS carries no guard to rely on.

A row written without the guard (an older release, a run with
`oracle_classifier=None`) still matches the pins, so the cache answers
with it and the guard never runs. Re-running the set through the
uncached `oracle` records a guarded row, which answers from then on.
So does a row whose guard held without showing that it ran the restored tests
(`OracleGuard.shown`), as every row did before that was asked.
One run per such plan, once. Returns the sets re-run.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.analysis.narrowing(analysis, validate, `*`, log, oracle, pins, checker='the validator', on_base=None)

`(failed evaluation, set) -> a cached oracle running only the failing check`, or `None`.

One cached oracle per distinct narrowed check, answered from its own
pinned view of `log`; `checker` names the validator in notes; `on_base` says whether
the base has a file ([`files_on_base()`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.files_on_base)). The search decides whether
to use it (it must fail on the set and pass on the base, both counted
against the budget) and confirms what it finds with the full check; see
[`mergeset.solve.find_maximal_good_sets()`](_autosummary/mergeset.solve.html.md#mergeset.solve.find_maximal_good_sets).

A narrowed check with no fingerprint is never used: its verdicts could not
be told apart from another narrowed check’s in the log.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)]]

### mergeset.analysis.note_narrowing(analysis, \*narrowings, logs)

Say how many runs checked only the failing tests, replacing what was said before.

`narrowings`: what [`narrowing()`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.narrowing) made, for the failures it left uncounted.
`logs`: of the full checks, which say what conflicts they confirmed.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.analysis.note_on_guesses(pairs)

What to say of the guessed pairs of `EvaluationLog.violations_by_weight()`.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.analysis.note_oracle_rewrites(analysis, `*`, also=())

Say where a recommended set passes only under tests its changes rewrote.

Two notes, both about the maximal sets, at every tier: a set whose oracle guard
failed (ADR 0045), and a set that passes while a subset of it failed and the
difference rewrites tests (ADR 0044), which the closure no longer calls a
monotonicity violation. `also` are sets recommended beside the maximal ones;
they have no plan to carry a flag, so an unchecked one is said here too.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.analysis.unmatched_log_notes(log, `*`, label='')

Say how many rows a pinned log is keeping but not using, and why.

Rows about other commits are never dropped, and never silently ignored
either: a re-run that is suddenly slow should say it is because heads moved.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.analysis.unreadable_log_notes(log, `*`, label='')

Say how many lines of a log were skipped, when there are any.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]


# _autosummary/mergeset.attribution.html.md

# mergeset.attribution

From a failure to the changes that probably caused it.

When a set fails, the expensive information has already been paid for: the
runner said *what* failed. Turning that into “which of these changes did it”
saves the conflict-shrinking step several oracle calls, and on real failures it
lands directly on the culprit.

Three signals, in increasing order of how much they prove:

1. **Paths in the failure block.** Every path a failure mentions, not only the
   failing test’s own file — a stack trace’s actionable frame is usually a
   *source* file, and when a suite fails to load there are no test ids at all.
2. **The changes that touched those paths.** File-level attribution, the obvious
   move, and by itself frequently wrong: a drift test added by one change fails
   because of what a *different* change did to the sources it derives from.
3. **Identifiers named in the failure.** When the output quotes symbols — an
   assertion diff, an undefined name, a missing export — matching those against
   each candidate’s diff finds the change that introduced them even when it
   shares no file with the failing test. This is the only signal that gets that
   drift case right.

Everything here is a *hint*. A wrong hint costs the search one wasted check and
then it falls back to unguided shrinking; it never decides a verdict.

Once a conflict is found, one more question is cheap to ask: **which way does
it point?** When the failing test is one a change brought (it is in that
change’s oracle delta, [`mergeset.oracle_delta`](_autosummary/mergeset.oracle_delta.html.md#module-mergeset.oracle_delta)), the conflict reads “A’s
test fails on B’s code”. That alone does not say who should move: A’s test may
catch a real defect in B, or encode an assumption B legitimately changed. So A’s
test is also run on base+B and on the base ([`probe_direction()`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.probe_direction)), which says
whether B breaks it or the test needs A’s own code. It is reported as an
interaction to decide, never as a verdict on who is wrong (ADR 0046).

### Functions

| [`direction_of`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.direction_of)(conflict, outcome, own_tests)     | The direction of `conflict`, when its failing tests belong to one change.                                          |
|-------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------|
| [`failure_text`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.failure_text)(outcome)                          | Everything a validation outcome said, as one blob to mine.                                                         |
| [`git_diff_reader`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.git_diff_reader)(repo, base, heads)             | A `diff_of` for [`suspects()`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.suspects), reading (and caching) real git diffs. |
| [`identifiers_in`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.identifiers_in)(text)                           | Camel/Pascal-case identifiers named in the failure output.                                                         |
| [`paths_in`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.paths_in)(text)                                 | Every source-looking path mentioned, vendor directories excluded.                                                  |
| [`probe_direction`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.probe_direction)(direction, run)                | `direction` with the owner's tests run on base+others and on the base.                                             |
| [`suspects`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.suspects)(outcome, \*, files_by_change, within) | Changes the failure points at, or an empty set when it points nowhere.                                             |

### Classes

| [`Direction`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.Direction)(owner, others, tests[, on_others, ...])   | A conflict whose failing test belongs to one of its changes.   |
|------------------------------------------------------------------------------------------------------|----------------------------------------------------------------|

### *class* mergeset.attribution.Direction(owner, others, tests, on_others=None, on_base=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A conflict whose failing test belongs to one of its changes.

`owner`’s tests (`tests`, in its oracle delta) fail on `others`’
code. `on_others` and `on_base` say what the owner’s tests did on
base+others and on the base, without the owner’s code (`None`: not run).

```pycon
>>> d = Direction('a', frozenset('b'), ('tests/test_a.py',), on_others=False, on_base=True)
>>> d.finding
'breaks'
>>> print(d.reading)
a's test fails on b's code: it passes on the base and fails on base+b, so b changes what it checks. An interaction to decide, not a verdict on who is wrong.
```

#### *property* finding *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)*

`'breaks'`, `'meet'`, `'needs-owner'` or `'unprobed'`.

- `breaks`: the test passes on the base and fails on the others’
  code alone: the others change what it checks.
- `meet`: it passes on the others’ code alone, so it fails only
  where the owner’s code and theirs meet.
- `needs-owner`: it fails on the base too (it tests the owner’s new
  code), so base+others cannot say whether they break it.

#### *property* reading *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)*

The finding, as one sentence a report can print.

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### mergeset.attribution.direction_of(conflict, outcome, own_tests)

The direction of `conflict`, when its failing tests belong to one change.

`own_tests`: change id -> the test files whose merged version is that
change’s ([`mergeset.oracle_delta.OracleDelta.own_tests`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta.own_tests)). `None`
when the conflict has one change, the failure names no file, or the failing
files belong to no change or to several.

```pycon
>>> out = ValidationOutcome(False, failing_tests=['tests/test_a.py::test_x'])
>>> direction_of(frozenset('ab'), out, {'a': ['tests/test_a.py'], 'b': []}).owner
'a'
>>> direction_of(frozenset('ab'), out, {'a': [], 'b': []}) is None
True
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Direction`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.Direction)]

### mergeset.attribution.failure_text(outcome)

Everything a validation outcome said, as one blob to mine.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.attribution.git_diff_reader(repo, base, heads)

A `diff_of` for [`suspects()`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.suspects), reading (and caching) real git diffs.

### mergeset.attribution.identifiers_in(text)

Camel/Pascal-case identifiers named in the failure output.

```pycon
>>> identifiers_in('+ "pointColorSeeds": { "$ref": "AxisDirectionType" }')
['pointColorSeeds', 'AxisDirectionType']
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.attribution.paths_in(text)

Every source-looking path mentioned, vendor directories excluded.

```pycon
>>> paths_in('FAIL tests/unit/a.test.ts [ tests/unit/a.test.ts ]')
['tests/unit/a.test.ts']
>>> paths_in(' at Module.x node_modules/zod/util.js:15 then src/schemas.ts:89:4')
['src/schemas.ts']
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.attribution.probe_direction(direction, run)

`direction` with the owner’s tests run on base+others and on the base.

`run(change ids)` merges those changes onto the base, puts the owner’s
version of its tests in the tree, and runs them (`None`: could not run).

```pycon
>>> d = Direction('a', frozenset('b'), ('tests/test_a.py',))
>>> probe_direction(d, lambda ids: ValidationOutcome(ok=not ids)).finding
'breaks'
```

* **Return type:**
  [`Direction`](_autosummary/mergeset.attribution.html.md#mergeset.attribution.Direction)

### mergeset.attribution.suspects(outcome, `*`, files_by_change, within, diff_of=None)

Changes the failure points at, or an empty set when it points nowhere.

* **Parameters:**
  * **outcome** ([`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)) – The failed validation, with whatever the runner printed.
  * **files_by_change** ([`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – Which files each change touched.
  * **within** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Only these changes are candidates (the set being evaluated).
  * **diff_of** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – `change id -> its diff text`. Optional but valuable: it is
    what enables identifier matching, the only signal that attributes a
    failure to a change sharing no file with the failing test.
* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)
* **Returns:**
  A strict, non-empty subset of `within`, or `frozenset()` when the
  evidence is absent, useless, or implicates everything (in which case it
  has told us nothing and blind shrinking is the honest fallback).

```pycon
>>> out = ValidationOutcome(ok=False, failing_tests=['tests/a.test.ts::x'])
>>> set(suspects(out, files_by_change={'p1': ['tests/a.test.ts'], 'p2': ['b.ts']},
...              within=['p1', 'p2']))
{'p1'}
```


# _autosummary/mergeset.base.html.md

# mergeset.base

Core data structures and vocabulary of `mergeset`.

The unit of work is a **change**: a commit range `base..head`. Branches, pull
requests and explicit commit lists are merely *sources* that produce changes
(see [`mergeset.sources`](_autosummary/mergeset.sources.html.md#module-mergeset.sources)). Everything downstream — the evaluation log, the
solver, the report — speaks only of changes, identified by their string `id`.

A **change set** is a `frozenset` of change ids. Sets are the atoms the solver
reasons about; they are serialized as sorted lists so the JSONL log is stable
and diffable.

### Module Attributes

| [`Verdict`](_autosummary/mergeset.base.html.md#mergeset.base.Verdict)(\*values)   | Outcome of evaluating a change set: `PASS`, `FAIL`, `ERROR` (the evaluation itself broke; carries no monotone information), `SKIPPED` (budget exhausted).                                                              |
|----------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`UNKNOWN_FINGERPRINT`](_autosummary/mergeset.base.html.md#mergeset.base.UNKNOWN_FINGERPRINT) | that is what rows written before fingerprints existed read back as, and the migration switch (`trust_unpinned`) must not adopt today's rows from an unknown validator as if they were old rows from a known one (#32). |
| [`NO_RESOLVER`](_autosummary/mergeset.base.html.md#mergeset.base.NO_RESOLVER)         | What a row records as its resolver when conflicts were left unresolved (i2mint/mergeset#34).                                                                                                                           |
| [`MergeFn`](_autosummary/mergeset.base.html.md#mergeset.base.MergeFn)             | (changes to merge, in order) -> outcome + a tree to validate.                                                                                                                                                          |
| [`ValidateFn`](_autosummary/mergeset.base.html.md#mergeset.base.ValidateFn)          | (path to a merged worktree) -> outcome.                                                                                                                                                                                |

### Functions

| [`change_set`](_autosummary/mergeset.base.html.md#mergeset.base.change_set)(ids)   | Normalize any iterable of change ids into a `frozenset`.   |
|--------------------------------------------------------------------|------------------------------------------------------------|
| [`set_key`](_autosummary/mergeset.base.html.md#mergeset.base.set_key)(ids)      | A stable, hashable, JSON-friendly key for a change set.    |

### Classes

| [`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)(id, head, base[, source, weight, meta])   | One candidate change: everything between `base` and `head`.              |
|---------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------|
| [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)(subset, verdict[, stage, merge, ...]) | One row of the evaluation log — the single source of truth.              |
| [`Evaluator`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluator)(\*args, \*\*kwargs)                    | Callable that decides whether a change set is good.                      |
| [`MergeOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.MergeOutcome)(ok[, reason, ...])                  | Result of merging a change set onto its base.                            |
| [`OracleGuard`](_autosummary/mergeset.base.html.md#mergeset.base.OracleGuard)([restored, skipped, ok, ...])        | The base's version of rewritten tests, run on a merged tree that passed. |
| [`Stage`](_autosummary/mergeset.base.html.md#mergeset.base.Stage)(\*values)                                  | Where an evaluation ended.                                               |
| [`StageRun`](_autosummary/mergeset.base.html.md#mergeset.base.StageRun)(name[, duration, returncode, ...])      | What one stage of a staged validation did, and what it cost.             |
| [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)(ok[, failing_tests, ...])      | Result of validating a merged tree.                                      |

### Exceptions

| [`CapabilityError`](_autosummary/mergeset.base.html.md#mergeset.base.CapabilityError)                                  | A required external capability is missing; the message says how to fix it.   |
|---------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------|
| [`EvaluationAborted`](_autosummary/mergeset.base.html.md#mergeset.base.EvaluationAborted)(why[, conflicts, best_so_far]) | An evaluation could not be performed (`Verdict.ERROR`, ADR 0017).            |
| [`MergesetError`](_autosummary/mergeset.base.html.md#mergeset.base.MergesetError)                                    | Base class for errors this package raises deliberately.                      |

### *exception* mergeset.base.CapabilityError

Bases: [`MergesetError`](_autosummary/mergeset.base.html.md#mergeset.base.MergesetError)

A required external capability is missing; the message says how to fix it.

### *class* mergeset.base.Change(id, head, base, source='branch', weight=None, meta=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One candidate change: everything between `base` and `head`.

* **Parameters:**
  * **id** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Short stable identifier, used everywhere else (log, report, CLI).
  * **head** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Commit-ish holding the change (branch name, sha, PR head).
  * **base** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Commit-ish the change is measured against.
  * **source** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Which source produced it (`'branch'`, `'pr'`, `'commit'`).
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Cost of *dropping* this change. The solver drops the cheapest
    changes it can when it must drop something, so a high weight means
    “keep me”. `None` means “let the weighting policy decide”.
  * **meta** ([`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]) – Source-specific extras (PR number, author, CI status, draft flag…).

```pycon
>>> c = Change(id='fix-a', head='origin/fix-a', base='origin/main')
>>> c.id, c.source
('fix-a', 'branch')
```

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](_autosummary/mergeset.base.html.md#mergeset.base.Change.to_jdict).

* **Return type:**
  [`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)

#### to_jdict()

JSON-able view of the change.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

#### with_weight(weight)

A copy of this change carrying `weight`.

* **Return type:**
  [`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)

### *class* mergeset.base.Evaluation(subset, verdict, stage=None, merge=None, validation=None, duration=0.0, at=None, note='', base_sha=None, heads=dict(), validator=None, resolver=None, oracle_guard=None, guessed=False, cached=False)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One row of the evaluation log — the single source of truth.

Everything else (conflict set, known-good/known-bad closure, merge plan,
reports) is *derived* from a sequence of these and is re-derivable.

A row is about the commits that were actually merged, not about the ids:
`base_sha` and `heads` (change id -> head sha) pin it to them, so a row
written before a branch was rewritten is never mistaken for an answer about
the rewritten branch (i2mint/mergeset#23). Rows written before pinning
existed carry neither and read back as *unpinned*; see
[`mergeset.log.EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog). `validator` pins it to what was run
on that tree, the same way (i2mint/mergeset#32): the same commits under a
different test command are a different question.

#### base_sha *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Full sha of the base the set was merged onto. `None` on unpinned rows.

#### cached *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

True when this came from the log rather than from a real run. Not
serialized: it is a fact about *this* lookup, not about the evaluation.

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation.to_jdict).

* **Return type:**
  [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)

#### guessed *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

True on the failure of a set run only because the search might have asked for it
next (`at_once`). Nobody ran it again, so it speaks for this very set and not for
larger ones, and it is run again before a conflict is made of it.

#### heads *: [Mapping](https://docs.python.org/3/library/typing.html#typing.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

Full head sha of each change in `subset` when it was evaluated.

#### *property* merge_dependent *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff how conflicts were resolved decided this row’s outcome.

An assisted merge exists only because a resolver resolved it; a
textual conflict stands only because none did. A clean merge is the
same tree whatever the resolver, so its verdict answers any of them.

```pycon
>>> Evaluation(frozenset('a'), Verdict.PASS).merge_dependent
False
>>> Evaluation(frozenset('a'), Verdict.PASS,
...            merge=MergeOutcome(True, assisted=True)).merge_dependent
True
>>> Evaluation(frozenset('ab'), Verdict.FAIL,
...            merge=MergeOutcome(False, 'conflict')).merge_dependent
True
```

#### *property* ok *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff the set evaluated as good.

#### oracle_guard *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[OracleGuard](_autosummary/mergeset.base.html.md#mergeset.base.OracleGuard)]* *= None*

The base’s version of the tests this set’s changes rewrote, run on the
merged tree after it passed (ADR 0045). `None` when nothing was
rewritten, the set failed, or the row predates the guard.

#### *property* pinned *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff the row records which commits it was evaluated against.

#### resolver *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Fingerprint of how conflicts were resolved when the set was merged
([`NO_RESOLVER`](_autosummary/mergeset.base.html.md#mergeset.base.NO_RESOLVER), or [`mergeset.oracle.resolver_fingerprint_of()`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.resolver_fingerprint_of)).
`None` on rows written before i2mint/mergeset#34. It matters only on a
row whose outcome the resolver decided: see [`merge_dependent`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation.merge_dependent).

#### *property* suspects *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

The changes a failed merge names, which the search shrinks within first.

A textual merge failure stops at the change it choked on: `merge.order`
holds the changes merged up to it. The generic search (`culpa`) reads this
attribute from any outcome that has it.

#### to_jdict()

JSON-able view; `subset` becomes a sorted list.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

#### *property* unresolved_conflict *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff the row is a textual conflict that no resolver resolved.

#### validator *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Fingerprint of the validator that judged the tree (see
[`mergeset.validation.fingerprint_of()`](_autosummary/mergeset.validation.html.md#mergeset.validation.fingerprint_of)). `None` on rows written
before fingerprints, and on rows judged by a validator that has none.

### *exception* mergeset.base.EvaluationAborted(why, conflicts=(), best_so_far=None)

Bases: [`MergesetError`](_autosummary/mergeset.base.html.md#mergeset.base.MergesetError)

An evaluation could not be performed (`Verdict.ERROR`, ADR 0017).

Raised by searches that return a plain answer and so have no room to say
“unfinished” (`best_set_including`): returning `None` there would read
as a finding (“no set keeps X”) when the experiment never ran. `why` is
the evaluation’s note; `conflicts` are the (sound) conflicts established
before it.

#### best_so_far

A set that was validated before the abort (and keeps what was asked),
not proven the heaviest; `None` when there is none.

### *class* mergeset.base.Evaluator(\*args, \*\*kwargs)

Bases: [`Protocol`](https://docs.python.org/3/library/typing.html#typing.Protocol)

Callable that decides whether a change set is good.

This is *the* expensive seam: one call is typically a merge plus a test run.

### mergeset.base.MergeFn

(changes to merge, in order) -> outcome + a tree to validate.

* **Type:**
  A merge function

alias of `Callable`[[…], [`MergeOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.MergeOutcome)]

### *class* mergeset.base.MergeOutcome(ok, reason='conflict', conflicting_files=(), assisted=False, assist_diff=None, order=(), detail='', resolved_commit=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Result of merging a change set onto its base.

`reason` is load-bearing. “These changes conflict with each other” and “we
could not run the experiment” are completely different facts, and conflating
them is how a run reports *0 of 15 mergeable, complete* with total
confidence when the real problem was a bad worktree path. Only
`reason == 'conflict'` may ever enter the conflict set; an `'error'`
aborts, because a set that was never tested has told us nothing.

#### reason *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)* *= 'conflict'*

`'conflict'` (a real textual conflict) or `'error'` (the merge could
not be attempted: bad path, missing ref, unusable worktree).

#### resolved_commit *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

base plus every head,
conflicts resolved. A deeper tier checks this commit out instead of
asking the resolver again (i2mint/mergeset#30). Not in [`to_jdict()`](_autosummary/mergeset.base.html.md#mergeset.base.MergeOutcome.to_jdict):
[`Evaluation.to_jdict()`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation.to_jdict) stores it beside `merge`, because releases
before #30 build `MergeOutcome(**merge)` and would refuse the log.

* **Type:**
  The merge commit an assisted resolution produced

#### to_jdict()

JSON-able view (without [`resolved_commit`](_autosummary/mergeset.base.html.md#mergeset.base.MergeOutcome.resolved_commit); see there).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *exception* mergeset.base.MergesetError

Bases: [`Exception`](https://docs.python.org/3/builtins/exceptions.html#Exception)

Base class for errors this package raises deliberately.

### mergeset.base.NO_RESOLVER *= 'none'*

What a row records as its resolver when conflicts were left unresolved
(i2mint/mergeset#34).

### *class* mergeset.base.OracleGuard(restored=dict(), skipped=dict(), ok=True, failing_tests=(), failing_files=(), detail='', shown=False, unjudged=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The base’s version of rewritten tests, run on a merged tree that passed.

A change that edits or removes a test changes the oracle that judges every
set holding it (ADR 0045). When such a set passes, the base’s version of
each rewritten path is put back into the merged tree and run again. A path
whose base version already fails on its own change’s code is a deliberate
change of contract and is not used (`skipped`); the rest (`restored`)
must still pass. When they do not, the set passes only under the rewritten
tests: the rewriting change may be weakening a test the others need.

```pycon
>>> g = OracleGuard(restored={'c': ('tests/test_x.py',)}, ok=False,
...                 failing_files=('tests/test_x.py',))
>>> g.weakened_by
('c',)
>>> OracleGuard.from_jdict(g.to_jdict()) == g
True
```

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](_autosummary/mergeset.base.html.md#mergeset.base.OracleGuard.to_jdict).

* **Return type:**
  [`OracleGuard`](_autosummary/mergeset.base.html.md#mergeset.base.OracleGuard)

#### *property* nothing_restored *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

Whether every rewritten path was left out, so the guard had nothing to run.

#### restored *: [Mapping](https://docs.python.org/3/library/typing.html#typing.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]]*

Rewriting change -> the paths whose base version was put back.

#### shown *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

Whether the run is known to have run the restored tests. Rows written before it
was looked at read `False`: a check narrowed to them may have run nothing.

#### skipped *: [Mapping](https://docs.python.org/3/library/typing.html#typing.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]]*

their base version fails on that
change’s own code, so the change meant to change what they check.

* **Type:**
  Rewriting change -> paths not used

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

#### unjudged *: [Mapping](https://docs.python.org/3/library/typing.html#typing.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]]*

Rewriting change -> the restored paths whose base version was not judged on that
change’s own code, which fails by itself (it needs another change).

#### *property* weakened_by *: [tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)*

The rewriting changes whose restored tests failed; `()` when it held.

Every change that restored something when the failure names no file:
the guard ran only restored tests, so one of theirs failed.

### *class* mergeset.base.Stage(\*values)

Bases: [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Enum`](https://docs.python.org/3/library/enum.html#enum.Enum)

Where an evaluation ended.

### *class* mergeset.base.StageRun(name, duration=0.0, returncode=None, skipped=False, failing_files=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What one stage of a staged validation did, and what it cost.

A stage skipped because its fingerprint matched (an install whose lockfile
did not change) is recorded too, with `skipped=True` and no time: that
skip is often the largest term in what an evaluation costs, and a log that
cannot show it cannot confirm it (i2mint/mergeset#17).

```pycon
>>> StageRun.from_jdict(StageRun('setup', 33.0, 0).to_jdict())
StageRun(name='setup', duration=33.0, returncode=0, skipped=False)
```

#### failing_files *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]* *= ()*

The files *this* stage’s failure named, for narrowing it (#81).

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](_autosummary/mergeset.base.html.md#mergeset.base.StageRun.to_jdict).

* **Return type:**
  [`StageRun`](_autosummary/mergeset.base.html.md#mergeset.base.StageRun)

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### mergeset.base.UNKNOWN_FINGERPRINT *= 'unknown'*

that
is what rows written before fingerprints existed read back as, and the
migration switch (`trust_unpinned`) must not adopt today’s rows from an
unknown validator as if they were old rows from a known one (#32).

* **Type:**
  What a row records when its validator had no fingerprint. Not `None`

### mergeset.base.ValidateFn

(path to a merged worktree) -> outcome.

* **Type:**
  A validation function

alias of `Callable`[[…], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### *class* mergeset.base.ValidationOutcome(ok, failing_tests=(), failing_files=(), duration=0.0, stdout_tail='', returncode=None, stages=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Result of validating a merged tree.

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome.to_jdict); rows without `stages` read as none.

Keys it does not know are ignored, so a log written by a later version
still loads here instead of failing on its first new field.

* **Return type:**
  [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)

#### *property* stage_seconds *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

`{stage name: seconds}` for the stages that ran (skips excluded).

The shape `mergeset.cost.Seconds` accepts as a breakdown. Two
stages sharing a name are summed, never overwritten.

```pycon
>>> ValidationOutcome(True, stages=[StageRun('setup', skipped=True),
...                                 StageRun('test', 6.0, 0)]).stage_seconds
{'test': 6.0}
```

#### stages *: [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[StageRun](_autosummary/mergeset.base.html.md#mergeset.base.StageRun)]* *= ()*

Per-stage breakdown, in run order, for a staged validator; empty for a
single-command one and on rows written before stages were recorded.

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *class* mergeset.base.Verdict(\*values)

Bases: [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Enum`](https://docs.python.org/3/library/enum.html#enum.Enum)

Outcome of evaluating a change set: `PASS`, `FAIL`, `ERROR` (the evaluation
itself broke; carries no monotone information), `SKIPPED` (budget exhausted).
The same enum as `culpa.Verdict`, so the generic search compares by identity.

### mergeset.base.change_set(ids)

Normalize any iterable of change ids into a `frozenset`.

```pycon
>>> change_set(['b', 'a', 'b']) == frozenset({'a', 'b'})
True
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.base.set_key(ids)

A stable, hashable, JSON-friendly key for a change set.

```pycon
>>> set_key({'b', 'a'})
('a', 'b')
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)


# _autosummary/mergeset.batching.html.md

# mergeset.batching

How many changes to search together, given how often integration fails.

Searching a large candidate set in one go is cheap while failures are rare: up to about
5%, the cheapest or close to it (integration failures were measured at 0.7%,
i2mint/mergeset#70). As the failure rate *p* grows, most runs of a large set fail and have
to be split, so smaller batches cost less: about `1/sqrt(p)` changes each (Dorfman
pooling), and one at a time past the break-even (i2mint/mergeset#73). A set searched
alone, so small that at most one of its changes is expected to fail, costs less whole than
in batches up to a rate of about a third. Beside other components, whose answers are
checked together in any case (but for `component_local`), it costs up to about a tenth
more when changes fail one by one, and less when they fail in pairs.

That arithmetic counts runs, as if a failing run cost what a passing one does. With
`analyze(fail_first=True)` a failing set usually stops in its first predicted tests,
so a failed attempt at the whole set is cheap, and the whole pending set first
(`batch_size=None`, no cap from the caller) is the better bet; split only where
failing runs still cost about as much as passing ones.

The rule lives in `culpa.batching` and is re-exported here.

### Functions

| [`batch_size_for`](_autosummary/mergeset.batching.html.md#mergeset.batching.batch_size_for)(failure_rate, \*[, n])              | The batch size for a failure rate; `None` means do not split.     |
|-----------------------------------------------------------------------------------------------------|-------------------------------------------------------------------|
| [`check_batch_size`](_autosummary/mergeset.batching.html.md#mergeset.batching.check_batch_size)(batch_size, \*[, failure_rate])   | Refuse a bad `batch_size` or `failure_rate` before anything runs. |
| [`split_into_batches`](_autosummary/mergeset.batching.html.md#mergeset.batching.split_into_batches)(groups, size, \*[, depends_on]) | Cut each group into batches of at most `size` changes.            |

### mergeset.batching.batch_size_for(failure_rate, `*`, n=None)

The batch size for a failure rate; `None` means do not split.

`n` is the size of the one group to be cut: of a component, when each is cut on its
own, not of all of them together. Left out, the group is taken to be large.

```pycon
>>> [batch_size_for(p) for p in (0, 0.01, 0.05, 0.1, 0.2, 0.3, 0.9)]
[None, None, 4, 3, 2, 1, 1]
>>> [batch_size_for(0.1, n=n) for n in (3, 10, 11, 30)]
[None, None, 3, 3]
>>> batch_size_for(0.4, n=2), batch_size_for(0.4, n=3)
(None, 1)
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]

### mergeset.batching.check_batch_size(batch_size, `*`, failure_rate=None)

Refuse a bad `batch_size` or `failure_rate` before anything runs.

```pycon
>>> check_batch_size(0)
Traceback (most recent call last):
...
ValueError: batch_size is None, 'auto' or a positive integer, not 0.
```

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.batching.split_into_batches(groups, size, `*`, depends_on=None)

Cut each group into batches of at most `size` changes.

A stack (`depends_on` maps a change to the one it sits on) is never cut,
so a stack longer than `size` makes one larger batch.

```pycon
>>> [set_key(b) for b in split_into_batches([frozenset('abcde')], 2)]
[('a', 'b'), ('c', 'd'), ('e',)]
>>> stack = {'c': 'b', 'b': 'a'}
>>> [set_key(b) for b in split_into_batches([frozenset('abcd')], 2, depends_on=stack)]
[('a', 'b', 'c'), ('d',)]
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]


# _autosummary/mergeset.cli.html.md

# mergeset.cli

Command line surface.

The durable part is `_dispatch_funcs` — a plain list of plain functions. Only
the last line binds it to an adapter, so the library stays free of any CLI
library and a second surface (HTTP, MCP) is the same list projected differently.

Note the deliberate absence of `from __future__ import annotations`: it turns
every hint into a string, and the CLI adapter reads the real annotations to
decide that `--max-seconds` is a float rather than the string `"600"`.

### Module Attributes

| [`EXIT_ABORTED`](_autosummary/mergeset.cli.html.md#mergeset.cli.EXIT_ABORTED)   | the report is printed and is not an answer.                                                                                                                        |
|-----------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`EXIT_NOT_READY`](_autosummary/mergeset.cli.html.md#mergeset.cli.EXIT_NOT_READY) | the change must not land yet.                                                                                                                                      |
| [`EXIT_REFUSED`](_autosummary/mergeset.cli.html.md#mergeset.cli.EXIT_REFUSED)   | Exit status of a refusal (a base that fails its own check, an option that cannot be used, a missing capability): there is no report, and what is printed says why. |

### Functions

| [`branches`](_autosummary/mergeset.cli.html.md#mergeset.cli.branches)(branch, \*[, repo, base, ...])            | Find maximal mergeable sets among the given branches.                            |
|-----------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------|
| [`collisions`](_autosummary/mergeset.cli.html.md#mergeset.cli.collisions)(repo_spec, pr, \*[, repo, remote, ...]) | Which open pull requests one pull request collides with, and on which files.     |
| [`depends`](_autosummary/mergeset.cli.html.md#mergeset.cli.depends)(pr, \*[, repo_spec, wait, interval, json]) | Whether a pull request may land: are the changes its description declares ready? |
| [`install_skills`](_autosummary/mergeset.cli.html.md#mergeset.cli.install_skills)([target, copy, overwrite])          | Install the agent skill bundled in this package into an agent host.              |
| [`main`](_autosummary/mergeset.cli.html.md#mergeset.cli.main)([argv])                                       | Entry point: project `_dispatch_funcs` onto a command line parser.               |
| [`prs`](_autosummary/mergeset.cli.html.md#mergeset.cli.prs)(repo_spec, \*[, repo, author, ...])            | Find maximal mergeable sets among a repository's open pull requests.             |
| [`show_log`](_autosummary/mergeset.cli.html.md#mergeset.cli.show_log)(\*[, log_path, repo, stats, since, ...])  | Print what the evaluation log already knows, without evaluating anything.        |

### Classes

| [`AbortedReport`](_autosummary/mergeset.cli.html.md#mergeset.cli.AbortedReport)   | The report of a run that aborted, so a script or CI step cannot read it as a finished run (#53).   |
|------------------------------------------------------------------|----------------------------------------------------------------------------------------------------|
| [`NotReadyReport`](_autosummary/mergeset.cli.html.md#mergeset.cli.NotReadyReport)  | A `depends` report saying the change must not land yet.                                            |
| [`RefusedReport`](_autosummary/mergeset.cli.html.md#mergeset.cli.RefusedReport)   | Why there is no report (ADR 0047).                                                                 |

### *class* mergeset.cli.AbortedReport

Bases: `_Report`

The report of a run that aborted, so a script or CI step cannot read it as a
finished run (#53).

### mergeset.cli.EXIT_ABORTED *= 3*

the
report is printed and is not an answer. 1 and 2 stay with Python and argparse.

* **Type:**
  Exit status of a run that aborted (a search met an ERROR, ADR 0036)

### mergeset.cli.EXIT_NOT_READY *= 4*

the change
must not land yet.

* **Type:**
  Exit status of `depends` when a declared dependency is not ready

### mergeset.cli.EXIT_REFUSED *= 5*

Exit status of a refusal (a base that fails its own check, an option that cannot
be used, a missing capability): there is no report, and what is printed says why.

### *class* mergeset.cli.NotReadyReport

Bases: `_Report`

A `depends` report saying the change must not land yet.

### *class* mergeset.cli.RefusedReport

Bases: `_Report`

Why there is no report (ADR 0047).

### mergeset.cli.branches(branch, `*`, repo='.', base='HEAD', validate_command=None, validate_stage=None, validate_fingerprint=None, validate_optional=None, validate_input=None, validate_narrow=None, merge_only=False, narrow_to_failing=False, tier=None, tier_cost=None, timeout=None, retries=0, max_evaluations=None, max_seconds=None, max_sets=None, confirm_budget_seconds=None, confirm_max_runs=None, confirm_max_sets=None, must_include=None, log_path=None, trust_unpinned_log=False, report_dir=None, report_format=None, integration_branches=False, reuse_worktree=None, resolver='none', no_pairwise=False, no_decompose=False, quiet=False, at_once=1, max_batch=None, failure_rate=None, fail_first=False, shrink='quickxplain', risk_from_history=False, no_oracle_delta=False)

Find maximal mergeable sets among the given branches.

Exits 5 when it refused, with no report (the base fails its own check, an option it
cannot use, a missing capability), and 3 when the run aborted (its report says where).
0 says that there is a report, not that every change can land: the plan can be
partial (a spent budget) or not confirmed by a deeper tier, and the report says so.

* **Parameters:**
  * **branch** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Branch names, as positional arguments.
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Path to the git repository.
  * **base** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – What to merge onto.
  * **validate_command** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Shell command that validates a merged tree.
    Default: a fail-fast pytest run.
  * **validate_stage** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – `'name:command'`, repeatable, in order — the way to
    describe a project whose validation is a sequence rather than one
    command (install, then build, then test, then lint). Each stage
    reports its own exit code, so “failed to build” stays
    distinguishable from “tests failed”. Overrides –validate-command.
  * **validate_fingerprint** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – `'stage:path'`, repeatable — skip that stage
    unless the file’s contents changed. Point it at a lockfile and a
    slow dependency install is paid once per run instead of once per
    evaluation (pair it with –reuse-worktree).
  * **validate_optional** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – Stage name, repeatable — its failure is recorded but
    does not veto the set. Use it for a lint pass the project treats as
    advisory.
  * **validate_input** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – Path, repeatable — a file (or directory) outside the
    repository that the validation runs, such as the script in
    `--validate-command 'python ~/checks/smoke.py'`. Its contents join
    the validator’s fingerprint, so editing it retires the verdicts the
    old version gave; without it, only the command’s text counts. Files
    inside the repository need no flag: the commits pin them. Applies
    to every tier.
  * **validate_narrow** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – Repeatable. With –validate-stage, `'stage:template'`;
    with –validate-command, one template; for a `--tier
    'name:command'`, `'name:template'`. The template reruns only
    what failed, with `{tests}` and/or `{files}`, e.g.
    `'test:pnpm vitest run {files}'`. Used by –narrow-to-failing; the
    default pytest validator needs none.
  * **narrow_to_failing** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Once a set fails, look for the culprit with only the
    failing tests (or the stages up to the failing one), then confirm
    the conflict with the full check. Narrowed verdicts get their own
    log; a narrowed run that fails differently counts as failing, never
    as passing (i2mint/mergeset#72).
  * **merge_only** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Skip validation entirely; only textual mergeability counts.
  * **tier** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – `'name:command'`, repeatable, ordered cheapest-first — tiered
    validation: the first tier screens every candidate set, and each
    later tier only confirms the sets its predecessor left standing, so
    an expensive suite runs on a handful of sets instead of dozens. A
    tier is ONE validator with its OWN evaluation log (a cheap PASS is
    not evidence about an expensive tier). `--validate-stage`
    composes stages *inside* one validator; `--tier` composes
    validators. To make the staged validator a tier, give its name
    bare: `--validate-stage 'build:make' 'test:make test' --tier
    unit 'e2e:make e2e'`. Tier logs live in the artifact store next
    to the default log, one per tier, so –log-path is refused here.
    –tier takes every value after it: put branch names first.
  * **tier_cost** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – `'tier:seconds'`, repeatable — the declared cost of one
    run, used until the tier has been timed. Set it for a tier that has
    never run, or it is scheduled as if it were cheap.
  * **timeout** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Seconds allowed per validation run (per tier, with –tier).
  * **retries** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – Re-run a failing validation this many times before believing it.
  * **max_evaluations** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Stop after this many expensive evaluations (with
    –tier, these three bound the screening tier).
  * **max_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Stop after this much wall time.
  * **max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Stop after finding this many maximal sets.
  * **confirm_budget_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – With –tier: seconds each deeper tier may
    spend. Runs are admitted on the pessimistic estimate, so the budget
    is not overrun on a guess.
  * **confirm_max_runs** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – With –tier: at most this many runs per deeper tier;
    wins over the budget when both are given.
  * **confirm_max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – With –tier: stop a deeper tier after confirming this
    many maximal sets (`1`: just the best plan, cheaply).
  * **must_include** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – Change id, repeatable (a branch name, or `pr12` for
    `prs`), with –tier — also report the best plan that keeps these
    changes. It answers a different question from the maximal sets and
    is reported alongside them, never instead. A single bare `--tier
    NAME` is enough to ask it of the ordinary validator.
  * **log_path** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Evaluation log (JSONL). Default:
    `~/.local/share/mergeset/evaluations/<repo-slug>.jsonl` —
    outside the analysed repository, always.
  * **trust_unpinned_log** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Reuse rows of an old log that predate rows
    recording their commits or their validator. Only when no head has
    moved and the validation is unchanged since.
  * **report_dir** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Write `REPORT.md` and `report.html` into this
    directory. By default they go to the artifact store
    (`<artifact root>/reports/<repo-slug>/`), never into the
    analysed repository — see [`mergeset.storage`](_autosummary/mergeset.storage.html.md#module-mergeset.storage).
  * **integration_branches** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Create a local `integration/*` branch per maximal set.
  * **reuse_worktree** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Absolute path to one git worktree to check every
    candidate merge out into, instead of a fresh one per evaluation.
    This is what makes a fingerprinted setup stage worth having: the
    install survives between evaluations. It is created if missing.
  * **resolver** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – `none` (default) or `claude` to let a Claude Code
    subagent attempt *mechanical* conflict resolutions. Anything it
    resolves is flagged as assisted and its diff kept — never
    reported as a clean merge.
  * **no_pairwise** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Skip the `git merge-tree` pre-oracle. With a resolver (and
    without this flag) it is used only to offer each textual conflict to
    the resolver once, up front, instead of excluding it.
  * **no_decompose** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Do not split into independent file-overlap components.
  * **quiet** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Suppress progress output.
  * **at_once** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many sets may be validated at the same time, each in a
    worktree of its own (with –tier, in the first tier). Fewer waits, more
    runs, so with –max-evaluations it may resolve less. Default 1: only you
    know that two runs of the validation do not disturb each other (a port, a
    database, the machine’s memory).
  * **max_batch** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Search at most this many changes together, then check the
    batches’ answers as one set; `auto` sizes them from the failure
    rate and each component’s number of changes. Default: no split.
  * **failure_rate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – With –max-batch auto, how often one change breaks the
    integration (0 to 1). Default: what the evaluation log measured.
  * **fail_first** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Before each set’s full validation, run the tests the
    failure history predicts for it (per change, file and test), and fail
    the set there when they fail. Needs a rerun-able validator: pytest,
    –validate-command with –validate-narrow, or a stage with a narrow
    template.
  * **shrink** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – How a failing set is searched for its culprit: quickxplain
    (default), halve (bisect it, as a merge queue does), or linear.
  * **risk_from_history** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Give each change the failure prior its history in
    the evaluation log says: risky ones run alone first, and it
    decides how a failing set is cut up.
  * **no_oracle_delta** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Judge every set with one test suite: do not treat the
    tests a change adds, edits or removes as part of it, so no base
    version of rewritten tests is run beside it.
* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.cli.collisions(repo_spec, pr, `*`, repo='.', remote='origin', no_fetch=False, json=False)

Which open pull requests one pull request collides with, and on which files.

A `conflict` is certain: merging both onto the base conflicts textually. An
`overlap` shares files and merges cleanly, so the two may still interact.
Every merge is chained through the base, in the object database: no checkout.

* **Parameters:**
  * **repo_spec** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – GitHub `owner/name`.
  * **pr** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The pull request asking: its number, `#N` or url.
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Local clone of `repo_spec`.
  * **remote** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The remote of `repo` that is `repo_spec`, not a fork of it.
  * **no_fetch** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Do not fetch the base and the missing PR heads first.
  * **json** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Print the report as JSON.
* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.cli.depends(pr, `*`, repo_spec='', wait=0.0, interval=30.0, json=False)

Whether a pull request may land: are the changes its description declares ready?

A line `Depends-On: owner/name#N` (or a pull request url, or `#N`) in the
description declares a change in another repository that must land first, and
be in a release when that repository makes releases; `(landed)` after the
reference says merged is enough. Exits 4 when the change must not land yet, so
a script can refuse on it.

* **Parameters:**
  * **pr** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The pull request asking: `owner/name#N`, its url, or `N` with `--repo-spec`.
  * **repo_spec** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – GitHub `owner/name`, when `pr` is a bare number.
  * **wait** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Seconds to keep asking until every dependency is ready (0: ask once).
    A dependency closed without landing, or one that waits for the change in turn,
    ends the wait at once.
  * **interval** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Seconds between two looks while waiting.
  * **json** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Print the report as JSON.
* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.cli.install_skills(target='~/.claude/skills', `*`, copy=False, overwrite=False)

Install the agent skill bundled in this package into an agent host.

`pip install mergeset` already ships the skill inside the package; agent
hosts read their own directory, so this links one to the other. A symlink by
default, so upgrading the package upgrades the skill; `--copy` for hosts
or filesystems that cannot follow one. An existing skill is left alone;
`--overwrite` replaces whatever is at the destination.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.cli.main(argv=None)

Entry point: project `_dispatch_funcs` onto a command line parser.

cw’s default convention stops reading a function’s annotations as soon as
it declares any parameter (argh’s rule), which would turn `--max-seconds
60` into the string `"60"`. `hints_when_declared` keeps the hints and
merges the declarations on top.

* **Return type:**
  [`int`](https://docs.python.org/3/builtins/functions.html#int)

### mergeset.cli.prs(repo_spec, `*`, repo='.', author=None, updated_within_hours=None, base=None, include_drafts=False, validate_command=None, validate_stage=None, validate_fingerprint=None, validate_optional=None, validate_input=None, validate_narrow=None, merge_only=False, narrow_to_failing=False, tier=None, tier_cost=None, timeout=None, retries=0, max_evaluations=None, max_seconds=None, max_sets=None, confirm_budget_seconds=None, confirm_max_runs=None, confirm_max_sets=None, must_include=None, log_path=None, trust_unpinned_log=False, report_dir=None, report_format=None, integration_branches=False, reuse_worktree=None, resolver='none', no_pairwise=False, no_decompose=False, quiet=False, trust_green_ci=False, green_check=None, at_once=1, max_batch=None, failure_rate=None, fail_first=False, shrink='quickxplain', risk_from_history=False, no_oracle_delta=False)

Find maximal mergeable sets among a repository’s open pull requests.

Exits 5 when it refused, with no report (the base fails its own check, an option it
cannot use, a missing capability), and 3 when the run aborted (its report says where).
0 says that there is a report, or that no pull request matched. It does not say
that every change can land: the plan can be
partial (a spent budget) or not confirmed by a deeper tier, and the report says so.

* **Parameters:**
  * **repo_spec** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – GitHub `owner/name`.
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Local clone the PR head refs are fetched into.
  * **author** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Only PRs by this GitHub login.
  * **updated_within_hours** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Only PRs updated this recently.
  * **base** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Override the base commit; default is each PR’s own base.
  * **include_drafts** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Include draft PRs (excluded by default).
  * **trust_green_ci** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Take a PR’s green CI as a pass of that PR alone, so it is
    not run again. Only when CI checks everything your validation does,
    and only for a PR whose head already contains the base.
  * **green_check** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – Check name, repeatable — a check that must have succeeded
    for the CI to count (implies –trust-green-ci). Name your test jobs,
    so that another check passing is not taken for them.
  * **validate_stage** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – `'name:command'`, repeatable and ordered — see
    `mergeset branches --help`.
  * **validate_fingerprint** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – `'stage:path'`, repeatable — skip a stage unless
    that file changed (a lockfile, typically).
  * **validate_optional** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – Stage name, repeatable — recorded, but not a veto.
  * **validate_input** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – Path, repeatable — a file outside the repository the
    validation runs; its contents join the fingerprint. See
    `mergeset branches --help`.
  * **validate_narrow** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – Repeatable. With –validate-stage, `'stage:template'`;
    with –validate-command, one template; for a `--tier
    'name:command'`, `'name:template'`. The template reruns only
    what failed, with `{tests}` and/or `{files}`, e.g.
    `'test:pnpm vitest run {files}'`. Used by –narrow-to-failing; the
    default pytest validator needs none.
  * **narrow_to_failing** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Once a set fails, look for the culprit with only the
    failing tests (or the stages up to the failing one), then confirm
    the conflict with the full check. Narrowed verdicts get their own
    log; a narrowed run that fails differently counts as failing, never
    as passing (i2mint/mergeset#72).
  * **tier** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – `'name:command'`, repeatable, cheapest-first — tiered validation;
    a bare name is the tier the –validate-\* flags describe. See
    `mergeset branches --help` for how tiers and stages compose.
  * **tier_cost** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – `'tier:seconds'`, repeatable — declared cost per run.
  * **confirm_budget_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – With –tier: seconds each deeper tier may spend.
  * **confirm_max_runs** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – With –tier: at most this many runs per deeper tier.
  * **confirm_max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – With –tier: stop a deeper tier after this many sets.
  * **must_include** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – PR change id (`pr12`), repeatable, with –tier — also
    report the best plan that keeps these PRs.
  * **log_path** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Evaluation log (JSONL). Default:
    `~/.local/share/mergeset/evaluations/<repo-slug>.jsonl` — outside
    the analysed repository, always.
  * **trust_unpinned_log** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Reuse rows of an old log that predate rows
    recording their commits or their validator. Only when no head has
    moved and the validation is unchanged since.
  * **report_dir** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Write `REPORT.md` and `report.html` into this directory.
    By default they go to the artifact store, under
    `reports/<repo-slug>/<timestamp>/`, so a re-run never overwrites
    the run before it.
  * **report_format** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)) – Repeatable — `markdown`, `html`, `pdf`. Default:
    markdown and html. `pdf` needs `pip install 'mergeset[pdf]'`.
  * **at_once** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many sets may be validated at the same time, each in a
    worktree of its own (with –tier, in the first tier). Fewer waits, more
    runs, so with –max-evaluations it may resolve less. Default 1: only you
    know that two runs of the validation do not disturb each other (a port, a
    database, the machine’s memory).
  * **max_batch** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Search at most this many changes together, then check the
    batches’ answers as one set; `auto` sizes them from the failure
    rate and each component’s number of changes. Default: no split.
  * **failure_rate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – With –max-batch auto, how often one change breaks the
    integration (0 to 1). Default: what the evaluation log measured.
  * **fail_first** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Before each set’s full validation, run the tests the
    failure history predicts for it (per change, file and test), and fail
    the set there when they fail. Needs a rerun-able validator: pytest,
    –validate-command with –validate-narrow, or a stage with a narrow
    template.
  * **shrink** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – How a failing set is searched for its culprit: quickxplain
    (default), halve (bisect it, as a merge queue does), or linear.
  * **risk_from_history** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Give each change the failure prior its history in
    the evaluation log says: risky ones run alone first, and it
    decides how a failing set is cut up.
  * **no_oracle_delta** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Judge every set with one test suite: do not treat the
    tests a change adds, edits or removes as part of it, so no base
    version of rewritten tests is run beside it.
* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.cli.show_log(`*`, log_path=None, repo='.', stats=False, since=None, until=None)

Print what the evaluation log already knows, without evaluating anything.

Use this to answer questions about a finished run: the log is the single
source of truth, so re-deriving what it already says costs a reader’s trust.
(Re-rendering the full Markdown/HTML reports needs the candidate metadata as
well as the log, so it is a library call — `markdown_report(analysis)` —
not a command that could pretend the log alone is enough.)

With `stats=True`, print instead the statistics of the log (integration failure
rate with a Wilson interval, conflict sizes, durations, flake estimate), over
`since` / `until` (ISO dates, both inclusive) when given: the inputs a
batching policy needs. Every row in the file counts; none is matched to pins.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)


# _autosummary/mergeset.collide.html.md

# mergeset.collide

Collisions: which other changes one change will run into, and on which files.

The question a change asks when it opens, before anyone has merged anything: *of
the other changes in flight on this repository, which will I collide with?* Two
answers are told apart, because one is a fact and the other a warning:

- **conflict** (certain): merging both onto the base is a textual conflict.
  `git merge-tree --write-tree` says so, and names the files.
- **overlap** (may interact): both change the same files and yet merge cleanly.
  Nothing textual stops them; whether the result still works is for a test to
  say (the semantic conflicts the README warns about).

Every merge is chained through the base ([`mergeset.gitops.merge_sequence()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.merge_sequence),
ADR 0013), never `git merge-tree A B`, so a stale change does not manufacture
conflicts out of the base’s own history. No worktree and no checkout: a pair costs
two `merge-tree` calls of a few milliseconds.

The cases a pairwise answer cannot honestly give are said, not guessed:

- the change does not merge onto its base by itself (`base_conflict`): every
  pairwise conflict would be its own, so only overlaps are reported;
- the other change does not merge onto the base by itself: its collision with this
  one is reported as an overlap with a note, never as a conflict it may not cause;
- the two are stacked (one contains the other): they share files by construction,
  so the pair is skipped, with the reason;
- the other change targets a different base: skipped, with the reason;
- the other change’s commits cannot be read: skipped, with the reason, and the
  rest of the answer stands.

Three callers share this oracle: a warning when a change opens (crowsnest#305),
an overlap check before work is dispatched, from the files a session declares it
will touch ([`declared_overlaps()`](_autosummary/mergeset.collide.html.md#mergeset.collide.declared_overlaps), crowsnest#306), and a standing lander that
orders its queue (crowsnest#304).

```pycon
>>> Collision('pr7', CONFLICT, ('a.py',), ('a.py', 'b.py')).to_jdict()['kind']
'conflict'
```

### Module Attributes

| [`CONFLICT`](_autosummary/mergeset.collide.html.md#mergeset.collide.CONFLICT)      | certain.                                                                                                               |
|----------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------|
| [`OVERLAP`](_autosummary/mergeset.collide.html.md#mergeset.collide.OVERLAP)       | they may interact.                                                                                                     |
| [`STACKED`](_autosummary/mergeset.collide.html.md#mergeset.collide.STACKED)       | Why a pair was not compared (the values of `CollisionReport.skipped`).                                                 |
| [`FilesOf`](_autosummary/mergeset.collide.html.md#mergeset.collide.FilesOf)       | `(repo, base, head) -> [path]`.                                                                                        |
| [`FETCH_TIMEOUT`](_autosummary/mergeset.collide.html.md#mergeset.collide.FETCH_TIMEOUT) | Seconds a `git fetch` may take before [`pr_collisions()`](_autosummary/mergeset.collide.html.md#mergeset.collide.pr_collisions) gives up on it. |

### Functions

| [`collisions`](_autosummary/mergeset.collide.html.md#mergeset.collide.collisions)(repo, change, others, \*[, base, ...])   | Which of `others` `change` collides with, and on which files.                                                         |
|------------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------|
| [`declared_overlaps`](_autosummary/mergeset.collide.html.md#mergeset.collide.declared_overlaps)(repo, files, others, \*[, ...])   | The changes in flight that touch any of `files`: work not yet written.                                                |
| [`describe`](_autosummary/mergeset.collide.html.md#mergeset.collide.describe)(report, \*[, max_files])                   | The report as a few plain lines, for a person or a session to read.                                                   |
| [`open_changes`](_autosummary/mergeset.collide.html.md#mergeset.collide.open_changes)(repo_spec, \*[, repo, fetch, ...])     | The open PRs of `repo_spec` as changes whose commits are in `repo`.                                                   |
| [`pr_collisions`](_autosummary/mergeset.collide.html.md#mergeset.collide.pr_collisions)(repo_spec, number, \*[, repo, ...])   | [`collisions()`](_autosummary/mergeset.collide.html.md#mergeset.collide.collisions) for one open PR of `repo_spec` against the others open. |
| [`pr_number`](_autosummary/mergeset.collide.html.md#mergeset.collide.pr_number)(spec)                                     | The PR number in `spec`: `12`, `'#12'`, or a PR url.                                                                  |
| [`report_json`](_autosummary/mergeset.collide.html.md#mergeset.collide.report_json)(report)                                 | The report as a JSON string.                                                                                          |

### Classes

| [`Collision`](_autosummary/mergeset.collide.html.md#mergeset.collide.Collision)(other, kind, files[, shared, ...])   | One other change this change will run into.                                              |
|-------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------|
| [`CollisionReport`](_autosummary/mergeset.collide.html.md#mergeset.collide.CollisionReport)(change, base, files[, ...])    | What [`collisions()`](_autosummary/mergeset.collide.html.md#mergeset.collide.collisions) found for one change. |

### mergeset.collide.CONFLICT *= 'conflict'*

certain.

* **Type:**
  Merging both onto the base is a textual conflict

### *class* mergeset.collide.Collision(other, kind, files, shared=(), note='', meta=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One other change this change will run into.

`files` is what to look at: the conflicted paths for a `conflict` (git’s
own list), the shared paths for an `overlap`. `shared` is every path both
change, whichever the kind. `note` says when a verdict is weaker than its
kind suggests. `meta` is the other change’s source metadata (a PR’s number,
url, author and head ref).

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *class* mergeset.collide.CollisionReport(change, base, files, collisions=(), base_conflict=None, skipped=dict(), meta=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What [`collisions()`](_autosummary/mergeset.collide.html.md#mergeset.collide.collisions) found for one change.

`base_conflict` is `None` when the change merges onto its base by itself,
else the files it conflicts on (it needs an update before any pairwise
conflict can be told). `skipped` maps the other changes that were not
compared to the reason.

#### *property* conflicts *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Collision](_autosummary/mergeset.collide.html.md#mergeset.collide.Collision), ...]*

The certain ones.

#### *property* overlaps *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Collision](_autosummary/mergeset.collide.html.md#mergeset.collide.Collision), ...]*

The ones that may interact.

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### mergeset.collide.FETCH_TIMEOUT *= 60.0*

Seconds a `git fetch` may take before [`pr_collisions()`](_autosummary/mergeset.collide.html.md#mergeset.collide.pr_collisions) gives up on it.

### mergeset.collide.FilesOf

`(repo, base, head) -> [path]`.

* **Type:**
  What a change’s files are read with

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.collide.OVERLAP *= 'overlap'*

they may interact.

* **Type:**
  Both change the same files and merge cleanly

### mergeset.collide.STACKED *= 'stacked: one contains the other'*

Why a pair was not compared (the values of `CollisionReport.skipped`).

### mergeset.collide.collisions(repo, change, others, \*, base=None, files_of=<function changed_files>, deadline=None)

Which of `others` `change` collides with, and on which files.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The clone holding every change’s commits and the base.
  * **change** ([`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)) – The change asking (a PR that just opened, a branch just pushed).
  * **others** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]) – The other changes in flight; `change` itself is ignored if listed.
  * **base** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The base to merge onto, for every change. Default: `change.base`,
    and another change is compared only if its own base is the same commit.
  * **files_of** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – How a change’s files are read, `(repo, base, head) -> paths`.
    Default: `git diff --name-only base...head`.
  * **deadline** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – A `time.monotonic()` value; the others not compared by then are
    skipped as `OUT_OF_TIME`, so a caller with a budget gets a partial
    answer rather than none.
* **Return type:**
  [`CollisionReport`](_autosummary/mergeset.collide.html.md#mergeset.collide.CollisionReport)

Raises [`CapabilityError`](_autosummary/mergeset.base.html.md#mergeset.base.CapabilityError) when the base or `change` itself
cannot be read; an *other* change that cannot be read is skipped as
`UNREADABLE`. Conflicts come first, then overlaps, each in the order
`others` gave them.

### mergeset.collide.declared_overlaps(repo, files, others, \*, base=None, files_of=<function changed_files>)

The changes in flight that touch any of `files`: work not yet written.

For a change that has no commits yet (a task about to be dispatched, from the
files it declares it will touch), only overlap can be known. Each other change
is read against `base` (default: its own base).

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Collision`](_autosummary/mergeset.collide.html.md#mergeset.collide.Collision), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.collide.describe(report, `*`, max_files=5)

The report as a few plain lines, for a person or a session to read.

```pycon
>>> describe(CollisionReport('pr1', 'abc', ('a.py',)))
'pr1 collides with no other open change.'
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.collide.open_changes(repo_spec, `*`, repo='.', fetch=True, pull_requests=None, remote='origin', limit=200, timeout=None)

The open PRs of `repo_spec` as changes whose commits are in `repo`.

* **Parameters:**
  * **repo_spec** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – GitHub `owner/name`.
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – A local clone of `repo_spec`.
  * **fetch** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Bring the base branches and any missing PR heads into `repo` first.
    The heads are fetched by sha from `refs/pull/N/head` and no local ref
    is written for them; a base updates its remote-tracking branch, as any
    `git fetch` does. Never prompts.
  * **pull_requests** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]]) – The open PRs as `gh pr list --json` records (with
    `headRefOid`). Default: read with `gh`.
  * **remote** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The remote of `repo` that is `repo_spec` (not a fork of it).
  * **limit** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – At most this many open PRs are read.
  * **timeout** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Seconds `gh` may take.
* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]

Each change’s head is the PR’s `headRefOid`, its base `<remote>/<baseRefName>`.
Drafts are included: a draft is work in flight.

### mergeset.collide.pr_collisions(repo_spec, number, \*, repo='.', head=None, fetch=True, pull_requests=None, remote='origin', files_of=<function changed_files>, limit=200, budget=None)

[`collisions()`](_autosummary/mergeset.collide.html.md#mergeset.collide.collisions) for one open PR of `repo_spec` against the others open.

`head` is the asking PR’s commit when the caller knows it better than the forge
does (a push GitHub has not caught up with yet): default, its `headRefOid`.
`budget` is the seconds the whole call may take, `gh` and fetches included;
what it leaves no time for is skipped as `OUT_OF_TIME`. The other
arguments are [`open_changes()`](_autosummary/mergeset.collide.html.md#mergeset.collide.open_changes)’s.

* **Return type:**
  [`CollisionReport`](_autosummary/mergeset.collide.html.md#mergeset.collide.CollisionReport)

### mergeset.collide.pr_number(spec)

The PR number in `spec`: `12`, `'#12'`, or a PR url.

```pycon
>>> pr_number('https://github.com/o/r/pull/12'), pr_number('#7'), pr_number(3)
(12, 7, 3)
```

* **Return type:**
  [`int`](https://docs.python.org/3/builtins/functions.html#int)

### mergeset.collide.report_json(report)

The report as a JSON string. A byte that is not UTF-8 in a file name is a lone
surrogate there (`\udce9`), from which Python makes the same name again.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)


# _autosummary/mergeset.confirm.html.md

# mergeset.confirm

The one rule for confirming a failure: rerun it for real, unless this run did not see it.

Shared by [`mergeset.analysis.analyze()`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.analyze) (one stage, the screen) and
[`mergeset.tiers`](_autosummary/mergeset.tiers.html.md#module-mergeset.tiers) (a stage per tier), so the two cannot drift apart. It lives below
both: `tiers` imports `analysis`.

### Functions

| [`confirming_run`](_autosummary/mergeset.confirm.html.md#mergeset.confirm.confirming_run)(stages, ran)   | The `confirm` oracle of a tier's search: a real run of its chain.   |
|--------------------------------------------------------------------------------|---------------------------------------------------------------------|

### mergeset.confirm.confirming_run(stages, ran)

The `confirm` oracle of a tier’s search: a real run of its chain.

The one confirm rule of the package: [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze) uses it with the screen
as the only stage (i2mint/mergeset#76, #96), [`mergeset.tiers.analyze_tiered()`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.analyze_tiered)
with a stage per tier. The chain is walked cheapest first, as
`_confirming_chain()` does, and stops at the first FAIL. The stage that
failed the set is run again for real, and its row is recorded in its own log
(it replaces the one it contradicts, the log reading the most recent exact row).
A stage that passed the set keeps its exact PASS, and one whose FAIL this run did
not see for real (`ran`) is not run again: the run that made it confirmed or
adopted it, so a rerun over an old log stays free (but one it only guessed at,
[`mergeset.base.Evaluation.guessed`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation.guessed), is run). A stage with no exact answer
is run, as the chain would.

`stages` pairs each tier’s log with its oracle, in tier order, and is read when
called, so it holds every tier entered so far. `ran` maps tier names (in the
same order) to the sets this run really evaluated. A result that spent nothing
of the deepest tier’s runs is marked cached, so the search’s budget counts only
what that tier paid for. With three or more tiers a middle tier with no exact
answer for the set is run (as the chain would), and that run is not counted
against any budget.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]


# _autosummary/mergeset.cost.html.md

# mergeset.cost

What an evaluation costs — per validation tier, and per change.

Until now `mergeset` treated every evaluation as costing the same: one suite
run. That is true only while there is one suite. As soon as validation is
*tiered* — a fast unit run, then a slow end-to-end run needing containers, a
database and a browser — the search is choosing between evaluations that differ
by two orders of magnitude, and it cannot choose well while it is told they are
the same.

So cost becomes an **input**, on the same footing as the changes and the base.
It is one keyword argument, and its default is measured rather than declared:
the evaluation log already records the wall-clock duration of everything that
has ever been run, so [`cost_from_log()`](_autosummary/mergeset.cost.html.md#mergeset.cost.cost_from_log) reads back data the package has been
storing all along.

**A cost model over CI timings has at least two regimes, because caching is what
makes CI affordable.** On a real run the base check — the empty set, evaluated
before anything else — took 51.2 s, while the nine candidate sets took 27.2 to
37.2 s. The base check is not a small candidate set: it is the first evaluation,
so it is the one that always pays the cold dependency install that every later
evaluation skips through a fingerprinted setup stage. It sits at the extreme of
the independent variable (size 0) *and* is the slowest run, which is exactly the
shape that dominates a linear fit: fit one line through both regimes and the
slope comes out **negative**, i.e. the model concludes that adding changes makes
validation faster. Budgets survive that, because the residual is enormous.
Ordering does not — and a wrong budget is visible where a wrong order is not.

Hence [`MeasuredCost.central()`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost.central): the slope is fitted on the body only, the
empty set is priced from its own regime instead of being extrapolated, and a
negative fitted slope degrades to the mean because adding a change cannot make
validation faster.

Two estimates, not one, because they answer different questions:

- [`estimate()`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost.estimate) — the central estimate, used for **ordering**.
- [`pessimistic()`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost.pessimistic) — plus the worst residual against that same
  model, used for **budget admission**, because overrunning a budget is a worse
  failure than deferring one evaluation. What it carries is the spread *within*
  a regime — an install that ran because the lockfile moved, a slow runner — and
  never a stand-in for a regime that should have been separated. The expensive
  regime is priced where it occurs and reserved explicitly instead; see
  `mergeset.tiers._runs_allowed`.

Held as a hypothesis rather than a law: on the only data available the body was
remarkably **flat** — sd 3.1 s across set sizes 1 to 13, against a 27 s floor —
so set size may barely predict cost at all, and the slope may be modelling
noise. Nine points on one repository is not enough to drop it (a validator that
selects tests per change would genuinely have a slope), but it is enough to say
that the reserve is load-bearing and the fit is not yet demonstrated to be.

The cost model lives in `culpa.cost` and is re-exported here.

### Functions

| [`cost_from_log`](_autosummary/mergeset.cost.html.md#mergeset.cost.cost_from_log)(log, \*, tier[, declared, ...])   | Seed a cost model from an existing evaluation log — the real default.   |
|--------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------|
| [`set_cost`](_autosummary/mergeset.cost.html.md#mergeset.cost.set_cost)(cost_model, tiers, subset, \*[, ...])  | What it costs to take `subset` all the way down `tiers`.                |

### Classes

| [`CostModel`](_autosummary/mergeset.cost.html.md#mergeset.cost.CostModel)(\*args, \*\*kwargs)             | What the scheduler needs to know about price.                         |
|--------------------------------------------------------------------------------------------|-----------------------------------------------------------------------|
| [`MeasuredCost`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost)([declared, per_change, ...]) | A per-tier cost model fitted to observations, backed by declarations. |

### *class* mergeset.cost.CostModel(\*args, \*\*kwargs)

Bases: [`Protocol`](https://docs.python.org/3/library/typing.html#typing.Protocol)

What the scheduler needs to know about price.

Any object with these four methods is a cost model: a table of declared
constants, a model fitted to the log, or something that queries a CI
provider’s historical timings.

#### estimate(tier, subset)

Central estimate, in seconds. Used to *order* candidate work.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### is_measured(tier)

Whether this tier’s estimate rests on observation or on a guess.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### observe(tier, subset, seconds)

Record what an evaluation cost, so the next estimate is better.

`seconds` is a total, or a per-stage mapping that is summed.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

#### pessimistic(tier, subset)

Upper estimate, in seconds. Used to *admit* work against a budget.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### *class* mergeset.cost.MeasuredCost(declared=dict(), per_change=dict(), unmeasured_seconds=60.0)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A per-tier cost model fitted to observations, backed by declarations.

* **Parameters:**
  * **declared** ([`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`float`](https://docs.python.org/3/builtins/functions.html#float)]) – `tier -> seconds`, used until that tier has been observed.
    This is how a tier nobody has ever run gets a sane price: the person
    adding it usually knows roughly what it costs.
  * **per_change** ([`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`float`](https://docs.python.org/3/builtins/functions.html#float)]) – `change id -> extra seconds` this change adds to any
    evaluation containing it. The per-change half of the model, for the
    case where one candidate is known to be much heavier than the rest.
    Default: nothing, and the fitted slope carries the average
    per-change cost instead.
  * **unmeasured_seconds** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Price of a tier with neither observations nor a
    declaration. See `UNMEASURED_TIER_SECONDS`.

```pycon
>>> cost = MeasuredCost(declared={'e2e': 300.0})
>>> cost.estimate('e2e', frozenset({'a'}))
300.0
>>> cost.is_measured('e2e')
False
>>> cost.observe('unit', frozenset({'a'}), 10.0)
>>> cost.observe('unit', frozenset({'a', 'b', 'c'}), 20.0)
>>> cost.observe('unit', frozenset({'a', 'b', 'c', 'd', 'e'}), 30.0)
>>> cost.estimate('unit', frozenset({'a', 'b', 'c', 'd'}))
25.0
>>> cost.is_measured('unit')
True
```

An unknown tier is priced, not free — otherwise a cost-ordered scheduler
would run it first, precisely because nobody has ever timed it:

```pycon
>>> cost.estimate('nobody-timed-this', frozenset({'a'}))
60.0
```

The base check is read from its own regime rather than extrapolated:

```pycon
>>> cold = MeasuredCost()
>>> cold.observe('unit', frozenset(), 51.2)                  # base, cold
>>> for n in range(1, 10):
...     cold.observe('unit', frozenset(range(n)), 30.0 + n / 10)
>>> round(cold.estimate('unit', frozenset()), 1)             # its own regime
51.2
>>> round(cold.estimate('unit', frozenset(range(9))), 1)     # the body's
30.9
```

#### central(tier, size)

Seconds for a set of `size` at `tier`, before per-change extras.

The one place the model lives, so [`estimate()`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost.estimate) and
[`pessimistic()`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost.pessimistic) cannot drift apart.

Never below the fastest run ever observed for the tier. An evaluation
that has never taken less than 27 s will not take 0 s, and a floor of
zero is not merely inaccurate: it makes a budget check divide by nothing
and conclude the tier is unlimited.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### estimate(tier, subset)

Central estimate of what evaluating `subset` at `tier` will cost.

```pycon
>>> cost = MeasuredCost(declared={'unit': 10.0}, per_change={'x': -50.0})
>>> cost.estimate('unit', frozenset({'x'}))
0.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### forget(tier)

Drop this tier’s observations, so a caller can re-ingest a log.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

#### is_measured(tier)

True iff this tier’s estimate comes from observations.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### observe(tier, subset, seconds)

Record one real timing, as a total or a per-stage breakdown.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

#### pessimistic(tier, subset)

Upper estimate: the central one plus the worst residual ever seen.

With no observations there is no residual to add and this is the central
estimate — the honest position, not an optimistic one: the declared or
unmeasured number is already the only thing known.

Note what this is *not* doing. The cold base check is priced by its own
regime (see [`central()`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost.central)), so it contributes no residual here. What
this carries is the spread *within* a regime, which is the variance no
candidate set predicts. The expensive regime is reserved explicitly by
the scheduler instead of being smuggled in as a hedge.

```pycon
>>> cost = MeasuredCost()
>>> cost.observe('unit', frozenset({'a'}), 45.0)
>>> cost.observe('unit', frozenset({'a'}), 80.0)   # the lockfile moved
>>> round(cost.estimate('unit', frozenset({'a'})), 1)
62.5
>>> round(cost.pessimistic('unit', frozenset({'a'})), 1)
80.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### runs(tier)

How many timings this tier’s estimate rests on.

* **Return type:**
  [`int`](https://docs.python.org/3/builtins/functions.html#int)

#### summary()

Per-tier view of the model, for a report to print.

Says what the number is *and where it came from*, because an estimate
with no provenance is indistinguishable from a magic constant. This is
the published view of the evidence; the observation list itself is
private, so its shape can change without breaking callers.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

### mergeset.cost.cost_from_log(log, `*`, tier, declared=None, per_change=None, unmeasured_seconds=60.0)

Seed a cost model from an existing evaluation log — the real default.

Every row of the log already carries `subset` and `duration`, so the
price of the tier that produced that log is not a thing anyone needs to
declare: it has been measured, repeatedly, and thrown away. This reads it
back.

`tier` names which tier those rows belong to, because the log itself does
not say — one log holds one tier’s rows by construction
(see mergeset’s `tiers` module).

```pycon
>>> from culpa.base import Outcome, Verdict
>>> rows = [Outcome(frozenset({'a'}), Verdict.PASS, duration=40.0),
...         Outcome(frozenset({'a', 'b', 'c'}), Verdict.FAIL, duration=60.0)]
>>> cost = cost_from_log(rows, tier='unit')
>>> cost.estimate('unit', frozenset({'a', 'b'}))
50.0
```

* **Return type:**
  [`MeasuredCost`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost)

### mergeset.cost.set_cost(cost_model, tiers, subset, `*`, pessimistic=False)

What it costs to take `subset` all the way down `tiers`.

The tiers run in order and every one of them runs, so the price of a full
verdict is their sum — which is exactly what makes a cheap first tier worth
having: most sets never reach the second term.

```pycon
>>> cost = MeasuredCost(declared={'unit': 45.0, 'e2e': 300.0})
>>> set_cost(cost, ['unit', 'e2e'], frozenset({'a'}))
345.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)


# _autosummary/mergeset.depends.html.md

# mergeset.depends

Cross-repo dependencies: a change that needs changes in other repositories.

A change in one repository can need a change in another: a consumer calls a function
its library gains in a change of its own. Land the consumer first and its CI runs
against the old library and fails, or, worse, passes against a stale copy and breaks
after landing. Git cannot see this: the two changes live in different object
databases. So the change says it, the way Zuul’s `Depends-On` does [1]: one line
in its description per change it needs:

```default
Depends-On: https://github.com/owner/lib/pull/12
Depends-On: owner/lib#12
Depends-On: #12                       (this repository: landing is enough)
Depends-On: owner/lib#12 (landed)     (merged is enough: no release needed)
- **Depends-On:** owner/lib#12        (bold, or a list item, a task included)
```

A dependency is **ready** when it has landed and, where consumers install releases
rather than the default branch, when a release contains it. That second half is what
makes a cross-repo order more than “merge A before C”: a package consumer installs
`lib` from its registry, so C’s CI sees A only once A is *published*. Unless a line
says `(landed)` or `(released)`, [`check()`](_autosummary/mergeset.depends.html.md#mergeset.depends.check) asks the `released` strategy, and
a repository that makes no releases needs only the merge. A dependency in the declaring
change’s own repository needs only the merge too ([`declared()`](_autosummary/mergeset.depends.html.md#mergeset.depends.declared), given `repo`): the change is
built on that repository’s default branch, never on a release of itself.

Four facts are told apart, because each wants a different action:

- **waiting**: open, or landed and not yet released. Time fixes it; land later
  ([`wait_until_ready()`](_autosummary/mergeset.depends.html.md#mergeset.depends.wait_until_ready)) or let a sweep come back.
- **blocked**: closed without landing, or waiting in turn for the change that declares it
  ([`check_change()`](_autosummary/mergeset.depends.html.md#mergeset.depends.check_change) names the cycle). Time will not fix it; a person re-points or
  removes a line. A dependency held by a cycle of other changes is waiting, and its
  reason names that cycle.
- **unknown**: its state could not be read. Never taken as ready.
- **ready**: landed (and released where that is asked).

Nothing here merges anything. A lander (a person, a hook before a merge, a sweep)
asks [`check()`](_autosummary/mergeset.depends.html.md#mergeset.depends.check) and refuses or waits; [`landing_order()`](_autosummary/mergeset.depends.html.md#mergeset.depends.landing_order) orders a set of changes
across repositories so each lands after what it needs.

Lines inside fenced code blocks and quoted lines are not declarations: a description
that *explains* `Depends-On` does not depend on its example.

### References

1. Zuul project. Cross-project dependencies (`Depends-On`).
   [https://zuul-ci.org/docs/zuul/latest/gating.html#cross-project-dependencies](https://zuul-ci.org/docs/zuul/latest/gating.html#cross-project-dependencies)

```pycon
>>> declared('Fixes the reader.\nDepends-On: owner/lib#12', repo='owner/app')
(ChangeRef(repo='owner/lib', number=12, needs=None),)
```

### Module Attributes

| [`TRAILER`](_autosummary/mergeset.depends.html.md#mergeset.depends.TRAILER)        | The trailer a description declares a dependency with (Zuul's word).                                                                                                                                                                                                         |
|-----------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`LANDED`](_autosummary/mergeset.depends.html.md#mergeset.depends.LANDED)         | merged is enough, or a release must contain it.                                                                                                                                                                                                                             |
| [`READY`](_autosummary/mergeset.depends.html.md#mergeset.depends.READY)          | The four states a dependency is reported in.                                                                                                                                                                                                                                |
| [`CALL_TIMEOUT`](_autosummary/mergeset.depends.html.md#mergeset.depends.CALL_TIMEOUT)   | Seconds one `gh` call may take.                                                                                                                                                                                                                                             |
| [`FOLLOW`](_autosummary/mergeset.depends.html.md#mergeset.depends.FOLLOW)         | each is a `gh` call, and the answer without them is already "not yet".                                                                                                                                                                                                      |
| [`POLL_SECONDS`](_autosummary/mergeset.depends.html.md#mergeset.depends.POLL_SECONDS)   | Default seconds between two looks in [`wait_until_ready()`](_autosummary/mergeset.depends.html.md#mergeset.depends.wait_until_ready).                                                                                                                                                                   |
| [`StateOf`](_autosummary/mergeset.depends.html.md#mergeset.depends.StateOf)        | 'OPEN'|'MERGED'|'CLOSED', 'merge_commit': sha | None, 'title': str, 'body': str, 'base': branch, 'default_branch': branch, 'repo': 'owner/name'}\`\` (the last three optional; `repo` is the name the repository has now); raises `CapabilityError` when it cannot be read. |
| [`Released`](_autosummary/mergeset.depends.html.md#mergeset.depends.Released)       | `(ref, merge_commit) -> str | bool | None`.                                                                                                                                                                                                                                 |
| [`STALE_TAG_DAYS`](_autosummary/mergeset.depends.html.md#mergeset.depends.STALE_TAG_DAYS) | A newest tag older than the merge by more than this many days says the repository no longer tags its releases (it publishes without a tag), so a tag cannot tell.                                                                                                           |
| [`ReadFile`](_autosummary/mergeset.depends.html.md#mergeset.depends.ReadFile)       | The text of a file at a repository's default branch, or `None` when it has none: `(repo, path) -> str | None`.                                                                                                                                                              |
| [`CommitTime`](_autosummary/mergeset.depends.html.md#mergeset.depends.CommitTime)     | `(repo, sha) -> datetime`.                                                                                                                                                                                                                                                  |
| [`CurrentName`](_autosummary/mergeset.depends.html.md#mergeset.depends.CurrentName)    | `repo -> str | None`.                                                                                                                                                                                                                                                       |
| [`RegistryOf`](_autosummary/mergeset.depends.html.md#mergeset.depends.RegistryOf)     | What PyPI says of a package, or `None` when it has no such package: `name -> Registry`.                                                                                                                                                                                     |
| [`Contains`](_autosummary/mergeset.depends.html.md#mergeset.depends.Contains)       | `(ref, merge_commit, version) -> True | False | None`; `None` when nothing in the repository can say.                                                                                                                                                                       |
| [`NO_NEXT_NUMBER`](_autosummary/mergeset.depends.html.md#mergeset.depends.NO_NEXT_NUMBER) | `1.0.1 to 1.0.2`, `1.0.1 => 1.0.2`, `"1.0.1" to version "1.0.2"` release the second.                                                                                                                                                                                        |

### Functions

| [`check`](_autosummary/mergeset.depends.html.md#mergeset.depends.check)(refs, \*[, change, repo, state_of, ...])    | Whether a change that declares `refs` may land now.                                                                                                                                                                                                          |
|----------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`check_change`](_autosummary/mergeset.depends.html.md#mergeset.depends.check_change)(ref, \*[, body, state_of, ...])      | Read change `ref`'s description (or take `body`) and check what it declares: the one entry point a lander asks.                                                                                                                                              |
| [`declared`](_autosummary/mergeset.depends.html.md#mergeset.depends.declared)(text, \*[, repo])                        | The changes a description declares it depends on, in order, without repeats.                                                                                                                                                                                 |
| [`default_released`](_autosummary/mergeset.depends.html.md#mergeset.depends.default_released)(ref, merge_commit)               | The default `released`: [`mergeset.releases.package_release()`](_autosummary/mergeset.releases.html.md#mergeset.releases.package_release), which judges each package the change touched (imported when asked: it is built on this module).              |
| [`dependency_state`](_autosummary/mergeset.depends.html.md#mergeset.depends.dependency_state)(ref, \*[, state_of, released])   | Where one dependency stands, under the name its repository has now.                                                                                                                                                                                          |
| [`describe`](_autosummary/mergeset.depends.html.md#mergeset.depends.describe)(report)                                  | The report in a few lines, for a person or a model.                                                                                                                                                                                                          |
| [`first_release_since`](_autosummary/mergeset.depends.html.md#mergeset.depends.first_release_since)(merged_at, uploads, contains) | The first version uploaded at or after `merged_at` that contains the merge; `False` when there is none, or an [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased) that says which one was passed over and how to go on if it does contain the merge. |
| [`gh_commit_time`](_autosummary/mergeset.depends.html.md#mergeset.depends.gh_commit_time)(repo, sha)                         | When the commit was committed, from the GitHub API.                                                                                                                                                                                                          |
| [`gh_current_name`](_autosummary/mergeset.depends.html.md#mergeset.depends.gh_current_name)(repo)                             | The name `repo` has now: GitHub answers for a repository under the names it had, until another one takes the name.                                                                                                                                           |
| [`gh_read_file`](_autosummary/mergeset.depends.html.md#mergeset.depends.gh_read_file)(repo, path, \*[, at])                | `path` of `repo` at a commit or tag (default: its default branch), or `None` when there is none.                                                                                                                                                             |
| [`gh_release_contains`](_autosummary/mergeset.depends.html.md#mergeset.depends.gh_release_contains)(ref, merge_commit, version)   | Whether release `version` contains the merge, from the repository's own marks of that release, strongest first.                                                                                                                                              |
| [`gh_state`](_autosummary/mergeset.depends.html.md#mergeset.depends.gh_state)(ref)                                     | The default `state_of`: the pull request and its repository's default branch, in one GraphQL call.                                                                                                                                                           |
| [`if_never_released`](_autosummary/mergeset.depends.html.md#mergeset.depends.if_never_released)(index, registry)                | What to add to the name of a package that may never be released on `index`, so that nobody waits for it for ever.                                                                                                                                            |
| [`is_home_of`](_autosummary/mergeset.depends.html.md#mergeset.depends.is_home_of)(registry, repo, \*[, current_name])    | Whether the package's own links point at `repo` (a name PyPI gives to a stranger is not this repository's release), under the name it has or one it had: a release keeps the address of the day it was made.                                                 |
| [`landing_order`](_autosummary/mergeset.depends.html.md#mergeset.depends.landing_order)(needs)                              | Every change in `needs` (and every change they need), each after what it needs.                                                                                                                                                                              |
| [`parse_ref`](_autosummary/mergeset.depends.html.md#mergeset.depends.parse_ref)(text, \*[, repo])                       | One reference: a PR url, `owner/name#N`, or `#N` in `repo`.                                                                                                                                                                                                  |
| [`pypi_registry`](_autosummary/mergeset.depends.html.md#mergeset.depends.pypi_registry)(name, \*[, timeout])                | PyPI's record of `name`: released versions with upload times (yanked files and pre-releases left out, which a plain `pip install` would not take) and the project's home links.                                                                              |
| [`registry_json`](_autosummary/mergeset.depends.html.md#mergeset.depends.registry_json)(registry, url, \*[, timeout])       | The JSON object a package registry serves at `url`, `None` for a 404.                                                                                                                                                                                        |
| [`registry_release`](_autosummary/mergeset.depends.html.md#mergeset.depends.registry_release)(ref, merge_commit, \*[, ...])    | The registry's first release of the root Python package that holds the merge.                                                                                                                                                                                |
| [`same_version`](_autosummary/mergeset.depends.html.md#mergeset.depends.same_version)(one, other)                          | Whether two texts say the same numbers: zeros before a number, or at the end, and a `v` say nothing.                                                                                                                                                         |
| [`tag_release`](_autosummary/mergeset.depends.html.md#mergeset.depends.tag_release)(ref, merge_commit)                    | The newest tag (by commit date) contains the merge: the fallback of [`registry_release()`](_autosummary/mergeset.depends.html.md#mergeset.depends.registry_release).                                                                                                                     |
| [`version_spellings`](_autosummary/mergeset.depends.html.md#mergeset.depends.version_spellings)(version)                        | How a repository may write a `version` of its index, as it is there first: PyPI drops the zeros that a date (a year and a month) is written with.                                                                                                            |
| [`wait_until_ready`](_autosummary/mergeset.depends.html.md#mergeset.depends.wait_until_ready)(ask, \*, timeout[, ...])         | Ask again every `interval` seconds until ready, blocked, or `timeout`.                                                                                                                                                                                       |

### Classes

| [`ChangeRef`](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef)(repo, number[, needs])            | A change in a repository on the forge, as a dependency names it.                |
|----------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------|
| [`DependencyState`](_autosummary/mergeset.depends.html.md#mergeset.depends.DependencyState)(ref, status, reason[, ...]) | One declared dependency, and whether the change that declares it may land.      |
| [`DependsReport`](_autosummary/mergeset.depends.html.md#mergeset.depends.DependsReport)(change[, dependencies, ...])  | Every declared dependency of one change, and whether it may land now.           |
| [`Registry`](_autosummary/mergeset.depends.html.md#mergeset.depends.Registry)([uploads, homes])                  | What a package index says of one package.                                       |
| [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased)(what)                            | Falsy: landed, and `what` (the packages, for a person) is not yet in a release. |

### mergeset.depends.CALL_TIMEOUT *= 30.0*

Seconds one `gh` call may take.

### *class* mergeset.depends.ChangeRef(repo, number, needs=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A change in a repository on the forge, as a dependency names it.

`needs` is what the declaring line asked: [`LANDED`](_autosummary/mergeset.depends.html.md#mergeset.depends.LANDED), `RELEASED`, or
`None` (let the `released` strategy decide). The repository is compared without
case, as the forge does.

```pycon
>>> str(ChangeRef('Owner/Lib', 12))
'owner/lib#12'
>>> ChangeRef('owner/lib', 12).url
'https://github.com/owner/lib/pull/12'
```

### mergeset.depends.CommitTime

`(repo, sha) -> datetime`.

* **Type:**
  When a commit was made

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], `datetime`]

### mergeset.depends.Contains

`(ref, merge_commit, version) ->
True | False | None`; `None` when nothing in the repository can say.

* **Type:**
  Whether the release `version` contains the merge

alias of `Callable`[[[`ChangeRef`](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`bool`](https://docs.python.org/3/builtins/functions.html#bool) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### mergeset.depends.CurrentName

`repo -> str | None`.

* **Type:**
  The name a repository has now, given one it has or had

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### *class* mergeset.depends.DependencyState(ref, status, reason, title='', merge_commit=None, release=None, also_named=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One declared dependency, and whether the change that declares it may land.

#### also_named *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[ChangeRef](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef), ...]* *= ()*

`ref` as the lines that declare it name it, where that is an older name of its
repository.

### *class* mergeset.depends.DependsReport(change, dependencies=(), errors=(), ref=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Every declared dependency of one change, and whether it may land now.

#### errors *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]* *= ()*

the change must not land on them unread.

* **Type:**
  Declarations that could not be read

#### ref *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[ChangeRef](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef)]* *= None*

The change asking, under the name its repository has now ([`check_change()`](_autosummary/mergeset.depends.html.md#mergeset.depends.check_change)).

### mergeset.depends.FOLLOW *= 20*

each is
a `gh` call, and the answer without them is already “not yet”.

* **Type:**
  How many changes, besides a change’s own dependencies, are read to find a cycle

### mergeset.depends.LANDED *= 'landed'*

merged is enough, or a
release must contain it. Absent, the `released` strategy decides.

* **Type:**
  What a line may ask of a dependency, after the reference

### mergeset.depends.NO_NEXT_NUMBER *= '(?![\\\\"\\'\`]?\\\\s\*(?:[Tt][Oo]\\\\b|[-=]>|\\\\u2192)\\\\s\*(?:[Vv]ersion\\\\s+)?[\\\\"\\'\`]?[Vv]?\\\\d)'*

`1.0.1 to 1.0.2`, `1.0.1 =>
1.0.2`, `"1.0.1" to version "1.0.2"` release the second.

* **Type:**
  Not before another number that the subject goes on to

### mergeset.depends.POLL_SECONDS *= 30.0*

Default seconds between two looks in [`wait_until_ready()`](_autosummary/mergeset.depends.html.md#mergeset.depends.wait_until_ready).

### mergeset.depends.READY *= 'ready'*

The four states a dependency is reported in.

### mergeset.depends.ReadFile

The text of a file at a repository’s default branch, or `None` when it has none:
`(repo, path) -> str | None`.

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### *class* mergeset.depends.Registry(uploads=(), homes=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What a package index says of one package.

#### homes *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]* *= ()*

its own,
from the project URLs, or empty when it names none.

* **Type:**
  The repository addresses the package names as its home (lower case)

#### uploads *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [datetime](https://docs.python.org/3/library/datetime.html#datetime.datetime)], ...]* *= ()*

`[(version, uploaded_at)]` for released (not yanked, not pre-release) versions.

### mergeset.depends.RegistryOf

What PyPI says of a package, or `None` when it has no such package:
`name -> Registry`.

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Registry`](_autosummary/mergeset.depends.html.md#mergeset.depends.Registry) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### mergeset.depends.Released

`(ref, merge_commit) -> str | bool | None`.
A release name (a tag, a version, `name@version`, or several joined by commas) or
`True`: released. `False` or `''`: the repository
makes releases and none contains it yet. `None`: the repository makes no
releases, so landing is all a consumer can wait for. `ref` has the name its repository
has now, whatever the line that declares it says. An [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased) is a
`False` that says what is still to be released.

* **Type:**
  Whether a landed change is released

alias of `Callable`[[[`ChangeRef`](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`bool`](https://docs.python.org/3/builtins/functions.html#bool) | [`None`](https://docs.python.org/3/builtins/constants.html#None) | [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased)]

### mergeset.depends.STALE_TAG_DAYS *= 30*

A newest tag older than the merge by more than this many days says the repository
no longer tags its releases (it publishes without a tag), so a tag cannot tell.

### mergeset.depends.StateOf

‘OPEN’|’MERGED’|’CLOSED’,
‘merge_commit’: sha | None, ‘title’: str, ‘body’: str, ‘base’: branch,
‘default_branch’: branch, ‘repo’: ‘owner/name’}\`\` (the last three optional; `repo` is
the name the repository has now); raises `CapabilityError` when it cannot be read.

* **Type:**
  Where a change’s state comes from
* **Type:**
  ```
  ``
  ```

  ref -> {‘state’

alias of `Callable`[[[`ChangeRef`](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef)], [`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)]

### mergeset.depends.TRAILER *= 'Depends-On'*

The trailer a description declares a dependency with (Zuul’s word).

### *class* mergeset.depends.Unreleased(what)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Falsy: landed, and `what` (the packages, for a person) is not yet in a release.

```pycon
>>> bool(Unreleased('lib-js'))
False
```

### mergeset.depends.check(refs, \*, change='', repo=None, state_of=<function gh_state>, released=<function default_released>, workers=8)

Whether a change that declares `refs` may land now. The dependencies are read
in parallel (`workers` at a time), and reported in the order given, each once and
under the name its repository has now. `repo` is the one the change is in, for a
dependency that is there too but was written with an older name (`_in_place()`).

```pycon
>>> states = {1: 'MERGED', 2: 'OPEN'}
>>> state_of = lambda r: {'state': states[r.number], 'merge_commit': 'c'}
>>> r = check([ChangeRef('a/b', 1), ChangeRef('a/b', 2)], change='me/app#5',
...           state_of=state_of, released=lambda ref, sha: None)
>>> r.ready, [str(d.ref) for d in r.waiting]
(False, ['a/b#2'])
```

* **Return type:**
  [`DependsReport`](_autosummary/mergeset.depends.html.md#mergeset.depends.DependsReport)

### mergeset.depends.check_change(ref, \*, body=None, state_of=<function gh_state>, released=<function default_released>, follow=20)

Read change `ref`’s description (or take `body`) and check what it declares:
the one entry point a lander asks.

Reading the change itself raises (`CapabilityError`): its caller decides what an
unreadable change means. The report’s `ref` is the change under the name its
repository has now; with `body`, `state_of` is asked about it as well, unless
`body` declares nothing. A declaration that cannot be read is in the report’s
`errors`, and the report is not ready.

A dependency that is still open may wait for `ref` in turn. To see it, what the open
changes declare is read too, each once: those of the report, `ref`, and at most
`follow` others.

```pycon
>>> check_change(ChangeRef('o/app', 5), body='Depends-On: the library').errors
("cannot read 'the library' in a Depends-On line: write a pull request url, owner/name#N or #N, optionally followed by (landed) or (released), one or more per line separated by commas",)
```

* **Return type:**
  [`DependsReport`](_autosummary/mergeset.depends.html.md#mergeset.depends.DependsReport)

### mergeset.depends.declared(text, `*`, repo=None)

The changes a description declares it depends on, in order, without repeats.

`repo` (`owner/name`) is the repository the description belongs to, for `#N`.
A reference that cannot be read raises `ValueError`: a declaration nobody can
check must not pass as no declaration. Lines in HTML comments, code blocks and
quotes are examples, not declarations. A line may be bold or a list item, and an
empty one may be followed by a list of what it names. Declared twice, a change keeps
its strongest ask.
A change in `repo` itself that asks nothing needs only to land
(`_in_place()`): the declaring change is built on that repository’s default
branch. Without `repo`, every dependency follows the release rule.

```pycon
>>> declared('''Body.
... Depends-On: a/b#1, https://github.com/c/d/pull/2
... depends-on: #3 and e/f#4.
... > Depends-On: q/q#9
... <!-- Depends-On: q/q#8 -->
... ````
... ```
... Depends-On: x/y#4
... ````
... Depends-On: a/b#1 (released)''', repo='me/app')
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
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`ChangeRef`](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.depends.default_released(ref, merge_commit)

The default `released`: [`mergeset.releases.package_release()`](_autosummary/mergeset.releases.html.md#mergeset.releases.package_release), which judges
each package the change touched (imported when asked: it is built on this module).

* **Return type:**
  [`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`None`](https://docs.python.org/3/builtins/constants.html#None), [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased)]

### mergeset.depends.dependency_state(ref, \*, state_of=<function gh_state>, released=<function default_released>)

Where one dependency stands, under the name its repository has now. Never raises
for a dependency it cannot read: that is `UNKNOWN`, which is not ready.

```pycon
>>> merged = lambda ref: {'state': 'MERGED', 'merge_commit': 'abc', 'title': 't'}
>>> dependency_state(ChangeRef('a/b', 1), state_of=merged,
...                  released=lambda ref, sha: None).status
'ready'
>>> dependency_state(ChangeRef('a/b', 1), state_of=merged,
...                  released=lambda ref, sha: False).reason
'landed, not yet in a release'
```

* **Return type:**
  [`DependencyState`](_autosummary/mergeset.depends.html.md#mergeset.depends.DependencyState)

### mergeset.depends.describe(report)

The report in a few lines, for a person or a model.

```pycon
>>> print(describe(DependsReport('me/app#5')))
me/app#5 declares no dependency (no Depends-On line): nothing to wait for.
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.depends.first_release_since(merged_at, uploads, contains)

The first version uploaded at or after `merged_at` that contains the merge;
`False` when there is none, or an [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased) that says which one was passed
over and how to go on if it does contain the merge.

A version nobody can place (`contains` answers `None`) is taken to contain it,
unless it continues an older line (`_continues_an_older_line()`), which is built
from a branch of its own. `contains` can also answer an [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased): no, as
far as it can tell, with what to say of it.

```pycon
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
```

* **Return type:**
  [`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased)]

### mergeset.depends.gh_commit_time(repo, sha)

When the commit was committed, from the GitHub API.

* **Return type:**
  [`datetime`](https://docs.python.org/3/library/datetime.html#datetime.datetime)

### mergeset.depends.gh_current_name(repo)

The name `repo` has now: GitHub answers for a repository under the names it had,
until another one takes the name. `None` when there is none by that name, or GitHub
shows it to nobody (HTTP 451, a takedown). Not remembered: it may change.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.depends.gh_read_file(repo, path, `*`, at=None)

`path` of `repo` at a commit or tag (default: its default branch), or `None`
when there is none.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.depends.gh_release_contains(ref, merge_commit, version)

Whether release `version` contains the merge, from the repository’s own marks of
that release, strongest first.

1. A tag named `X` or `vX`: it names the commit that was built (a bump commit that
   was replayed onto a branch that moved during the run sits above the merge without
   containing it, so the commit alone cannot be trusted).
2. Failing a tag, the oldest of the latest commits touching `pyproject.toml` whose
   subject is a bump to `X` (`Updated version to X`, `Bump version to X`).

`None` when neither exists: the repository cannot say.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool)]

### mergeset.depends.gh_state(ref)

The default `state_of`: the pull request and its repository’s default branch,
in one GraphQL call.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### mergeset.depends.if_never_released(index, registry)

What to add to the name of a package that may never be released on `index`, so
that nobody waits for it for ever.

```pycon
>>> from datetime import datetime
>>> if_never_released("PyPI", Registry((("1.0", datetime(2024, 5, 1)),)))
' (last on PyPI on 2024-05-01: if it is not released there, write (landed) after the reference)'
>>> if_never_released("npm", Registry())
' (not on npm yet: if it is not released there, write (landed) after the reference)'
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.depends.is_home_of(registry, repo, \*, current_name=<function gh_current_name>)

Whether the package’s own links point at `repo` (a name PyPI gives to a stranger
is not this repository’s release), under the name it has or one it had: a release
keeps the address of the day it was made. A package that names no home at all is taken.
When a link cannot be read and no other one is `repo`, that is an error, not a “no”.

```pycon
>>> moved = {'old/lib': 'new/lib', 'new/lib': 'new/lib'}.get
>>> record = Registry(homes=('https://github.com/old/lib/issues',))
>>> is_home_of(record, 'new/lib', current_name=moved)
True
>>> is_home_of(record, 'new/other', current_name=moved)
False
```

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### mergeset.depends.landing_order(needs)

Every change in `needs` (and every change they need), each after what it needs.

`needs` maps a change to the changes it declares. They are told apart by their
names, so take both from the reports of [`check_change()`](_autosummary/mergeset.depends.html.md#mergeset.depends.check_change) (`ref`, and that of each
dependency), which have the name of now for a repository that moved. A cycle cannot be
landed in any order; it raises a `MergesetError` naming it.

```pycon
>>> a, b, c = ChangeRef('o/a', 1), ChangeRef('o/b', 2), ChangeRef('o/c', 3)
>>> [str(r) for r in landing_order({c: [a, b], b: [a]})]
['o/a#1', 'o/b#2', 'o/c#3']
>>> landing_order({a: [b], b: [a]})
Traceback (most recent call last):
  ...
mergeset.base.MergesetError: these changes depend on each other in a cycle, so no order lands them: o/a#1 -> o/b#2 -> o/a#1
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`ChangeRef`](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.depends.parse_ref(text, `*`, repo=None)

One reference: a PR url, `owner/name#N`, or `#N` in `repo`.

```pycon
>>> parse_ref('https://github.com/a/b/pull/7')
ChangeRef(repo='a/b', number=7, needs=None)
>>> parse_ref('#7', repo='a/b')
ChangeRef(repo='a/b', number=7, needs=None)
>>> parse_ref('#7')
Traceback (most recent call last):
  ...
ValueError: '#7' names no repository; write owner/name#7
```

* **Return type:**
  [`ChangeRef`](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef)

### mergeset.depends.pypi_registry(name, `*`, timeout=30.0)

PyPI’s record of `name`: released versions with upload times (yanked files and
pre-releases left out, which a plain `pip install` would not take) and the project’s
home links. `None` when PyPI has no such package; `CapabilityError` when it
cannot be read or answers in a shape this does not know.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Registry`](_autosummary/mergeset.depends.html.md#mergeset.depends.Registry)]

### mergeset.depends.registry_json(registry, url, `*`, timeout=30.0)

The JSON object a package registry serves at `url`, `None` for a 404.
`CapabilityError`, naming `registry`, when it cannot be read.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

### mergeset.depends.registry_release(ref, merge_commit, \*, read_file=<function gh_read_file>, commit_time=<functools._lru_cache_wrapper object>, registry_of=<function pypi_registry>, contains=<function gh_release_contains>, current_name=<function gh_current_name>, fallback=None)

The registry’s first release of the root Python package that holds the merge.

For a repository that publishes a Python package (a `[project].name` in its default
branch’s `pyproject.toml`, that PyPI knows and whose project links point back to the
repository), the candidates are the released versions (no pre-releases, no yanked
files) uploaded at or after the merge commit’s time. Time only picks candidates: a
release built before the merge can be uploaded after it (queued publish runs, a hotfix
from another branch), so each one is confirmed by `contains` where the repository
says which commit made it (its bump commit, or a tag). Where it cannot say, the upload
time decides. The first confirmed version’s name is returned; `False` when none was
published since.

`fallback` (default [`tag_release()`](_autosummary/mergeset.depends.html.md#mergeset.depends.tag_release)) decides for a repository that is not a
published Python package: no `pyproject.toml` or `[project]` name, a name PyPI does
not know or one that belongs to another project, or a package whose last upload is
more than [`STALE_TAG_DAYS`](_autosummary/mergeset.depends.html.md#mergeset.depends.STALE_TAG_DAYS) older than the merge (perhaps it no longer publishes
there). When a package that PyPI ties to this repository is in that last case and the
repository has no tag either, its next release is not out yet: it waits, and says so.
A registry that cannot be read raises `CapabilityError` (the dependency is then
unknown, never ready).

Only the root package is asked: [`mergeset.releases.package_release()`](_autosummary/mergeset.releases.html.md#mergeset.releases.package_release) is built on
this one and tells apart a change to another package of the same repository.

* **Return type:**
  [`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`None`](https://docs.python.org/3/builtins/constants.html#None), [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased)]

### mergeset.depends.same_version(one, other)

Whether two texts say the same numbers: zeros before a number, or at the end, and
a `v` say nothing. What follows the numbers (`rc1`, `.post1`) is compared as text.

```pycon
>>> same_version('2026.01.1', '2026.1.1'), same_version('v1.2', '1.2.0')
(True, True)
>>> same_version('1.2', '1.2.1'), same_version('1.2.0rc1', '1.2.0')
(False, False)
```

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### mergeset.depends.tag_release(ref, merge_commit)

The newest tag (by commit date) contains the merge: the fallback of [`registry_release()`](_autosummary/mergeset.depends.html.md#mergeset.depends.registry_release).

A repository with no tags makes no releases (`None`). Otherwise its newest tag
either contains the merge commit (its name is returned) or does not (`False`):
a release made after the merge contains it, one made before does not.

This reads a tag as a release, which a release workflow that tags what it
publishes makes true. Two cases it cannot tell, and says so rather than guess: a
newest tag much older than the merge ([`STALE_TAG_DAYS`](_autosummary/mergeset.depends.html.md#mergeset.depends.STALE_TAG_DAYS)), from a repository
that publishes without tagging, raises `ValueError` (the dependency is then
unknown, never ready). A repository holding several packages, tagged per package
(`name@1.2.3`), reads any package’s later release as one; both need a
registry-aware `released=` that asks for the package’s version.

* **Return type:**
  [`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### mergeset.depends.version_spellings(version)

How a repository may write a `version` of its index, as it is there first: PyPI
drops the zeros that a date (a year and a month) is written with.

```pycon
>>> version_spellings('1.2.0')
('1.2.0',)
>>> version_spellings('2026.1.3')
('2026.1.3', '2026.01.3', '2026.1.03', '2026.01.03')
>>> version_spellings('2026.11.3'), version_spellings('24.4')
(('2026.11.3', '2026.11.03'), ('24.4', '24.04'))
>>> version_spellings('75.3.2'), version_spellings('26.0.1')
(('75.3.2',), ('26.0.1',))
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.depends.wait_until_ready(ask, \*, timeout, interval=30.0, sleep=<built-in function sleep>, clock=<built-in function monotonic>)

Ask again every `interval` seconds until ready, blocked, or `timeout`.

A blocked dependency ends the wait at once: no amount of time lands a change that
was closed, or waits for the change in turn. The last report is returned either way; read its `ready`.

```pycon
>>> answers = iter([False, False, True])
>>> ask = lambda: DependsReport('x', (DependencyState(
...     ChangeRef('a/b', 1), READY if next(answers) else WAITING, ''),))
>>> wait_until_ready(ask, timeout=60, interval=1, sleep=lambda s: None).ready
True
```

* **Return type:**
  [`DependsReport`](_autosummary/mergeset.depends.html.md#mergeset.depends.DependsReport)


# _autosummary/mergeset.gitops.html.md

# mergeset.gitops

Git primitives: the cheap pre-oracles and the isolated merge.

Two very different costs live here, and keeping them apart is the point:

- **Cheap** (milliseconds, no working tree): `git merge-tree --write-tree`
  answers “do these two changes conflict textually?” and `git diff --name-only`
  answers “which files does this change touch?”. Everything these two can decide
  must never reach the expensive oracle.
- **Expensive** (seconds to minutes): actually materializing a merged tree in a
  throwaway worktree so a test suite can run on it.

### Module Attributes

| [`MIN_GIT_VERSION`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.MIN_GIT_VERSION)   | `git merge-tree --write-tree` needs this; it is also when `--merge-base` landed.   |
|--------------------------------------------------------------------|------------------------------------------------------------------------------------|
| [`OWN_GROUP`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.OWN_GROUP)         | How a process is started that a Ctrl-C in the terminal must not reach.             |
| [`TEMP_ROOT_PREFIX`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.TEMP_ROOT_PREFIX)  | Prefix of the temporary folder made to hold one worktree.                          |

### Functions

| [`add_worktree`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.add_worktree)(repo, path, commit, \*[, check])     | A detached worktree of `commit` at `path`; [`git()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.git)'s result.                                                                                                     |
|----------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`branch_names`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.branch_names)(repo, ref)                           | The name of the branch that `ref` names, its own or a remote's (`origin/main` names `main`), and `ref` as given.                                                                                                |
| [`changed_files`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.changed_files)(repo, base, head)                   | Files a change touches, as `git diff --name-only base...head`.                                                                                                                                                  |
| [`changed_paths_status`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.changed_paths_status)(repo, base, head)            | `(status, path)` for each file a change touches: `A`, `M` or `D`.                                                                                                                                               |
| [`check_git_capability`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.check_git_capability)()                            | Raise a fixable error if git is missing or too old for `merge-tree`.                                                                                                                                            |
| [`create_integration_branch`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.create_integration_branch)(repo, name, base, ...)  | Create a local branch holding `base` + all heads, for manual testing.                                                                                                                                           |
| [`git`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.git)(repo, \*args[, check, timeout, input, apart]) | Run `git -C repo *args`, reading `input`, and capture its output.                                                                                                                                               |
| [`git_names`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.git_names)(repo, \*args)                           | What `git -C repo *args -z` lists, each entry as it is; empty when it fails.                                                                                                                                    |
| [`git_version`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.git_version)()                                     | The installed git version as a tuple, e.g. `(2, 50, 1)`.                                                                                                                                                        |
| [`is_ancestor`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.is_ancestor)(repo, ancestor, descendant)           | True iff `ancestor` is reachable from `descendant` (or equal to it).                                                                                                                                            |
| [`merge_base`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.merge_base)(repo, a, b)                            | Best common ancestor of `a` and `b`.                                                                                                                                                                            |
| [`merge_sequence`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.merge_sequence)(repo, base, heads)                 | Merge every head onto `base`, one at a time, without any worktree.                                                                                                                                              |
| [`merged_worktree`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.merged_worktree)(repo, base, heads, \*[, ...])     | Materialize `base` plus every head in a worktree, ready for validation.                                                                                                                                         |
| [`pairwise_textual_conflicts`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.pairwise_textual_conflicts)(repo, base, heads)     | Yield `(id_a, id_b, files)` for every pair that conflicts textually.                                                                                                                                            |
| [`persistent_worktree`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.persistent_worktree)(repo, base, path)             | Create (once) a worktree meant to be reused across many evaluations.                                                                                                                                            |
| [`printable`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.printable)(text)                                   | `text` as any UTF-8 file or terminal takes it: a byte that was not UTF-8 in a file name (see [`git()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.git)) is written `\xe9`, any other half of a character `\ud83d`. |
| [`remove_if_empty`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.remove_if_empty)(folder)                           | Remove `folder` if nothing is in it; leave it alone otherwise.                                                                                                                                                  |
| [`remove_worktree`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.remove_worktree)(repo, path)                       | Remove the worktree at `path`, and what git keeps about it.                                                                                                                                                     |
| [`resolve`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.resolve)(repo, rev)                                | Full sha of `rev`.                                                                                                                                                                                              |
| [`shown_name`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.shown_name)(name)                                  | A file name for a person to read, on one line: [`printable()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.printable), and what a terminal or a page would obey rather than show (a newline, an escape) is escaped.       |
| [`singleton_textual_conflicts`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.singleton_textual_conflicts)(repo, base, heads)    | Yield `(id, files)` for every change that will not even merge onto base.                                                                                                                                        |
| [`textual_conflict`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.textual_conflict)(repo, base, head_a, head_b)      | Conflicting files if merging both heads onto `base` clashes textually.                                                                                                                                          |

### Classes

| [`GitResult`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.GitResult)(returncode, stdout, stderr)   | Raw result of one git invocation.                                      |
|------------------------------------------------------------------------------------------|------------------------------------------------------------------------|
| [`SequenceMerge`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.SequenceMerge)(ok[, commit, ...])        | Result of merging changes onto a base entirely in the object database. |

### *class* mergeset.gitops.GitResult(returncode, stdout, stderr)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Raw result of one git invocation.

#### *property* ok *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff git exited 0.

### mergeset.gitops.MIN_GIT_VERSION *= (2, 38)*

`git merge-tree --write-tree` needs this; it is also when `--merge-base` landed.

### mergeset.gitops.OWN_GROUP *= {'start_new_session': True}*

How a process is started that a Ctrl-C in the terminal must not reach.

### *class* mergeset.gitops.SequenceMerge(ok, commit=None, conflicting_files=(), order=(), detail='')

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Result of merging changes onto a base entirely in the object database.

#### commit *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Commit holding base + every merged head, when the whole sequence was clean.

#### order *: [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= ()*

The changes merged so far; the last one is the one that conflicted.

### mergeset.gitops.TEMP_ROOT_PREFIX *= 'mergeset-'*

Prefix of the temporary folder made to hold one worktree.

### mergeset.gitops.add_worktree(repo, path, commit, `*`, check=False)

A detached worktree of `commit` at `path`; [`git()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.git)’s result.

### mergeset.gitops.branch_names(repo, ref)

The name of the branch that `ref` names, its own or a remote’s (`origin/main`
names `main`), and `ref` as given. `HEAD`, `@{u}` and a sha name no branch,
even when one is there.

```pycon
>>> sorted(branch_names('.', 'no-such-ref'))
['no-such-ref']
```

* **Return type:**
  [`FrozenSet`](https://docs.python.org/3/library/typing.html#typing.FrozenSet)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.gitops.changed_files(repo, base, head)

Files a change touches, as `git diff --name-only base...head`.

The three-dot form is deliberate: it compares against the merge base, so a
change is measured by what *it* did, not by what happened on base meanwhile.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.gitops.changed_paths_status(repo, base, head)

`(status, path)` for each file a change touches: `A`, `M` or `D`.

Three-dot, like [`changed_files()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.changed_files), and without rename detection: a
renamed file is the old path removed and the new one added, which is what
it is to a test runner (the old test id is gone).

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.gitops.check_git_capability()

Raise a fixable error if git is missing or too old for `merge-tree`.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.gitops.create_integration_branch(repo, name, base, heads, `*`, force=False)

Create a local branch holding `base` + all heads, for manual testing.

Only ever creates *new* local branches. Never touches an existing branch
unless `force` is passed explicitly, and never pushes anything.

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]
* **Returns:**
  `(created, message)`.

### mergeset.gitops.git(repo, \*args, check=False, timeout=None, input=None, apart=False)

Run `git -C repo *args`, reading `input`, and capture its output.

The output is git’s own, line endings included. A file name can hold bytes that are not
UTF-8: they come back as lone surrogates, and are the same bytes again in a path or an
argument ([`shown_name()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.shown_name) or [`printable()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.printable) before writing one).
A Ctrl-C in the terminal reaches git too, unless it runs `apart`.

```pycon
>>> git('.', 'rev-parse', '--git-dir').ok in (True, False)
True
```

* **Return type:**
  [`GitResult`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.GitResult)

### mergeset.gitops.git_names(repo, \*args)

What `git -C repo *args -z` lists, each entry as it is; empty when it fails.

Without `-z`, git quotes a name that holds a quote or a letter outside ASCII, and
the quoted form names no file; and a name can hold a space, or even a newline. `-z` goes before a `--`.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.gitops.git_version()

The installed git version as a tuple, e.g. `(2, 50, 1)`.

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`int`](https://docs.python.org/3/builtins/functions.html#int), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### mergeset.gitops.is_ancestor(repo, ancestor, descendant)

True iff `ancestor` is reachable from `descendant` (or equal to it).

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### mergeset.gitops.merge_base(repo, a, b)

Best common ancestor of `a` and `b`.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.gitops.merge_sequence(repo, base, heads)

Merge every head onto `base`, one at a time, without any worktree.

The mechanic, which is the cheap heart of the whole tool:

```default
acc = base
for each head:
    tree = git merge-tree --write-tree acc head   # conflict -> non-zero
    acc  = git commit-tree tree -p acc -p head
```

`n` `merge-tree` calls of a few milliseconds each, no checkout, no
working tree, and — when it comes out clean — a real commit that a worktree
can be checked out from only if we actually intend to run tests on it.

Every merge is measured against the accumulated result rather than pairwise,
which is what keeps a stale branch from manufacturing false conflicts.

* **Return type:**
  [`SequenceMerge`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.SequenceMerge)

### mergeset.gitops.merged_worktree(repo, base, heads, `*`, root=None, keep=False, reuse=None)

Materialize `base` plus every head in a worktree, ready for validation.

The merge itself happens in the object database ([`merge_sequence()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.merge_sequence)), so
a conflicted set costs milliseconds and never touches the filesystem at all.
Only a *clean* set gets checked out — which is the only case where anything
wanted to run tests anyway.

Yields `(worktree_path, outcome)`. On a conflict the path is `None` and
the outcome names the change that failed (`outcome.order[-1]`) and the
conflicting files — that attribution is what lets the solver shrink straight
to the suspects instead of halving blindly.

* **Parameters:**
  **reuse** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – An existing worktree to check the merge commit out into, instead
  of creating a fresh one. This is the seam that makes expensive
  per-tree setup (`npm install`, a virtualenv, a build cache)
  survive across evaluations; see
  [`mergeset.validation.staged_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.staged_validation).
* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`MergeOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.MergeOutcome)]]

### mergeset.gitops.pairwise_textual_conflicts(repo, base, heads)

Yield `(id_a, id_b, files)` for every pair that conflicts textually.

`heads` maps change id -> commit-ish. This is the pre-oracle that buys the
most: every pair it finds is a size-2 conflict known before any test runs.
Each pair is merged *onto base*, never against each other — see
[`textual_conflict()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.textual_conflict) for why that distinction is not cosmetic. Each change is put
on the base once, and all its pairs then cost one git process: starting processes is
most of the time here, above all on Windows. A head that is no commit raises before
the first pair.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]

### mergeset.gitops.persistent_worktree(repo, base, path)

Create (once) a worktree meant to be reused across many evaluations.

Reusing one tree is what makes an expensive setup step amortizable: install
dependencies once, then check out each candidate merge into the same
directory. Returns `path`.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.gitops.printable(text)

`text` as any UTF-8 file or terminal takes it: a byte that was not UTF-8 in a
file name (see [`git()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.git)) is written `\xe9`, any other half of a character
`\ud83d`.

```pycon
>>> print(printable(b'caf\xe9 or caf\xc3\xa9'.decode('utf-8', 'surrogateescape')))
caf\xe9 or café
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.gitops.remove_if_empty(folder)

Remove `folder` if nothing is in it; leave it alone otherwise.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.gitops.remove_worktree(repo, path)

Remove the worktree at `path`, and what git keeps about it.

To the end, also when Ctrl-C is pressed meanwhile: whoever presses it once to stop a
check often presses it again, and git stopped half-way leaves the folder.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.gitops.resolve(repo, rev)

Full sha of `rev`.

* **Raises:**
  [**CapabilityError**](_autosummary/mergeset.html.md#mergeset.CapabilityError) – if the revision cannot be resolved in `repo`.
* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.gitops.shown_name(name)

A file name for a person to read, on one line: [`printable()`](_autosummary/mergeset.gitops.html.md#mergeset.gitops.printable), and what a
terminal or a page would obey rather than show (a newline, an escape) is escaped.

```pycon
>>> print(shown_name('café.txt'), shown_name('a\n## b\x1b[2J.txt'))
café.txt a\n## b\x1b[2J.txt
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.gitops.singleton_textual_conflicts(repo, base, heads)

Yield `(id, files)` for every change that will not even merge onto base.

The cheapest check there is, and on real PR sets it fires more than you would
expect: a PR opened against a base branch that has since moved on is green on
GitHub and still unmergeable onto the base you actually care about.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]

### mergeset.gitops.textual_conflict(repo, base, head_a, head_b)

Conflicting files if merging both heads onto `base` clashes textually.

\*\*This chains through `base` on purpose.\*\* Plain `git merge-tree A B`
merges using `merge-base(A, B)`, which is *not* `base` whenever the two
branches were cut at different times — and then it reports base’s own
commits as conflicts. On a real 15-PR set that mistake produced 13
“conflicting” pairs where only 2 were real (measured by TEST on
a real trial). So we merge A onto base first, in the object database, and ask
whether B then conflicts with *that*.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]
* **Returns:**
  `None` when the merge is clean, otherwise the list of conflicted paths
  (possibly empty if git reported a conflict it could not attribute).


# _autosummary/mergeset.history.html.md

# mergeset.history

Failure history: which checks and tests fail, read from the evaluation log, so the likeliest run first.

A merged set’s full validation can take an hour, and the step that fails is often near
the end of it: a test suite that runs after the builds. The evaluation log already
records, for every failing set, the changes it held, the stage that failed and the
tests and files it named. This module turns those rows into predictions, so that a
search can run the checks most likely to fail *first* (test prioritization, predictive
test selection) and stop a failing set in minutes:

- **per test and per file**: every failing row votes for the tests and files it named,
  weighted by recency (a half-life in days), and more strongly when it held one of the
  changes now being judged;
- **per changed file**: a test file the judged changes edit is a candidate even with
  no history (the tests a change brings are the ones likeliest to disagree with the
  others; one it adds is not on the base, so the probe leaves it out), and a failing
  test whose name matches a changed source file is promoted;
- **per stage**: how often each stage of a staged validator failed, and its median
  duration, so a cheap check that has failed before can run in the probe whole;
- **per change**: a failure prior for each change ([`FailureHistory.change_risk()`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory.change_risk)),
  the blame of each failing set shared over its members, against a base rate, with
  rows about an older head of the change discounted. It is the built-in `risk=` of
  [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze) (i2mint/mergeset#75).

[`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze) uses it with `fail_first=True`: before each full validation
of a set, the predicted tests run on their own (the validator’s `rerun`); a set that
fails them fails there, a set that passes them gets the full validation. Nothing here
runs anything: it reads rows.

```pycon
>>> from mergeset.base import Evaluation, Stage, ValidationOutcome, Verdict
>>> rows = [
...     Evaluation(frozenset({'a', 'b'}), Verdict.FAIL, stage=Stage.VALIDATE,
...                validation=ValidationOutcome(False, failing_files=['t/x.test.ts'])),
...     Evaluation(frozenset({'c'}), Verdict.PASS),
... ]
>>> history = FailureHistory.from_rows(rows)
>>> history.predict(changes={'a'}).files
('t/x.test.ts',)
>>> round(history.change_risk('a'), 2) > round(history.change_risk('c'), 2)
True
```

### Functions

| [`is_test_file`](_autosummary/mergeset.history.html.md#mergeset.history.is_test_file)(path)              | Whether `path` looks like a test file.                                       |
|----------------------------------------------------------------------------------|------------------------------------------------------------------------------|
| [`order_by_risk`](_autosummary/mergeset.history.html.md#mergeset.history.order_by_risk)(changes, risk_of) | `changes` riskiest first (ties by id), the order a halving search splits in. |

### Classes

| [`FailFirst`](_autosummary/mergeset.history.html.md#mergeset.history.FailFirst)([max_tests, half_life_days, ...])       | How to choose and run the checks likeliest to fail (`analyze(fail_first=...)`).   |
|----------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------|
| [`Failure`](_autosummary/mergeset.history.html.md#mergeset.history.Failure)(subset[, at, heads, tests, files, stage]) | One failing evaluation, as the history keeps it.                                  |
| [`FailureHistory`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory)([failures, judged, exposure, ...]) | What the log says failed, and how often each stage failed and took.               |
| [`Prediction`](_autosummary/mergeset.history.html.md#mergeset.history.Prediction)([tests, files, by_stage, stages, ...]) | The checks a probe should run first, best first.                                  |

### *class* mergeset.history.FailFirst(max_tests=10, half_life_days=14.0, change_affinity=3.0, file_affinity=1.0, touched_weight=0.5, stale_head=0.5, max_stage_seconds=300.0, min_score=0.0)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

How to choose and run the checks likeliest to fail (`analyze(fail_first=...)`).

* **Parameters:**
  * **max_tests** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – At most this many tests (or test files) in one probe.
  * **half_life_days** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – A failure this many days old counts half as much as one today.
  * **change_affinity** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Extra weight of a failure that held one of the judged changes
    (`1 + change_affinity` times). The per-change signal.
  * **file_affinity** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Extra weight of a failing test whose name matches a file the
    judged changes touch. The per-file signal.
  * **touched_weight** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Score of a test file the judged changes add or edit, history
    or not.
  * **stale_head** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Weight of a failure that held an *older* head of a judged change
    (it may since have been fixed).
  * **max_stage_seconds** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – A whole stage of a staged validator joins the probe when it
    failed before and its median *completed* run (exit 0) is at most this many
    seconds; `0` keeps whole stages out. Failing runs are not counted: a
    stage that stops at its first failure looks short when it fails and costs
    its whole length when it passes, which a probe on the base always does.
  * **min_score** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Tests scoring at most this are not probed.

```pycon
>>> FailFirst().max_tests
10
```

### *class* mergeset.history.Failure(subset, at=None, heads=dict(), tests=(), files=(), stage='')

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One failing evaluation, as the history keeps it.

#### files *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)], ...]* *= ()*

`(stage or "", file)` for each failing file the row named.

#### stage *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)* *= ''*

The stage that failed, when the validator was staged.

#### tests *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)], ...]* *= ()*

`(stage or "", test id)` for each failing test the row named.

### *class* mergeset.history.FailureHistory(failures=list(), judged=0, exposure=dict(), stage_failures=Counter(), stage_seconds=dict(), settings=FailFirst())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What the log says failed, and how often each stage failed and took.

Build it with [`from_rows()`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory.from_rows) (an [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog) iterates as
rows; pass `log.rows` to read rows about other bases and heads too, which is the
point: history outlives the commits it was measured on).

#### add(row)

Learn one row: a run judged during a search teaches the probes after it.

A test that fails for the first time in a full check is then predicted for every
later set, so the search that isolates its culprit runs it, not the full check.

```pycon
>>> from mergeset.base import Evaluation, Verdict, ValidationOutcome
>>> h = FailureHistory()
>>> _ = h.add(Evaluation(frozenset('ab'), Verdict.FAIL,
...           validation=ValidationOutcome(False, failing_files=['t/x.test.ts'])))
>>> h.predict(changes='a').files
('t/x.test.ts',)
```

* **Return type:**
  [`FailureHistory`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory)

#### base_rate()

The share of judged non-empty sets that failed, per change, smoothed.

```pycon
>>> FailureHistory().base_rate()
0.1
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### change_risk(change, `*`, head=None, now=None, strength=2.0)

A failure prior for `change`: its share of the blame, against the base rate.

Each judged set that held it is one exposure (recency-weighted); each failing
one adds `1/size` of blame, so a change that failed alone carries it all.
Rows about another head of the change count `settings.stale_head` as much.
`strength` is how many exposures the base rate is worth.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### cheap_failing_stages()

Stages that failed before and whose median completed run is short, most failures first.

```pycon
>>> h = FailureHistory(stage_failures=Counter(lint=2, build=1),
...                    stage_seconds={'lint': [20.0], 'build': [900.0]})
>>> h.cheap_failing_stages()
('lint',)
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

#### exposure *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [List](https://docs.python.org/3/library/typing.html#typing.List)[[tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)]]*

every judged row that held it.

* **Type:**
  `{change: [(at, head, failed, size), ...]}`

#### *classmethod* from_rows(rows, `*`, settings=None)

Read the failures, exposures and stage timings out of `rows`.

Merge failures (a textual conflict) and the base’s own rows are no test
history; an ERROR is no verdict.

* **Return type:**
  [`FailureHistory`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory)

#### judged *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Rows with a validation verdict about a non-empty set.

#### predict(`*`, changes=(), files=(), heads={}, now=None)

The tests and files likeliest to fail for `changes`, best first.

A test named by id is preferred to its file (it is the narrower run); a file is
kept when no test of it scored. At most `settings.max_tests` in all.

```pycon
>>> FailureHistory().predict(files=['src/a.ts', 'src/a.test.ts']).files
('src/a.test.ts',)
```

* **Return type:**
  [`Prediction`](_autosummary/mergeset.history.html.md#mergeset.history.Prediction)

#### risk(`*`, heads={})

`change -> prior`, the shape `analyze(risk=...)` takes.

#### scores(`*`, changes=(), files=(), heads={}, now=None)

`{(kind, stage, name): score}` for every test (`kind='test'`) and file (`'file'`).

`changes` are the changes being judged, `files` the files they touch,
`heads` their current heads (a failure that held an older head counts less).

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]

#### stage_seconds *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [List](https://docs.python.org/3/library/typing.html#typing.List)[[float](https://docs.python.org/3/builtins/functions.html#float)]]*

what a stage costs.

* **Type:**
  `{stage: [seconds, ...]}` of runs that completed (exit 0)

### *class* mergeset.history.Prediction(tests=(), files=(), by_stage=dict(), stages=(), scores=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The checks a probe should run first, best first.

`tests` and `files` are what a validator’s `rerun` takes; `by_stage` holds
the same per stage (`""`: not staged); `stages` names whole stages to run;
`scores` says why.

### mergeset.history.is_test_file(path)

Whether `path` looks like a test file.

```pycon
>>> [is_test_file(p) for p in ('tests/test_a.py', 'src/a.test.ts', 'src/a.ts')]
[True, True, False]
```

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### mergeset.history.order_by_risk(changes, risk_of)

`changes` riskiest first (ties by id), the order a halving search splits in.

```pycon
>>> order_by_risk(['a', 'b', 'c'], {'b': 0.5, 'a': 0.1, 'c': 0.5}.get)
['b', 'c', 'a']
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]


# _autosummary/mergeset.log.html.md

# mergeset.log

The evaluation log: append-only JSONL, and the single source of truth.

Every expensive evaluation is written here once and never re-run. The log also
carries the *monotone closure*: because good sets are (approximately) downward
closed, a passing set marks all of its subsets known-good, and a failing set
marks all of its supersets known-bad. That closure is computed lazily from the
stored rows rather than materialized, so the file stays small and honest.

Monotonicity is a strong prior, not a law: a change may contain the fix that
makes another change work, and flaky tests break it outright. Violations are
detected and reported ([`EvaluationLog.monotonicity_violations()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.monotonicity_violations)) instead of
being silently trusted.

The oracle is not fixed either: a change can edit or remove tests, and a subset
that leaves it out is judged by the base’s stronger version. So a PASS is never
inferred for a subset that leaves out a change that rewrites the oracle
(`rewrites_oracle`, ADR 0044). FAIL still propagates upwards: when that is
wrong it costs a plan, never a safe-looking answer.

A row is an answer about *commits*, not about ids. Once the log is pinned
([`EvaluationLog.pin()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.pin)) to the base and the head of each change in play,
only rows evaluated against those same commits count — rows about an older head
of a rewritten branch are kept on disk and in [`EvaluationLog.rows`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.rows), and
simply not matched (i2mint/mergeset#23). The same holds for *what* was run:
rows judged by another validator (another command, other stages) are kept and
not matched (i2mint/mergeset#32).

A line that cannot be read (a run killed while it wrote, a row of another
version) is skipped and counted ([`EvaluationLog.unreadable`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.unreadable)): the log reads
as if it had not been written. A file with no line of a log in it is refused (ADR
0048).

### Functions

| [`rewriters_recorded`](_autosummary/mergeset.log.html.md#mergeset.log.rewriters_recorded)(rows)   | `{change: test paths it rewrote}`, as the rows' oracle guards say.   |
|-----------------------------------------------------------------------------|----------------------------------------------------------------------|
| [`sets_evaluated`](_autosummary/mergeset.log.html.md#mergeset.log.sets_evaluated)(log)        | Yield `(sorted ids, verdict)` for every row — handy for reports.     |

### Classes

| [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)([store, pins, trust_unpinned, ...])   | Append-only record of evaluations, plus the monotone closure over it.                                 |
|------------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------|
| [`JsonlLines`](_autosummary/mergeset.log.html.md#mergeset.log.JsonlLines)(path)                                    | Append-only sequence of JSON objects backed by one file.                                              |
| [`Known`](_autosummary/mergeset.log.html.md#mergeset.log.Known)(verdict[, exact, witness])                    | What the log already knows about a set, without re-evaluating it.                                     |
| [`MemoryLines`](_autosummary/mergeset.log.html.md#mergeset.log.MemoryLines)([iterable])                             | In-memory stand-in for [`JsonlLines`](_autosummary/mergeset.log.html.md#mergeset.log.JsonlLines) (tests, dry runs). |
| [`Pins`](_autosummary/mergeset.log.html.md#mergeset.log.Pins)(base, heads[, validator, resolver])            | What a question is about: the base, each change's head sha, the validator.                            |
| [`StoreLines`](_autosummary/mergeset.log.html.md#mergeset.log.StoreLines)(store, key)                              | Lines backed by one key of a `MutableMapping` — the non-file backend.                                 |

### *class* mergeset.log.EvaluationLog(store=None, `*`, pins=None, trust_unpinned=False, rewrites_oracle=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Append-only record of evaluations, plus the monotone closure over it.

* **Parameters:**
  * **store** ([`Any`](https://docs.python.org/3/library/typing.html#typing.Any)) – Persistence seam. A path (str/PathLike) is wrapped in
    [`JsonlLines`](_autosummary/mergeset.log.html.md#mergeset.log.JsonlLines); pass [`StoreLines`](_autosummary/mergeset.log.html.md#mergeset.log.StoreLines) to put the log in an
    artifact store (S3 and friends), or [`MemoryLines`](_autosummary/mergeset.log.html.md#mergeset.log.MemoryLines) for an
    ephemeral log. With no argument at all the log goes to the artifact
    store’s `evaluations/adhoc.jsonl` — never the working directory.
  * **pins** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Pins`](_autosummary/mergeset.log.html.md#mergeset.log.Pins)]) – The commits the questions are about (see [`Pins`](_autosummary/mergeset.log.html.md#mergeset.log.Pins) and
    [`pin()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.pin)). Unpinned, every row counts, as before pinning existed;
    [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze) always pins.
  * **trust_unpinned** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Let rows that record no commits at all (written before
    i2mint/mergeset#23, or by an unpinned log), or no validator while
    the pins name one (written before i2mint/mergeset#32), count as
    matches once the log is pinned. Off by default, because such a row
    may be about a head that has since moved, or judged by a command
    that has since changed — which is the defect pinning exists to
    close. Turn it on only when you know neither has changed since those
    rows were written; it is the migration path for an old log. A row
    whose recorded commits or validator differ never counts.

```pycon
>>> log = EvaluationLog(MemoryLines())
>>> from mergeset.base import Evaluation, Verdict
>>> _ = log.record(Evaluation(frozenset({'a', 'b'}), Verdict.PASS))
>>> bool(log.known(frozenset({'a'})))          # subset of a passing set
True
>>> log.known(frozenset({'a'})).verdict.value
'pass'
>>> _ = log.record(Evaluation(frozenset({'c', 'd'}), Verdict.FAIL))
>>> log.known(frozenset({'a', 'c', 'd'})).verdict.value   # superset of a failing set
'fail'
>>> log.known(frozenset({'a', 'c'})).verdict is None
True
```

A subset that leaves out a change which edits or removes tests is judged
by the base’s version of them, so its PASS is not inferred:

```pycon
>>> log = EvaluationLog(MemoryLines(), rewrites_oracle={'c'})
>>> _ = log.record(Evaluation(frozenset({'b', 'c'}), Verdict.PASS))
>>> log.known(frozenset({'b'})).verdict is None, log.known(frozenset({'c'})).verdict.value
(True, 'pass')
```

#### caching(evaluate, `*`, infer_pass=True)

Wrap `evaluate` so known sets are answered from the log.

The returned callable is what the solver should be handed: it never
spends a real evaluation on a set the log can already decide.

`infer_pass=False` runs a set whose PASS would only be *inferred*
from a passing superset, and records it: for a caller that needs an
exact PASS behind every claim (a cheaper tier on the way to a deeper
one). Exact rows and inferred FAILs are still answered from the log.

```pycon
>>> log = EvaluationLog(MemoryLines())
>>> _ = log.record(Evaluation(frozenset('ab'), Verdict.PASS))
>>> runs = []
>>> def run(s):
...     runs.append(set_key(s))
...     return Evaluation(s, Verdict.PASS)
>>> log.caching(run)(frozenset('a')).cached, runs
(True, [])
>>> log.caching(run, infer_pass=False)(frozenset('a')).cached, runs
(False, [('a',)])
```

#### exact(subset)

The most recent evaluation of exactly this set, if any.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]

#### *property* failing *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Sets recorded as bad, smallest first (smallest are the most useful).

#### known(subset)

What we know about `subset` without evaluating it.

Exact hits win; otherwise the monotone closure decides, preferring the
cheapest witness (the largest passing superset, the smallest failing
subset). A passing superset is a witness only when every change it
holds beyond `subset` leaves the oracle alone: leaving out a change
that edits or removes tests brings back the base’s version of them,
which `good` was never judged by (ADR 0044). A failing subset is one only
when the search needed it: a set run on a guess may have failed by chance,
and nothing was built on it that would have shown so.

```pycon
>>> log = EvaluationLog(MemoryLines())
>>> _ = log.record(Evaluation(frozenset("a"), Verdict.FAIL, guessed=True))
>>> log.known(frozenset("a")).verdict.value, log.known(frozenset("ab")).verdict
('fail', None)
```

* **Return type:**
  [`Known`](_autosummary/mergeset.log.html.md#mergeset.log.Known)

#### maximal_passing_sets()

Recorded passing sets with no recorded passing proper superset.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### minimal_failing_sets()

Recorded failing sets with no recorded failing proper subset.

These are the *conflicts* the solver hits. They are minimal with respect
to what has been observed, which is not necessarily globally minimal —
the solver shrinks them further with QuickXplain as it goes. A set run on a
guess that failed inside one that passed is left out: a chance failure, which
nobody had a reason to run again.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### monotonicity_violations()

`(good, bad)` pairs where a *subset* of a good set was seen failing.

A non-empty result means the downward-closure assumption broke here:
a flaky test, a non-deterministic build, or a change that *fixes*
another. Reported, never silently smoothed over.

A pair whose difference holds a change that rewrote the tests the
smaller set failed is not one: the two sets were judged by different
tests. See [`oracle_rewrite_pairs()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.oracle_rewrite_pairs). A rewrite of other tests
explains nothing, and the pair is still reported.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]

#### oracle_rewrite_pairs()

`(good, bad, rewriters)`: a subset failed, a superset passed, and
the superset adds changes that edit or remove tests.

Not a monotonicity violation: the superset was judged by the rewritten
tests, the subset by the base’s. Either the added change fixes the
subset, or its rewrite hides what the subset fails. The oracle guard
(ADR 0045) is what tells them apart.

```pycon
>>> log = EvaluationLog(MemoryLines(), rewrites_oracle={'c'})
>>> _ = log.record(Evaluation(frozenset('b'), Verdict.FAIL))
>>> _ = log.record(Evaluation(frozenset('bc'), Verdict.PASS))
>>> log.monotonicity_violations(), [set_key(r) for *_, r in log.oracle_rewrite_pairs()]
([], [('c',)])
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]

#### *property* other_resolver *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]*

The [`stale`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.stale) rows whose outcome another resolver decided.

An assisted PASS read by a run without the resolver, or a conflict
recorded without one read by a run with one (i2mint/mergeset#34).

#### *property* other_validator *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]*

The [`stale`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.stale) rows judged by a validator other than the pinned one.

Usually a tier or `--validate-command` whose command was edited.

#### *property* passing *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Sets recorded as good, largest first.

#### pin(`*`, base, heads, validator=None, resolver=None, rewrites_oracle=None)

Scope *this* log to `base`, these heads and `validator`; returns `self`.

`validator` is the fingerprint of what the questions will be asked of
([`mergeset.validation.fingerprint_of()`](_autosummary/mergeset.validation.html.md#mergeset.validation.fingerprint_of)); `None` matches rows on
commits alone. `resolver` is how their sets are merged
([`mergeset.oracle.resolver_fingerprint_of()`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.resolver_fingerprint_of)): rows whose outcome a
different resolver decided stop counting; `None` ignores it.
`rewrites_oracle`: the changes in play that edit or remove tests,
as ids or as `{id: rewritten paths}`
([`mergeset.oracle_delta.rewritten_paths()`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.rewritten_paths)); a fact about these
heads, so it is given with them. `None` keeps the current set.

[`pinned()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.pinned) is the same without changing this object.

From here on, reading ([`known()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.known), [`exact()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.exact), the closure,
iteration, `len`) sees only rows evaluated against these commits, and
[`record()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.record) stamps new rows with them. Nothing is removed: the other
rows stay in the store and in [`rows`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.rows), and are reported by
[`stale`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.stale) and [`unpinned`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.unpinned).

```pycon
>>> from mergeset.base import Evaluation, Verdict
>>> log = EvaluationLog(MemoryLines()).pin(base='B', heads={'a': 'A1'})
>>> _ = log.record(Evaluation(frozenset('a'), Verdict.PASS))
>>> log.known(frozenset('a')).verdict.value
'pass'
>>> _ = log.pin(base='B', heads={'a': 'A2'})   # branch a was rewritten
>>> log.known(frozenset('a')).verdict is None, len(log.rows), len(log.stale)
(True, 1, 1)
```

* **Return type:**
  [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)

#### pinned(`*`, base, heads, validator=None, resolver=None, trust_unpinned=None, rewrites_oracle=None)

A view of this log scoped to `base`, these heads and `validator`.

Same store, same rows; this log itself is left as it was, so a caller
that hands one log to two analyses keeps its own view of it.

```pycon
>>> from mergeset.base import Evaluation, Verdict
>>> log = EvaluationLog(MemoryLines())
>>> view = log.pinned(base='B', heads={'a': 'A1'})
>>> _ = view.record(Evaluation(frozenset('a'), Verdict.PASS))
>>> log.pins is None, len(log), len(view)
(True, 1, 1)
>>> len(log.pinned(base='B', heads={'a': 'A2'}))
0
```

* **Return type:**
  [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog)

#### record(evaluation)

Append `evaluation` and return it.

`at` is stamped if absent, and so are the pinned commits: a row that
does not say what it was run against cannot be told apart from one
about a branch that has since been rewritten.

* **Return type:**
  [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)

#### *property* rows *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]*

Every row in the log, matching the pins or not, in log order.

#### *property* stale *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]*

Rows evaluated against other commits, or by another validator.

Not wrong — about a different question — so kept, and not matched.

#### *property* trust_unpinned *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

Whether rows recording no commits count once the log is pinned.

#### *property* unpinned *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]*

Rows recording too little to match that a pinned log is not counting.

No commits (written before #23), or no validator while the pins name
one (written before #32). All of them by default; with
`trust_unpinned`, only those holding a change that is not in play.
Empty when the log is unpinned.

#### unreadable *: [int](https://docs.python.org/3/builtins/functions.html#int)*

How many lines were skipped because they hold no evaluation.

#### violations_by_weight()

[`monotonicity_violations()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.monotonicity_violations), each pair once, in two groups: those that
put the results in doubt, and those whose smaller set failed only when it ran on
a guess. No larger set was judged by such a failure ([`known()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.known)), so it says
no more than that the check may be flaky.

```pycon
>>> log = EvaluationLog(MemoryLines())
>>> for failed, guessed in ("a", True), ("b", False):
...     _ = log.record(Evaluation(frozenset(failed), Verdict.FAIL, guessed=guessed))
>>> _ = log.record(Evaluation(frozenset("ab"), Verdict.PASS))
>>> [[set_key(bad) for _, bad in pairs] for pairs in log.violations_by_weight()]
[[('b',)], [('a',)]]
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]], [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]]

### *class* mergeset.log.JsonlLines(path)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Append-only sequence of JSON objects backed by one file.

The default persistence seam of [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog). Any object with
`append(jdict)` and `__iter__() -> Iterable[jdict]` can replace it (an
in-memory list, a `dol` store, a database table).

```pycon
>>> import tempfile, os
>>> path = os.path.join(tempfile.mkdtemp(), 'x.jsonl')
>>> lines = JsonlLines(path)
>>> lines.append({'a': 1}); lines.append({'a': 2})
>>> [d['a'] for d in lines]
[1, 2]
```

A line that holds no JSON object is left out, and is in the list `unreadable`
until the next reading. A backend built on this one hands that list on, or the log
cannot say what was skipped; one that skips nothing needs no such attribute.

#### append(jdict)

Append one record, flushing immediately (crash-safe enough).

On a line of its own: a file that ends inside a line, as a killed run or a full
disk leaves it, gets a new line first, so that the cut row takes no other with it.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### *class* mergeset.log.Known(verdict, exact=None, witness=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What the log already knows about a set, without re-evaluating it.

#### answer(subset)

The evaluation this knowledge stands for, as a cache hit returns it.

* **Return type:**
  [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)

#### exact *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[Evaluation](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]* *= None*

The recorded evaluation, when the set itself was evaluated.

#### witness *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]* *= None*

The witness set that implied the verdict, when it was inferred.

### *class* mergeset.log.MemoryLines(iterable=(), `/`)

Bases: [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)

In-memory stand-in for [`JsonlLines`](_autosummary/mergeset.log.html.md#mergeset.log.JsonlLines) (tests, dry runs).

#### append(jdict)

Append object to the end of the list.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### *class* mergeset.log.Pins(base, heads, validator=None, resolver=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What a question is about: the base, each change’s head sha, the validator.

A row *matches* when it was merged onto the same base and every change it
holds is in play with the same head. A row holding a change that is not in
play does not match: its head for that change is unchecked, and such a row
would otherwise surface as an “established” set recommending a change
nobody asked about, or as a monotonicity violation between two heads of it.

```pycon
>>> from mergeset.base import Evaluation, Verdict
>>> pins = Pins('B', {'a': 'A1', 'b': 'B1'})
>>> row = Evaluation(frozenset('ab'), Verdict.PASS,
...                  base_sha='B', heads={'a': 'A1', 'b': 'B1'})
>>> pins.matches(row)
True
>>> pins.matches(replace(row, heads={'a': 'A0', 'b': 'B1'}))  # a rewritten
False
>>> pins.matches(replace(row, base_sha='B0'))                 # base moved
False
>>> Pins('B', {'a': 'A1'}).matches(row)          # b is not in play
False
```

With a `validator` fingerprint, a row must also have been judged by that
validator. A row recording none (written before i2mint/mergeset#32) is not
refuted, only incomplete: see [`EvaluationLog.unpinned`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.unpinned).

```pycon
>>> pins = Pins('B', {'a': 'A1', 'b': 'B1'}, validator='command:1')
>>> pins.matches(replace(row, validator='command:1'))
True
>>> pins.refutes(replace(row, validator='command:2'))   # the command changed
True
>>> pins.matches(row), pins.refutes(row)                # recorded no validator
(False, False)
```

#### complete(evaluation)

True iff `evaluation` records everything these pins compare.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### matches(evaluation)

True iff `evaluation` was run against these commits, by this validator.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### refutes(evaluation)

True iff what `evaluation` records shows it answers another question.

Other commits, or another validator. A row that records too little to
tell is not refuted – it is incomplete (see [`complete()`](_autosummary/mergeset.log.html.md#mergeset.log.Pins.complete)).

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### resolver *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

`'none'` (conflicts stand), or the
resolver’s fingerprint (i2mint/mergeset#34). `None` compares none.

* **Type:**
  How the question’s sets are merged

#### stamp(evaluation)

`evaluation` pinned to these commits and validator, where it is not.

Pins naming no validator stamp [`UNKNOWN_FINGERPRINT`](_autosummary/mergeset.base.html.md#mergeset.base.UNKNOWN_FINGERPRINT),
never nothing: a row recording no validator reads as written before
validators were recorded, and `trust_unpinned` would adopt it.

* **Return type:**
  [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)

#### validator *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

Fingerprint of the validator the question is asked of (`'unknown'`
when it cannot say what it runs). `None` compares no validator at all.

### *class* mergeset.log.StoreLines(store, key)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Lines backed by one key of a `MutableMapping` — the non-file backend.

[`JsonlLines`](_autosummary/mergeset.log.html.md#mergeset.log.JsonlLines) is the right thing over a filesystem: `open(..., 'a')`
is a true append. An object store has no append, so this reads, concatenates
and writes back. That is honest about the cost rather than pretending, and it
is what lets the evaluation log — the source of truth — reach S3 through the
same seam as everything else.

A missing key reads as empty rather than raising, so a first run works.

```pycon
>>> backing = {}
>>> lines = StoreLines(backing, 'run.jsonl')
>>> list(lines)
[]
>>> lines.append({'a': 1}); lines.append({'a': 2})
>>> [d['a'] for d in lines]
[1, 2]
>>> backing['run.jsonl']
'{"a": 1}\n{"a": 2}\n'
```

#### append(jdict)

Append one record by rewriting the value (no append primitive here).

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.log.rewriters_recorded(rows)

`{change: test paths it rewrote}`, as the rows’ oracle guards say.

A log read without the changes in hand (`show-log`) learns from this
which changes rewrote tests, so a pair explained by a rewrite is not shown
as a monotonicity violation (ADR 0044, i2mint/mergeset#88). A set that
passed with a rewriter in it carries a guard, which is the side that counts.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)]

### mergeset.log.sets_evaluated(log)

Yield `(sorted ids, verdict)` for every row — handy for reports.

* **Return type:**
  [`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]


# _autosummary/mergeset.oracle.html.md

# mergeset.oracle

The oracle: turn a change set into a verdict by merging, then validating.

This is the expensive seam of the whole package, and it is assembled from two
injected pieces — a *merge function* and a *validation function* — so that every
part of it can be replaced without touching the search.

The default merge is a plain sequential `git merge` in a throwaway worktree:
any textual conflict is a failure, and the conflicting files are recorded. An
**AI-assisted** mode is available (and is intended as the default when running
inside a Claude Code subagent): on a textual conflict a resolver may attempt a
fix under a strict policy — mechanical conflicts only, never a semantic guess —
and the result is *flagged* as “mergeable with assisted resolution” with the
resolution diff saved. It is never silently reported as a clean merge.

### Module Attributes

| [`RESOLVED_REF_PREFIX`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.RESOLVED_REF_PREFIX)       | Where a resolved merge commit is kept reachable (`<prefix><sha>`), so a log that outlives `git gc`'s grace period can still be confirmed.   |
|----------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------|
| [`Resolver`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.Resolver)                  | `(worktree, conflicting_files) -> (resolved?, diff)`.                                                                                       |
| [`RESOLVER_FINGERPRINT_ATTR`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.RESOLVER_FINGERPRINT_ATTR) | The attribute a resolver carries to say how it resolves (i2mint/mergeset#34).                                                               |

### Functions

| [`claude_code_resolver`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.claude_code_resolver)(\*[, timeout, command])   | Resolve conflicts with a Claude Code subagent, under a strict policy.   |
|-------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------|
| [`git_oracle`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.git_oracle)(repo, base, changes, \*[, ...])     | Build the evaluator: merge the set onto `base`, then validate the tree. |
| [`merge_order`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.merge_order)(subset, changes)                   | A deterministic merge order for a change set.                           |
| [`oracle_resolving_as`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.oracle_resolving_as)(oracle, \*, resolver, ...) | An oracle that merges each set as another one did, or would.            |
| [`resolver_fingerprint_of`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.resolver_fingerprint_of)(resolver)              | How `resolver` resolves conflicts, as the string a log row records.     |

### mergeset.oracle.RESOLVED_REF_PREFIX *= 'refs/mergeset/resolved/'*

Where a resolved merge commit is kept reachable (`<prefix><sha>`), so a
log that outlives `git gc`’s grace period can still be confirmed.

### mergeset.oracle.RESOLVER_FINGERPRINT_ATTR *= 'resolver_fingerprint'*

The attribute a resolver carries to say how it resolves (i2mint/mergeset#34).

### mergeset.oracle.Resolver

`(worktree, conflicting_files) -> (resolved?, diff)`.

* **Type:**
  A resolver

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], `Tuple`[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.oracle.claude_code_resolver(`*`, timeout=300.0, command='claude')

Resolve conflicts with a Claude Code subagent, under a strict policy.

The policy is in the prompt and is deliberately narrow: mechanical conflicts
only (import blocks, changelog entries, adjacent independent edits, lockfile
regeneration), and an explicit refusal whenever the resolution requires
guessing intent. Anything it does resolve is flagged and its diff kept.

`command` is the program’s name or path. It is run as `command -p` in the worktree
and reads the prompt on its standard input, not as an argument: on Windows npm installs
`claude` as a `.cmd` file, and `cmd.exe` would cut it at its first line break.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.oracle.git_oracle(repo, base, changes, `*`, validate=None, resolver=None, resolution=None, answers=None, depends_on=None, reuse_worktree=None, worktree_root=None, keep_worktrees=False, oracle_deltas=None, on_event=None)

Build the evaluator: merge the set onto `base`, then validate the tree.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Path to the git repository (worktrees are created off it).
  * **base** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The commit everything is merged onto.
  * **changes** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]) – The changes in play; only their ids are passed around later.
  * **validate** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]]) – `worktree -> ValidationOutcome`. Defaults to a fail-fast
    pytest run; see [`mergeset.validation`](_autosummary/mergeset.validation.html.md#module-mergeset.validation) for the alternatives.
  * **resolver** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – Optional AI-assisted conflict resolver. When given, a textual
    conflict is offered to it; a success is recorded with
    `merge.assisted = True`, the diff kept, and the resolved merge
    commit kept as `merge.resolved_commit`.
  * **resolution** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`MergeOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.MergeOutcome)]]]) – `subset -> MergeOutcome` of an earlier assisted
    resolution of that set, or `None` – the alternative to
    `resolver` for a deeper tier (i2mint/mergeset#30). A conflicting
    set is then not resolved again: the recorded commit is checked out,
    once it is shown to hold the base and every head, so every tier
    validates the very tree the first one did and the resolver is paid
    once. A conflict with no usable recorded resolution is an
    `ERROR`, never a guess.
  * **answers** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]) – What `resolver` did with each conflict so far, by content.
    Give several oracles one dict and a conflict is offered to the
    resolver once for all of them, and resolved the same way in each
    (i2mint/mergeset#81). Default: this oracle’s own.
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]]) – `child -> parent` for stacked changes. Only the *tips* of
    a set are merged, because merging a tip already brings its
    ancestors; merging them explicitly is wasted work and perturbs the
    merge order for no reason.
  * **reuse_worktree** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – An existing worktree to check every candidate merge out
    into, instead of a fresh one per evaluation. This is what makes an
    expensive per-tree setup (dependency install, build cache)
    amortizable across the whole run.
  * **worktree_root** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Where throwaway worktrees go. Default: a temp dir.
  * **keep_worktrees** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Keep them for inspection (they add up fast).
  * **oracle_deltas** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`OracleDelta`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta)]]) – Each change’s oracle delta
    ([`mergeset.oracle_delta.git_oracle_deltas()`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.git_oracle_deltas)). When given, a
    set of two or more that passes and holds a change that edits or
    removes tests is run again with the base’s version of what it
    rewrote, and the result is kept as `Evaluation.oracle_guard`
    (ADR 0045). The verdict stays the merged tree’s; the guard is a
    flag, like an assisted merge, never a silent pass.
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event, payload)` progress callback.
* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]
* **Returns:**
  `evaluate(subset) -> Evaluation`. Wrap it in
  `EvaluationLog.caching` before handing it to the solver.

### mergeset.oracle.merge_order(subset, changes)

A deterministic merge order for a change set.

Order should not matter when merges are clean; when it does, the run is
recorded with the order that was used so the result stays reproducible.
Stacked changes are merged parent-first; otherwise smallest-first, which
surfaces the cheap conflicts early.

```pycon
>>> merge_order(frozenset({'b', 'a'}), {})
['a', 'b']
```

* **Return type:**
  [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.oracle.oracle_resolving_as(oracle, `*`, resolver, answers, recorded)

An oracle that merges each set as another one did, or would.

`oracle(**merging)` builds it ([`git_oracle()`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.git_oracle) with everything but how
conflicts are settled); `recorded(subset)` is the other oracle’s row for that very
set, and `answers` the resolver’s answers it shares. A set the resolver has settled
before is checked on that same tree, or fails as it did; any other is offered to the
resolver, whose answer the other oracle then finds in `answers`.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]

### mergeset.oracle.resolver_fingerprint_of(resolver)

How `resolver` resolves conflicts, as the string a log row records.

A row whose outcome a resolver decided (an assisted merge, or a conflict
left standing) answers only runs that resolve the same way: see
[`mergeset.base.Evaluation.merge_dependent`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation.merge_dependent). `None` resolves
nothing ([`NO_RESOLVER`](_autosummary/mergeset.base.html.md#mergeset.base.NO_RESOLVER)); a resolver that cannot say
how it resolves records [`UNKNOWN_FINGERPRINT`](_autosummary/mergeset.base.html.md#mergeset.base.UNKNOWN_FINGERPRINT), which
matches only other such rows. A user resolver may set
`resolver.resolver_fingerprint = 'my-resolver-v2'`.

```pycon
>>> resolver_fingerprint_of(None)
'none'
>>> resolver_fingerprint_of(lambda worktree, files: (False, ''))
'unknown'
>>> resolver_fingerprint_of(claude_code_resolver()).startswith('claude-code:')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)


# _autosummary/mergeset.oracle_delta.html.md

# mergeset.oracle_delta

The oracle is part of each change: the tests a change adds, edits or removes.

Most of `mergeset` reads as one oracle judging many changes. In a real
repository each change also brings its own tests: it adds some, edits some,
removes some, touches a `conftest.py` or a fixture. The suite that judges a
set is the merged tree’s, so it is the base’s tests with every change’s
additions, edits and removals applied. That is many-to-many, and three things
follow from it (ADRs 0043-0046):

- **The closure.** “A passing set’s subsets pass” assumes the subsets are judged
  by the same tests. A subset that leaves out a change which edited or removed
  tests runs the *stronger* base version, so its PASS is not inferred
  ([`mergeset.log.EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog), `rewrites_oracle`).
- **The guard.** A passing set holding such a change is also run with the base’s
  version of what it rewrote ([`guard_paths()`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.guard_paths), used by
  [`mergeset.oracle.git_oracle()`](_autosummary/mergeset.oracle.html.md#mergeset.oracle.git_oracle)), so “C weakens a test B needs” is found
  > rather than passed.
- **The direction.** A conflict whose failing test belongs to one change’s delta
  is “A’s test fails on B’s code”, and is probed on base+B
  ([`mergeset.attribution`](_autosummary/mergeset.attribution.html.md#module-mergeset.attribution)).

This module computes the delta from a change’s diff. Which paths count as
oracle is a seam, `classify`: `path -> 'test' | 'config' | 'fixture' | None`.
The default knows the common test runners’ discovery rules and config files;
pass your own for a repository whose tests live elsewhere.

### Module Attributes

| [`Classifier`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.Classifier)   | not oracle).   |
|---------------------------------------------------------------|----------------|

### Functions

| [`blamed_paths`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.blamed_paths)(outcome, paths)                    | Which of `paths` the failure names.                                         |
|--------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------|
| [`default_oracle_classifier`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.default_oracle_classifier)(path)                 | What `path` is to the test suite, by the common runners' conventions.       |
| [`focused`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.focused)(validate, paths, kinds)                 | The cheapest run that judges `paths`: only those test files, or everything. |
| [`git_oracle_deltas`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.git_oracle_deltas)(repo, base, heads, \*[, ...]) | Each change's oracle delta, from `git diff --name-status base...head`.      |
| [`guard_paths`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.guard_paths)(run, candidates, kinds, \*[, ...])  | Split a change's rewritten paths into `(guardable, skipped)`.               |
| [`oracle_delta`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.oracle_delta)(name_status, \*[, classify])       | The oracle delta of a diff given as `(status, path)` rows (`A`/`M`/`D`).    |
| [`overlay`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.overlay)(worktree, commit, paths)                | Make each of `paths` in `worktree` what it is in `commit`.                  |
| [`rewriters`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.rewriters)(deltas)                               | The changes whose absence leaves a set judged by different base tests.      |
| [`rewritten_paths`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.rewritten_paths)(deltas)                         | `{change id: what it rewrote}`, for the changes that rewrite the oracle.    |
| [`run_overlaid`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.run_overlaid)(repo, base, heads, \*, ...[, ...]) | Merge `heads` onto `base`, take `paths` from `overlay_from`, judge them.    |

### Classes

| [`OracleDelta`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta)([added, edited, removed, kinds])   | What one change does to the oracle: the oracle paths it adds, edits, removes.   |
|-------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------|

### mergeset.oracle_delta.Classifier

not oracle).

* **Type:**
  `path -> 'test' | 'config' | 'fixture' | None` (`None`

alias of `Callable`[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### *class* mergeset.oracle_delta.OracleDelta(added=(), edited=(), removed=(), kinds=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What one change does to the oracle: the oracle paths it adds, edits, removes.

`kinds` says what each path is (`'test'`, `'config'`, `'fixture'`).
Granularity is the file: an edit to a test file is an edit, even one that
only appends a test, because appending a line can also skip or short-cut
an existing test.

```pycon
>>> d = OracleDelta(added=('tests/test_new.py',), edited=('tests/test_old.py',),
...                 kinds={'tests/test_new.py': 'test', 'tests/test_old.py': 'test'})
>>> d.rewrites, d.rewritten, d.own_tests
(True, ('tests/test_old.py',), ('tests/test_new.py', 'tests/test_old.py'))
>>> d.summary()
'tests +1 ~1'
>>> OracleDelta(added=('tests/test_new.py',), kinds={'tests/test_new.py': 'test'}).rewrites
False
```

#### *classmethod* from_jdict(d)

Inverse of [`to_jdict()`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta.to_jdict).

* **Return type:**
  [`OracleDelta`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta)

#### kind(path)

What `path` is, as classified.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### *property* own_tests *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

The test files whose version in the merged tree is this change’s.

#### *property* rewrites *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

True iff a set without this change is judged by different base tests.

#### *property* rewritten *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

Paths whose base version this change replaces or takes away.

Edits and removals, and an *added* configuration file: a new
`conftest.py` changes how the base’s own tests run.

#### summary()

A short line for a report: `tests +2 ~1 -1; config ~1`; `''` when empty.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

#### to_jdict()

JSON-able view.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### mergeset.oracle_delta.blamed_paths(outcome, paths)

Which of `paths` the failure names.

```pycon
>>> blamed_paths(ValidationOutcome(False, failing_tests=['tests/test_x.py::t']),
...              ['tests/test_x.py', 'tests/test_y.py'])
['tests/test_x.py']
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.oracle_delta.default_oracle_classifier(path)

What `path` is to the test suite, by the common runners’ conventions.

`pyproject.toml` and `setup.cfg` can hold pytest settings, and are not
classified: most edits to them are not about tests, and calling every one
an oracle rewrite would cost the closure for nothing. A repository that
keeps its test settings there passes a classifier that says so.

```pycon
>>> [default_oracle_classifier(p) for p in (
...     'tests/test_api.py', 'src/app.test.ts', 'tests/conftest.py',
...     'tests/fixtures/a.json', 'tests/helpers.py', 'src/app.py')]
['test', 'test', 'config', 'fixture', 'fixture', None]
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.oracle_delta.focused(validate, paths, kinds)

The cheapest run that judges `paths`: only those test files, or everything.

When every path is a test file and the validator can run only some files
(its `rerun`, [`mergeset.validation.rerun_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.rerun_validation), the seam the
fail-first probe uses), only they run, after any stage they need (a staged
validator’s install); else, when it can narrow itself to failing *files*
([`mergeset.validation.narrowed_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.narrowed_validation)), that. A staged validator
is reached only through `rerun`: its `narrow` needs a real failure that
names the stage. The files are offered as files, never as test ids: a
template such as `go test -run {tests}` given file paths would run nothing
and pass. The one exception is pytest, whose test ids are file paths. A
configuration or fixture file affects tests it does not name, so the full
validator runs; so it does when the validator cannot narrow. Both are sound
here: the trees this runs on passed the full validator without the overlay,
so any new failure is the overlaid paths’.

A template belongs to one runner, and nothing says which files are its own: vitest
given a Python test finds nothing to run, and fails, or passes. So the narrower run
answers only when it is pytest itself, which fails on a file it cannot run, when
what it printed shows that it ran every path (`_ran()`), or when its failure
names one; else the full validator runs too, and answers.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.oracle_delta.git_oracle_deltas(repo, base, heads, \*, classify=<function default_oracle_classifier>)

Each change’s oracle delta, from `git diff --name-status base...head`.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`OracleDelta`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta)]

### mergeset.oracle_delta.guard_paths(run, candidates, kinds, \*, passes_alone=<function <lambda>>)

Split a change’s rewritten paths into `(guardable, skipped)`.

`run(paths)` judges the base’s version of `paths` on the change’s own
code (base + the change). A path whose base version fails there is a
deliberate change of contract: the change meant its test to check
something else, and the base’s version cannot guard any set holding it.
The rest pass there, so a failure of theirs on a larger set is the larger
set’s doing.

Paths are dropped as the failures name them; a failure that names none of
them drops the non-test paths first (a restored fixture or config breaking
the change’s own new tests), then everything. At most one run per path.

A failure that names none of them may not be theirs at all: a change that needs
another one fails by itself. `passes_alone` says whether it passes with nothing
restored; it is asked once, and only then. If it does not, nothing was learned of
the paths left, and they are kept: a larger set is still checked against them.

```pycon
>>> def run(paths):  # the base's test_b fails on this change's code
...     bad = [p for p in paths if p == 'tests/test_b.py']
...     return ValidationOutcome(not bad, failing_files=bad)
>>> guard_paths(run, ['tests/test_a.py', 'tests/test_b.py'],
...             {'tests/test_a.py': 'test', 'tests/test_b.py': 'test'})
(('tests/test_a.py',), ('tests/test_b.py',))
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)], [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]]

### mergeset.oracle_delta.oracle_delta(name_status, \*, classify=<function default_oracle_classifier>)

The oracle delta of a diff given as `(status, path)` rows (`A`/`M`/`D`).

```pycon
>>> oracle_delta([('M', 'src/a.py'), ('A', 'tests/test_a.py'),
...               ('D', 'tests/test_b.py')]).summary()
'tests +1 -1'
```

* **Return type:**
  [`OracleDelta`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta)

### mergeset.oracle_delta.overlay(worktree, commit, paths)

Make each of `paths` in `worktree` what it is in `commit`.

A path `commit` does not have is taken out of the tree: the base’s
version of a test file a change added is no file at all. Paths are
literal (a `[` in a file name is not a glob), and a path that cannot be
restored raises: a guard run on an unrestored tree would pass for nothing.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.oracle_delta.rewriters(deltas)

The changes whose absence leaves a set judged by different base tests.

```pycon
>>> d = {'a': OracleDelta(edited=('t/test_a.py',), kinds={'t/test_a.py': 'test'}),
...      'b': OracleDelta()}
>>> sorted(rewriters(d))
['a']
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.oracle_delta.rewritten_paths(deltas)

`{change id: what it rewrote}`, for the changes that rewrite the oracle.

What [`mergeset.log.EvaluationLog.pin()`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog.pin) takes as `rewrites_oracle`.

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)]

### mergeset.oracle_delta.run_overlaid(repo, base, heads, `*`, overlay_from, paths, validate, kinds, worktree_root=None, reuse_worktree=None)

Merge `heads` onto `base`, take `paths` from `overlay_from`, judge them.

`None` when the heads do not merge (nothing was run).

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]


# _autosummary/mergeset.probe.html.md

# mergeset.probe

The fail-first probe: run the checks likeliest to fail before a set’s full validation.

A full validation can spend most of an hour on builds before it reaches the test that
fails. With `analyze(fail_first=True)` each set the search asks about, and the full
check has not judged, is first run through a *probe*: the validator’s `rerun`
([`mergeset.validation.rerun_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.rerun_validation)) restricted to the tests and files the
failure history predicts ([`mergeset.history.FailureHistory`](_autosummary/mergeset.history.html.md#mergeset.history.FailureHistory)), plus any cheap
stage that failed before.

The probe only **steers the search**; it never decides a conflict:

- Its FAILs are kept in a log of their own, never in the full check’s log, so a later
  run without the probe, or with another history, never inherits them.
- A probe FAIL counts only when the probe also passes on the base (once per distinct
  probe) and the run names one of the predicted tests or files as failing, or a whole
  stage it ran unnarrowed failed. A runner that found no such test, a missing file, a
  failure the base shares: all are inconclusive, and the full check answers.
- Every conflict the search records is confirmed by a real run of the **full** check
  (`confirm_conflicts`), so a probe that fails a good set costs runs, never a wrong
  plan. One the budget left no run for is named in a `NOT CONFIRMED` note. A PASS always comes from the full check.

Only paths that exist on the base and that no change in the set deletes are probed (a
probe of a deleted test fails for want of the file), and a test the base fails in a
probe is set aside for the rest of the run.

### Classes

| [`Probing`](_autosummary/mergeset.probe.html.md#mergeset.probe.Probing)(full, probe_log, validate, history, ...)   | An oracle that probes before it runs the full check; it counts what it did.   |
|-----------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------|

### *class* mergeset.probe.Probing(full, probe_log, validate, history, oracle_for, files_of, present=<function Probing.<lambda>>, heads=dict(), on_event=<function Probing.<lambda>>, runs=0, caught=set(), missed=0, inconclusive=0, seconds=0.0, set_aside=set(), caught_seconds=list(), \_learned=0, \_oracles=dict(), \_base=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

An oracle that probes before it runs the full check; it counts what it did.

`full` is the full check, already answering from its log; `probe_log` is the
probes’ own (pinned) log; `oracle_for(validator)` builds an oracle merging a set
and running `validator` on it; `files_of(subset)` the files the set’s changes
touch; `present(subset)` says whether a path exists on the base and survives the
set (default: every path does).

```pycon
>>> from mergeset.log import EvaluationLog, MemoryLines
>>> def full(s):
...     return Evaluation(s, Verdict.FAIL if 'b' in s else Verdict.PASS)
>>> p = Probing(full, probe_log=EvaluationLog(MemoryLines()), validate=None,
...             history=FailureHistory(), oracle_for=lambda v: full,
...             files_of=lambda s: set())
>>> p(frozenset('ab')).verdict.value, p.runs
('fail', 0)
```

#### caught *: [Set](https://docs.python.org/3/library/typing.html#typing.Set)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

Distinct sets a probe failed.

#### inconclusive *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Probes whose FAIL was not taken (inconclusive), each a full run after it.

#### missed *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Sets a probe passed, then the full check failed (the history missed).

#### notes()

What the probe did, for the report.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### predict(subset)

What the probe for `subset` would run: predicted, present, not set aside.

* **Return type:**
  [`Prediction`](_autosummary/mergeset.history.html.md#mergeset.history.Prediction)

#### runs *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Probe runs, base probes included.

#### set_aside *: [Set](https://docs.python.org/3/library/typing.html#typing.Set)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

the base failed them in a probe.

* **Type:**
  Tests and files set aside


# _autosummary/mergeset.releases.html.md

# mergeset.releases

Whether a merged change is released, judged by the packages it touched.

A repository can publish more than one package: a Python one at its root and an npm one
in a folder, or several npm packages. [`mergeset.depends.registry_release()`](_autosummary/mergeset.depends.html.md#mergeset.depends.registry_release) asks about
the Python package at the root only, so a change to the npm side read as released with the
next Python release. [`package_release()`](_autosummary/mergeset.releases.html.md#mergeset.releases.package_release), the default `released=` of
[`mergeset.depends`](_autosummary/mergeset.depends.html.md#module-mergeset.depends), starts from the files the change touched instead:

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

| [`OTHER_MANIFESTS`](_autosummary/mergeset.releases.html.md#mergeset.releases.OTHER_MANIFESTS)   | their repository's tags judge them.                                                                            |
|--------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------|
| [`MAX_LISTED_FILES`](_autosummary/mergeset.releases.html.md#mergeset.releases.MAX_LISTED_FILES)  | GitHub lists no more files of one pull request than this.                                                      |
| [`FilesOf`](_autosummary/mergeset.releases.html.md#mergeset.releases.FilesOf)           | `ref -> paths`, or `None` when there are too many to list (the change then counts as touching every package).  |
| [`ManifestsOf`](_autosummary/mergeset.releases.html.md#mergeset.releases.ManifestsOf)       | `(repo, commit, files) -> paths`.                                                                              |
| [`ReadFileAt`](_autosummary/mergeset.releases.html.md#mergeset.releases.ReadFileAt)        | `(repo, path, at)`.                                                                                            |
| [`NpmContains`](_autosummary/mergeset.releases.html.md#mergeset.releases.NpmContains)       | `(ref, merge_commit, package, version) -> True | False | None`; `None` when nothing says which commit made it. |
| [`PythonContains`](_autosummary/mergeset.releases.html.md#mergeset.releases.PythonContains)    | The same for a Python package in a folder of its own.                                                          |

### Functions

| [`gh_files`](_autosummary/mergeset.releases.html.md#mergeset.releases.gh_files)(ref)                                    | The files of a merged pull request, a renamed one under both its names; `None` when GitHub does not list them all.                                                  |
|---------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`gh_manifests`](_autosummary/mergeset.releases.html.md#mergeset.releases.gh_manifests)(repo, commit[, files])              | The `MANIFESTS` of `repo` at `commit`.                                                                                                                              |
| [`gh_npm_contains`](_autosummary/mergeset.releases.html.md#mergeset.releases.gh_npm_contains)(ref, merge_commit, package, ...) | Whether `version` of `package` was built from a commit that contains the merge.                                                                                     |
| [`gh_python_contains`](_autosummary/mergeset.releases.html.md#mergeset.releases.gh_python_contains)(ref, merge_commit, ...)       | Whether `version` of `package`, which is not at the root of its repository, was built from a commit that contains the merge; `None` when the repository cannot say. |
| [`gh_read_file_at`](_autosummary/mergeset.releases.html.md#mergeset.releases.gh_read_file_at)(repo, path, at)                  | `path` of `repo` at the commit or tag `at`; `None` when it has none.                                                                                                |
| [`gh_tags_of`](_autosummary/mergeset.releases.html.md#mergeset.releases.gh_tags_of)(repo, version)                        | The tags of `repo` whose name holds `version`.                                                                                                                      |
| [`gh_texts_at`](_autosummary/mergeset.releases.html.md#mergeset.releases.gh_texts_at)(repo, path, tags)                    | The text of `path` at each of `tags`, `None` where it is not there.                                                                                                 |
| [`npm_built_from`](_autosummary/mergeset.releases.html.md#mergeset.releases.npm_built_from)(name, version)                    | The commits npm says `version` was built from: the provenance attestation's, and `gitHead` (what the publisher's checkout was on).                                  |
| [`npm_name`](_autosummary/mergeset.releases.html.md#mergeset.releases.npm_name)(package_json)                           | The name a `package.json` publishes under; `None` when it is private, has no name, or cannot be read.                                                               |
| [`npm_registry`](_autosummary/mergeset.releases.html.md#mergeset.releases.npm_registry)(name)                               | npm's record of `name`: its versions with their publication times, and the repository it names.                                                                     |
| [`package_release`](_autosummary/mergeset.releases.html.md#mergeset.releases.package_release)(ref, merge_commit, \*[, ...])    | The release of every package the change touched (see the module's docstring).                                                                                       |

### Classes

| [`NpmPackage`](_autosummary/mergeset.releases.html.md#mergeset.releases.NpmPackage)(name, folder, registry)    | A package on npm.                                                                                                                                                                  |
|----------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`Package`](_autosummary/mergeset.releases.html.md#mergeset.releases.Package)(name, folder, registry)       | A package a repository publishes: its name, its folder ('' at the root), and what its index says of it.                                                                            |
| [`PythonPackage`](_autosummary/mergeset.releases.html.md#mergeset.releases.PythonPackage)(name, folder, registry) | A package on PyPI, in a folder of its own: the one at the root is judged by [`registry_release()`](_autosummary/mergeset.depends.html.md#mergeset.depends.registry_release). |

### mergeset.releases.FilesOf

`ref -> paths`, or `None` when
there are too many to list (the change then counts as touching every package).

* **Type:**
  The files a merged change touched, new and old names

alias of `Callable`[[[`ChangeRef`](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef)], [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)] | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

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

alias of `Callable`[[[`ChangeRef`](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`NpmPackage`](_autosummary/mergeset.releases.html.md#mergeset.releases.NpmPackage), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`bool`](https://docs.python.org/3/builtins/functions.html#bool) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### *class* mergeset.releases.NpmPackage(name, folder, registry)

Bases: [`Package`](_autosummary/mergeset.releases.html.md#mergeset.releases.Package)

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

alias of `Callable`[[[`ChangeRef`](_autosummary/mergeset.depends.html.md#mergeset.depends.ChangeRef), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`PythonPackage`](_autosummary/mergeset.releases.html.md#mergeset.releases.PythonPackage), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`bool`](https://docs.python.org/3/builtins/functions.html#bool) | [`None`](https://docs.python.org/3/builtins/constants.html#None) | [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased)]

### *class* mergeset.releases.PythonPackage(name, folder, registry)

Bases: [`Package`](_autosummary/mergeset.releases.html.md#mergeset.releases.Package)

A package on PyPI, in a folder of its own: the one at the root is judged by
[`registry_release()`](_autosummary/mergeset.depends.html.md#mergeset.depends.registry_release).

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

The commits npm recorded ([`npm_built_from()`](_autosummary/mergeset.releases.html.md#mergeset.releases.npm_built_from)) decide when the repository has them;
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
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Registry`](_autosummary/mergeset.depends.html.md#mergeset.depends.Registry)]

### mergeset.releases.package_release(ref, merge_commit, \*, files_of=<functools._lru_cache_wrapper object>, manifests_of=<functools._lru_cache_wrapper object>, read_file_at=<function gh_read_file_at>, npm_registry_of=<function npm_registry>, npm_contains=<function gh_npm_contains>, pypi_registry_of=<function pypi_registry>, python_contains=<function \_python_contains>, commit_time=<functools._lru_cache_wrapper object>, current_name=<function gh_current_name>, elsewhere=<function registry_release>, now=<function <lambda>>)

The release of every package the change touched (see the module’s docstring).

Returns the release (`'@scope/lib@1.2.0'`; several are joined by commas), an
[`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased) naming the packages still to be released, or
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
  [`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`None`](https://docs.python.org/3/builtins/constants.html#None), [`Unreleased`](_autosummary/mergeset.depends.html.md#mergeset.depends.Unreleased)]


# _autosummary/mergeset.report.html.md

# mergeset.report

Rendering an [`Analysis`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis) for humans.

Two renderers: a Markdown report meant to be read in a terminal or a PR comment,
and a single self-contained HTML file (no build step, no CDN) meant to be opened
and poked at. Both are pure functions of the analysis, which is itself derived
from the evaluation log — so a report can always be regenerated without
re-running anything expensive.

### Module Attributes

| [`REPORT_FORMATS`](_autosummary/mergeset.report.html.md#mergeset.report.REPORT_FORMATS)   | format name -> (key suffix, is it bytes).   |
|-------------------------------------------------------------------|---------------------------------------------|

### Functions

| [`html_report`](_autosummary/mergeset.report.html.md#mergeset.report.html_report)(analysis, \*[, title])                 | Render the analysis as one self-contained HTML file.                     |
|-----------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------|
| [`markdown_report`](_autosummary/mergeset.report.html.md#mergeset.report.markdown_report)(analysis, \*[, title])             | Render the analysis as Markdown.                                         |
| [`pdf_report`](_autosummary/mergeset.report.html.md#mergeset.report.pdf_report)(analysis, \*[, title])                  | Render the analysis as a PDF, for the reader who wants one file to keep. |
| [`stage_breakdown`](_autosummary/mergeset.report.html.md#mergeset.report.stage_breakdown)(record)                            | Where an evaluation's time went, stage by stage; `''` if not recorded.   |
| [`write_reports`](_autosummary/mergeset.report.html.md#mergeset.report.write_reports)(analysis, \*[, title, formats, ...]) | Render a run's reports into the artifact store; return `{format: key}`.  |

### mergeset.report.REPORT_FORMATS *= {'html': ('report.html', False), 'markdown': ('REPORT.md', False), 'pdf': ('report.pdf', True)}*

format name -> (key suffix, is it bytes).

* **Type:**
  What `write_reports` can produce

### mergeset.report.html_report(analysis, `*`, title='mergeset')

Render the analysis as one self-contained HTML file.

No build step, no CDN, no network: a single file that can be opened from
disk or attached to an issue. It draws the conflict graph (nodes = changes,
edges = conflicts, textual vs validation distinguished), the maximal sets,
and the evaluation timeline.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.report.markdown_report(analysis, `*`, title='mergeset report')

Render the analysis as Markdown.

Sections, in the order a reader actually wants them: what to merge, what
stops the rest, and only then the evidence.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.report.pdf_report(analysis, `*`, title='mergeset report')

Render the analysis as a PDF, for the reader who wants one file to keep.

Rendered from the **Markdown**, not the HTML. The HTML report draws its
conflict graph and tables from an embedded JSON blob at load time, so a
print pipeline that does not execute JavaScript would render a blank page —
a PDF that looks fine until someone opens it. The Markdown is static, so
what is printed is what the report says.

Needs `pdfdol`; `pip install 'mergeset[pdf]'`. The error says so rather
than surfacing an ImportError from three frames down.

* **Return type:**
  [`bytes`](https://docs.python.org/3/builtins/stdtypes.html#bytes)

### mergeset.report.stage_breakdown(record)

Where an evaluation’s time went, stage by stage; `''` if not recorded.

The actionable version of a duration: “33 s of its 51 s installing
dependencies” says what to fix, “51 s” does not. The remainder of the
total – merging, worktree setup – is shown as `other`.

```pycon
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
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.report.write_reports(analysis, `*`, title='mergeset report', formats=('markdown', 'html'), key=None, reports=None, binary_reports=None, rootdir=None)

Render a run’s reports into the artifact store; return `{format: key}`.

The single place that knows how a run’s reports are named and where they
go, so the CLI, the library and any future surface cannot drift apart on it.

`key` defaults to `<repo-slug>/<timestamp>` — per run, so re-analysing a
repository never overwrites the answer you are comparing against. Nothing is
written into the analysed repository, ever: see [`mergeset.storage`](_autosummary/mergeset.storage.html.md#module-mergeset.storage).

```pycon
>>> from mergeset.analysis import Analysis
>>> a = Analysis(repo='/x/y/proj', base='main', base_sha='0'*40, changes=[])
>>> text, binary = {}, {}
>>> written = write_reports(a, key='run-1', reports=text, binary_reports=binary)
>>> sorted(written)
['html', 'markdown']
>>> sorted(text)
['run-1/REPORT.md', 'run-1/report.html']
```

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)


# _autosummary/mergeset.skills.html.md

# mergeset.skills

The agent skill that ships inside the package, and how to install it.

`mergeset` bundles an [Agent Skill](https://agentskills.io) — the operating
instructions an AI agent needs to drive this tool well: which oracle to ask
first, what a report does *not* mean, and what must never be committed. It is
real files inside the installed package, so `pip install mergeset` already
delivers it:

```default
>>> (skills_dir() / 'mergeset' / 'SKILL.md').is_file()
True
```

Agent hosts do not read the package, though — they read their own skills
directory. [`install_skills()`](_autosummary/mergeset.skills.html.md#mergeset.skills.install_skills) bridges the two:

```bash
mergeset install-skills                            # -> ~/.claude/skills
mergeset install-skills --target ~/.agents/skills  # any host's directory
```

The default is a symlink, so `pip install -U mergeset` updates the installed
skill too. Every part is one keyword argument away from being replaced: where
the skills come from (`skills_root`), where they go (`target`), and whether
the link is a symlink or a copy (`link`).

### Module Attributes

| [`DEFAULT_TARGET`](_autosummary/mergeset.skills.html.md#mergeset.skills.DEFAULT_TARGET)   | Where an agent host looks by default.   |
|-------------------------------------------------------------------|-----------------------------------------|

### Functions

| [`bundled_skills`](_autosummary/mergeset.skills.html.md#mergeset.skills.bundled_skills)([skills_root])                    | Yield the directory of every bundled skill (each holding a `SKILL.md`).   |
|---------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------|
| [`install_skills`](_autosummary/mergeset.skills.html.md#mergeset.skills.install_skills)([target, skills_root, link, ...]) | Put the bundled skills where an agent host will find them.                |
| [`skills_dir`](_autosummary/mergeset.skills.html.md#mergeset.skills.skills_dir)()                                     | The directory of skills bundled inside the installed package.             |

### mergeset.skills.DEFAULT_TARGET *= '~/.claude/skills'*

Where an agent host looks by default. Overridden per call, or per host.

### mergeset.skills.bundled_skills(skills_root=None)

Yield the directory of every bundled skill (each holding a `SKILL.md`).

`skills_root` is resolved, so a relative one still yields links that work
from anywhere.

```pycon
>>> [p.name for p in bundled_skills()]
['mergeset']
```

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)]

### mergeset.skills.install_skills(target='~/.claude/skills', `*`, skills_root=None, link=True, overwrite=False)

Put the bundled skills where an agent host will find them.

Returns the destination path of every skill installed. A destination that
already holds a skill is left alone, so re-running is safe and an edited
skill is never silently replaced — and anything *else* sitting in the way
(a file, a stale broken link) raises rather than being reported as fine.

`overwrite=True` is the escape hatch, and it is not gentle: it deletes
whatever is at the destination, including a directory someone kept notes in.

```pycon
>>> import tempfile
>>> dest = tempfile.mkdtemp()
>>> installed = install_skills(dest)
>>> [Path(p).name for p in installed]
['mergeset']
>>> Path(installed[0], 'SKILL.md').read_text().startswith('---')
True
>>> install_skills(dest)          # already there, nothing to do
[]
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.skills.skills_dir()

The directory of skills bundled inside the installed package.

```pycon
>>> skills_dir().name
'skills'
```

* **Return type:**
  [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)


# _autosummary/mergeset.solve.html.md

# mergeset.solve

The search: from expensive yes/no evaluations to maximal good sets.

The search now lives in [culpa](https://github.com/i2mint/culpa) (`culpa.search`),
extracted from this module so that other tools (localising breakages after a bulk
code migration, for one) can use it without mergeset. This module re-exports it
under the names mergeset has always used; nothing in it knows about git, and the
one mergeset-specific hint it used to read (the changes a failed merge names) is
now [`mergeset.base.Evaluation.suspects`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation.suspects), which the generic search reads.

Vocabulary (standard in the MUS/MSS literature): a **conflict** is a minimal bad
set (an MUS); a **maximal good set** cannot be grown (an MSS); by Reiter’s
hitting-set duality, the complement of a maximal good set is a minimal hitting
set of the conflicts.

### Module Attributes

| [`SPLIT_AFTER`](_autosummary/mergeset.solve.html.md#mergeset.solve.SPLIT_AFTER)   | How many changes a search must have found failing alone before it splits.   |
|----------------------------------------------------------------|-----------------------------------------------------------------------------|
| [`SplitFailures`](_autosummary/mergeset.solve.html.md#mergeset.solve.SplitFailures) | the default, on, off, or a function.                                        |

### Functions

| [`as_split`](_autosummary/mergeset.solve.html.md#mergeset.solve.as_split)(split_failures, \*[, default, risk, ...])   | The strategy `split_failures` asks for, or `None` for no splitting.                  |
|-------------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------|
| [`combine_components`](_autosummary/mergeset.solve.html.md#mergeset.solve.combine_components)(per_component)                    | Cartesian-combine per-component maximal sets into global ones.                       |
| [`confirm_conflict`](_autosummary/mergeset.solve.html.md#mergeset.solve.confirm_conflict)(conflict, candidate, \*, ...)       | `conflict` if it fails again when run for real, else what to record.                 |
| [`find_maximal_good_sets`](_autosummary/mergeset.solve.html.md#mergeset.solve.find_maximal_good_sets)(changes, evaluate, \*)        | Enumerate maximal good subsets of `changes`, cheapest-dropped first.                 |
| [`halve_first`](_autosummary/mergeset.solve.html.md#mergeset.solve.halve_first)(evaluate, candidates, \*[, ...])         | Shrink a known-bad set by halving; QuickXplain only for a failure across the halves. |
| [`independent_components`](_autosummary/mergeset.solve.html.md#mergeset.solve.independent_components)(changes, files_of)            | Split changes into groups that cannot possibly interact via files.                   |
| [`minimal_hitting_sets`](_autosummary/mergeset.solve.html.md#mergeset.solve.minimal_hitting_sets)(conflicts, \*[, weight, ...])   | Yield each minimal hitting set of `conflicts`, cheapest total weight first.          |
| [`ordered`](_autosummary/mergeset.solve.html.md#mergeset.solve.ordered)(shrink, key, \*[, depends_on])               | `shrink` with its candidates sorted by `key` first: the order seam.                  |
| [`quickxplain`](_autosummary/mergeset.solve.html.md#mergeset.solve.quickxplain)(evaluate, candidates, \*[, ...])         | Shrink a known-bad set to one minimal conflict, in O(k log n) evaluations.           |
| [`shrink_linear`](_autosummary/mergeset.solve.html.md#mergeset.solve.shrink_linear)(evaluate, candidates, \*[, ...])       | One-at-a-time conflict shrinking: `n` evaluations, dead simple.                      |
| [`split_culprits`](_autosummary/mergeset.solve.html.md#mergeset.solve.split_culprits)(items, evaluate, \*[, p, ...])        | Find the items of `items` that fail on their own, by generalised binary splitting.   |
| [`two_round_split`](_autosummary/mergeset.solve.html.md#mergeset.solve.two_round_split)(items, evaluate, \*[, ...])          | `split_in_two_rounds()`, called like `culpa.split.split_culprits()`.                 |

### Classes

| [`SearchState`](_autosummary/mergeset.solve.html.md#mergeset.solve.SearchState)([conflicts, maximal_good_sets, ...])   | Everything the search accumulated.   |
|-----------------------------------------------------------------------------------------------------|--------------------------------------|

### mergeset.solve.SPLIT_AFTER *= 2*

How many changes a search must have found failing alone before it splits. One broken
change says little about the others; after two, splitting costs no more runs than going
one at a time when few are broken, and drops fewer changes that need another (#127).

### *class* mergeset.solve.SearchState(conflicts=list(), maximal_good_sets=list(), evaluations=0, narrowed_evaluations=0, elapsed=0.0, exhausted=False, maximality_proven=True, cheapest_proven=True, stopped_because='', error='', suspected_flakes=list(), rounds=0)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Everything the search accumulated. Derived entirely from the log.

#### add_conflict(conflict)

Add `conflict`, keeping the list free of non-minimal members.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

#### cheapest_proven *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= True*

Whether no other good set can drop less than the cheapest one found. False when so
many conflicts overlap that the ways to resolve them were no longer tried cheapest
first (`max_checks`), or when prerequisites (`depends_on`) made the last set
found drop more than its conflicts ask for. True once every way was tried
(`exhausted`).

#### error *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)* *= ''*

Set when an evaluation could not be performed at all. The results below
are not wrong so much as unfinished, and must not be presented as an
answer: “we could not run the experiment” is not “the experiment failed”.

#### maximality_proven *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= True*

False when the search stopped before it knew whether its last good set could
still grow (possible with `depends_on` only).

#### narrowed_evaluations *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Of `evaluations`, how many ran a narrowed check (only the failing
tests, #72) rather than the full validation.

#### rounds *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

the `evaluations`, or fewer when
`evaluate_many` ran several of them together.

* **Type:**
  How many times the search waited for runs

#### suspected_flakes *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

the
evidence of a flake, which a conflict recorded on a single failure would
have hidden. Each is also in the log as a pass after a fail.

* **Type:**
  Failing sets that did not fail when run again (`confirm`)

### mergeset.solve.SplitFailures

the default, on, off, or a function.

* **Type:**
  How `split_failures=` names a strategy

alias of [`None`](https://docs.python.org/3/builtins/constants.html#None) | [`bool`](https://docs.python.org/3/builtins/functions.html#bool) | `Callable`[[…], `Split`]

### mergeset.solve.as_split(split_failures, `*`, default=True, risk=None, whole=frozenset({}), in_batches=False)

The strategy `split_failures` asks for, or `None` for no splitting.

`default` is what `None` stands for. On (`True`) is
`split_culprits()`, or `two_round_split()` when
`in_batches` says the search runs several sets at once: it runs each of its two
rounds as one batch, for fewer waits and more runs. `risk` (`change ->
probability that it is broken`) is handed to the strategy when it says anything,
unless the strategy is a [`functools.partial()`](https://docs.python.org/3/library/functools.html#functools.partial) that already has one. A failing
set holding a change of `whole` is left in one piece: changes that rewrite tests,
whose absence from a pool changes what judges the others.

```pycon
>>> as_split(None) is split_culprits, as_split(None, default=False), as_split(False)
(True, None, None)
>>> as_split(True, in_batches=True) is two_round_split
True
>>> as_split('yes')
Traceback (most recent call last):
...
TypeError: split_failures is 'yes': give None, True, False or a function called like culpa.split_culprits.
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), `Split`]]

### mergeset.solve.combine_components(per_component)

Cartesian-combine per-component maximal sets into global ones.

```pycon
>>> [set_key(s) for s in combine_components([[frozenset('a')], [frozenset('c')]])]
[('a', 'c')]
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.solve.confirm_conflict(conflict, candidate, \*, run, shrink, out_of_budget=<function <lambda>>, on_flake=<function <lambda>>, closed=<function <lambda>>)

`conflict` if it fails again when run for real, else what to record.

`run` is a real, counted run (never answered from a log). A conflict that does not
reproduce is a suspected flake (`on_flake`). The failing `candidate` it was shrunk
from is then run again: when that passes it is a good set (returns `None`); when it
fails the failure is taken as real, and is shrunk afresh with real runs only (that
shrink is not confirmed again: a second flake inside it is not caught).

Confirmation stops when `out_of_budget()` says the run budget is spent (a probe
with `max_runs=1` once spent four runs on confirming; mergeset#93): what is not yet
confirmed stays recorded rather than being dropped or called good unrun. Before the
first run that is the `conflict`; once its flake is suspected and the `candidate`
cannot be re-run, `None` would call an unrun set good, so the `candidate` itself
(it failed once, and is a conflict, if not a minimal one) is returned.

`closed` says what `run` really runs for a set (with its prerequisites): the
`candidate` is not run again when that is what has just passed.

```pycon
>>> passes = lambda s: Outcome(s, Verdict.PASS)  # neither run reproduces a failure
>>> run = passes
>>> confirm_conflict(frozenset('a'), frozenset('ab'), run=run, shrink=None) is None
True
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.solve.find_maximal_good_sets(changes, evaluate, \*, evaluate_many=None, at_once=None, known_conflicts=(), depends_on=None, weight=None, max_evaluations=None, max_seconds=None, max_sets=None, finish_shrink=True, max_checks=5000000, shrink=<function quickxplain>, suspects=None, narrow=None, confirm=None, split=None, split_after=1, on_event=None)

Enumerate maximal good subsets of `changes`, cheapest-dropped first.

* **Parameters:**
  * **changes** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]) – The change ids in play.
  * **evaluate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], `OutcomeLike`]) – The (cached, log-backed) oracle: a set in, an outcome or a plain
    `True`/`False` out.
  * **evaluate_many** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]], [`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[`OutcomeLike`]]]) – The same oracle for a batch of sets, `[set, ...] -> [outcome,
    ...]`, for machines that are idle (`culpa.in_threads(evaluate,
    workers=8)`). A failure is then shrunk with the sets it may need next run
    together (`culpa.ahead`): the same conflict, for fewer waits
    (`SearchState.rounds`) and more runs. A `split` that takes an
    `evaluate_many` is given it too: every set of its batches is needed,
    where only the first of a shrink’s is (the others are guesses). Sets the
    search has already run are asked again: the oracle answers them from its
    own memory (`localize`’s and mergeset’s do). Everything else goes through
    `evaluate`: the next set to try, a `narrow` check, `confirm`. Every run
    counts against the budgets. Under `max_evaluations`, sets are guessed at
    only with the runs left beyond what a pair may still take (`4 log2(n)`). The
    answer can still be less than one set at a time finds: with 16 at once, it was
    in 87 of 750 random searches with 5 to 90 runs (55 with 7 at once).
    An oracle whose passes take more `runs` than its failures can also pass the
    budget by most of a batch: what a pass costs is not known until the first one.
    An `ERROR` for a set only guessed at ends nothing (an exception does). Not
    used with a `shrink` that is not known to choose by the answers alone
    (picire’s): one of yours that does says `shrink.asks_in_turn = True`.
    Choosing a batch replays the shrink from its start, which is nothing beside a
    run, but for [`shrink_linear()`](_autosummary/mergeset.solve.html.md#mergeset.solve.shrink_linear) on many hundreds of changes: minutes in all.
  * **at_once** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – The most sets in one batch. Default: what `evaluate_many.at_once` says
    (`in_threads` says its `workers`), else `culpa.ahead.AT_ONCE`.
  * **known_conflicts** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflicts already known for free — e.g. textual
    `git merge-tree` conflicts and singletons whose own CI is red.
    These cost zero evaluations and prune enormously.
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]]) – `child -> parent` for stacked changes. When given, only
    downward-closed sets are ever proposed (a change is never evaluated
    without the changes it is built on) and dropping a change implicitly
    drops everything stacked on it. See `culpa.prereq`.
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `id -> cost of dropping it`. Higher means “keep me”.
  * **max_evaluations** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets. Whichever trips first
    stops the search; partial results are always returned. Seconds are also
    looked at while choosing the next set to run, never during a run.
  * **max_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Budgets. Whichever trips first
    stops the search; partial results are always returned. Seconds are also
    looked at while choosing the next set to run, never during a run.
  * **max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets. Whichever trips first
    stops the search; partial results are always returned. Seconds are also
    looked at while choosing the next set to run, never during a run.
  * **finish_shrink** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Whether a failure being shrunk to a conflict when a budget runs
    out is shrunk to the end (default), which takes a few runs more: about
    `2 log2(n)` for each change in the conflict. `False` stops before the
    next run (a set for which `evaluate.remembers(set)` is true, when it has
    that attribute, takes none), and that failure is in no conflict: a caller must then not take
    the set it was seen in for a good one.
  * **max_checks** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Work the whole search may spend on comparing ways to resolve the
    conflicts, to try the cheapest first (`culpa.hitting`); past it, a cheap
    one is tried and `cheapest_proven` is `False`. `None`: no limit.
  * **shrink** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflict-minimization strategy ([`quickxplain()`](_autosummary/mergeset.solve.html.md#mergeset.solve.quickxplain) by default).
  * **suspects** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`Outcome`, [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]) – `(failed evaluation, the set) -> the changes it implicates`.
    Lets the search shrink within the implicated changes instead of
    halving the whole set. A wrong hint costs one wasted check and then
    falls back. An outcome’s own `suspects` attribute, when
    present, is tried first.
  * **narrow** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`Outcome`, [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], `OutcomeLike`]]]]) – `(failed evaluation, the set) -> a cheaper oracle, or None`.
    The cheaper oracle checks only what reproduces that failure (the
    failing tests); the failure is shrunk with it, and the conflict it
    finds is recorded only once `evaluate` confirms it is a minimal
    conflict (it fails, and every set one change smaller passes). The
    narrowed check is used only if it fails on the set and passes on
    the base; otherwise, or if the confirmation fails, the failure is
    shrunk with `evaluate` (i2mint/mergeset#72). So it is after an
    `ERROR` in any of these runs: narrowing tries sets the plain search
    may never need, so one that cannot be run ends the shortcut, not the
    search. Sets of two changes or fewer are never narrowed: there is
    nothing to save.
  * **confirm** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], `OutcomeLike`]]) – An oracle that really runs the set (never answered from the
    log), used to confirm each minimal conflict once before it is
    recorded (i2mint/mergeset#76). Only a FAIL can be a flake under
    monotone validation, and only a conflict decides anything, so one
    extra run per conflict does what retrying every failure does at a
    fraction of the cost. A conflict that passes the second time is
    *not* recorded: it goes to `SearchState.suspected_flakes`, and the
    failing set it came from is run again, so the supersets are
    searched afresh (if that passes too, it is a good set; if it fails
    again the failure was real and is shrunk with fresh runs). `None`
    (the default here) records a conflict on its first failure.
  * **split** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), `Split`]]) – How to look for several broken changes at once:
    `culpa.split.split_culprits()`, a `partial` of it with another
    `pool_size=`, or any function that takes the items, the oracle, and
    `depends_on`, `suspects`, `confirm`, `max_runs`, `max_seconds` and
    `on_event` by name, and returns a `culpa.split.Split`. The first failure after
    `split_after` changes were found failing on their own is split, once, and
    what is left is searched as usual. A failure that `suspects` or `narrow`
    has a clue for is not: following the clue is cheaper (unless a narrowed
    check could not be run). A splitter whose signature names `evaluate_many`
    (`culpa.rounds.two_round_split()`, a `partial` of it, or a wrapper
    made with [`functools.wraps()`](https://docs.python.org/3/library/functools.html#functools.wraps), which shows the wrapped signature) is
    given this search’s, when it has one: its runs are counted and budgeted as
    the others are, and a batch of up to `at_once` sets is one wait
    (`SearchState.rounds`). A wrapper that only takes `**options` is not. `None`
    (default): one conflict at a time.
  * **split_after** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many changes the search must have found failing on their own
    before it splits (default 1, so one broken change costs what it did).
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event_name, payload)` progress callback.
* **Return type:**
  [`SearchState`](_autosummary/mergeset.solve.html.md#mergeset.solve.SearchState)
* **Returns:**
  A [`SearchState`](_autosummary/mergeset.solve.html.md#mergeset.solve.SearchState). `exhausted` says whether the answer is
  complete or merely the best found within budget.

```pycon
>>> bad = [{'a', 'c'}]
>>> def ev(s):
...     ok = not any(p <= set(s) for p in bad)
...     return Outcome(s, Verdict.PASS if ok else Verdict.FAIL)
>>> state = find_maximal_good_sets(['a', 'b', 'c'], ev)
>>> [set_key(s) for s in state.maximal_good_sets]
[('a', 'b'), ('b', 'c')]
>>> [set_key(c) for c in state.conflicts]
[('a', 'c')]
```

### mergeset.solve.halve_first(evaluate, candidates, `*`, background=frozenset({}), key=None)

Shrink a known-bad set by halving; QuickXplain only for a failure across the halves.

Bisection as a merge queue does it (generalized binary splitting, Hwang 1972): run
one half; if it fails, keep halving inside it; if it passes, run the other half
and keep halving there. When both halves pass, the failure needs members of both
(an interaction), and [`quickxplain()`](_autosummary/mergeset.solve.html.md#mergeset.solve.quickxplain) finds it (i2mint/mergeset#74).

`key` orders the candidates before they are split (see [`ordered()`](_autosummary/mergeset.solve.html.md#mergeset.solve.ordered)).

Measured against [`quickxplain()`](_autosummary/mergeset.solve.html.md#mergeset.solve.quickxplain): for one culprit the two cost the same runs
(a mean of 4.5, 6 and 7.5 at n = 8, 16, 32; QuickXplain is recursive halving
too), and inside the search, with the log answering repeated sets, halving costs
a few percent more with several culprits or interactions. It is kept as the
strategy a merge queue names, so the two can be compared on one log; what pays
is the order of the split ([`ordered()`](_autosummary/mergeset.solve.html.md#mergeset.solve.ordered)).

```pycon
>>> bad = {'c'}
>>> runs = []
>>> def ev(s):
...     runs.append(set_key(s))
...     return Outcome(s, Verdict.FAIL if bad & set(s) else Verdict.PASS)
>>> sorted(halve_first(ev, 'abcdefgh')), len(runs)
(['c'], 4)
>>> bad_pair = [{'a', 'h'}]
>>> def ev2(s):
...     return Outcome(s, Verdict.FAIL if any(p <= set(s) for p in bad_pair) else Verdict.PASS)
>>> sorted(halve_first(ev2, 'abcdefgh'))
['a', 'h']
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.solve.independent_components(changes, files_of)

Split changes into groups that cannot possibly interact via files.

Two changes touching disjoint file sets cannot conflict textually, and (as a
working assumption worth stating out loud) rarely conflict semantically.
Connected components of the file-overlap graph are therefore independent
subproblems: solve each separately and combine the answers freely, which
turns one `2**n` search into several much smaller ones.

```pycon
>>> files = {'a': ['x.py'], 'b': ['x.py'], 'c': ['y.py']}
>>> [set_key(g) for g in independent_components(files, files.get)]
[('a', 'b'), ('c',)]
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.solve.minimal_hitting_sets(conflicts, `*`, weight=None, limit=None, max_checks=None)

Yield each minimal hitting set of `conflicts`, cheapest total weight first.

A hitting set touches every conflict; its complement is therefore a set with
no known conflict inside it. Enumerating hitting sets cheapest-first means
the solver proposes dropping the *least valuable* changes first.

* **Parameters:**
  * **conflicts** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – The sets to hit.
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `item -> cost of having it in the hitting set`, 0 or more (default 1).
  * **limit** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Stop after this many.
  * **max_checks** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Work allowed before the order is given up. `None` (default) never gives it up, however long it takes: the
    first answer is the cheapest. With a limit, use `HittingSets`, which
    says whether the order still holds.
* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

```pycon
>>> hs = minimal_hitting_sets([frozenset({'a', 'b'}), frozenset({'b', 'c'})])
>>> [sorted(h) for h in itertools.islice(hs, 3)]
[['b'], ['a', 'c']]
```

### mergeset.solve.ordered(shrink, key, `*`, depends_on=None)

`shrink` with its candidates sorted by `key` first: the order seam.

Every shrink here splits its candidates in the order given, so the order decides
which changes share a half. Riskiest first (a per-item risk score)
keeps the likely culprits together, and the half that holds them is usually the
one that fails: measured on random worlds, about a third fewer runs when the
risks are informative, whichever shrink is used (i2mint/mergeset#75).

With `depends_on` (`child -> parent`) an item still comes after the ones it needs:
before them, [`quickxplain()`](_autosummary/mergeset.solve.html.md#mergeset.solve.quickxplain) would blame it for one that fails alone.

```pycon
>>> runs = []
>>> def ev(s):
...     runs.append(set_key(s))
...     return Outcome(s, Verdict.FAIL if 'p' in s else Verdict.PASS)
>>> sorted(ordered(quickxplain, key=lambda c: (c != 'p', c))(ev, 'abcdefghijklmnop'))
['p']
>>> 'p' in runs[0]  # the first half tried holds the risky change
True
```

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.solve.quickxplain(evaluate, candidates, `*`, background=frozenset({}))

Shrink a known-bad set to one minimal conflict, in O(k log n) evaluations.

Junker’s QuickXplain: recursive halving that costs `O(k log(n/k))`
evaluations for a conflict of size `k` among `n` candidates, rather than
the `O(n)` of naive one-at-a-time removal.

* **Parameters:**
  * **evaluate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], `OutcomeLike`]) – The (cached) oracle.
  * **candidates** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]) – Members that may be part of the conflict.
  * **background** ([`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)) – Members always present and assumed not, on their own, bad.
* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)
* **Returns:**
  A minimal subset `C` of `candidates` with `background | C` bad.

```pycon
>>> bad_pairs = [{'a', 'c'}]
>>> def ev(s):
...     ok = not any(p <= set(s) for p in bad_pairs)
...     return Outcome(s, Verdict.PASS if ok else Verdict.FAIL)
>>> sorted(quickxplain(ev, ['a', 'b', 'c', 'd']))
['a', 'c']
```

### mergeset.solve.shrink_linear(evaluate, candidates, `*`, background=frozenset({}))

One-at-a-time conflict shrinking: `n` evaluations, dead simple.

Kept because it is the obviously-correct reference that
[`quickxplain()`](_autosummary/mergeset.solve.html.md#mergeset.solve.quickxplain) is checked against, and because for very small `n` it
is not actually slower.

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.solve.split_culprits(items, evaluate, `*`, p=None, pool_size=None, risk=None, background=frozenset({}), depends_on=None, suspects=None, confirm_singles=True, confirm=None, max_runs=None, max_seconds=None, on_event=None)

Find the items of `items` that fail on their own, by generalised binary splitting.

* **Parameters:**
  * **items** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]) – The candidates.
  * **evaluate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], `OutcomeLike`]) – The oracle. Each test is `evaluate(background | pool)`.
  * **p** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Prior probability that an item is broken. `None`: estimated as it goes.
  * **pool_size** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`None`](https://docs.python.org/3/builtins/constants.html#None), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`PoolState`], [`int`](https://docs.python.org/3/builtins/functions.html#int)]]) – How big the next pool is, when `p` is not known: a name of
    `culpa.pooling.POOL_SIZES` (`'gallop'`, the default;
    `'estimated'`; `'zigzag'`) or a function of a
    `culpa.pooling.PoolState`.
  * **risk** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `item -> probability it is broken` (see `check_risk()`). Items at
    or above `ALONE_FROM` are tested alone; the rest are pooled, least
    risky first.
  * **background** ([`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)) – Items always present (already known good).
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]]) – `item -> the item it needs`. A pool is run with everything it
    needs, an item is tested after what it needs, and one that needs a culprit
    is not tested at all: it goes to `Split.blocked`.
  * **suspects** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`OutcomeLike`, [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable)]]]) – `(failed evaluation, the set) -> the items it implicates`. They are
    tested first, in place of the first half. A wrong hint costs one run. An
    outcome’s own `suspects` attribute is tried before.
  * **confirm_singles** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Run an item the halving only *deduced* (its half was never
    seen failing on its own) before calling it a culprit (default True).
    Without it an interaction inside a pool is misreported as a culprit; with
    it, the last set seen failing is reported as unexplained.
  * **confirm** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], `OutcomeLike`]]) – An oracle that really runs a set again (for flaky oracles). When
    given, every culprit, deduced or seen, is run alone once more through it
    before it is believed; one that passes there is reported as unexplained.
    `culpa.confidence.until_sure()` makes one that runs it as often as it
    takes.
  * **max_runs** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets; the answer so far is returned when one trips.
  * **max_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Budgets; the answer so far is returned when one trips.
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event_name, payload)` progress callback: `'split_run'` after
    each run, `'culprit'` and `'unexplained'` as they are found.
* **Return type:**
  `Split`

```pycon
>>> from culpa.base import as_oracle
>>> pair = {'a', 'b'}                     # fail only together
>>> s = split_culprits('abcdefgh', as_oracle(lambda x: not pair <= x), p=0.1)
>>> s.culprits, [set_key(u) for u in s.unexplained]
([], [('a', 'b')])
```

A culprit next to an interaction is still found:

```pycon
>>> s = split_culprits('abcdefgh', as_oracle(lambda x: not (pair <= x or 'g' in x)), p=0.01)
>>> s.culprits
['g']
```

An item that needs a culprit is not run:

```pycon
>>> s = split_culprits('abc', as_oracle(lambda x: 'a' not in x), depends_on={'b': 'a'})
>>> s.culprits, s.blocked, s.cleared
(['a'], ['b'], ['c'])
```

### mergeset.solve.two_round_split(items, evaluate, `*`, evaluate_many=None, p=None, risk=None, depends_on=None, suspects=None, confirm=None, max_runs=None, max_seconds=None, seed=0, on_event=None)

`split_in_two_rounds()`, called like `culpa.split.split_culprits()`.

So it can be the `split=` of `culpa.search.find_maximal_good_sets()`, which
hands a splitter that takes `evaluate_many` its own batch oracle, counted and
budgeted. Without one, `evaluate` runs the sets one after the other: more runs than
`split_culprits`, for nothing. `suspects` is not used: every set of a round is
chosen before any answer. `confirm` runs each culprit again, one after the other.

```pycon
>>> from culpa.base import as_oracle
>>> broken = {'c07', 'c31'}
>>> check = as_oracle(lambda s: not broken & s)
>>> found = two_round_split([f'c{i:02d}' for i in range(60)], check,
...                         evaluate_many=in_threads(check, workers=4), p=0.03)
>>> sorted(found.culprits), found.rounds
(['c07', 'c31'], 2)
```

* **Return type:**
  `Split`


# _autosummary/mergeset.sources.html.md

# mergeset.sources

Change sources: where the candidate changes come from.

A **source** is any callable returning an iterable of [`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change).
Branches, pull requests and explicit commit lists are just different sources of
the same thing — a `base..head` range — which is why the rest of the package
never mentions the word “PR”.

PR sources carry the extra metadata that only a forge knows (author, title, CI
status, base branch, draft flag, stack relationships); it rides along in
`Change.meta` and is used for weighting and for the report, never by the
solver.

### Module Attributes

| [`PR_FIELDS`](_autosummary/mergeset.sources.html.md#mergeset.sources.PR_FIELDS)     | Fields worth asking `gh` for; anything else is noise in the report.   |
|----------------------------------------------------------------|-----------------------------------------------------------------------|
| [`CODE_STEP`](_autosummary/mergeset.sources.html.md#mergeset.sources.CODE_STEP)     | A failed CI step that says something about the code ...               |
| [`NOT_CODE_STEP`](_autosummary/mergeset.sources.html.md#mergeset.sources.NOT_CODE_STEP) |                                                                       |
| [`STEPS_TIMEOUT`](_autosummary/mergeset.sources.html.md#mergeset.sources.STEPS_TIMEOUT) | Seconds one `gh api` call about a failed job may take.                |

### Functions

| [`branch_changes`](_autosummary/mergeset.sources.html.md#mergeset.sources.branch_changes)(repo, branches, \*[, base, prefix])   | Changes from local or remote branches.                                 |
|-------------------------------------------------------------------------------------------------------|------------------------------------------------------------------------|
| [`check_gh_capability`](_autosummary/mergeset.sources.html.md#mergeset.sources.check_gh_capability)()                                | Raise a fixable error if the GitHub CLI is unusable.                   |
| [`commit_changes`](_autosummary/mergeset.sources.html.md#mergeset.sources.commit_changes)(repo, commits, \*[, base])            | Changes from an explicit list of commit-ishes, one change per commit.  |
| [`detect_stacks`](_autosummary/mergeset.sources.html.md#mergeset.sources.detect_stacks)(changes)                               | Map change id -> the change id it is stacked on, for PR stacks.        |
| [`fetch_failed_steps`](_autosummary/mergeset.sources.html.md#mergeset.sources.fetch_failed_steps)(checks, \*[, timeout])            | Names of the failed steps behind a PR's failed checks, read with `gh`. |
| [`fetch_pull_requests`](_autosummary/mergeset.sources.html.md#mergeset.sources.fetch_pull_requests)(repo_spec, \*[, author, ...])    | Raw `gh pr list` records for `repo_spec` (`owner/name`).               |
| [`local_branch_names`](_autosummary/mergeset.sources.html.md#mergeset.sources.local_branch_names)(repo, \*[, pattern, exclude])     | Local branch names, optionally filtered by a glob `pattern`.           |
| [`pr_changes`](_autosummary/mergeset.sources.html.md#mergeset.sources.pr_changes)(repo, pull_requests, \*[, base, ...])     | Turn `gh pr list` records into changes.                                |
| [`red_is_from_code`](_autosummary/mergeset.sources.html.md#mergeset.sources.red_is_from_code)(step_names)                         | Whether the failed steps show the *code* failing (i2mint/mergeset#78). |
| [`size_weight`](_autosummary/mergeset.sources.html.md#mergeset.sources.size_weight)(repo, change)                            | Default weight: how much it costs to drop this change.                 |

### mergeset.sources.CODE_STEP *= re.compile('\\\\b(test|lint|build|compile|type.?check|validat|pytest|unittest|doctest|vitest|jest|tox|ruff|flake8|black|format|mypy|pyright|tsc|clippy|cargo (check|test)|pre-commit)', re.IGNORECASE)*

A failed CI step that says something about the code …

### mergeset.sources.NOT_CODE_STEP *= re.compile('\\\\b(install|set ?up|checkout|cache\\\\b|restore|download|publish|deploy|release|attest)|^(run )?upload', re.IGNORECASE)*

… unless it is about getting ready, or shipping, whatever else it says.

### mergeset.sources.PR_FIELDS *= 'number,title,author,headRefName,headRefOid,baseRefName,baseRefOid,isCrossRepository,isDraft,updatedAt,createdAt,state,mergeable,statusCheckRollup,url,additions,deletions,changedFiles'*

Fields worth asking `gh` for; anything else is noise in the report.

### mergeset.sources.STEPS_TIMEOUT *= 30*

Seconds one `gh api` call about a failed job may take.

### mergeset.sources.branch_changes(repo, branches, `*`, base='HEAD', prefix='')

Changes from local or remote branches.

```pycon
>>> list(branch_changes('.', []))
[]
```

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]

### mergeset.sources.check_gh_capability()

Raise a fixable error if the GitHub CLI is unusable.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.sources.commit_changes(repo, commits, `*`, base='HEAD')

Changes from an explicit list of commit-ishes, one change per commit.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]

### mergeset.sources.detect_stacks(changes)

Map change id -> the change id it is stacked on, for PR stacks.

A PR whose base ref is another candidate’s head ref is *stacked*: only
prefixes of the chain make sense as a merge set, because the child contains
the parent. Recorded so the report can say so and the solver can be told.

```pycon
>>> a = Change(id='pr1', head='origin/a', base='origin/main', source='pr',
...            meta={'head_ref': 'a', 'base_ref': 'main'})
>>> b = Change(id='pr2', head='origin/b', base='origin/a', source='pr',
...            meta={'head_ref': 'b', 'base_ref': 'a'})
>>> detect_stacks([a, b])
{'pr2': 'pr1'}
```

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.sources.fetch_failed_steps(checks, `*`, timeout=30)

Names of the failed steps behind a PR’s failed checks, read with `gh`.

`None` when they cannot be told: a check that is not a GitHub Actions job,
or a job `gh` cannot read. Steps found before that still count.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### mergeset.sources.fetch_pull_requests(repo_spec, `*`, author=None, state='open', limit=100, extra_args=(), timeout=None)

Raw `gh pr list` records for `repo_spec` (`owner/name`).

`timeout` is the seconds `gh` may take; past it, a `CapabilityError`.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

### mergeset.sources.local_branch_names(repo, `*`, pattern=None, exclude=())

Local branch names, optionally filtered by a glob `pattern`.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.sources.pr_changes(repo, pull_requests, `*`, base=None, ref_of=None, failed_steps=None)

Turn `gh pr list` records into changes.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Local clone the refs live in.
  * **pull_requests** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]) – Records as produced by [`fetch_pull_requests()`](_autosummary/mergeset.sources.html.md#mergeset.sources.fetch_pull_requests).
  * **base** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Override base for every change. Default: each PR’s own base ref,
    which is what makes stacked PRs visible rather than silently wrong.
  * **failed_steps** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]]) – `checks -> names of the failed steps` (or `None`),
    asked only about a red PR: [`fetch_failed_steps()`](_autosummary/mergeset.sources.html.md#mergeset.sources.fetch_failed_steps). The result
    decides `meta['ci_from_code']`; without it every red is taken to
    be the code’s.
  * **ref_of** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – How to name a PR’s head ref locally. Default `origin/<headRef>`.
* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]

### mergeset.sources.red_is_from_code(step_names)

Whether the failed steps show the *code* failing (i2mint/mergeset#78).

A red from installing dependencies, fetching, publishing or runner setup is
an experiment that could not be performed, not evidence against the change
(ADR 0017). `None` (the steps cannot be told) is not evidence either.

```pycon
>>> red_is_from_code(['Run Tests']), red_is_from_code(['Install Dependencies'])
(True, False)
>>> red_is_from_code(['Set up Python', 'Lint']), red_is_from_code(None)
(True, False)
>>> [red_is_from_code([s]) for s in ('Install test dependencies',
...      'Build and publish', 'Attest build provenance', 'Fetch latest tags')]
[False, False, False, False]
>>> red_is_from_code(['Run pytest -p no:cacheprovider tests/test_install.py'])
True
>>> [red_is_from_code([s]) for s in ('Run doctests', 'Run vitest',
...      'Run tests and upload coverage', 'Upload test results')]
[True, True, True, False]
```

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### mergeset.sources.size_weight(repo, change)

Default weight: how much it costs to drop this change.

Bigger changes are worth more (dropping a 900-line PR wastes more work than
dropping a typo fix), so the weighted hitting set prefers to drop the small
ones. `log`-shaped so one huge branch does not dominate everything.

Override with any `Change -> float`; PR metadata (priority labels,
author, age) is right there in `change.meta` for the taking.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)


# _autosummary/mergeset.stacks.html.md

# mergeset.stacks

Stacked changes: when the candidates are not independent.

A pull request opened against another pull request’s branch already *contains*
it. That single fact breaks the assumption that any subset of the candidates is
a meaningful thing to evaluate, and it breaks it in three places at once:

- **Validity.** Asking for `{616}` when 616 is stacked on 604 on 587 really
  means `{587, 604, 616}`. A valid set must be **downward-closed** under the
  parent relation. Note “downward-closed in a forest”, not “a prefix of a
  chain”: stacks branch, so two changes can be siblings on the same parent.
- **Cost.** Merging a stack’s tip brings every ancestor with it, so merging the
  ancestors explicitly is wasted work and can perturb merge order. Reduce a set
  to its **tips** before merging.
- **Weight.** Dropping a change drops its whole descendant cone. Weighting
  changes independently lets a hitting set cheerfully discard thousands of lines
  while believing it discarded one small PR.

Discovering the relation is [`mergeset.sources.detect_stacks()`](_autosummary/mergeset.sources.html.md#mergeset.sources.detect_stacks); acting on it
is here. The dependency map is always `child -> parent`.

The functions live in `culpa.prereq` (prerequisites between items, in general)
and are re-exported here.

### Functions

| [`ancestors`](_autosummary/mergeset.stacks.html.md#mergeset.stacks.ancestors)(change, parents)             | Every change `change` is stacked on, transitively.                          |
|-----------------------------------------------------------------------------------------|-----------------------------------------------------------------------------|
| [`close_down`](_autosummary/mergeset.stacks.html.md#mergeset.stacks.close_down)(subset, parents)            | Add every ancestor, so the set becomes a valid thing to ask for.            |
| [`close_up`](_autosummary/mergeset.stacks.html.md#mergeset.stacks.close_up)(subset, parents)              | Add every descendant — what dropping these changes actually costs.          |
| [`cone_weights`](_autosummary/mergeset.stacks.html.md#mergeset.stacks.cone_weights)(weights, parents)         | Re-weight each change by the cost of dropping its whole descendant cone.    |
| [`count_closed_subsets`](_autosummary/mergeset.stacks.html.md#mergeset.stacks.count_closed_subsets)(parents, changes) | How many downward-closed subsets exist — the size of the real search space. |
| [`descendants`](_autosummary/mergeset.stacks.html.md#mergeset.stacks.descendants)(change, parents)           | Every change stacked on `change`, transitively — its *cone*.                |
| [`largest_closed_subset`](_autosummary/mergeset.stacks.html.md#mergeset.stacks.largest_closed_subset)(subset, parents) | Drop members whose ancestors are missing — the set you can actually merge.  |
| [`stack_roots`](_autosummary/mergeset.stacks.html.md#mergeset.stacks.stack_roots)(parents, changes)          | Group changes into stacks (connected components of the parent relation).    |
| [`tips`](_autosummary/mergeset.stacks.html.md#mergeset.stacks.tips)(subset, parents)                  | The members of `subset` that nothing else in `subset` is stacked on.        |

### mergeset.stacks.ancestors(change, parents)

Every change `change` is stacked on, transitively.

```pycon
>>> set_key(ancestors('c', {'c': 'b', 'b': 'a'}))
('a', 'b')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.stacks.close_down(subset, parents)

Add every ancestor, so the set becomes a valid thing to ask for.

```pycon
>>> set_key(close_down({'c'}, {'c': 'b', 'b': 'a'}))
('a', 'b', 'c')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.stacks.close_up(subset, parents)

Add every descendant — what dropping these changes actually costs.

```pycon
>>> set_key(close_up({'a'}, {'c': 'b', 'b': 'a'}))
('a', 'b', 'c')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.stacks.cone_weights(weights, parents)

Re-weight each change by the cost of dropping its whole descendant cone.

Dropping a stack’s root drops the stack. The hitting set has to know that,
or it will pick the “cheapest” change and take eight thousand lines with it.

```pycon
>>> cone_weights({'a': 1.0, 'b': 2.0}, {'b': 'a'})
{'a': 3.0, 'b': 2.0}
```

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`Hashable`](https://docs.python.org/3/library/typing.html#typing.Hashable), [`float`](https://docs.python.org/3/builtins/functions.html#float)]

### mergeset.stacks.count_closed_subsets(parents, changes)

How many downward-closed subsets exist — the size of the real search space.

Worth reporting: on a 15-change forest of four stacks this is 576 rather
than 32768, which is the difference between “enumerate carefully” and
“hopeless”.

```pycon
>>> count_closed_subsets({'b': 'a'}, ['a', 'b'])
3
```

* **Return type:**
  [`int`](https://docs.python.org/3/builtins/functions.html#int)

### mergeset.stacks.descendants(change, parents)

Every change stacked on `change`, transitively — its *cone*.

```pycon
>>> set_key(descendants('a', {'c': 'b', 'b': 'a', 'd': 'a'}))
('b', 'c', 'd')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.stacks.largest_closed_subset(subset, parents)

Drop members whose ancestors are missing — the set you can actually merge.

This is the *other* way to make a set valid, and it is the one the solver
needs: when the search decides to drop a parent, the descendants have to go
too, and no amount of wanting them back changes that.

```pycon
>>> set_key(largest_closed_subset({'b', 'c'}, {'c': 'b', 'b': 'a'}))
()
>>> set_key(largest_closed_subset({'a', 'b', 'd'}, {'c': 'b', 'b': 'a'}))
('a', 'b', 'd')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### mergeset.stacks.stack_roots(parents, changes)

Group changes into stacks (connected components of the parent relation).

```pycon
>>> [set_key(g) for g in stack_roots({'b': 'a', 'd': 'c'}, 'abcde')]
[('a', 'b'), ('c', 'd'), ('e',)]
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.stacks.tips(subset, parents)

The members of `subset` that nothing else in `subset` is stacked on.

Merging these brings the rest along for free.

```pycon
>>> set_key(tips({'a', 'b', 'c'}, {'c': 'b', 'b': 'a'}))
('c',)
>>> set_key(tips({'a', 'b', 'd'}, {'b': 'a', 'd': 'a'}))
('b', 'd')
```

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)


# _autosummary/mergeset.stats.html.md

# mergeset.stats

Statistics of an evaluation log: the inputs a batching policy needs, measured.

Whether to batch changes, and how many at a time, turns on four numbers that used to
be read out of the log by hand (i2mint/mergeset#70):

- **p-hat**, the share of the changes searched that had to be dropped because of a
  *validation* conflict (a hidden integration failure), with a Wilson interval.
  “Had to be dropped” is the smallest set of changes that hits every observed
  conflict, so an interaction of two changes costs one drop, not two. Changes that
  could not even be merged (textual conflicts) cost no validation run, so they are
  counted apart. Only those found while searching leave a row: exclusions known up
  front (the pairwise pre-oracle, a change’s own red CI) are not in the log.
- **conflict sizes**: a conflict is a minimal failing set; size 1 is a single bad
  change, size 2 or more an interaction. Which is more common decides which search
  strategy is cheaper.
- **durations**: the median of passing and of failing evaluations, and per stage
  when the rows recorded stages. Failing runs usually end sooner.
- **flakes**: a set judged more than once, against the same commits, with
  disagreeing verdicts (a non-reproducing result), and monotonicity violations (a
  passing set that contains a failing one: the log’s own definition).

Rows are first grouped into *searches*: rows about the same base, validator and
resolver whose commits agree. A set that failed on one head and passed on a rewritten
one is a fix, not a flake. Rows that record no commits are one group of their own,
used for conflicts and durations but never for flakes. An empty-set row is the base
itself: a failing one is reported as `base_failing` and is no conflict.

[`log_statistics()`](_autosummary/mergeset.stats.html.md#mergeset.stats.log_statistics) takes rows (an [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog) iterates
as them) and an optional date range; [`format_statistics()`](_autosummary/mergeset.stats.html.md#mergeset.stats.format_statistics) renders the result,
and `mergeset show-log --stats` prints it.

```pycon
>>> from mergeset.base import Evaluation, Stage, Verdict
>>> rows = [
...     Evaluation(frozenset('a'), Verdict.PASS, duration=10.0),
...     Evaluation(frozenset('b'), Verdict.PASS, duration=12.0),
...     Evaluation(frozenset('c'), Verdict.PASS, duration=11.0),
...     Evaluation(frozenset('ab'), Verdict.FAIL, stage=Stage.VALIDATE, duration=4.0),
... ]
>>> stats = log_statistics(rows)
>>> stats.changes_searched, stats.changes_dropped, stats.conflict_sizes
(3, 1, {2: 1})
>>> round(stats.p_hat, 2), stats.interaction_share
(0.33, 1.0)
```

### Module Attributes

| [`DFLT_Z`](_autosummary/mergeset.stats.html.md#mergeset.stats.DFLT_Z)   | The normal quantile of the default 95% Wilson interval.   |
|-----------------------------------------------------------|-----------------------------------------------------------|

### Functions

| [`format_statistics`](_autosummary/mergeset.stats.html.md#mergeset.stats.format_statistics)(stats)                    | The statistics as plain text, one fact per line.                            |
|----------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------|
| [`log_statistics`](_autosummary/mergeset.stats.html.md#mergeset.stats.log_statistics)(rows, \*[, since, until, z]) | The statistics of `rows`, optionally restricted to a date range.            |
| [`wilson_interval`](_autosummary/mergeset.stats.html.md#mergeset.stats.wilson_interval)(k, n, \*[, z])              | The Wilson score interval of a proportion `k / n` (`(0, 1)` when `n == 0`). |

### Classes

| [`LogStatistics`](_autosummary/mergeset.stats.html.md#mergeset.stats.LogStatistics)([evaluations, verdicts, ...])   | What [`log_statistics()`](_autosummary/mergeset.stats.html.md#mergeset.stats.log_statistics) measured; every field is derived from the rows.   |
|------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------|

### mergeset.stats.DFLT_Z *= 1.959964*

The normal quantile of the default 95% Wilson interval.

### *class* mergeset.stats.LogStatistics(evaluations=0, verdicts=dict(), searches=0, unpinned_rows=0, changes_searched=0, changes_dropped=0, changes_in_conflicts=0, p_hat=None, p_interval=(0.0, 1.0), textual_exclusions=0, base_failing=False, conflict_sizes=dict(), interaction_share=None, median_pass_seconds=None, median_fail_seconds=None, stage_medians=dict(), monotonicity_violations=0, guessed_violations=0, repeated_sets=0, non_reproducing_sets=0, flake_rate=None, flake_interval=(0.0, 1.0), z=1.959964, since=None, until=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What [`log_statistics()`](_autosummary/mergeset.stats.html.md#mergeset.stats.log_statistics) measured; every field is derived from the rows.

#### base_failing *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

Whether a row says the base itself fails validation.

#### changes_dropped *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Of those, the fewest that hit every validation conflict (what had to go).

#### changes_in_conflicts *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Changes that are in some validation conflict (an upper bound on the drops).

#### changes_searched *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Changes that reached validation, summed over searches.

#### conflict_sizes *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[int](https://docs.python.org/3/builtins/functions.html#int), [int](https://docs.python.org/3/builtins/functions.html#int)]*

`{size: how many validation conflicts of that size}`.

#### guessed_violations *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

not counted above.

* **Type:**
  The same, of sets that failed only when they ran on a guess

#### monotonicity_violations *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Distinct failing sets that sit inside a passing set (`EvaluationLog.monotonicity_violations()`).

#### searches *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Groups of rows that are about the same commits (see the module docstring).

#### stage_medians *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[float](https://docs.python.org/3/builtins/functions.html#float)], [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[float](https://docs.python.org/3/builtins/functions.html#float)]]]*

no rows).

* **Type:**
  `{stage: (median seconds in passing rows, in failing rows)}` (`None`

#### textual_exclusions *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Changes in a textual (merge-stage) conflict found while searching.

#### unpinned_rows *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Rows that record no commits (kept for conflicts and durations only).

### mergeset.stats.format_statistics(stats)

The statistics as plain text, one fact per line.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.stats.log_statistics(rows, `*`, since=None, until=None, z=1.959964)

The statistics of `rows`, optionally restricted to a date range.

* **Parameters:**
  * **rows** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog), [`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]]) – Evaluations, or an [`EvaluationLog`](_autosummary/mergeset.log.html.md#mergeset.log.EvaluationLog) (all its
    rows are used, and its `rewrites_oracle` exempts the monotonicity pairs a
    test rewrite explains).
  * **until** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`date`](https://docs.python.org/3/library/datetime.html#datetime.date), [`datetime`](https://docs.python.org/3/library/datetime.html#datetime.datetime), [`None`](https://docs.python.org/3/builtins/constants.html#None)]) – ISO date/datetime strings, dates or datetimes. `since` is
    inclusive; a bare-date `until` includes that whole day. Rows with no
    timestamp are left out of a dated range.
  * **z** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Normal quantile of the Wilson intervals (default 95%).
* **Return type:**
  [`LogStatistics`](_autosummary/mergeset.stats.html.md#mergeset.stats.LogStatistics)

Only PASS and FAIL rows speak; ERROR and SKIPPED rows carry no information
about the changes and are counted in `verdicts` only. A FAIL row with no
`stage` counts as a validation failure.

### mergeset.stats.wilson_interval(k, n, `*`, z=1.959964)

The Wilson score interval of a proportion `k / n` (`(0, 1)` when `n == 0`).

```pycon
>>> tuple(round(x, 3) for x in wilson_interval(2, 10))
(0.057, 0.51)
>>> wilson_interval(0, 0)
(0.0, 1.0)
```

* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]


# _autosummary/mergeset.storage.html.md

# mergeset.storage

Where mergeset’s artifacts live, and how code reaches them.

Everything mergeset produces — reports, evaluation logs, raw validation output,
captured failure fixtures — is *derived data*. It has a different lifecycle from
code and, crucially, a different **provenance**: it is captured from whatever
repository was analysed, which is very often private. So none of it belongs in a
repository, and the default location makes sure it never lands in one by
accident:

```default
~/.local/share/mergeset/<kind>/          (%LOCALAPPDATA% on Windows)
```

Four kinds, four sub-stores:

| `reports`     | Rendered analyses — `<name>/REPORT.md`, `<name>/report.html`   |
|---------------|----------------------------------------------------------------|
| `evaluations` | The append-only JSONL evaluation logs (the source of truth)    |
| `logs`        | Raw build/test/lint output captured during validation          |
| `fixtures`    | Captured failure output kept as regression tests               |

Each store is a plain [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping) of `str -> str`,
so business logic never learns where the bytes physically are:

```default
>>> import tempfile
>>> mall = artifact_mall(rootdir=tempfile.mkdtemp())
>>> sorted(mall)
['evaluations', 'fixtures', 'logs', 'reports']
>>> reports = mall['reports']
>>> reports['demo/REPORT.md'] = '# hello'
>>> reports['demo/REPORT.md']
'# hello'
>>> list(reports)
['demo/REPORT.md']
```

The backend is one keyword argument (`store_factory`), so pointing the same
code at S3 is a one-line change and no caller notices:

```default
from s3dol import S3Store
mall = artifact_mall(
    store_factory=lambda kind, root, binary=False: S3Store(bucket, prefix=kind)
)
```

A factory is handed the **kind and the root separately**, never a joined
filesystem path — a backend that has no filesystem must not have to parse one
out, and on Windows a joined path would put backslashes in S3 keys.

The root is overridden by one environment variable, `MERGESET_DATA_DIR` — one
knob for the root, never one per kind.

### Module Attributes

| [`ARTIFACT_KINDS`](_autosummary/mergeset.storage.html.md#mergeset.storage.ARTIFACT_KINDS)   | The kinds of artifact mergeset produces.   |
|-------------------------------------------------------------------|--------------------------------------------|
| [`StoreFactory`](_autosummary/mergeset.storage.html.md#mergeset.storage.StoreFactory)     | `(kind, rootdir, *, binary) -> store`.     |

### Functions

| [`app_data_rootdir`](_autosummary/mergeset.storage.html.md#mergeset.storage.app_data_rootdir)(\*[, app_name, envvar])           | The artifact root for `app_name`, honouring `$MERGESET_DATA_DIR`.   |
|-----------------------------------------------------------------------------------------------------|---------------------------------------------------------------------|
| [`artifact_mall`](_autosummary/mergeset.storage.html.md#mergeset.storage.artifact_mall)(\*[, rootdir, store_factory, ...])   | All the artifact stores, keyed by kind — a *mall*, in `dol` terms.  |
| [`artifact_path`](_autosummary/mergeset.storage.html.md#mergeset.storage.artifact_path)(kind[, key, rootdir, app_name])      | Filesystem path for `kind`/`key` under the *local* artifact root.   |
| [`artifact_store`](_autosummary/mergeset.storage.html.md#mergeset.storage.artifact_store)(kind, \*[, rootdir, ...])           | A store for one kind of artifact — `str` values, or `bytes`.        |
| [`evaluation_lines`](_autosummary/mergeset.storage.html.md#mergeset.storage.evaluation_lines)(repo, \*[, store, rootdir, ...])  | The append-only lines object backing this repo's evaluation log.    |
| [`evaluation_log_path`](_autosummary/mergeset.storage.html.md#mergeset.storage.evaluation_log_path)(repo, \*[, rootdir, app_name]) | Default evaluation-log path for `repo` — in the artifact store.     |
| [`run_key`](_autosummary/mergeset.storage.html.md#mergeset.storage.run_key)(repo, \*[, at])                            | A key naming one run of one repository: `<repo-slug>/<timestamp>`.  |
| [`slash_separated_keys`](_autosummary/mergeset.storage.html.md#mergeset.storage.slash_separated_keys)(store, \*[, sep])             | Make `/` the key separator whatever the platform's is.              |
| [`slugify`](_autosummary/mergeset.storage.html.md#mergeset.storage.slugify)(text, \*[, maxlen])                        | A filesystem-safe key naming a run after its repository.            |

### mergeset.storage.ARTIFACT_KINDS *: [Tuple](https://docs.python.org/3/library/typing.html#typing.Tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]* *= ('reports', 'evaluations', 'logs', 'fixtures')*

The kinds of artifact mergeset produces. One sub-store each; never write to
the root itself, so a fifth kind costs no migration.

### mergeset.storage.StoreFactory

`(kind, rootdir, *, binary) -> store`.
Kind and root are passed separately on purpose — see the module docstring.
`binary` says whether the values are `bytes` (a PDF) or `str` (a report,
a log, a JSONL line). A backend has to know which; it is not a detail the
caller can paper over.

* **Type:**
  What a `store_factory` must be

alias of `Callable`[[…], [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)]

### mergeset.storage.app_data_rootdir(`*`, app_name='mergeset', envvar='MERGESET_DATA_DIR')

The artifact root for `app_name`, honouring `$MERGESET_DATA_DIR`.

It is a *root*, not a leaf: artifacts always go in a per-kind subfolder of
it (see [`artifact_store()`](_autosummary/mergeset.storage.html.md#mergeset.storage.artifact_store)), so a new kind never needs a migration.

```pycon
>>> import os, tempfile
>>> d = tempfile.mkdtemp()
>>> os.environ['MERGESET_DATA_DIR'] = d
>>> app_data_rootdir() == d
True
>>> del os.environ['MERGESET_DATA_DIR']
>>> app_data_rootdir().endswith('mergeset')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.storage.artifact_mall(`*`, rootdir=None, store_factory=None, kinds=('reports', 'evaluations', 'logs', 'fixtures'), app_name='mergeset', binary=False)

All the artifact stores, keyed by kind — a *mall*, in `dol` terms.

Stores are built lazily, so asking for the mall never creates a directory
for a kind you do not use.

```pycon
>>> import tempfile
>>> mall = artifact_mall(rootdir=tempfile.mkdtemp())
>>> mall['evaluations']['a.jsonl'] = '{}\n'
>>> list(mall['evaluations'])
['a.jsonl']
```

* **Return type:**
  [`Mapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)]

### mergeset.storage.artifact_path(kind, key='', `*`, rootdir=None, app_name='mergeset')

Filesystem path for `kind`/`key` under the *local* artifact root.

The escape hatch for the things that genuinely need a path rather than a
store — the append-only evaluation log, and a subprocess told where to write
its own output. Everything else should go through [`artifact_store()`](_autosummary/mergeset.storage.html.md#mergeset.storage.artifact_store),
because a path is exactly the coupling the store exists to remove.

```pycon
>>> import tempfile
>>> root = tempfile.mkdtemp()
>>> artifact_path('evaluations', 'x.jsonl', rootdir=root) == \
...     __import__('os').path.join(root, 'evaluations', 'x.jsonl')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.storage.artifact_store(kind, `*`, rootdir=None, store_factory=None, app_name='mergeset', binary=False)

A store for one kind of artifact — `str` values, or `bytes`.

* **Parameters:**
  * **kind** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – One of [`ARTIFACT_KINDS`](_autosummary/mergeset.storage.html.md#mergeset.storage.ARTIFACT_KINDS) (any name works; the tuple is the
    set mergeset itself uses).
  * **rootdir** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Artifact root. Defaults to [`app_data_rootdir()`](_autosummary/mergeset.storage.html.md#mergeset.storage.app_data_rootdir).
  * **store_factory** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)]]) – The backend seam —
    `(kind, rootdir, *, binary) -> MutableMapping`, defaulting to
    `dol` files under `<rootdir>/<kind>/`. Swap it for S3, a
    database, or a dict without touching a single caller.
  * **binary** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Values are `bytes` rather than `str`. A run’s PDF and its
    Markdown share one directory and differ only in this flag.
* **Return type:**
  [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)

```pycon
>>> import tempfile
>>> store = artifact_store('logs', rootdir=tempfile.mkdtemp())
>>> store['run-1.log'] = 'all green'
>>> store['run-1.log']
'all green'
```

### mergeset.storage.evaluation_lines(repo, `*`, store=None, rootdir=None, app_name='mergeset')

The append-only lines object backing this repo’s evaluation log.

With no `store`, the local filesystem backend is used directly, because
`open(path, 'a')` is a *true* append and re-writing a growing log on every
evaluation is not. With a `store` (S3, a database, a dict), the log goes
through it like every other artifact — the source of truth is not allowed to
be the one thing that cannot leave the filesystem.

```pycon
>>> import tempfile
>>> lines = evaluation_lines('/x/proj/widget', rootdir=tempfile.mkdtemp())
>>> lines.append({'a': 1}); [d['a'] for d in lines]
[1]
```

```pycon
>>> backing = {}
>>> lines = evaluation_lines('/x/proj/widget', store=backing)
>>> lines.append({'a': 1}); list(backing)[0].endswith('.jsonl')
True
```

### mergeset.storage.evaluation_log_path(repo, `*`, rootdir=None, app_name='mergeset')

Default evaluation-log path for `repo` — in the artifact store.

Deliberately **not** `<repo>/.mergeset/evaluations.jsonl`: that writes a
file capturing one repository’s internals into that same repository, which
is how derived data ends up committed.

`repo` is resolved to an absolute path first, so `'.'` names the current
directory rather than collapsing every project into one `repo.jsonl`.

```pycon
>>> import tempfile, os
>>> p = evaluation_log_path('/x/proj/widget', rootdir=tempfile.mkdtemp())
>>> os.path.basename(p).startswith('proj-widget-')
True
>>> os.path.basename(p).endswith('.jsonl')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.storage.run_key(repo, `*`, at=None)

A key naming one run of one repository: `<repo-slug>/<timestamp>`.

Reports are keyed by run, not by repository, so a second analysis of the
same repo does not overwrite the first. The 18-PR re-run of an earlier
analysis is exactly the case that made this necessary: the interesting thing
about it is the *diff* against the previous run, and there is no diff if the
previous run was clobbered.

```pycon
>>> key = run_key('/x/proj/widget', at='2026-09-09T14-00-00Z')
>>> key.endswith('/2026-09-09T14-00-00Z')
True
>>> key.startswith('proj-widget-')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.storage.slash_separated_keys(store, `*`, sep='/')

Make `/` the key separator whatever the platform’s is.

Keys are a store’s public namespace, so they must not change shape with the
operating system: a report written under `'run-a/REPORT.md'` has to read
back under that key on Windows too, and an S3 backend uses `/` regardless.
Without this the same key is two different keys on two machines — the
filesystem leaking through the abstraction the store exists to provide.

A no-op where the separator is already `/`.

```pycon
>>> store = slash_separated_keys({}, sep='/')
>>> store['a/b'] = 1; dict(store)
{'a/b': 1}
```

On a backslash platform the *backing* store sees native separators while
callers keep using `/`:

```pycon
>>> backing = {}
>>> store = slash_separated_keys(backing, sep='\\')
>>> store['a/b'] = 1
>>> list(backing)
['a\\b']
>>> list(store), store['a/b']
(['a/b'], 1)
```

* **Return type:**
  [`MutableMapping`](https://docs.python.org/3/library/collections.abc.html#collections.abc.MutableMapping)

### mergeset.storage.slugify(text, `*`, maxlen=48)

A filesystem-safe key naming a run after its repository.

Two path components, not one, so `js/widget` and `py/widget` do
not collide. Two components are still not unique — `/a/b/proj` and
`/c/b/proj` both read as `b-proj` — and two repos sharing one evaluation
log would mix their change ids into one monotone closure, which is a wrong
answer rather than an untidy one. So a short digest of the *full* input is
appended whenever the readable part is not the whole story.

The digest also survives truncation: a long parent directory used to eat the
only component that distinguished anything.

```pycon
>>> slugify('/Users/me/proj/i/mergeset')
'i-mergeset-ed5b44'
>>> slugify('git@github.com:i2mint/mergeset.git')
'i2mint-mergeset-b35f45'
>>> slugify('.')
'repo-cdb4ee'
```

Different repositories that read alike still get different keys:

```pycon
>>> slugify('/a/b/proj') != slugify('/c/b/proj')
True
```

And a long parent no longer swallows the name:

```pycon
>>> slugify('/x/' + 'a' * 80 + '/repo').startswith('a')
True
>>> 'repo' in slugify('/x/' + 'a' * 80 + '/repo')
True
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)


# _autosummary/mergeset.tiers.html.md

# mergeset.tiers

Tiered validation: a cheap oracle screens, an expensive one confirms.

`mergeset` searches a **monotone** predicate — if a set fails, every superset
fails — which is what makes the search tractable at all. This module uses the
second half of that structure, which the package has so far left on the table:

> **The tiers are monotone in each other.** A set that fails a cheap tier
> fails overall, whatever the expensive tier would have said. So a cheap tier
> is a *sound filter*, and an expensive tier only ever needs to run on
> cheap-tier survivors.

That has a consequence worth stating as a lemma, because it is what makes an
unaffordable tier affordable:

> **Every maximal good set of the full oracle is contained in some maximal
> good set of the screen.** (If `S` passes everything then it passes the
> screen, so it sits inside some maximal screen-passing set.)

The maximal screen-passing sets are the **frontier**, and there are usually a
handful of them — four, on a real run of eighteen changes. Everything else the
search touches is *interior*: hitting-set probes and conflict shrinking, dozens
of evaluations, none of which can be the answer. So the question stops being
“which of 2\*\*18 subsets do I dare run browser tests on” and becomes “how few runs
confirm these four”.

The claim is **not** that the expensive tier never touches the interior — that
would be false, and measuring it says so. A conflict visible *only* to the deep
tier has to be shrunk at deep prices, and QuickXplain’s `O(k log(n/k))` queries
for a conflict of size `k` are interior by construction. What holds is the
useful half: a set the screen refutes is never paid for at depth, so the interior
the *screen* explores is free, and deep spending is bounded by the frontier plus
the shrinking that genuine deep-only conflicts force. On eight branches with one
deep-only conflict that is 7 deep runs against 10 screen runs; with no deep-only
conflict it is the frontier and nothing else.

Mechanically that is one composed evaluator with two properties:

- **it short-circuits** — a cheap-tier failure answers the query without paying
  for the deep tier;
- **each tier keeps its own log.** A cheap-tier PASS is not evidence about the
  deep tier, so the two verdicts must not share a cache entry. This is D25 one
  level up: *verified* has to mean **verified at the tier you are claiming**,
  and a set confirmed only to the unit tier says so.

Two stages, and what each costs:

1. **Screen** — the ordinary search ([`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze)), with the cheap
   tier as its validator. Pays the whole interior at cheap-tier prices and
   returns the frontier plus every conflict it found.
2. **Confirm** — the same search again, one tier deeper, *seeded with those
   conflicts* so it starts almost finished. Its candidates are frontier sets;
   its interior is answered from the screen’s log for free.

If a deep tier is unavailable (no container daemon today) or unaffordable,
stage 2 is skipped rather than degraded, and the answer is labelled with the
depth it actually reached. **A tier that did not run is not a tier that
passed.**

### Module Attributes

| [`MUST_INCLUDE_PHASE`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.MUST_INCLUDE_PHASE)   | The name an abort during `--must-include` is reported under (`Analysis.aborted_phase`): a phase after the tiers, not a tier.   |
|-----------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------|

### Functions

| [`analyze_tiered`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.analyze_tiered)(repo, changes, \*, tiers[, ...])   | Screen with the cheap tier, confirm the frontier with the expensive ones.    |
|----------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------|
| [`anytime_answer`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.anytime_answer)(change_ids, conflicts, \*, ...)    | The best validated set so far, plus a sound bound on what is being missed.   |
| [`best_set_including`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.best_set_including)(change_ids, evaluate, \*, ...) | The heaviest validated set that **contains** every change in `must_include`. |
| [`chained_evaluate`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.chained_evaluate)(evaluators)                      | Compose per-tier evaluators into one, short-circuiting on the first failure. |
| [`tier_key`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.tier_key)(tier)                                    | The key-safe form of a tier name.                                            |
| [`tier_lines`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.tier_lines)(repo, tier, \*[, store])               | The append-only lines object backing one tier's evaluation log.              |

### Classes

| [`AnytimeAnswer`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.AnytimeAnswer)(best, best_weight, best_tier, ...)   | The best answer so far, and how much better an answer could still be.   |
|-----------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------|
| [`Tier`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.Tier)(name, validate[, cost, available])            | One rung of validation, from cheapest to dearest.                       |
| [`TieredAnalysis`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.TieredAnalysis)(tiers, analysis, logs, cost_model)  | Result of a tiered run.                                                 |

### *class* mergeset.tiers.AnytimeAnswer(best, best_weight, best_tier, full_depth, bound, bound_set, gap, optimal, pending=(), spent=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The best answer so far, and how much better an answer could still be.

`bound` is a genuine upper bound, not a hope. Every conflict — found at
any tier, by any pre-oracle — refutes a real set, so the heaviest set that
no known conflict forbids is the heaviest set that *could* still pass. Its
weight is therefore an upper bound on the optimum, and `gap` is what is
still unknown.

`gap <= 0` together with full tier depth is a **certificate**: the
heaviest set nothing refutes has itself been validated, so nothing better
exists. That is a stopping rule rather than a budget running out.

#### best

Heaviest set validated so far, at `best_tier`.

* **Type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

#### best_weight

Its weight (the sum of its changes’ weights).

* **Type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### best_tier

Deepest tier that actually ran on `best`; `None` when
nothing has been validated yet.

* **Type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### full_depth

True iff every tier ran on `best`. When False, `best` is
a partial claim however good `gap` looks.

* **Type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### bound, bound_set

The upper bound and the set that realizes it.

#### gap

`bound - best_weight` — what might still be being missed.

* **Type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### optimal

`gap <= 0 and full_depth`; nothing better exists.

* **Type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

#### pending

`(set, estimated seconds to confirm)` for candidates not yet
taken to full depth. The answer to “what would closing the gap
cost”.

* **Type:**
  [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]

#### spent

Seconds spent, per tier.

* **Type:**
  [`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`float`](https://docs.python.org/3/builtins/functions.html#float)]

#### summary()

One line a progress display or a report can print.

```pycon
>>> AnytimeAnswer(frozenset({'a'}), 1.0, 'unit', False, 2.0,
...               frozenset({'a', 'b'}), 1.0, False).summary()
'best 1 change (weight 1.0, confirmed to tier `unit`); bound 2.0; gap 1.0'
>>> AnytimeAnswer(frozenset({'a', 'b'}), 2.0, 'e2e', True, 2.0,
...               frozenset({'a', 'b'}), 0.0, True).summary()
'best 2 changes (weight 2.0, all tiers); provably maximal'
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.tiers.MUST_INCLUDE_PHASE *= '--must-include'*

The name an abort during `--must-include` is reported under
(`Analysis.aborted_phase`): a phase after the tiers, not a tier.

### *class* mergeset.tiers.Tier(name, validate, cost=None, available=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One rung of validation, from cheapest to dearest.

* **Parameters:**
  * **name** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – What this tier is (`unit`, `integration`, `e2e`). It names
    the tier’s own evaluation log and appears in every claim the report
    makes, because “passed the unit tier” and “passed everything” are
    different facts.
  * **validate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]) – `worktree -> ValidationOutcome` — the same contract as every
    validator in [`mergeset.validation`](_autosummary/mergeset.validation.html.md#module-mergeset.validation), so
    [`staged_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.staged_validation) and friends drop
    straight in. A tier is *one* validator; the stages *within* it are
    that validator’s own business.
  * **cost** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Declared seconds per run, used until the tier has been timed.
    Worth setting for a tier nobody has run yet: it is what stops a
    cost-ordered scheduler treating an unmeasured tier as cheap.
  * **available** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[], [`bool`](https://docs.python.org/3/builtins/functions.html#bool)]]) – `() -> bool` — is the infrastructure this tier needs up?
    The honest reason a tier gets skipped is usually not budget but
    absence: no daemon, no display, no credentials. `None` means
    always available, which is the truth for a unit-test tier.

```pycon
>>> from mergeset.validation import merge_only_validation
>>> tier = Tier('merge', merge_only_validation(), cost=0.5)
>>> tier.name, tier.is_available()
('merge', True)
>>> Tier('e2e', merge_only_validation(), available=lambda: False).is_available()
False
```

#### is_available()

Whether this tier can run right now.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### *class* mergeset.tiers.TieredAnalysis(tiers, analysis, logs, cost_model, depth_reached=None, skipped=dict(), spent=dict(), runs=dict(), answer=None, must_include=frozenset({}), best_including=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Result of a tiered run.

`analysis` is an ordinary [`Analysis`](_autosummary/mergeset.analysis.html.md#mergeset.analysis.Analysis) whose
`maximal_sets`, `unverified_sets` and `notes` have been updated to the
depth validation actually reached — so every existing report renders it
unchanged and says the right thing about tiers.

#### best_including *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]* *= None*

Heaviest validated set containing every change in `must_include`.
`None` when they cannot all be kept together. A second, differently
constrained answer – never a replacement for the first.

#### cost_lines()

One line per tier: what its log records, and how the tier is priced.

Runs and seconds are read from the tier’s log, so they include earlier
invocations against the same commits, and the line says so. The price
says where it came from – `measured` from the log, `declared` by
the caller, or neither, in which case the model’s default is shown –
because an estimate with no provenance reads as a fact.

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### credited_tier(subset, `*`, entered=None)

[`verified_tier()`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.TieredAnalysis.verified_tier), crediting a tier deeper than `entered` (one this
run did not enter, so its rows come from an earlier run) only when its exact
PASS records the commits and a known validator, and the tier was not skipped
for failing on the base alone (#36). A row that pins less (a Python callable’s
`unknown` validator, a row adopted by `trust_unpinned`) is no evidence that
a run here would pass.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

#### depth_reached *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= None*

How deep validation actually got, as a tier name.

#### *property* maximal_sets *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

maximal sets at the depth reached.

* **Type:**
  The answer

#### must_include *: [frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)* *= frozenset({})*

Changes the caller required in the answer, if any.

#### runs *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [int](https://docs.python.org/3/builtins/functions.html#int)]*

Evaluations actually performed, per tier.

#### skipped *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]*

`tier -> why it did not run`. Empty is the normal case.

#### spent *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]*

Seconds spent per tier, measured from that tier’s log.

#### verified_tier(subset)

The deepest tier that recorded an exact PASS for `subset`.

Inference across the monotone closure deliberately does not count. A
passing *superset* is what makes a subset good by inference, and if such
a superset existed it would be the answer instead — so for the purpose
of “was this claim actually run”, only an exact recorded PASS counts.
D25’s rule, applied per tier.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.tiers.analyze_tiered(repo, changes, `*`, tiers, cost_model=None, confirm_budget_seconds=None, confirm_max_runs=None, confirm_max_sets=None, must_include=(), on_event=None, \*\*analyze_kwargs)

Screen with the cheap tier, confirm the frontier with the expensive ones.

* **Parameters:**
  * **repo** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – As [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze).
  * **changes** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Change`](_autosummary/mergeset.base.html.md#mergeset.base.Change)]) – As [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze).
  * **tiers** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Tier`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.Tier)]) – Ordered cheapest-first. The first is the **screen** and pays for
    the whole search interior; each later one confirms what its
    predecessor left standing. One tier reproduces today’s behaviour
    exactly.
  * **cost_model** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`CostModel`](_autosummary/mergeset.cost.html.md#mergeset.cost.CostModel)]) – The price list — a seam. Default:
    [`MeasuredCost`](_autosummary/mergeset.cost.html.md#mergeset.cost.MeasuredCost) seeded from each tier’s
    declared `cost`, then fitted to the durations the tier’s own
    evaluation log records. Measurements from one run price the next.
  * **confirm_budget_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Wall-clock a deep tier may spend. Admission uses
    the model’s *pessimistic* estimate, because overrunning a budget is
    worse than deferring one evaluation.
  * **confirm_max_runs** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Cap on evaluations per deep tier, narrowed ones
    (`narrow_to_failing`) included. Checked between candidates, so
    shrinking a failure can pass it by some runs. Takes
    precedence over the budget when both are given.
  * **confirm_max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Stop a deep tier after this many confirmed maximal
    sets. `1` is “just tell me the single best plan, cheaply”.
  * **must_include** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Changes that must be in the answer. Answers a *different*
    question alongside the main one — “the best plan that keeps this” —
    and the two can be far apart when the required change conflicts with
    members of the unconstrained best plan. Reported as
    `TieredAnalysis.best_including`; see [`best_set_including()`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.best_set_including).
  * **on_event** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – `(event, payload)`. Adds `tier`, `tier_skipped` and
    `anytime` on top of the events [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze) emits, so
    a caller can display the best-so-far after every deep run.
  * **\*\*analyze_kwargs** – Everything else goes to [`mergeset.analyze()`](_autosummary/mergeset.html.md#mergeset.analyze)
    unchanged (`base`, `decompose`, `max_evaluations`, …). Not
    `validate` and not `log`: the tiers own both.
* **Return type:**
  [`TieredAnalysis`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.TieredAnalysis)
* **Returns:**
  A [`TieredAnalysis`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.TieredAnalysis).

### mergeset.tiers.anytime_answer(change_ids, conflicts, `*`, weight, verified, tiers, cost_model=None, remaining_tiers=(), depends_on=None, spent=None, pending_limit=5, bound_search_limit=64)

The best validated set so far, plus a sound bound on what is being missed.

* **Parameters:**
  * **change_ids** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The universe.
  * **conflicts** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Every refuted set, from any tier or pre-oracle.
  * **weight** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]) – `change id -> weight`; a set’s weight is the sum of its own.
  * **verified** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – `(set, deepest tier that ran on it)` pairs.
  * **tiers** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Tier`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.Tier)]) – The tier chain, which is what “full depth” means.
  * **cost_model** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`CostModel`](_autosummary/mergeset.cost.html.md#mergeset.cost.CostModel)]) – Used to price `pending`.
  * **remaining_tiers** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Used to price `pending`.
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – `child -> parent` for stacked changes. Without it the
    bound names sets that could never land — a child without its parent
    — so `optimal` never becomes true however much is validated, and
    `pending` prices candidates nobody can run.
  * **bound_search_limit** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many minimal hitting sets to consider when
    tightening the bound under stack closure. Closure can only shrink a
    complement, so it breaks the weight ordering the enumeration relies
    on; past this many, the loose-but-sound unclosed bound is used.
  * **spent** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – Seconds per tier, carried through for reporting.
  * **pending_limit** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – How many unconfirmed candidates to price.
* **Return type:**
  [`AnytimeAnswer`](_autosummary/mergeset.tiers.html.md#mergeset.tiers.AnytimeAnswer)

```pycon
>>> tiers = [Tier('unit', lambda w: None), Tier('e2e', lambda w: None)]
>>> answer = anytime_answer(
...     ['a', 'b', 'c'], [frozenset({'a', 'b'})], weight=lambda c: 1.0,
...     verified=[(frozenset({'a', 'c'}), 'e2e')], tiers=tiers)
>>> answer.best_weight, answer.bound, answer.optimal
(2.0, 2.0, True)
```

Same conflicts, but the deep tier never ran. The bound is unchanged and the
answer is explicitly *not* optimal, because a tier that did not run is not a
tier that passed:

```pycon
>>> partial = anytime_answer(
...     ['a', 'b', 'c'], [frozenset({'a', 'b'})], weight=lambda c: 1.0,
...     verified=[(frozenset({'a', 'c'}), 'unit')], tiers=tiers)
>>> partial.optimal, partial.full_depth, partial.best_tier
(False, False, 'unit')
```

### mergeset.tiers.best_set_including(change_ids, evaluate, \*, must_include, conflicts=(), weight=None, depends_on=None, max_evaluations=None, shrink=<function quickxplain>, confirm=None)

The heaviest validated set that **contains** every change in `must_include`.

This is a different question from “the heaviest validated set”, and on real
data the two answers can be far apart. A change that must land — because it
is the one the expensive tier exists for, or because someone has decided it
ships — may conflict with several members of the unconstrained best plan; the
best plan that keeps it is then not a superset of that plan, not a subset,
and not reachable by adding anything to it. It is the complement of a minimal
hitting set that *avoids* the required changes, which is what this
enumerates.

* **Parameters:**
  * **change_ids** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The universe.
  * **evaluate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]) – The (chained, log-cached) oracle.
  * **must_include** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Changes the answer must contain. With stacked changes the
    set is closed downward first, since keeping a change means keeping
    what it is built on.
  * **conflicts** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflicts already known — the point of the exercise is to
    reuse everything the unconstrained search learned.
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `id -> weight`; candidates are proposed heaviest-first.
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – `child -> parent` for stacked changes.
  * **max_evaluations** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budget, in real (uncached) evaluations.
  * **shrink** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflict-minimization strategy.
  * **confirm** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](_autosummary/mergeset.base.html.md#mergeset.base.Evaluation)]]) – An oracle that really runs a set (never answered from the log). Each
    minimal conflict found is run once with it before it is recorded, as
    [`mergeset.solve.find_maximal_good_sets()`](_autosummary/mergeset.solve.html.md#mergeset.solve.find_maximal_good_sets) does (#92, #93); stops once
    `max_evaluations` is spent. `None` records a conflict on its first
    failure.
* **Return type:**
  [`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[[`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`int`](https://docs.python.org/3/builtins/functions.html#int)]
* **Returns:**
  `(best set or None, the conflicts now known, evaluations spent)`.
  `None` means the required changes cannot all be kept: every way of
  resolving the known conflicts drops one of them.
* **Raises:**
  [**EvaluationAborted**](_autosummary/mergeset.html.md#mergeset.EvaluationAborted) – an evaluation could not be performed (`ERROR`).
      That is not an answer; the exception carries the conflicts known
      so far.

```pycon
>>> from mergeset.base import Evaluation, Verdict
>>> def oracle(subset):                      # 'h' conflicts with 'a' and 'b'
...     bad = {'h', 'a'} <= subset or {'h', 'b'} <= subset
...     return Evaluation(subset, Verdict.FAIL if bad else Verdict.PASS)
>>> best, _, _ = best_set_including('abch', oracle, must_include=['h'])
>>> set_key(best)
('c', 'h')
```

Unconstrained, the answer would have been the three changes that exclude
`h` — bigger, and not an answer to the question that was asked.

### mergeset.tiers.chained_evaluate(evaluators)

Compose per-tier evaluators into one, short-circuiting on the first failure.

This is the lever. A set the cheap tier refutes never reaches the expensive
one, so the search’s interior — every hitting-set probe, every QuickXplain
step — is paid at cheap-tier prices, and the expensive tier is spent only on
sets that survived.

```pycon
>>> def cheap(s):
...     return Evaluation(s, Verdict.FAIL if 'bad' in s else Verdict.PASS)
>>> deep_calls = []
>>> def deep(s):
...     deep_calls.append(set_key(s))
...     return Evaluation(s, Verdict.PASS)
>>> evaluate = chained_evaluate([cheap, deep])
>>> evaluate(frozenset({'bad', 'x'})).verdict.value
'fail'
>>> deep_calls
[]
>>> evaluate(frozenset({'x'})).verdict.value
'pass'
>>> deep_calls
[('x',)]
```

### mergeset.tiers.tier_key(tier)

The key-safe form of a tier name.

The repository half of a log key has always been slugified; the tier half
was interpolated raw, and that is not merely untidy. `e2e` and `E2E` are
two tier names and one file on macOS and Windows — a cheap-tier PASS
answering an expensive-tier question, on the default filesystem of two of
three platforms. `a/b` and `x/../y` reach outside the store entirely.

Case is folded rather than preserved because the collision is the point: two
names differing only in case must be *rejected* as duplicates, never
silently merged into one log. A name that had to be changed at all carries a
short digest of the original, so two different unsafe names cannot be
flattened onto one key either.

`mergeset.storage.slugify` is not reused here: it always appends a digest,
which is right for a long filesystem path and wrong for a name a person
typed and will read back in a report.

```pycon
>>> tier_key('e2e'), tier_key('E2E')
('e2e', 'e2e')
>>> tier_key('a/b') == tier_key('x/../y')
False
>>> '/' in tier_key('a/b')
False
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.tiers.tier_lines(repo, tier, `*`, store=None)

The append-only lines object backing one tier’s evaluation log.

One log per tier, in the same artifact store as everything else, keyed by
repository *and* tier. Sharing one log between tiers would make a cheap
PASS answer an expensive question, which is the one thing this module
exists to prevent — so both halves of the key are slugified.

```pycon
>>> backing = {}
>>> lines = tier_lines('/x/proj/widget', 'e2e', store=backing)
>>> lines.append({'a': 1}); list(backing)[0].endswith('.e2e.jsonl')
True
```


# _autosummary/mergeset.together.html.md

# mergeset.together

Several checks at the same time, each in a working copy of its own.

A search waits for one check before it chooses the next. When the machine can run more
than one, the sets a search may need next are known (`culpa.ahead`), and
[`run_together()`](_autosummary/mergeset.together.html.md#mergeset.together.run_together) runs them side by side. The checks run in threads, since each one is
a program that this process only waits for.

An interrupt reaches the main thread only, so it is passed on: every check still running
is ended, with the programs it started, before the interrupt goes up
([`mergeset.validation.ended_by()`](_autosummary/mergeset.validation.html.md#mergeset.validation.ended_by)).

```pycon
>>> dict(run_together(str.upper, ["a", "b", "c"], at_once=2)) == {"a": "A", "b": "B", "c": "C"}
True
```

### Functions

| [`run_together`](_autosummary/mergeset.together.html.md#mergeset.together.run_together)(run, asked, \*, at_once)   | `(question, run(question))` for each of `asked`, as they finish.   |
|------------------------------------------------------------------------------------------|--------------------------------------------------------------------|

### mergeset.together.run_together(run, asked, `*`, at_once)

`(question, run(question))` for each of `asked`, as they finish.

At most `at_once` run at the same time. When one raises, or the caller is
interrupted or stops reading, those not started never start, those running are ended,
and the generator returns only when they have: nothing is left behind. One more
interrupt while they are given time to end kills them. A `run` that starts its
programs other than through [`mergeset.validation.run_tree()`](_autosummary/mergeset.validation.html.md#mergeset.validation.run_tree) cannot be ended, and
is waited for.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Tuple`](https://docs.python.org/3/library/typing.html#typing.Tuple)[`Asked`, `Answer`]]


# _autosummary/mergeset.validation.html.md

# mergeset.validation

Validation functions: does this merged tree actually work?

A validator is any callable `(worktree_path) -> ValidationOutcome`. Four are
shipped — a pytest runner (the default), an arbitrary shell command, a local CI
run via `act`, and “merge-only” — and a user-supplied Python callable is a
first-class fifth option, because the interesting projects always have one more
step than a test command.

Every validator returns a *structured* result, not a bit: which tests failed,
which files they live in, how long it took. The solver uses that to aim its
conflict shrinking at the changes actually implicated, rather than halving
blindly.

A validator may also say *what* it runs: a `validator_fingerprint` attribute,
a short digest of its command, stages, timeout and environment. Every shipped
validator carries one, and the evaluation log stamps it on each row, so a row
recorded by `pytest -x` never answers a question asked of `pytest -m e2e`
(i2mint/mergeset#32). A user callable has none unless it sets one, since only its
author knows what changes its verdicts:
`my_validator.validator_fingerprint = 'smoke-v2'`. Its rows are stamped
`UNKNOWN_FINGERPRINT`, which matches only other such rows. A wrapper made
with `functools.wraps` copies the wrapped validator’s fingerprint along with
its `__dict__`; a wrapper that changes what is checked must set its own.

A validator may also know how to **narrow** itself (i2mint/mergeset#72): a
`narrow` attribute, `outcome -> validator or None`, returning the cheapest
check that reproduces one failure – only the failing tests, only the stages up
to the one that failed. [`narrowed_validation()`](_autosummary/mergeset.validation.html.md#mergeset.validation.narrowed_validation) asks for it. The narrowed
check carries its own fingerprint, so its verdicts are never mistaken for the
full validator’s: a narrowed PASS says only that *this* failure is absent.

A fingerprint covers the command’s *text*. When the command runs a script that
lives outside the analysed repository (`python ~/checks/smoke.py`), the
script’s contents are not in it: files inside the repository are pinned by the
commits, files outside it are not. Name such files with `inputs=` and their
contents join the fingerprint, so editing the script retires the verdicts it
gave (i2mint/mergeset#39).

### Module Attributes

| [`DEFAULT_PYTEST_ARGS`](_autosummary/mergeset.validation.html.md#mergeset.validation.DEFAULT_PYTEST_ARGS)   | the answer we need is a bit, and the first failure has it.                                                                                                                                                                                |
|------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`NARROW_ATTR`](_autosummary/mergeset.validation.html.md#mergeset.validation.NARROW_ATTR)           | The attribute a validator carries when it can narrow itself (#72).                                                                                                                                                                        |
| [`RERUN_ATTR`](_autosummary/mergeset.validation.html.md#mergeset.validation.RERUN_ATTR)            | The attribute a validator carries when it can run only some of its checks: `rerun(tests=..., files=..., stages=...) -> validator or None` (i2mint/mergeset#81).                                                                           |
| [`RUNS_WHAT_IT_NAMES`](_autosummary/mergeset.validation.html.md#mergeset.validation.RUNS_WHAT_IT_NAMES)    | Set on a check that fails when it cannot run a file it was given, so that its PASS needs no other sign that it ran them ([`mergeset.oracle_delta.focused()`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.focused)). |
| [`FINGERPRINT_ATTR`](_autosummary/mergeset.validation.html.md#mergeset.validation.FINGERPRINT_ATTR)      | The attribute a validator carries to say what it runs (i2mint/mergeset#32).                                                                                                                                                               |
| [`RACY_SECONDS`](_autosummary/mergeset.validation.html.md#mergeset.validation.RACY_SECONDS)          | How old a file's last change must be before its stat may vouch for its contents.                                                                                                                                                          |
| [`MAX_CACHED_DIGESTS`](_autosummary/mergeset.validation.html.md#mergeset.validation.MAX_CACHED_DIGESTS)    | How many file digests [`FILE_DIGESTS`](_autosummary/mergeset.validation.html.md#mergeset.validation.FILE_DIGESTS) holds before it starts over: about 110 MiB, room for a large virtual environment.                                                                     |
| [`FILE_DIGESTS`](_autosummary/mergeset.validation.html.md#mergeset.validation.FILE_DIGESTS)          | Content digests of input files, keyed by the file's path and stat (#42).                                                                                                                                                                  |
| [`KILL_GRACE_S`](_autosummary/mergeset.validation.html.md#mergeset.validation.KILL_GRACE_S)          | Seconds a timed-out command's process group gets between SIGTERM and SIGKILL, and again for its output pipes to close after the SIGKILL.                                                                                                  |

### Functions

| [`act_validation`](_autosummary/mergeset.validation.html.md#mergeset.validation.act_validation)(\*[, job, timeout, env, inputs])    | A validator that runs the repository's GitHub Actions locally with `act`.                                                                                                  |
|-----------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`callable_validation`](_autosummary/mergeset.validation.html.md#mergeset.validation.callable_validation)(func)                          | Adapt a plain user callable into a validator.                                                                                                                              |
| [`check_narrow_template`](_autosummary/mergeset.validation.html.md#mergeset.validation.check_narrow_template)(template)                    | `template` if it names only `{tests}` and `{files}`; else `ValueError`.                                                                                                    |
| [`check_validation_capability`](_autosummary/mergeset.validation.html.md#mergeset.validation.check_validation_capability)(path[, runner])        | Raise a *fixable* error if `runner` cannot work on `path`.                                                                                                                 |
| [`command_validation`](_autosummary/mergeset.validation.html.md#mergeset.validation.command_validation)(command, \*[, timeout, ...])    | A validator that runs an arbitrary shell command in the merged worktree.                                                                                                   |
| [`detect_runner`](_autosummary/mergeset.validation.html.md#mergeset.validation.detect_runner)(path)                                | Guess how this project is tested; `None` if nothing is recognizable.                                                                                                       |
| [`ended_by`](_autosummary/mergeset.validation.html.md#mergeset.validation.ended_by)(stop)                                     | Commands run in this block end, as by Ctrl-C, once `stop` is asked for.                                                                                                    |
| [`file_fingerprint`](_autosummary/mergeset.validation.html.md#mergeset.validation.file_fingerprint)(\*paths)                          | A fingerprint function over the contents of the given repo-relative files.                                                                                                 |
| [`fingerprint_of`](_autosummary/mergeset.validation.html.md#mergeset.validation.fingerprint_of)(validate)                           | What `validate` runs, as a short string -- or `None` when it cannot say.                                                                                                   |
| [`flake_tolerant`](_autosummary/mergeset.validation.html.md#mergeset.validation.flake_tolerant)(validate, \*[, retries])            | Re-run a failing validation `retries` times before believing it.                                                                                                           |
| [`inputs_digest`](_autosummary/mergeset.validation.html.md#mergeset.validation.inputs_digest)(paths, \*[, cache])                  | A digest of each path's current contents, keyed by its real path.                                                                                                          |
| [`js_validation`](_autosummary/mergeset.validation.html.md#mergeset.validation.js_validation)(\*[, install, build, test, ...])     | A staged validator shaped like a JavaScript project.                                                                                                                       |
| [`merge_only_validation`](_autosummary/mergeset.validation.html.md#mergeset.validation.merge_only_validation)()                            | A validator that accepts anything that merged cleanly.                                                                                                                     |
| [`narrowed_validation`](_autosummary/mergeset.validation.html.md#mergeset.validation.narrowed_validation)(validate, outcome)             | The cheapest check that reproduces the failure in `outcome`, or `None`.                                                                                                    |
| [`pytest_validation`](_autosummary/mergeset.validation.html.md#mergeset.validation.pytest_validation)(\*[, args, timeout, env, ...])   | A validator that runs the project's pytest suite, fail-fast by default.                                                                                                    |
| [`recorded_fingerprint`](_autosummary/mergeset.validation.html.md#mergeset.validation.recorded_fingerprint)(validate)                     | The fingerprint a log row records for `validate`: never `None`.                                                                                                            |
| [`rerun_validation`](_autosummary/mergeset.validation.html.md#mergeset.validation.rerun_validation)(validate, \*[, tests, ...])       | `validate` running only `tests`, `files` and whole `stages`; `None` if it cannot.                                                                                          |
| [`run_program`](_autosummary/mergeset.validation.html.md#mergeset.validation.run_program)(cmd, \*, cwd[, env])                   | [`run_tree()`](_autosummary/mergeset.validation.html.md#mergeset.validation.run_tree) for a program found by its name on every system: on Windows npm's are `.cmd` files, which only a shell starts. |
| [`run_tree`](_autosummary/mergeset.validation.html.md#mergeset.validation.run_tree)(cmd, \*, cwd, timeout[, env, shell, ...]) | Run `cmd` and return `(output, returncode, timed_out)`, stdout then stderr.                                                                                                |
| [`shell_quote`](_autosummary/mergeset.validation.html.md#mergeset.validation.shell_quote)(argument, \*[, windows])               | `argument` as one word of a shell command, for the shell stages run in.                                                                                                    |
| [`staged_validation`](_autosummary/mergeset.validation.html.md#mergeset.validation.staged_validation)(stages, \*[, env, inputs])       | Run an ordered list of [`ValidationStage`](_autosummary/mergeset.validation.html.md#mergeset.validation.ValidationStage) steps, reporting which one failed.                                                 |

### Classes

| [`Stop`](_autosummary/mergeset.validation.html.md#mergeset.validation.Stop)()                                | Says to the commands of other threads that they must end ([`ended_by()`](_autosummary/mergeset.validation.html.md#mergeset.validation.ended_by)).   |
|----------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------|
| [`ValidationStage`](_autosummary/mergeset.validation.html.md#mergeset.validation.ValidationStage)(name, command[, ...]) | One step of a staged validation.                                                                                          |

### mergeset.validation.DEFAULT_PYTEST_ARGS *= ('-x', '-q', '--tb=short', '-p', 'no:cacheprovider')*

the answer we need is a bit, and the first failure has it.

* **Type:**
  Fail-fast by default

### mergeset.validation.FILE_DIGESTS *: [Dict](https://docs.python.org/3/library/typing.html#typing.Dict)[[tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= {}*

Content digests of input files, keyed by the file’s path and stat (#42).
Reading an 8.5 GB tree takes about a minute; stat-ing it, seconds. A run
digests its inputs once per validator built and twice around every
evaluation, so all but the first read come from here.

### mergeset.validation.FINGERPRINT_ATTR *= 'validator_fingerprint'*

The attribute a validator carries to say what it runs (i2mint/mergeset#32).

### mergeset.validation.KILL_GRACE_S *= 10.0*

Seconds a timed-out command’s process group gets between SIGTERM and SIGKILL,
and again for its output pipes to close after the SIGKILL.

### mergeset.validation.MAX_CACHED_DIGESTS *= 250000*

How many file digests [`FILE_DIGESTS`](_autosummary/mergeset.validation.html.md#mergeset.validation.FILE_DIGESTS) holds before it starts over:
about 110 MiB, room for a large virtual environment.

### mergeset.validation.NARROW_ATTR *= 'narrow'*

The attribute a validator carries when it can narrow itself (#72). The shipped ones
build it from their `rerun` ([`RERUN_ATTR`](_autosummary/mergeset.validation.html.md#mergeset.validation.RERUN_ATTR)), the one thing each has to define.

### mergeset.validation.RACY_SECONDS *= 2.0*

How old a file’s last change must be before its stat may vouch for its
contents. An edit within one timestamp tick of a read leaves size and mtime
as they were (git’s “racy clean” problem); 2 s covers the coarsest common
filesystem timestamps (FAT). Younger files are always read.

### mergeset.validation.RERUN_ATTR *= 'rerun'*

The attribute a validator carries when it can run only some of its checks:
`rerun(tests=..., files=..., stages=...) -> validator or None` (i2mint/mergeset#81).
`tests` and `files` are sequences, or `{stage name: sequence}` (`""`: any
stage); `stages` names whole stages of a staged validator to run. The fail-first
probe (`analyze(fail_first=True)`) is built with it.

### mergeset.validation.RUNS_WHAT_IT_NAMES *= 'runs_what_it_names'*

Set on a check that fails when it cannot run a file it was given, so that its PASS
needs no other sign that it ran them ([`mergeset.oracle_delta.focused()`](_autosummary/mergeset.oracle_delta.html.md#mergeset.oracle_delta.focused)).

### *class* mergeset.validation.Stop

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Says to the commands of other threads that they must end ([`ended_by()`](_autosummary/mergeset.validation.html.md#mergeset.validation.ended_by)).

`asked`: end as by Ctrl-C, with the usual grace. `now`: the grace is over too.

### *class* mergeset.validation.ValidationStage(name, command, fingerprint=None, timeout=None, required=True, narrow=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One step of a staged validation.

* **Parameters:**
  * **name** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – What this step is (`setup`, `build`, `test`, `lint`…).
    It ends up in the log and in the report, which is the whole point:
    “failed to build” and “tests failed” are different facts and a
    single pass/fail bit throws away the one you need.
  * **command** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Shell command, run in the merged worktree.
  * **fingerprint** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – Optional `worktree -> str`. When given, the stage is
    skipped if it already ran in this worktree with the same value —
    this is how an expensive dependency install is amortized across
    evaluations instead of being paid every time (keyed on, say, the
    hash of the lockfile).
  * **timeout** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Seconds before the stage is declared failed.
  * **required** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – A failing required stage fails the whole validation and stops
    the sequence (the default). A non-required stage’s failure is
    recorded in `failing_tests` and the set still counts as good —
    for an advisory pass, such as a lint the project runs as a separate
    CI job rather than a gate.
  * **narrow** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – A command template that reruns only what failed in this
    stage, with `{tests}` and/or `{files}`, e.g.
    `'pnpm vitest run {files}'` (i2mint/mergeset#72). Without it a
    narrowed check still stops after this stage when it is the one that
    failed, but reruns it whole.

### mergeset.validation.act_validation(`*`, job=None, timeout=None, env=None, inputs=())

A validator that runs the repository’s GitHub Actions locally with `act`.

`inputs`: files outside the repository that change verdicts (an
`.actrc`, a secrets file); see [`inputs_digest()`](_autosummary/mergeset.validation.html.md#mergeset.validation.inputs_digest).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.validation.callable_validation(func)

Adapt a plain user callable into a validator.

The callable may return a `ValidationOutcome` (used as-is) or
anything truthy/falsy (interpreted as pass/fail).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.validation.check_narrow_template(template)

`template` if it names only `{tests}` and `{files}`; else `ValueError`.

Checked when the validator is made, not at the first failure mid-run.
Literal braces are written doubled, as in [`str.format()`](https://docs.python.org/3/builtins/stdtypes.html#str.format).

```pycon
>>> check_narrow_template('pnpm vitest run {files}')
'pnpm vitest run {files}'
>>> check_narrow_template('pytest {test}')
Traceback (most recent call last):
...
ValueError: A narrow template may name only {tests} and {files}; 'pytest {test}' names {test}. Write a literal brace as {{ or }}.
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.validation.check_validation_capability(path, runner='pytest')

Raise a *fixable* error if `runner` cannot work on `path`.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.validation.command_validation(command, `*`, timeout=None, env=None, inputs=(), narrow=None)

A validator that runs an arbitrary shell command in the merged worktree.

`inputs` names the files outside the repository the command runs, such as
the script in `python ~/checks/smoke.py`: their contents join the
validator’s fingerprint, so an edited script is not answered by the old
script’s verdicts (see [`inputs_digest()`](_autosummary/mergeset.validation.html.md#mergeset.validation.inputs_digest)).

`narrow`: a command template that reruns only what failed, with
`{tests}` and/or `{files}` (shell-quoted failing test ids and files),
e.g. `'pnpm vitest run {files}'`. It lets a culprit search narrow to the
failing tests (i2mint/mergeset#72); without it this validator cannot narrow.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.validation.detect_runner(path)

Guess how this project is tested; `None` if nothing is recognizable.

Ordering matters more than it looks. An earlier version checked for a
`tests/` directory in the same breath as `pyproject.toml`, and so
classified a TypeScript repository as pytest and ran pytest in it for a
dozen evaluations before anyone noticed. Manifests decide; a `tests/`
directory is not evidence of a language.

```pycon
>>> detect_runner('/definitely/not/a/project') is None
True
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.validation.ended_by(stop)

Commands run in this block end, as by Ctrl-C, once `stop` is asked for.

For [`run_tree()`](_autosummary/mergeset.validation.html.md#mergeset.validation.run_tree) in a thread: Python interrupts the main thread only. Within
another such block, either one ends them.

```pycon
>>> stop = Stop()
>>> stop.asked.set()
>>> try:
...     with ended_by(stop):
...         run_tree("sleep 60", cwd=".", timeout=None, shell=True)
... except KeyboardInterrupt:
...     print("ended")
ended
```

### mergeset.validation.file_fingerprint(\*paths)

A fingerprint function over the contents of the given repo-relative files.

The canonical use is a lockfile: install dependencies again only when
`pnpm-lock.yaml` actually changed between two candidate merges.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.validation.fingerprint_of(validate)

What `validate` runs, as a short string – or `None` when it cannot say.

Two validators with the same fingerprint give the same verdict on the same
tree, so an evaluation log may answer one with the other’s rows. `None`
means unknown: such a validator’s rows are recorded as
`UNKNOWN_FINGERPRINT` (see [`recorded_fingerprint()`](_autosummary/mergeset.validation.html.md#mergeset.validation.recorded_fingerprint)), and answer
only other validators that cannot say what they run either.

```pycon
>>> fingerprint_of(command_validation('make test')) == fingerprint_of(
...     command_validation('make test'))
True
>>> fingerprint_of(command_validation('make test')) == fingerprint_of(
...     command_validation('make check'))
False
>>> fingerprint_of(command_validation('make test')).startswith('command:')
True
>>> fingerprint_of(lambda worktree: True) is None
True
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.validation.flake_tolerant(validate, `*`, retries=1)

Re-run a failing validation `retries` times before believing it.

Monotonicity is a prior, not a law, and flaky tests are the usual way it
breaks. This is the whole-run paranoia option: it runs every genuine
failure `retries` extra times. The default defence in a search is cheaper
(`analyze(confirm_conflicts=True)` confirms each conflict once, and
records the ones that do not reproduce); the honest report is
`EvaluationLog.monotonicity_violations`.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.validation.inputs_digest(paths, `*`, cache=FILE_DIGESTS)

A digest of each path’s current contents, keyed by its real path.

These are the files a validator runs that its command text does not
capture: a script outside the analysed repository, a config it reads. A
directory is digested over every file under it (names and contents,
following symlinks, each directory once; `__pycache__`, `*.pyc` and
dot-directories such as `.git` are left out, since running the inputs
writes them), a missing path as `'missing'`
– so creating it later changes the digest too – and one that cannot be
read as `'unreadable'`. Relative paths are resolved against the current
directory, *not* the worktree: files inside the repository are already
pinned by the commits. `paths` is a collection of paths: a lone string is
refused, since it would be read one character at a time.

A file whose path, inode, size, mtime and ctime match an earlier read is
not read again: its digest comes from `cache` (default
[`FILE_DIGESTS`](_autosummary/mergeset.validation.html.md#mergeset.validation.FILE_DIGESTS)), but only once its last change (mtime, or ctime,
which no tool can set back outside Windows) is [`RACY_SECONDS`](_autosummary/mergeset.validation.html.md#mergeset.validation.RACY_SECONDS) older
than that read.
`cache=None` reads every file.

Trusting a stat is what `make` and `git` do, with their blind spots: a
second write through a shared `mmap` to an already-dirty page changes
no timestamp, and a network filesystem may serve cached attributes (NFS,
for up to a minute) or stamp times from a clock behind this one. For inputs
edited that way, or on Windows, where a file’s `ctime` is its creation, with a tool
that keeps both the size and the mtime, pass `cache=None`, or set
`mergeset.validation.FILE_DIGESTS = None` to turn the cache off for every
validator (ADR 0035).

```pycon
>>> import tempfile
>>> with tempfile.NamedTemporaryFile('w', suffix='.py', delete=False) as f:
...     _ = f.write('print(1)')
>>> before = inputs_digest([f.name])
>>> with open(f.name, 'w') as g:
...     _ = g.write('print(2)')
>>> inputs_digest([f.name]) == before
False
>>> os.remove(f.name)
>>> list(inputs_digest([f.name]).values())
['missing']
```

* **Return type:**
  [`Dict`](https://docs.python.org/3/library/typing.html#typing.Dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### mergeset.validation.js_validation(`*`, install='pnpm install --frozen-lockfile', build=None, test='pnpm run test', lint=None, lockfile='pnpm-lock.yaml', timeout=None, inputs=())

A staged validator shaped like a JavaScript project.

Install is fingerprinted on the lockfile so it runs only when dependencies
actually changed; the build, when given, is a required prerequisite of the
tests rather than part of them. `inputs`: files outside the repository
that any step runs (see [`inputs_digest()`](_autosummary/mergeset.validation.html.md#mergeset.validation.inputs_digest)).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.validation.merge_only_validation()

A validator that accepts anything that merged cleanly.

Useful as a first pass: it costs nothing and still finds every textual
conflict, which on real branch sets is most of them.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.validation.narrowed_validation(validate, outcome)

The cheapest check that reproduces the failure in `outcome`, or `None`.

`None` when the validator cannot narrow itself (it has no `narrow`
attribute), when there is no failure, or when nothing narrower than the
full check exists for it. A narrowed check is a *screen* for one failure:
its FAIL means the set is bad, its PASS only that this failure is absent,
which is why it has its own fingerprint and why a conflict found with it
is confirmed with the full validator before it is believed.

```pycon
>>> narrowed_validation(lambda worktree: None, ValidationOutcome(False)) is None
True
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]]

### mergeset.validation.pytest_validation(`*`, args=('-x', '-q', '--tb=short', '-p', 'no:cacheprovider'), timeout=None, env=None, select_paths=None, inputs=())

A validator that runs the project’s pytest suite, fail-fast by default.

* **Parameters:**
  * **args** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Passed to pytest. Fail-fast (`-x`) is the default because the
    oracle only needs to know *whether* the set is good.
  * **timeout** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Seconds before the run is declared failed.
  * **env** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]) – Extra environment variables.
  * **select_paths** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]) – `worktree -> test paths` — the seam for test-impact
    selection. Return only the tests the merged changes can affect and
    each evaluation gets dramatically cheaper. Default: run everything.
  * **inputs** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Files outside the repository whose contents change verdicts
    (a shared `conftest.py`, a plugin); see [`inputs_digest()`](_autosummary/mergeset.validation.html.md#mergeset.validation.inputs_digest).
* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.validation.recorded_fingerprint(validate)

The fingerprint a log row records for `validate`: never `None`.

```pycon
>>> recorded_fingerprint(lambda worktree: True)
'unknown'
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.validation.rerun_validation(validate, `*`, tests=(), files=(), stages=())

`validate` running only `tests`, `files` and whole `stages`; `None` if it cannot.

`None` when the validator has no `rerun`, when its `rerun` was inherited by
a wrapper that checks something else, or when nothing asked for is something it
can run alone. The result is a *screen*: its FAIL means the set fails those
checks, its PASS says nothing about the rest.

```pycon
>>> rerun_validation(lambda worktree: None, files=['a.test.ts']) is None
True
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]]

### mergeset.validation.run_program(cmd, `*`, cwd, env=None, \*\*options)

[`run_tree()`](_autosummary/mergeset.validation.html.md#mergeset.validation.run_tree) for a program found by its name on every system: on Windows npm’s
are `.cmd` files, which only a shell starts.

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`int`](https://docs.python.org/3/builtins/functions.html#int), [`bool`](https://docs.python.org/3/builtins/functions.html#bool)]

### mergeset.validation.run_tree(cmd, `*`, cwd, timeout, env=None, shell=False, grace=10.0, input=None, encoding=None)

Run `cmd` and return `(output, returncode, timed_out)`, stdout then stderr.

`input` is what the command reads on its standard input (nothing by default), and
`encoding` the one of all three streams (the machine’s own by default). It is given
as a file, so that a command that never reads it is still timed out (on Windows a pipe
is written before the time is counted).

The command runs in a process group of its own (a session on POSIX), and a
timeout ends **the whole group**: SIGTERM, `grace` seconds, then SIGKILL.
`subprocess.run(timeout=)` kills only the process it started: the shell of a
`sh -c 'npm ci && npm run gate'`, while its grandchildren (a test runner, a
preview server) ran on as orphans, loading the machine and holding the port the
next run’s `--strictPort` smoke needs (on Windows it then also waited on the
pipes they held). If a descendant left the group and still holds a
pipe after the SIGKILL, the call stops waiting after `grace` and returns the
output read so far: on POSIX it ends within `timeout + 2 * grace`. On Windows
`taskkill /T` ends the tree it can still find (not a grandchild whose parent
already exited).
A timed-out run’s `returncode` is -1. An interrupt (Ctrl-C) ends the group too: the
terminal sends it to this process’s group only.

```pycon
>>> run_tree("echo hi", cwd=".", timeout=30, shell=True)
('hi\n', 0, False)
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`int`](https://docs.python.org/3/builtins/functions.html#int), [`bool`](https://docs.python.org/3/builtins/functions.html#bool)]

### mergeset.validation.shell_quote(argument, `*`, windows=False)

`argument` as one word of a shell command, for the shell stages run in.

`cmd.exe` knows no single quotes. There the argument is quoted for the program that
will split its own command line, then each character special to `cmd` is escaped.
The double quotes that are left are for a program that is itself a `.cmd` file
(`npx`, `pnpm`), which hands its arguments to `cmd` a second time; an argument
with a double quote in it may still be cut there.

```pycon
>>> shell_quote('t.py::a b', windows=False)
"'t.py::a b'"
>>> print(shell_quote('t.py::a', windows=True), shell_quote('t.py::a b', windows=True))
t.py::a ^"t.py::a b^"
>>> print(shell_quote('app/(auth)/a&b.ts', windows=True))
^"app/^(auth^)/a^&b.ts^"
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.validation.staged_validation(stages, `*`, env=None, inputs=())

Run an ordered list of [`ValidationStage`](_autosummary/mergeset.validation.html.md#mergeset.validation.ValidationStage) steps, reporting which one failed.

Real projects do not have “the test command”; they have a sequence, and the
steps are not equally interesting. A JS repo may need
`pnpm install` (slow, only when the lockfile moved), then a build (a
*prerequisite* of testing — without it the tests do not even collect, and a
validator that skipped it would report a false failure), then the tests,
then a lint pass.

The failing stage’s name is prefixed onto every reported failure id, so the
log distinguishes `build: ...` from `test: tests/x.ts::y`.

`inputs` names files outside the repository that any stage runs; their
contents join the fingerprint (see [`inputs_digest()`](_autosummary/mergeset.validation.html.md#mergeset.validation.inputs_digest)).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](_autosummary/mergeset.base.html.md#mergeset.base.ValidationOutcome)]


# ai-agents.html.md

# For AI agents

`mergeset` ships artifacts for coding agents alongside its code. This page lists
them, says where each lives in the repository, and points at the
machine-readable copies of this documentation.

## Skills

Skills are folders holding a `SKILL.md` (the [Agent Skills](https://agentskills.io) format): a description that tells an agent when to use it and a body with the procedure. Install one into your agent with `gh skill` (any host: `--agent claude-code`, `copilot`, `cursor`, `codex`, `gemini`), or use the copy bundled in the wheel.

### `mergeset`

Work out which changes (commits, branches, pull requests, stacks) can be merged together, and in what order. Use when several changes are in flight on one repository and someone asks which of them can land together, what conflicts with what and why, whether a set of branches can be merged, why two changes cannot go together, or for a landing plan and integration branches. Also the specialist for a merge queue or lander: batching pending PRs (whole set first, then bisecting to the culprits), fail-fast validation (running the checks and tests likeliest to fail first, from the failure history per change, file and test), and choosing the batch size; use it before writing any batching, bisection, test-ordering or merge-train logic, and before configuring a lander. Also use when a pull request says Depends-On, or someone asks whether a change may land before another repository’s change lands or is released. Also use to read or explain an existing mergeset report or evaluation log.

```bash
gh skill install i2mint/mergeset mergeset --agent claude-code
```

Source: [`mergeset/data/skills/mergeset`](https://github.com/i2mint/mergeset/tree/HEAD/mergeset/data/skills/mergeset) (bundled with the pip package).

The bundled skills are also on disk after `pip install mergeset`, under the package’s `data/skills/` directory; link them into an agent without network access with `skill link-skills <that directory>`.

## Subagents

Subagents are Markdown files with a frontmatter (`name`, `description`, `tools`) and a system prompt as the body. Copy one into your project’s `.claude/agents/` (or your agent host’s equivalent) to delegate the task it describes.

### `mergeset-analyst`

Works out which of a repository’s in-flight changes (branches, pull requests, stacks) can be merged together, and explains the result. Use when asked “which of these PRs can land together”, “what conflicts with what”, “can I merge these branches”, “why can’t these two go together”, or when several PRs are open on one repo and a landing order is needed. Also use to explain an existing mergeset report.

Source: [`.claude/agents/mergeset-analyst.md`](https://github.com/i2mint/mergeset/tree/HEAD/.claude/agents/mergeset-analyst.md); tools: `Bash, Read, Grep, Glob`.

## Machine-readable documentation

This site publishes the same documentation in forms that fit an agent’s context window:

- [`llms.txt`](https://i2mint.github.io/mergeset/llms.txt): an index of every page with a one-line description ([llms.txt](https://llmstxt.org) format)
- [`mergeset.md`](https://i2mint.github.io/mergeset/mergeset.md): the whole documentation as one Markdown file
- `<page>.html.md`: a rendered Markdown twin of every page, advertised from each page’s `<head>` with `<link rel="alternate" type="text/markdown">`
- [`objects.inv`](https://i2mint.github.io/mergeset/objects.inv): the Sphinx inventory: a symbol-to-URL index (`sphobjinv convert plain objects.inv -`)


# about-this-build.html.md

# About this build

This documentation was built on **2026-12-29 15:55 UTC** from commit fc54573 on branch main, for **mergeset 0.0.108** (from pyproject.toml).

#### NOTE
Nothing suggests a mismatch: the tree was clean at the commit above, and the documented version is the one on PyPI.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | fc5457323b814110af21f84ead27529f2376762b |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 52556913948                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | fc5457323b814110af21f84ead27529f2376762b (in the history of the built commit) |

## Tools

|          |         |
|----------|---------|
| epythet  | 0.2.36  |
| Sphinx   | 9.1.1   |
| docutils | 0.22.4  |
| Python   | 3.12.16 |

## Configuration as resolved

|               |                             |
|---------------|-----------------------------|
| theme         | auto (Sphinx theme shibuya) |
| accent        | #3f6500                     |
| api_generator | autosummary                 |
| ignore        | tests/, scrap/, examples/   |
| agent_outputs | true                        |
| aggregates    | md                          |
| ai_artifacts  | true                        |

## Package on PyPI

Latest release: 0.0.108, the same as the documented version.

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout fc5457323b814110af21f84ead27529f2376762b
pip install "epythet==0.2.36"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).


