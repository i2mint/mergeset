# mergeset.sources

Change sources: where the candidate changes come from.

A **source** is any callable returning an iterable of [`Change`](mergeset.base.html.md#mergeset.base.Change).
Branches, pull requests and explicit commit lists are just different sources of
the same thing — a `base..head` range — which is why the rest of the package
never mentions the word “PR”.

PR sources carry the extra metadata that only a forge knows (author, title, CI
status, base branch, draft flag, stack relationships); it rides along in
`Change.meta` and is used for weighting and for the report, never by the
solver.

### Module Attributes

| [`PR_FIELDS`](#mergeset.sources.PR_FIELDS)     | Fields worth asking `gh` for; anything else is noise in the report.   |
|----------------------------------------------------------------|-----------------------------------------------------------------------|
| [`CODE_STEP`](#mergeset.sources.CODE_STEP)     | A failed CI step that says something about the code ...               |
| [`NOT_CODE_STEP`](#mergeset.sources.NOT_CODE_STEP) |                                                                       |
| [`STEPS_TIMEOUT`](#mergeset.sources.STEPS_TIMEOUT) | Seconds one `gh api` call about a failed job may take.                |

### Functions

| [`branch_changes`](#mergeset.sources.branch_changes)(repo, branches, \*[, base, prefix])   | Changes from local or remote branches.                                 |
|-------------------------------------------------------------------------------------------------------|------------------------------------------------------------------------|
| [`check_gh_capability`](#mergeset.sources.check_gh_capability)()                                | Raise a fixable error if the GitHub CLI is unusable.                   |
| [`commit_changes`](#mergeset.sources.commit_changes)(repo, commits, \*[, base])            | Changes from an explicit list of commit-ishes, one change per commit.  |
| [`detect_stacks`](#mergeset.sources.detect_stacks)(changes)                               | Map change id -> the change id it is stacked on, for PR stacks.        |
| [`fetch_failed_steps`](#mergeset.sources.fetch_failed_steps)(checks, \*[, timeout])            | Names of the failed steps behind a PR's failed checks, read with `gh`. |
| [`fetch_pull_requests`](#mergeset.sources.fetch_pull_requests)(repo_spec, \*[, author, ...])    | Raw `gh pr list` records for `repo_spec` (`owner/name`).               |
| [`local_branch_names`](#mergeset.sources.local_branch_names)(repo, \*[, pattern, exclude])     | Local branch names, optionally filtered by a glob `pattern`.           |
| [`pr_changes`](#mergeset.sources.pr_changes)(repo, pull_requests, \*[, base, ...])     | Turn `gh pr list` records into changes.                                |
| [`red_is_from_code`](#mergeset.sources.red_is_from_code)(step_names)                         | Whether the failed steps show the *code* failing (i2mint/mergeset#78). |
| [`size_weight`](#mergeset.sources.size_weight)(repo, change)                            | Default weight: how much it costs to drop this change.                 |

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
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Change`](mergeset.base.html.md#mergeset.base.Change)]

### mergeset.sources.check_gh_capability()

Raise a fixable error if the GitHub CLI is unusable.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### mergeset.sources.commit_changes(repo, commits, `*`, base='HEAD')

Changes from an explicit list of commit-ishes, one change per commit.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Change`](mergeset.base.html.md#mergeset.base.Change)]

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
  * **pull_requests** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]) – Records as produced by [`fetch_pull_requests()`](#mergeset.sources.fetch_pull_requests).
  * **base** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Override base for every change. Default: each PR’s own base ref,
    which is what makes stacked PRs visible rather than silently wrong.
  * **failed_steps** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]]) – `checks -> names of the failed steps` (or `None`),
    asked only about a red PR: [`fetch_failed_steps()`](#mergeset.sources.fetch_failed_steps). The result
    decides `meta['ci_from_code']`; without it every red is taken to
    be the code’s.
  * **ref_of** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – How to name a PR’s head ref locally. Default `origin/<headRef>`.
* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`Change`](mergeset.base.html.md#mergeset.base.Change)]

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
