"""A line of the evaluation log that cannot be read is skipped, and counted.

A run killed while it writes leaves half a row. Every later analysis of that
repository then stopped on it, until someone edited the file.
"""

import json

import pytest

import mergeset.cli as cli
from mergeset.analysis import analyze, unmatched_log_notes
from mergeset.base import Evaluation, MergesetError, Verdict
from mergeset.log import EvaluationLog, JsonlLines, MemoryLines, StoreLines
from mergeset.sources import branch_changes
from mergeset.validation import command_validation
from conftest import py_command

ROW = Evaluation(frozenset("ab"), Verdict.PASS, at="2026-01-01T00:00:00+00:00")
LINE = json.dumps(ROW.to_jdict(), sort_keys=True)
#: What a crash, two writers at once, or another version of mergeset can leave.
UNREADABLE = {
    "half a row": LINE[:60],
    "the end of a row": LINE[60:],
    "two rows in one line": LINE + LINE,
    "zeros": "\0" * 64,
    "json, no object": "17",
    "an object, no evaluation": '{"at": "2026-01-01", "a": 1}',
    "a verdict unknown here": LINE.replace('"pass"', '"undecided"'),
    "a merge field unknown here": json.dumps(
        {**ROW.to_jdict(), "merge": {"ok": True, "new": 1}}, sort_keys=True
    ),
    "deep nesting": "[" * 100_000,
}


@pytest.fixture
def path(tmp_path):
    return tmp_path / "log.jsonl"


@pytest.mark.parametrize("bad", UNREADABLE.values(), ids=UNREADABLE)
@pytest.mark.parametrize("where", ["first", "middle", "last"])
def test_an_unreadable_line_is_skipped_and_counted(path, bad, where):
    lines = [LINE, LINE]
    lines.insert(["first", "middle", "last"].index(where), bad)
    path.write_text("\n".join(lines) + "\n")
    log = EvaluationLog(path)
    assert [e.subset for e in log] == [frozenset("ab")] * 2
    assert log.unreadable == 1


def test_bytes_that_are_no_text_are_skipped_too(path):
    path.write_bytes(LINE.encode() + b'\n{"at": "\xff\xfe"}\n')
    log = EvaluationLog(path)
    assert (len(log), log.unreadable) == (1, 1)


def test_a_clean_log_says_nothing(path):
    path.write_text(f"{LINE}\n\n{LINE}\n")
    log = EvaluationLog(path)
    assert (len(log), log.unreadable) == (2, 0)
    assert unmatched_log_notes(log) == []


def test_a_row_written_after_half_a_row_is_kept(path):
    path.write_text(f"{LINE}\n{LINE[:60]}")  # killed here: no end of line
    EvaluationLog(path).record(ROW)
    log = EvaluationLog(path)
    assert (len(log), log.unreadable) == (2, 1)


def test_a_store_heals_the_same_way():
    backing = {"k": f"{LINE}\n{LINE[:60]}"}
    EvaluationLog(StoreLines(backing, "k")).record(ROW)
    log = EvaluationLog(StoreLines(backing, "k"))
    assert (len(log), log.unreadable) == (2, 1)


def test_a_log_whose_only_row_was_cut_is_still_a_log(path):
    path.write_text(LINE[:60])
    log = EvaluationLog(path)
    assert (len(log), log.unreadable) == (0, 1)
    log.record(ROW)
    assert len(EvaluationLog(path)) == 1


@pytest.mark.parametrize(
    "text",
    [
        "# Notes\n\nDo not lose these.\n",
        '{"name": "x"}\n{"name": "y"}\n',
        '{"at": "2026-01-01", "event": "x"}\n{"at": "2026-01-02", "ev',
        '[{"at": "2026-01-01", "event": "x"},\n{"at": "2026-01-02", "event": "y"}]\n',
        '{"subset": "train", "verdict": "ok"}\n',
        '{"subset": ["a"], "score": 1}\n',
        f"A row looks like this: {LINE[:60]}\n",
    ],
)
def test_a_file_that_is_no_log_is_refused_and_not_written_to(path, text):
    path.write_text(text)
    with pytest.raises(MergesetError, match="not an evaluation log"):
        EvaluationLog(path)
    assert path.read_text() == text


def test_a_cut_row_of_the_oldest_format_is_a_log(path):
    path.write_text('{"at": "2026-01-01T00:00:00+00:00", "duration": 1.0, "mer')
    assert EvaluationLog(path).unreadable == 1


def test_each_reading_counts_anew(path):
    path.write_text(f"{LINE}\n{LINE[:60]}\n")
    for lines in (JsonlLines(path), StoreLines({"k": path.read_text()}, "k")):
        assert len(list(lines)) == len(list(lines)) == 1
        assert [line.strip() for line in lines.unreadable] == [LINE[:60]]


def test_the_refusal_names_the_file_or_the_key(path):
    path.write_text("# Notes\n")
    for store, name in (path, str(path)), (StoreLines({"k.x": "# Notes"}, "k.x"), "k.x"):
        with pytest.raises(MergesetError) as refused:
            EvaluationLog(store)
        assert str(refused.value).startswith(f"{name} is not an evaluation log")


def test_the_note_names_the_tier(path):
    path.write_text(f"{LINE}\n{LINE[:60]}\n")
    (said,) = unmatched_log_notes(EvaluationLog(path), label="deep")
    assert said.startswith("The deep evaluation log holds 1 line(s)")


def test_a_log_of_rows_of_another_version_is_a_log(path):
    path.write_text(UNREADABLE["a verdict unknown here"] + "\n")
    assert EvaluationLog(path).unreadable == 1


def test_a_store_of_ones_own_needs_no_count():
    assert EvaluationLog(MemoryLines([ROW.to_jdict()])).unreadable == 0


def test_a_view_of_the_log_says_it_too(path):
    path.write_text(f"{LINE}\n{LINE[:60]}\n")
    view = EvaluationLog(path).pinned(base="B", heads={"a": "A1"})
    (said,) = [n for n in unmatched_log_notes(view) if "could not be read" in n]
    assert said.startswith("The evaluation log holds 1 line(s)")


def test_an_analysis_goes_on_and_says_so(repo, tmp_path, path):
    path.write_text(LINE[:60])
    changes = list(branch_changes(repo, ["feat-b", "feat-d"], base="main"))
    ok = command_validation(py_command(tmp_path, "ok", "raise SystemExit(0)\n"))
    result = analyze(repo, changes, base="main", validate=ok, log_path=str(path))
    assert result.maximal_sets
    assert any("1 line(s) that could not be read" in n for n in result.notes)


def test_the_logs_kept_beside_it_say_so_too(repo, tmp_path, path):
    for beside in ("narrowed", "fail-first-probes"):
        (tmp_path / f"log.{beside}.jsonl").write_text(LINE[:60])
    changes = list(branch_changes(repo, ["feat-b", "feat-d"], base="main"))
    ok = command_validation(
        py_command(tmp_path, "ok", "raise SystemExit(0)\n"), narrow="true {tests}"
    )
    result = analyze(
        repo,
        changes,
        base="main",
        validate=ok,
        log_path=str(path),
        narrow_to_failing=True,
        fail_first=True,
    )
    said = " ".join(result.notes)
    assert "narrowed checks' evaluation log holds 1 line(s)" in said
    assert "probes' evaluation log holds 1 line(s)" in said


@pytest.mark.parametrize("flags", [[], ["--stats"]])
def test_show_log_says_how_many(path, capsys, flags):
    path.write_text(f"{LINE}\n{LINE[:60]}\n")
    assert cli.main(["show-log", "--log-path", str(path), *flags]) == 0
    assert "1 line(s) that could not be read" in capsys.readouterr().out


def test_show_log_refuses_a_file_that_is_no_log(path, capsys):
    path.write_text("# Notes\n")
    assert cli.main(["show-log", "--log-path", str(path)]) == cli.EXIT_REFUSED
    assert "not an evaluation log" in capsys.readouterr().out
