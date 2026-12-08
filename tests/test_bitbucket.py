"""
tests/test_bitbucket.py — Tests for the Bitbucket forge implementation.

Covers ``daily_github_pulse.forges.bitbucket.BitbucketClient``: credential
handling (explicit args, env vars, token override), repository search with
client-side keyword filtering and dormancy dropping, HTTP error
propagation, README fetching across ``main``/``master``, and the no-op
developer search. Also exercises the forge registry dispatch used to
select Bitbucket.

All API calls are mocked (``get_json`` and ``requests.get`` are patched) —
no network access is required.

Run:
    pytest tests/test_bitbucket.py -v
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from daily_github_pulse.forges.bitbucket import BitbucketClient
from daily_github_pulse.forges.base import ForgeRepo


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
    """Provide a BitbucketClient with test credentials.

    Returns:
        A ``BitbucketClient`` authenticated as "testuser" with the app
        password "test_pass" — no network calls are made by the fixture.
    """
    return BitbucketClient(username="testuser", app_password="test_pass")


@pytest.fixture()
def sample_repo():
    """Provide a raw Bitbucket API repository payload.

    Returns:
        A dict shaped like the Bitbucket search response for one repo,
        including a recently-updated timestamp so it survives filtering.
    """
    return {
        "uuid": "{abc-def-123}",
        "full_name": "owner/repo",
        "stargazers_count": 5000,
        "forks_count": 200,
        "language": "Python",
        "description": "A test repo",
        "created_on": "2025-01-01T00:00:00+00:00",
        "updated_on": _recent_ts(),
        "links": {"html": {"href": "https://bitbucket.org/owner/repo"}},
    }


class TestBitbucketClient:
    """Unit tests for BitbucketClient construction and search behaviour.

    These verify credential resolution precedence, that search results are
    normalised to ForgeRepo objects, client-side filtering (Bitbucket has
    no query qualifiers), dormancy dropping, and error propagation — the
    behaviours that keep Bitbucket results consistent with other forges.
    """

    def test_init_with_credentials(self):
        """Explicit credentials are stored on the client.

        Constructing with username="user" and app_password="pass" must set
        those attributes; catches the constructor dropping or renaming the
        credential fields.
        """
        client = BitbucketClient(username="user", app_password="pass")
        assert client.username == "user"
        assert client.app_password == "pass"

    def test_init_reads_env_vars(self, monkeypatch):
        """Credentials fall back to the BITBUCKET_* env vars.

        With no constructor args, the client reads BITBUCKET_USER and
        BITBUCKET_APP_PASSWORD from the environment; catches the env-var
        fallback being removed or misnamed.
        """
        monkeypatch.setenv("BITBUCKET_USER", "env_user")
        monkeypatch.setenv("BITBUCKET_APP_PASSWORD", "env_pass")
        client = BitbucketClient()
        assert client.username == "env_user"
        assert client.app_password == "env_pass"

    def test_token_param_overrides_app_password(self, monkeypatch):
        """The ``token`` arg overrides the env app password (B5).

        With BITBUCKET_APP_PASSWORD set in the environment, passing
        token="tok_secret" must win: app_password becomes "tok_secret"
        instead of the constructor arg being silently discarded.
        """
        monkeypatch.setenv("BITBUCKET_APP_PASSWORD", "env_pass")
        client = BitbucketClient(token="tok_secret", username="user")
        assert client.app_password == "tok_secret"

    def test_token_param_used_when_no_env(self, monkeypatch):
        """The ``token`` arg is used as the password when no env is set.

        With BITBUCKET_APP_PASSWORD removed, token="tok_secret" becomes the
        app password and ``_get_auth()`` returns ("user", "tok_secret");
        catches the token being ignored on the no-env path.
        """
        monkeypatch.delenv("BITBUCKET_APP_PASSWORD", raising=False)
        client = BitbucketClient(token="tok_secret", username="user")
        assert client.app_password == "tok_secret"
        assert client._get_auth() == ("user", "tok_secret")

    def test_get_token_env_var(self, client):
        """get_token_env_var names both required env vars (R6-11).

        Bitbucket auth needs a username AND an app password, so the report
        must be "BITBUCKET_USER + BITBUCKET_APP_PASSWORD"; a single name
        would mislead users into setting only one.
        """
        # R6-11: Bitbucket auth needs BOTH env vars — a single name
        # would be misleading.
        assert client.get_token_env_var() == (
            "BITBUCKET_USER + BITBUCKET_APP_PASSWORD"
        )

    @patch("daily_github_pulse.forges.bitbucket.get_json")
    def test_search_repos(self, mock_get, client, sample_repo):
        """A mocked search payload normalises to ForgeRepo objects.

        With get_json returning {"values": [sample_repo]}, the results must
        be non-empty and every entry a ForgeRepo tagged forge="bitbucket";
        catches broken payload-to-model mapping or a wrong forge tag.
        """
        mock_get.return_value = {"values": [sample_repo]}

        results = client.search_repos(since_days=1, top_n=5)

        assert len(results) > 0
        for repos in results.values():
            for repo in repos:
                assert isinstance(repo, ForgeRepo)
                assert repo.forge == "bitbucket"

    @patch("daily_github_pulse.forges.bitbucket.get_json")
    def test_search_repos_client_side_keyword_filter(self, mock_get, client):
        """keywords filter client-side since Bitbucket lacks qualifiers.

        Given two repos where only one description matches "LLM",
        search_repos(keywords=["LLM"]) must return just "owner/llm-toolkit";
        catches --keywords being ignored because the API can't filter.
        """
        mock_get.return_value = {"values": [
            {
                "uuid": "{aaa}",
                "full_name": "owner/llm-toolkit",
                "stargazers_count": 100,
                "forks_count": 5,
                "description": "A toolkit for LLM agents",
                "created_on": "2025-01-01T00:00:00+00:00",
                "updated_on": _recent_ts(),
                "links": {"html": {"href": "https://bitbucket.org/owner/llm-toolkit"}},
            },
            {
                "uuid": "{bbb}",
                "full_name": "owner/db-tools",
                "stargazers_count": 90,
                "forks_count": 2,
                "description": "Database utilities",
                "created_on": "2025-01-01T00:00:00+00:00",
                "updated_on": _recent_ts(),
                "links": {"html": {"href": "https://bitbucket.org/owner/db-tools"}},
            },
        ]}

        results = client.search_repos(keywords=["LLM"], top_n=5)
        names = [r.full_name for repos in results.values() for r in repos]
        assert names == ["owner/llm-toolkit"]

    @patch("daily_github_pulse.forges.bitbucket.get_json")
    def test_search_repos_drops_dormant_repos(self, mock_get, client):
        """Repos dormant outside the window are dropped (R6-4).

        A repo neither created nor updated within since_days=1 (created
        2015, updated 2016) must be dropped, yielding {}; catches dormant
        repos being presented as "active".
        """
        mock_get.return_value = {"values": [{
            "uuid": "{ccc}",
            "full_name": "owner/dormant",
            "stargazers_count": 9000,
            "forks_count": 5,
            "description": "Long abandoned",
            "created_on": "2015-01-01T00:00:00+00:00",
            "updated_on": "2016-01-01T00:00:00+00:00",
            "links": {"html": {"href": "https://bitbucket.org/owner/dormant"}},
        }]}
        results = client.search_repos(since_days=1, top_n=5)
        assert results == {}

    @patch("daily_github_pulse.forges.bitbucket.get_json")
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

    @patch("daily_github_pulse.forges.bitbucket.requests.get")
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

    @patch("daily_github_pulse.forges.bitbucket.requests.get")
    def test_fetch_readme_tries_main_then_master(self, mock_get, client):
        """README probing covers both main and master (R6-5).

        When "main" 404s the master copy is returned, and when "main"
        succeeds it wins — main-default repos must not be missed by a
        master-only probe.
        """
        def _fake_get(url, **kwargs):
            """Simulate a master-default repo: "main" 404s, "master" 200s."""
            resp = MagicMock()
            branch = url.split("/src/")[1].split("/")[0]
            if branch == "main":
                resp.status_code = 404  # repo defaults to master
            else:
                resp.status_code = 200
                resp.text = "# from master"
            return resp

        mock_get.side_effect = _fake_get
        assert client.fetch_readme("owner/repo") == "# from master"

        def _fake_main_first(url, **kwargs):
            """Simulate a main-default repo: "main" 200s, "master" 404s."""
            resp = MagicMock()
            branch = url.split("/src/")[1].split("/")[0]
            if branch == "main":
                resp.status_code = 200
                resp.text = "# from main"
            else:
                resp.status_code = 404
            return resp

        mock_get.side_effect = _fake_main_first
        assert client.fetch_readme("owner/repo") == "# from main"

    def test_search_developers_returns_empty(self, client):
        """Developer search is a no-op returning an empty list.

        Bitbucket has no user-search endpoint, so search_developers must
        return [] without calling the API; catches a phantom request being
        attempted against a non-existent endpoint.
        """
        # Bitbucket doesn't support user search
        users = client.search_developers(top_n=5)
        assert users == []


class TestForgeRegistry:
    """Forge registry dispatch (list_forges / get_forge).

    These confirm every supported forge is registered and that get_forge
    returns the right client class per name, raising on unknown names —
    the routing layer the CLI relies on to pick a forge.
    """

    def test_list_forges_includes_all(self):
        """list_forges reports all four supported forges.

        The returned list must contain github, gitlab, gitea and bitbucket;
        catches a forge being dropped from the registry.
        """
        from daily_github_pulse.forges import list_forges
        forges = list_forges()
        assert "github" in forges
        assert "gitlab" in forges
        assert "gitea" in forges
        assert "bitbucket" in forges

    def test_get_forge_github(self):
        """get_forge("github") builds a GitHubClient.

        The dispatched client's class name must be "GitHubClient"; catches
        the github name mapping to the wrong implementation.
        """
        from daily_github_pulse.forges import get_forge
        client = get_forge("github", token="test")
        assert client.__class__.__name__ == "GitHubClient"

    def test_get_forge_gitlab(self):
        """get_forge("gitlab") builds a GitLabClient.

        The dispatched client's class name must be "GitLabClient"; catches
        the gitlab name mapping to the wrong implementation.
        """
        from daily_github_pulse.forges import get_forge
        client = get_forge("gitlab", token="test")
        assert client.__class__.__name__ == "GitLabClient"

    def test_get_forge_invalid_raises(self):
        """An unknown forge name raises ValueError.

        get_forge("invalid_forge") must raise ValueError matching "Unknown
        forge"; catches silent fallback to a default forge on bad input.
        """
        from daily_github_pulse.forges import get_forge
        with pytest.raises(ValueError, match="Unknown forge"):
            get_forge("invalid_forge")

# ─────────────────────────────────────────────
# Round 7 hardening regressions
# ─────────────────────────────────────────────

class TestRound7BitbucketHardening:
    """OR per-term fetches, null-safe timestamps, and null links."""

    @patch("daily_github_pulse.forges.bitbucket.get_json")
    def test_or_keywords_fetch_one_page_per_term(self, mock_get, client):
        """OR terms are fetched per-term and merged, not AND-narrowed.

        Scenario: keywords=["llm", "gpt"] with keyword_op="OR"; the
        first mocked page returns an alpha-llm repo, the second a
        beta-gpt repo. Expectation: both appear, and two requests
        carried q="llm" and q="gpt". Regression: space-joined OR terms
        were sent as ONE plain-text q (server AND semantics), making
        single-term matches unreachable.
        """
        alpha = {
            "uuid": "1", "full_name": "a/alpha-llm", "stargazers_count": 30,
            "forks_count": 1, "language": None, "description": "llm tools",
            "created_on": _recent_ts(), "updated_on": _recent_ts(),
            "links": {"html": {"href": "https://bitbucket.org/a/alpha-llm"}},
        }
        beta = {
            "uuid": "2", "full_name": "b/beta-gpt", "stargazers_count": 20,
            "forks_count": 1, "language": None, "description": "gpt tools",
            "created_on": "2020-01-01T00:00:00+00:00", "updated_on": _recent_ts(),
            "links": {"html": {"href": "https://bitbucket.org/b/beta-gpt"}},
        }
        mock_get.side_effect = [
            {"values": [alpha]}, {"values": [beta]},
        ]

        results = client.search_repos(
            keywords=["llm", "gpt"], keyword_op="OR", top_n=10
        )
        names = {r.full_name for repos in results.values() for r in repos}
        assert names == {"a/alpha-llm", "b/beta-gpt"}
        qs = [c.kwargs["params"]["q"] for c in mock_get.call_args_list]
        assert qs == ["llm", "gpt"]

    @patch("daily_github_pulse.forges.bitbucket.get_json")
    def test_null_timestamps_and_links_do_not_crash(self, mock_get, client):
        """Explicit JSON nulls in dates/links coerce instead of TypeError.

        Scenario: a repo payload with created_on=None, updated_on=None,
        links=None. Expectation: no exception; the repo falls out of
        both window buckets. Regression: r.get(key, "") yields None for
        an explicit null (crashing the window comparison), and the
        links chain crashed on a null "links" value.
        """
        payload = {
            "uuid": "1", "full_name": "o/r", "stargazers_count": 5,
            "forks_count": 0, "language": None, "description": None,
            "created_on": None, "updated_on": None, "links": None,
        }
        mock_get.return_value = {"values": [payload]}
        results = client.search_repos(top_n=5)
        assert results == {}

    @patch("daily_github_pulse.forges.bitbucket.get_json")
    def test_page_len_raised_when_filters_active(self, mock_get, client):
        """pagelen is raised to the cap when client-side filters are active.

        Scenario: top_n=5 with and without --language. Expectation: the
        unfiltered run requests pagelen=10; the filtered run requests
        the full cap of 50. Regression: the small page made client-side
        filtering return empty although matches existed further down.
        """
        mock_get.return_value = {"values": []}
        client.search_repos(top_n=5)
        assert mock_get.call_args.kwargs["params"]["pagelen"] == 10
        client.search_repos(language="Python", top_n=5)
        assert mock_get.call_args.kwargs["params"]["pagelen"] == 50
