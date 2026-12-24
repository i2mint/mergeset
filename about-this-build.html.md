# About this build

This documentation was built on **2026-12-24 16:16 UTC** from commit 3f3204a on branch main, for **mergeset 0.0.103** (from pyproject.toml).

#### NOTE
Nothing suggests a mismatch: the tree was clean at the commit above, and the documented version is the one on PyPI.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | 3f3204a3e6b2f824004028370163377bab3bd409 |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 51622219633                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | 3f3204a3e6b2f824004028370163377bab3bd409 (in the history of the built commit) |

## Tools

|          |         |
|----------|---------|
| epythet  | 0.2.32  |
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

Latest release: 0.0.103, the same as the documented version.

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout 3f3204a3e6b2f824004028370163377bab3bd409
pip install "epythet==0.2.32"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
