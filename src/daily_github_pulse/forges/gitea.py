"""
forges/gitea.py — Gitea/Codeberg forge implementation.

Implements the :class:`~daily_github_pulse.forges.base.ForgeClient`
interface for Gitea-compatible REST APIs (v1) — this includes Codeberg,
gitea.com, and any self-hosted Gitea instance reachable via the
``base_url`` constructor argument.

Gitea's search API is far weaker than GitHub's: ``GET /repos/search``
accepts only a plain-text ``q`` term and sorting/pagination, with no
date windows, language qualifiers, or boolean operators. So
``search_repos`` fetches the instance's top-starred candidates
(``sort=stars``, ``order=desc``) and enforces everything else
client-side: boolean keyword semantics via
:func:`~daily_github_pulse.core.boolean.repo_matches_query`, exact
language matching, and the "New" vs "Active" categorization by
``created_at``/``updated_at`` against the look-back window (dormant
repos are dropped rather than mislabeled "active"). The user search
(``GET /users/search``) has no activity or language dimension either, so
``--days`` and ``--language`` cannot be honoured for developers.

Authentication: a Gitea API token from the ``GITEA_TOKEN`` environment
variable (or the ``token`` constructor argument), sent as
``Authorization: token <token>``. The token is optional; unauthenticated
requests work on instances that allow anonymous access. HTTP failures
from search calls surface as
:class:`~daily_github_pulse.core.http.RateLimitError` /
:class:`~daily_github_pulse.core.http.HttpError` via ``core.http.get_json``.

Key exports: :class:`GiteaClient` (registered under the name
``"gitea"``).
"""

from __future__ import annotations

import os
from typing import Any

import requests

from daily_github_pulse.core.boolean import repo_matches_query
from daily_github_pulse.core.http import get_json, open_session
from daily_github_pulse.core.query import SearchQuery

from .base import ForgeClient, ForgeRepo, ForgeUser, resolve_search_query
from .registry import register_forge


@register_forge("gitea")
class GiteaClient(ForgeClient):
    """Gitea/Codeberg API client implementing the ForgeClient interface.

    Uses the Gitea REST API v1. Supports any Gitea-compatible instance.
    Registered under the forge name ``"gitea"``.

    Token: read from the ``GITEA_TOKEN`` environment variable when the
    constructor ``token`` argument is ``None``; sent as
    ``Authorization: token <token>``. The API base URL defaults to
    ``https://gitea.com/api/v1`` and can be overridden with ``base_url``
    (e.g. ``https://codeberg.org/api/v1`` for Codeberg).

    Quirks: the search endpoint returns either a bare list or a dict
    wrapping the results under a ``"data"`` key depending on instance
    version, so both shapes are handled. There is no server-side date,
    language, or boolean filtering — all of that happens client-side (see
    :meth:`search_repos`).
    """

    DEFAULT_BASE_URL = "https://gitea.com/api/v1"

    def __init__(self, token: str | None = None, base_url: str | None = None, **kwargs):
        """Initialize the Gitea client.

        Args:
            token:    Gitea API token. If ``None``, reads from
                      ``GITEA_TOKEN`` env var.
            base_url: API base URL. Defaults to gitea.com
                (``https://gitea.com/api/v1``). A trailing slash is
                stripped.
            **kwargs: Ignored; accepted for factory compatibility.
        """
        self.token = token or os.getenv("GITEA_TOKEN")
        self.base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")

    def _get_headers(self) -> dict:
        """Build request headers for the Gitea REST API.

        Returns:
            ``dict`` with ``Accept: application/json`` and, when
            ``self.token`` is set, ``Authorization: token <token>``
            (Gitea's token scheme, not Bearer).
        """
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"token {self.token}"
        return headers

    def _session(self) -> requests.Session:
        """Build a session carrying the Gitea auth headers.

        Returns:
            A :class:`requests.Session` from
            :func:`~daily_github_pulse.core.http.open_session` (no Bearer
            scheme; the token header is passed via *extra_headers*).
            Callers are responsible for closing it.
        """
        return open_session(None, extra_headers=self._get_headers(), bearer=False)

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
        """Search trending repositories on Gitea/Codeberg.

        Gitea's search API offers no date/activity parameter, so the
        candidate pool is the instance's top-starred repos:
        ``GET /repos/search`` with ``sort=stars``, ``order=desc``.
        Simple keyword terms (``q.keyword`` preferred, else
        ``q.keywords``; wildcard groups containing ``(``/``)`` dropped)
        narrow the candidates via the plain-text ``q`` parameter — and
        because plain text matches ALL words, ``keyword_op="OR"`` with
        multiple terms fetches **one page per term** and merges the
        results (deduplicated by ``full_name``, re-ranked by stars)
        instead of silently narrowing to AND (round 7). The page limit
        is ``min(top_n * 2, 50)``, raised to the full cap of 50 whenever
        a client-side filter (language/boolean/window) is active, since
        those filters shrink the pool. Pagination is not followed:
        matches beyond the page cap can still go unseen. Language is
        *not* sent to the server (Gitea's ``q`` would text-match
        ``language:python``); it is filtered client-side instead.

        The response may be a bare list or a dict wrapping results under
        ``"data"``; both are accepted. Each candidate is normalized to
        :class:`ForgeRepo` (``stargazers_count`` → ``stars``,
        ``html_url`` → ``url``), then filtered client-side by
        :func:`~daily_github_pulse.core.boolean.repo_matches_query`
        (boolean keywords, exclusions, AST) and by exact,
        case-insensitive language equality when ``language`` is set.

        The remaining window checks make each category honest
        (``since_date`` is the ISO date ``today(UTC) - since_days``):
        created within the window → ``"New & Relevant"``; else updated
        within the window → ``"Active & Relevant"``; dormant repos are
        dropped rather than presented as "active". Buckets are truncated
        to ``top_n`` and empty buckets are omitted, so the result may be
        an empty dict.

        Args:
            language:    Language filter, enforced client-side
                (case-insensitive exact match).
            since_days:  Look-back window in days (>= 1, validated).
            top_n:       Max results per category; also scales the
                candidate limit.
            keyword:     Legacy single keyword filter.
            keywords:    Boolean keyword terms.
            keyword_op:  ``"AND"`` or ``"OR"`` connector for ``keywords``.
            keyword_not: Terms to exclude.
            search_in:   Scope fields for the client-side filter.
            bool_query:  Pre-parsed boolean AST.
            query:       Preferred ``SearchQuery``; overrides the kwargs.

        Returns:
            ``dict`` mapping ``"New & Relevant"`` and/or
            ``"Active & Relevant"`` to ``list[ForgeRepo]``; keys with no
            results are absent.

        Raises:
            ValueError: From
                :func:`~daily_github_pulse.forges.base.resolve_search_query`
                on invalid query arguments.
            TypeError: If ``query`` is not a ``SearchQuery``.
            RateLimitError: From ``core.http.get_json`` on HTTP 429 or
                403 with exhausted quota.
            HttpError: From ``core.http.get_json`` on other non-2xx
                statuses (propagated, not swallowed — see the ``finally``
                note in the body).
            requests.RequestException: On transport failures.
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

        search_terms = []
        if q.keyword:
            search_terms.append(q.keyword)
        elif q.keywords:
            search_terms.extend(q.keywords)

        # Wildcard-expanded groups like "(analyse OR analyze)" are not
        # expressible in Gitea's plain-text ``q`` param — sending them
        # literally would match nothing.  Keep only simple terms for
        # candidate narrowing; the client-side filter enforces semantics.
        simple_terms = [t for t in search_terms if not ("(" in t and ")" in t)]

        # A plain-text ``q`` matches documents containing ALL of its
        # words, so space-joining OR terms into one query would silently
        # narrow to AND semantics and drop single-term matches that the
        # client-side filter could never restore. Fetch one page per term
        # and merge instead (round 7). Client-side filters (language,
        # boolean, window) shrink the pool further, so request the full
        # page cap whenever any filter is active. Residual limitation:
        # pagination is not followed, so instances whose matching repos
        # all sit beyond the cap may still under-report.
        op = str(q.keyword_op).strip().upper()
        filters_active = bool(
            q.language or q.keyword or q.keywords or q.keyword_not or q.bool_query
        )
        limit = 50 if filters_active else min(q.top_n * 2, 50)
        if op == "OR" and len(simple_terms) > 1:
            term_queries: list[list[str]] = [[t] for t in simple_terms]
        else:
            term_queries = [simple_terms]

        session = self._session()
        merged: list[dict] = []
        seen_names: set = set()
        try:
            for terms in term_queries:
                params = {
                    "sort": "stars",
                    "order": "desc",
                    "limit": limit,
                }
                if terms:
                    params["q"] = " ".join(terms)
                # NOTE: Gitea's ``q`` does not understand GitHub-style
                # ``language:`` qualifiers — sending them literally would
                # text-match "language:python". Language is filtered
                # client-side below instead (R6-4).
                data = get_json(session, f"{self.base_url}/repos/search", params=params)
                repos_data = data.get("data", []) if isinstance(data, dict) else data
                for r in repos_data:
                    name = r.get("full_name") or ""
                    if not name or name in seen_names:
                        continue
                    seen_names.add(name)
                    merged.append(r)
        finally:
            # Errors propagate (R6-2) — see the note in gitlab.py.
            session.close()

        # Each per-term page arrives star-sorted; the concatenation does
        # not, so re-rank the merged pool before categorising.
        merged.sort(key=lambda r: r.get("stargazers_count") or 0, reverse=True)

        # Categorize: new vs active. Gitea's search API offers no
        # date/activity parameter, so candidates are all-time top-
        # starred; the window checks below are client-side and make
        # each category honest (R6-4): "New" = created in the window,
        # "Active" = updated in the window. Dormant repos are dropped
        # rather than presented as "active".
        since_date = q.since_date
        new_repos = []
        active_repos = []

        for r in merged:
            repo = ForgeRepo(
                forge="gitea",
                id=str(r.get("id") or ""),
                full_name=r.get("full_name") or "",
                stars=r.get("stargazers_count") or 0,
                forks=r.get("forks_count") or 0,
                language=r.get("language"),
                description=r.get("description"),
                created_at=r.get("created_at") or "",
                updated_at=r.get("updated_at") or "",
                url=r.get("html_url") or "",
            )

            # Client-side boolean filter: Gitea's API has no qualifier
            # support, so --keywords / --keyword-not / --bool-query are
            # enforced here instead of being silently ignored.
            if not repo_matches_query(repo, q):
                continue

            if (
                q.language
                and (repo.language or "").lower() != q.language.lower()
            ):
                continue

            # Window checks on the normalised (null-coerced) fields —
            # ``r.get(key, "")`` would yield None for an explicit JSON
            # null and crash the comparison (round 7).
            if repo.created_at >= since_date:
                new_repos.append(repo)
            elif repo.updated_at >= since_date:
                active_repos.append(repo)

        results = {}
        if new_repos:
            results["New & Relevant"] = new_repos[: q.top_n]
        if active_repos:
            results["Active & Relevant"] = active_repos[: q.top_n]

        return results

    def search_developers(
        self,
        language: str | None = None,
        since_days: int = 1,
        top_n: int = 10,
    ) -> list[ForgeUser]:
        """Search users on Gitea/Codeberg.

        Gitea's user search has no activity or language dimension, so
        ``--days`` and ``--language`` cannot be honoured here: the
        result is the instance's most-followed users regardless of the
        requested window (documented limitation, R6-4).

        Implementation: ``GET /users/search`` with
        ``sort=followers_count``, ``order=desc``, ``limit=top_n``, sent
        via plain :func:`requests.get` (15 s timeout) with the
        ``Authorization: token`` header. The response may be a bare list
        or a dict wrapping results under ``"data"``. Each user maps to
        :class:`ForgeUser`: ``login`` → ``login``, ``full_name`` or
        ``name`` → ``name``, ``organization`` → ``company``,
        ``description`` → ``bio``, ``repos_count`` → ``public_repos``,
        ``followers_count``/``following_count`` → ``followers``/
        ``following``, ``html_url`` → ``url``.

        Args:
            language:   Ignored (Gitea's user search has no language
                dimension).
            since_days: Ignored (the window is not applied).
            top_n:      Maximum number of users to return.

        Returns:
            ``list`` of :class:`ForgeUser` (most followers first, at most
            *top_n*).

        Raises:
            requests.HTTPError: From ``raise_for_status`` on non-2xx
                responses.
            requests.RequestException: On transport failures (timeout,
                connection errors).
        """
        params: dict[str, Any] = {
            "sort": "followers_count",
            "order": "desc",
            "limit": top_n,
        }
        resp = requests.get(
            f"{self.base_url}/users/search",
            headers=self._get_headers(),
            params=params,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        users_data = data.get("data", []) if isinstance(data, dict) else data

        users = []
        for u in users_data[:top_n]:
            users.append(ForgeUser(
                forge="gitea",
                login=u.get("login", ""),
                name=u.get("full_name") or u.get("name"),
                company=u.get("organization"),
                location=u.get("location"),
                bio=u.get("description"),
                public_repos=u.get("repos_count", 0),
                followers=u.get("followers_count", 0),
                following=u.get("following_count", 0),
                url=u.get("html_url", ""),
            ))

        return users

    def fetch_readme(self, full_name: str, max_chars: int = 800) -> str:
        """Fetch README snippet from Gitea/Codeberg.

        Tries multiple README filenames in parallel for speed, but
        resolves them in candidate order so the winner is deterministic
        (whichever request *finishes* first must not decide when several
        variants exist).

        Implementation: for each candidate in
        ``["README", "README.md", "README.MD", "README.rst",
        "README.txt"]``, ``GET /repos/{full_name}/raw/{candidate}`` is
        issued concurrently via a
        :class:`~concurrent.futures.ThreadPoolExecutor` (one worker per
        candidate, 10 s timeout each). The futures are then scanned in
        candidate order and the first successful response's text is
        returned truncated to *max_chars* — priority order, not
        completion order.

        Args:
            full_name: Repository owner/name, e.g. ``"user/repo"``.
            max_chars: Maximum number of characters to return.

        Returns:
            The first found README variant's text truncated to
            *max_chars*, or ``""`` when no candidate exists or every
            request failed — this method never raises.
        """
        from concurrent.futures import ThreadPoolExecutor

        candidates = ["README", "README.md", "README.MD", "README.rst", "README.txt"]

        def _try(name: str) -> tuple[str, str | None]:
            """Fetch one README variant; return it with its content or None.

            Args:
                name: README filename to probe, e.g. ``"README.md"``.

            Returns:
                ``(name, content)`` where *content* is the response text
                truncated to ``max_chars`` on HTTP 200, else ``None``
                (non-200 status, request exception, or decode error —
                all swallowed).
            """
            try:
                resp = requests.get(
                    f"{self.base_url}/repos/{full_name}/raw/{name}",
                    headers=self._get_headers(),
                    timeout=10,
                )
                if resp.status_code == 200:
                    return name, resp.text[:max_chars]
            except (requests.RequestException, UnicodeDecodeError):
                pass
            return name, None

        with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
            futures = {name: pool.submit(_try, name) for name in candidates}
            for name in candidates:  # priority order, not completion order
                _, content = futures[name].result()
                if content is not None:
                    return content
        return ""

    def get_token_env_var(self) -> str:
        """Return the env var name for Gitea token.

        Returns:
            ``"GITEA_TOKEN"`` — the environment variable
            :meth:`__init__` falls back to when no token is passed.
        """
        return "GITEA_TOKEN"
