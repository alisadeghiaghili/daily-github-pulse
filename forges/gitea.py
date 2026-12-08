"""Compatibility re-export of the Gitea forge client.

.. deprecated::
    Import from ``daily_github_pulse.forges.gitea`` instead.
    This shim will be removed in v4.0.0.

Why this module exists
----------------------
The Gitea forge client moved into the installable ``daily_github_pulse``
package. This root-level shim keeps older ``from forges.gitea import
...`` imports working during the v3 → v4 transition. The root ``forges``
package's ``__init__`` emits a ``DeprecationWarning`` when first
imported, so importing this module through ``forges`` surfaces the
deprecation notice.

Re-exported name (identity-equal to the package original; pinned by
``tests/test_compat_shims.py``):

- ``GiteaClient`` — Gitea/Codeberg API client implementing
  ``ForgeClient``; registered under the forge name ``"gitea"`` and
  configurable via a ``base_url`` for self-hosted instances.
"""

from daily_github_pulse.forges.gitea import GiteaClient

__all__ = ["GiteaClient"]
