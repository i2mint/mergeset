# For AI agents

`mergeset` ships artifacts for coding agents alongside its code. This page lists
them, says where each lives in the repository, and points at the
machine-readable copies of this documentation.

## Skills

Skills are folders holding a `SKILL.md` (the [Agent Skills](https://agentskills.io) format): a description that tells an agent when to use it and a body with the procedure. Install one into your agent with `gh skill` (any host: `--agent claude-code`, `copilot`, `cursor`, `codex`, `gemini`), or use the copy bundled in the wheel.

### `mergeset`

Work out which changes (commits, branches, pull requests, stacks) can be merged together, and in what order, including changes that need changes in other repositories (Depends-On). Use when several changes are in flight on one repository and someone asks which of them can land together, what conflicts with what and why, whether a set of branches can be merged, why two changes cannot go together, or for a landing plan and integration branches. Also the specialist for a merge queue or lander: batching pending PRs (whole set first, then bisecting to the culprits), fail-fast validation (running the checks and tests likeliest to fail first, from the failure history per change, file and test), and choosing the batch size; use it before writing any batching, bisection, test-ordering or merge-train logic, and before configuring a lander. Also use when a pull request says Depends-On, or someone asks whether a change may land before another repository’s change lands or is released. Also use to read or explain an existing mergeset report or evaluation log.

```bash
gh skill install i2mint/mergeset mergeset --agent claude-code
```

Source: [`mergeset/data/skills/mergeset`](https://github.com/i2mint/mergeset/tree/HEAD/mergeset/data/skills/mergeset) (bundled with the pip package).

The bundled skills are also on disk after `pip install mergeset`, under the package’s `data/skills/` directory; link them into an agent without network access with `skill link-skills <that directory>`.

## Subagents

Subagents are Markdown files with a frontmatter (`name`, `description`, `tools`) and a system prompt as the body. Copy one into your project’s `.claude/agents/` (or your agent host’s equivalent) to delegate the task it describes.

### `mergeset-analyst`

Works out which of a repository’s in-flight changes (branches, pull requests, stacks) can be merged together, and explains the result. Use when asked “which of these PRs can land together”, “what conflicts with what”, “can I merge these branches”, “why can’t these two go together”, or when several PRs are open on one repo and a landing order is needed. Also use to explain an existing mergeset report.

Source: [`.claude/agents/mergeset-analyst.md`](https://github.com/i2mint/mergeset/tree/HEAD/.claude/agents/mergeset-analyst.md); tools: `Bash, Read, Grep, Glob`.

## Machine-readable documentation

This site publishes the same documentation in forms that fit an agent’s context window:

- [`llms.txt`](https://i2mint.github.io/mergeset/llms.txt): an index of every page with a one-line description ([llms.txt](https://llmstxt.org) format)
- [`mergeset.md`](https://i2mint.github.io/mergeset/mergeset.md): the whole documentation as one Markdown file
- `<page>.html.md`: a rendered Markdown twin of every page, advertised from each page’s `<head>` with `<link rel="alternate" type="text/markdown">`
- [`objects.inv`](https://i2mint.github.io/mergeset/objects.inv): the Sphinx inventory: a symbol-to-URL index (`sphobjinv convert plain objects.inv -`)
