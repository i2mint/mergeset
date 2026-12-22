---
adr: 0037
title: "An input is opened without blocking, and a missing program is a refusal"
status: accepted
---

# 0037 — An input is opened without blocking, and a missing program is a refusal

Found by the review of ADR 0035's change (i2mint/mergeset#51).

**Digests.** `inputs_digest` statted a path, saw a regular file, then `open`ed it. A FIFO swapped in between makes `open` wait for a writer that never comes, and the run hangs. The file is now opened with `O_NONBLOCK`, `fstat`ed, and read only if the opened handle is a regular file (anything else digests as `missing`, as a non-regular path always did). The cache key is the handle's own stat, so it names the bytes that were read rather than what the path was a moment before.

**A missing program.** When the validator's executable (the default `pytest`) is not on the `PATH` it runs with, `_run` raised an uncaught `FileNotFoundError`. It now raises `CapabilityError` naming the program and the fix, which the CLI already renders as "mergeset cannot run yet" (ADR 0023: a refusal is a result, not a traceback). It is not a `FAIL`: it says nothing about the changes (ADR 0017). It is told from a vanished worktree by `FileNotFoundError.filename` (CPython names the directory when the `chdir` fails, the program when the `exec` fails), which also catches a program that is found but cannot start because its `#!` interpreter is gone. A vanished worktree is still raised as it was.

**On Windows** (i2mint/mergeset#102) the program is looked up on the validator's own `PATH`, which `CreateProcess` does not do, and a `.cmd` or `.bat` file is found and gets its arguments quoted for `cmd.exe`. A vanished worktree and a file that is no program have errors of their own there, told apart by the folder's existence and by `winerror`. Still a `FAIL`: a `pytest.exe` that pip installed and whose Python is gone does start, then exits with an error.

**Smaller.** `--tier a b`, two bare names, is refused before the bare validator is built, so a refused run no longer pays for digesting its inputs twice. The `cache=` default prints as `FILE_DIGESTS` in `inputs_digest`'s signature.
