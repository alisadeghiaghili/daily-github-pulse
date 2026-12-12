"""
forges/gitlab.py — GitLab forge implementation.

Implements the :class:`~daily_github_pulse.forges.base.ForgeClient`
interface for GitLab's REST API v4 (``https://gitlab.com/api/v4`` by
default; any self-hosted instance can be targeted via the ``base_url``
constructor argument).

GitLab has no native "trending" or qualifier-aware search for projects,
so ``search_repos`` approximates it: projects are listed with
``order_by=last_activity_at`` filtered by ``last_activity_after`` (the
look-back window), simple keyword terms are sent through the plain-text
``search`` parameter, and boolean semantics (``keywords``/``keyword_not``/
``bool_query``) plus language filtering are enforced client-side with
:func:`~daily_github_pulse.core.boolean.repo_matches_query`. User search
(``GET /users``) exposes no follower counts, so GitLab users always carry
``followers=0`` — a documented limitation that ranks them last in
multi-forge merges.

Authentication: a GitLab personal access token from the ``GITLAB_TOKEN``
environment variable (or the ``token`` constructor argument), sent as the
``PRIVATE-TOKEN`` header. The token is optional; without it only public
data is reachable. HTTP failures from search calls surface as
:class:`~daily_github_pulse.core.http.RateLimitError` /
:class:`~daily_github_pulse.core.http.HttpError` via ``core.http.get_json``.

Key exports: :class:`GitLabClient` (registered under the name
``"gitlab"``).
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


@register_forge("gitlab")
class GitLabClient(ForgeClient):
    """GitLab API client implementing the ForgeClient interface.

    Uses the GitLab REST API v4 for project and user search. Registered
    under the forge name ``"gitlab"``.

    Token: read from the ``GITLAB_TOKEN`` environment variable when the
    constructor ``token`` argument is ``None``; sent as the
    ``PRIVATE-TOKEN`` header. The API base URL defaults to
    ``https://gitlab.com/api/v4`` and can be overridden with ``base_url``
    for self-hosted instances.

    Quirks: GitLab's ``/projects`` endpoint has no star-threshold,
    date-created, or qualifier filters, so trending is approximated with
    ``order_by=last_activity_at`` + ``last_activity_after`` and the rest
    (boolean keywords, language) is enforced client-side. Project list
    payloads never include a ``language`` field, so normalized repos from
    GitLab always have ``language=None``.
    """

    DEFAULT_BASE_URL = "https://gitlab.com/api/v4"

    def __init__(self, token: str | None = None, base_url: str | None = None, **kwargs):
        """Initialize the GitLab client.

        Args:
            token:    GitLab personal access token. If ``None``, reads from
                      ``GITLAB_TOKEN`` env var.
            base_url: API base URL. Defaults to gitlab.com
                (``https://gitlab.com/api/v4``). A trailing slash is
                stripped.
            **kwargs: Ignored; accepted for factory compatibility.
        """
        self.token = token or os.getenv("GITLAB_TOKEN")
        self.base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")

    def _get_headers(self) -> dict:
        """Build request headers for GitLab REST API v4.

        Returns:
            ``dict`` with ``Accept: application/json`` and, when
            ``self.token`` is set, ``PRIVATE-TOKEN: <token>`` (GitLab's
            token header, not ``Authorization``).
        """
        headers = {"Accept": "application/json"}
        if self.token:
            headers["PRIVATE-TOKEN"] = self.token
        return headers

    def _session(self) -> requests.Session:
        """Build a session carrying the GitLab auth headers.

        Returns:
            A :class:`requests.Session` from
            :func:`~daily_github_pulse.core.http.open_session` (no Bearer
            scheme; the ``PRIVATE-TOKEN`` header is passed via
            *extra_headers*). Callers are responsible for closing it.
        """
        return open_session(
            None,
            extra_headers=self._get_headers(),
            bearer=False,
        )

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
        """Search trending projects on GitLab.

        GitLab doesn't have a native "trending" endpoint, so we search
        projects sorted by stars, filtered by recent activity.

        Implementation details: ``GET /projects`` is called with
        ``order_by=last_activity_at``, ``sort=desc`` and
        ``last_activity_after=<since_date>T00:00:00Z`` (the look-back
        window, ``SearchQuery.since_date``). Keyword terms are sent
        through the plain-text ``search`` parameter: ``q.keyword`` wins
        over ``q.keywords``, wildcard-expanded groups (terms containing
        both ``(`` and ``)``) are dropped because they would be matched
        literally. Because plain text matches ALL words,
        ``keyword_op="OR"`` with multiple terms fetches **one page per
        term** and merges the results (deduplicated by
        ``path_with_namespace``, re-ranked by stars) instead of silently
        narrowing to AND (round 7). ``per_page`` is ``min(top_n * 2,
        100)``, raised to the full cap of 100 whenever a client-side
        filter is active; pagination is not followed. If ``language`` is
        set, the lowercased language name is appended to ``search`` as
        an extra free-text term (GitLab has no language qualifier).

        Each project is normalized to :class:`ForgeRepo` (``id`` →
        ``id``, ``path_with_namespace`` → ``full_name``, ``star_count`` →
        ``stars``, ``last_activity_at`` → ``updated_at``; ``language`` is
        always ``None`` because the list payload never includes it).
        ``repo_matches_query`` then enforces the boolean keyword
        semantics client-side (GitLab's API has no qualifier support),
        and surviving projects are bucketed by ``created_at``: created
        within the window → ``"New & Relevant"``, otherwise →
        ``"Active & Relevant"``. Each bucket is truncated to ``top_n``;
        empty buckets are omitted from the result, so the returned dict
        may be empty.

        Args:
            language:    Language filter, applied as a free-text search
                term (case-insensitive on GitLab's side).
            since_days:  Look-back window in days (>= 1, validated).
            top_n:       Max results per category; also scales the
                candidate page size.
            keyword:     Legacy single keyword filter.
            keywords:    Boolean keyword terms.
            keyword_op:  ``"AND"`` or ``"OR"`` connector for ``keywords``.
            keyword_not: Terms to exclude.
            search_in:   Scope fields for the client-side filter
                (``name``, ``description``, ``readme``).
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
        since_date = q.since_date

        search_terms = []
        if q.keyword:
            search_terms.append(q.keyword)
        elif q.keywords:
            search_terms.extend(q.keywords)

        # GitLab's ``search`` param is a plain-text match; wildcard-expanded
        # groups like "(analyse OR analyze)" would be searched literally and
        # match nothing.  Send only simple terms to narrow candidates — the
        # client-side filter below enforces the exact boolean semantics.
        simple_terms = [t for t in search_terms if not ("(" in t and ")" in t)]

        # A plain-text ``search`` matches projects containing ALL of its
        # words, so space-joining OR terms into one query would silently
        # narrow to AND semantics. Fetch one page per term and merge
        # instead (round 7). The page size is raised to the full cap
        # whenever a client-side filter is active, since those filters
        # shrink the pool. Residual limitation: pagination is not
        # followed, so matches beyond the page cap can go unseen.
        op = str(q.keyword_op).strip().upper()
        filters_active = bool(
            q.language or q.keyword or q.keywords or q.keyword_not or q.bool_query
        )
        per_page = 100 if filters_active else min(q.top_n * 2, 100)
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
                    "order_by": "last_activity_at",
                    "sort": "desc",
                    "per_page": per_page,
                    "last_activity_after": f"{since_date}T00:00:00Z",
                }
                search_parts = list(terms)
                if q.language:
                    # GitLab has no language qualifier; the lowercased
                    # language name rides along as a free-text term.
                    search_parts.append(q.language.lower())
                if search_parts:
                    params["search"] = " ".join(search_parts)
                projects = get_json(session, f"{self.base_url}/projects", params=params)
                for p in projects:
                    name = p.get("path_with_namespace") or ""
                    if not name or name in seen_names:
                        continue
                    seen_names.add(name)
                    merged.append(p)
        finally:
            # Errors propagate (R6-2): the CLI turns them into a clean
            # one-line failure + exit 1, and multi-forge mode keeps its
            # per-forge warn-and-continue semantics.
            session.close()

        # Each per-term page arrives activity-sorted; the concatenation
        # does not, so re-rank the merged pool by stars before
        # categorising.
        merged.sort(key=lambda p: p.get("star_count") or 0, reverse=True)

        # Categorize results
        new_repos = []
        active_repos = []

        for p in merged:
            repo = ForgeRepo(
                forge="gitlab",
                id=str(p.get("id") or ""),
                full_name=p.get("path_with_namespace") or "",
                stars=p.get("star_count") or 0,
                forks=p.get("forks_count") or 0,
                language=None,
                description=p.get("description"),
                created_at=p.get("created_at") or "",
                updated_at=p.get("last_activity_at") or "",
                url=p.get("web_url") or "",
            )

            # Client-side boolean filter: GitLab's API has no qualifier
            # support, so --keywords / --keyword-not / --bool-query are
            # enforced here instead of being silently ignored.
            if not repo_matches_query(repo, q):
                continue

            # Window check on the normalised (null-coerced) field —
            # ``p.get(key, "")`` would yield None for an explicit JSON
            # null and crash the comparison (round 7).
            if repo.created_at >= since_date:
                new_repos.append(repo)
            else:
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
        """Search users on GitLab.

        GitLab has no "trending developers" endpoint and no public
        follower counts, so this returns the *newest* users with
        ``followers=0`` (documented limitation — multi-forge merges sort
        by followers, so GitLab users rank last by construction).
        ``--language`` and ``--days`` cannot be honoured here.

        Implementation: a single ``GET /users`` call with
        ``order_by=created_at``, ``sort=desc``, ``per_page=top_n``, sent
        via plain :func:`requests.get` (15 s timeout) with the
        ``PRIVATE-TOKEN`` header. Each user is mapped to
        :class:`ForgeUser`: ``username`` → ``login``,
        ``organization`` → ``company``, ``projects_count`` →
        ``public_repos``, ``web_url`` → ``url``; ``bio`` and ``location``
        pass through, and ``followers``/``following`` are hardcoded to
        ``0`` because the list endpoint does not expose them.

        Args:
            language:   Ignored (GitLab's user list has no language
                dimension).
            since_days: Ignored (the window is not applied).
            top_n:      Maximum number of users to return.

        Returns:
            ``list`` of :class:`ForgeUser` (newest first, at most
            *top_n*), each with ``followers=0`` and ``following=0``.

        Raises:
            requests.HTTPError: From ``raise_for_status`` on non-2xx
                responses.
            requests.RequestException: On transport failures (timeout,
                connection errors).
        """
        params: dict[str, Any] = {
            "order_by": "created_at",
            "sort": "desc",
            "per_page": top_n,
        }
        resp = requests.get(
            f"{self.base_url}/users",
            headers=self._get_headers(),
            params=params,
            timeout=15,
        )
        resp.raise_for_status()
        users_data = resp.json()

        users = []
        for u in users_data[:top_n]:
            users.append(ForgeUser(
                forge="gitlab",
                login=u.get("username", ""),
                name=u.get("name"),
                company=u.get("organization"),
                location=u.get("location"),
                bio=u.get("bio"),
                public_repos=u.get("projects_count", 0),
                followers=0,  # GitLab API doesn't expose follower count in list
                following=0,
                url=u.get("web_url", ""),
            ))

        return users

    def fetch_readme(self, full_name: str, max_chars: int = 800) -> str:
        """Fetch README snippet from GitLab.

        Uses the GitLab files API: ``GET /projects/{url-encoded
        full_name}/repository/files/README.md/raw``. GitLab addresses
        repository files by their URL-encoded path, so ``full_name``
        (e.g. ``"group/sub/project"``) is percent-encoded with
        ``urllib.parse.quote(..., safe="")``. If the ``README.md`` probe
        returns 404 or 400, the common variants ``readme.md``,
        ``Readme.md`` and ``README.rst`` are tried in order; the first
        200 response wins. 10-second timeout per request.

        Args:
            full_name: Project path with namespace, e.g.
                ``"gitlab-org/gitlab"``.
            max_chars: Maximum number of characters to return.

        Returns:
            The README text truncated to *max_chars*, or ``""`` when no
            variant exists or any request/decoding error occurs — this
            method never raises.
        """
        try:
            # GitLab uses URL-encoded project path
            import urllib.parse
            encoded_path = urllib.parse.quote(full_name, safe="")
            resp = requests.get(
                f"{self.base_url}/projects/{encoded_path}/repository/files/README.md/raw",
                headers=self._get_headers(),
                timeout=10,
            )
            if resp.status_code in (404, 400):
                # Try common README variants
                for name in ["readme.md", "Readme.md", "README.rst"]:
                    resp = requests.get(
                        f"{self.base_url}/projects/{encoded_path}/repository/files/{urllib.parse.quote(name, safe='')}/raw",
                        headers=self._get_headers(),
                        timeout=10,
                    )
                    if resp.status_code == 200:
                        break
            if resp.status_code != 200:
                return ""
            return resp.text[:max_chars]
        except (requests.RequestException, UnicodeDecodeError):
            return ""

    def get_token_env_var(self) -> str:
        """Return the env var name for GitLab token.

        Returns:
            ``"GITLAB_TOKEN"`` — the environment variable
            :meth:`__init__` falls back to when no token is passed.
        """
        return "GITLAB_TOKEN"
