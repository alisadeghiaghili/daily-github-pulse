"""Compatibility shim re-exporting the package forge registry.

.. deprecated::
    Import from ``daily_github_pulse.forges`` instead.
    This shim will be removed in v4.0.0.

Why this package exists
-----------------------
The multi-forge client registry moved into the installable
``daily_github_pulse`` package (``src/daily_github_pulse/forges/``).
This root-level ``forges`` package is a backward-compatibility shim kept
so older ``import forges`` / ``from forges import ...`` scripts keep
working during the v3 → v4 transition. Importing it emits a
``DeprecationWarning``; its re-exports are pinned by
``tests/test_compat_shims.py`` and it is planned for removal in v4.0.0.

What happens at import time
---------------------------
1. A ``DeprecationWarning`` is emitted (``stacklevel=2`` so the warning
   points at the caller).
2. ``sys.path`` bootstrapping: if the repository's ``src/`` directory
   (the parent of this package's directory) exists and is not already on
   ``sys.path``, it is prepended so the in-tree ``daily_github_pulse``
   package is importable without installation.
3. The names listed in ``__all__`` below are re-exported unchanged from
   the package modules (identity-equal objects). The submodule shims
   ``forges.base``, ``forges.github``, ``forges.gitlab``,
   ``forges.gitea``, and ``forges.bitbucket`` mirror the same names per
   module.

Re-exported names (see the package modules for full documentation)
-------------------------------------------------------------------
Registry and factory (from ``daily_github_pulse.forges``):

- ``FORGE_REGISTRY`` — ``dict`` mapping forge name to ``ForgeClient``
  subclass; populated by the ``@register_forge`` decorator.
- ``DEFAULT_FORGE`` — ``str``; forge used when none is specified
  (``"github"``).
- ``register_forge(name)`` — decorator that registers a client class
  under ``name``.
- ``get_forge(name, token=None, **kwargs)`` — factory returning an
  initialized client for the given forge; raises ``ValueError`` for
  unknown names.
- ``list_forges()`` — sorted list of registered forge names.

Data models and ABC (from ``daily_github_pulse.forges.base``):

- ``ForgeRepo`` — frozen dataclass; normalized repository data across
  all forges.
- ``ForgeUser`` — frozen dataclass; normalized user/developer data.
- ``ForgeClient`` — abstract base class every forge client implements
  (``search_repos``, ``search_developers``, ``fetch_readme``,
  ``get_token_env_var``).

Concrete clients:

- ``GitHubClient`` — GitHub Search API client.
- ``GitLabClient`` — GitLab API client.
- ``GiteaClient`` — Gitea/Codeberg API client.
- ``BitbucketClient`` — Bitbucket API client.
"""

from __future__ import annotations

import warnings as _warnings

_warnings.warn(
    "Root 'forges' package is deprecated; import from daily_github_pulse.forges instead.",
    DeprecationWarning,
    stacklevel=2,
)

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from daily_github_pulse.forges import (  # noqa: E402,F401
    DEFAULT_FORGE,
    FORGE_REGISTRY,
    get_forge,
    list_forges,
    register_forge,
)
from daily_github_pulse.forges.base import (  # noqa: E402,F401
    ForgeClient,
    ForgeRepo,
    ForgeUser,
)
from daily_github_pulse.forges.github import GitHubClient  # noqa: E402,F401
from daily_github_pulse.forges.gitlab import GitLabClient  # noqa: E402,F401
from daily_github_pulse.forges.gitea import GiteaClient  # noqa: E402,F401
from daily_github_pulse.forges.bitbucket import BitbucketClient  # noqa: E402,F401

__all__ = [
    "DEFAULT_FORGE",
    "FORGE_REGISTRY",
    "ForgeClient",
    "ForgeRepo",
    "ForgeUser",
    "GitHubClient",
    "GitLabClient",
    "GiteaClient",
    "BitbucketClient",
    "get_forge",
    "list_forges",
    "register_forge",
]
