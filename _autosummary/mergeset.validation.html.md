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
to the one that failed. [`narrowed_validation()`](#mergeset.validation.narrowed_validation) asks for it. The narrowed
check carries its own fingerprint, so its verdicts are never mistaken for the
full validator’s: a narrowed PASS says only that *this* failure is absent.

A fingerprint covers the command’s *text*. When the command runs a script that
lives outside the analysed repository (`python ~/checks/smoke.py`), the
script’s contents are not in it: files inside the repository are pinned by the
commits, files outside it are not. Name such files with `inputs=` and their
contents join the fingerprint, so editing the script retires the verdicts it
gave (i2mint/mergeset#39).

### Module Attributes

| [`DEFAULT_PYTEST_ARGS`](#mergeset.validation.DEFAULT_PYTEST_ARGS)   | the answer we need is a bit, and the first failure has it.                                                                                                                                                                                |
|------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`NARROW_ATTR`](#mergeset.validation.NARROW_ATTR)           | The attribute a validator carries when it can narrow itself (#72).                                                                                                                                                                        |
| [`RERUN_ATTR`](#mergeset.validation.RERUN_ATTR)            | The attribute a validator carries when it can run only some of its checks: `rerun(tests=..., files=..., stages=...) -> validator or None` (i2mint/mergeset#81).                                                                           |
| [`RUNS_WHAT_IT_NAMES`](#mergeset.validation.RUNS_WHAT_IT_NAMES)    | Set on a check that fails when it cannot run a file it was given, so that its PASS needs no other sign that it ran them ([`mergeset.oracle_delta.focused()`](mergeset.oracle_delta.html.md#mergeset.oracle_delta.focused)). |
| [`FINGERPRINT_ATTR`](#mergeset.validation.FINGERPRINT_ATTR)      | The attribute a validator carries to say what it runs (i2mint/mergeset#32).                                                                                                                                                               |
| [`RACY_SECONDS`](#mergeset.validation.RACY_SECONDS)          | How old a file's last change must be before its stat may vouch for its contents.                                                                                                                                                          |
| [`MAX_CACHED_DIGESTS`](#mergeset.validation.MAX_CACHED_DIGESTS)    | How many file digests [`FILE_DIGESTS`](#mergeset.validation.FILE_DIGESTS) holds before it starts over: about 110 MiB, room for a large virtual environment.                                                                     |
| [`FILE_DIGESTS`](#mergeset.validation.FILE_DIGESTS)          | Content digests of input files, keyed by the file's path and stat (#42).                                                                                                                                                                  |
| [`KILL_GRACE_S`](#mergeset.validation.KILL_GRACE_S)          | Seconds a timed-out command's process group gets between SIGTERM and SIGKILL, and again for its output pipes to close after the SIGKILL.                                                                                                  |

### Functions

| [`act_validation`](#mergeset.validation.act_validation)(\*[, job, timeout, env, inputs])    | A validator that runs the repository's GitHub Actions locally with `act`.                                                                                                  |
|-----------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`callable_validation`](#mergeset.validation.callable_validation)(func)                          | Adapt a plain user callable into a validator.                                                                                                                              |
| [`check_narrow_template`](#mergeset.validation.check_narrow_template)(template)                    | `template` if it names only `{tests}` and `{files}`; else `ValueError`.                                                                                                    |
| [`check_validation_capability`](#mergeset.validation.check_validation_capability)(path[, runner])        | Raise a *fixable* error if `runner` cannot work on `path`.                                                                                                                 |
| [`command_validation`](#mergeset.validation.command_validation)(command, \*[, timeout, ...])    | A validator that runs an arbitrary shell command in the merged worktree.                                                                                                   |
| [`detect_runner`](#mergeset.validation.detect_runner)(path)                                | Guess how this project is tested; `None` if nothing is recognizable.                                                                                                       |
| [`ended_by`](#mergeset.validation.ended_by)(stop)                                     | Commands run in this block end, as by Ctrl-C, once `stop` is asked for.                                                                                                    |
| [`file_fingerprint`](#mergeset.validation.file_fingerprint)(\*paths)                          | A fingerprint function over the contents of the given repo-relative files.                                                                                                 |
| [`fingerprint_of`](#mergeset.validation.fingerprint_of)(validate)                           | What `validate` runs, as a short string -- or `None` when it cannot say.                                                                                                   |
| [`flake_tolerant`](#mergeset.validation.flake_tolerant)(validate, \*[, retries])            | Re-run a failing validation `retries` times before believing it.                                                                                                           |
| [`inputs_digest`](#mergeset.validation.inputs_digest)(paths, \*[, cache])                  | A digest of each path's current contents, keyed by its real path.                                                                                                          |
| [`js_validation`](#mergeset.validation.js_validation)(\*[, install, build, test, ...])     | A staged validator shaped like a JavaScript project.                                                                                                                       |
| [`merge_only_validation`](#mergeset.validation.merge_only_validation)()                            | A validator that accepts anything that merged cleanly.                                                                                                                     |
| [`narrowed_validation`](#mergeset.validation.narrowed_validation)(validate, outcome)             | The cheapest check that reproduces the failure in `outcome`, or `None`.                                                                                                    |
| [`pytest_validation`](#mergeset.validation.pytest_validation)(\*[, args, timeout, env, ...])   | A validator that runs the project's pytest suite, fail-fast by default.                                                                                                    |
| [`recorded_fingerprint`](#mergeset.validation.recorded_fingerprint)(validate)                     | The fingerprint a log row records for `validate`: never `None`.                                                                                                            |
| [`rerun_validation`](#mergeset.validation.rerun_validation)(validate, \*[, tests, ...])       | `validate` running only `tests`, `files` and whole `stages`; `None` if it cannot.                                                                                          |
| [`run_program`](#mergeset.validation.run_program)(cmd, \*, cwd[, env])                   | [`run_tree()`](#mergeset.validation.run_tree) for a program found by its name on every system: on Windows npm's are `.cmd` files, which only a shell starts. |
| [`run_tree`](#mergeset.validation.run_tree)(cmd, \*, cwd, timeout[, env, shell, ...]) | Run `cmd` and return `(output, returncode, timed_out)`, stdout then stderr.                                                                                                |
| [`shell_quote`](#mergeset.validation.shell_quote)(argument, \*[, windows])               | `argument` as one word of a shell command, for the shell stages run in.                                                                                                    |
| [`staged_validation`](#mergeset.validation.staged_validation)(stages, \*[, env, inputs])       | Run an ordered list of [`ValidationStage`](#mergeset.validation.ValidationStage) steps, reporting which one failed.                                                 |

### Classes

| [`Stop`](#mergeset.validation.Stop)()                                | Says to the commands of other threads that they must end ([`ended_by()`](#mergeset.validation.ended_by)).   |
|----------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------|
| [`ValidationStage`](#mergeset.validation.ValidationStage)(name, command[, ...]) | One step of a staged validation.                                                                                          |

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

How many file digests [`FILE_DIGESTS`](#mergeset.validation.FILE_DIGESTS) holds before it starts over:
about 110 MiB, room for a large virtual environment.

### mergeset.validation.NARROW_ATTR *= 'narrow'*

The attribute a validator carries when it can narrow itself (#72). The shipped ones
build it from their `rerun` ([`RERUN_ATTR`](#mergeset.validation.RERUN_ATTR)), the one thing each has to define.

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
needs no other sign that it ran them ([`mergeset.oracle_delta.focused()`](mergeset.oracle_delta.html.md#mergeset.oracle_delta.focused)).

### *class* mergeset.validation.Stop

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Says to the commands of other threads that they must end ([`ended_by()`](#mergeset.validation.ended_by)).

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
`.actrc`, a secrets file); see [`inputs_digest()`](#mergeset.validation.inputs_digest).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.validation.callable_validation(func)

Adapt a plain user callable into a validator.

The callable may return a `ValidationOutcome` (used as-is) or
anything truthy/falsy (interpreted as pass/fail).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]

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
script’s verdicts (see [`inputs_digest()`](#mergeset.validation.inputs_digest)).

`narrow`: a command template that reruns only what failed, with
`{tests}` and/or `{files}` (shell-quoted failing test ids and files),
e.g. `'pnpm vitest run {files}'`. It lets a culprit search narrow to the
failing tests (i2mint/mergeset#72); without it this validator cannot narrow.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]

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

For [`run_tree()`](#mergeset.validation.run_tree) in a thread: Python interrupts the main thread only. Within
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
`UNKNOWN_FINGERPRINT` (see [`recorded_fingerprint()`](#mergeset.validation.recorded_fingerprint)), and answer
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
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]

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
[`FILE_DIGESTS`](#mergeset.validation.FILE_DIGESTS)), but only once its last change (mtime, or ctime,
which no tool can set back outside Windows) is [`RACY_SECONDS`](#mergeset.validation.RACY_SECONDS) older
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
that any step runs (see [`inputs_digest()`](#mergeset.validation.inputs_digest)).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]

### mergeset.validation.merge_only_validation()

A validator that accepts anything that merged cleanly.

Useful as a first pass: it costs nothing and still finds every textual
conflict, which on real branch sets is most of them.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]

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
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]]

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
    (a shared `conftest.py`, a plugin); see [`inputs_digest()`](#mergeset.validation.inputs_digest).
* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]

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
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]]

### mergeset.validation.run_program(cmd, `*`, cwd, env=None, \*\*options)

[`run_tree()`](#mergeset.validation.run_tree) for a program found by its name on every system: on Windows npm’s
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

Run an ordered list of [`ValidationStage`](#mergeset.validation.ValidationStage) steps, reporting which one failed.

Real projects do not have “the test command”; they have a sequence, and the
steps are not equally interesting. A JS repo may need
`pnpm install` (slow, only when the lockfile moved), then a build (a
*prerequisite* of testing — without it the tests do not even collect, and a
validator that skipped it would report a false failure), then the tests,
then a lint pass.

The failing stage’s name is prefixed onto every reported failure id, so the
log distinguishes `build: ...` from `test: tests/x.ts::y`.

`inputs` names files outside the repository that any stage runs; their
contents join the fingerprint (see [`inputs_digest()`](#mergeset.validation.inputs_digest)).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)]
