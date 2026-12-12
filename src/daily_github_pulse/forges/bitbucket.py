"""
forges/bitbucket.py — Bitbucket forge implementation.

Implements the :class:`~daily_github_pulse.forges.base.ForgeClient`
interface for the Bitbucket REST API v2.0
(``https://api.bitbucket.org/2.0``).

Bitbucket is the weakest forge here: there is no trending endpoint, no
server-side date filter, no language qualifier, no boolean search, and
no public user-search endpoint at all (``search_developers`` returns an
empty list). ``search_repos`` is therefore best effort — it requests
``GET /repositories`` sorted by ``-stargazers_count`` with a free-text
``q`` term, but those parameters are not documented v2 capabilities and
may be silently ignored (R6-5). Boolean keyword semantics, language
matching, and the "New" vs "Active" categorization are all enforced
client-side against ``created_on``/``updated_on``.

Authentication: Bitbucket uses HTTP basic auth with *both* a username
(``BITBUCKET_USER`` env var or ``username`` argument) and an app password
(``BITBUCKET_APP_PASSWORD`` env var, or the ``token``/``app_password``
arguments). Without credentials the public API is still reachable.
HTTP failures from search calls surface as
:class:`~daily_github_pulse.core.http.RateLimitError` /
:class:`~daily_github_pulse.core.http.HttpError` via ``core.http.get_json``.

Key exports: :class:`BitbucketClient` (registered under the name
``"bitbucket"``).
"""

from __future__ import annotations

import os

import requests

from daily_github_pulse.core.boolean import repo_matches_query
from daily_github_pulse.core.http import get_json, open_session
from daily_github_pulse.core.query import SearchQuery

from .base import ForgeClient, ForgeRepo, ForgeUser, resolve_search_query
from .registry import register_forge


@register_forge("bitbucket")
class BitbucketClient(ForgeClient):
    """Bitbucket API client implementing the ForgeClient interface.

    Uses the Bitbucket REST API v2.0 for repository and user search.
    Registered under the forge name ``"bitbucket"``.

    Authentication is HTTP basic auth requiring both a username and an
    app password (see :meth:`__init__` for the env vars). Note that
    ``get_token_env_var`` returns a combined string because a single
    variable name would be misleading.

    Quirks: ``GET /repositories`` results wrap the payload under a
    ``"values"`` key; repos carry ``stargazers_count``/``forks_count``,
    ``created_on``/``updated_on`` timestamps, and the HTML URL nested
    under ``links.html.href``. There is no user search, and the sort/``q``
    parameters used by :meth:`search_repos` are undocumented and may be
    ignored by the API (best effort, R6-5).
    """

    BASE_URL = "https://api.bitbucket.org/2.0"

    def __init__(
        self,
        token: str | None = None,
        username: str | None = None,
        app_password: str | None = None,
        **kwargs,
    ):
        """Initialize the Bitbucket client.

        Args:
            token:       Bitbucket app password (used as basic auth).
                         Honoured as an override for ``app_password``.
            username:    Bitbucket username (for basic auth). If
                         ``None``, reads from the ``BITBUCKET_USER``
                         env var.
            app_password: Bitbucket app password (for basic auth). If
                         both this and ``token`` are ``None``, reads from
                         the ``BITBUCKET_APP_PASSWORD`` env var.
            **kwargs:    Ignored; accepted for factory compatibility.
        """
        self.username = username or os.getenv("BITBUCKET_USER")
        self.app_password = (
            token
            or app_password
            or os.getenv("BITBUCKET_APP_PASSWORD")
        )

    def _get_auth(self) -> tuple[str, str] | None:
        """Return (username, app_password) for basic auth, or None.

        Returns:
            The ``(username, app_password)`` tuple when both are set,
            otherwise ``None`` (requests then run unauthenticated).
        """
        if self.username and self.app_password:
            return (self.username, self.app_password)
        return None

    def _session(self) -> requests.Session:
        """Build a session with Bitbucket basic auth, when available.

        Returns:
            A :class:`requests.Session` from
            :func:`~daily_github_pulse.core.http.open_session` (no Bearer
            scheme) whose ``auth`` attribute is set to the basic-auth
            tuple from :meth:`_get_auth` when credentials exist. Callers
            are responsible for closing it.
        """
        session = open_session(None, bearer=False)
        auth = self._get_auth()
        if auth:
            session.auth = auth
        return session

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
        """Search repositories on Bitbucket.

        Bitbucket doesn't have a "trending" endpoint, so we search
        repositories sorted by stars (watchers) with date filtering.

        Best effort (R6-5): ``GET /repositories`` is called with
        ``sort=-stargazers_count``, ``pagelen=min(top_n * 2, 50)`` and —
        when simple keyword terms exist — a free-text ``q`` (simple
        terms only: ``q.keyword`` preferred, else ``q.keywords``;
        wildcard groups containing ``(``/``)`` are dropped because they
        are not expressible in Bitbucket's ``q``). Because plain text
        matches ALL words, ``keyword_op="OR"`` with multiple terms
        fetches **one page per term** and merges the results
        (deduplicated by ``full_name``, re-ranked by stars) instead of
        silently narrowing to AND (round 7); ``pagelen`` is raised to
        the full cap of 50 whenever a client-side filter is active, and
        pagination is not followed. Neither ``sort`` nor ``q`` is a
        documented v2 capability for this endpoint, so the API may
        silently ignore them; the returned list may therefore be in
        arbitrary order.

        Results are read from the payload's ``"values"`` key (dict
        responses only) and normalized to :class:`ForgeRepo`:
        ``uuid`` → ``id``, ``full_name``, ``stargazers_count`` →
        ``stars``, ``created_on`` → ``created_at``, ``updated_on`` →
        ``updated_at``, and the HTML URL from ``links.html.href``.

        Boolean semantics are enforced client-side by
        :func:`~daily_github_pulse.core.boolean.repo_matches_query`,
        plus exact case-insensitive language matching. Since there is no
        server-side date filter either, the window checks
        (``since_date`` = ISO date ``today(UTC) - since_days``) are
        client-side: created within the window → ``"New & Relevant"``;
        else updated within the window → ``"Active & Relevant"``;
        dormant repos are dropped rather than presented as "active"
        (R6-4). Buckets are truncated to ``top_n`` and empty buckets are
        omitted, so the result may be an empty dict.

        Args:
            language:    Language filter, enforced client-side.
            since_days:  Look-back window in days (>= 1, validated).
            top_n:       Max results per category; also scales the
                candidate page length.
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
        since_date = q.since_date

        search_terms = []
        if q.keyword:
            search_terms.append(q.keyword)
        elif q.keywords:
            search_terms.extend(q.keywords)

        # Wildcard-expanded groups like "(analyse OR analyze)" are not
        # expressible in Bitbucket's plain-text ``q`` param — sending them
        # literally would match nothing.  Keep only simple terms for
        # candidate narrowing; the client-side filter enforces semantics.
        simple_terms = [t for t in search_terms if not ("(" in t and ")" in t)]

        # NOTE (R6-5): ``sort=-stargazers_count`` and the free-text ``q``
        # parameter are not documented Bitbucket v2 capabilities for
        # GET /repositories — the API may silently ignore them, which
        # makes this search best effort. Boolean/keyword semantics are
        # still enforced client-side below.
        #
        # A plain-text ``q`` matches documents containing ALL of its
        # words, so ``keyword_op="OR"`` with multiple terms fetches one
        # page per term and merges the results (deduplicated by
        # ``full_name``, re-ranked by stars) instead of silently
        # narrowing to AND (round 7). ``pagelen`` is raised to the full
        # cap whenever a client-side filter is active; pagination is not
        # followed.
        op = str(q.keyword_op).strip().upper()
        filters_active = bool(
            q.language or q.keyword or q.keywords or q.keyword_not or q.bool_query
        )
        pagelen = 50 if filters_active else min(q.top_n * 2, 50)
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
                    "sort": "-stargazers_count",
                    "pagelen": pagelen,
                }
                if terms:
                    params["q"] = " ".join(terms)
                data = get_json(session, f"{self.BASE_URL}/repositories", params=params)
                repos_data = data.get("values", []) if isinstance(data, dict) else []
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

        # Categorize results. Bitbucket offers no server-side date
        # filter either, so — like Gitea — the window checks are
        # client-side: "New" = created in the window, "Active" =
        # updated in the window; dormant repos are dropped rather than
        # presented as "active" (R6-4).
        new_repos = []
        active_repos = []

        for r in merged:
            links = r.get("links") or {}
            html = links.get("html") or {}

            repo = ForgeRepo(
                forge="bitbucket",
                id=str(r.get("uuid") or ""),
                full_name=r.get("full_name") or "",
                stars=r.get("stargazers_count") or 0,
                forks=r.get("forks_count") or 0,
                language=r.get("language"),
                description=r.get("description"),
                created_at=r.get("created_on") or "",
                updated_at=r.get("updated_on") or "",
                url=html.get("href") or "",
            )

            # Client-side boolean filter: Bitbucket's API has no qualifier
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
        """Search users on Bitbucket.

        Bitbucket doesn't have a user search endpoint like GitHub,
        so this returns an empty list for now.

        Args:
            language:   Ignored.
            since_days: Ignored.
            top_n:      Ignored.

        Returns:
            An empty ``list`` — Bitbucket API v2 exposes no public user
            search, so no developers are ever returned for this forge.
        """
        # Bitbucket API v2 doesn't have a public user search endpoint
        return []

    def fetch_readme(self, full_name: str, max_chars: int = 800) -> str:
        """Fetch README snippet from Bitbucket.

        Best effort: tries common README names on both ``main`` and
        ``master`` (R6-5 — the old code only probed ``master`` and so
        returned nothing for every ``main``-default repo).

        Implementation: for each name in ``["README.md", "README.rst",
        "README.txt", "README"]`` and each branch in ``("main",
        "master")`` (name-major, branch-minor order), requests ``GET
        /repositories/{full_name}/src/{branch}/{name}`` with the basic
        auth tuple (10 s timeout). The first HTTP 200 response wins and
        its text is truncated to *max_chars*.

        Args:
            full_name: Repository owner/name, e.g. ``"user/repo"``.
            max_chars: Maximum number of characters to return.

        Returns:
            The first found README variant's text truncated to
            *max_chars*, or ``""`` when no variant exists on either
            branch or any request/decoding error occurs — this method
            never raises.
        """
        try:
            for name in ["README.md", "README.rst", "README.txt", "README"]:
                for branch in ("main", "master"):
                    resp = requests.get(
                        f"{self.BASE_URL}/repositories/{full_name}/src/{branch}/{name}",
                        auth=self._get_auth(),
                        timeout=10,
                    )
                    if resp.status_code == 200:
                        return resp.text[:max_chars]
            return ""
        except (requests.RequestException, UnicodeDecodeError):
            return ""

    def get_token_env_var(self) -> str:
        """Return the env var names for Bitbucket basic auth.

        Bitbucket needs *both* a username and an app password — a single
        env var name would be misleading (R6-11).

        Returns:
            ``"BITBUCKET_USER + BITBUCKET_APP_PASSWORD"`` — the combined
            description of the two environment variables that
            :meth:`__init__` falls back to.
        """
        return "BITBUCKET_USER + BITBUCKET_APP_PASSWORD"
