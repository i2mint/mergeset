# About this build

This documentation was built on **2026-12-27 05:51 UTC** from commit 459903e on branch main, for **mergeset 0.0.104** (from pyproject.toml).

#### WARNING
The documentation and the package may be misaligned:

- The documented version (0.0.104) is behind the latest release on PyPI (0.0.105): `pip install mergeset` gives newer code than these docs describe.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | 459903e77e6841c9cdf8113e6ce728b5e4825e3b |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 52064735816                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | 459903e77e6841c9cdf8113e6ce728b5e4825e3b (in the history of the built commit) |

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

Latest release: 0.0.105, newer than the documented version (0.0.104).

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout 459903e77e6841c9cdf8113e6ce728b5e4825e3b
pip install "epythet==0.2.32"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
