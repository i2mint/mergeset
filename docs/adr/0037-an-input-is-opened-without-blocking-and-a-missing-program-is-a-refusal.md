---
adr: 0037
title: "An input is opened without blocking, and a missing program is a refusal"
status: accepted
---

# 0037 — An input is opened without blocking, and a missing program is a refusal

Found by the review of ADR 0035's change (i2mint/mergeset#51).

**Digests.** `inputs_digest` statted a path, saw a regular file, then `open`ed it. A FIFO swapped in between makes `open` wait for a writer that never comes, and the run hangs. The file is now opened with `O_NONBLOCK`, `fstat`ed, and read only if the opened handle is a regular file (anything else digests as `missing`, as a non-regular path always did). The cache key is the handle's own stat, so it names the bytes that were read rather than what the path was a moment before.

**A missing program.** When the validator's executable (the default `pytest`) is not on the `PATH` it runs with, `_run` raised an uncaught `FileNotFoundError`. It now raises `CapabilityError` naming the program and the fix, which the CLI already renders as "mergeset cannot run yet" (ADR 0023: a refusal is a result, not a traceback). It is not a `FAIL`: it says nothing about the changes (ADR 0017). It is told from a vanished worktree by `FileNotFoundError.filename` (CPython names the directory when the `chdir` fails, the program when the `exec` fails), which also catches a program that is found but cannot start because its `#!` interpreter is gone. A vanished worktree is still raised as it was.

**On Windows** (i2mint/mergeset#102) the program is looked up by mergeset, on the validator's own `PATH` and from its folder, as POSIX does: `CreateProcess` uses the caller's, and `shutil.which` also looks in the caller's folder and accepts files that cannot be started (`.py`, `.js`). A `.cmd` or `.bat` file runs through `cmd.exe`, with its arguments quoted for that. A command line longer than `cmd.exe` takes is a refusal, since the shell's own error exits with 1, like a failing check; a narrowed check that would be that long is not made. A vanished worktree and a file that is no program have errors of their own there, told apart by the folder's existence and by `winerror`. A launcher whose own program is gone (the `pytest.exe` of an environment whose Python is, a `.cmd` file) starts there, and exits with 1 like a failing check. So when `pytest` or `act` fails there and names no test, it is asked for its `--version` from an empty folder, without `PYTEST_ADDOPTS` and `PYTEST_PLUGINS`, and it is a refusal when that fails with the same exit code and message, its arguments aside (i2mint/mergeset#137). A program that does run may fail there too, for want of a file of the project's (a version manager's), but with another message: a `FAIL`, as when it cannot be told. Not told apart: a change that deletes that file. Asking after such a failure, not before the search, costs nothing when checks pass. Still a `FAIL`: such a launcher inside a `--validate-command`, whose program mergeset does not know.

**Smaller.** `--tier a b`, two bare names, is refused before the bare validator is built, so a refused run no longer pays for digesting its inputs twice. The `cache=` default prints as `FILE_DIGESTS` in `inputs_digest`'s signature.
