---
adr: 0047
title: "A refusal exits 5"
status: accepted
---

# 0047 — A refusal exits 5

ADR 0023 made a refusal a message instead of a traceback, and with the traceback went the exit status: a base that fails its own check, an option that cannot be used, a commit git does not know and a missing capability all printed their reason and exited 0. `mergeset branches ... && land` read "refused to run" as a finished analysis. ADR 0038 gave an aborted run its status and left refusals as a separate question; this answers it.

**Decision.** `branches`, `prs` and `install-skills` return a refusal as `RefusedReport` (a `str`), and the CLI exits `EXIT_REFUSED` (5) on it. The text and the stream it goes to are unchanged. The statuses:

| Status | Meaning |
|---|---|
| 0 | the command did what was asked; conflicts, a change that fails alone and "no pull requests matched" are findings |
| 1 | a Python error, as before (`gh` failing under `prs`, `collisions` or `depends` is still one) |
| 2 | a command line argparse cannot parse |
| 3 | the run aborted (ADR 0038) |
| 4 | `depends`: must not land yet |
| 5 | refused: nothing was analysed, and the message says why |

**One number for every refusal.** The message already says which it is, and a caller's next step is the same: read it. An option that only `mergeset` can judge (`--shrink nope`) is 5 and not argparse's 2, so that a script needs one test for "refused to run".

**The library is unchanged.** `analyze` raises as before; a caller of the `cli` functions still gets a string.
