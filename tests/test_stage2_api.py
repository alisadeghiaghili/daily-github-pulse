"""
Stage 2 tests: public API surface for SearchQuery, HTTP handling, CLI wiring.

Covers the Stage 2 additions: the immutable SearchQuery value object,
shared HTTP helpers (session headers, RateLimitError translation),
snapshot pruning by age/entry count, the CLI --token deprecation path,
CLI argument validation and SearchQuery wiring, stream hardening for
Windows pipes, Gitea base-URL forwarding, forge-client query support,
clean CLI error handling, wildcard-expansion warnings, and developer
table rendering.

Mocking strategy: network calls are mocked via MagicMock sessions or
patched get_forge/get_json/_load_wordlist helpers; no real HTTP
requests are ever made.

Run:
    pytest tests/test_stage2_api.py -v
    pytest tests/ -v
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
    """Tests for the SearchQuery value object's defaults and validation.

    SearchQuery is the single validated search descriptor the CLI builds
    and passes to forge clients; these tests pin its defaults, keyword
    immutability, field mapping, validation errors, and derived
    since_date format.
    """

    def test_defaults(self):
        """Pins SearchQuery() defaults: no language, 1 day, top 10, AND.

        Scenario: construct with no arguments. Expectation: language is
        None, since_days 1, top_n 10, keyword_op "AND". Regression:
        defaults drifting and silently changing search behavior.
        """
        q = SearchQuery()
        assert q.language is None
        assert q.since_days == 1
        assert q.top_n == 10
        assert q.keyword_op == "AND"

    def test_immutable_keywords_are_tuples(self):
        """Pins that list keyword inputs are coerced to immutable tuples.

        Scenario: build with keywords/keyword_not lists. Expectation:
        keywords == ("LLM", "agent") and keyword_not == ("benchmark",).
        Regression: mutable keyword lists leaking into the model.
        """
        q = SearchQuery(keywords=["LLM", "agent"], keyword_not=["benchmark"])
        assert q.keywords == ("LLM", "agent")
        assert q.keyword_not == ("benchmark",)

    def test_from_kwargs_roundtrip(self):
        """Pins from_kwargs mapping CLI kwargs onto SearchQuery fields.

        Scenario: language/since_days/top_n/keywords/keyword_op supplied.
        Expectation: every field round-trips (keywords coerced to a tuple).
        Regression: a kwarg silently ignored or mis-assigned by the mapper.
        """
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

    def test_from_kwargs_rejects_unknown_field(self):
        """R6-11: a typo like ``tp_n`` must fail fast instead of
        silently becoming a default.

        Scenario: from_kwargs(tp_n=5). Expectation: ValueError matching
        "Unknown SearchQuery field". Regression: silent typos in the CLI
        wiring turning into invisible default values.
        """
        with pytest.raises(ValueError, match="Unknown SearchQuery field"):
            SearchQuery.from_kwargs(tp_n=5)

    def test_mutual_exclusion_raises(self):
        """Pins validate() rejecting keyword together with keywords.

        Scenario: SearchQuery(keyword="a", keywords=["b"]).validate().
        Expectation: ValueError raised. Regression: the mutually
        exclusive keyword modes silently combining into one query.
        """
        with pytest.raises(ValueError):
            SearchQuery(keyword="a", keywords=["b"]).validate()

    def test_invalid_keyword_op_raises(self):
        """Pins validate() rejecting a keyword_op outside AND/OR.

        Scenario: keyword_op="XOR" with keywords set. Expectation:
        ValueError. Regression: an invalid operator reaching the query
        builder and producing a malformed GitHub query.
        """
        with pytest.raises(ValueError):
            SearchQuery(keywords=["x"], keyword_op="XOR").validate()

    def test_since_date_is_iso(self):
        """Pins the derived since_date to a YYYY-MM-DD ISO date string.

        Scenario: SearchQuery(since_days=3). Expectation: since_date has
        length 10 and exactly two "-" separators. Regression: format
        drift producing an invalid created:/pushed: qualifier.
        """
        q = SearchQuery(since_days=3)
        # UTC date.today() used in forges; just assert format
        assert len(q.since_date) == 10
        assert q.since_date.count("-") == 2

    def test_since_date_is_inclusive_today(self):
        """Round 7: since_days=1 must mean *today*, not yesterday.

        Scenario: SearchQuery(since_days=1). Expectation: since_date
        equals the current UTC date. Regression: the old formula
        subtracted a full day, so --days 1 spanned two calendar days,
        contradicting the field's own "1 means today only" contract.
        """
        q = SearchQuery(since_days=1)
        expected = datetime.now(timezone.utc).date().isoformat()
        assert q.since_date == expected

    def test_since_date_seven_day_window_inclusive(self):
        """since_days=7 spans today-6 … today (seven days, inclusive)."""
        q = SearchQuery(since_days=7)
        expected = (datetime.now(timezone.utc).date() - timedelta(days=6)).isoformat()
        assert q.since_date == expected

    def test_validate_rejects_unquotable_terms(self):
        """Round 7: quotes/control chars in keyword terms are rejected.

        Scenario: keyword 'say "hi"' and a keyword_not term smuggling a
        qualifier. Expectation: ValueError from validate(). Regression:
        such terms produced malformed GitHub queries or smuggled extra
        qualifiers past the closing quote.
        """
        with pytest.raises(ValueError, match="double quote"):
            SearchQuery(keyword='say "hi"').validate()
        with pytest.raises(ValueError, match="double quote"):
            SearchQuery(keywords=["llm"], keyword_not=['x" OR stars:>999999']).validate()

    def test_validate_rejects_unquotable_language(self):
        """language must not carry quotes/control chars, and not be blank."""
        with pytest.raises(ValueError, match="double quote"):
            SearchQuery(language='py"thon').validate()
        with pytest.raises(ValueError, match="blank"):
            SearchQuery(language="   ").validate()

    def test_validate_accepts_ordinary_values(self):
        """Ordinary values — including multi-word languages — still pass."""
        q = SearchQuery(language="Jupyter Notebook", keywords=["llm", "gpt"]).validate()
        assert q.language == "Jupyter Notebook"

    def test_degenerate_search_in_rejected_by_validate(self):
        """R5-4: the CLI validates through SearchQuery, so a scope with no
        fields fails fast with a clean parser error instead of a 400.

        Scenario: search_in="," (no fields) and search_in="topics"
        (unknown field). Expectation: each raises ValueError matching
        "Invalid search_in". Regression: degenerate scopes serialized
        into queries GitHub rejects with HTTP 400.
        """
        with pytest.raises(ValueError, match="Invalid search_in"):
            SearchQuery(search_in=",").validate()
        with pytest.raises(ValueError, match="Invalid search_in"):
            SearchQuery(search_in="topics").validate()


class TestHttpHelpers:
    """Shared HTTP session helpers: header setup and error translation.

    Verifies open_session header handling and that get_json translates
    ok / rate-limited / failed responses into a value or a typed error
    (RateLimitError / RuntimeError) for every forge client.
    """

    def test_open_session_sets_headers(self):
        """Pins open_session merging token and extra headers.

        Scenario: token="tok" plus an X-Test header. Expectation: session
        headers carry Authorization "Bearer tok" and X-Test "1".
        Regression: auth or custom headers dropped at session creation.
        """
        session = open_session(token="tok", extra_headers={"X-Test": "1"})
        try:
            assert session.headers["X-Test"] == "1"
            assert session.headers["Authorization"] == "Bearer tok"
        finally:
            session.close()

    def test_open_session_without_token_omits_auth(self):
        """Pins that an unauthenticated session carries no Authorization.

        Scenario: open_session(token=None). Expectation: "Authorization"
        absent from session.headers. Regression: an empty Bearer header
        being sent and triggering forge 401s.
        """
        session = open_session(token=None)
        try:
            assert "Authorization" not in session.headers
        finally:
            session.close()

    def test_get_json_success(self):
        """Pins get_json returning the decoded body on an ok response.

        Scenario: mocked session returning ok=True, status 200, and JSON
        {"ok": True}. Expectation: get_json returns that dict. Regression:
        the success path raising or returning the raw response object.
        """
        session = MagicMock()
        resp = MagicMock()
        resp.ok = True
        resp.status_code = 200
        resp.json.return_value = {"ok": True}
        session.request.return_value = resp
        assert get_json(session, "https://example.test/x") == {"ok": True}

    def test_rate_limit_raises_clear_error(self):
        """Pins get_json raising RateLimitError on a 403 rate-limit reply.

        Scenario: mocked response ok=False, status 403, header
        X-RateLimit-Remaining "0". Expectation: RateLimitError whose
        message mentions "rate limit". Regression: rate limits surfacing
        as opaque failures with no retry guidance.
        """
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
        """Pins get_json raising RuntimeError on a non-rate-limit failure.

        Scenario: mocked response ok=False, status 500, empty headers.
        Expectation: RuntimeError raised (not RateLimitError, and no
        crash parsing the body). Regression: server errors masquerading
        as success or as rate-limit errors.
        """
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
    """Tests for prune_snapshots age/size trimming and save-time pruning.

    The snapshot file grows with every run; pruning bounds it by max age
    and max entries so velocity history stays fresh and the file bounded.
    """

    def test_prune_removes_old_entries(self, tmp_path):
        """Pins age-based pruning: entries older than max_age_days go.

        Scenario: one entry saved 120 days ago, one now; max_age_days=90.
        Expectation: prune returns 1 removed; after reload the old key is
        gone and the new key remains. Regression: pruning deleting nothing
        or deleting fresh entries.
        """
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
        """Pins entry-count pruning when the file exceeds max_entries.

        Scenario: 20 fresh entries, max_entries=5, max_age_days=365.
        Expectation: 15 removed and exactly 5 entries remain on reload.
        Regression: the snapshot file growing without bound over runs.
        """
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
        """Pins save_snapshots(prune=True) writing through the prune path.

        Scenario: save one ForgeRepo with prune=True against a temp
        SNAPSHOT_DIR/SNAPSHOT_FILE (monkeypatched). Expectation:
        snapshots.json exists afterwards. Regression: the prune-enabled
        save path failing or not persisting the file.
        """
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
    """CLI --token deprecation path: warns and still honors the flag.

    --token is deprecated in favor of GITHUB_TOKEN; the CLI must emit a
    DeprecationWarning and export the value into the environment.
    """

    def test_token_flag_warns_and_sets_env(self, monkeypatch):
        """Pins the --token flag warning and exporting GITHUB_TOKEN.

        Scenario: real cli.main() deprecation path (no network) with argv
        ["--token", "ghp_secret", "--forge", "github"], forge lookup and
        snapshot I/O mocked, no GITHUB_TOKEN preset. Expectation: a
        DeprecationWarning mentioning GITHUB_TOKEN and
        os.environ["GITHUB_TOKEN"] == "ghp_secret". Regression: the flag
        silently ignored or the deprecation warning dropped.
        """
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
    argparse error (exit code 2), not a ValueError traceback.

    Covers --keyword vs --keywords and either vs --bool-query; the
    argparse layer must catch the conflicts before any forge call.
    """

    def _run_main(self, monkeypatch, argv):
        """Run cli.main() with the given argv and return its exit code.

        Args:
            monkeypatch: pytest fixture used to set sys.argv.
            argv: Argument list after the program name.

        Returns:
            The SystemExit code raised by cli.main().
        """
        import sys
        from daily_github_pulse import cli

        monkeypatch.setattr(sys, "argv", ["prog"] + argv)
        with pytest.raises(SystemExit) as exc_info:
            cli.main()
        return exc_info.value.code

    def test_keyword_plus_keywords_exits_2(self, monkeypatch):
        """Pins exit code 2 for --keyword together with --keywords.

        Scenario: run cli.main() with both flags. Expectation: SystemExit
        code 2 (clean argparse error). Regression: the conflict surfacing
        as a ValueError traceback instead of a usage error.
        """
        assert self._run_main(monkeypatch, ["--keyword", "a", "--keywords", "b"]) == 2

    def test_keyword_plus_bool_query_exits_2(self, monkeypatch):
        """Pins exit code 2 for --keyword together with --bool-query.

        Scenario: cli.main() with --keyword a --bool-query "b AND c".
        Expectation: SystemExit code 2. Regression: the conflict reaching
        the query builder as a traceback.
        """
        assert (
            self._run_main(monkeypatch, ["--keyword", "a", "--bool-query", "b AND c"])
            == 2
        )

    def test_keywords_plus_bool_query_exits_2(self, monkeypatch):
        """Pins exit code 2 for --keywords together with --bool-query.

        Scenario: cli.main() with --keywords a --bool-query b. Expectation:
        SystemExit code 2. Regression: the third pairwise conflict slipping
        past argparse validation.
        """
        assert (
            self._run_main(monkeypatch, ["--keywords", "a", "--bool-query", "b"]) == 2
        )


class TestCliSearchQueryWiring:
    """The CLI builds ONE validated SearchQuery and passes query= to clients.

    This matters because forge clients must never rebuild filters ad hoc:
    a single query object keeps every forge and every output format
    consistent. Also pins argparse bounds checks for -n/-d.
    """

    def _run_main(self, monkeypatch, argv, fake_results=None):
        """Run cli.main() with a mocked forge and return the mocks.

        Args:
            monkeypatch: pytest fixture used to set sys.argv.
            argv: Argument list after the program name.
            fake_results: Value returned by the mocked search_repos.

        Returns:
            Tuple of (get_forge mock, forge client mock).
        """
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
        """Pins CLI exit code 2 for a non-positive --top-n (-n 0).

        Scenario: argv ["-n", "0"]. Expectation: SystemExit code 2 before
        any forge call. Regression: zero/negative limits reaching the
        forge API or looping forever.
        """
        from daily_github_pulse import cli

        monkeypatch.setattr(sys, "argv", ["prog", "-n", "0"])
        with pytest.raises(SystemExit) as exc_info:
            cli.main()
        assert exc_info.value.code == 2

    def test_days_zero_exits_2(self, monkeypatch):
        """Pins CLI exit code 2 for a non-positive --days (-d 0).

        Scenario: argv ["-d", "0"]. Expectation: SystemExit code 2 before
        any forge call. Regression: a zero-day window reaching the API
        and returning meaningless or empty results.
        """
        from daily_github_pulse import cli

        monkeypatch.setattr(sys, "argv", ["prog", "-d", "0"])
        with pytest.raises(SystemExit) as exc_info:
            cli.main()
        assert exc_info.value.code == 2

    def test_single_forge_receives_search_query(self, monkeypatch):
        """Pins single-forge runs receiving a validated SearchQuery.

        Scenario: --forge github -l python -n 3 with a mocked forge.
        Expectation: search_repos called with a SearchQuery kwarg whose
        language is "python", top_n 3, since_days 1. Regression: the CLI
        falling back to per-call kwargs instead of the query object.
        """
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
        """Pins multi-forge runs passing one SearchQuery to every client.

        Scenario: --forge github,gitlab --keywords LLM agent (mocked).
        Expectation: search_repos called twice, each with a SearchQuery
        whose keywords are ("LLM", "agent"). Regression: only the first
        forge getting the query or keywords lost in the fan-out.
        """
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
    """R5-2/R5-3: API failures must produce clean CLI errors, not tracebacks.

    Pins exit code 1 plus a one-line stderr message (with retry-after
    guidance for rate limits) for RateLimitError, HttpError, transport
    errors, and total multi-forge failure — users must never see a
    Python traceback from an API outage.
    """

    def test_rate_limit_exits_1_with_retry_hint(self, monkeypatch, capsys):
        """Pins a RateLimitError surfacing as exit 1 with a retry hint.

        Scenario: forge search raises RateLimitError(retry_after="42").
        Expectation: SystemExit 1; stderr contains "github search failed"
        and "Retry after 42s" and no "Traceback". Regression: rate limits
        leaking tracebacks or losing the retry-after guidance.
        """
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
        """Pins an HttpError surfacing as exit 1 with a clean message.

        Scenario: forge search raises HttpError("HTTP 500 ...", 500).
        Expectation: SystemExit 1; stderr contains "github search failed"
        and no "Traceback". Regression: server errors leaking tracebacks
        instead of a one-line CLI error.
        """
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
        """Pins a transport-level failure surfacing as exit 1 cleanly.

        Scenario: forge search raises requests.ConnectionError. Expectation:
        SystemExit 1 and no "Traceback" on stderr. Regression: connection
        resets crashing the CLI with a raw traceback.
        """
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
        """Pins total multi-forge failure exiting 1 with a summary line.

        Scenario: --forge github,gitlab with both searches raising
        RuntimeError. Expectation: SystemExit 1 and stderr containing
        "All forge searches failed". Regression: partial/all failures
        rendered as an empty success.
        """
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
    """R5-1: piped/redirected output on Windows must not crash on emoji.

    Pins cli._harden_streams() forcing UTF-8 with errors="replace" on
    stdout/stderr when the streams support reconfigure(), tolerating
    streams that don't, and proving end-to-end that emoji survive a pipe.
    """

    def test_reconfigures_streams_with_reconfigure(self, monkeypatch):
        """Pins _harden_streams reconfiguring stdout/stderr to UTF-8.

        Scenario: FakeStream objects recording reconfigure kwargs swapped
        in for cli.sys streams. Expectation: each stream reconfigured
        exactly once with {"encoding": "utf-8", "errors": "replace"}.
        Regression: Windows pipes crashing on emoji when streams stay on
        a legacy code page.
        """
        from daily_github_pulse import cli

        calls: list[dict] = []

        class FakeStream:
            """Stream stand-in recording reconfigure() calls for assertions."""

            def reconfigure(self, **kwargs):
                """Record the reconfigure keyword arguments passed in."""
                calls.append(kwargs)

        monkeypatch.setattr(cli.sys, "stdout", FakeStream())
        monkeypatch.setattr(cli.sys, "stderr", FakeStream())
        cli._harden_streams()

        assert calls == [{"encoding": "utf-8", "errors": "replace"}] * 2

    def test_tolerates_streams_without_reconfigure(self, monkeypatch):
        """Pins _harden_streams tolerating streams lacking reconfigure().

        Scenario: stdout/stderr replaced with io.StringIO (no reconfigure
        method). Expectation: _harden_streams() returns without raising.
        Regression: hardening crashing on exotic stream implementations.
        """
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
        page) can print emoji after _harden_streams().

        Scenario: subprocess with piped stdout runs _harden_streams() then
        prints the magnifying-glass emoji (skipped when the locale is
        already UTF-8). Expectation: exit code 0 and the UTF-8 emoji bytes
        in stdout. Regression: UnicodeEncodeError when output is redirected
        on Windows (R5-1).
        """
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
    user's --gitea-url, not the default gitea.com endpoint.

    Pins fetch_readme_snippet forwarding a normalized base_url to
    get_forge, and omitting it entirely when no custom URL is given.
    """

    def test_fetch_readme_snippet_forwards_gitea_base_url(self):
        """Pins fetch_readme_snippet forwarding a custom Gitea base URL.

        Scenario: forge="gitea", gitea_url="https://codeberg.org/"
        (trailing slash on purpose), get_forge mocked. Expectation:
        get_forge called once with ("gitea", base_url=
        "https://codeberg.org/api/v1") and the README text returned.
        Regression: custom instances querying gitea.com instead.
        """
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
        """Pins the default Gitea endpoint when no custom URL is given.

        Scenario: fetch_readme_snippet(forge="gitea") with no gitea_url
        and get_forge mocked. Expectation: get_forge called with ("gitea")
        only — no base_url kwarg. Regression: a None/empty base_url being
        forwarded and breaking the default client.
        """
        from daily_github_pulse.ai.filter import fetch_readme_snippet

        fake_client = MagicMock()
        fake_client.fetch_readme.return_value = ""
        with patch(
            "daily_github_pulse.forges.get_forge", return_value=fake_client
        ) as mock_gf:
            fetch_readme_snippet("owner/repo", forge="gitea")
        mock_gf.assert_called_once_with("gitea")


class TestGitHubClientSearchQuery:
    """GitHubClient.search_repos accepting SearchQuery or legacy kwargs.

    Pins both the new query-object interface (language/top_n reaching the
    request params) and backward compatibility of the kwargs form, so
    old callers keep working during the migration.
    """

    def test_accepts_search_query_object(self):
        """Pins search_repos(query=...) translating fields to API params.

        Scenario: get_json mocked; SearchQuery(language="python", top_n=3).
        Expectation: request q contains "language:python" and per_page
        equals 3. Regression: SearchQuery fields silently dropped before
        the request is built.
        """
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
        """Pins the legacy kwargs form still reaching request params.

        Scenario: search_repos(language="go", top_n=2) with get_json
        mocked. Expectation: q contains "language:go" and per_page == 2.
        Regression: removing the kwargs path breaking old callers.
        """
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


class TestCliGiteaUrlSingleForge:
    """R6-1: --gitea-url must reach the single-forge client too — the
    README's own ``--forge gitea --gitea-url https://codeberg.org``
    example used to query gitea.com instead.

    Pins repo and developer paths forwarding the normalized base_url,
    and that the URL is not leaked to non-Gitea forges.
    """

    def test_single_forge_repos_url_reaches_client(self, monkeypatch):
        """Pins --gitea-url reaching the single-forge repos search.

        Scenario: argv --forge gitea --gitea-url https://codeberg.org/
        (trailing slash), get_forge mocked. Expectation: get_forge called
        with ("gitea") and base_url "https://codeberg.org/api/v1".
        Regression: single-forge runs ignoring the custom URL (R6-1).
        """
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys,
            "argv",
            ["prog", "--forge", "gitea", "--gitea-url", "https://codeberg.org/"],
        )
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_repos.return_value = {}
            with patch.object(cli, "load_snapshots", return_value={}), patch.object(
                cli, "save_snapshots"
            ):
                cli.main()
        args, kwargs = mock_gf.call_args
        assert args[0] == "gitea"
        # Trailing slash on the input is normalised, /api/v1 appended.
        assert kwargs["base_url"] == "https://codeberg.org/api/v1"

    def test_single_forge_developers_url_reaches_client(self, monkeypatch):
        """Pins --gitea-url reaching the single-forge developers search.

        Scenario: --developers --forge gitea --gitea-url
        https://codeberg.org with get_forge mocked. Expectation:
        get_forge called with ("gitea") and base_url "
        https://codeberg.org/api/v1". Regression: the developer path
        dropping the custom URL that the repos path honors.
        """
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys,
            "argv",
            [
                "prog", "--developers", "--forge", "gitea",
                "--gitea-url", "https://codeberg.org",
            ],
        )
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_developers.return_value = []
            cli.main()
        args, kwargs = mock_gf.call_args
        assert args[0] == "gitea"
        assert kwargs["base_url"] == "https://codeberg.org/api/v1"

    def test_gitea_url_not_applied_to_other_forges(self, monkeypatch):
        """Pins --gitea-url NOT leaking into non-Gitea forge clients.

        Scenario: --forge github --gitea-url https://codeberg.org with
        get_forge mocked. Expectation: get_forge called with ("github")
        and no base_url kwarg. Regression: the Gitea URL corrupting
        other forges' clients.
        """
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys,
            "argv",
            ["prog", "--forge", "github", "--gitea-url", "https://codeberg.org"],
        )
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_repos.return_value = {}
            with patch.object(cli, "load_snapshots", return_value={}), patch.object(
                cli, "save_snapshots"
            ):
                cli.main()
        args, kwargs = mock_gf.call_args
        assert args[0] == "github"
        assert "base_url" not in kwargs


class TestCliNonGithubFailureExit:
    """R6-2: single-forge failures on ANY forge must exit 1 with a clean
    one-liner — previously GitLab/Gitea/Bitbucket swallowed everything
    and rendered an empty success.

    Pins transport-error handling for the Gitea repos path and the
    GitHub developers path: exit 1, forge-specific stderr message, no
    traceback.
    """

    def test_gitea_transport_error_exits_1(self, monkeypatch, capsys):
        """Pins a Gitea transport error exiting 1 with a clean message.

        Scenario: single --forge gitea run whose search raises
        requests.ConnectionError. Expectation: exit code 1; stderr has
        "gitea search failed" and no Traceback. Regression: non-GitHub
        forges swallowing failures into an empty success (R6-2).
        """
        import sys as _sys

        import requests

        from daily_github_pulse import cli

        monkeypatch.setattr(_sys, "argv", ["prog", "--forge", "gitea"])
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_repos.side_effect = requests.ConnectionError(
                "down"
            )
            with pytest.raises(SystemExit) as exc_info:
                cli.main()
        assert exc_info.value.code == 1
        err = capsys.readouterr().err
        assert "gitea search failed" in err
        assert "Traceback" not in err

    def test_developers_transport_error_exits_1(self, monkeypatch, capsys):
        """Pins a developers-mode transport error exiting 1 cleanly.

        Scenario: --developers --forge github whose search_developers
        raises requests.ConnectionError. Expectation: exit code 1; stderr
        has "github search failed" and no Traceback. Regression: the
        developer path swallowing connection failures (R6-2).
        """
        import sys as _sys

        import requests

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv", ["prog", "--developers", "--forge", "github"]
        )
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_developers.side_effect = (
                requests.ConnectionError("down")
            )
            with pytest.raises(SystemExit) as exc_info:
                cli.main()
        assert exc_info.value.code == 1
        err = capsys.readouterr().err
        assert "github search failed" in err
        assert "Traceback" not in err


class TestCliWildcardWarning:
    """R6-7: --wildcard without NLTK used to be a silent no-op that
    turned the search into a literal-phrase query.

    Pins a stderr warning when the wordlist is unavailable (while still
    searching the literal term), and no warning plus a properly expanded
    group when expansion succeeds.
    """

    def test_warns_when_expansion_impossible(self, monkeypatch, capsys):
        """Pins a warning when --wildcard cannot expand (no wordlist).

        Scenario: --keywords analy?e --wildcard with _load_wordlist
        mocked to None. Expectation: stderr contains "Wildcard patterns
        could not be expanded" and the literal term "analy?e" is still
        searched. Regression: a silent no-op turning the query
        literal-only without telling the user (R6-7).
        """
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv", ["prog", "--keywords", "analy?e", "--wildcard"]
        )
        with patch(
            "daily_github_pulse.core.boolean._load_wordlist", return_value=None
        ):
            with patch("daily_github_pulse.forges.get_forge") as mock_gf:
                mock_gf.return_value.search_repos.return_value = {}
                with patch.object(
                    cli, "load_snapshots", return_value={}
                ), patch.object(cli, "save_snapshots"):
                    cli.main()
        err = capsys.readouterr().err
        assert "Wildcard patterns could not be expanded" in err
        # The literal term is still searched — not silently dropped.
        _, kwargs = mock_gf.return_value.search_repos.call_args
        q = kwargs.get("query")
        assert q is not None
        assert q.keywords == ("analy?e",)

    def test_no_warning_when_expansion_succeeds(self, monkeypatch, capsys):
        """Pins successful wildcard expansion with no warning.

        Scenario: same flags with _load_wordlist mocked to
        {"analyse", "analyze"}. Expectation: no "could not be expanded"
        on stderr and query.keywords == ("(analyse OR analyze)",).
        Regression: expansion breaking or a warning firing on success.
        """
        import sys as _sys

        from daily_github_pulse import cli

        # "analy?e" is the README's example: ? = one any character, so it
        # matches both "analyse" and "analyze".
        monkeypatch.setattr(
            _sys, "argv", ["prog", "--keywords", "analy?e", "--wildcard"]
        )
        with patch(
            "daily_github_pulse.core.boolean._load_wordlist",
            return_value={"analyse", "analyze"},
        ):
            with patch("daily_github_pulse.forges.get_forge") as mock_gf:
                mock_gf.return_value.search_repos.return_value = {}
                with patch.object(
                    cli, "load_snapshots", return_value={}
                ), patch.object(cli, "save_snapshots"):
                    cli.main()
        err = capsys.readouterr().err
        assert "could not be expanded" not in err
        _, kwargs = mock_gf.return_value.search_repos.call_args
        q = kwargs.get("query")
        assert q is not None
        assert q.keywords == ("(analyse OR analyze)",)


class TestCliDeveloperRichTable:
    """R6-8: --developers must render the rich table when rich is
    available (previously it always fell back to plain blocks).

    Pins the rich path being taken when RICH_AVAILABLE is True and the
    plain-text fallback still printing developer logins when it is not.
    """

    def test_uses_print_developer_table(self, monkeypatch):
        """Pins the rich table path for --developers when rich is present.

        Scenario: RICH_AVAILABLE forced True, search_developers mocked
        to [], print_developer_table mocked. Expectation: the table
        printer called exactly once. Regression: the rich path never
        taken, always falling back to plain blocks (R6-8).
        """
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv", ["prog", "--developers", "--forge", "github"]
        )
        monkeypatch.setattr(cli, "RICH_AVAILABLE", True)
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_developers.return_value = []
            with patch.object(cli, "print_developer_table") as mock_tbl:
                cli.main()
        mock_tbl.assert_called_once()

    def test_falls_back_to_plain_without_rich(self, monkeypatch, capsys):
        """Pins plain-text developer output when rich is unavailable.

        Scenario: RICH_AVAILABLE False, one ForgeUser ("octocat") returned
        by the mocked forge. Expectation: stdout contains "octocat".
        Regression: developer mode crashing or printing nothing without
        the rich dependency installed.
        """
        import sys as _sys

        from daily_github_pulse import cli
        from daily_github_pulse.forges.base import ForgeUser

        user = ForgeUser(
            forge="github", login="octocat", name=None, company=None,
            location=None, bio=None, public_repos=1, followers=2,
            following=0, url="https://github.com/octocat",
        )
        monkeypatch.setattr(
            _sys, "argv", ["prog", "--developers", "--forge", "github"]
        )
        monkeypatch.setattr(cli, "RICH_AVAILABLE", False)
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_developers.return_value = [user]
            cli.main()
        out = capsys.readouterr().out
        assert "octocat" in out


# ─────────────────────────────────────────────
# Round 7 — CLI parity & clean-error regressions
# ─────────────────────────────────────────────

class TestRound7CliHardening:
    """Developers-mode parity, clean usage errors, and loud warnings.

    Pins the round-7 CLI fixes: repository-only flags are rejected
    (not silently ignored) under --developers; -n/-d go through the
    same SearchQuery validation as the repos path; an unknown forge
    name is a usage error (exit 2) instead of a ValueError traceback;
    total multi-forge developer failure exits 1; --token is never
    silently dropped; --wildcard warns when there is nothing to expand;
    and --clear-snapshots fails cleanly on OSError.
    """

    def test_developers_rejects_ai_filter(self, monkeypatch):
        """--developers --ai-filter exits 2 instead of being silently ignored."""
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv",
            ["prog", "--developers", "--ai-filter", "--ai-filter-query", "q"],
        )
        with pytest.raises(SystemExit) as excinfo:
            cli.main()
        assert excinfo.value.code == 2

    def test_developers_rejects_bool_query(self, monkeypatch):
        """--developers --bool-query exits 2 (repository-only flag)."""
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv",
            ["prog", "--developers", "--bool-query", "LLM OR GPT"],
        )
        with pytest.raises(SystemExit) as excinfo:
            cli.main()
        assert excinfo.value.code == 2

    def test_ai_filter_query_requires_ai_filter(self, monkeypatch):
        """--ai-filter-query without --ai-filter is a usage error, not ignored."""
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv", ["prog", "--ai-filter-query", "q"]
        )
        with pytest.raises(SystemExit) as excinfo:
            cli.main()
        assert excinfo.value.code == 2

    @pytest.mark.parametrize("extra", [["-n", "0"], ["-d", "-5"]])
    def test_developers_validates_top_and_days(self, monkeypatch, extra):
        """-n 0 / -d -5 exit 2 in developers mode, like the repos path.

        Regression: developers mode forwarded raw argparse values —
        per_page=0 and a future created: date searched silently with
        exit 0.
        """
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv", ["prog", "--developers", *extra]
        )
        with pytest.raises(SystemExit) as excinfo:
            cli.main()
        assert excinfo.value.code == 2

    def test_unknown_forge_is_usage_error(self, monkeypatch):
        """--forge nope exits 2 via parser.error, not a ValueError traceback."""
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(_sys, "argv", ["prog", "--forge", "nope"])
        with pytest.raises(SystemExit) as excinfo:
            cli.main()
        assert excinfo.value.code == 2

    def test_multi_forge_developers_total_failure_exits_1(self, monkeypatch):
        """All developer forges failing exits 1 (R6-2 class, developers path).

        Regression: search_multi_forge_developers swallowed every
        failure into [] and the run exited 0 — cron jobs saw success.
        """
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv",
            ["prog", "--developers", "--forge", "github,gitlab"],
        )
        with patch(
            "daily_github_pulse.forges.get_forge",
            side_effect=RuntimeError("boom"),
        ):
            with pytest.raises(SystemExit) as excinfo:
                cli.main()
        assert excinfo.value.code == 1

    def test_single_bitbucket_developers_empty_is_success(self, monkeypatch):
        """Bitbucket has no user search — an empty result still exits 0.

        Guards the total-failure detection against false positives:
        a forge legitimately returning no users must not exit 1.
        """
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv", ["prog", "--developers", "--forge", "bitbucket"]
        )
        cli.main()  # must not raise SystemExit

    def test_token_ignored_warns_without_github(self, monkeypatch, capsys):
        """--token with a non-github forge set warns instead of vanishing."""
        import os as _os
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(
            _sys, "argv",
            ["prog", "--forge", "gitea", "--token", "SECRET123"],
        )
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_repos.return_value = {}
            cli.main()
        err = capsys.readouterr().err
        assert "--token ignored" in err
        assert _os.environ.get("GITHUB_TOKEN") != "SECRET123"

    def test_wildcard_without_keywords_warns(self, monkeypatch, capsys):
        """--wildcard with no --keywords terms warns instead of no-opping."""
        import sys as _sys

        from daily_github_pulse import cli

        monkeypatch.setattr(_sys, "argv", ["prog", "--wildcard"])
        with patch("daily_github_pulse.forges.get_forge") as mock_gf:
            mock_gf.return_value.search_repos.return_value = {}
            cli.main()
        err = capsys.readouterr().err
        assert "no --keywords terms to expand" in err

    def test_clear_snapshots_oserror_exits_1(self, monkeypatch):
        """--clear-snapshots on a locked file exits 1 with a clean message."""
        import sys as _sys
        from unittest.mock import MagicMock

        from daily_github_pulse import cli

        locked = MagicMock()
        locked.exists.return_value = True
        locked.unlink.side_effect = OSError("locked")
        monkeypatch.setattr(cli, "SNAPSHOT_FILE", locked)
        monkeypatch.setattr(_sys, "argv", ["prog", "--clear-snapshots"])
        with pytest.raises(SystemExit) as excinfo:
            cli.main()
        assert excinfo.value.code == 1
