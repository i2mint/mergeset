# About this build

This documentation was built on **2026-12-23 05:27 UTC** from commit 0de4864 on branch main, for **mergeset 0.0.92** (from pyproject.toml).

#### WARNING
The documentation and the package may be misaligned:

- The documented version (0.0.92) is behind the latest release on PyPI (0.0.93): `pip install mergeset` gives newer code than these docs describe.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | 0de48648ad357518692f4fb8aa12518956d232ee |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 51255738046                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | 0de48648ad357518692f4fb8aa12518956d232ee (in the history of the built commit) |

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

Latest release: 0.0.93, newer than the documented version (0.0.92).

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout 0de48648ad357518692f4fb8aa12518956d232ee
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
