"""Project knowledge: deterministic facts, registries and task context.

The package only depends on the Python standard library and is never imported by
``src/bookfriend``. See ``docs/project/README.md`` for the public contract.
"""

from __future__ import annotations

__all__ = ["GENERATOR", "SCHEMA_VERSION"]

SCHEMA_VERSION = 1
GENERATOR = {"name": "project-knowledge", "version": 1}
