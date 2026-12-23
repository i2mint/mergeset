"""Searching in batches, then validating them together (i2mint/mergeset#73)."""

import os

import pytest

from mergeset import analyze, cli
from mergeset.base import Change, set_key
from mergeset.validation import command_validation
from conftest import py_command, run


@pytest.fixture
def four(tmp_path):
    """Branches a-d off main; ``a`` and ``c`` pass alone and fail together."""
    path = str(tmp_path / "repo")
    run(str(tmp_path), "init", "-q", "-b", "main", path)
    run(path, "config", "user.email", "t@example.com")
    run(path, "config", "user.name", "T")

    def commit(name):
        with open(os.path.join(path, name), "w") as f:
            f.write(name)
        run(path, "add", "-A")
        run(path, "commit", "-qm", name)

    commit("base")
    for branch in "abcd":
        run(path, "checkout", "-qb", branch, "main")
        commit(branch)
    run(path, "checkout", "-q", "main")
    return path


def _analyze(repo, tmp_path, **kwargs):
    return analyze(
        repo,
        [Change(id=c, head=c, base="main") for c in "abcd"],
        base="main",
        validate=command_validation("test ! -e a || test ! -e c"),
        decompose=False,
        log_path=str(tmp_path / "log.jsonl"),
        **kwargs,
    )


def _first_tried(result):
    """The first set the search asked about, after the base."""
    return next(set_key(e.subset) for e in result.log if e.subset)


def _keys(sets):
    return sorted(set_key(s) for s in sets)


@pytest.mark.parametrize("component_local", [False, True])
def test_a_conflict_across_batches_is_still_found(four, tmp_path, component_local):
    result = _analyze(four, tmp_path, batch_size=2, component_local=component_local)
    tried = {set_key(e.subset) for e in result.log}
    assert {("a", "b"), ("c", "d"), ("a", "b", "c", "d")} <= tried
    assert _keys(result.conflicts) == [("a", "c")]
    assert _keys(result.maximal_sets) == [("a", "b", "d"), ("b", "c", "d")]
    assert result.unverified_sets == []


def test_auto_takes_its_size_from_the_rate(four, tmp_path):
    result = _analyze(four, tmp_path, batch_size="auto", failure_rate=0.28)
    assert _first_tried(result) == ("a", "b")
    assert any("batches of 2." in n for n in result.notes)


def test_auto_leaves_whole_a_set_where_one_failure_is_expected(four, tmp_path):
    result = _analyze(four, tmp_path, batch_size="auto", failure_rate=0.2)
    assert _first_tried(result) == ("a", "b", "c", "d")
    assert any("failure rate 20.0%, no split." in n for n in result.notes)


def test_auto_sizes_each_component_by_its_own_number_of_changes(four, tmp_path):
    """12 changes at 10% would be cut; the component of 1 beside the 11 is not counted."""
    for n in range(11):
        run(four, "checkout", "-qb", f"m{n:02}", "main")
        with open(os.path.join(four, f"f{n:02}"), "w") as f:
            f.write("x")
        with open(os.path.join(four, f"f{n + 1:02}"), "w") as f:
            f.write("x")
        run(four, "add", "-A")
        run(four, "commit", "-qm", "m")

    def notes(count):
        ids = [*(f"m{n:02}" for n in range(count)), "a"]
        result = analyze(
            four,
            [Change(id=c, head=c, base="main") for c in ids],
            base="main",
            validate=command_validation("true"),
            log_path=str(tmp_path / f"{count}.jsonl"),
            batch_size="auto",
            failure_rate=0.1,
        )
        return " ".join(result.notes), [set_key(s) for s in result.components]

    said, components = notes(11)
    assert sorted(map(len, components)) == [1, 11]
    assert "batches of 3 in 1 of 2 components." in said
    assert "no split." in notes(10)[0]


@pytest.mark.parametrize("batch_size", [None, "auto"])
def test_a_search_cut_short_answers_with_what_passed(four, tmp_path, batch_size):
    """Batches fell back on the log's passing sets; a set searched whole said nothing."""
    options = dict(batch_size=batch_size, split_failures=True)
    if batch_size:
        options["failure_rate"] = 0.2
    fell_back = []
    for budget in range(1, 6):
        (tmp_path / str(budget)).mkdir()
        result = _analyze(
            four, tmp_path / str(budget), max_evaluations=budget, **options
        )
        largest = max(map(len, result.maximal_sets), default=0)
        assert largest == max(map(len, result.log.passing), default=0)
        if any("stopped before it had an answer" in n for n in result.notes):
            assert largest and not result.exhausted
            fell_back.append(budget)
    assert fell_back


def test_auto_counts_only_the_changes_still_in_play(four, tmp_path):
    """Four changes at 28% are cut in twos; with one excluded for free, three are not."""
    changes = [
        Change(id=c, head=c, base="main", meta={"ci": "failure"} if c == "b" else {})
        for c in "abcd"
    ]
    result = analyze(
        four,
        changes,
        base="main",
        validate=command_validation("true"),
        decompose=False,
        log_path=str(tmp_path / "log.jsonl"),
        batch_size="auto",
        failure_rate=0.28,
    )
    assert _first_tried(result) == ("a", "c", "d")
    assert any("no split." in n for n in result.notes)


def test_a_number_cuts_every_component(four, tmp_path):
    """Two components of two changes each, sharing a file: all four are tried alone."""
    for pair in ("ab", "cd"):
        for change in pair:
            run(four, "checkout", "-q", change)
            with open(os.path.join(four, f"shared-{pair}-{change}"), "w") as f:
                f.write("x")
            with open(os.path.join(four, "base-" + pair), "w") as f:
                f.write(pair)
            run(four, "add", "-A")
            run(four, "commit", "-qm", "m")
    run(four, "checkout", "-q", "main")
    result = analyze(
        four,
        [Change(id=c, head=c, base="main") for c in "abcd"],
        base="main",
        validate=command_validation("true"),
        log_path=str(tmp_path / "log.jsonl"),
        batch_size=1,
    )
    assert sorted(map(len, result.components)) == [2, 2]
    tried = {set_key(e.subset) for e in result.log}
    assert {("a",), ("b",), ("c",), ("d",), ("a", "b", "c", "d")} <= tried


@pytest.mark.parametrize("batch_size", [None, 2])
def test_what_passed_before_a_change_was_excluded_is_not_recommended(
    four, tmp_path, batch_size
):
    """``a`` and ``b`` passed together; then ``a``'s own CI went red."""

    def search(changes, **options):
        return analyze(
            four,
            changes,
            base="main",
            validate=command_validation("test ! -e c && test ! -e d"),
            decompose=False,
            log_path=str(tmp_path / "log.jsonl"),
            **options,
        )

    def changes(ids, **meta):
        return [
            Change(id=c, head=c, base="main", meta=meta if c == "a" else {})
            for c in ids
        ]

    assert _keys(search(changes("ab")).maximal_sets) == [("a", "b")]
    result = search(
        changes("acdb", ci="failure"), max_evaluations=1, batch_size=batch_size
    )
    assert not any("a" in s for s in result.maximal_sets)
    # No set at all reads as "every candidate conflicts"; ``b`` was only never tried.
    assert result.maximal_sets


def test_searches_cut_short_do_not_multiply_their_answers(four, tmp_path):
    """Two components of four, the first and the last of each failing together. Each
    leaves two largest sets, and every choice of one from each was reported."""
    for group in "xy":
        for n in range(4):  # each shares a file with the next
            run(four, "checkout", "-qb", f"{group}{n}", "main")
            for name in (f"{group}-{n}", f"{group}-{n + 1}"):
                with open(os.path.join(four, name), "w") as f:
                    f.write("x")
            run(four, "add", "-A")
            run(four, "commit", "-qm", "m")
    code = (
        "import os, sys; has = os.path.exists; "
        "sys.exit(any(has(g + '-0') and has(g + '-4') for g in 'xy'))"
    )
    several = 0
    for budget in (3, 4, 5):
        result = analyze(
            four,
            [
                Change(id=f"{g}{n}", head=f"{g}{n}", base="main")
                for g in "xy"
                for n in range(4)
            ],
            base="main",
            validate=command_validation(py_command(tmp_path, "check", code)),
            log_path=str(tmp_path / f"{budget}.jsonl"),
            max_evaluations=budget,
            component_local=True,
        )
        assert len(result.components) == 2
        if any("stopped before it had an answer" in n for n in result.notes):
            several += len(result.log.maximal_passing_sets()) > 2
            assert len(result.maximal_sets) == 1
    assert several


def test_auto_with_nothing_measured_does_not_split(four, tmp_path):
    result = _analyze(four, tmp_path, batch_size="auto")
    assert _first_tried(result) == ("a", "b", "c", "d")
    assert any("too little is measured" in n for n in result.notes)


@pytest.mark.parametrize("bad", [0, -1, "many", True, 1.5])
def test_a_bad_batch_size_is_refused(four, tmp_path, bad):
    with pytest.raises(ValueError, match="batch_size"):
        _analyze(four, tmp_path, batch_size=bad)


def test_a_budget_is_shared_by_the_batches(four, tmp_path):
    result = _analyze(four, tmp_path, batch_size=1, max_evaluations=2, check_base=False)
    assert sum(state.evaluations for state in result.searches) <= 2


def test_auto_reads_a_measured_rate(four, tmp_path, monkeypatch):
    monkeypatch.setattr("mergeset.analysis.MIN_CHANGES_MEASURED", 1)
    _analyze(four, tmp_path)  # measures: one of four changes has to go
    result = _analyze(four, tmp_path, batch_size="auto")
    assert any("failure rate 25.0%" in n for n in result.notes)


def test_a_textual_conflict_parted_by_batches_still_seeds(four, tmp_path):
    for branch in "ac":
        run(four, "checkout", "-q", branch)
        with open(os.path.join(four, "same"), "w") as f:
            f.write(branch)
        run(four, "add", "-A")
        run(four, "commit", "-qm", "same")
    result = _analyze(four, tmp_path, batch_size=2)
    assert not any({"a", "c"} <= e.subset for e in result.log)
    assert _keys(result.conflicts) == [("a", "c")]


@pytest.mark.parametrize("kwargs", [{"failure_rate": 0.1}, {"failure_rate": 2}])
def test_a_bad_failure_rate_is_refused(four, tmp_path, kwargs):
    if kwargs["failure_rate"] > 1:
        kwargs["batch_size"] = "auto"
    with pytest.raises(ValueError, match="failure.rate"):
        _analyze(four, tmp_path, **kwargs)


def test_the_command_line_takes_a_batch_size(four, tmp_path):
    def branches(**kwargs):
        return cli.branches(
            list("abcd"),
            repo=four,
            base="main",
            validate_command="true",
            log_path=str(tmp_path / "cli.jsonl"),
            report_dir=str(tmp_path / "report"),
            quiet=True,
            **kwargs,
        )

    said = branches(max_batch="auto", failure_rate=0.28, no_decompose=True)
    assert "batches of 2" in said
    assert "batch_size is" in branches(max_batch="many")


def test_the_new_flags_keep_the_short_base_flag(four, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "_run", lambda repo, changes, **k: seen.update(k))
    cli.main(["branches", "a", "--repo", four, "-b", "main", "--max-batch", "2"])
    assert (seen["base"], seen["max_batch"]) == ("main", "2")
