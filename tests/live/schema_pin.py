"""H-2 (G1-07 hygiene batch): schema migration pin, registry-derived.

The migration registry is the ordered (version, migrate) tuple inside
backend/rental.py:ensure_rental_schema -- the single source the app
itself applies from. The expected maximum applied version is derived
from that registry at suite runtime instead of a hard-coded literal
(the old `versions.endswith(",32")` pins went stale at every new
migration: 33, 34, 35, ...). Pin strength is NOT reduced: the applied
set must equal exactly {1..registry_max} -- a missing, skipped or
extra version fails the check just as the literal pin did.
"""
import os
import re

_REGISTRY = os.path.join(os.path.dirname(__file__), "..", "..",
                         "backend", "rental.py")
_CACHE = None


def registry_max_version():
    global _CACHE
    if _CACHE is None:
        with open(_REGISTRY, encoding="utf-8") as fh:
            text = fh.read()
        start = text.index("def ensure_rental_schema")
        end = text.index("if version in applied:", start)
        versions = [int(v) for v in
                    re.findall(r"\((\d+),\s*(?:None|\w+)\)",
                               text[start:end])]
        if not versions or versions != list(range(1, len(versions) + 1)):
            raise RuntimeError(
                f"migration registry parse drift: {versions!r}")
        _CACHE = versions[-1]
    return _CACHE


def migrations_complete(applied_group_concat):
    """True iff the applied GROUP_CONCAT equals {1..registry_max}."""
    if not applied_group_concat:
        return False
    applied = [int(v) for v in str(applied_group_concat).split(",")]
    return applied == list(range(1, registry_max_version() + 1))
