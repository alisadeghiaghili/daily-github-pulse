"""daily-github-pulse — multi-forge trending and star-velocity CLI.

Package root for ``daily-github-pulse``, a command-line tool that
discovers trending repositories and developers across GitHub, GitLab,
Gitea/Codeberg, and Bitbucket with real star-velocity analytics,
boolean search queries, wildcard expansion, optional LLM relevance
filtering, and rich/plain terminal or JSON/CSV export.

Architecture overview:

* ``daily_github_pulse.cli`` — the command-line entry point, wired to
  the ``daily-github-pulse`` console script via ``pyproject.toml``
  (also reachable as ``python -m daily_github_pulse``).
* ``daily_github_pulse.forges`` — per-platform API clients plus the
  ``ForgeRepo`` / ``ForgeUser`` data models and the forge registry
  (``get_forge``).
* ``daily_github_pulse.core`` — shared machinery: HTTP with retries and
  rate-limit handling, named look-back periods, boolean-query parsing,
  the validated ``SearchQuery``, star-velocity snapshots, and JSON/CSV
  export helpers.
* ``daily_github_pulse.ai`` — optional LLM-based relevance filtering.
* ``daily_github_pulse.display`` — rich (when installed) and plain-text
  terminal renderers.

Key exports:

* ``VERSION`` / ``__version__`` — the package version string (e.g.
  ``"3.2.3"``), used by ``cli.py`` for the ``--version`` flag.

Example:
    Print the installed version from Python::

        from daily_github_pulse import VERSION
        print(VERSION)
"""

from __future__ import annotations

__version__ = "3.2.3"
VERSION = __version__

__all__ = ["VERSION", "__version__"]
