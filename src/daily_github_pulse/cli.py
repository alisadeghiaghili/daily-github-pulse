"""Command-line interface for multi-forge trending search and display.

This module is the user-facing entry point of the package:
``pyproject.toml`` wires the ``daily-github-pulse`` console script to
:func:`main`, and ``python -m daily_github_pulse`` reaches the same
function through ``daily_github_pulse.__main__``.

It builds the argparse command line, resolves the look-back period,
dispatches repository or developer searches to one or more forge
clients (GitHub, GitLab, Gitea/Codeberg, Bitbucket) — concurrently for
multi-forge runs — applies optional boolean-query, wildcard, and AI
relevance filtering, renders results as rich or plain text or as
JSON/CSV, and persists star-count snapshots for velocity tracking.

Key exports (see ``__all__``): :func:`main`, the multi-forge search and
merge helpers (:func:`search_multi_forge`,
:func:`search_multi_forge_developers`, :func:`merge_forge_results`),
and the plain-text formatters re-exported from ``display.plain``.
"""

from __future__ import annotations

import argparse
import os
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import NoReturn

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from daily_github_pulse import VERSION
from daily_github_pulse.ai.filter import apply_ai_filter, load_ai_filter_config
from daily_github_pulse.core.boolean import (
    apply_wildcards_to_keywords,
    parse_boolean_query,
)
from daily_github_pulse.core.export import (
    DEV_EXPORT_FIELDS,
    EXPORT_FIELDS,
    build_export_row,
    build_forge_dev_export_row,
    build_forge_export_row,
    export_csv,
    export_json,
    write_output,
)
from daily_github_pulse.core.http import HttpError, RateLimitError
from daily_github_pulse.core.periods import PERIOD_DAYS, resolve_period
from daily_github_pulse.core.query import SearchQuery
from daily_github_pulse.core.velocity import (
    SNAPSHOT_FILE,
    load_snapshots,
    save_snapshots,
)

try:
    from daily_github_pulse.display.rich import (
        RICH_AVAILABLE,
        print_developer_table,
        print_header,
        print_repo_table,
    )
except ImportError:
    RICH_AVAILABLE = False
    print_header = None  # type: ignore[assignment]
    print_repo_table = None  # type: ignore[assignment]
    print_developer_table = None  # type: ignore[assignment]

from daily_github_pulse.display.plain import (  # noqa: E402
    format_forge_repo,
    format_forge_user,
    format_repo,
    format_velocity,
)

__all__ = [
    "format_forge_repo",
    "format_forge_user",
    "format_repo",
    "format_velocity",
    "merge_forge_results",
    "search_multi_forge",
    "search_multi_forge_developers",
    "main",
]


def _harden_streams() -> None:
    """Make stdout/stderr safe for piped/redirected output on Windows.

    When stdout is not an interactive console, Python falls back to the
    locale code page (cp1252/cp1256 on many Windows installs), which
    cannot encode the emoji and box-drawing characters this tool prints
    (🔍 ⭐ Δ ╭ …).  Forcing UTF-8 keeps pipes and redirects byte-exact
    (``-o json | jq`` and friends expect UTF-8 anyway) and leaves
    interactive consoles untouched — they write through the Windows
    console API regardless of encoding.  Streams without ``reconfigure``
    (e.g. captured test doubles) are skipped silently.

    Called at the start of both :func:`main` and :func:`_run`.

    Returns:
        None. This function never raises: ``reconfigure`` failures
        (``ValueError`` / ``OSError``) and streams lacking the method
        are ignored.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _fail_forge_search(forge_name: str, exc: BaseException) -> NoReturn:
    """Report a single-forge search failure cleanly and exit 1.

    Prints a one-line ``✗`` error to stderr — appending a retry hint
    when the exception carries a truthy ``retry_after`` attribute (as
    :class:`~daily_github_pulse.core.http.RateLimitError` does) — then
    terminates the process.  Replaces the raw traceback that
    ``RateLimitError`` / ``HttpError`` / transport errors used to
    produce (a v2.x regression: the old monolith wrapped its search in
    try/except and exited with ``SystemExit(1)``).

    Args:
        forge_name: Forge identifier shown in the error message, e.g.
            ``"github"``.
        exc: The exception raised by the forge client's search call
            (typically ``RateLimitError``, ``HttpError``, or a
            ``requests.RequestException``).

    Raises:
        SystemExit: Always, with exit code ``1``.

    Examples:
        ``_fail_forge_search("gitea", exc)`` where ``exc`` is a
        ``RateLimitError`` with ``retry_after=60`` prints a single
        ``✗  gitea search failed: <exc>  Retry after 60s, or
        authenticate with a token.`` line to stderr, then exits with
        status ``1``.
    """
    hint = ""
    retry_after = getattr(exc, "retry_after", None)
    if retry_after:
        hint = f"  Retry after {retry_after}s, or authenticate with a token."
    print(f"  ✗  {forge_name} search failed: {exc}{hint}", file=sys.stderr)
    sys.exit(1)


def _gitea_client_kwargs(forge_name: str, gitea_url: str | None) -> dict:
    """Build forge-client kwargs, wiring a custom Gitea base URL.

    ``--gitea-url`` must reach every client-construction site — the
    multi-forge fan-out and both single-forge branches (R6-1) — and the
    ``f"{url}/api/v1"`` construction used to be repeated by hand in all
    four places (round-7 dedup). Only the Gitea client accepts
    ``base_url``.

    Args:
        forge_name: Forge identifier, e.g. ``"gitea"``.
        gitea_url: Raw ``--gitea-url`` value, or ``None``.

    Returns:
        ``{"base_url": "<gitea_url>/api/v1"}`` when searching Gitea
        with a custom URL; ``{}`` otherwise.
    """
    if forge_name == "gitea" and gitea_url:
        return {"base_url": f"{gitea_url.rstrip('/')}/api/v1"}
    return {}


def search_multi_forge(
    forge_names: list[str],
    language: str | None = None,
    since_days: int = 1,
    top_n: int = 10,
    keyword: str | None = None,
    keywords: list[str] | None = None,
    keyword_op: str = "AND",
    keyword_not: list[str] | None = None,
    search_in: str = "name,description",
    bool_query: object | None = None,
    gitea_url: str | None = None,
    workers: int = 4,
    query: SearchQuery | None = None,
) -> dict[str, dict]:
    """Search repositories on multiple forges concurrently.

    Fans one forge-client search out per name in *forge_names* across a
    ``ThreadPoolExecutor`` (at most ``min(workers, len(forge_names))``
    threads) and collects each forge's ``{category: [ForgeRepo, ...]}``
    mapping as its future completes.

    When a validated ``SearchQuery`` is supplied via *query* (the
    preferred path — the CLI always uses it), it is forwarded to each
    forge client as-is. The legacy keyword arguments exist for external
    callers only and are re-normalised inside each client.

    Per-forge failures never abort the run: ``RateLimitError`` and any
    other exception are caught, reported as ``⚠`` warnings on stderr,
    and the remaining forges still contribute results. If every forge
    fails, a ``✗  All forge searches failed.`` notice is printed and an
    empty mapping is returned; the caller decides whether that is fatal.

    Args:
        forge_names: Forge identifiers to search, e.g. ``["github",
            "gitlab"]``. Valid names: ``github``, ``gitlab``, ``gitea``,
            ``bitbucket`` (anything else raises ``ValueError`` inside
            the worker, which is downgraded to a warning).
        language: Optional language filter, e.g. ``"python"``
            (default ``None``). Legacy path only.
        since_days: Look-back window in days (default ``1``). Legacy
            path only.
        top_n: Maximum results per category (default ``10``). Legacy
            path only.
        keyword: Single legacy keyword filter (default ``None``).
        keywords: List of keyword terms combined via *keyword_op*
            (default ``None``). Legacy path only.
        keyword_op: Boolean operator for *keywords*: ``"AND"`` or
            ``"OR"`` (default ``"AND"``). Legacy path only.
        keyword_not: Terms to exclude from the *keywords* search
            (default ``None``). Legacy path only.
        search_in: Comma-separated search fields — ``name``,
            ``description``, ``readme`` (default ``"name,description"``).
            Legacy path only.
        bool_query: Pre-parsed boolean query AST (from
            :func:`~daily_github_pulse.core.boolean.parse_boolean_query`)
            or ``None`` (default). Legacy path only.
        gitea_url: Optional base URL of a custom Gitea instance (e.g.
            ``"https://codeberg.org"``); the Gitea client is built with
            ``base_url=<gitea_url>/api/v1``. Ignored for other forges
            and when ``None`` (default).
        workers: Maximum number of concurrent search threads (default
            ``4``); effectively ``min(workers, len(forge_names))``.
        query: Validated :class:`SearchQuery` forwarded to each client
            as-is; when given, all legacy keyword arguments are ignored
            (default ``None``).

    Returns:
        ``dict[str, dict]`` mapping each successfully searched forge
        name to its ``{category: [ForgeRepo, ...]}`` result mapping.
        Empty when every forge search failed.

    Raises:
        ValueError: If *forge_names* is empty — ``ThreadPoolExecutor``
            would be created with ``max_workers=0``. Forge-level
            errors (unknown names, HTTP/transport failures) are caught
            per future and never propagate.

    Examples:
        Query GitHub and GitLab for Python repos, five per category::

            results = search_multi_forge(
                ["github", "gitlab"], language="python", top_n=5
            )

        Each value of *results* is that forge's category mapping, e.g.
        ``{"Trending": [ForgeRepo(...), ...]}``.
    """
    from daily_github_pulse.forges import get_forge

    def _search_one(forge_name: str) -> tuple[str, dict]:
        """Search one forge and return ``(forge_name, results)``.

        Builds the forge client — adding ``base_url=<gitea_url>/api/v1``
        when *forge_name* is ``"gitea"`` and a custom *gitea_url* was
        given — then calls ``search_repos`` with the validated *query*
        when present, otherwise with the legacy keyword arguments
        (``language``, ``since_days``, ``top_n``, ``keyword``,
        ``keywords``, ``keyword_op``, ``keyword_not``, ``search_in``,
        ``bool_query``), which each client re-normalises.

        Args:
            forge_name: Forge identifier, e.g. ``"github"``.

        Returns:
            Tuple of the forge name and its ``{category:
            [ForgeRepo, ...]}`` result mapping.

        Raises:
            Exception: Anything the registry or client raises (unknown
                forge name, HTTP/transport errors); the caller catches
                it per future and downgrades it to a stderr warning.
        """
        client = get_forge(
            forge_name, **_gitea_client_kwargs(forge_name, gitea_url)
        )
        if query is not None:
            results = client.search_repos(query=query)
        else:
            results = client.search_repos(
                language=language,
                since_days=since_days,
                top_n=top_n,
                keyword=keyword,
                keywords=keywords,
                keyword_op=keyword_op,
                keyword_not=keyword_not,
                search_in=search_in,
                bool_query=bool_query,
            )
        return forge_name, results

    all_results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=min(workers, len(forge_names))) as pool:
        futures = {pool.submit(_search_one, name): name for name in forge_names}
        for future in as_completed(futures):
            forge_name = futures[future]
            try:
                _, results = future.result()
                all_results[forge_name] = results
            except RateLimitError as exc:
                hint = (
                    f"  Retry after {exc.retry_after}s." if exc.retry_after else ""
                )
                print(
                    f"  ⚠  {forge_name} search failed: {exc}{hint}",
                    file=sys.stderr,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"  ⚠  {forge_name} search failed: {exc}", file=sys.stderr)

    if not all_results:
        print("  ✗  All forge searches failed.", file=sys.stderr)

    return all_results


def merge_forge_results(multi_results: dict[str, dict], top_n: int = 10) -> list:
    """Merge per-forge results into a single ranked list of repositories.

    Flattens every ``{category: [ForgeRepo, ...]}`` mapping from all
    forges into one list, sorts the combined repositories by star count
    in descending order, and keeps the top *top_n*.

    Args:
        multi_results: Mapping of forge name to that forge's category
            mappings, as returned by :func:`search_multi_forge`.
        top_n: Maximum number of repositories to keep (default ``10``).

    Returns:
        Up to *top_n* repositories ordered by descending ``stars``; an
        empty list when *multi_results* contains no repositories.

    Examples:
        Merge two forges' trending lists down to five repos::

            merged = merge_forge_results(
                {"github": github_results, "gitlab": gitlab_results},
                top_n=5,
            )
    """
    all_repos = []
    for categories in multi_results.values():
        for repos in categories.values():
            all_repos.extend(repos)
    all_repos.sort(key=lambda r: r.stars, reverse=True)
    return all_repos[:top_n]


def search_multi_forge_developers(
    forge_names: list[str],
    language: str | None = None,
    since_days: int = 1,
    top_n: int = 10,
    gitea_url: str | None = None,
    workers: int = 4,
) -> list:
    """Search trending developers across multiple forges concurrently.

    Fans one ``search_developers`` call out per name in *forge_names*
    across a ``ThreadPoolExecutor`` (at most
    ``min(workers, len(forge_names))`` threads), concatenates every
    forge's ``list[ForgeUser]`` as its future completes, then sorts the
    combined users by follower count in descending order.

    Per-forge failures never abort the run: any exception is caught and
    reported as a ``⚠`` warning on stderr while the remaining forges
    still contribute users. If every forge fails, a
    ``✗  All forge developer searches failed.`` notice is printed (the
    CLI additionally exits 1 on that condition — see
    :func:`_search_multi_forge_developers_detailed`).

    Args:
        forge_names: Forge identifiers to search, e.g. ``["github",
            "gitlab"]``. Valid names: ``github``, ``gitlab``, ``gitea``,
            ``bitbucket`` (an unknown name raises ``ValueError`` inside
            the worker, which is downgraded to a warning).
        language: Optional language filter, e.g. ``"python"``
            (default ``None``).
        since_days: Look-back window in days (default ``1``).
        top_n: Maximum number of developers to return (default
            ``10``); also caps each forge's per-search result count.
        gitea_url: Optional base URL of a custom Gitea instance (e.g.
            ``"https://codeberg.org"``); the Gitea client is built with
            ``base_url=<gitea_url>/api/v1``. Ignored for other forges
            and when ``None`` (default).
        workers: Maximum number of concurrent search threads (default
            ``4``); effectively ``min(workers, len(forge_names))``.

    Returns:
        Up to *top_n* :class:`~daily_github_pulse.forges.base.ForgeUser`
        objects ordered by descending ``followers``; empty when every
        forge search failed.

    Raises:
        ValueError: If *forge_names* is empty — ``ThreadPoolExecutor``
            would be created with ``max_workers=0``. Forge-level errors
            are caught per future and never propagate.

    Examples:
        Rank the top 20 Python developers on GitHub and GitLab::

            users = search_multi_forge_developers(
                ["github", "gitlab"], language="python", top_n=20
            )
    """
    users, failed = _search_multi_forge_developers_detailed(
        forge_names,
        language=language,
        since_days=since_days,
        top_n=top_n,
        gitea_url=gitea_url,
        workers=workers,
    )
    if failed == len(forge_names):
        print("  ✗  All forge developer searches failed.", file=sys.stderr)
    return users


def _search_multi_forge_developers_detailed(
    forge_names: list[str],
    language: str | None = None,
    since_days: int = 1,
    top_n: int = 10,
    gitea_url: str | None = None,
    workers: int = 4,
) -> tuple[list, int]:
    """Fan out developer searches; return ``(users, failed_forge_count)``.

    Internal detail behind :func:`search_multi_forge_developers`. The
    failure count lets the CLI distinguish *every forge failed* (fatal,
    exit 1 — mirroring the repository path's all-failures handling) from
    *a forge legitimately returned no users* (Bitbucket has no user
    search at all), which an empty list alone cannot express. This is
    the round-7 gap: multi-forge ``--developers`` total failure used to
    exit 0, the R6-2 bug class resurfaced in the developers path.

    Args:
        forge_names: Forge identifiers to search.
        language: Optional language filter (forwarded to each client).
        since_days: Look-back window in days.
        top_n: Maximum developers to return overall and per forge.
        gitea_url: Custom Gitea base URL for the Gitea client.
        workers: Maximum concurrent search threads.

    Returns:
        Tuple of the merged ``list[ForgeUser]`` (sorted by followers,
        truncated to *top_n*) and the number of forges whose search
        raised an exception.
    """
    from daily_github_pulse.forges import get_forge

    def _search_one(forge_name: str) -> tuple[str, list]:
        """Search one forge's developers and tag the result.

        Args:
            forge_name: Forge identifier, e.g. ``"github"``.

        Returns:
            Tuple of the forge name and its ``list[ForgeUser]`` results.

        Raises:
            Exception: Anything the registry or client raises (unknown
                forge name, HTTP/transport errors); the caller catches
                it per future and downgrades it to a stderr warning.
        """
        client = get_forge(
            forge_name, **_gitea_client_kwargs(forge_name, gitea_url)
        )
        results = client.search_developers(
            language=language,
            since_days=since_days,
            top_n=top_n,
        )
        return forge_name, results

    all_users = []
    failed = 0
    with ThreadPoolExecutor(max_workers=min(workers, len(forge_names))) as pool:
        futures = {pool.submit(_search_one, name): name for name in forge_names}
        for future in as_completed(futures):
            forge_name = futures[future]
            try:
                _, users = future.result()
                all_users.extend(users)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"  ⚠  {forge_name} developer search failed: {exc}", file=sys.stderr)

    all_users.sort(key=lambda u: u.followers, reverse=True)
    return all_users[:top_n], failed


def _build_arg_parser() -> argparse.ArgumentParser:
    """Build the argparse parser for the daily-github-pulse CLI.

    Configures ``prog="daily_github_pulse"`` plus the program
    description and every supported flag.  Flag groups:

    * Forge selection: ``--forge`` (comma-separated, default
      ``github``), ``--gitea-url``, ``--developers``.
    * Look-back window: ``-d/--days`` (default ``1``) and
      ``-p/--period`` (``day`` / ``week`` / ``month``, overrides
      ``--days``).
    * Filtering: ``-l/--language``, ``-k/--keyword``, ``--keywords``,
      ``--keyword-op`` (``AND`` / ``OR``), ``--keyword-not``,
      ``--search-in``, ``--bool-query``, ``--wildcard``, and the AI
      family ``--ai-filter``, ``--ai-filter-query``,
      ``--ai-filter-fallback`` (``fail`` / ``passthrough``).
    * Hidden authentication: ``--token``, ``--gitlab-token``,
      ``--gitea-token`` — suppressed from ``--help`` (see commit
      4ad0a48); each is deprecated in favour of the matching
      ``GITHUB_TOKEN`` / ``GITLAB_TOKEN`` / ``GITEA_TOKEN``
      environment variable.
    * Output and state: ``-o/--output`` (``text`` / ``json`` / ``csv``,
      default ``text``), ``-f/--output-file``, ``--no-snapshot``,
      ``--clear-snapshots``, ``--version``.

    A ``python-dotenv`` ``.env`` file, if present and importable, has
    already been loaded into the environment at module import time.

    Returns:
        The fully configured :class:`argparse.ArgumentParser` instance.

    Examples:
        >>> parser = _build_arg_parser()
        >>> parser.parse_args(["--forge", "github", "--top", "5"]).top
        5
    """
    parser = argparse.ArgumentParser(
        prog="daily_github_pulse",
        description=(
            "Discover trending repositories and developers across all major "
            "forges — GitHub, GitLab, Gitea/Codeberg, Bitbucket — "
            "with real star velocity, boolean search, wildcard expansion, "
            "and AI relevance filtering."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--forge",
        default="github",
        metavar="FORGES",
        help=(
            "Forge(s) to search. Comma-separated for multi-forge. "
            "Options: github (default), gitlab, gitea, bitbucket."
        ),
    )
    parser.add_argument(
        "--gitea-url",
        default=None,
        metavar="URL",
        help="Base URL for Gitea instances (e.g. https://codeberg.org).",
    )
    parser.add_argument(
        "--developers",
        action="store_true",
        help="Show trending developers instead of repositories.",
    )
    parser.add_argument(
        "-d",
        "--days",
        type=int,
        default=1,
        metavar="N",
        help="Look-back window in days (default: 1). Overridden by --period.",
    )
    parser.add_argument(
        "-p",
        "--period",
        choices=list(PERIOD_DAYS),
        default=None,
        help="Named look-back period: day, week, month.",
    )
    parser.add_argument(
        "-l",
        "--language",
        default=None,
        metavar="LANG",
        help="Filter by programming language (e.g. python, rust, go).",
    )
    parser.add_argument(
        "-n",
        "--top",
        type=int,
        default=10,
        metavar="N",
        help="Number of results per category (default: 10).",
    )
    parser.add_argument(
        "-k",
        "--keyword",
        default=None,
        metavar="TERM",
        help="Single keyword filter (legacy).",
    )
    parser.add_argument(
        "--keywords",
        nargs="+",
        default=None,
        metavar="TERM",
        help="One or more keyword terms. Combined with --keyword-op.",
    )
    parser.add_argument(
        "--keyword-op",
        choices=["AND", "OR"],
        default="AND",
        help="Boolean operator for --keywords (default: AND).",
    )
    parser.add_argument(
        "--keyword-not",
        nargs="+",
        default=None,
        metavar="TERM",
        help="Terms to exclude from --keywords search.",
    )
    parser.add_argument(
        "--search-in",
        default="name,description",
        metavar="FIELDS",
        help=(
            "Comma-separated fields: name, description, readme. "
            "Note: 'readme' is significantly slower and GitHub-only — "
            "GitLab/Gitea/Bitbucket match name and description client-side; "
            "a readme-only scope cannot be honoured there and matches everything."
        ),
    )
    parser.add_argument(
        "--bool-query",
        default=None,
        metavar="EXPR",
        help="Boolean keyword expression, e.g. '(LLM OR GPT) AND agent'.",
    )
    parser.add_argument(
        "--wildcard",
        action="store_true",
        help="Expand ? and * wildcards in --keywords against the NLTK corpus.",
    )
    parser.add_argument(
        "--ai-filter",
        action="store_true",
        help="Enable LLM-based relevance filtering.",
    )
    parser.add_argument(
        "--ai-filter-query",
        default=None,
        metavar="QUERY",
        help="Natural-language description of what you're looking for.",
    )
    parser.add_argument(
        "--ai-filter-fallback",
        choices=["fail", "passthrough"],
        default="fail",
        help="Behaviour when the LLM is unavailable (default: fail).",
    )
    parser.add_argument(
        "--token",
        default=None,
        metavar="TOKEN",
        help=argparse.SUPPRESS,  # hidden from --help; see 4ad0a48
    )
    parser.add_argument(
        "--gitlab-token",
        default=None,
        metavar="TOKEN",
        help=argparse.SUPPRESS,  # hidden from --help; see 4ad0a48
    )
    parser.add_argument(
        "--gitea-token",
        default=None,
        metavar="TOKEN",
        help=argparse.SUPPRESS,  # hidden from --help; see 4ad0a48
    )
    parser.add_argument(
        "-o",
        "--output",
        choices=["text", "json", "csv"],
        default="text",
        help="Output format (default: text).",
    )
    parser.add_argument(
        "-f",
        "--output-file",
        default=None,
        metavar="PATH",
        help="Write output to this file instead of stdout.",
    )
    parser.add_argument(
        "--no-snapshot",
        action="store_true",
        help="Skip saving star counts for velocity tracking this run.",
    )
    parser.add_argument(
        "--clear-snapshots",
        action="store_true",
        help="Delete all stored snapshots and exit.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )
    return parser


def main() -> None:
    """Parse CLI arguments and run the requested search.

    This is the console-script entry point wired in ``pyproject.toml``
    (``daily-github-pulse = "daily_github_pulse.cli:main"``) and the
    target of ``python -m daily_github_pulse``.  It hardens the output
    streams for UTF-8, builds the argument parser, parses ``sys.argv``,
    and delegates all work to :func:`_run`.

    Returns:
        None.  Normal completion falls off the end of the function;
        every termination path is a ``SystemExit`` raised by ``_run``.

    Raises:
        SystemExit: Propagated from :func:`_run`.  Exit codes:

            * ``0`` — successful run, ``--version``, or ``--help``.
            * ``1`` — a single-forge search failed (see
              :func:`_fail_forge_search`); all multi-forge repository
              *or developer* searches failed; ``--clear-snapshots``
              could not delete the snapshot file; ``--ai-filter``
              requested with no AI credentials
              and ``--ai-filter-fallback=fail``; or the AI filter raised
              a ``RuntimeError``.
            * ``2`` — an argparse usage error raised via
              ``parser.error``: unresolvable ``--period``, empty
              ``--forge``, an unknown forge name (single-forge runs),
              mutually exclusive ``--keyword`` / ``--keywords`` /
              ``--bool-query``, repository-only flags under
              ``--developers``, ``--ai-filter-query`` without
              ``--ai-filter``, an unparseable boolean
              expression, an invalid :class:`SearchQuery`, or
              ``--ai-filter`` without ``--ai-filter-query``.

              argparse itself also exits ``2`` on unknown flags or
              missing option arguments.

    Examples:
        Search the top five trending GitHub repositories::

            daily-github-pulse --forge github --top 5

        Merge GitHub and GitLab Python developers over the past week
        and write JSON to a file::

            daily-github-pulse --forge github,gitlab --developers \\
                -p week -l python -o json -f devs.json
    """
    _harden_streams()
    parser = _build_arg_parser()
    args = parser.parse_args()
    _run(args, parser)


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """Execute the parsed CLI arguments: search, filter, render, snapshot.

    Shared by :func:`main` and the legacy ``github_repo_of_the_day``
    façade so the façade can pre-parse once (for its module-level
    ``GITHUB_TOKEN`` global) without parsing a second time.

    Flow:

    1. Hardens stdout/stderr for UTF-8 (again — idempotent).
    2. ``--clear-snapshots`` deletes the snapshot file (when present)
       and returns immediately, skipping all validation and searching;
       a failed deletion is a clean exit 1, not a traceback.
    3. Resolves the look-back window via :func:`resolve_period`
       (``--period`` wins over ``--days``).
    4. Splits ``--forge`` on commas into lower-cased forge names.
    5. Emits deprecation warnings for ``--token`` / ``--gitlab-token``
       / ``--gitea-token`` and copies them into the ``GITHUB_TOKEN``,
       ``GITLAB_TOKEN``, and ``GITEA_TOKEN`` environment variables
       (``--token`` only when ``github`` is among the selected forges;
       otherwise a warning says it is being ignored).
    6. ``--developers`` branch: rejects repository-only flags
       (``--ai-filter``, ``--bool-query``, ``--keyword(s)``,
       ``--keyword-not``, ``--wildcard``), validates ``-n``/``-d``
       through :class:`SearchQuery`, prints a header, searches
       developers on a single forge (honouring ``--gitea-url``) or
       across forges (total multi-forge failure exits 1), then renders
       text (rich table or plain lines) or JSON/CSV rows and returns.
    7. Repository branch: prints a header, parses ``--bool-query``
       into an AST, enforces that ``--keyword`` / ``--keywords`` /
       ``--bool-query`` are mutually exclusive, optionally expands
       ``?`` / ``*`` wildcards (warning when NLTK cannot expand them),
       builds and validates one :class:`SearchQuery`, then searches a
       single forge (honouring ``--gitea-url``) or merges multi-forge
       results into an ``"All Forges"`` category.
    8. Applies the AI relevance filter when ``--ai-filter`` is set.
    9. Renders repositories as a rich/plain table or JSON/CSV rows.
    10. Unless ``--no-snapshot`` is set, saves star-count snapshots
        (pruning stale entries); an ``OSError`` is downgraded to a
        ``⚠`` warning.

    Args:
        args: Parsed arguments from the parser built by
            :func:`_build_arg_parser` (an ``argparse.Namespace`` whose
            attributes mirror the CLI flags).
        parser: The same ``ArgumentParser`` instance, used to report
            usage errors via ``parser.error`` (which exits ``2``).

    Raises:
        SystemExit: With code ``2`` from ``parser.error`` for bad
            ``--period`` values, an empty ``--forge`` list, an unknown
            forge name (single-forge runs), mutually exclusive keyword
            modes, repository-only flags under ``--developers``,
            ``--ai-filter-query`` without ``--ai-filter``, an invalid
            ``--bool-query`` expression, an invalid ``SearchQuery``
            (bad ``top_n`` / ``since_days`` / ``keyword_op``,
            unquotable terms, …), or ``--ai-filter`` without
            ``--ai-filter-query``.  With code ``1`` from
            :func:`_fail_forge_search` (single-forge ``RateLimitError``,
            ``HttpError``, or ``requests.RequestException``), from all
            multi-forge repository *or developer* searches failing,
            from ``--clear-snapshots`` being unable to delete the
            snapshot file, from ``--ai-filter`` with no AI credentials
            under ``--ai-filter-fallback=fail``, or from a
            ``RuntimeError`` raised by the AI filter.
        OSError: Never — snapshot-save failures are caught and warned;
            snapshot-clear failures become a clean exit 1.  Other
            exceptions from export/render helpers propagate normally.

    Examples:
        Run the parsed arguments for a top-5 Gitea search on Codeberg::

            parser = _build_arg_parser()
            args = parser.parse_args(
                ["--forge", "gitea", "--gitea-url", "https://codeberg.org",
                 "--top", "5"]
            )
            _run(args, parser)
    """
    _harden_streams()
    if args.clear_snapshots:
        if SNAPSHOT_FILE.exists():
            try:
                SNAPSHOT_FILE.unlink()
            except OSError as exc:
                # A locked/unwritable snapshot file is a failed request,
                # not a usage error — report cleanly and exit 1 instead
                # of a raw traceback (round 7).
                print(f"  ✗  Could not clear snapshots: {exc}", file=sys.stderr)
                sys.exit(1)
            print("  ✓  Snapshots cleared.", file=sys.stderr)
        else:
            print("  (no snapshots to clear)", file=sys.stderr)
        return

    try:
        since_days = resolve_period(args.period, args.days)
    except ValueError as exc:
        parser.error(str(exc))

    forge_names = [f.strip().lower() for f in args.forge.split(",") if f.strip()]
    if not forge_names:
        parser.error("--forge requires at least one forge name.")

    # --developers supports only the forge/window/language dimensions.
    # Repository-filtering flags used to be silently ignored there (the
    # branch returned before the filter block ran), so users believed
    # results were AI-filtered or boolean-filtered when they were not —
    # and --ai-filter without --ai-filter-query exited 0 instead of
    # erroring. Fail loudly instead (round 7).
    if args.developers:
        unsupported = [
            flag
            for flag, active in (
                ("--ai-filter", args.ai_filter),
                ("--bool-query", args.bool_query),
                ("--keyword", args.keyword is not None),
                ("--keywords", bool(args.keywords)),
                ("--keyword-not", bool(args.keyword_not)),
                ("--wildcard", args.wildcard),
            )
            if active
        ]
        if unsupported:
            parser.error(
                "--developers mode does not support "
                + ", ".join(unsupported)
                + " — they apply to repository searches only."
            )
    if args.ai_filter_query and not args.ai_filter:
        parser.error("--ai-filter-query requires --ai-filter.")

    if args.token:
        if "github" in forge_names:
            print(
                "WARNING: --token is deprecated and may leak via process listings; "
                "set GITHUB_TOKEN in the environment instead",
                file=sys.stderr,
            )
            warnings.warn(
                "--token is deprecated and may leak via process listings; "
                "set GITHUB_TOKEN in the environment instead",
                DeprecationWarning,
                stacklevel=2,
            )
            os.environ["GITHUB_TOKEN"] = args.token
        else:
            # Silently dropping the token left users wondering why their
            # rate limits stayed low (round 7).
            print(
                "  ⚠  --token ignored: github is not among the selected forges.",
                file=sys.stderr,
            )
    if args.gitlab_token:
        print(
            "WARNING: --gitlab-token is deprecated; set GITLAB_TOKEN in the environment",
            file=sys.stderr,
        )
        warnings.warn(
            "--gitlab-token is deprecated; set GITLAB_TOKEN in the environment",
            DeprecationWarning,
            stacklevel=2,
        )
        os.environ["GITLAB_TOKEN"] = args.gitlab_token
    if args.gitea_token:
        print(
            "WARNING: --gitea-token is deprecated; set GITEA_TOKEN in the environment",
            file=sys.stderr,
        )
        warnings.warn(
            "--gitea-token is deprecated; set GITEA_TOKEN in the environment",
            DeprecationWarning,
            stacklevel=2,
        )
        os.environ["GITEA_TOKEN"] = args.gitea_token

    if args.developers:
        # Validate -n/-d through the same SearchQuery rules the repos
        # path uses (top_n/since_days >= 1 → exit 2). Developers mode
        # used to forward raw argparse values: `-n 0 -d -5` searched
        # with per_page=0 and a future created: date, exiting 0.
        try:
            dev_query = SearchQuery(
                language=args.language,
                since_days=since_days,
                top_n=args.top,
            ).validate()
        except ValueError as exc:
            parser.error(str(exc))

        if RICH_AVAILABLE and print_header is not None:
            print_header(since_days, mode="developers")
        else:
            print(
                f"\n🔍  Trending Developers  "
                f"(last {since_days} day{'s' if since_days != 1 else ''})\n",
                file=sys.stderr,
            )

        if len(forge_names) == 1:
            from daily_github_pulse.forges import get_forge

            # --gitea-url must reach the single-forge client too — the
            # multi-forge path always honoured it, the single-forge path
            # silently did not until R6-1.
            try:
                client = get_forge(
                    forge_names[0],
                    **_gitea_client_kwargs(forge_names[0], args.gitea_url),
                )
            except ValueError as exc:
                # An unknown forge name is a usage error (exit 2), not a
                # traceback — it used to escape the try blocks below
                # (round 7).
                parser.error(str(exc))
            try:
                developers = client.search_developers(
                    language=dev_query.language,
                    since_days=dev_query.since_days,
                    top_n=dev_query.top_n,
                )
            except RateLimitError as exc:
                _fail_forge_search(forge_names[0], exc)
            except (HttpError, requests.RequestException) as exc:
                _fail_forge_search(forge_names[0], exc)
        else:
            developers, failed_count = _search_multi_forge_developers_detailed(
                forge_names,
                language=dev_query.language,
                since_days=dev_query.since_days,
                top_n=dev_query.top_n,
                gitea_url=args.gitea_url,
            )
            if failed_count == len(forge_names):
                # Total failure is fatal (R6-2 class): an empty list
                # alone cannot express it, because Bitbucket
                # legitimately returns no users.
                print(
                    "  ✗  All forge developer searches failed — nothing to display.",
                    file=sys.stderr,
                )
                sys.exit(1)

        if args.output == "text":
            if RICH_AVAILABLE and print_developer_table is not None:
                print_developer_table(developers)
            else:
                for i, user in enumerate(developers, start=1):
                    print(format_forge_user(user, i))
        else:
            rows = [
                build_forge_dev_export_row(u, i)
                for i, u in enumerate(developers, start=1)
            ]
            if args.output == "json":
                write_output(export_json(rows), args.output_file, "json")
            else:
                write_output(
                    export_csv(rows, ["rank", "forge"] + DEV_EXPORT_FIELDS[1:]),
                    args.output_file,
                    "csv",
                )
        return

    if RICH_AVAILABLE and print_header is not None:
        print_header(since_days, mode="repos", wildcard=args.wildcard)
    else:
        print(
            f"\n🔍  Trending Repositories  "
            f"(last {since_days} day{'s' if since_days != 1 else ''})\n",
            file=sys.stderr,
        )

    bool_query_ast = None
    if args.bool_query:
        try:
            bool_query_ast = parse_boolean_query(args.bool_query)
        except ValueError as exc:
            parser.error(str(exc))

    # Mutual-exclusion guard — fail fast with a clean CLI error instead of
    # a ValueError traceback from SearchQuery.validate() (or, in multi-forge
    # mode, a swallowed "search failed" warning per forge).
    active_modes = sum(
        [
            args.keyword is not None,
            bool(args.keywords),
            bool_query_ast is not None,
        ]
    )
    if active_modes > 1:
        parser.error(
            "--keyword, --keywords, and --bool-query are mutually exclusive."
        )

    if args.wildcard and not args.keywords:
        # --wildcard expands --keywords terms only; with --keyword
        # (singular) or --bool-query there was nothing to expand and no
        # warning — the exact silent-no-op class R6-7 fixed for the
        # missing-NLTK case (round 7).
        print(
            "  ⚠  --wildcard expands --keywords terms only; no --keywords "
            "terms to expand in this run.",
            file=sys.stderr,
        )

    effective_keywords = args.keywords
    if args.wildcard and effective_keywords:
        expanded = apply_wildcards_to_keywords(effective_keywords)
        if expanded == effective_keywords and any(
            "?" in kw or "*" in kw for kw in effective_keywords
        ):
            # R6-7: without nltk (or a matching word), expansion used to
            # be a silent no-op that turned --wildcard into a literal-
            # phrase search — the exact B1 failure mode from round 2.
            print(
                "  ⚠  Wildcard patterns could not be expanded — install "
                "nltk (the first run downloads its 'words' corpus) or "
                "check the pattern; searching literal terms instead.",
                file=sys.stderr,
            )
        effective_keywords = expanded

    # Build and validate ONE SearchQuery for this run — the preferred
    # input path for forge clients.  This also catches invalid top_n /
    # since_days / keyword_op early with a clean CLI error (exit 2)
    # instead of a ValueError traceback or a silently wrong query.
    try:
        search_q = SearchQuery.from_kwargs(
            language=args.language,
            since_days=since_days,
            top_n=args.top,
            keyword=args.keyword,
            keywords=effective_keywords,
            keyword_op=args.keyword_op,
            keyword_not=args.keyword_not,
            search_in=args.search_in,
            bool_query=bool_query_ast,
        ).validate()
    except ValueError as exc:
        parser.error(str(exc))

    if len(forge_names) == 1:
        from daily_github_pulse.forges import get_forge

        # R6-1: --gitea-url was previously ignored here — the README's
        # own ``--forge gitea --gitea-url https://codeberg.org`` example
        # silently queried gitea.com instead.
        try:
            client = get_forge(
                forge_names[0],
                **_gitea_client_kwargs(forge_names[0], args.gitea_url),
            )
        except ValueError as exc:
            # An unknown forge name is a usage error (exit 2), not a
            # traceback — it used to escape the try blocks below
            # (round 7).
            parser.error(str(exc))
        try:
            repos_by_category = client.search_repos(query=search_q)
        except RateLimitError as exc:
            _fail_forge_search(forge_names[0], exc)
        except (HttpError, requests.RequestException) as exc:
            _fail_forge_search(forge_names[0], exc)
    else:
        multi_results = search_multi_forge(
            forge_names,
            query=search_q,
            gitea_url=args.gitea_url,
        )
        if not multi_results:
            print(
                "  ✗  All forge searches failed — nothing to display.",
                file=sys.stderr,
            )
            sys.exit(1)
        merged = merge_forge_results(multi_results, top_n=args.top)
        repos_by_category = {"All Forges": merged}

    if args.ai_filter:
        ai_query = args.ai_filter_query
        if not ai_query:
            parser.error("--ai-filter requires --ai-filter-query.")

        ai_config = load_ai_filter_config()
        if ai_config is None:
            if args.ai_filter_fallback == "passthrough":
                print(
                    "  ⚠  No AI credentials found — showing all results unfiltered.",
                    file=sys.stderr,
                )
            else:
                print(
                    "  ✗  No AI credentials found.  "
                    "Set AI_API_KEY (or ANTHROPIC_API_KEY) in .env.\n"
                    "     Use --ai-filter-fallback=passthrough to skip filtering.",
                    file=sys.stderr,
                )
                sys.exit(1)
        else:
            print(
                f"  🤖  AI filter active  [{ai_config.provider} / {ai_config.model}]\n"
                f'      Query: "{ai_query}"\n',
                file=sys.stderr,
            )
            try:
                repos_by_category = apply_ai_filter(
                    repos_by_category,
                    query=ai_query,
                    config=ai_config,
                    fallback=args.ai_filter_fallback,
                    verbose=True,
                    gitea_url=args.gitea_url,
                )
            except RuntimeError as exc:
                print(f"AI filter error: {exc}", file=sys.stderr)
                sys.exit(1)

    snapshots = load_snapshots()

    if args.output == "text":
        if RICH_AVAILABLE and print_repo_table is not None:
            print_repo_table(repos_by_category, snapshots)
        else:
            from daily_github_pulse.forges.base import ForgeRepo as _ForgeRepo

            for category, repos in repos_by_category.items():
                print(f"\n{'─' * 70}")
                print(f"  {category.upper()}  ({len(repos)} results)")
                print(f"{'─' * 70}\n")
                if not repos:
                    print("  (no results)\n")
                    continue
                for i, repo in enumerate(repos, start=1):
                    if isinstance(repo, _ForgeRepo):
                        print(format_forge_repo(repo, i, snapshots))
                    else:
                        print(format_repo(repo, i, snapshots))
    else:
        from daily_github_pulse.forges.base import ForgeRepo as _ForgeRepo

        all_rows = []
        for category, repos in repos_by_category.items():
            for i, repo in enumerate(repos, start=1):
                if isinstance(repo, _ForgeRepo):
                    all_rows.append(
                        build_forge_export_row(repo, i, category, snapshots)
                    )
                else:
                    all_rows.append(build_export_row(repo, i, category, snapshots))

        export_fields = ["rank", "forge"] + [f for f in EXPORT_FIELDS if f != "rank"]
        if args.output == "json":
            write_output(export_json(all_rows), args.output_file, "json")
        else:
            write_output(export_csv(all_rows, export_fields), args.output_file, "csv")

    if not args.no_snapshot:
        try:
            save_snapshots(repos_by_category, prune=True)
        except (OSError, KeyError, TypeError) as exc:
            # KeyError: a legacy dict payload missing full_name /
            # stargazers_count; TypeError: a non-serialisable star count.
            # Snapshot persistence is best effort — never crash the run
            # over it (round 7 widened this from OSError alone).
            print(f"  ⚠  Could not save snapshots: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
