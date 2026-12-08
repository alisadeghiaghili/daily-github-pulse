"""
tests/test_gitlab.py — Tests for the GitLab forge implementation.

Covers ``daily_github_pulse.forges.gitlab.GitLabClient``: token/base-URL
construction, project search normalisation, the client-side keyword
include/exclude filtering GitLab's API cannot express, wildcard-group
query hygiene, HTTP error propagation, README fetching, and developer
search.

All API calls are mocked (``get_json`` and ``requests.get`` are patched) —
no network access is required.

Run:
    pytest tests/test_gitlab.py -v
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from daily_github_pulse.forges.gitlab import GitLabClient
from daily_github_pulse.forges.base import ForgeRepo, ForgeUser


@pytest.fixture()
def client():
    """Provide a GitLabClient with a test token.

    Returns:
        A ``GitLabClient`` authenticated with "glpat_test_token" — no
        network calls are made by the fixture.
    """
    return GitLabClient(token="glpat_test_token")


@pytest.fixture()
def sample_project():
    """Provide a raw GitLab API project payload.

    Returns:
        A dict shaped like the GitLab projects response for one project,
        using GitLab's field names (path_with_namespace, star_count,
        last_activity_at, web_url).
    """
    return {
        "id": 12345,
        "path_with_namespace": "owner/repo",
        "star_count": 5000,
        "forks_count": 200,
        "description": "A test project",
        "created_at": "2025-01-01T00:00:00Z",
        "last_activity_at": "2026-06-01T00:00:00Z",
        "web_url": "https://gitlab.com/owner/repo",
    }


class TestGitLabClient:
    """Unit tests for GitLabClient construction and search behaviour.

    These verify credential/base-URL handling, project normalisation to
    ForgeRepo, client-side keyword include/exclude filtering (GitLab's
    search has no qualifiers), that wildcard-expanded groups are never
    sent as literal search text, error propagation, and README/developer
    fetching.
    """

    def test_init_with_token(self):
        """An explicit token arg is stored on the client.

        Constructing with token="glpat_test" must set client.token to it;
        catches the constructor dropping the token.
        """
        client = GitLabClient(token="glpat_test")
        assert client.token == "glpat_test"

    def test_init_reads_env_var(self, monkeypatch):
        """The token falls back to the GITLAB_TOKEN env var.

        With no constructor arg, the client reads GITLAB_TOKEN from the
        environment; catches the env fallback being removed or misnamed.
        """
        monkeypatch.setenv("GITLAB_TOKEN", "glpat_env")
        client = GitLabClient()
        assert client.token == "glpat_env"

    def test_custom_base_url(self):
        """A custom base_url is honoured for self-hosted GitLab.

        Passing base_url="https://my-gitlab.com/api/v4" must be stored
        verbatim; catches self-hosted instances being forced onto
        gitlab.com.
        """
        client = GitLabClient(token="test", base_url="https://my-gitlab.com/api/v4")
        assert client.base_url == "https://my-gitlab.com/api/v4"

    def test_get_token_env_var(self, client):
        """get_token_env_var reports the credential env var name.

        It must return "GITLAB_TOKEN" — the name surfaced in CLI help and
        error messages; catches the advertised name drifting from the one
        actually read.
        """
        assert client.get_token_env_var() == "GITLAB_TOKEN"

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_search_repos(self, mock_get, client, sample_project):
        """A mocked project payload normalises to ForgeRepo objects.

        With get_json returning [sample_project], results must be
        non-empty and every entry a ForgeRepo tagged forge="gitlab";
        catches broken payload-to-model mapping or a wrong forge tag.
        """
        mock_get.return_value = [sample_project]

        results = client.search_repos(since_days=1, top_n=5)

        assert len(results) > 0
        for repos in results.values():
            for repo in repos:
                assert isinstance(repo, ForgeRepo)
                assert repo.forge == "gitlab"

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_search_repos_empty(self, mock_get, client):
        """An empty API payload yields an empty result dict.

        With get_json returning [], search_repos must return {} — not
        None and not an error; catches empty-result handling regressions.
        """
        mock_get.return_value = []

        results = client.search_repos(since_days=1, top_n=5)
        assert results == {}

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_search_repos_propagates_http_errors(self, mock_get, client):
        """API failures propagate instead of becoming empty success (R6-2).

        When get_json raises HttpError (HTTP 500), search_repos must
        re-raise it so the CLI can exit cleanly; catches errors being
        swallowed into a misleading empty result.
        """
        from daily_github_pulse.core.http import HttpError

        mock_get.side_effect = HttpError("HTTP 500", status_code=500)
        with pytest.raises(HttpError):
            client.search_repos(top_n=5)

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_search_repos_client_side_keyword_filter(self, mock_get, client):
        """keywords filter client-side since GitLab lacks qualifiers.

        Given two projects where only one description matches "LLM",
        search_repos(keywords=["LLM"]) must return just
        "owner/llm-toolkit"; catches --keywords being ignored on GitLab.
        """
        mock_get.return_value = [
            {
                "id": 1,
                "path_with_namespace": "owner/llm-toolkit",
                "star_count": 100,
                "forks_count": 5,
                "description": "A toolkit for LLM agents",
                "created_at": "2025-01-01T00:00:00Z",
                "last_activity_at": "2026-06-01T00:00:00Z",
                "web_url": "https://gitlab.com/owner/llm-toolkit",
            },
            {
                "id": 2,
                "path_with_namespace": "owner/db-tools",
                "star_count": 90,
                "forks_count": 2,
                "description": "Database utilities",
                "created_at": "2025-01-01T00:00:00Z",
                "last_activity_at": "2026-06-01T00:00:00Z",
                "web_url": "https://gitlab.com/owner/db-tools",
            },
        ]

        results = client.search_repos(keywords=["LLM"], top_n=5)
        names = [r.full_name for repos in results.values() for r in repos]
        assert names == ["owner/llm-toolkit"]

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_search_repos_client_side_not_filter(self, mock_get, client):
        """keyword_not excludes matching projects client-side.

        With keywords=["LLM"] and keyword_not=["benchmark"], the single
        "LLM benchmark suite" project matches the include but hits the
        exclude, so the result must be {}; catches the NOT filter being
        ignored.
        """
        mock_get.return_value = [
            {
                "id": 1,
                "path_with_namespace": "owner/benchmark-suite",
                "star_count": 100,
                "forks_count": 5,
                "description": "LLM benchmark suite",
                "created_at": "2025-01-01T00:00:00Z",
                "last_activity_at": "2026-06-01T00:00:00Z",
                "web_url": "https://gitlab.com/owner/benchmark-suite",
            },
        ]

        results = client.search_repos(keywords=["LLM"], keyword_not=["benchmark"], top_n=5)
        assert results == {}

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_search_repos_wildcard_group_not_sent_literally(self, mock_get, client):
        """A wildcard-expanded group is not sent as literal search text.

        With keywords=["(analyse OR analyze)"], the request params must
        contain no "search" key (or no "(" inside it); catches raw boolean
        syntax leaking into the API search parameter.
        """
        mock_get.return_value = []
        client.search_repos(keywords=["(analyse OR analyze)"], top_n=5)
        params = mock_get.call_args.kwargs["params"]
        assert "search" not in params or "(" not in params.get("search", "")

    @patch("daily_github_pulse.forges.gitlab.requests.get")
    def test_fetch_readme(self, mock_get, client):
        """A 200 README response returns its text.

        With requests.get returning status 200 and text "# README",
        fetch_readme must return "# README"; catches the README body being
        dropped or mis-read on the happy path.
        """
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "# README"
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        result = client.fetch_readme("owner/repo")
        assert result == "# README"

    @patch("daily_github_pulse.forges.gitlab.requests.get")
    def test_search_developers(self, mock_get, client):
        """A mocked user payload yields one ForgeUser.

        With requests.get returning one GitLab user payload,
        search_developers must return exactly one ForgeUser tagged
        forge="gitlab"; catches user payload mapping regressions.
        """
        mock_resp = MagicMock()
        mock_resp.json.return_value = [
            {
                "username": "testuser",
                "name": "Test User",
                "organization": None,
                "location": "Earth",
                "bio": "Tester",
                "projects_count": 10,
                "web_url": "https://gitlab.com/testuser",
            }
        ]
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        users = client.search_developers(top_n=1)
        assert len(users) == 1
        assert isinstance(users[0], ForgeUser)
        assert users[0].forge == "gitlab"

# ─────────────────────────────────────────────
# Round 7 hardening regressions
# ─────────────────────────────────────────────

class TestRound7GitlabHardening:
    """OR per-term fetches and null-safe timestamps for GitLab."""

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_or_keywords_fetch_one_page_per_term(self, mock_get, client):
        """OR terms are fetched per-term and merged, not AND-narrowed.

        Scenario: keywords=["llm", "gpt"] with keyword_op="OR"; the
        first mocked page returns an alpha-llm project, the second a
        beta-gpt project. Expectation: both appear, and two requests
        carried search="llm" and search="gpt". Regression: space-joined
        OR terms were sent as ONE plain-text search (server AND
        semantics), making single-term matches unreachable.
        """
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        recent = now.isoformat()
        alpha = {
            "id": 1, "path_with_namespace": "a/alpha-llm", "star_count": 30,
            "forks_count": 1, "description": "llm tools",
            "created_at": recent, "last_activity_at": recent,
            "web_url": "https://gitlab.com/a/alpha-llm",
        }
        beta = {
            "id": 2, "path_with_namespace": "b/beta-gpt", "star_count": 20,
            "forks_count": 1, "description": "gpt tools",
            "created_at": (now - timedelta(days=400)).isoformat(),
            "last_activity_at": recent,
            "web_url": "https://gitlab.com/b/beta-gpt",
        }
        mock_get.side_effect = [[alpha], [beta]]

        results = client.search_repos(
            keywords=["llm", "gpt"], keyword_op="OR", top_n=10
        )
        names = {r.full_name for repos in results.values() for r in repos}
        assert names == {"a/alpha-llm", "b/beta-gpt"}
        searches = [c.kwargs["params"]["search"] for c in mock_get.call_args_list]
        assert searches == ["llm", "gpt"]

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_null_timestamps_do_not_crash(self, mock_get, client):
        """Explicit JSON null timestamps coerce to "" instead of TypeError.

        Scenario: a project payload with created_at=None. Expectation:
        no exception; the project lands in the "Active & Relevant"
        bucket (GitLab's server-side last_activity_after already
        guarantees activity, so non-new projects are never dropped).
        Regression: r.get(key, "") yields None for an explicit null and
        the window comparison crashed the whole run.
        """
        project = {
            "id": 1, "path_with_namespace": "o/r", "star_count": 5,
            "forks_count": 0, "description": None, "created_at": None,
            "last_activity_at": None, "web_url": None,
        }
        mock_get.return_value = [project]
        results = client.search_repos(top_n=5)
        assert [r.full_name for r in results.get("Active & Relevant", [])] == ["o/r"]

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_page_size_raised_when_filters_active(self, mock_get, client):
        """per_page is raised to the cap when client-side filters are active.

        Scenario: top_n=5 with and without --language. Expectation: the
        unfiltered run requests per_page=10; the filtered run requests
        the full cap of 100. Regression: the small page made client-side
        filtering return empty although matches existed further down.
        """
        mock_get.return_value = []
        client.search_repos(top_n=5)
        assert mock_get.call_args.kwargs["params"]["per_page"] == 10
        client.search_repos(language="Python", top_n=5)
        assert mock_get.call_args.kwargs["params"]["per_page"] == 100
