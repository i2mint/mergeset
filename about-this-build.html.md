# About this build

This documentation was built on **2026-12-22 18:24 UTC** from commit 6466135 on branch main, for **mergeset 0.0.87** (from pyproject.toml).

#### WARNING
The documentation and the package may be misaligned:

- The documented version (0.0.87) is ahead of the latest release on PyPI (0.0.86): these docs describe unreleased code.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | 6466135a9b86cbfa495afd027748a8819188cff3 |
| Branch              | main                                     |
| Tags at this commit | 0.0.87                                   |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 51134633063                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | dd8da4dd5569fe1f527477c66253a6ae84edbb37 (in the history of the built commit) |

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

Latest release: 0.0.86, older than the documented version (0.0.87).

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout 6466135a9b86cbfa495afd027748a8819188cff3
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
