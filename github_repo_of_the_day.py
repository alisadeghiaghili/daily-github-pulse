#!/usr/bin/env python3
"""Legacy entry point and public API façade for daily-github-pulse.

.. deprecated::
    Scheduled for removal in v4.0.0. New code should use::

        python -m daily_github_pulse
        daily-github-pulse

    and import from the ``daily_github_pulse`` package instead of from
    this module.

Why this module exists
----------------------
The real implementation lives in the installable ``daily_github_pulse``
package (``src/daily_github_pulse/``). This module is a compatibility
façade kept at the repository root so older imports, scripts, and tests
keep working during the v3 → v4 transition. Its re-exported names are
pinned by ``tests/test_compat_shims.py``, and it is planned for removal
in v4.0.0 together with that test file.

What happens at import time
---------------------------
1. ``sys.path`` bootstrapping: if the sibling ``src/`` directory exists
   and is not already on ``sys.path``, it is prepended so the in-tree
   ``daily_github_pulse`` package is importable without installation.
2. Optional ``.env`` loading: if ``python-dotenv`` is installed,
   ``load_dotenv()`` runs; the import is wrapped in ``try/except
   ImportError`` and silently skipped otherwise.
3. Re-export of the historical public names from the package (listed
   below), and reading of the ``GITHUB_TOKEN`` environment variable into
   the module-level ``GITHUB_TOKEN`` global used by :func:`get_headers`.

What it re-exports from ``daily_github_pulse``
----------------------------------------------
- ``VERSION`` — the package version string.
- ``ai.filter`` — ``AIFilterConfig``, ``apply_ai_filter``,
  ``fetch_readme_snippet``, ``is_repo_relevant``,
  ``load_ai_filter_config``, ``repo_identity``, plus the private
  ``_call_anthropic`` / ``_call_openai_compatible`` helpers.
- ``core.boolean`` — ``VALID_KEYWORD_OPS``, ``VALID_SEARCH_IN``,
  ``BoolNode``, ``Term``, ``_validate_search_in``,
  ``apply_wildcards_to_keywords``, ``build_keyword_qualifier``,
  ``expand_wildcards``, ``parse_boolean_query``.
- ``core.export`` — ``DEV_EXPORT_FIELDS``, ``EXPORT_FIELDS``,
  ``build_dev_export_row``, ``build_export_row``, ``export_csv``,
  ``export_json``, ``write_output``.
- ``core.periods`` — ``PERIOD_DAYS``, ``resolve_period``.
- ``core.velocity`` — ``SNAPSHOT_DIR``, ``SNAPSHOT_FILE``,
  ``daily_velocity``, ``elapsed_days``, ``load_snapshots``,
  ``save_snapshots``, ``star_delta``.
- ``display.plain`` — ``format_developer``, ``format_repo``,
  ``format_velocity``.
- ``display.rich`` (optional) — ``RICH_AVAILABLE``,
  ``make_ai_filter_progress``, ``print_developer_table``,
  ``print_header``, ``print_repo_table``. When ``rich`` is not
  installed, ``RICH_AVAILABLE`` is set to ``False`` and the function
  names fall back to ``None``.

Functions defined here (not forwarded)
--------------------------------------
- :func:`get_headers` — GitHub REST API headers with optional Bearer
  token.
- :func:`search_trending_repos` — GitHub-only repository search that
  returns raw API dicts.
- :func:`search_trending_developers` — GitHub-only user search that
  returns enriched raw API dicts.
- :func:`_build_arg_parser` and :func:`main` — legacy CLI entry points
  that forward to ``daily_github_pulse.cli``.

``if __name__ == "__main__"`` behavior
--------------------------------------
Running ``python github_repo_of_the_day.py`` calls :func:`main`, which
parses ``sys.argv`` once with the shared multi-forge parser and delegates
to ``daily_github_pulse.cli._run`` — the same code path as the supported
``python -m daily_github_pulse`` entry point.
"""

from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Union

import requests

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from daily_github_pulse import VERSION  # noqa: E402
from daily_github_pulse.ai.filter import (  # noqa: E402
    AIFilterConfig,
    apply_ai_filter,
    call_anthropic as _call_anthropic,
    call_openai_compatible as _call_openai_compatible,
    fetch_readme_snippet,
    is_repo_relevant,
    load_ai_filter_config,
    repo_identity,
)
from daily_github_pulse.core.boolean import (  # noqa: E402
    VALID_KEYWORD_OPS,
    VALID_SEARCH_IN,
    BoolNode,
    Term,
    _validate_search_in,
    apply_wildcards_to_keywords,
    build_keyword_qualifier,
    expand_wildcards,
    parse_boolean_query,
)
from daily_github_pulse.core.export import (  # noqa: E402
    DEV_EXPORT_FIELDS,
    EXPORT_FIELDS,
    build_dev_export_row,
    build_export_row,
    export_csv,
    export_json,
    write_output,
)
from daily_github_pulse.core.periods import PERIOD_DAYS, resolve_period  # noqa: E402
from daily_github_pulse.core.velocity import (  # noqa: E402
    SNAPSHOT_DIR,
    SNAPSHOT_FILE,
    daily_velocity,
    elapsed_days,
    load_snapshots,
    save_snapshots,
    star_delta,
)
from daily_github_pulse.display.plain import (  # noqa: E402
    format_developer,
    format_repo,
    format_velocity,
)

try:
    from daily_github_pulse.display.rich import (  # noqa: E402
        RICH_AVAILABLE,
        make_ai_filter_progress,
        print_developer_table,
        print_header,
        print_repo_table,
    )
except ImportError:
    RICH_AVAILABLE = False
    print_header = None  # type: ignore[assignment]
    print_repo_table = None  # type: ignore[assignment]
    print_developer_table = None  # type: ignore[assignment]
    make_ai_filter_progress = None  # type: ignore[assignment]

GITHUB_TOKEN: str | None = os.getenv("GITHUB_TOKEN")


def get_headers() -> dict:
    """Build HTTP headers for the GitHub REST API.

    Always sets ``Accept: application/vnd.github+json``. When the
    module-level ``GITHUB_TOKEN`` global is truthy — populated from the
    ``GITHUB_TOKEN`` environment variable at import time, or updated by
    :func:`main` from the ``--token`` CLI option — an ``Authorization:
    Bearer <token>`` header is added.

    Returns:
        A ``dict`` of HTTP headers: ``Accept`` always, plus
        ``Authorization`` when a token is available.

    Example:
        >>> get_headers()  # without a token
        {'Accept': 'application/vnd.github+json'}
    """
    headers = {"Accept": "application/vnd.github+json"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return headers


def search_trending_repos(
    language: str | None = None,
    since_days: int = 1,
    top_n: int = 10,
    keyword: str | None = None,
    keywords: list[str] | None = None,
    keyword_op: str = "AND",
    keyword_not: list[str] | None = None,
    search_in: str = "name,description",
    bool_query: Union[Term, BoolNode, None] = None,
) -> dict:
    """
    Query the GitHub Search API and return top repositories by category.

    This is a GitHub-only legacy helper owned by the façade: it returns
    raw GitHub API dicts (not normalized ``ForgeRepo`` objects), matching
    the historical behaviour of this module.

    Behavior
    --------
    Two repository-search queries are built against
    ``https://api.github.com/search/repositories`` with
    ``sort=stars``, ``order=desc``, ``per_page=top_n``, and a 15 s
    timeout. The cutoff date is
    ``(date.today() - timedelta(days=since_days))``. Results are
    deduplicated across the two categories by repository ``id`` (first
    category wins). The category labels depend on the keyword mode:

    - With any keyword input (``keyword``, ``keywords``, or
      ``bool_query``): ``"New & Relevant"``
      (``created:>={since} stars:>50``) and ``"Active & Relevant"``
      (``pushed:>={since} stars:>500``), each suffixed with the keyword
      qualifier.
    - Without keywords: ``"New Today"`` (``created:>={since}
      stars:>10``) and ``"Active Giants"`` (``pushed:>={since}
      stars:>1000``).

    ``keyword``, ``keywords``, and ``bool_query`` are mutually exclusive:
    at most one may be provided. ``language``, when given, is appended
    to both queries as a ``language:<lang>`` qualifier.

    Args:
        language: Language filter (e.g. ``"python"``).
        since_days: Days to look back for the ``created:``/``pushed:``
            cutoffs.
        top_n: Max results per category (sent as ``per_page``).
        keyword: Single keyword string (legacy path).
        keywords: List of keyword terms for boolean search.
        keyword_op: Connector for ``keywords``: ``"AND"`` or ``"OR"``.
        keyword_not: Exclusion terms for the ``keywords`` path.
        search_in: Comma-separated search scope; valid tokens are
            ``name``, ``description``, ``readme``.
        bool_query: Pre-parsed AST from ``parse_boolean_query()``.

    Returns:
        ``dict`` mapping category label to a list of raw GitHub
        repository dicts, in query order.

    Raises:
        ValueError: If more than one keyword input mode is active, if
            ``search_in`` names no fields or contains invalid tokens, or
            if ``keyword_op`` is not ``"AND"``/``"OR"`` (via
            ``build_keyword_qualifier``).
        requests.HTTPError: If either search request returns an HTTP
            error status (``raise_for_status()``).

    Example:
        >>> repos = search_trending_repos(language="python", since_days=7)
        >>> sorted(repos)
        ['Active Giants', 'New Today']
    """
    active_modes = sum(
        [
            keyword is not None,
            bool(keywords),
            bool_query is not None,
        ]
    )
    if active_modes > 1:
        raise ValueError(
            "'keyword', 'keywords', and 'bool_query' are mutually exclusive."
        )

    _validate_search_in(search_in)
    since_date = (date.today() - timedelta(days=since_days)).isoformat()

    if bool_query is not None:
        keyword_qualifier = " " + build_keyword_qualifier(
            bool_query, search_in=search_in
        )
        is_search_mode = True
    elif keywords is not None:
        keyword_qualifier = (
            " "
            + build_keyword_qualifier(
                keywords,
                keyword_op=keyword_op,
                keyword_not=keyword_not or [],
                search_in=search_in,
            )
            if keywords
            else ""
        )
        is_search_mode = bool(keywords)
    else:
        keyword_qualifier = f' "{keyword}" in:{search_in}' if keyword else ""
        is_search_mode = bool(keyword)

    if is_search_mode:
        queries = {
            "New & Relevant": f"created:>={since_date} stars:>50{keyword_qualifier}",
            "Active & Relevant": f"pushed:>={since_date} stars:>500{keyword_qualifier}",
        }
    else:
        queries = {
            "New Today": f"created:>={since_date} stars:>10",
            "Active Giants": f"pushed:>={since_date} stars:>1000",
        }

    if language:
        queries = {k: v + f" language:{language}" for k, v in queries.items()}

    results: dict = {}
    seen_ids: set = set()

    for label, query in queries.items():
        resp = requests.get(
            "https://api.github.com/search/repositories",
            headers=get_headers(),
            params={
                "q": query,
                "sort": "stars",
                "order": "desc",
                "per_page": top_n,
            },
            timeout=15,
        )
        resp.raise_for_status()
        items = resp.json().get("items", [])
        unique = [r for r in items if r["id"] not in seen_ids]
        seen_ids.update(r["id"] for r in unique)
        results[label] = unique

    return results


def search_trending_developers(
    language: str | None = None,
    since_days: int = 1,
    top_n: int = 10,
) -> list[dict]:
    """
    Query the GitHub Search API and return top active developers.

    This is a GitHub-only legacy helper owned by the façade: it returns
    raw GitHub API dicts (not normalized ``ForgeUser`` objects).

    Behavior
    --------
    Two user-search queries are built against
    ``https://api.github.com/search/users`` with ``sort=followers``,
    ``order=desc``, ``per_page=top_n``, and a 15 s timeout:

    1. ``created:>={since} repos:>0 followers:>0`` — recently active
       users with at least one repo and one follower.
    2. ``followers:>100`` — high-follower users.

    Results are deduplicated by ``login`` and capped at ``top_n``. Each
    selected user is then enriched with a ``GET
    https://api.github.com/users/{login}`` detail call; if that detail
    request fails with a ``requests.RequestException``, the raw
    search-result dict is kept instead. ``language``, when given, is
    appended to both queries as a ``language:<lang>`` qualifier.

    Args:
        language: Optional language qualifier.
        since_days: Look-back window in days for the first query.
        top_n: Max developers to return.

    Returns:
        List of enriched GitHub user dicts (full ``/users/{login}``
        payloads where the detail call succeeded), at most ``top_n``
        entries.

    Raises:
        requests.HTTPError: If a user-search request returns an HTTP
            error status (``raise_for_status()``). Detail-request
            failures are swallowed and fall back to the un-enriched
            search dict.

    Example:
        >>> devs = search_trending_developers(language="python", top_n=5)
        >>> len(devs) <= 5
        True
    """
    since_date = (date.today() - timedelta(days=since_days)).isoformat()
    lang_qualifier = f" language:{language}" if language else ""

    queries = [
        f"created:>={since_date} repos:>0 followers:>0{lang_qualifier}",
        f"followers:>100{lang_qualifier}",
    ]

    seen_logins: set = set()
    raw_users: list[dict] = []

    for query in queries:
        if len(raw_users) >= top_n:
            break
        resp = requests.get(
            "https://api.github.com/search/users",
            headers=get_headers(),
            params={
                "q": query,
                "sort": "followers",
                "order": "desc",
                "per_page": top_n,
            },
            timeout=15,
        )
        resp.raise_for_status()
        for user in resp.json().get("items", []):
            if user["login"] not in seen_logins:
                seen_logins.add(user["login"])
                raw_users.append(user)
            if len(raw_users) >= top_n:
                break

    enriched: list[dict] = []
    for user in raw_users[:top_n]:
        try:
            detail_resp = requests.get(
                f"https://api.github.com/users/{user['login']}",
                headers=get_headers(),
                timeout=15,
            )
            detail_resp.raise_for_status()
            enriched.append(detail_resp.json())
        except requests.RequestException:
            enriched.append(user)

    return enriched


def _build_arg_parser():
    """Build the legacy CLI argument parser.

    Despite the historical "GitHub-only" name, this forwards to
    :func:`daily_github_pulse.cli._build_arg_parser`, which builds the
    current multi-forge parser (``--forge``, ``--gitea-url``,
    ``--period``, boolean-search options, AI-filter options, etc.), so
    the legacy entry point exposes the same options as the supported
    CLI.

    Returns:
        The configured :class:`argparse.ArgumentParser` instance.
    """
    from daily_github_pulse.cli import _build_arg_parser as _pulse_parser

    # Reuse the multi-forge parser surface for the legacy entry as well.
    return _pulse_parser()


def main() -> None:
    """Run the multi-forge CLI (shared implementation).

    Parses ``sys.argv`` exactly once with the parser built by
    :func:`_build_arg_parser` and forwards the namespace to
    :func:`daily_github_pulse.cli._run` — the pre-parse exists solely to
    keep this module's legacy ``GITHUB_TOKEN`` global in sync for library
    callers; the CLI itself no longer re-parses.

    When ``--token`` is provided, both the module-level ``GITHUB_TOKEN``
    global and the ``GITHUB_TOKEN`` environment variable are updated
    before delegation, so subsequent :func:`get_headers` calls (and any
    code reading the environment) see the token.

    This is the function invoked by the ``if __name__ == "__main__"``
    guard, so ``python github_repo_of_the_day.py`` behaves like the
    supported ``python -m daily_github_pulse`` entry point.

    Returns:
        ``None``. The CLI runs to completion inside
        ``daily_github_pulse.cli._run``.
    """
    global GITHUB_TOKEN  # noqa: PLW0603

    from daily_github_pulse import cli as _cli

    parser = _build_arg_parser()
    args = parser.parse_args()
    if args.token:
        GITHUB_TOKEN = args.token
        os.environ["GITHUB_TOKEN"] = args.token

    _cli._run(args, parser)


if __name__ == "__main__":
    main()
