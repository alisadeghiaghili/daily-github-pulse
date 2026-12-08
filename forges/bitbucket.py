"""Compatibility re-export of the Bitbucket forge client.

.. deprecated::
    Import from ``daily_github_pulse.forges.bitbucket`` instead.
    This shim will be removed in v4.0.0.

Why this module exists
----------------------
The Bitbucket forge client moved into the installable
``daily_github_pulse`` package. This root-level shim keeps older
``from forges.bitbucket import ...`` imports working during the v3 → v4
transition. The root ``forges`` package's ``__init__`` emits a
``DeprecationWarning`` when first imported, so importing this module
through ``forges`` surfaces the deprecation notice.

Re-exported name (identity-equal to the package original; pinned by
``tests/test_compat_shims.py``):

- ``BitbucketClient`` — Bitbucket API client implementing
  ``ForgeClient``; registered under the forge name ``"bitbucket"``.
"""

from daily_github_pulse.forges.bitbucket import BitbucketClient

__all__ = ["BitbucketClient"]
