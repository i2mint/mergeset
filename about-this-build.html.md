# About this build

This documentation was built on **2026-12-22 16:48 UTC** from commit ff65b10 on branch main, for **mergeset 0.0.84** (from pyproject.toml).

#### WARNING
The documentation and the package may be misaligned:

- The documented version (0.0.84) is behind the latest release on PyPI (0.0.85): `pip install mergeset` gives newer code than these docs describe.

## Source

|                     |                                          |
|---------------------|------------------------------------------|
| Commit              | ff65b1013b4d6c4af12ce0f9b437c4d6333787d7 |
| Branch              | main                                     |
| Tags at this commit | none                                     |
| Working tree        | clean                                    |
| Remote              | https://github.com/i2mint/mergeset       |

## Continuous integration

|              |                                                                               |
|--------------|-------------------------------------------------------------------------------|
| Repository   | i2mint/mergeset                                                               |
| Run          | 51113469034                                                                   |
| Ref          | refs/heads/main                                                               |
| Event commit | ff65b1013b4d6c4af12ce0f9b437c4d6333787d7 (in the history of the built commit) |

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

Latest release: 0.0.85, newer than the documented version (0.0.84).

## Reproduce

```bash
git clone https://github.com/i2mint/mergeset && cd mergeset
git checkout ff65b1013b4d6c4af12ce0f9b437c4d6333787d7
pip install "epythet==0.2.26"
epythet quickstart . --ignore tests/ scrap/ examples/
```

The same data, for machines: build_info.json (schema version 1).
