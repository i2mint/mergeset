# About this build

This documentation was built on **2026-12-29 15:16 UTC** from commit 3b6633e on branch main, for **mergeset 0.0.106** (from pyproject.toml).

#### WARNING
The documentation and the package may be misaligned:

- The documented version (0.0.106) is behind the latest release on PyPI (0.0.107): `pip install mergeset` gives newer code than these docs describe.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | 3b6633e0def34d9a4886081aba37474e242cc1b2 |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 52549326346                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | 3b6633e0def34d9a4886081aba37474e242cc1b2 (in the history of the built commit) |

## Tools

|          |         |
|----------|---------|
| epythet  | 0.2.36  |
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

Latest release: 0.0.107, newer than the documented version (0.0.106).

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout 3b6633e0def34d9a4886081aba37474e242cc1b2
pip install "epythet==0.2.36"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
