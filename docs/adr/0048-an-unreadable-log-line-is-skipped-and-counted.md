---
adr: 0048
title: "An unreadable log line is skipped and counted"
status: accepted
---

# 0048 — An unreadable log line is skipped and counted

The log is append-only JSONL (ADR 0004). A run killed while it writes, or a full disk, leaves part of a row. Every later analysis of that repository then stopped with a JSON error until someone edited the file. Where only the end of the line was missing, the next row was written onto that line, and both were lost.

**Decision.** Reading skips a line that holds no evaluation, and `EvaluationLog.unreadable` counts them. The report's notes and `show-log` say the number. Nothing is removed from the file.

- **A skipped row reads as one that was never written.** That is the state a run killed a moment earlier leaves. A set is run again when no other row answers for it. When one does, that row counts: if a set failed by chance, passed when it was confirmed, and the PASS is the row that was lost, the failure stands again and a smaller plan is recommended. No set is recommended that has no PASS in the log.
- **A row starts a line of its own.** When the file ends inside a line, the next row begins a new one, so a cut row takes no other with it.
- **A file that is no log is refused.** The JSON error had one good effect: `--log-path notes.md` stopped before a row was added to the notes. So when no line is an evaluation, the log takes the file only if it can be the remains of one: no whole JSON object that is not a row (a list `subset` and a `verdict`), and at least one line that is a row or starts as one does (`{"at": "…", "base_sha"`, its keys being sorted; `"duration"` comes second in the oldest rows). Else it refuses, and writes nothing; `show-log` does too, with the exit status 5 of ADR 0047. A log that holds nothing but a row cut before that point, or zeros, is refused too, and the message says to move it. A file with one readable evaluation in it is a log, whatever else it holds.
- **A row of another version** with a verdict or a stage unknown here, or a new field in `merge`, is one more line that cannot be read, where it used to stop the run. Other new fields are ignored and the row counts, as before.

A backend of one's own (`append` and `__iter__`) that skips nothing needs nothing new. One that skips lines, or is built on `JsonlLines` or `StoreLines`, has them as the list `unreadable`.
