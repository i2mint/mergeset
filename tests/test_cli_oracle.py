"""CLI side of the oracle delta (i2mint/mergeset#88)."""

import pytest

from mergeset import cli


@pytest.mark.parametrize("off", [False, True])
def test_the_oracle_delta_can_be_switched_off(repo, monkeypatch, off):
    seen = {}

    def fake_analyze(repo, changes, **kwargs):
        seen.update(kwargs)
        raise ValueError("stop here")

    monkeypatch.setattr(cli, "_analyze", fake_analyze)
    flags = ["--no-oracle-delta"] if off else []
    cli.main(["branches", "feat-a", "--repo", repo, "-b", "main", *flags])
    assert seen["base"] == "main"
    assert ("oracle_classifier" in seen) is off
    assert seen.get("oracle_classifier") is None


def test_a_weakened_plan_s_branch_says_so(monkeypatch):
    created = []
    monkeypatch.setattr(
        cli,
        "create_integration_branch",
        lambda repo, name, base, heads: created.append(name) or (True, "0" * 40),
    )

    class Analysis:
        repo, base_sha, by_id, head_shas = ".", "B", {}, {}

        def merge_plan(self):
            return [
                {"rank": 1, "changes": [], "oracle_weakened": []},
                {"rank": 2, "changes": [], "oracle_weakened": ["a"]},
            ]

    cli._integration_branches(Analysis())
    assert not created[0].endswith("weakened")
    assert created[1].endswith("-2-oracle-weakened")
