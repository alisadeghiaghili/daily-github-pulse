"""
tests/test_gitlab.py — Tests for the GitLab forge implementation.

All API calls are mocked — no network access required.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from forges.gitlab import GitLabClient
from forges.base import ForgeRepo, ForgeUser


@pytest.fixture()
def client():
    return GitLabClient(token="glpat_test_token")


@pytest.fixture()
def sample_project():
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
    def test_init_with_token(self):
        client = GitLabClient(token="glpat_test")
        assert client.token == "glpat_test"

    def test_init_reads_env_var(self, monkeypatch):
        monkeypatch.setenv("GITLAB_TOKEN", "glpat_env")
        client = GitLabClient()
        assert client.token == "glpat_env"

    def test_custom_base_url(self):
        client = GitLabClient(token="test", base_url="https://my-gitlab.com/api/v4")
        assert client.base_url == "https://my-gitlab.com/api/v4"

    def test_get_token_env_var(self, client):
        assert client.get_token_env_var() == "GITLAB_TOKEN"

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_search_repos(self, mock_get, client, sample_project):
        mock_get.return_value = [sample_project]

        results = client.search_repos(since_days=1, top_n=5)

        assert len(results) > 0
        for repos in results.values():
            for repo in repos:
                assert isinstance(repo, ForgeRepo)
                assert repo.forge == "gitlab"

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_search_repos_empty(self, mock_get, client):
        mock_get.return_value = []

        results = client.search_repos(since_days=1, top_n=5)
        assert results == {}

    @patch("daily_github_pulse.forges.gitlab.get_json")
    def test_search_repos_client_side_keyword_filter(self, mock_get, client):
        """GitLab has no qualifier support — --keywords must still filter."""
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
        """A wildcard-expanded group must not be sent as literal search text."""
        mock_get.return_value = []
        client.search_repos(keywords=["(analyse OR analyze)"], top_n=5)
        params = mock_get.call_args.kwargs["params"]
        assert "search" not in params or "(" not in params.get("search", "")

    @patch("daily_github_pulse.forges.gitlab.requests.get")
    def test_fetch_readme(self, mock_get, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "# README"
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        result = client.fetch_readme("owner/repo")
        assert result == "# README"

    @patch("daily_github_pulse.forges.gitlab.requests.get")
    def test_search_developers(self, mock_get, client):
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
