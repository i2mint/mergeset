"""Which of these branches can be merged together?

Given a base commit and *n* candidate changes (branches, PRs, commits),
``mergeset`` finds the **maximal sets** that merge cleanly and still pass
validation — and the minimal **conflicts** that stop the rest.

The simple case is one call::

    from mergeset import analyze, branch_changes, markdown_report

    changes = list(branch_changes('.', ['feature-a', 'feature-b'], base='main'))
    analysis = analyze('.', changes)
    print(markdown_report(analysis))

Everything expensive is cached in an append-only JSONL log, so a second run
costs nothing for sets already decided, and the cheap oracles (per-change CI
status, ``git merge-tree`` textual conflicts, file-overlap decomposition) run
first so that most answers never cost a test run at all.

Every piece is one keyword argument away from being replaced: where changes come
from (``mergeset.sources``), how a set is merged and validated
(``mergeset.oracle``, ``mergeset.validation``), how the search spends its budget
(``mergeset.solve``), how results are rendered (``mergeset.report``), and where
artifacts are kept (``mergeset.storage``).

Everything mergeset produces — reports, evaluation logs, captured validation
output, fixtures — is derived from whatever repository was analysed, so it goes
to an artifact store rooted at ``~/.local/share/mergeset/<kind>/`` and **never**
into a repository. Point that store at S3 with one keyword argument; no caller
changes.
"""

from mergeset.base import (
    CapabilityError,
    Change,
    ChangeSet,
    Evaluation,
    MergeOutcome,
    MergesetError,
    EvaluationAborted,
    StageRun,
    ValidationOutcome,
    Verdict,
    change_set,
    set_key,
)
from mergeset.log import EvaluationLog, JsonlLines, MemoryLines, StoreLines
from mergeset.solve import (
    combine_components,
    find_maximal_good_sets,
    independent_components,
    minimal_hitting_sets,
    quickxplain,
)
from mergeset.collide import (
    CONFLICT,
    OVERLAP,
    Collision,
    CollisionReport,
    collisions,
    declared_overlaps,
    pr_collisions,
)
from mergeset.depends import (
    ChangeRef,
    DependencyState,
    DependsReport,
    check as check_dependencies,
    check_change as check_change_dependencies,
    declared as declared_dependencies,
    landing_order,
)
from mergeset.gitops import (
    changed_files,
    create_integration_branch,
    merge_sequence,
    merged_worktree,
    pairwise_textual_conflicts,
    persistent_worktree,
    singleton_textual_conflicts,
    textual_conflict,
)
from mergeset.stacks import (
    ancestors,
    close_down,
    close_up,
    cone_weights,
    count_closed_subsets,
    descendants,
    largest_closed_subset,
    tips,
)
from mergeset.sources import (
    branch_changes,
    commit_changes,
    detect_stacks,
    fetch_failed_steps,
    fetch_pull_requests,
    local_branch_names,
    pr_changes,
)
from mergeset.validation import (
    ValidationStage,
    act_validation,
    callable_validation,
    command_validation,
    file_fingerprint,
    flake_tolerant,
    narrowed_validation,
    inputs_digest,
    js_validation,
    merge_only_validation,
    pytest_validation,
    staged_validation,
)
from mergeset.storage import (
    ARTIFACT_KINDS,
    app_data_rootdir,
    artifact_mall,
    artifact_path,
    artifact_store,
    evaluation_lines,
    evaluation_log_path,
    run_key,
    slash_separated_keys,
)
from mergeset.skills import bundled_skills, install_skills, skills_dir
from mergeset.oracle import claude_code_resolver, git_oracle, merge_order
from mergeset.analysis import Analysis, analyze
from mergeset.cost import CostModel, MeasuredCost, cost_from_log, set_cost
from mergeset.tiers import (
    AnytimeAnswer,
    Tier,
    TieredAnalysis,
    analyze_tiered,
    anytime_answer,
    best_set_including,
    chained_evaluate,
    tier_lines,
)
from mergeset.report import html_report, markdown_report

__all__ = [
    "collisions",
    "declared_overlaps",
    "pr_collisions",
    "Collision",
    "CollisionReport",
    "CONFLICT",
    "OVERLAP",
    "analyze",
    "skills_dir",
    "install_skills",
    "bundled_skills",
    "analyze_tiered",
    "Analysis",
    "TieredAnalysis",
    "Tier",
    "AnytimeAnswer",
    "anytime_answer",
    "best_set_including",
    "chained_evaluate",
    "tier_lines",
    "CostModel",
    "MeasuredCost",
    "cost_from_log",
    "set_cost",
    "Change",
    "ChangeSet",
    "Evaluation",
    "Verdict",
    "MergeOutcome",
    "ValidationOutcome",
    "StageRun",
    "change_set",
    "set_key",
    "EvaluationLog",
    "JsonlLines",
    "MemoryLines",
    "branch_changes",
    "commit_changes",
    "pr_changes",
    "fetch_pull_requests",
    "fetch_failed_steps",
    "local_branch_names",
    "detect_stacks",
    "pytest_validation",
    "command_validation",
    "act_validation",
    "callable_validation",
    "merge_only_validation",
    "flake_tolerant",
    "narrowed_validation",
    "staged_validation",
    "ValidationStage",
    "js_validation",
    "file_fingerprint",
    "inputs_digest",
    "tips",
    "close_down",
    "close_up",
    "largest_closed_subset",
    "cone_weights",
    "ancestors",
    "descendants",
    "count_closed_subsets",
    "git_oracle",
    "merge_order",
    "claude_code_resolver",
    "find_maximal_good_sets",
    "quickxplain",
    "minimal_hitting_sets",
    "independent_components",
    "combine_components",
    "textual_conflict",
    "pairwise_textual_conflicts",
    "singleton_textual_conflicts",
    "changed_files",
    "merge_sequence",
    "merged_worktree",
    "persistent_worktree",
    "create_integration_branch",
    "markdown_report",
    "html_report",
    "artifact_store",
    "artifact_mall",
    "artifact_path",
    "app_data_rootdir",
    "evaluation_log_path",
    "evaluation_lines",
    "run_key",
    "slash_separated_keys",
    "StoreLines",
    "ARTIFACT_KINDS",
    "MergesetError",
    "EvaluationAborted",
    "CapabilityError",
]

__version__ = "0.0.1"
