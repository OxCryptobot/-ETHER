"""Utility scripts for @ETHER."""

try:  # hide every child console window on Windows
    from core import winhide as _winhide  # noqa: F401
except Exception:  # pragma: no cover
    pass
