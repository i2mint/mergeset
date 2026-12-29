---
adr: 0047
title: "A refusal exits 5"
status: accepted
---

# 0047 — A refusal exits 5

ADR 0023 made a refusal a message instead of a traceback, and with the traceback went the exit status: a base that fails its own check, an option that cannot be used, a commit git does not know and a missing capability all printed their reason and exited 0. `mergeset branches ... && land` read "refused to run" as a finished analysis. ADR 0038 gave an aborted run its status and left refusals as a separate question; this answers it.

**Decision.** `branches`, `prs` and `install-skills` return a refusal as `RefusedReport` (a `str`), and the CLI exits `EXIT_REFUSED` (5) on it. The text and the stream it goes to are unchanged, except for `prs` without `gh`, below. The statuses:

| Status | Meaning |
|---|---|
| 0 | there is a report, or an answer such as "no pull requests matched". Conflicts are findings. The plan can be partial (a spent budget) or not confirmed by a deeper tier, and the report says so |
| 1 | a Python error, as before (`gh` failing under `collisions` or `depends` is still one) |
| 2 | a command line argparse cannot parse |
| 3 | the run aborted (ADR 0038) |
| 4 | `depends`: must not land yet |
| 5 | refused: there is no report, and the message says why |

**A deeper tier whose base is red is not a refusal.** The tier is skipped and the screen's plan is reported, marked as not confirmed there, so it exits 0. Only the first tier's base check refuses the run.

**`prs` without `gh`,** or with `gh` logged out or failing, was a traceback and exit 1. It is a missing capability like the others, so it is a message and 5.

**One number for every refusal.** The message already says which it is, and a caller's next step is the same: read it. An option that only `mergeset` can judge (`--shrink nope`) is 5 and not argparse's 2, so that a script needs one test for "refused to run".

**The library is unchanged.** `analyze` raises as before; a caller of the `cli` functions still gets a string, and `cli.prs` gives one too where it raised `CapabilityError` for want of `gh`.
