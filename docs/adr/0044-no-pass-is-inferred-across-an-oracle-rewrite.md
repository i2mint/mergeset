---
adr: 0044
title: "No PASS is inferred across an oracle rewrite; FAIL still goes up"
status: accepted
---

# 0044 — No PASS is inferred across an oracle rewrite; FAIL still goes up

The evaluation log's monotone closure infers that a passing set's subsets pass (ADR 0005). That assumes the subsets are judged by the same tests. A subset that leaves out a change which edits or removes tests is judged by the base's version of them, which the passing set never ran. `{B, C}` passing while C loosened a test says nothing about `{B}`, which runs the stronger test.

The final plan was always evaluated as a whole (ADR 0025), so recommended plans stayed safe. Inferred verdicts on subsets, and what is built on them (partial landing, culprit narrowing, a cheaper tier's inferred PASS), could be wrong.

**Decision.** `EvaluationLog` knows the changes in play that rewrite the oracle (`rewrites_oracle`, given with the pins, since it is a fact about these heads). `known(subset)` takes a passing superset `good` as a witness only when `good - subset` holds no rewriter. Every view the analysis makes (the screen's log, each tier's, the narrowed log) is pinned with the same set.

**FAIL-upward is kept**, as the issue proposed, and that was checked rather than assumed. It is unsound in the same way: a superset adding a rewriter can pass where the subset failed. But the two errors are not symmetric. A wrong inferred PASS makes a set look safe that was never run under its oracle. A wrong inferred FAIL drops a set that might have passed: the answer gets smaller, never wrong. Seen in the tests: with file-overlap decomposition, `{break-f}` fails alone in its component, and the pair `{break-f, loosen-test}` is excluded before it is tried. That is the conservative answer; the guard (ADR 0045) handles the pair when it is tried.

`monotonicity_violations()` no longer reports a pair whose difference holds a rewriter *that rewrote what the smaller set failed*: the two sets were judged by different tests there, so it is not a contradiction of the prior. The log takes `rewrites_oracle` as `{change: rewritten paths}` for this: a `{B}` failing `tests/test_y.py` while C rewrote only `tests/test_x.py` is still a violation (a flake, or a fix), because the rewrite cannot explain it. A failure naming no file is taken as explained. Without the paths check, a change appending one test to any file would have silenced the flake detector for every pair it sits in. `oracle_rewrite_pairs()` lists those pairs, and the analysis notes the ones whose passing set is a recommended plan ("ORACLE REWRITE: ... either C fixes it, or the rewrite hides what it fails").

**Cost.** Fewer inferences, so more evaluations, for sets holding rewriters. With file granularity (ADR 0043) that includes changes that append a test to an existing file.

Gated by `test_closure_infers_no_pass_for_a_subset_leaving_out_a_rewriter` and `test_analyze_pins_the_rewriters_so_the_closure_holds_back`, each shown red with its line removed (ADR 0027).
