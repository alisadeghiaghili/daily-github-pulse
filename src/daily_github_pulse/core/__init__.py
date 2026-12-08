"""
core — Shared, forge-agnostic domain logic for daily-github-pulse.

This package sits between the command-line interface
(:mod:`daily_github_pulse.cli`), the forge clients
(:mod:`daily_github_pulse.forges`), and the display layer
(:mod:`daily_github_pulse.display`). It owns the pieces every forge
needs in the same way:

* :mod:`~daily_github_pulse.core.boolean` — Boolean query parsing
  (``AND``/``OR``/``NOT``/parentheses), ``?``/``*`` wildcard expansion,
  GitHub qualifier serialisation, and client-side matching for forges
  without native qualifier support.
* :mod:`~daily_github_pulse.core.export` — Flat row builders and
  JSON/CSV serialisation for ``--export-json`` / ``--export-csv``.
* :mod:`~daily_github_pulse.core.http` — Authenticated session creation
  and rate-limit-aware JSON requests shared by every forge client.
* :mod:`~daily_github_pulse.core.periods` — The named ``--period``
  look-back windows (``day``/``week``/``month``) and their resolution.
* :mod:`~daily_github_pulse.core.query` — The frozen, validated
  :class:`~daily_github_pulse.core.query.SearchQuery` request model.
* :mod:`~daily_github_pulse.core.velocity` — Star-count snapshots on
  disk plus time-normalised growth metrics.

The names re-exported below form the public API of the core layer;
:data:`__all__` lists exactly what
``from daily_github_pulse.core import ...`` provides. Note that
:func:`~daily_github_pulse.core.boolean.repo_matches_query`,
:func:`~daily_github_pulse.core.boolean.evaluate_bool_node`, and
:func:`~daily_github_pulse.core.boolean.matches_query_list` are public
module-level helpers that forge clients import directly from
:mod:`daily_github_pulse.core.boolean` rather than through this
package.
"""

from daily_github_pulse.core.boolean import (
    BoolNode,
    Term,
    apply_wildcards_to_keywords,
    build_keyword_qualifier,
    expand_wildcards,
    parse_boolean_query,
)
from daily_github_pulse.core.export import (
    DEV_EXPORT_FIELDS,
    EXPORT_FIELDS,
    build_dev_export_row,
    build_export_row,
    build_forge_dev_export_row,
    build_forge_export_row,
    export_csv,
    export_json,
    write_output,
)
from daily_github_pulse.core.http import (
    HttpError,
    RateLimitError,
    get_json,
    open_session,
)
from daily_github_pulse.core.periods import PERIOD_DAYS, resolve_period
from daily_github_pulse.core.query import SearchQuery
from daily_github_pulse.core.velocity import (
    SNAPSHOT_DIR,
    SNAPSHOT_FILE,
    daily_velocity,
    elapsed_days,
    load_snapshots,
    prune_snapshots,
    save_snapshots,
    star_delta,
)

__all__ = [
    "BoolNode",
    "Term",
    "HttpError",
    "RateLimitError",
    "SearchQuery",
    "PERIOD_DAYS",
    "SNAPSHOT_DIR",
    "SNAPSHOT_FILE",
    "EXPORT_FIELDS",
    "DEV_EXPORT_FIELDS",
    "apply_wildcards_to_keywords",
    "build_keyword_qualifier",
    "build_export_row",
    "build_dev_export_row",
    "build_forge_export_row",
    "build_forge_dev_export_row",
    "daily_velocity",
    "elapsed_days",
    "expand_wildcards",
    "export_csv",
    "export_json",
    "get_json",
    "load_snapshots",
    "open_session",
    "parse_boolean_query",
    "prune_snapshots",
    "resolve_period",
    "save_snapshots",
    "star_delta",
    "write_output",
]
