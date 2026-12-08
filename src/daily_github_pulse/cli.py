"""CLI application for multi-forge trending search and velocity display."""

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

    Replaces the raw traceback that ``RateLimitError`` / ``HttpError`` /
    transport errors used to produce (a v2.x regression: the old monolith
    wrapped its search in try/except and exited with ``SystemExit(1)``).
    """
    hint = ""
    retry_after = getattr(exc, "retry_after", None)
    if retry_after:
        hint = f"  Retry after {retry_after}s, or authenticate with a token."
    print(f"  ✗  {forge_name} search failed: {exc}{hint}", file=sys.stderr)
    sys.exit(1)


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
    """Search multiple forges in parallel.

    When a validated ``SearchQuery`` is supplied via *query* (the
    preferred path), it is forwarded to each forge client as-is.
    Otherwise the legacy keyword arguments are passed through and
    re-normalised inside each client.
    """
    from daily_github_pulse.forges import get_forge

    def _search_one(forge_name: str) -> tuple[str, dict]:
        kwargs = {}
        if forge_name == "gitea" and gitea_url:
            kwargs["base_url"] = f"{gitea_url.rstrip('/')}/api/v1"

        client = get_forge(forge_name, **kwargs)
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
    """Merge multi-forge results into a single ranked list by stars."""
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
    """Search developers across multiple forges in parallel."""
    from daily_github_pulse.forges import get_forge

    def _search_one(forge_name: str) -> tuple[str, list]:
        kwargs = {}
        if forge_name == "gitea" and gitea_url:
            kwargs["base_url"] = f"{gitea_url.rstrip('/')}/api/v1"

        client = get_forge(forge_name, **kwargs)
        results = client.search_developers(
            language=language,
            since_days=since_days,
            top_n=top_n,
        )
        return forge_name, results

    all_users = []
    with ThreadPoolExecutor(max_workers=min(workers, len(forge_names))) as pool:
        futures = {pool.submit(_search_one, name): name for name in forge_names}
        for future in as_completed(futures):
            forge_name = futures[future]
            try:
                _, users = future.result()
                all_users.extend(users)
            except Exception as exc:  # noqa: BLE001
                print(f"  ⚠  {forge_name} developer search failed: {exc}", file=sys.stderr)

    all_users.sort(key=lambda u: u.followers, reverse=True)
    return all_users[:top_n]


def _build_arg_parser() -> argparse.ArgumentParser:
    """Build and return the CLI argument parser."""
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
            "Note: 'readme' is significantly slower and is not supported "
            "by GitLab/Gitea/Bitbucket (they match name and description only)."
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
    """Parse CLI arguments and run the requested search."""
    _harden_streams()
    parser = _build_arg_parser()
    args = parser.parse_args()
    _run(args, parser)


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """Execute parsed CLI arguments.

    Shared by :func:`main` and the legacy ``github_repo_of_the_day``
    façade so the façade can pre-parse once (for its module-level
    ``GITHUB_TOKEN`` global) without parsing a second time.
    """
    _harden_streams()
    if args.clear_snapshots:
        if SNAPSHOT_FILE.exists():
            SNAPSHOT_FILE.unlink()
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

    if args.token and "github" in forge_names:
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

            client = get_forge(forge_names[0])
            developers = client.search_developers(
                language=args.language,
                since_days=since_days,
                top_n=args.top,
            )
        else:
            developers = search_multi_forge_developers(
                forge_names,
                language=args.language,
                since_days=since_days,
                top_n=args.top,
                gitea_url=args.gitea_url,
            )

        if args.output == "text":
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

    effective_keywords = args.keywords
    if args.wildcard and effective_keywords:
        effective_keywords = apply_wildcards_to_keywords(effective_keywords)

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

        client = get_forge(forge_names[0])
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
        except OSError as exc:
            print(f"  ⚠  Could not save snapshots: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
