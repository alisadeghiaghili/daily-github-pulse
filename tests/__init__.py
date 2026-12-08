"""Marks the ``tests`` directory as a Python package.

Keeping it a package lets test modules import shared helpers by dotted
path and avoids name collisions between same-named modules in different
test files. It contains no tests itself.
"""