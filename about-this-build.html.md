# About this build

This documentation was built on **2026-12-16 10:57 UTC** from commit e93b789 on branch main, for **mergeset 0.0.73** (from pyproject.toml).

#### WARNING
The documentation and the package may be misaligned:

- The documented version (0.0.73) is behind the latest release on PyPI (0.0.74): `pip install mergeset` gives newer code than these docs describe.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | e93b789828141ab1f8b1f992a9214e9bfd264509 |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 49779923950                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | e93b789828141ab1f8b1f992a9214e9bfd264509 (in the history of the built commit) |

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

Latest release: 0.0.74, newer than the documented version (0.0.73).

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout e93b789828141ab1f8b1f992a9214e9bfd264509
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
