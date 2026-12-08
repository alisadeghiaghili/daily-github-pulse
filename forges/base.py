"""Compatibility re-export of forge data models and the client ABC.

.. deprecated::
    Import from ``daily_github_pulse.forges.base`` instead.
    This shim will be removed in v4.0.0.

Why this module exists
----------------------
The forge data models and client ABC moved into the installable
``daily_github_pulse`` package. This root-level shim keeps older
``from forges.base import ...`` imports working during the v3 → v4
transition. The root ``forges`` package's ``__init__`` emits a
``DeprecationWarning`` when first imported, so importing this module
through ``forges`` surfaces the deprecation notice.

Re-exported names (identity-equal to the package originals; pinned by
``tests/test_compat_shims.py``):

- ``ForgeClient`` — abstract base class for forge API clients
  (``search_repos``, ``search_developers``, ``fetch_readme``,
  ``get_token_env_var``).
- ``ForgeRepo`` — frozen dataclass; normalized repository data across
  all forges.
- ``ForgeUser`` — frozen dataclass; normalized user/developer data.

Note: ``resolve_search_query`` exists in the package's ``base`` module
but is deliberately not re-exported here.
"""

from daily_github_pulse.forges.base import ForgeClient, ForgeRepo, ForgeUser

__all__ = ["ForgeClient", "ForgeRepo", "ForgeUser"]
