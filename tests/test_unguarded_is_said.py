"""A check that was switched off is visible; a risk with no opinion is not a crash."""

from types import SimpleNamespace

from mergeset import cli


def _names(monkeypatch, plan, **kwargs):
    made = []
    monkeypatch.setattr(
        cli,
        "create_integration_branch",
        lambda repo, name, base, changes: (made.append(name), (True, "0" * 40))[1],
    )
    analysis = SimpleNamespace(
        by_id={}, repo=".", base_sha="x", head_shas={}, merge_plan=lambda: [plan]
    )
    cli._integration_branches(analysis, **kwargs)
    return made[0]


def test_branch_names_say_what_was_not_established(monkeypatch):
    plan = {"rank": 1, "changes": [], "verified": True}
    assert _names(monkeypatch, plan).endswith("-1")
    assert _names(monkeypatch, plan, unguarded=True).endswith("-1-unguarded")
    assert _names(monkeypatch, {**plan, "verified": False}).endswith("-1-unverified")
