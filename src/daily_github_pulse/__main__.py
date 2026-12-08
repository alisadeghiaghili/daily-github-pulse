"""``python -m daily_github_pulse`` entry point.

Makes the package runnable as a module: it imports :func:`main` from
``daily_github_pulse.cli`` and invokes it when this file is executed as
``__main__``.  This is the same function the ``daily-github-pulse``
console script (declared in ``pyproject.toml``) targets, so
``python -m daily_github_pulse`` and ``daily-github-pulse`` behave
identically, including exit codes (``0`` success, ``1`` runtime
failure, ``2`` usage error).
"""

from daily_github_pulse.cli import main

if __name__ == "__main__":
    main()
