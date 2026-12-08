"""Compatibility shim for rich_display → daily_github_pulse.display.rich.

.. deprecated::
    Import from ``daily_github_pulse.display.rich`` instead.
    This shim will be removed in v4.0.0.

Why this module exists
----------------------
The Rich-based terminal rendering moved into the installable
``daily_github_pulse`` package (``src/daily_github_pulse/display/rich.py``).
This root-level module is a backward-compatibility shim kept so older
``import rich_display`` / ``from rich_display import ...`` scripts keep
working during the v3 → v4 transition. Importing it emits a
``DeprecationWarning``; its re-exports are pinned by
``tests/test_compat_shims.py`` and it is planned for removal in v4.0.0.

What happens at import time
---------------------------
1. A ``DeprecationWarning`` is emitted (``stacklevel=2`` so the warning
   points at the caller).
2. ``sys.path`` bootstrapping: if the sibling ``src/`` directory exists
   and is not already on ``sys.path``, it is prepended so the in-tree
   ``daily_github_pulse`` package is importable without installation.
3. The names listed in ``__all__`` below are re-exported unchanged from
   ``daily_github_pulse.display.rich`` (identity-equal objects).

Re-exported names (see the package module for full documentation)
------------------------------------------------------------------
- ``RICH_AVAILABLE`` — ``bool``; ``True`` when the ``rich`` library is
  installed, ``False`` otherwise.
- ``console`` — the shared :class:`rich.console.Console` instance, or
  ``None`` when Rich is unavailable.
- ``format_velocity_markup(delta, velocity=None)`` — returns a Rich
  markup string for a star-delta/velocity badge (e.g.
  ``"[green]+500 ⭐  ~71.4/day[/green]"``); falls back gracefully when
  Rich is unavailable.
- ``make_ai_filter_progress()`` — returns a Rich ``Progress`` context
  manager for AI-filter progress display, or ``None`` when Rich is
  unavailable.
- ``print_developer_table(developers)`` — renders trending developers as
  a Rich table (plain-text fallback without Rich).
- ``print_header(since_days, mode="repos", wildcard=False)`` — prints a
  decorative header panel with version and auth status.
- ``print_repo_table(repos_by_category, snapshots)`` — renders each
  category of repositories as a Rich table with star-delta/velocity
  columns (plain-text fallback without Rich).
"""

from __future__ import annotations

import warnings as _warnings

_warnings.warn(
    "rich_display is deprecated; import from daily_github_pulse.display.rich instead.",
    DeprecationWarning,
    stacklevel=2,
)

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from daily_github_pulse.display.rich import (  # noqa: E402,F401
    RICH_AVAILABLE,
    console,
    format_velocity_markup,
    make_ai_filter_progress,
    print_developer_table,
    print_header,
    print_repo_table,
)

__all__ = [
    "RICH_AVAILABLE",
    "console",
    "format_velocity_markup",
    "make_ai_filter_progress",
    "print_developer_table",
    "print_header",
    "print_repo_table",
]
