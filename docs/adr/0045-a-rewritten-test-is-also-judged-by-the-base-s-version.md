---
adr: 0045
title: "A rewritten test is also judged by the base's version"
status: accepted
---

# 0045 — A rewritten test is also judged by the base's version

The merged tree runs the edited version of a test. A test that guarded B can be weakened or deleted by C, and `{B, C}` passes while `{B}` alone would fail. Nothing checked this (i2mint/mergeset#86).

**Decision.** When a set of two or more changes passes and holds a change that rewrites the oracle, the oracle runs it once more, in the same worktree, with the base's version of every rewritten path put back (a path the base lacks is taken out). The result is kept on the row as `Evaluation.oracle_guard`. When the base's version fails, the plan carries `oracle_weakened` (the rewriting changes), the report heads it `ORACLE WEAKENED`, and a note says: C's rewrite may hide a failure the others cause; decide whether C's edit is the intended contract.

**The verdict stays the merged tree's.** The guard is a flag, like an assisted merge (ADR 0008), never a silent pass and never a FAIL. C's edit may be exactly the intended update of the contract B changed; only a person can say. A weakened plan ranks after the plans that are not, among the verified ones.

**Only paths whose base version passes on the rewriter's own code are restored.** Most test edits are legitimate: the change alters behaviour and updates its test. The base's version of that test fails on that change alone, so it cannot guard any set holding it. The first time a set holding a rewriter passes, that rewriter is judged once on base + itself with the base's version of its rewritten paths (`guard_paths`): a path the failure names is skipped; a failure naming none of them skips non-test paths first (a restored fixture breaking the change's own new test), then everything. A failure naming none of them may also be the change's own, when it needs another change to pass: the change is then run once with nothing restored, and if that fails too, its paths are kept and marked (`OracleGuard.unjudged`), since nothing was learned of them. At most one run per path and that one, cached per change for the oracle's life. A path some rewriter in the set had to skip is restored for none of them. Skipped paths are kept on the guard (`skipped`) and shown in the plan's data; when nothing at all could be restored, a note says so (`ORACLE NOT GUARDED`).

So a guard failure means: the base's test passes on C's code, fails with the others, and passes again under C's rewrite.

Baselines run only after a set passes, so a set that fails or does not merge pays for none. When the passing set holds the reused worktree (`reuse_worktree`), the baseline takes a fresh one rather than check out over it.

**What runs.** Only the restored test files, when they are all tests and the validator can narrow to *files* (`narrowed_validation` given files, never test ids: a `go test -run {tests}` template given file paths would run nothing and pass; pytest, whose ids are file paths, is the one validator given them as ids); otherwise the full validator. A narrowed run answers only when it is pytest's own (which fails on a file it cannot run), when its output shows that it ran every restored file (pytest's count line, or a runner's result line for the file, `✓ path` or `PASS path`; a bare name may be an echoed command or a lint warning), or when its failure names one; else the full validator runs too, and answers. A template belongs to one runner, which may find nothing to run in another's files, and pass: a Python test handed to `vitest run {files} --passWithNoTests` left the guard holding for nothing. For the guard both are sound: its tree passed the full validator without the overlay, so any new failure is the restored paths'. A baseline's tree never did, hence the run with nothing restored above. Paths are restored literally (`--literal-pathspecs`), and a restore that fails raises: a guard on an unrestored tree would pass for nothing. A stored guard missing its `ok` reads as failed, not held.

**Cost.** One extra (usually narrowed) run per passing set that holds a rewriter, plus one baseline per rewriting change, and one more run when a baseline's failure names none of the restored files. Not counted against `max_evaluations`, which counts set evaluations. The guard is part of the row, so a re-run reads it from the log rather than running it again.

**A PASS recorded without a guard is not a clean pass.** Such a row (an older release, a run with `oracle_classifier=None`) still matches the pins, so the cache would answer with it and the guard would never run; the plan would read as clean. So each recommended set whose exact PASS should carry a guard and does not (or whose guard held before a guard had to show what it ran, `OracleGuard.shown`) is run once more, uncached (`guard_unguarded`), and the guarded row answers from then on. Where that re-run is not made (a deeper tier read from an older log), the plan says `NOT GUARDED` and ranks after the guarded ones.

**Known limits, left for later.** A weakened plan is reported, but no clean alternative is searched for: once `{B, C}` passes it is maximal, and the closure no longer vouches for `{B}` or `{C}`. Baselines, guards and direction probes are not counted against `max_evaluations` or a tier's run budget, and the guard's time is inside the row's `duration`. A flaky baseline drops its paths for the run without a note. A failure that names no restored file is attributed to every rewriter that restored something, and the report says "one of them".

Gated by `test_a_set_passing_only_under_a_weakened_test_is_flagged` (skip the guard call: red) and `test_a_change_that_rewrites_its_own_contract_is_not_flagged` (keep every path as guardable: red).
