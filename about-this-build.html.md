# About this build

This documentation was built on **2026-12-22 08:03 UTC** from commit 012edec on branch main, for **mergeset 0.0.81** (from pyproject.toml).

#### WARNING
The documentation and the package may be misaligned:

- The documented version (0.0.81) is behind the latest release on PyPI (0.0.82): `pip install mergeset` gives newer code than these docs describe.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | 012edecff6e92159e86ccc85686967b13e45a07a |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 51005507639                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | 012edecff6e92159e86ccc85686967b13e45a07a (in the history of the built commit) |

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

Latest release: 0.0.82, newer than the documented version (0.0.81).

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout 012edecff6e92159e86ccc85686967b13e45a07a
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
