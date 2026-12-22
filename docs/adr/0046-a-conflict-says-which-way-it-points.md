---
adr: 0046
title: "A conflict says which way it points, and is probed, not judged"
status: accepted
---

# 0046 — A conflict says which way it points, and is probed, not judged

Attribution (ADR 0020) already finds "A's new test fails on B's code": the failing test's file implicates A, the identifiers in the failure implicate B, and QuickXplain reports `{A, B}`. It did not say which side should move. "A's test catches a real defect in B" and "A's test encodes an assumption B legitimately changed" looked the same.

**Decision.** After the search, each conflict whose recorded failure names test files that belong to exactly one of its changes' oracle deltas (added or edited, ADR 0043) gets a `Direction`: owner A, others B. A's version of those tests is then run on base+B and, if it fails there, on the base (`probe_direction`, `direct_conflicts`). Three findings:

- **breaks**: the test passes on the base and fails on base+B. B changes what A's test checks.
- **meet**: it passes on base+B. It fails only where A's code and B's meet.
- **needs-owner**: it fails on the base too: it tests A's own new code, so base+B cannot say on its own whether B breaks it.

Every reading ends "an interaction to decide, not a verdict on who is wrong", and appears beside the conflict in the report (`Analysis.directions`, HTML data `directions`).

**Against the proposal.** The issue proposed one probe, A's test on base+B. That probe alone cannot tell "B breaks it" from "the test needs A's code": a new test that imports a function A adds fails on base+B either way. The second probe, on the base, is what separates them, and it runs only when the first fails. It is shared by conflicts with the same owner and tests.

**Scope.** A conflict whose failure names no file, or files from several changes, has no direction: there is nothing to point with. In a tiered run, each confirming tier's conflicts are directed with that tier's validator.

**Cost.** At most two checks per directed conflict, narrowed where the validator can, each followed by a full run when the narrowed one does not show what it ran; after the search, outside `max_evaluations`. Not persisted: a re-run probes again.

Gated by `test_a_conflict_names_whose_test_fails_on_whose_code` (skip the probe: red) and `test_a_test_that_needs_its_own_code_is_said_to`.
