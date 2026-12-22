# About this build

This documentation was built on **2026-12-22 06:35 UTC** from commit f18c1d2 on branch main, for **mergeset 0.0.79** (from pyproject.toml).

#### NOTE
Nothing suggests a mismatch: the tree was clean at the commit above, and the documented version is the one on PyPI.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | f18c1d2d63406aae58d1745db91ff72734abfdd2 |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 50990995930                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | f18c1d2d63406aae58d1745db91ff72734abfdd2 (in the history of the built commit) |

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

Latest release: 0.0.79, the same as the documented version.

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout f18c1d2d63406aae58d1745db91ff72734abfdd2
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
