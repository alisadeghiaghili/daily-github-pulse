"""Terminal display helpers for daily-github-pulse.

This package holds the presentation layer: it turns search results
(trending repositories and developers, represented either as legacy
GitHub API dicts or normalized ``ForgeRepo`` / ``ForgeUser`` objects)
plus star-velocity snapshot data into formatted terminal output.

Two interchangeable backends live here:

* :mod:`daily_github_pulse.display.rich` — the preferred backend. It
  renders tables, panels, terminal hyperlinks, and progress bars with
  the ``rich`` library when it is importable, and degrades to plain
  text internally when it is not. The module-level ``RICH_AVAILABLE``
  flag lets callers choose backends up front.
* :mod:`daily_github_pulse.display.plain` — dependency-free plain-text
  block formatters used when ``rich`` is unavailable (and reused by the
  Rich module as its own fallback path).

This ``__init__`` module intentionally performs no re-exports: callers
(for example ``daily_github_pulse.cli``) import the concrete functions
directly from the backend submodules, so a missing ``rich`` install
never breaks importing the package.
"""