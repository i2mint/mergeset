# mergeset.confirm

The one rule for confirming a failure: rerun it for real, unless this run did not see it.

Shared by [`mergeset.analysis.analyze()`](mergeset.analysis.html.md#mergeset.analysis.analyze) (one stage, the screen) and
[`mergeset.tiers`](mergeset.tiers.html.md#module-mergeset.tiers) (a stage per tier), so the two cannot drift apart. It lives below
both: `tiers` imports `analysis`.

### Functions

| [`confirming_run`](#mergeset.confirm.confirming_run)(stages, ran)   | The `confirm` oracle of a tier's search: a real run of its chain.   |
|--------------------------------------------------------------------------------|---------------------------------------------------------------------|

### mergeset.confirm.confirming_run(stages, ran)

The `confirm` oracle of a tier’s search: a real run of its chain.

The one confirm rule of the package: [`mergeset.analyze()`](mergeset.html.md#mergeset.analyze) uses it with the screen
as the only stage (i2mint/mergeset#76, #96), [`mergeset.tiers.analyze_tiered()`](mergeset.tiers.html.md#mergeset.tiers.analyze_tiered)
with a stage per tier. The chain is walked cheapest first, as
`_confirming_chain()` does, and stops at the first FAIL. The stage that
failed the set is run again for real, and its row is recorded in its own log
(it replaces the one it contradicts, the log reading the most recent exact row).
A stage that passed the set keeps its exact PASS, and one whose FAIL this run did
not see for real (`ran`) is not run again: the run that made it confirmed or
adopted it, so a rerun over an old log stays free (but one it only guessed at,
[`mergeset.base.Evaluation.guessed`](mergeset.base.html.md#mergeset.base.Evaluation.guessed), is run). A stage with no exact answer
is run, as the chain would.

`stages` pairs each tier’s log with its oracle, in tier order, and is read when
called, so it holds every tier entered so far. `ran` maps tier names (in the
same order) to the sets this run really evaluated. A result that spent nothing
of the deepest tier’s runs is marked cached, so the search’s budget counts only
what that tier paid for. With three or more tiers a middle tier with no exact
answer for the set is run (as the chain would), and that run is not counted
against any budget.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)], [`Evaluation`](mergeset.base.html.md#mergeset.base.Evaluation)]
