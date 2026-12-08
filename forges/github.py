"""Compatibility re-export of the GitHub forge client.

.. deprecated::
    Import from ``daily_github_pulse.forges.github`` instead.
    This shim will be removed in v4.0.0.

Why this module exists
----------------------
The GitHub forge client moved into the installable ``daily_github_pulse``
package. This root-level shim keeps older ``from forges.github import
...`` imports working during the v3 → v4 transition. The root ``forges``
package's ``__init__`` emits a ``DeprecationWarning`` when first
imported, so importing this module through ``forges`` surfaces the
deprecation notice.

Re-exported names (identity-equal to the package originals):

- ``GitHubClient`` — GitHub Search API client implementing
  ``ForgeClient``; registered under the forge name ``"github"``.
- ``_get_headers`` — private helper building GitHub REST API headers
  with an optional Bearer token. Re-exported here only for backward
  compatibility with legacy callers; prefer the package's copy.
"""

from daily_github_pulse.forges.github import GitHubClient, _get_headers

__all__ = ["GitHubClient", "_get_headers"]
