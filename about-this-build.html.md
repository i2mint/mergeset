# About this build

This documentation was built on **2026-12-17 16:28 UTC** from commit 0345af5 on branch main, for **mergeset 0.0.74** (from pyproject.toml).

#### NOTE
Nothing suggests a mismatch: the tree was clean at the commit above, and the documented version is the one on PyPI.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | 0345af54f79f030af0f5ed9b8f74512fc30c1003 |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 50100670317                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | 0345af54f79f030af0f5ed9b8f74512fc30c1003 (in the history of the built commit) |

## Tools

|          |         |
|----------|---------|
| epythet  | 0.2.26  |
| Sphinx   | 9.1.1   |
| docutils | 0.22.4  |
| Python   | 3.12.16 |

## Configuration as resolved

|               |                             |
|---------------|-----------------------------|
| theme         | auto (Sphinx theme shibuya) |
| accent        | #3f6500                     |
| api_generator | autosummary                 |
| ignore        | tests/, scrap/, examples/   |
| agent_outputs | true                        |
| aggregates    | md                          |
| ai_artifacts  | true                        |

## Package on PyPI

Latest release: 0.0.74, the same as the documented version.

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout 0345af54f79f030af0f5ed9b8f74512fc30c1003
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
