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

Once a conflict is found, one more question is cheap to ask: \*\*which way does
it point?\*\* When the failing test is one a change brought (it is in that
change’s oracle delta, [`mergeset.oracle_delta`](mergeset.oracle_delta.html.md#module-mergeset.oracle_delta)), the conflict reads “A’s
test fails on B’s code”. That alone does not say who should move: A’s test may
catch a real defect in B, or encode an assumption B legitimately changed. So A’s
test is also run on base+B and on the base ([`probe_direction()`](#mergeset.attribution.probe_direction)), which says
whether B breaks it or the test needs A’s own code. It is reported as an
interaction to decide, never as a verdict on who is wrong (ADR 0046).

### Functions

| [`direction_of`](#mergeset.attribution.direction_of)(conflict, outcome, own_tests)     | The direction of `conflict`, when its failing tests belong to one change.                                          |
|-------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------|
| [`failure_text`](#mergeset.attribution.failure_text)(outcome)                          | Everything a validation outcome said, as one blob to mine.                                                         |
| [`git_diff_reader`](#mergeset.attribution.git_diff_reader)(repo, base, heads)             | A `diff_of` for [`suspects()`](#mergeset.attribution.suspects), reading (and caching) real git diffs. |
| [`identifiers_in`](#mergeset.attribution.identifiers_in)(text)                           | Camel/Pascal-case identifiers named in the failure output.                                                         |
| [`paths_in`](#mergeset.attribution.paths_in)(text)                                 | Every source-looking path mentioned, vendor directories excluded.                                                  |
| [`probe_direction`](#mergeset.attribution.probe_direction)(direction, run)                | `direction` with the owner's tests run on base+others and on the base.                                             |
| [`suspects`](#mergeset.attribution.suspects)(outcome, \*, files_by_change, within) | Changes the failure points at, or an empty set when it points nowhere.                                             |

### Classes

| [`Direction`](#mergeset.attribution.Direction)(owner, others, tests[, on_others, ...])   | A conflict whose failing test belongs to one of its changes.   |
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
change’s ([`mergeset.oracle_delta.OracleDelta.own_tests`](mergeset.oracle_delta.html.md#mergeset.oracle_delta.OracleDelta.own_tests)). `None`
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
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Direction`](#mergeset.attribution.Direction)]

### mergeset.attribution.failure_text(outcome)

Everything a validation outcome said, as one blob to mine.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### mergeset.attribution.git_diff_reader(repo, base, heads)

A `diff_of` for [`suspects()`](#mergeset.attribution.suspects), reading (and caching) real git diffs.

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
  [`Direction`](#mergeset.attribution.Direction)

### mergeset.attribution.suspects(outcome, `*`, files_by_change, within, diff_of=None)

Changes the failure points at, or an empty set when it points nowhere.

* **Parameters:**
  * **outcome** ([`ValidationOutcome`](mergeset.base.html.md#mergeset.base.ValidationOutcome)) – The failed validation, with whatever the runner printed.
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
