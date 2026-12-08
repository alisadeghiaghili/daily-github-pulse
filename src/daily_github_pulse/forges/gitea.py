#!/usr/bin/env python3
"""
forges/gitea.py — Gitea/Codeberg forge implementation.

Implements the ForgeClient interface for Gitea-compatible APIs
(Codeberg, Gitea instances, etc.).
"""

from __future__ import annotations

import os
from typing import Any

import requests

from daily_github_pulse.core.boolean import repo_matches_query
from daily_github_pulse.core.http import RateLimitError, get_json, open_session
from daily_github_pulse.core.query import SearchQuery

from .base import ForgeClient, ForgeRepo, ForgeUser, resolve_search_query
from . import register_forge


@register_forge("gitea")
class GiteaClient(ForgeClient):
    """Gitea/Codeberg API client implementing the ForgeClient interface.

    Uses the Gitea REST API v1. Supports any Gitea-compatible instance.
    """

    DEFAULT_BASE_URL = "https://gitea.com/api/v1"

    def __init__(self, token: str | None = None, base_url: str | None = None, **kwargs):
        """Initialize the Gitea client.

        Args:
            token:    Gitea API token. If ``None``, reads from
                      ``GITEA_TOKEN`` env var.
            base_url: API base URL. Defaults to gitea.com.
        """
        self.token = token or os.getenv("GITEA_TOKEN")
        self.base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")

    def _get_headers(self) -> dict:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"token {self.token}"
        return headers

    def _session(self) -> requests.Session:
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
        """Search trending repositories on Gitea/Codeberg."""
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

        params = {
            "sort": "stars",
            "order": "desc",
            "limit": min(q.top_n * 2, 50),
        }
        if simple_terms:
            params["q"] = " ".join(simple_terms)
        if q.language:
            params["q"] = f"{params.get('q', '')} language:{q.language}".strip()

        session = self._session()
        try:
            data = get_json(session, f"{self.base_url}/repos/search", params=params)
            repos_data = data.get("data", []) if isinstance(data, dict) else data
        except RateLimitError:
            raise
        except Exception as exc:
            import sys as _sys

            print(f"  ⚠  Gitea search failed: {exc}", file=_sys.stderr)
            return {}
        finally:
            session.close()

        # Categorize: new vs active
        since_date = q.since_date
        new_repos = []
        active_repos = []

        for r in repos_data[: q.top_n * 2]:
            repo = ForgeRepo(
                forge="gitea",
                id=str(r.get("id", "")),
                full_name=r.get("full_name", ""),
                stars=r.get("stargazers_count", 0),
                forks=r.get("forks_count", 0),
                language=r.get("language"),
                description=r.get("description"),
                created_at=r.get("created_at", ""),
                updated_at=r.get("updated_at", ""),
                url=r.get("html_url", ""),
            )

            # Client-side boolean filter: Gitea's API has no qualifier
            # support, so --keywords / --keyword-not / --bool-query are
            # enforced here instead of being silently ignored.
            if not repo_matches_query(repo, q):
                continue

            created = r.get("created_at", "")
            if created >= since_date:
                new_repos.append(repo)
            else:
                active_repos.append(repo)

        results = {}
        if new_repos:
            results["New & Relevant"] = new_repos[: q.top_n]
        if active_repos:
            results["Active & Relevant"] = active_repos[: q.top_n]

        # If no categories populated, use a single category
        if not results:
            all_repos = new_repos + active_repos
            if all_repos:
                results["Trending Repositories"] = all_repos[: q.top_n]

        return results

    def search_developers(
        self,
        language: str | None = None,
        since_days: int = 1,
        top_n: int = 10,
    ) -> list[ForgeUser]:
        """Search users on Gitea/Codeberg."""
        try:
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
        except requests.RequestException:
            return []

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
        """
        from concurrent.futures import ThreadPoolExecutor

        candidates = ["README", "README.md", "README.MD", "README.rst", "README.txt"]

        def _try(name: str) -> tuple[str, str | None]:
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
        """Return the env var name for Gitea token."""
        return "GITEA_TOKEN"
