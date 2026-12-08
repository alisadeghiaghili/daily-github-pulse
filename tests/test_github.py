"""
tests/test_github.py — Tests for the GitHub forge implementation.

Covers ``daily_github_pulse.forges.github``: the ``_get_headers`` helper
(authorisation handling), GitHubClient construction and credential env
var, repository search (browse mode, ForgeRepo normalisation, language
qualifier), README fetching (success and 404), and the two-step
developer search.

All API calls are mocked (``get_json`` and ``requests.get`` are patched) —
no network access is required.

Run:
    pytest tests/test_github.py -v
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from daily_github_pulse.forges.github import GitHubClient, _get_headers
from daily_github_pulse.forges.base import ForgeRepo, ForgeUser


@pytest.fixture()
def client():
    """A GitHubClient with a test token.

    Returns:
        A ``GitHubClient`` authenticated with "ghp_test_token" — no
        network calls are made by the fixture.
    """
    return GitHubClient(token="ghp_test_token")


@pytest.fixture()
def sample_repo_data():
    """Raw GitHub API repo response.

    Returns:
        A dict shaped like the GitHub search API payload for one repo,
        with fixed counts, dates and URL used across the search tests.
    """
    return {
        "id": 12345,
        "full_name": "owner/repo",
        "stargazers_count": 5000,
        "forks_count": 200,
        "language": "Python",
        "description": "A test repository",
        "created_at": "2025-01-01T00:00:00Z",
        "updated_at": "2026-06-01T00:00:00Z",
        "html_url": "https://github.com/owner/repo",
    }


class TestGetHeaders:
    """Authorisation header construction in ``_get_headers``.

    Verifies the header helper omits Authorization without a token, emits
    a proper Bearer token with one, and always sets Accept — the low-level
    contract every GitHub request depends on.
    """

    def test_no_token_omits_authorization(self):
        """Without a token, no Authorization header is emitted.

        ``_get_headers(None)`` must return a dict without an
        "Authorization" key; catches anonymous requests being sent with a
        broken/empty auth header (401s or leaked credentials).
        """
        headers = _get_headers(None)
        assert "Authorization" not in headers

    def test_with_token_includes_bearer(self):
        """With a token, Authorization is 'Bearer <token>'.

        ``_get_headers("ghp_test")`` must set Authorization to exactly
        "Bearer ghp_test"; catches scheme/format regressions that GitHub
        would reject.
        """
        headers = _get_headers("ghp_test")
        assert headers["Authorization"] == "Bearer ghp_test"

    def test_accept_header_always_present(self):
        """The Accept header is set even for anonymous requests.

        ``_get_headers(None)`` must include an "Accept" key; catches the
        content-negotiation header being dropped on the unauthenticated
        path.
        """
        headers = _get_headers(None)
        assert "Accept" in headers


class TestGitHubClient:
    """Unit tests for GitHubClient construction and search behaviour.

    These verify token handling (arg and env var), browse-mode search
    producing category buckets of ForgeRepo objects, the language
    qualifier reaching the API query, README fetch behaviour, and the
    two-step developer search — GitHub is the reference forge the others
    are modelled on.
    """

    def test_init_with_token(self):
        """An explicit token arg is stored on the client.

        Constructing with token="ghp_test" must set client.token to it;
        catches the constructor dropping the token.
        """
        client = GitHubClient(token="ghp_test")
        assert client.token == "ghp_test"

    def test_init_reads_env_var(self, monkeypatch):
        """The token falls back to the GITHUB_TOKEN env var.

        With no constructor arg, the client reads GITHUB_TOKEN from the
        environment; catches the env fallback being removed or misnamed.
        """
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_env_token")
        client = GitHubClient()
        assert client.token == "ghp_env_token"

    def test_get_token_env_var(self, client):
        """get_token_env_var reports the credential env var name.

        It must return "GITHUB_TOKEN" — the name surfaced in CLI help and
        error messages; catches the advertised name drifting from the one
        actually read.
        """
        assert client.get_token_env_var() == "GITHUB_TOKEN"

    @patch("daily_github_pulse.forges.github.get_json")
    def test_search_repos_browse_mode(self, mock_get, client, sample_repo_data):
        """Browse-mode search hits the API and buckets results by category.

        With get_json returning one item and since_days=1, the API must be
        called and the results must contain at least one of the "New
        Today"/"Active Giants" categories; catches browse mode returning
        nothing or skipping the request.
        """
        mock_get.return_value = {"items": [sample_repo_data]}

        results = client.search_repos(since_days=1, top_n=5)

        assert "New Today" in results or "Active Giants" in results
        assert mock_get.called

    @patch("daily_github_pulse.forges.github.get_json")
    def test_search_repos_returns_forge_repos(self, mock_get, client, sample_repo_data):
        """Search results are normalised to ForgeRepo objects.

        Every repo in every result category must be a ForgeRepo instance
        tagged forge="github"; catches raw API dicts leaking to callers or
        a wrong forge tag.
        """
        mock_get.return_value = {"items": [sample_repo_data]}

        results = client.search_repos(since_days=1, top_n=5)

        for repos in results.values():
            for repo in repos:
                assert isinstance(repo, ForgeRepo)
                assert repo.forge == "github"

    @patch("daily_github_pulse.forges.github.get_json")
    def test_search_repos_with_language(self, mock_get, client, sample_repo_data):
        """The language filter is sent as a GitHub search qualifier.

        With language="python", the request params' q must contain
        "language:python"; catches the qualifier being dropped (results
        not filtered) or sent in the wrong param.
        """
        mock_get.return_value = {"items": [sample_repo_data]}

        client.search_repos(language="python", since_days=1, top_n=5)

        call_args = mock_get.call_args
        assert "language:python" in call_args[1]["params"]["q"]

    @patch("daily_github_pulse.forges.github.requests.get")
    def test_fetch_readme_success(self, mock_get, client):
        """A 200 README response returns its text verbatim.

        With requests.get returning status 200 and the README text,
        fetch_readme must return that exact text; catches the happy path
        mangling or emptying the result.
        """
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "# README\nThis is a test."
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        result = client.fetch_readme("owner/repo")
        assert result == "# README\nThis is a test."

    @patch("daily_github_pulse.forges.github.requests.get")
    def test_fetch_readme_404_returns_empty(self, mock_get, client):
        """A 404 README response degrades to an empty string.

        With status 404, fetch_readme must return "" instead of raising;
        catches missing READMEs aborting the whole run.
        """
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_get.return_value = mock_resp

        result = client.fetch_readme("owner/nonexistent")
        assert result == ""

    @patch("daily_github_pulse.forges.github.requests.get")
    def test_search_developers(self, mock_get, client):
        """Two-step developer search maps to one ForgeUser.

        With the first request returning {"items": [{"login": ...}]} and
        the second returning the user detail payload, search_developers
        must return exactly one ForgeUser with login "testuser" and
        forge="github"; catches the search-then-detail flow or field
        mapping breaking.
        """
        mock_search_resp = MagicMock()
        mock_search_resp.json.return_value = {
            "items": [{"login": "testuser"}]
        }
        mock_search_resp.raise_for_status.return_value = None

        mock_detail_resp = MagicMock()
        mock_detail_resp.json.return_value = {
            "login": "testuser",
            "name": "Test User",
            "company": None,
            "location": "Earth",
            "bio": "Tester",
            "public_repos": 10,
            "followers": 100,
            "following": 50,
            "html_url": "https://github.com/testuser",
        }
        mock_detail_resp.raise_for_status.return_value = None

        mock_get.side_effect = [mock_search_resp, mock_detail_resp]

        users = client.search_developers(top_n=1)
        assert len(users) == 1
        assert isinstance(users[0], ForgeUser)
        assert users[0].login == "testuser"
        assert users[0].forge == "github"

# ─────────────────────────────────────────────
# Round 7 hardening regressions
# ─────────────────────────────────────────────

class TestRound7GitHubHardening:
    """Exclusion-only queries, per_page clamping, and safe user payloads."""

    @patch("daily_github_pulse.forges.github.get_json")
    def test_exclusion_only_query_filters_client_side(self, mock_get):
        """keyword_not without positive terms still excludes on GitHub.

        Scenario: SearchQuery(keyword_not=["spam"]) with no positive
        terms; the mocked API returns one clean and one spam repo for
        both category queries. Expectation: the spam repo is absent from
        every category. Regression: GitHub qualifiers cannot express an
        exclusion-only search, so the exclusions were silently dropped —
        on GitHub only; the other three forges honoured them.
        """
        from daily_github_pulse.core.query import SearchQuery

        clean = {
            "id": 1, "full_name": "ok/repo", "stargazers_count": 5000,
            "forks_count": 10, "language": "Go", "description": "clean",
            "created_at": "2025-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
            "html_url": "https://github.com/ok/repo",
        }
        spam = dict(clean, id=2, full_name="spam/repo", description="total spam")
        mock_get.return_value = {"items": [clean, spam]}

        q = SearchQuery(keyword_not=["spam"]).validate()
        results = GitHubClient(token="t").search_repos(query=q)
        names = [r.full_name for repos in results.values() for r in repos]
        assert "ok/repo" in names
        assert "spam/repo" not in names

    @patch("daily_github_pulse.forges.github.get_json")
    def test_per_page_clamped_to_100(self, mock_get):
        """top_n > 100 must not forward per_page > 100 (GitHub 422s).

        Scenario: search_repos(top_n=150). Expectation: every request
        carries per_page=100. Regression: the raw value was forwarded
        and GitHub's search API rejected pages above 100.
        """
        mock_get.return_value = {"items": []}
        GitHubClient(token="t").search_repos(top_n=150)
        assert mock_get.call_args_list
        for call in mock_get.call_args_list:
            assert call.kwargs["params"]["per_page"] == 100

    @patch("daily_github_pulse.forges.github.requests.get")
    def test_search_developers_skips_entries_without_login(self, mock_get):
        """Malformed user entries (no login) are skipped, not KeyError.

        Scenario: the first search query returns one valid and one
        login-less entry; the second query returns the same payload; the
        detail call returns the valid user. Expectation: exactly one
        ForgeUser with login "ok". Regression: user["login"] direct
        subscript crashed on payloads missing the key.
        """
        search_resp = MagicMock()
        search_resp.json.return_value = {"items": [{"login": "ok"}, {"name": "no-login"}]}
        search_resp.raise_for_status = MagicMock()
        detail_resp = MagicMock()
        detail_resp.json.return_value = {
            "login": "ok", "name": "Ok", "followers": 5, "html_url": "u",
        }
        detail_resp.raise_for_status = MagicMock()
        mock_get.side_effect = [search_resp, search_resp, detail_resp]

        users = GitHubClient(token="t").search_developers(top_n=5)
        assert [u.login for u in users] == ["ok"]

    @patch("daily_github_pulse.forges.github.requests.get")
    def test_search_developers_uses_utc_inclusive_window(self, mock_get):
        """The developer window matches SearchQuery.since_date (UTC, inclusive).

        Scenario: search_developers(since_days=1). Expectation: the
        created: qualifier carries today's UTC date. Regression: the
        old code used machine-local date.today() minus a full day, so
        near UTC midnight the developer and repository windows disagreed
        by a day.
        """
        from datetime import datetime, timezone

        search_resp = MagicMock()
        search_resp.json.return_value = {"items": []}
        search_resp.raise_for_status = MagicMock()
        mock_get.return_value = search_resp

        GitHubClient(token="t").search_developers(since_days=1, top_n=5)
        first_q = mock_get.call_args_list[0].kwargs["params"]["q"]
        expected = f"created:>={datetime.now(timezone.utc).date().isoformat()}"
        assert first_q.startswith(expected)
