# mergeset.solve

The search: from expensive yes/no evaluations to maximal good sets.

Vocabulary (standard in the MUS/MSS literature):

- a **conflict** is a minimal *bad* set (an MUS): remove any member and it stops
  being bad;
- a **maximal good set** is a good set that cannot be grown (an MSS);
- by Reiter’s hitting-set duality, the complement of a maximal good set is
  exactly a minimal hitting set of the conflicts.

So the loop is: propose the complement of the cheapest minimal hitting set of
the conflicts known so far; evaluate it; if it fails, shrink the failure to a
new conflict (QuickXplain) and propose again; if it passes, it is a maximal good
set — record it and ask for the next-cheapest hitting set.

Nothing here knows about git. The only thing it needs is `evaluate(subset) ->
Evaluation`, which is why the whole package is testable without a repository.

### Module Attributes

| [`SHRINKS`](#mergeset.solve.SHRINKS)   | The conflict-shrinking strategies, by the name a CLI or a config gives them.   |
|------------------------------------------------------------|--------------------------------------------------------------------------------|

### Functions

| [`combine_components`](#mergeset.solve.combine_components)(per_component)                  | Cartesian-combine per-component maximal sets into global ones.                       |
|-----------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------|
| [`confirm_conflict`](#mergeset.solve.confirm_conflict)(conflict, candidate, \*, ...)     | `conflict` if it fails again when run for real, else what to record.                 |
| [`find_maximal_good_sets`](#mergeset.solve.find_maximal_good_sets)(changes, evaluate, \*)      | Enumerate maximal good subsets of `changes`, cheapest-dropped first.                 |
| [`halve_first`](#mergeset.solve.halve_first)(evaluate, candidates, \*[, ...])       | Shrink a known-bad set by halving; QuickXplain only for a failure across the halves. |
| [`independent_components`](#mergeset.solve.independent_components)(changes, files_of)          | Split changes into groups that cannot possibly interact via files.                   |
| [`minimal_hitting_sets`](#mergeset.solve.minimal_hitting_sets)(conflicts, \*[, weight, ...]) | Yield minimal hitting sets of `conflicts`, cheapest total weight first.              |
| [`ordered`](#mergeset.solve.ordered)(shrink, key)                               | `shrink` with its candidates sorted by `key` first: the order seam.                  |
| [`quickxplain`](#mergeset.solve.quickxplain)(evaluate, candidates, \*[, ...])       | Shrink a known-bad set to one minimal conflict, in O(k log n) evaluations.           |
| [`shrink_linear`](#mergeset.solve.shrink_linear)(evaluate, candidates, \*[, ...])     | One-at-a-time conflict shrinking: `n` evaluations, dead simple.                      |

### Classes

| [`SearchState`](#mergeset.solve.SearchState)([conflicts, maximal_good_sets, ...])   | Everything the search accumulated.   |
|-----------------------------------------------------------------------------------------------------|--------------------------------------|

### mergeset.solve.SHRINKS *= {'halve': <function halve_first>, 'linear': <function shrink_linear>, 'quickxplain': <function quickxplain>}*

The conflict-shrinking strategies, by the name a CLI or a config gives them.

### *class* mergeset.solve.SearchState(conflicts=list(), maximal_good_sets=list(), evaluations=0, narrowed_evaluations=0, elapsed=0.0, exhausted=False, stopped_because='', error='', suspected_flakes=list())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Everything the search accumulated. Derived entirely from the log.

#### add_conflict(conflict)

Add `conflict`, keeping the list free of non-minimal members.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

#### error *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)* *= ''*

Set when an evaluation could not be performed at all. The results below
are not wrong so much as unfinished, and must not be presented as an
answer: “we could not run the experiment” is not “the experiment failed”.

#### narrowed_evaluations *: [int](https://docs.python.org/3/builtins/functions.html#int)* *= 0*

Of `evaluations`, how many ran a narrowed check (only the failing
tests, #72) rather than the full validation.

#### suspected_flakes *: [List](https://docs.python.org/3/library/typing.html#typing.List)[[frozenset](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]*

the
evidence of a flake, which a conflict recorded on a single failure would
have hidden. Each is also in the log as a pass after a fail.

* **Type:**
  Failing sets that did not fail when run again (`confirm`)

### mergeset.solve.combine_components(per_component)

Cartesian-combine per-component maximal sets into global ones.

```pycon
>>> [set_key(s) for s in combine_components([[frozenset('a')], [frozenset('c')]])]
[('a', 'c')]
```

* **Return type:**
  [`List`](https://docs.python.org/3/library/typing.html#typing.List)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.solve.confirm_conflict(conflict, candidate, \*, run, shrink, out_of_budget=<function <lambda>>, on_flake=<function <lambda>>)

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

```pycon
>>> passes = lambda s: Evaluation(s, Verdict.PASS)  # neither run reproduces a failure
>>> run = passes
>>> confirm_conflict(frozenset('a'), frozenset('ab'), run=run, shrink=None) is None
True
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.solve.find_maximal_good_sets(changes, evaluate, \*, known_conflicts=(), depends_on=None, weight=None, max_evaluations=None, max_seconds=None, max_sets=None, shrink=<function quickxplain>, suspects=None, narrow=None, confirm=None, on_event=None)

Enumerate maximal good subsets of `changes`, cheapest-dropped first.

* **Parameters:**
  * **changes** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – The change ids in play.
  * **evaluate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)]) – The (cached, log-backed) oracle.
  * **known_conflicts** ([`Iterable`](https://docs.python.org/3/library/typing.html#typing.Iterable)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflicts already known for free — e.g. textual
    `git merge-tree` conflicts and singletons whose own CI is red.
    These cost zero evaluations and prune enormously.
  * **depends_on** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – `child -> parent` for stacked changes. When given, only
    downward-closed sets are ever proposed (a change is never evaluated
    without the changes it is built on) and dropping a change implicitly
    drops everything stacked on it. See [`mergeset.stacks`](mergeset.stacks.html.md#module-mergeset.stacks).
  * **weight** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]]) – `id -> cost of dropping it`. Higher means “keep me”.
  * **max_evaluations** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets. Whichever trips first
    stops the search; partial results are always returned.
  * **max_seconds** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – Budgets. Whichever trips first
    stops the search; partial results are always returned.
  * **max_sets** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]) – Budgets. Whichever trips first
    stops the search; partial results are always returned.
  * **shrink** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]) – Conflict-minimization strategy ([`quickxplain()`](#mergeset.solve.quickxplain) by default).
  * **suspects** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]]) – `(failed evaluation, the set) -> the changes it implicates`.
    Lets the search shrink within the implicated changes instead of
    halving the whole set. A wrong hint costs one wasted check and then
    falls back; see [`mergeset.attribution`](mergeset.attribution.html.md#module-mergeset.attribution).
  * **narrow** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation), [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)]]]]) – `(failed evaluation, the set) -> a cheaper oracle, or None`.
    The cheaper oracle checks only what reproduces that failure (the
    failing tests); the failure is shrunk with it, and the conflict it
    finds is recorded only once `evaluate` confirms it is a minimal
    conflict (it fails, and every set one change smaller passes). The
    narrowed check is used only if it fails on the set and passes on
    the base; otherwise, or if the confirmation fails, the failure is
    shrunk with `evaluate` (i2mint/mergeset#72). Sets of two changes
    or fewer are never narrowed: there is nothing to save.
  * **confirm** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)]]) – An oracle that really runs the set (never answered from the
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
...     return Evaluation(s, Verdict.PASS if ok else Verdict.FAIL)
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
...     return Evaluation(s, Verdict.FAIL if bad & set(s) else Verdict.PASS)
>>> sorted(halve_first(ev, 'abcdefgh')), len(runs)
(['c'], 4)
>>> bad_pair = [{'a', 'h'}]
>>> def ev2(s):
...     return Evaluation(s, Verdict.FAIL if any(p <= set(s) for p in bad_pair) else Verdict.PASS)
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

### mergeset.solve.minimal_hitting_sets(conflicts, `*`, weight=None, limit=None)

Yield minimal hitting sets of `conflicts`, cheapest total weight first.

A hitting set touches every conflict; its complement is therefore a set with
no known conflict inside it. Enumerating hitting sets cheapest-first means
the solver proposes dropping the *least valuable* changes first.

```pycon
>>> hs = minimal_hitting_sets([frozenset({'a', 'b'}), frozenset({'b', 'c'})])
>>> [sorted(h) for h in itertools.islice(hs, 3)]
[['b'], ['a', 'c']]
```

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)]

### mergeset.solve.ordered(shrink, key)

`shrink` with its candidates sorted by `key` first: the order seam.

Every shrink here splits its candidates in the order given, so the order decides
which changes share a half. Riskiest first ([`mergeset.history.order_by_risk()`](mergeset.history.html.md#mergeset.history.order_by_risk))
keeps the likely culprits together, and the half that holds them is usually the
one that fails: measured on random worlds, about a third fewer runs when the
risks are informative, whichever shrink is used (i2mint/mergeset#75).

```pycon
>>> runs = []
>>> def ev(s):
...     runs.append(set_key(s))
...     return Evaluation(s, Verdict.FAIL if 'p' in s else Verdict.PASS)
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
  * **evaluate** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)]) – The (cached) oracle.
  * **candidates** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Members that may be part of the conflict.
  * **background** ([`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)) – Members always present and assumed not, on their own, bad.
* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)
* **Returns:**
  A minimal subset `C` of `candidates` with `background | C` bad.

```pycon
>>> bad_pairs = [{'a', 'c'}]
>>> def ev(s):
...     ok = not any(p <= set(s) for p in bad_pairs)
...     return Evaluation(s, Verdict.PASS if ok else Verdict.FAIL)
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
