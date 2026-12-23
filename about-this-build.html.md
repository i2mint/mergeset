# About this build

This documentation was built on **2026-12-23 04:30 UTC** from commit ee459bc on branch main, for **mergeset 0.0.90** (from pyproject.toml).

#### WARNING
The documentation and the package may be misaligned:

- The documented version (0.0.90) is behind the latest release on PyPI (0.0.91): `pip install mergeset` gives newer code than these docs describe.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | ee459bcd7eac58d16a37e5fd28dcaa48de6b9f95 |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 51247041380                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | ee459bcd7eac58d16a37e5fd28dcaa48de6b9f95 (in the history of the built commit) |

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

Latest release: 0.0.91, newer than the documented version (0.0.90).

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout ee459bcd7eac58d16a37e5fd28dcaa48de6b9f95
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
