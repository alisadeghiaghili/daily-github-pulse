"""
tests/test_gitea.py — Tests for the Gitea/Codeberg forge implementation.

Covers ``daily_github_pulse.forges.gitea.GiteaClient``: token/URL
construction, repository search normalisation, the client-side boolean
and language filtering Gitea's API cannot express, dormancy dropping,
HTTP error propagation, deterministic README candidate probing, and
developer search.

All API calls are mocked (``get_json`` and ``requests.get`` are patched) —
no network access is required.

Run:
    pytest tests/test_gitea.py -v
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from daily_github_pulse.forges.gitea import GiteaClient
from daily_github_pulse.forges.base import ForgeRepo, ForgeUser


def _recent_ts(hours: int = 1) -> str:
    """Build an ISO timestamp just inside any look-back window.

    Args:
        hours: How many hours in the past the timestamp should be.

    Returns:
        An ISO-8601 UTC timestamp ``hours`` ago, so a repo carrying it is
        treated as recently updated by the dormancy filter.
    """
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


@pytest.fixture()
def client():
    """Provide a GiteaClient with a test token.

    Returns:
        A ``GiteaClient`` authenticated with "gitea_test_token" — no
        network calls are made by the fixture.
    """
    return GiteaClient(token="gitea_test_token")


@pytest.fixture()
def sample_repo():
    """Provide a raw Gitea API repository payload.

    Returns:
        A dict shaped like the Gitea search response for one repo,
        including a recently-updated timestamp so it survives filtering.
    """
    return {
        "id": 12345,
        "full_name": "owner/repo",
        "stargazers_count": 5000,
        "forks_count": 200,
        "language": "Go",
        "description": "A test repo",
        "created_at": "2025-01-01T00:00:00Z",
        "updated_at": _recent_ts(),
        "html_url": "https://gitea.com/owner/repo",
    }


class TestGiteaClient:
    """Unit tests for GiteaClient construction and search behaviour.

    These verify credential/base-URL handling, ForgeRepo normalisation,
    the client-side filtering Gitea's limited query language forces
    (boolean queries, keywords, language), dormancy dropping, error
    propagation, README candidate priority, and developer search.
    """

    def test_init_with_token(self):
        """An explicit token arg is stored on the client.

        Constructing with token="gitea_test" must set client.token to it;
        catches the constructor dropping the token.
        """
        client = GiteaClient(token="gitea_test")
        assert client.token == "gitea_test"

    def test_init_reads_env_var(self, monkeypatch):
        """The token falls back to the GITEA_TOKEN env var.

        With no constructor arg, the client reads GITEA_TOKEN from the
        environment; catches the env fallback being removed or misnamed.
        """
        monkeypatch.setenv("GITEA_TOKEN", "gitea_env")
        client = GiteaClient()
        assert client.token == "gitea_env"

    def test_custom_base_url(self):
        """A custom base_url is honoured for self-hosted instances.

        Passing base_url="https://codeberg.org/api/v1" (Codeberg) must be
        stored verbatim; catches self-hosted Gitea instances being forced
        onto gitea.com.
        """
        client = GiteaClient(token="test", base_url="https://codeberg.org/api/v1")
        assert client.base_url == "https://codeberg.org/api/v1"

    def test_get_token_env_var(self, client):
        """get_token_env_var reports the credential env var name.

        It must return "GITEA_TOKEN" — the name surfaced in CLI help and
        error messages; catches the advertised name drifting from the one
        actually read.
        """
        assert client.get_token_env_var() == "GITEA_TOKEN"

    @patch("daily_github_pulse.forges.gitea.get_json")
    def test_search_repos(self, mock_get, client, sample_repo):
        """A mocked search payload normalises to ForgeRepo objects.

        With get_json returning {"data": [sample_repo]}, results must be
        non-empty and every entry a ForgeRepo tagged forge="gitea";
        catches broken payload-to-model mapping or a wrong forge tag.
        """
        mock_get.return_value = {"data": [sample_repo]}

        results = client.search_repos(since_days=1, top_n=5)

        assert len(results) > 0
        for repos in results.values():
            for repo in repos:
                assert isinstance(repo, ForgeRepo)
                assert repo.forge == "gitea"

    @patch("daily_github_pulse.forges.gitea.get_json")
    def test_search_repos_client_side_bool_query_filter(self, mock_get, client):
        """A parsed boolean query filters results client-side.

        Gitea has no qualifier support, so "LLM AND agent" (parsed via
        parse_boolean_query) must be evaluated against the payload: only
        "owner/llm-agent" matches and is returned; catches --bool-query
        being ignored on Gitea.
        """
        mock_get.return_value = {"data": [
            {
                "id": 1,
                "full_name": "owner/llm-agent",
                "stargazers_count": 100,
                "forks_count": 5,
                "language": "Python",
                "description": "An LLM agent framework",
                "created_at": "2025-01-01T00:00:00Z",
                "updated_at": _recent_ts(),
                "html_url": "https://gitea.com/owner/llm-agent",
            },
            {
                "id": 2,
                "full_name": "owner/vision-lib",
                "stargazers_count": 90,
                "forks_count": 2,
                "language": "Python",
                "description": "Computer vision library",
                "created_at": "2025-01-01T00:00:00Z",
                "updated_at": _recent_ts(),
                "html_url": "https://gitea.com/owner/vision-lib",
            },
        ]}

        from daily_github_pulse.core.boolean import parse_boolean_query

        ast = parse_boolean_query("LLM AND agent")
        results = client.search_repos(bool_query=ast, top_n=5)
        names = [r.full_name for repos in results.values() for r in repos]
        assert names == ["owner/llm-agent"]

    @patch("daily_github_pulse.forges.gitea.get_json")
    def test_search_repos_drops_dormant_repos(self, mock_get, client):
        """Repos dormant outside the window are dropped (R6-4).

        A repo neither created nor updated within since_days=1 (created
        2015, updated 2016) must be dropped, yielding {}; catches dormant
        repos being presented as "active".
        """
        mock_get.return_value = {"data": [{
            "id": 1,
            "full_name": "owner/dormant",
            "stargazers_count": 9000,
            "forks_count": 5,
            "language": "Go",
            "description": "Long abandoned",
            "created_at": "2015-01-01T00:00:00Z",
            "updated_at": "2016-01-01T00:00:00Z",
            "html_url": "https://gitea.com/owner/dormant",
        }]}
        results = client.search_repos(since_days=1, top_n=5)
        assert results == {}

    @patch("daily_github_pulse.forges.gitea.get_json")
    def test_search_repos_language_filtered_client_side(self, mock_get, client):
        """Language filtering happens client-side, not in the query (R6-4).

        Gitea's ``q`` has no ``language:`` qualifier: with language="go"
        only "owner/go-thing" survives, and the literal "language:" text
        must never appear in the API's q param; catches qualifiers being
        sent to an API that ignores them (silently unfiltered results).
        """
        mock_get.return_value = {"data": [
            {
                "id": 1,
                "full_name": "owner/go-thing",
                "stargazers_count": 100,
                "forks_count": 5,
                "language": "Go",
                "description": "Go service",
                "created_at": "2025-01-01T00:00:00Z",
                "updated_at": _recent_ts(),
                "html_url": "https://gitea.com/owner/go-thing",
            },
            {
                "id": 2,
                "full_name": "owner/rust-thing",
                "stargazers_count": 90,
                "forks_count": 2,
                "language": "Rust",
                "description": "Rust service",
                "created_at": "2025-01-01T00:00:00Z",
                "updated_at": _recent_ts(),
                "html_url": "https://gitea.com/owner/rust-thing",
            },
        ]}
        results = client.search_repos(language="go", top_n=5)
        names = [r.full_name for repos in results.values() for r in repos]
        assert names == ["owner/go-thing"]
        # And the literal "language:go" text must NOT be sent to the API.
        params = mock_get.call_args.kwargs["params"]
        assert "language:" not in params.get("q", "")

    @patch("daily_github_pulse.forges.gitea.get_json")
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

    @patch("daily_github_pulse.forges.gitea.requests.get")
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

    @patch("daily_github_pulse.forges.gitea.requests.get")
    def test_fetch_readme_candidate_priority_is_deterministic(self, mock_get, client):
        """README candidate order wins over response arrival order (R5-6).

        All README variants return 200 but the highest-priority candidate
        ("README") is made the slowest; fetch_readme must still return
        "# README" — selection follows the priority list, not a race;
        catches non-deterministic first-finisher behaviour.
        """
        import time

        def _fake_get(url, **kwargs):
            """Serve every README variant, but make "README" the slowest."""
            resp = MagicMock()
            resp.status_code = 200
            name = url.rsplit("/", 1)[-1]
            if name == "README":
                time.sleep(0.05)  # highest-priority candidate is slowest
            resp.text = f"# {name}"
            return resp

        mock_get.side_effect = _fake_get

        result = client.fetch_readme("owner/repo")
        assert result == "# README"

    @patch("daily_github_pulse.forges.gitea.requests.get")
    def test_search_developers(self, mock_get, client):
        """A mocked user-search response yields one ForgeUser.

        With requests.get returning one user payload, search_developers
        must return exactly one ForgeUser tagged forge="gitea"; catches
        user payload mapping regressions.
        """
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "data": [
                {
                    "login": "testuser",
                    "full_name": "Test User",
                    "organization": None,
                    "location": "Earth",
                    "description": "Tester",
                    "repos_count": 10,
                    "followers_count": 100,
                    "following_count": 50,
                    "html_url": "https://gitea.com/testuser",
                }
            ]
        }
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        users = client.search_developers(top_n=1)
        assert len(users) == 1
        assert isinstance(users[0], ForgeUser)
        assert users[0].forge == "gitea"

# ─────────────────────────────────────────────
# Round 7 hardening regressions
# ─────────────────────────────────────────────

class TestRound7GiteaHardening:
    """OR per-term fetches, null-safe timestamps, and filter-aware page caps."""

    @patch("daily_github_pulse.forges.gitea.get_json")
    def test_or_keywords_fetch_one_page_per_term(self, mock_get, client):
        """OR terms are fetched per-term and merged, not AND-narrowed.

        Scenario: keywords=["llm", "gpt"] with keyword_op="OR"; the
        first mocked page returns an alpha-llm repo, the second a
        beta-gpt repo. Expectation: both appear in the results, and two
        requests went out with q="llm" and q="gpt". Regression: the
        space-joined OR terms were sent as ONE plain-text query (server
        AND semantics), so single-term matches were unreachable.
        """
        alpha = {
            "id": 1, "full_name": "a/alpha-llm", "stargazers_count": 30,
            "forks_count": 1, "language": None, "description": "llm tools",
            "created_at": _recent_ts(), "updated_at": _recent_ts(),
            "html_url": "https://gitea.com/a/alpha-llm",
        }
        beta = {
            "id": 2, "full_name": "b/beta-gpt", "stargazers_count": 20,
            "forks_count": 1, "language": None, "description": "gpt tools",
            "created_at": "2020-01-01T00:00:00Z", "updated_at": _recent_ts(),
            "html_url": "https://gitea.com/b/beta-gpt",
        }
        mock_get.side_effect = [{"data": [alpha]}, {"data": [beta]}]

        results = client.search_repos(
            keywords=["llm", "gpt"], keyword_op="OR", top_n=10
        )
        names = {r.full_name for repos in results.values() for r in repos}
        assert names == {"a/alpha-llm", "b/beta-gpt"}
        qs = [c.kwargs["params"]["q"] for c in mock_get.call_args_list]
        assert qs == ["llm", "gpt"]

    @patch("daily_github_pulse.forges.gitea.get_json")
    def test_null_timestamps_do_not_crash(self, mock_get, client):
        """Explicit JSON null timestamps coerce to "" instead of TypeError.

        Scenario: a payload with created_at=None and updated_at=None.
        Expectation: no exception; the repo simply falls out of both
        window buckets. Regression: r.get(key, "") yields None for an
        explicit null and the window comparison crashed the whole run —
        after R6-2, as an unhandled traceback.
        """
        payload = {
            "id": 1, "full_name": "o/r", "stargazers_count": 5,
            "forks_count": 0, "language": None, "description": None,
            "created_at": None, "updated_at": None, "html_url": None,
        }
        mock_get.return_value = {"data": [payload]}
        results = client.search_repos(top_n=5)
        assert results == {}

    @patch("daily_github_pulse.forges.gitea.get_json")
    def test_page_limit_raised_when_filters_active(self, mock_get, client):
        """The candidate limit is raised to the cap when filters shrink the pool.

        Scenario: top_n=5 with and without --language. Expectation: the
        unfiltered run requests limit=10 (top_n*2); the language-filtered
        run requests the full cap of 50. Regression: the small pool made
        client-side language filtering return empty although matching
        repos existed further down the instance.
        """
        mock_get.return_value = {"data": []}
        client.search_repos(top_n=5)
        assert mock_get.call_args.kwargs["params"]["limit"] == 10
        client.search_repos(language="Python", top_n=5)
        assert mock_get.call_args.kwargs["params"]["limit"] == 50
