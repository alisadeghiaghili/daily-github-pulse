"""
forges/github.py — GitHub forge implementation.

Implements :class:`~daily_github_pulse.forges.base.ForgeClient` for
GitHub's REST API (``https://api.github.com``). The GitHub-specific logic
was extracted from the original ``github_repo_of_the_day.py`` script.

GitHub is the richest forge in this package: its Search API understands
qualifiers (``created:``, ``pushed:``, ``stars:``, ``language:``,
``in:name,description``, boolean ``AND``/``OR``/``NOT``), so keyword and
boolean searches run server-side here instead of being filtered
client-side as on GitLab/Gitea/Bitbucket.

Endpoints used:

* ``GET /search/repositories`` — repository trending searches.
* ``GET /search/users`` and ``GET /users/{login}`` — developer search.
* ``GET /repos/{owner}/{repo}/readme`` — raw README for the AI filter.

Authentication: a GitHub personal access token from the ``GITHUB_TOKEN``
environment variable (or the ``token`` constructor argument), sent as a
``Bearer`` header with ``Accept: application/vnd.github+json``. The token
is optional; unauthenticated requests work but hit GitHub's much lower
rate limits. Rate-limit and HTTP failures from the search calls surface
as :class:`~daily_github_pulse.core.http.RateLimitError` /
:class:`~daily_github_pulse.core.http.HttpError` via
``core.http.get_json``.

Key exports: :class:`GitHubClient` (registered under the name
``"github"``).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import requests

from daily_github_pulse.core.http import get_json, open_session
from daily_github_pulse.core.query import SearchQuery

from .base import ForgeClient, ForgeRepo, ForgeUser, resolve_search_query
from .registry import register_forge

if TYPE_CHECKING:
    from daily_github_pulse.core.boolean import BoolNode, Term


def _get_headers(token: str | None = None) -> dict:
    """Build HTTP headers for the GitHub REST API.

    Args:
        token: Optional GitHub personal access token. When falsy, no
            ``Authorization`` header is added and the request runs
            unauthenticated.

    Returns:
        ``dict`` of HTTP headers: always includes
        ``Accept: application/vnd.github+json``; includes
        ``Authorization: Bearer <token>`` when *token* is truthy.
    """
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


@register_forge("github")
class GitHubClient(ForgeClient):
    """GitHub API client implementing the ForgeClient interface.

    Supports the GitHub Search API for repositories and users, plus the
    README endpoint for AI filtering. Registered under the forge name
    ``"github"`` (the package default, ``DEFAULT_FORGE``).

    Token: read from the ``GITHUB_TOKEN`` environment variable when the
    constructor ``token`` argument is ``None``. All requests send
    ``Accept: application/vnd.github+json`` and, when a token exists,
    ``Authorization: Bearer <token>``.

    Strategy: GitHub's Search API is the only forge with native
    qualifier support, so ``search_repos`` pushes ``created:``/``pushed:``
    date windows, ``stars:`` thresholds, ``language:`` filters and the
    boolean keyword fragment straight into the ``q`` parameter (see
    :meth:`search_repos` and :meth:`_build_qualifier`). Results are
    normalized into :class:`~daily_github_pulse.forges.base.ForgeRepo`
    items (``stargazers_count`` → ``stars``, ``created_at``/
    ``updated_at`` kept as-is) and :class:`ForgeUser` items for the
    developer search.
    """

    BASE_URL = "https://api.github.com"

    def __init__(self, token: str | None = None, **kwargs):
        """Initialize the GitHub client.

        Args:
            token: GitHub personal access token. If ``None``, reads from
                   ``GITHUB_TOKEN`` env var.
            **kwargs: Ignored; accepted for signature compatibility with
                the :func:`~daily_github_pulse.forges.get_forge` factory.
        """
        self.token = token or os.getenv("GITHUB_TOKEN")

    def _session(self) -> requests.Session:
        """Build a session with GitHub Accept/Auth headers.

        Returns:
            A :class:`requests.Session` from
            :func:`~daily_github_pulse.core.http.open_session` carrying
            ``Accept: application/vnd.github+json`` and, when
            ``self.token`` is set, ``Authorization: Bearer <token>``.
            Callers are responsible for closing it.
        """
        return open_session(
            self.token,
            extra_headers={"Accept": "application/vnd.github+json"},
            bearer=True,
        )

    def _build_qualifier(
        self,
        keyword: str | None = None,
        keywords: list[str] | None = None,
        keyword_op: str = "AND",
        keyword_not: list[str] | None = None,
        search_in: str = "name,description",
        bool_query: "Term | BoolNode | None" = None,
    ) -> tuple[str, bool]:
        """Build keyword qualifier and determine if in search mode.

        Translates the resolved search options into the GitHub-specific
        ``q`` fragment appended to each search query, and reports whether
        any keyword constraint is active ("search mode"). Precedence:
        ``bool_query`` (parsed AST) wins over ``keywords`` (list path),
        which wins over the legacy single ``keyword``.

        Args:
            keyword:     Legacy single keyword; emitted as
                ``" <term>" in:<search_in>``.
            keywords:    List of keyword terms for the boolean path. An
                empty list means "no keyword constraint" (browse mode).
            keyword_op:  Connector for ``keywords``: ``"AND"`` or ``"OR"``.
            keyword_not: Terms appended as ``NOT "<term>"`` exclusions.
            search_in:   Comma-separated scope fields (``name``,
                ``description``, ``readme``) passed to
                ``build_keyword_qualifier``.
            bool_query:  Pre-parsed boolean AST (``Term`` or ``BoolNode``);
                rendered by ``build_keyword_qualifier`` with the ``in:``
                scope repeated after every leaf.

        Returns:
            ``(qualifier, is_search_mode)``: *qualifier* is the string to
            append to a query (leading space included, or ``""`` in browse
            mode); *is_search_mode* is ``True`` when a keyword constraint
            is active.

        Raises:
            ValueError: Propagated from
                :func:`~daily_github_pulse.core.boolean.build_keyword_qualifier`
                when ``keyword_op`` or ``search_in`` values are invalid.
        """
        from daily_github_pulse.core.boolean import build_keyword_qualifier

        if bool_query is not None:
            return " " + build_keyword_qualifier(bool_query, search_in=search_in), True

        if keywords is not None:
            if keywords:
                qualifier = " " + build_keyword_qualifier(
                    keywords,
                    keyword_op=keyword_op,
                    keyword_not=keyword_not or [],
                    search_in=search_in,
                )
            else:
                qualifier = ""
            return qualifier, bool(keywords)

        if keyword:
            return f' "{keyword}" in:{search_in}', True
        return "", False

    def search_repos(
        self,
        language: str | None = None,
        since_days: int = 1,
        top_n: int = 10,
        keyword: str | None = None,
        keywords: list[str] | None = None,
        keyword_op: str = "AND",
        keyword_not: list[str] | None = None,
        search_in: str = "name,description",
        bool_query: object | None = None,
        query: SearchQuery | None = None,
    ) -> dict[str, list[ForgeRepo]]:
        """Search trending repositories on GitHub.

        Builds two server-side queries against ``GET
        /search/repositories`` (``sort=stars``, ``order=desc``,
        ``per_page=min(top_n, 100)`` — the search API rejects larger
        pages), where *since_date* is the ISO calendar date
        ``today(UTC) - since_days`` (``SearchQuery.since_date``):

        * Search mode (a keyword/boolean constraint is active, see
          :meth:`_build_qualifier`):

          - ``"New & Relevant"``: ``created:>=<since_date> stars:>50``
            plus the qualifier and optional ``language:<lang>``.
          - ``"Active & Relevant"``: ``pushed:>=<since_date> stars:>500``
            plus the qualifier and optional ``language:<lang>``.

        * Browse mode (no keyword constraint):

          - ``"New Today"``: ``created:>=<since_date> stars:>10``.
          - ``"Active Giants"``: ``pushed:>=<since_date> stars:>1000``.

        Both queries always return a category (possibly an empty list).
        Results are deduplicated across the two categories by GitHub
        repository ``id`` (first category wins), and each item is mapped
        to :class:`ForgeRepo` (``stargazers_count`` → ``stars``,
        ``forks_count`` → ``forks``, ``html_url`` → ``url``, missing
        optional fields default to ``0``/``None``/``""``; an explicit
        JSON ``null`` is coerced the same way). Exclusion-only queries
        (``keyword_not`` without positive terms) have no qualifier form
        and are applied client-side via
        :func:`~daily_github_pulse.core.boolean.repo_matches_query`,
        matching the other three forges.

        Args:
            language:    Optional language filter, appended as a
                ``language:<lang>`` qualifier to both queries.
            since_days:  Look-back window in days (>= 1, validated).
            top_n:       Results per category (``per_page``).
            keyword:     Legacy single keyword filter.
            keywords:    Boolean keyword terms.
            keyword_op:  ``"AND"`` or ``"OR"`` connector for ``keywords``.
            keyword_not: Terms to exclude via ``NOT``.
            search_in:   Comma-separated scope fields for the qualifier.
            bool_query:  Pre-parsed boolean AST.
            query:       Preferred ``SearchQuery``; when given, overrides
                the individual kwargs above.

        Returns:
            ``dict`` mapping category name to ``list[ForgeRepo]``. Keys
            are ``("New & Relevant", "Active & Relevant")`` in search
            mode, ``("New Today", "Active Giants")`` in browse mode.

        Raises:
            ValueError: From
                :func:`~daily_github_pulse.forges.base.resolve_search_query`
                on invalid query arguments, or from
                ``build_keyword_qualifier`` on invalid ``keyword_op`` /
                ``search_in``.
            TypeError: If ``query`` is not a ``SearchQuery``.
            RateLimitError: From ``core.http.get_json`` on HTTP 429 or
                403 with exhausted quota.
            HttpError: From ``core.http.get_json`` on other non-2xx
                statuses.
            requests.RequestException: On transport failures (timeouts,
                connection errors).
        """
        q = resolve_search_query(
            query,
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
        qualifier, is_search_mode = self._build_qualifier(
            keyword=q.keyword,
            keywords=list(q.keywords) if q.keywords is not None else None,
            keyword_op=q.keyword_op,
            keyword_not=list(q.keyword_not) if q.keyword_not is not None else None,
            search_in=q.search_in,
            bool_query=q.bool_query,
        )

        since_date = q.since_date

        if is_search_mode:
            queries = {
                "New & Relevant": f"created:>={since_date} stars:>50{qualifier}",
                "Active & Relevant": f"pushed:>={since_date} stars:>500{qualifier}",
            }
        else:
            queries = {
                "New Today": f"created:>={since_date} stars:>10",
                "Active Giants": f"pushed:>={since_date} stars:>1000",
            }

        if q.language:
            queries = {k: v + f" language:{q.language}" for k, v in queries.items()}

        results: dict[str, list[ForgeRepo]] = {}
        seen_ids: set = set()
        session = self._session()

        try:
            for label, query_string in queries.items():
                payload = get_json(
                    session,
                    f"{self.BASE_URL}/search/repositories",
                    params={
                        "q": query_string,
                        "sort": "stars",
                        "order": "desc",
                        # GitHub's search API rejects per_page > 100 with
                        # HTTP 422 — clamp instead of forwarding the raw
                        # value (round 7; the other three clients already
                        # clamped).
                        "per_page": min(q.top_n, 100),
                    },
                )
                items = payload.get("items", [])

                repos = []
                for r in items:
                    if r["id"] in seen_ids:
                        continue
                    seen_ids.add(r["id"])
                    repos.append(ForgeRepo(
                        forge="github",
                        id=str(r["id"]),
                        full_name=r["full_name"],
                        stars=r.get("stargazers_count") or 0,
                        forks=r.get("forks_count") or 0,
                        language=r.get("language"),
                        description=r.get("description"),
                        created_at=r.get("created_at") or "",
                        updated_at=r.get("updated_at") or "",
                        url=r.get("html_url") or "",
                    ))
                results[label] = repos
        finally:
            session.close()

        # Exclusion-only queries (keyword_not without any positive
        # term) have no GitHub qualifier form — there is no match-all
        # base to attach ``NOT`` to — so the server path would silently
        # drop them while the other three forges honour them
        # client-side. Apply the exclusions here too (round 7).
        if q.keyword_not and not (q.keyword or q.keywords or q.bool_query):
            from daily_github_pulse.core.boolean import repo_matches_query

            results = {
                label: [r for r in repos if repo_matches_query(r, q)]
                for label, repos in results.items()
            }

        return results

    def search_developers(
        self,
        language: str | None = None,
        since_days: int = 1,
        top_n: int = 10,
    ) -> list[ForgeUser]:
        """Search trending developers on GitHub.

        Runs two queries against ``GET /search/users`` (``sort=followers``,
        ``order=desc``, ``per_page=top_n``) and merges the results with
        login-based deduplication, stopping once *top_n* users have been
        collected:

        * ``created:>=<since_date> repos:>0 followers:>0`` — recently
          active accounts with at least one repo and one follower.
        * ``followers:>100`` — established popular accounts.

        A ``language:<lang>`` qualifier is appended to both queries when
        *language* is given. Note that *since_date* here uses the current
        **UTC** date with the same inclusive window as
        :attr:`~daily_github_pulse.core.query.SearchQuery.since_date`
        (``today - (since_days - 1)``), so developer and repository
        windows agree across the UTC midnight boundary.

        After merging, each of the first *top_n* users is enriched with a
        ``GET /users/{login}`` detail call to fill ``name``, ``company``,
        ``location``, ``bio``, ``public_repos``, ``following``; if that
        call fails (``requests.RequestException``) the raw search payload
        is used as fallback. Requests are sent via plain
        :func:`requests.get` with :func:`_get_headers` (15 s timeout), so
        HTTP failures surface as ``requests.HTTPError`` from
        ``raise_for_status`` rather than the mapped core HTTP errors.

        Args:
            language:   Optional language filter for both queries.
            since_days: Look-back window in days for the "recently
                created" query.
            top_n:      Maximum number of users to return.

        Returns:
            ``list`` of :class:`ForgeUser` (at most *top_n*), sorted by
            follower count as returned by the search API.

        Raises:
            requests.HTTPError: From ``raise_for_status`` on non-2xx
                responses from the search or user-detail endpoints.
            requests.RequestException: On transport failures (the
                user-detail enrichment swallows these and falls back to
                the search payload).
        """
        today_utc = datetime.now(timezone.utc).date()
        since_date = (today_utc - timedelta(days=since_days - 1)).isoformat()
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
            params: dict[str, Any] = {
                "q": query,
                "sort": "followers",
                "order": "desc",
                # Search API rejects per_page > 100 (HTTP 422).
                "per_page": min(top_n, 100),
            }
            resp = requests.get(
                f"{self.BASE_URL}/search/users",
                headers=_get_headers(self.token),
                params=params,
                timeout=15,
            )
            resp.raise_for_status()
            for user in resp.json().get("items", []):
                login = user.get("login")
                if not login:
                    continue  # malformed payload entry — skip, don't KeyError
                if login not in seen_logins:
                    seen_logins.add(login)
                    raw_users.append(user)
                if len(raw_users) >= top_n:
                    break

        users: list[ForgeUser] = []
        for user in raw_users[:top_n]:
            try:
                detail_resp = requests.get(
                    f"{self.BASE_URL}/users/{user['login']}",
                    headers=_get_headers(self.token),
                    timeout=15,
                )
                detail_resp.raise_for_status()
                d = detail_resp.json()
            except requests.RequestException:
                # Fall back to raw search data
                d = user

            users.append(ForgeUser(
                forge="github",
                login=d.get("login", ""),
                name=d.get("name"),
                company=d.get("company"),
                location=d.get("location"),
                bio=d.get("bio"),
                public_repos=d.get("public_repos", 0),
                followers=d.get("followers", 0),
                following=d.get("following", 0),
                url=d.get("html_url", ""),
            ))

        return users

    def fetch_readme(self, full_name: str, max_chars: int = 800) -> str:
        """Fetch README snippet from GitHub.

        Requests ``GET /repos/{full_name}/readme`` with
        ``Accept: application/vnd.github.raw+json`` so the API returns the
        raw README text instead of a base64-wrapped JSON payload. The
        response text is truncated to *max_chars* for the AI relevance
        filter. 10-second timeout.

        Args:
            full_name: Repository owner/name, e.g. ``"octocat/Hello-World"``.
            max_chars: Maximum number of characters to return.

        Returns:
            The README text truncated to *max_chars*, or ``""`` when the
            repo has no README (HTTP 404) or any request/decoding error
            occurs — this method never raises.
        """
        try:
            resp = requests.get(
                f"{self.BASE_URL}/repos/{full_name}/readme",
                headers={**_get_headers(self.token), "Accept": "application/vnd.github.raw+json"},
                timeout=10,
            )
            if resp.status_code == 404:
                return ""
            resp.raise_for_status()
            return resp.text[:max_chars]
        except (requests.RequestException, UnicodeDecodeError):
            return ""

    def get_token_env_var(self) -> str:
        """Return the env var name for GitHub token.

        Returns:
            ``"GITHUB_TOKEN"`` — the environment variable
            :meth:`__init__` falls back to when no token is passed.
        """
        return "GITHUB_TOKEN"
