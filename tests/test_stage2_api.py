"""
Stage 2 tests: SearchQuery model, HTTP rate-limit handling, snapshot prune,
and CLI token deprecation.

All network calls are mocked.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from daily_github_pulse.core.http import RateLimitError, get_json, open_session
from daily_github_pulse.core.query import SearchQuery
from daily_github_pulse.core.velocity import load_snapshots, prune_snapshots, save_snapshots


class TestSearchQuery:
    def test_defaults(self):
        q = SearchQuery()
        assert q.language is None
        assert q.since_days == 1
        assert q.top_n == 10
        assert q.keyword_op == "AND"

    def test_immutable_keywords_are_tuples(self):
        q = SearchQuery(keywords=["LLM", "agent"], keyword_not=["benchmark"])
        assert q.keywords == ("LLM", "agent")
        assert q.keyword_not == ("benchmark",)

    def test_from_kwargs_roundtrip(self):
        q = SearchQuery.from_kwargs(
            language="python",
            since_days=7,
            top_n=5,
            keywords=["llm"],
            keyword_op="OR",
        )
        assert q.language == "python"
        assert q.since_days == 7
        assert q.top_n == 5
        assert q.keywords == ("llm",)
        assert q.keyword_op == "OR"

    def test_mutual_exclusion_raises(self):
        with pytest.raises(ValueError):
            SearchQuery(keyword="a", keywords=["b"]).validate()

    def test_invalid_keyword_op_raises(self):
        with pytest.raises(ValueError):
            SearchQuery(keywords=["x"], keyword_op="XOR").validate()

    def test_since_date_is_iso(self):
        q = SearchQuery(since_days=3)
        # UTC date.today() used in forges; just assert format
        assert len(q.since_date) == 10
        assert q.since_date.count("-") == 2

    def test_degenerate_search_in_rejected_by_validate(self):
        """R5-4: the CLI validates through SearchQuery, so a scope with no
        fields fails fast with a clean parser error instead of a 400."""
        with pytest.raises(ValueError, match="Invalid search_in"):
            SearchQuery(search_in=",").validate()
        with pytest.raises(ValueError, match="Invalid search_in"):
            SearchQuery(search_in="topics").validate()


class TestHttpHelpers:
    def test_open_session_sets_headers(self):
        session = open_session(token="tok", extra_headers={"X-Test": "1"})
        try:
            assert session.headers["X-Test"] == "1"
            assert session.headers["Authorization"] == "Bearer tok"
        finally:
            session.close()

    def test_open_session_without_token_omits_auth(self):
        session = open_session(token=None)
        try:
            assert "Authorization" not in session.headers
        finally:
            session.close()

    def test_get_json_success(self):
        session = MagicMock()
        resp = MagicMock()
        resp.ok = True
        resp.status_code = 200
        resp.json.return_value = {"ok": True}
        session.request.return_value = resp
        assert get_json(session, "https://example.test/x") == {"ok": True}

    def test_rate_limit_raises_clear_error(self):
        session = MagicMock()
        resp = MagicMock()
        resp.ok = False
        resp.status_code = 403
        resp.headers = {"X-RateLimit-Remaining": "0"}
        resp.text = "forbidden"
        session.request.return_value = resp
        with pytest.raises(RateLimitError) as exc:
            get_json(session, "https://api.github.com/search/repositories")
        assert "rate limit" in str(exc.value).lower()

    def test_http_error_raises(self):
        session = MagicMock()
        resp = MagicMock()
        resp.ok = False
        resp.status_code = 500
        resp.headers = {}
        resp.text = "boom"
        session.request.return_value = resp
        with pytest.raises(RuntimeError):
            get_json(session, "https://example.test/x")


class TestSnapshotPrune:
    def test_prune_removes_old_entries(self, tmp_path):
        path = tmp_path / "snapshots.json"
        old = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
        new = datetime.now(timezone.utc).isoformat()
        path.write_text(
            '{"old/repo": {"stars": 1, "saved_at": "'
            + old
            + '"}, "new/repo": {"stars": 2, "saved_at": "'
            + new
            + '"}}',
            encoding="utf-8",
        )
        removed = prune_snapshots(path=path, max_age_days=90)
        assert removed == 1
        data = load_snapshots(path)
        assert "new/repo" in data
        assert "old/repo" not in data

    def test_prune_respects_max_entries(self, tmp_path):
        path = tmp_path / "snapshots.json"
        now = datetime.now(timezone.utc).isoformat()
        payload = {
            f"r{i}/x": {"stars": i, "saved_at": now} for i in range(20)
        }
        import json

        path.write_text(json.dumps(payload), encoding="utf-8")
        removed = prune_snapshots(path=path, max_age_days=365, max_entries=5)
        assert removed == 15
        assert len(load_snapshots(path)) == 5

    def test_save_snapshots_calls_prune_when_enabled(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "daily_github_pulse.core.velocity.SNAPSHOT_DIR", tmp_path
        )
        monkeypatch.setattr(
            "daily_github_pulse.core.velocity.SNAPSHOT_FILE",
            tmp_path / "snapshots.json",
        )
        from forges.base import ForgeRepo

        repo = ForgeRepo(
            forge="github",
            id="1",
            full_name="a/b",
            stars=10,
            forks=0,
            language="Python",
            description="d",
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
            url="https://github.com/a/b",
        )
        save_snapshots({"All": [repo]}, prune=True)
        assert (tmp_path / "snapshots.json").exists()


class TestCliTokenDeprecation:
    def test_token_flag_warns_and_sets_env(self, monkeypatch):
        """Invoke the real cli.main() deprecation path (no network)."""
        import sys
        from unittest.mock import patch
        from daily_github_pulse import cli
        from daily_github_pulse.forges.base import ForgeRepo

        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.setattr(
            sys, "argv", ["prog", "--token", "ghp_secret", "--forge", "github"]
        )

        fake_repo = ForgeRepo(
            forge="github", id="1", full_name="a/b", stars=1, forks=0,
            language=None, description=None,
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
            url="https://github.com/a/b",
        )

        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_client = mock_gf.return_value
            mock_client.search_repos.return_value = {"New Today": [fake_repo]}
            with patch.object(cli, "load_snapshots", return_value={}):
                with patch.object(cli, "save_snapshots"):
                    import warnings as _w
                    with _w.catch_warnings(record=True) as caught:
                        _w.simplefilter("always")
                        cli.main()

        assert any(
            issubclass(w.category, DeprecationWarning)
            and "GITHUB_TOKEN" in str(w.message)
            for w in caught
        )
        assert cli.os.environ.get("GITHUB_TOKEN") == "ghp_secret"


class TestCliMutualExclusion:
    """CLI must reject mutually-exclusive keyword modes with a clean
    argparse error (exit code 2), not a ValueError traceback."""

    def _run_main(self, monkeypatch, argv):
        import sys
        from daily_github_pulse import cli

        monkeypatch.setattr(sys, "argv", ["prog"] + argv)
        with pytest.raises(SystemExit) as exc_info:
            cli.main()
        return exc_info.value.code

    def test_keyword_plus_keywords_exits_2(self, monkeypatch):
        assert self._run_main(monkeypatch, ["--keyword", "a", "--keywords", "b"]) == 2

    def test_keyword_plus_bool_query_exits_2(self, monkeypatch):
        assert (
            self._run_main(monkeypatch, ["--keyword", "a", "--bool-query", "b AND c"])
            == 2
        )

    def test_keywords_plus_bool_query_exits_2(self, monkeypatch):
        assert (
            self._run_main(monkeypatch, ["--keywords", "a", "--bool-query", "b"]) == 2
        )


class TestCliSearchQueryWiring:
    """The CLI builds ONE validated SearchQuery and passes query= to clients."""

    def _run_main(self, monkeypatch, argv, fake_results=None):
        import sys
        from daily_github_pulse import cli

        monkeypatch.setattr(sys, "argv", ["prog"] + argv)
        if fake_results is None:
            fake_results = {}

        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_client = mock_gf.return_value
            mock_client.search_repos.return_value = fake_results
            with patch.object(cli, "load_snapshots", return_value={}):
                with patch.object(cli, "save_snapshots"):
                    cli.main()
        return mock_gf, mock_client

    def test_top_n_zero_exits_2(self, monkeypatch):
        from daily_github_pulse import cli

        monkeypatch.setattr(sys, "argv", ["prog", "-n", "0"])
        with pytest.raises(SystemExit) as exc_info:
            cli.main()
        assert exc_info.value.code == 2

    def test_days_zero_exits_2(self, monkeypatch):
        from daily_github_pulse import cli

        monkeypatch.setattr(sys, "argv", ["prog", "-d", "0"])
        with pytest.raises(SystemExit) as exc_info:
            cli.main()
        assert exc_info.value.code == 2

    def test_single_forge_receives_search_query(self, monkeypatch):
        from daily_github_pulse.core.query import SearchQuery

        _, mock_client = self._run_main(
            monkeypatch, ["--forge", "github", "-l", "python", "-n", "3"],
            fake_results={"New Today": []},
        )
        _, kwargs = mock_client.search_repos.call_args
        q = kwargs.get("query")
        assert isinstance(q, SearchQuery)
        assert q.language == "python"
        assert q.top_n == 3
        assert q.since_days == 1

    def test_multi_forge_receives_search_query(self, monkeypatch):
        from daily_github_pulse.core.query import SearchQuery

        _, mock_client = self._run_main(
            monkeypatch,
            ["--forge", "github,gitlab", "--keywords", "LLM", "agent"],
            fake_results={},
        )
        # Both forge clients were asked with a validated SearchQuery
        assert mock_client.search_repos.call_count == 2
        for call in mock_client.search_repos.call_args_list:
            _, kwargs = call
            q = kwargs.get("query")
            assert isinstance(q, SearchQuery)
            assert q.keywords == ("LLM", "agent")


class TestCliErrorHandling:
    """R5-2/R5-3: API failures must produce clean CLI errors, not tracebacks."""

    def test_rate_limit_exits_1_with_retry_hint(self, monkeypatch, capsys):
        import sys as _sys

        from daily_github_pulse import cli
        from daily_github_pulse.core.http import RateLimitError

        monkeypatch.setattr(_sys, "argv", ["prog", "--forge", "github"])
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_repos.side_effect = RateLimitError(
                "Rate limit exceeded for https://api.github.com.",
                retry_after="42",
            )
            with pytest.raises(SystemExit) as exc_info:
                cli.main()

        assert exc_info.value.code == 1
        err = capsys.readouterr().err
        assert "github search failed" in err
        assert "Retry after 42s" in err
        # No traceback leaked to stderr
        assert "Traceback" not in err

    def test_http_error_exits_1_cleanly(self, monkeypatch, capsys):
        import sys as _sys

        from daily_github_pulse import cli
        from daily_github_pulse.core.http import HttpError

        monkeypatch.setattr(_sys, "argv", ["prog", "--forge", "github"])
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_repos.side_effect = HttpError(
                "HTTP 500 for https://api.github.com.", status_code=500
            )
            with pytest.raises(SystemExit) as exc_info:
                cli.main()

        assert exc_info.value.code == 1
        err = capsys.readouterr().err
        assert "github search failed" in err
        assert "Traceback" not in err

    def test_transport_error_exits_1_cleanly(self, monkeypatch, capsys):
        import sys as _sys

        import requests

        from daily_github_pulse import cli

        monkeypatch.setattr(_sys, "argv", ["prog", "--forge", "github"])
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_repos.side_effect = requests.ConnectionError(
                "connection reset"
            )
            with pytest.raises(SystemExit) as exc_info:
                cli.main()

        assert exc_info.value.code == 1
        assert "Traceback" not in capsys.readouterr().err

    def test_all_forges_failed_exits_1(self, monkeypatch, capsys):
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv", ["prog", "--forge", "github,gitlab"]
        )
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_repos.side_effect = RuntimeError("boom")
            with pytest.raises(SystemExit) as exc_info:
                cli.main()

        assert exc_info.value.code == 1
        err = capsys.readouterr().err
        assert "All forge searches failed" in err


class TestStreamHardening:
    """R5-1: piped/redirected output on Windows must not crash on emoji."""

    def test_reconfigures_streams_with_reconfigure(self, monkeypatch):
        from daily_github_pulse import cli

        calls: list[dict] = []

        class FakeStream:
            def reconfigure(self, **kwargs):
                calls.append(kwargs)

        monkeypatch.setattr(cli.sys, "stdout", FakeStream())
        monkeypatch.setattr(cli.sys, "stderr", FakeStream())
        cli._harden_streams()

        assert calls == [{"encoding": "utf-8", "errors": "replace"}] * 2

    def test_tolerates_streams_without_reconfigure(self, monkeypatch):
        import io

        from daily_github_pulse import cli

        monkeypatch.setattr(cli.sys, "stdout", io.StringIO())
        monkeypatch.setattr(cli.sys, "stderr", io.StringIO())
        cli._harden_streams()  # must not raise

    @pytest.mark.skipif(
        "utf" in __import__("locale").getpreferredencoding(False).lower(),
        reason="preferred encoding is already UTF-8",
    )
    def test_emoji_survives_pipe_after_hardening(self):
        """End-to-end: a child process whose stdout is a pipe (locale code
        page) can print emoji after _harden_streams()."""
        import subprocess

        src = str(Path(__file__).resolve().parents[1] / "src")
        code = (
            "import sys;"
            f"sys.path.insert(0, {src!r});"
            "from daily_github_pulse.cli import _harden_streams;"
            "_harden_streams();"
            "print('\U0001f50d ok')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
        )
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")
        assert "\U0001f50d ok".encode("utf-8") in proc.stdout


class TestAIFilterGiteaUrl:
    """R5-7: README snippets for custom Gitea instances must use the
    user's --gitea-url, not the default gitea.com endpoint."""

    def test_fetch_readme_snippet_forwards_gitea_base_url(self):
        from daily_github_pulse.ai.filter import fetch_readme_snippet

        fake_client = MagicMock()
        fake_client.fetch_readme.return_value = "# codeberg readme"
        with patch(
            "daily_github_pulse.forges.get_forge", return_value=fake_client
        ) as mock_gf:
            result = fetch_readme_snippet(
                "owner/repo",
                forge="gitea",
                gitea_url="https://codeberg.org/",  # trailing slash on purpose
            )
        mock_gf.assert_called_once_with(
            "gitea", base_url="https://codeberg.org/api/v1"
        )
        assert result == "# codeberg readme"

    def test_fetch_readme_snippet_without_gitea_url_uses_default(self):
        from daily_github_pulse.ai.filter import fetch_readme_snippet

        fake_client = MagicMock()
        fake_client.fetch_readme.return_value = ""
        with patch(
            "daily_github_pulse.forges.get_forge", return_value=fake_client
        ) as mock_gf:
            fetch_readme_snippet("owner/repo", forge="gitea")
        mock_gf.assert_called_once_with("gitea")


class TestGitHubClientSearchQuery:
    def test_accepts_search_query_object(self):
        from daily_github_pulse.forges.github import GitHubClient

        client = GitHubClient(token="t")
        with patch("daily_github_pulse.forges.github.get_json") as mock_get:
            mock_get.return_value = {"items": []}
            q = SearchQuery(language="python", top_n=3)
            client.search_repos(query=q)
        assert mock_get.called
        # Verify the language filter and top_n reached the request params
        call_kwargs = mock_get.call_args.kwargs
        params = call_kwargs.get("params", {})
        assert "language:python" in params.get("q", "")
        assert params.get("per_page") == 3

    def test_legacy_kwargs_still_work(self):
        from daily_github_pulse.forges.github import GitHubClient

        client = GitHubClient(token="t")
        with patch("daily_github_pulse.forges.github.get_json") as mock_get:
            mock_get.return_value = {"items": []}
            client.search_repos(language="go", top_n=2)
        assert mock_get.called
        call_kwargs = mock_get.call_args.kwargs
        params = call_kwargs.get("params", {})
        assert "language:go" in params.get("q", "")
        assert params.get("per_page") == 2
