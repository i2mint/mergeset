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
