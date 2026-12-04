---
adr: 0043
title: "The oracle is part of each change"
status: accepted
---

# 0043 — The oracle is part of each change

Most of mergeset reads as one oracle judging many changes. The validator command and its fingerprint are fixed per run, but the tests it runs are whatever the merged tree holds: the base's tests with every change's additions, edits and removals applied. A change usually brings its own tests, so every change in a set also changes the oracle that judges the set. One-to-many is the right main picture; many-to-many is what happens (i2mint/mergeset#86).

**Decision.** Each change's *oracle delta* is computed from its diff (`git diff --name-status --no-renames base...head`): the oracle paths it adds, edits and removes, each classified as `test`, `config` or `fixture` (`mergeset.oracle_delta`). Which paths are oracle is a seam, one keyword argument: `analyze(oracle_classifier=...)`, `path -> 'test' | 'config' | 'fixture' | None`. The default, `default_oracle_classifier`, knows the discovery rules of pytest, jest/vitest, go and rspec, the config files that change how every test runs (`conftest.py`, `pytest.ini`, `tox.ini`, `jest.config.*`, ...), and fixture and snapshot directories. `oracle_classifier=None` turns all of it off: one oracle for every set, as before.

A change **rewrites** the oracle when it edits or removes an oracle path, or adds a configuration file (a new `conftest.py` changes how the base's own tests run). Added tests and added fixtures do not rewrite: a set without them runs fewer tests, never different ones.

## Choices made against the proposal

- **The delta lives on `Analysis.oracle_deltas`, not on `Change`.** The issue proposed recording it on `Change`. A `Change` is what a source produced (a branch, a PR) before the analysis chose its base; the delta is measured against that base, exactly like `files_by_change`, and sits beside it. Putting it on `Change` would make a frozen identity depend on a later choice, and a change read by two analyses over two bases would carry the wrong delta into one of them.
- **Granularity is the file.** An edit to a test file is an edit, even one that only appends a test function. Appending a line can also skip or short-cut an existing test (`pytestmark = pytest.mark.skip`, an early `return`), so "only added lines" is not "only added tests". This costs closure inferences (ADR 0044) for the common change that appends a test to an existing file; that cost is the price of not reasoning about test bodies. A caller who knows better passes a classifier.
- **`pyproject.toml` and `setup.cfg` are not classified**, although they can hold pytest settings. Most edits to them are not about tests, and calling each one an oracle rewrite would cost the closure for nothing. A repository that keeps its test settings there passes a classifier that says so.
- **Renames are a removal and an addition.** To a runner the old test id is gone. Paths are read NUL-separated (`-z`), so an unusual file name is not quoted past the classifier.
- **The seam is `path -> kind`, and its answer is checked.** A classifier answering anything but `'test'`, `'config'`, `'fixture'` or `None` is refused with a message, rather than silently disabling narrowing and direction. The path-only seam cannot say "only the `[tool.pytest]` hunk of `pyproject.toml`", and function-level granularity would need the diff, not the path. Both would need a wider seam (a delta strategy, `(repo, base, head) -> OracleDelta`) and a versioned guard record, since `restored` and `Direction.tests` store file paths. Recorded as a follow-up rather than built: the path seam serves the common case today.

The report shows the delta per candidate (`oracle: tests +2 ~1 (rewrites)`), and the HTML data carries it. How the delta is used is in ADRs 0044 (the closure), 0045 (the guard) and 0046 (the direction).
