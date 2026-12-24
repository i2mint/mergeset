# mergeset.solve

The search: from expensive yes/no evaluations to maximal good sets.

The search now lives in [culpa](https://github.com/i2mint/culpa) (`culpa.search`),
extracted from this module so that other tools (localising breakages after a bulk
code migration, for one) can use it without mergeset. This module re-exports it
under the names mergeset has always used; nothing in it knows about git, and the
one mergeset-specific hint it used to read (the changes a failed merge names) is
now [`mergeset.base.Evaluation.suspects`](mergeset.base.html.md#mergeset.base.Evaluation.suspects), which the generic search reads.

Vocabulary (standard in the MUS/MSS literature): a **conflict** is a minimal bad
set (an MUS); a **maximal good set** cannot be grown (an MSS); by Reiter’s
hitting-set duality, the complement of a maximal good set is a minimal hitting
set of the conflicts.

### Module Attributes

| [`SPLIT_AFTER`](#mergeset.solve.SPLIT_AFTER)   | How many changes a search must have found failing alone before it splits.   |
|----------------------------------------------------------------|-----------------------------------------------------------------------------|
| [`SplitFailures`](#mergeset.solve.SplitFailures) | the default, on, off, or a function.                                        |

### Functions

| [`as_split`](#mergeset.solve.as_split)(split_failures, \*[, default, risk, ...])   | The strategy `split_failures` asks for, or `None` for no splitting.                  |
|-------------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------|
| [`combine_components`](#mergeset.solve.combine_components)(per_component)                    | Cartesian-combine per-component maximal sets into global ones.                       |
| [`confirm_conflict`](#mergeset.solve.confirm_conflict)(conflict, candidate, \*, ...)       | `conflict` if it fails again when run for real, else what to record.                 |
| [`find_maximal_good_sets`](#mergeset.solve.find_maximal_good_sets)(changes, evaluate, \*)        | Enumerate maximal good subsets of `changes`, cheapest-dropped first.                 |
| [`halve_first`](#mergeset.solve.halve_first)(evaluate, candidates, \*[, ...])         | Shrink a known-bad set by halving; QuickXplain only for a failure across the halves. |
| [`independent_components`](#mergeset.solve.independent_components)(changes, files_of)            | Split changes into groups that cannot possibly interact via files.                   |
| [`minimal_hitting_sets`](#mergeset.solve.minimal_hitting_sets)(conflicts, \*[, weight, ...])   | Yield each minimal hitting set of `conflicts`, cheapest total weight first.          |
| [`ordered`](#mergeset.solve.ordered)(shrink, key, \*[, depends_on])               | `shrink` with its candidates sorted by `key` first: the order seam.                  |
| [`quickxplain`](#mergeset.solve.quickxplain)(evaluate, candidates, \*[, ...])         | Shrink a known-bad set to one minimal conflict, in O(k log n) evaluations.           |
| [`shrink_linear`](#mergeset.solve.shrink_linear)(evaluate, candidates, \*[, ...])       | One-at-a-time conflict shrinking: `n` evaluations, dead simple.                      |
| [`split_culprits`](#mergeset.solve.split_culprits)(items, evaluate, \*[, p, ...])        | Find the items of `items` that fail on their own, by generalised binary splitting.   |
| [`two_round_split`](#mergeset.solve.two_round_split)(items, evaluate, \*[, ...])          | `split_in_two_rounds()`, called like `culpa.split.split_culprits()`.                 |

### Classes

| [`SearchState`](#mergeset.solve.SearchState)([conflicts, maximal_good_sets, ...])   | Everything the search accumulated.   |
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
    run, but for [`shrink_linear()`](#mergeset.solve.shrink_linear) on many hundreds of changes: minutes in all.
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
  * **shrink** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflict-minimization strategy ([`quickxplain()`](#mergeset.solve.quickxplain) by default).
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
  [`SearchState`](#mergeset.solve.SearchState)
* **Returns:**
  A [`SearchState`](#mergeset.solve.SearchState). `exhausted` says whether the answer is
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
(an interaction), and [`quickxplain()`](#mergeset.solve.quickxplain) finds it (i2mint/mergeset#74).

`key` orders the candidates before they are split (see [`ordered()`](#mergeset.solve.ordered)).

Measured against [`quickxplain()`](#mergeset.solve.quickxplain): for one culprit the two cost the same runs
(a mean of 4.5, 6 and 7.5 at n = 8, 16, 32; QuickXplain is recursive halving
too), and inside the search, with the log answering repeated sets, halving costs
a few percent more with several culprits or interactions. It is kept as the
strategy a merge queue names, so the two can be compared on one log; what pays
is the order of the split ([`ordered()`](#mergeset.solve.ordered)).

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
before them, [`quickxplain()`](#mergeset.solve.quickxplain) would blame it for one that fails alone.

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
[`quickxplain()`](#mergeset.solve.quickxplain) is checked against, and because for very small `n` it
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
