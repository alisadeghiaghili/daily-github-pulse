"""
Test suite for daily-github-pulse.

Covers all public functions in github_repo_of_the_day.py plus the
forge-agnostic core (boolean query parsing/serialization, client-side
matching, SearchQuery integration): request headers, period resolution,
snapshot load/save with forge-prefixed keys, star deltas and velocity
formatting, repo rendering, trending searches (browse, single- and
multi-keyword), keyword-qualifier building, and the boolean query
parser.

Mocking strategy: GitHub API calls are mocked by patching
``requests.get`` (and forge/LLM helpers where noted); snapshot files
are redirected to pytest tmp_path via monkeypatch, so no network access
and no writes to the real ~/.daily-github-pulse/ folder are required.

Run:
    pytest tests/ -v
    pytest tests/ -v --tb=short   # compact tracebacks
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import github_repo_of_the_day as m


# ──────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────

def _ts(days_ago: float = 0) -> str:
    """Return a UTC ISO timestamp N days in the past.

    Args:
        days_ago: Number of days to subtract from the current UTC time
            (default 0, i.e. "now").

    Returns:
        ISO-8601 timestamp string for that moment, used to build
        snapshot ``saved_at`` values in tests.
    """
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


def _mock_response(items: list) -> MagicMock:
    """Build a mock requests.Response whose JSON body is ``{"items": items}``.

    Args:
        items: Repository dicts the fake GitHub Search API should return.

    Returns:
        A MagicMock response with ``json()`` returning the items payload
        and ``raise_for_status()`` succeeding silently.
    """
    resp = MagicMock()
    resp.json.return_value = {"items": items}
    resp.raise_for_status.return_value = None
    return resp


# ──────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────

@pytest.fixture()
def sample_repo() -> dict:
    """A minimal repo dict that mirrors GitHub Search API shape.

    Returns:
        Dict for "owner/repo": 12542 stars, 834 forks, Python, with
        description, timestamps, and html_url — the common input for
        delta and formatting tests.
    """
    return {
        "id": 1,
        "full_name": "owner/repo",
        "stargazers_count": 12542,
        "forks_count": 834,
        "language": "Python",
        "description": "A test repository",
        "created_at": "2025-03-10T00:00:00Z",
        "updated_at": "2026-06-01T00:00:00Z",
        "html_url": "https://github.com/owner/repo",
    }


@pytest.fixture()
def sample_snapshots() -> dict:
    """Snapshot taken exactly 2 days ago with 12 400 stars.

    Returns:
        Mapping with a bare "owner/repo" key at 12400 stars saved 2 days
        ago, so sample_repo (12542 stars) yields a +142 delta.
    """
    return {
        "owner/repo": {
            "stars": 12400,
            "saved_at": _ts(days_ago=2),
        }
    }


@pytest.fixture()
def tmp_snapshot_file(tmp_path, monkeypatch) -> Path:
    """
    Redirect SNAPSHOT_DIR and SNAPSHOT_FILE to a temp directory so tests
    never touch the real ~/.daily-github-pulse/ folder.

    Args:
        tmp_path: pytest-provided per-test temporary directory.
        monkeypatch: pytest fixture used to patch the velocity module's
            SNAPSHOT_DIR/SNAPSHOT_FILE globals.

    Returns:
        Path to the redirected snapshots.json inside the temp directory.
    """
    snap_dir = tmp_path / ".daily-github-pulse"
    snap_file = snap_dir / "snapshots.json"
    monkeypatch.setattr("daily_github_pulse.core.velocity.SNAPSHOT_DIR", snap_dir)
    monkeypatch.setattr("daily_github_pulse.core.velocity.SNAPSHOT_FILE", snap_file)
    return snap_file


@pytest.fixture()
def sample_user() -> dict:
    """A minimal enriched user dict that mirrors GitHub Users API shape.

    Returns:
        Dict for "octocat" with name, company, location, bio, repo/follower
        counts, and html_url, for developer-formatting tests.
    """
    return {
        "login": "octocat",
        "id": 583231,
        "name": "The Octocat",
        "company": "@GitHub",
        "location": "San Francisco, CA",
        "bio": "A mysterious developer who loves octopuses and cats.",
        "public_repos": 8,
        "followers": 17000,
        "following": 9,
        "html_url": "https://github.com/octocat",
    }


# ──────────────────────────────────────────────
# get_headers
# ──────────────────────────────────────────────

class TestGetHeaders:
    """Request-header construction for GitHub API calls.

    Pins that get_headers always sends the GitHub JSON Accept header and
    adds the Bearer Authorization header only when a token is configured.
    """

    def test_no_token_omits_authorization(self, monkeypatch):
        """Pins header shape when GITHUB_TOKEN is None.

        Scenario: token unset, call get_headers(). Expectation: no
        "Authorization" key and Accept == "application/vnd.github+json".
        Regression: an empty/bogus Authorization header on anonymous calls.
        """
        monkeypatch.setattr(m, "GITHUB_TOKEN", None)
        headers = m.get_headers()
        assert "Authorization" not in headers
        assert headers["Accept"] == "application/vnd.github+json"

    def test_with_token_includes_bearer(self, monkeypatch):
        """Pins the Authorization header when a token is set.

        Scenario: GITHUB_TOKEN patched to "ghp_test123". Expectation:
        headers["Authorization"] == "Bearer ghp_test123". Regression:
        token dropped or mis-prefixed, causing anonymous rate limits.
        """
        monkeypatch.setattr(m, "GITHUB_TOKEN", "ghp_test123")
        headers = m.get_headers()
        assert headers["Authorization"] == "Bearer ghp_test123"

    def test_accept_header_always_present(self, monkeypatch):
        """Pins the Accept header for both token states.

        Scenario: iterate GITHUB_TOKEN over (None, "ghp_x"), calling
        get_headers() each time. Expectation: "Accept" present in both.
        Regression: the Accept header lost on one of the two auth paths.
        """
        for token in (None, "ghp_x"):
            monkeypatch.setattr(m, "GITHUB_TOKEN", token)
            assert "Accept" in m.get_headers()


# ──────────────────────────────────────────────
# resolve_period
# ──────────────────────────────────────────────

class TestResolvePeriod:
    """Period-token resolution for --period / --days.

    Pins the mapping day→1, week→7, month→30, pass-through of an explicit
    days value when no period is given, case/whitespace tolerance, and a
    ValueError with a helpful message for anything else.
    """

    def test_day_returns_1(self):
        """Pins resolve_period("day", 99) == 1.

        Scenario: period token "day" with a conflicting days value.
        Expectation: 1 day returned. Regression: the day mapping drifting
        and changing the search window.
        """
        assert m.resolve_period("day", 99) == 1

    def test_week_returns_7(self):
        """Pins resolve_period("week", 99) == 7.

        Scenario: period token "week" with a conflicting days value.
        Expectation: 7 days returned. Regression: the week mapping
        drifting away from one week.
        """
        assert m.resolve_period("week", 99) == 7

    def test_month_returns_30(self):
        """Pins resolve_period("month", 99) == 30.

        Scenario: period token "month" with a conflicting days value.
        Expectation: 30 days returned. Regression: the month mapping
        drifting away from a 30-day month.
        """
        assert m.resolve_period("month", 99) == 30

    def test_none_returns_days_argument(self):
        """Pins pass-through of the days argument when period is None.

        Scenario: resolve_period(None, 14). Expectation: 14. Regression:
        a custom --days window being overridden by a default.
        """
        assert m.resolve_period(None, 14) == 14

    def test_none_returns_default_days(self):
        """Pins the single-day result when period is None and days is 1.

        Scenario: resolve_period(None, 1). Expectation: 1. Regression:
        the no-period default changing away from a single day.
        """
        assert m.resolve_period(None, 1) == 1

    def test_period_takes_precedence_over_days(self):
        """Pins period winning over a large days value.

        Scenario: resolve_period("week", 999). Expectation: 7, not 999.
        Regression: precedence flipping so --period is ignored.
        """
        assert m.resolve_period("week", 999) == 7

    def test_case_insensitive_upper(self):
        """Pins upper-case period tokens.

        Scenario: resolve_period("WEEK", 1). Expectation: 7. Regression:
        token matching becoming case-sensitive and rejecting "WEEK".
        """
        assert m.resolve_period("WEEK", 1) == 7

    def test_case_insensitive_mixed(self):
        """Pins mixed-case period tokens.

        Scenario: resolve_period("Month", 1). Expectation: 30. Regression:
        case normalization removed, rejecting valid user input.
        """
        assert m.resolve_period("Month", 1) == 30

    def test_whitespace_stripped(self):
        """Pins whitespace tolerance around period tokens.

        Scenario: resolve_period("  day  ", 1). Expectation: 1. Regression:
        untrimmed input failing validation with a spurious "Unknown
        period" error.
        """
        assert m.resolve_period("  day  ", 1) == 1

    def test_invalid_period_raises_value_error(self):
        """Pins ValueError for an unknown period token.

        Scenario: resolve_period("yesterday", 1). Expectation: ValueError
        matching "Unknown period". Regression: invalid input silently
        falling back to a default window.
        """
        with pytest.raises(ValueError, match="Unknown period"):
            m.resolve_period("yesterday", 1)

    def test_invalid_period_message_lists_valid_options(self):
        """Pins the error message listing day/week/month options.

        Scenario: resolve_period("quarterly", 1) raises. Expectation: the
        message mentions "day", "week", and "month". Regression: the
        helpful-options hint disappearing from the error.
        """
        with pytest.raises(ValueError) as exc_info:
            m.resolve_period("quarterly", 1)
        msg = str(exc_info.value)
        assert "day" in msg
        assert "week" in msg
        assert "month" in msg

    def test_all_valid_period_tokens(self):
        """Pins the full valid-token table in one data-driven loop.

        Scenario: each of day/week/month with days=0. Expectation: results
        1/7/30 respectively. Regression: any single mapping changing
        without the others changing too.
        """
        expected = {"day": 1, "week": 7, "month": 30}
        for period, days in expected.items():
            assert m.resolve_period(period, 0) == days


# ──────────────────────────────────────────────
# load_snapshots
# ──────────────────────────────────────────────

class TestLoadSnapshots:
    """Snapshot-file loading with graceful failure modes.

    Pins that load_snapshots returns {} for a missing or corrupt file and
    the exact stored mapping for a valid one — velocity code must never
    crash on a bad snapshot file.
    """

    def test_returns_empty_dict_when_file_missing(self, tmp_snapshot_file):
        """Pins an empty result when no snapshot file exists.

        Scenario: tmp_snapshot_file redirected, file never created.
        Expectation: load_snapshots() == {}. Regression: first-run crash
        (FileNotFoundError) instead of a clean empty state.
        """
        assert m.load_snapshots() == {}

    def test_returns_empty_dict_on_corrupt_json(self, tmp_snapshot_file):
        """Pins an empty result on unparseable snapshot JSON.

        Scenario: file contains "not valid json". Expectation:
        load_snapshots() == {}. Regression: corrupt files raising
        JSONDecodeError and breaking every run until manual cleanup.
        """
        tmp_snapshot_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_snapshot_file.write_text("not valid json", encoding="utf-8")
        assert m.load_snapshots() == {}

    def test_loads_valid_snapshot_file(self, tmp_snapshot_file, sample_snapshots):
        """Pins round-tripping a valid snapshot file.

        Scenario: write sample_snapshots as JSON, then load it. Expectation:
        the loaded dict equals the fixture exactly. Regression: loading
        dropping or transforming entries (keys, stars, timestamps).
        """
        tmp_snapshot_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_snapshot_file.write_text(
            json.dumps(sample_snapshots, ensure_ascii=False),
            encoding="utf-8",
        )
        result = m.load_snapshots()
        assert result == sample_snapshots


# ──────────────────────────────────────────────
# save_snapshots
# ──────────────────────────────────────────────

class TestSaveSnapshots:
    """Snapshot persistence: file creation, forge-keyed writes, merging.

    Pins that save_snapshots creates the directory/file, writes
    ``forge:full_name``-prefixed entries with current star counts, merges
    across calls, and overwrites stale entries for the same repo.
    """

    def _make_repos(self, full_name: str, stars: int) -> dict:
        """Build a one-category payload containing a single repo entry.

        Args:
            full_name: Repository slug, e.g. "owner/repo".
            stars: Star count to record for the repo.

        Returns:
            Dict {"Category": [repo dict]} accepted by save_snapshots.
        """
        return {
            "Category": [
                {
                    "full_name": full_name,
                    "stargazers_count": stars,
                    "id": 1,
                }
            ]
        }

    def test_creates_directory_and_file(self, tmp_snapshot_file):
        """Pins directory/file creation on first save.

        Scenario: save one repo into an empty temp snapshot dir.
        Expectation: snapshots.json exists afterwards. Regression: save
        crashing or silently skipping when the directory is absent.
        """
        m.save_snapshots(self._make_repos("owner/repo", 100))
        assert tmp_snapshot_file.exists()

    def test_written_stars_match_repo(self, tmp_snapshot_file):
        """Pins the written entry keyed "github:owner/repo" with correct stars.

        Scenario: save owner/repo at 500 stars. Expectation: the JSON has
        data["github:owner/repo"]["stars"] == 500 (R6-6 forge-key space).
        Regression: wrong key prefix or star value persisted.
        """
        m.save_snapshots(self._make_repos("owner/repo", 500))
        data = json.loads(tmp_snapshot_file.read_text(encoding="utf-8"))
        # R6-6: legacy GitHub dicts key in the same ``forge:`` space.
        assert data["github:owner/repo"]["stars"] == 500

    def test_merges_with_existing_data(self, tmp_snapshot_file):
        """Pins merging across successive saves.

        Scenario: save owner/alpha then owner/beta. Expectation: both
        "github:owner/alpha" and "github:owner/beta" present. Regression:
        each save replacing the whole file and losing history.
        """
        m.save_snapshots(self._make_repos("owner/alpha", 100))
        m.save_snapshots(self._make_repos("owner/beta", 200))
        data = json.loads(tmp_snapshot_file.read_text(encoding="utf-8"))
        assert "github:owner/alpha" in data
        assert "github:owner/beta" in data

    def test_overwrites_existing_entry_for_same_repo(self, tmp_snapshot_file):
        """Pins overwriting an entry for the same repo.

        Scenario: save owner/repo at 100 then at 999. Expectation: the
        stored stars value is 999 (latest wins). Regression: stale star
        counts surviving and corrupting future deltas.
        """
        m.save_snapshots(self._make_repos("owner/repo", 100))
        m.save_snapshots(self._make_repos("owner/repo", 999))
        data = json.loads(tmp_snapshot_file.read_text(encoding="utf-8"))
        assert data["github:owner/repo"]["stars"] == 999


class TestSnapshotKeyUnification:
    """R6-6: one ``forge:full_name`` key space for every payload shape,
    atomic writes, and legacy bare-key snapshots stay readable."""

    def test_dict_payload_writes_github_prefix(self, tmp_snapshot_file):
        """Pins dict payloads persisting under the github: key space.

        Scenario: save {"Cat": [dict repo]} at 7 stars. Expectation:
        data["github:owner/repo"]["stars"] == 7 and no bare "owner/repo"
        key. Regression: legacy bare-key writes resurrecting and splitting
        the key space (R6-6).
        """
        m.save_snapshots(
            {"Cat": [{"full_name": "owner/repo", "stargazers_count": 7}]}
        )
        data = json.loads(tmp_snapshot_file.read_text(encoding="utf-8"))
        assert data["github:owner/repo"]["stars"] == 7
        assert "owner/repo" not in data

    def test_forge_repo_and_dict_share_one_entry(self, tmp_snapshot_file):
        """Pins one entry per repo across ForgeRepo and dict payloads.

        Scenario: save the same repo as ForgeRepo (10 stars) then as a
        dict (99 stars). Expectation: exactly one key "github:owner/repo"
        whose stars is 99. Regression: the two payload shapes producing
        two entries and double-counting the repo.
        """
        from daily_github_pulse.forges.base import ForgeRepo

        fr = ForgeRepo(
            forge="github", id="1", full_name="owner/repo", stars=10,
            forks=0, language=None, description=None,
            created_at="", updated_at="", url="",
        )
        legacy = {"full_name": "owner/repo", "stargazers_count": 99}
        m.save_snapshots({"A": [fr]})
        m.save_snapshots({"A": [legacy]})
        data = json.loads(tmp_snapshot_file.read_text(encoding="utf-8"))
        # Same repo through both payload shapes → one entry, not two.
        assert list(data.keys()) == ["github:owner/repo"]
        assert data["github:owner/repo"]["stars"] == 99

    def test_legacy_bare_key_still_readable_for_dicts(self, sample_repo):
        """Pins legacy bare-key snapshots still feeding dict deltas.

        Scenario: snapshots keyed "owner/repo" (no prefix) at 12400 stars;
        sample_repo at 12542. Expectation: star_delta == 142. Regression:
        old snapshot files becoming unreadable after key unification.
        """
        snaps = {"owner/repo": {"stars": 12400, "saved_at": _ts(days_ago=2)}}
        assert m.star_delta(sample_repo, snaps) == 142

    def test_legacy_bare_key_still_readable_for_forge_repo(self):
        """Pins legacy bare-key snapshots still feeding ForgeRepo deltas.

        Scenario: bare-key snapshot at 100 stars vs ForgeRepo at 150.
        Expectation: star_delta == 50. Regression: ForgeRepo lookups
        requiring the forge: prefix and missing legacy entries.
        """
        from daily_github_pulse.forges.base import ForgeRepo

        fr = ForgeRepo(
            forge="github", id="1", full_name="owner/repo", stars=150,
            forks=0, language=None, description=None,
            created_at="", updated_at="", url="",
        )
        snaps = {"owner/repo": {"stars": 100, "saved_at": _ts(days_ago=1)}}
        assert m.star_delta(fr, snaps) == 50

    def test_no_temp_file_left_behind(self, tmp_snapshot_file):
        """Pins atomic writes leaving no .tmp residue.

        Scenario: save one repo, then check for snapshots.json.tmp in the
        snapshot dir. Expectation: the temp file does not exist. Regression:
        the atomic write-rename regressing to a non-atomic write that
        leaves temp files behind.
        """
        m.save_snapshots(
            {"Cat": [{"full_name": "owner/repo", "stargazers_count": 1}]}
        )
        tmp = tmp_snapshot_file.parent / (tmp_snapshot_file.name + ".tmp")
        assert not tmp.exists()


# ──────────────────────────────────────────────
# star_delta
# ──────────────────────────────────────────────

class TestStarDelta:
    """Star-count delta computation between repo and snapshot history.

    Pins None for unknown repos and the exact signed difference
    (current − snapshot) otherwise — the core number behind velocity.
    """

    def test_returns_none_for_new_repo(self, sample_repo):
        """Pins None when the repo has no snapshot entry.

        Scenario: sample_repo against an empty snapshots dict. Expectation:
        star_delta returns None (first run). Regression: a KeyError or a
        fabricated zero delta instead of the first-run signal.
        """
        assert m.star_delta(sample_repo, {}) is None

    def test_positive_delta(self, sample_repo, sample_snapshots):
        """Pins a positive delta from snapshot history.

        Scenario: sample_repo (12542 stars) vs a 2-day-old snapshot at
        12400. Expectation: star_delta == 142. Regression: sign flip or
        arithmetic error in the subtraction.
        """
        assert m.star_delta(sample_repo, sample_snapshots) == 142

    def test_zero_delta(self, sample_snapshots):
        """Pins a zero delta when stars are unchanged.

        Scenario: repo at exactly the snapshot's 12400 stars. Expectation:
        star_delta == 0. Regression: nonzero noise reported for a static
        repo.
        """
        repo = {"full_name": "owner/repo", "stargazers_count": 12400}
        assert m.star_delta(repo, sample_snapshots) == 0

    def test_negative_delta(self, sample_snapshots):
        """Pins a negative delta when stars decreased.

        Scenario: repo at 12000 vs a snapshot at 12400. Expectation:
        star_delta == -400. Regression: negative growth being clamped or
        mis-signed.
        """
        repo = {"full_name": "owner/repo", "stargazers_count": 12000}
        assert m.star_delta(repo, sample_snapshots) == -400


# ──────────────────────────────────────────────
# format_velocity
# ──────────────────────────────────────────────

class TestFormatVelocity:
    """Human-readable velocity rendering for delta values.

    Pins the first-run message, the "+" sign for growth, the star glyph
    for zero, the bare minus for declines, and comma-grouped large
    numbers.
    """

    def test_none_shows_first_run_message(self):
        """Pins the first-run message for a None delta.

        Scenario: format_velocity(None). Expectation: output contains
        "first run". Regression: new repos rendering a crash or a bogus
        numeric delta.
        """
        assert "first run" in m.format_velocity(None)

    def test_positive_delta_shows_plus_sign(self):
        """Pins the explicit plus sign for positive deltas.

        Scenario: format_velocity(142). Expectation: "+142" in output.
        Regression: growth rendered without "+" and looking static.
        """
        assert "+142" in m.format_velocity(142)

    def test_zero_delta(self):
        """Pins zero-delta rendering with the star glyph.

        Scenario: format_velocity(0). Expectation: the ⭐ glyph present.
        Regression: zero losing its dedicated visual treatment.
        """
        assert "\u2b50" in m.format_velocity(0)

    def test_negative_delta_no_plus_sign(self):
        """Pins negative deltas rendering a plain minus sign.

        Scenario: format_velocity(-3). Expectation: "-3" present and the
        malformed "+-3" absent. Regression: double-sign corruption on
        star-count declines.
        """
        result = m.format_velocity(-3)
        assert "-3" in result
        assert "+-3" not in result

    def test_large_number_uses_comma_separator(self):
        """Pins thousands separators in large velocities.

        Scenario: format_velocity(10000). Expectation: "10,000" in output.
        Regression: big numbers rendering ungrouped and hard to scan.
        """
        assert "10,000" in m.format_velocity(10000)


# ──────────────────────────────────────────────
# format_repo
# ──────────────────────────────────────────────

class TestFormatRepo:
    """Single-repo line rendering for the CLI report.

    Pins rank, full name, comma-grouped star count, URL, first-run vs
    delta velocity text, description/language fallbacks, and the 80-char
    description truncation.
    """

    def test_contains_full_name(self, sample_repo):
        """Pins the repo slug appearing in the rendered line.

        Scenario: format_repo(sample_repo, rank 1, no snapshots).
        Expectation: "owner/repo" in output. Regression: the identifying
        slug dropped from the report line.
        """
        assert "owner/repo" in m.format_repo(sample_repo, 1, {})

    def test_contains_rank(self, sample_repo):
        """Pins the rank number appearing in the rendered line.

        Scenario: format_repo with rank=3. Expectation: "#3" in output.
        Regression: ranking lost or mis-formatted in the report.
        """
        assert "#3" in m.format_repo(sample_repo, 3, {})

    def test_contains_star_count(self, sample_repo):
        """Pins the comma-grouped star count in the rendered line.

        Scenario: sample_repo with 12542 stars. Expectation: "12,542" in
        output. Regression: star counts rendered ungrouped or omitted.
        """
        assert "12,542" in m.format_repo(sample_repo, 1, {})

    def test_contains_html_url(self, sample_repo):
        """Pins the repository URL in the rendered line.

        Scenario: format_repo on sample_repo. Expectation:
        "https://github.com/owner/repo" in output. Regression: the
        clickable link lost from the report.
        """
        assert "https://github.com/owner/repo" in m.format_repo(sample_repo, 1, {})

    def test_no_snapshot_shows_first_run(self, sample_repo):
        """Pins first-run text when no snapshot exists.

        Scenario: empty snapshots dict. Expectation: "first run" in
        output. Regression: missing history rendering a crash or a fake
        delta instead of the first-run notice.
        """
        assert "first run" in m.format_repo(sample_repo, 1, {})

    def test_with_snapshot_shows_delta(self, sample_repo, sample_snapshots):
        """Pins the velocity delta when snapshot history exists.

        Scenario: sample_snapshots (12400 stars, 2 days old). Expectation:
        "+142" in output. Regression: history ignored in the rendered line.
        """
        assert "+142" in m.format_repo(sample_repo, 1, sample_snapshots)

    def test_missing_description_shows_fallback(self, sample_repo):
        """Pins the fallback text for a missing description.

        Scenario: sample_repo description set to None. Expectation:
        "No description" in output. Regression: None crashing the
        formatter or the fallback text vanishing.
        """
        sample_repo["description"] = None
        assert "No description" in m.format_repo(sample_repo, 1, {})

    def test_missing_language_shows_na(self, sample_repo):
        """Pins the N/A placeholder for a missing language.

        Scenario: sample_repo language set to None. Expectation: "N/A" in
        output. Regression: None leaking into the rendered line or
        crashing formatting.
        """
        sample_repo["language"] = None
        assert "N/A" in m.format_repo(sample_repo, 1, {})

    def test_description_truncated_to_80_chars(self, sample_repo):
        """Pins description truncation at exactly 80 characters.

        Scenario: description of 200 "x" characters. Expectation: 80 x's
        present and 81 absent. Regression: the truncation boundary
        drifting and producing over-long report lines.
        """
        sample_repo["description"] = "x" * 200
        out = m.format_repo(sample_repo, 1, {})
        assert "x" * 80 in out
        assert "x" * 81 not in out


# ──────────────────────────────────────────────
# search_trending_repos
# ──────────────────────────────────────────────

class TestSearchTrendingRepos:
    """Trending-search orchestration with a mocked GitHub Search API.

    Pins browse-mode category keys and star thresholds, search-mode keys
    and thresholds, time/language/keyword qualifier construction,
    cross-category deduplication, search_in validation, HTTP error
    propagation, and empty-result handling.
    """

    def _repo(self, repo_id: int, name: str) -> dict:
        """Build a GitHub-Search-shaped repo dict for mock responses.

        Args:
            repo_id: Numeric id used for deduplication assertions.
            name: full_name slug for the repo.

        Returns:
            Dict with 100 stars, Python language, and a github html_url.
        """
        return {
            "id": repo_id,
            "full_name": name,
            "stargazers_count": 100,
            "forks_count": 10,
            "language": "Python",
            "description": "",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-06-01T00:00:00Z",
            "html_url": f"https://github.com/{name}",
        }

    @patch("github_repo_of_the_day.requests.get")
    def test_browse_mode_returns_new_today_and_active_giants(self, mock_get):
        """Pins browse-mode result keys.

        Scenario: keyword=None with one mocked result. Expectation: result
        keys are exactly {"New Today", "Active Giants"}. Regression:
        category names changing and breaking downstream consumers.
        """
        mock_get.return_value = _mock_response([self._repo(1, "owner/alpha")])
        result = m.search_trending_repos()
        assert set(result.keys()) == {"New Today", "Active Giants"}

    @patch("github_repo_of_the_day.requests.get")
    def test_search_mode_returns_new_relevant_and_active_relevant(self, mock_get):
        """Pins search-mode result keys.

        Scenario: keyword="LLM" with one mocked result. Expectation: keys
        exactly {"New & Relevant", "Active & Relevant"}. Regression:
        keyword mode falling back to browse categories.
        """
        mock_get.return_value = _mock_response([self._repo(1, "owner/alpha")])
        result = m.search_trending_repos(keyword="LLM")
        assert set(result.keys()) == {"New & Relevant", "Active & Relevant"}

    @patch("github_repo_of_the_day.requests.get")
    def test_browse_mode_new_today_uses_stars_gt_10(self, mock_get):
        """Pins the New Today query using the stars:>10 threshold.

        Scenario: browse mode; inspect the first requests.get call.
        Expectation: params["q"] contains "stars:>10". Regression: the
        new-repos threshold drifting and changing what counts as new.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keyword=None)
        assert "stars:>10" in mock_get.call_args_list[0].kwargs["params"]["q"]

    @patch("github_repo_of_the_day.requests.get")
    def test_browse_mode_active_giants_uses_stars_gt_1000(self, mock_get):
        """Pins the Active Giants query using the stars:>1000 threshold.

        Scenario: browse mode; inspect the second requests.get call.
        Expectation: params["q"] contains "stars:>1000". Regression: the
        giants threshold drifting and mixing small repos into the list.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keyword=None)
        assert "stars:>1000" in mock_get.call_args_list[1].kwargs["params"]["q"]

    @patch("github_repo_of_the_day.requests.get")
    def test_search_mode_new_relevant_uses_stars_gt_50(self, mock_get):
        """Pins the New & Relevant threshold (stars:>50, not >10).

        Scenario: keyword="LLM agent"; inspect the first call's q.
        Expectation: "stars:>50" present and "stars:>10" absent.
        Regression: search mode reusing the browse threshold.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keyword="LLM agent")
        q = mock_get.call_args_list[0].kwargs["params"]["q"]
        assert "stars:>50" in q
        assert "stars:>10" not in q

    @patch("github_repo_of_the_day.requests.get")
    def test_search_mode_active_relevant_uses_stars_gt_500(self, mock_get):
        """Pins the Active & Relevant threshold (stars:>500, not >1000).

        Scenario: keyword="LLM agent"; inspect the second call's q.
        Expectation: "stars:>500" present and "stars:>1000" absent.
        Regression: search mode reusing the browse giants threshold.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keyword="LLM agent")
        q = mock_get.call_args_list[1].kwargs["params"]["q"]
        assert "stars:>500" in q
        assert "stars:>1000" not in q

    @patch("github_repo_of_the_day.requests.get")
    def test_search_mode_preserves_time_dimension(self, mock_get):
        """Pins the time filter surviving into every search query.

        Scenario: keyword="MCP", since_days=7. Expectation: every call's q
        contains "created:>=" or "pushed:>=". Regression: the recency
        window silently dropped, returning stale repositories.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keyword="MCP", since_days=7)
        for c in mock_get.call_args_list:
            q = c.kwargs["params"]["q"]
            assert "created:>=" in q or "pushed:>=" in q

    @patch("github_repo_of_the_day.requests.get")
    def test_deduplication_across_categories(self, mock_get):
        """Pins cross-category deduplication by repo id.

        Scenario: both mocked categories return the same repo (id 1).
        Expectation: id 1 appears exactly once across all categories.
        Regression: the same repo listed twice in the report.
        """
        mock_get.return_value = _mock_response([self._repo(1, "owner/shared")])
        result = m.search_trending_repos()
        ids = [r["id"] for repos in result.values() for r in repos]
        assert ids.count(1) == 1

    @patch("github_repo_of_the_day.requests.get")
    def test_language_filter_appended_to_query(self, mock_get):
        """Pins the language filter appended to every query.

        Scenario: language="rust". Expectation: each call's q contains
        "language:rust". Regression: the language filter dropped, mixing
        languages into results.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(language="rust")
        for c in mock_get.call_args_list:
            assert "language:rust" in c.kwargs["params"]["q"]

    @patch("github_repo_of_the_day.requests.get")
    def test_keyword_single_word_quoted_in_query(self, mock_get):
        """Pins single-word keywords quoted as phrases.

        Scenario: keyword="LLM". Expectation: '"LLM"' in every call's q.
        Regression: the keyword emitted raw and reinterpreted by GitHub's
        query parser.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keyword="LLM")
        for c in mock_get.call_args_list:
            assert '"LLM"' in c.kwargs["params"]["q"]

    @patch("github_repo_of_the_day.requests.get")
    def test_keyword_multi_word_quoted_in_query(self, mock_get):
        """Pins multi-word keywords kept as one quoted phrase.

        Scenario: keyword="LLM agent". Expectation: '"LLM agent"' in
        every call's q. Regression: the phrase split into separate terms,
        broadening results unintentionally.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keyword="LLM agent")
        for c in mock_get.call_args_list:
            assert '"LLM agent"' in c.kwargs["params"]["q"]

    @patch("github_repo_of_the_day.requests.get")
    def test_keyword_includes_in_scope(self, mock_get):
        """Pins the in: scope qualifier from search_in.

        Scenario: keyword="MCP", search_in="name,description". Expectation:
        "in:name,description" in every call's q. Regression: the scope
        qualifier lost, searching fields the user excluded.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keyword="MCP", search_in="name,description")
        for c in mock_get.call_args_list:
            assert "in:name,description" in c.kwargs["params"]["q"]

    @patch("github_repo_of_the_day.requests.get")
    def test_no_keyword_produces_no_in_qualifier(self, mock_get):
        """Pins browse mode emitting no in: qualifier.

        Scenario: keyword=None. Expectation: " in:" absent from every
        call's q. Regression: a stray empty in: qualifier causing GitHub
        HTTP 400s on browse-mode searches.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keyword=None)
        for c in mock_get.call_args_list:
            assert " in:" not in c.kwargs["params"]["q"]

    def test_invalid_search_in_raises_value_error(self):
        """Pins ValueError for an unknown search_in token.

        Scenario: keyword="test", search_in="topics". Expectation:
        ValueError matching "Invalid search_in" before any request.
        Regression: invalid scopes reaching the API as HTTP 400s.
        """
        with pytest.raises(ValueError, match="Invalid search_in"):
            m.search_trending_repos(keyword="test", search_in="topics")

    def test_invalid_search_in_error_lists_valid_options(self):
        """Pins the error message listing name/description/readme.

        Scenario: search_in="xyz,topics" raises. Expectation: message
        mentions "name", "description", and "readme". Regression: the
        valid-option hint disappearing from the error.
        """
        with pytest.raises(ValueError) as exc_info:
            m.search_trending_repos(keyword="test", search_in="xyz,topics")
        msg = str(exc_info.value)
        assert "name" in msg and "description" in msg and "readme" in msg

    def test_valid_search_in_tokens_do_not_raise(self):
        """Pins all seven valid search_in combinations pass validation.

        Scenario: data-driven loop over every single field, pair, and the
        triple of name/description/readme. Expectation: no exception for
        any combo. Regression: a valid combination being falsely rejected.
        """
        valid_combos = [
            "name", "description", "readme",
            "name,description", "name,readme", "description,readme",
            "name,description,readme",
        ]
        with patch("github_repo_of_the_day.requests.get") as mock_get:
            mock_get.return_value = _mock_response([])
            for combo in valid_combos:
                m.search_trending_repos(keyword="test", search_in=combo)

    @patch("github_repo_of_the_day.requests.get")
    def test_http_error_propagates(self, mock_get):
        """Pins HTTP errors propagating instead of being swallowed.

        Scenario: mocked response raising requests.HTTPError from
        raise_for_status. Expectation: the same HTTPError escapes
        search_trending_repos. Regression: failures rendered as empty
        success lists.
        """
        import requests as req
        mock_get.return_value.raise_for_status.side_effect = req.HTTPError("403")
        with pytest.raises(req.HTTPError):
            m.search_trending_repos()

    @patch("github_repo_of_the_day.requests.get")
    def test_empty_results_per_category(self, mock_get):
        """Pins empty categories for empty API responses.

        Scenario: mocked API returns no items. Expectation: every category
        key maps to []. Regression: empty responses crashing or producing
        placeholder entries.
        """
        mock_get.return_value = _mock_response([])
        result = m.search_trending_repos()
        for repos in result.values():
            assert repos == []


# ──────────────────────────────────────────────
# build_keyword_qualifier  (Priority B)
# ──────────────────────────────────────────────

class TestBuildKeywordQualifier:
    """Keyword-list to GitHub query-qualifier serialization (Priority B).

    Pins quoting and per-term in: scopes, AND/OR joining (case- and
    whitespace-tolerant), NOT clauses and their ordering, whitespace
    stripping, degenerate-scope and invalid-operator validation, and
    passthrough of code-like and wildcard-expanded terms.
    """

    def test_single_keyword_is_quoted(self):
        """Pins a single keyword serialized as a quoted term.

        Scenario: build_keyword_qualifier(["LLM"]). Expectation: '"LLM"'
        in the result. Regression: the term emitted raw, letting GitHub
        reinterpret it as syntax.
        """
        assert '"LLM"' in m.build_keyword_qualifier(["LLM"])

    def test_single_multi_word_keyword_is_quoted_as_phrase(self):
        """Pins multi-word keywords kept as one quoted phrase.

        Scenario: ["LLM agent"]. Expectation: '"LLM agent" in:name,description'
        present and the split form '"LLM" "agent"' absent. Regression:
        phrase splitting broadening or breaking the search.
        """
        result = m.build_keyword_qualifier(["LLM agent"])
        assert '"LLM agent" in:name,description' in result
        assert '"LLM" "agent"' not in result

    def test_single_keyword_appends_in_scope(self):
        """Pins the in: scope appended for an explicit search_in.

        Scenario: ["LLM"] with search_in="name,description". Expectation:
        "in:name,description" in the result. Regression: the scope
        qualifier dropped for single keywords.
        """
        assert "in:name,description" in m.build_keyword_qualifier(["LLM"], search_in="name,description")

    def test_single_keyword_default_scope_is_name_and_description(self):
        """Pins the default scope when search_in is omitted.

        Scenario: ["MCP"] with no search_in. Expectation:
        "in:name,description" in the result. Regression: the default
        scope changing and altering which fields are searched.
        """
        assert "in:name,description" in m.build_keyword_qualifier(["MCP"])

    def test_two_keywords_joined_with_and_by_default(self):
        """Pins default AND joining of two keywords.

        Scenario: ["LLM", "agent"], no keyword_op. Expectation:
        '"LLM" in:name,description AND "agent" in:name,description'.
        Regression: the default operator changing or per-term scopes
        being lost in the join.
        """
        result = m.build_keyword_qualifier(["LLM", "agent"])
        assert '"LLM" in:name,description AND "agent" in:name,description' in result

    def test_three_keywords_joined_with_and(self):
        """Pins AND joining across three keywords.

        Scenario: ["LLM", "agent", "python"]. Expectation: the three
        quoted terms chained with " AND ", each carrying its own in:
        scope. Regression: chain truncation or missing per-term scopes.
        """
        result = m.build_keyword_qualifier(["LLM", "agent", "python"])
        assert '"LLM" in:name,description AND "agent" in:name,description AND "python" in:name,description' in result

    def test_two_keywords_joined_with_or(self):
        """Pins OR joining of two keywords.

        Scenario: ["LLM", "GPT"] with keyword_op="OR". Expectation:
        '"LLM" in:name,description OR "GPT" in:name,description'.
        Regression: the OR connector lost or per-term scopes dropped.
        """
        result = m.build_keyword_qualifier(["LLM", "GPT"], keyword_op="OR")
        assert '"LLM" in:name,description OR "GPT" in:name,description' in result

    def test_three_keywords_joined_with_or(self):
        """Pins OR joining across three keywords.

        Scenario: ["LLM", "GPT", "Claude"] with keyword_op="OR".
        Expectation: the three quoted terms chained with " OR ".
        Regression: chain truncation in OR mode.
        """
        result = m.build_keyword_qualifier(["LLM", "GPT", "Claude"], keyword_op="OR")
        assert '"LLM" in:name,description OR "GPT" in:name,description OR "Claude" in:name,description' in result

    def test_or_connector_does_not_produce_and(self):
        """Pins OR mode emitting no AND connector.

        Scenario: ["LLM", "GPT"] with keyword_op="OR". Expectation:
        " AND " absent from the result. Regression: the connector leaking
        the other operator and changing match semantics.
        """
        result = m.build_keyword_qualifier(["LLM", "GPT"], keyword_op="OR")
        assert " AND " not in result

    def test_keyword_op_lowercase_and_accepted(self):
        """Pins lowercase "and" accepted as the AND operator.

        Scenario: keyword_op="and". Expectation: terms joined with " AND ".
        Regression: operator matching becoming case-sensitive and
        rejecting lowercase input.
        """
        result = m.build_keyword_qualifier(["LLM", "agent"], keyword_op="and")
        assert '"LLM" in:name,description AND "agent" in:name,description' in result

    def test_keyword_op_lowercase_or_accepted(self):
        """Pins lowercase "or" accepted as the OR operator.

        Scenario: keyword_op="or". Expectation: terms joined with " OR ".
        Regression: case-sensitive operator matching rejecting valid
        input.
        """
        result = m.build_keyword_qualifier(["LLM", "GPT"], keyword_op="or")
        assert '"LLM" in:name,description OR "GPT" in:name,description' in result

    def test_keyword_op_mixed_case_accepted(self):
        """Pins mixed-case "And" accepted.

        Scenario: keyword_op="And". Expectation: " AND " join. Regression:
        case normalization removed, rejecting valid user input.
        """
        result = m.build_keyword_qualifier(["LLM", "agent"], keyword_op="And")
        assert '"LLM" in:name,description AND "agent" in:name,description' in result

    def test_keyword_op_with_whitespace_accepted(self):
        """Pins a whitespace-padded operator accepted.

        Scenario: keyword_op="  AND  ". Expectation: " AND " join.
        Regression: untrimmed input failing validation with a spurious
        keyword_op error.
        """
        result = m.build_keyword_qualifier(["LLM", "agent"], keyword_op="  AND  ")
        assert '"LLM" in:name,description AND "agent" in:name,description' in result

    def test_invalid_keyword_op_raises_value_error(self):
        """Pins ValueError for an unrecognized keyword_op.

        Scenario: keyword_op="XOR". Expectation: ValueError matching
        "keyword_op". Regression: invalid operators reaching GitHub and
        producing confusing API errors.
        """
        with pytest.raises(ValueError, match="keyword_op"):
            m.build_keyword_qualifier(["LLM"], keyword_op="XOR")

    def test_invalid_keyword_op_error_mentions_valid_options(self):
        """Pins the keyword_op error listing AND/OR options.

        Scenario: keyword_op="NAND" raises. Expectation: message mentions
        "AND" and "OR". Regression: the valid-option hint disappearing
        from the error.
        """
        with pytest.raises(ValueError) as exc_info:
            m.build_keyword_qualifier(["LLM"], keyword_op="NAND")
        msg = str(exc_info.value)
        assert "AND" in msg and "OR" in msg

    def test_single_not_term_excluded(self):
        """Pins a single keyword_not term serialized as NOT.

        Scenario: keyword_not=["benchmark"]. Expectation: 'NOT "benchmark"'
        in the result. Regression: exclusion terms silently ignored.
        """
        assert 'NOT "benchmark"' in m.build_keyword_qualifier(["LLM"], keyword_not=["benchmark"])

    def test_multiple_not_terms_all_excluded(self):
        """Pins every keyword_not term producing its own NOT clause.

        Scenario: keyword_not=["benchmark", "survey"]. Expectation: both
        'NOT "benchmark"' and 'NOT "survey"' present. Regression: only
        the first exclusion surviving serialization.
        """
        result = m.build_keyword_qualifier(["LLM"], keyword_not=["benchmark", "survey"])
        assert 'NOT "benchmark"' in result
        assert 'NOT "survey"' in result

    def test_not_terms_appear_after_positive_terms(self):
        """Pins NOT clauses ordered after the positive terms.

        Scenario: keyword ["LLM"], keyword_not ["benchmark"]. Expectation:
        index of '"LLM"' precedes index of 'NOT "benchmark"'. Regression:
        reordering breaking GitHub's query parsing.
        """
        result = m.build_keyword_qualifier(["LLM"], keyword_not=["benchmark"])
        assert result.index('"LLM"') < result.index('NOT "benchmark"')

    def test_not_term_multi_word_is_quoted_as_phrase(self):
        """Pins multi-word NOT terms quoted as phrases.

        Scenario: keyword_not=["large benchmark"]. Expectation:
        'NOT "large benchmark"' in the result. Regression: the exclusion
        phrase split into separate NOT terms.
        """
        assert 'NOT "large benchmark"' in m.build_keyword_qualifier(["LLM"], keyword_not=["large benchmark"])

    def test_empty_keyword_not_list_produces_no_not_clause(self):
        """Pins an empty keyword_not list emitting no NOT clause.

        Scenario: keyword_not=[]. Expectation: "NOT" absent from the
        result. Regression: a stray NOT appearing and rejecting everything.
        """
        assert "NOT" not in m.build_keyword_qualifier(["LLM"], keyword_not=[])

    def test_and_plus_not(self):
        """Pins AND joining combined with a NOT exclusion.

        Scenario: ["LLM", "agent"], keyword_op="AND",
        keyword_not=["benchmark"]. Expectation: the AND chain and
        'NOT "benchmark"' both present. Regression: NOT clauses lost or
        misplaced when combined with AND.
        """
        result = m.build_keyword_qualifier(["LLM", "agent"], keyword_op="AND", keyword_not=["benchmark"])
        assert '"LLM" in:name,description AND "agent" in:name,description' in result
        assert 'NOT "benchmark"' in result

    def test_or_plus_not(self):
        """Pins OR joining combined with a NOT exclusion.

        Scenario: ["LLM", "GPT"], keyword_op="OR",
        keyword_not=["survey"]. Expectation: the OR chain and
        'NOT "survey"' both present. Regression: NOT clauses lost or
        misplaced when combined with OR.
        """
        result = m.build_keyword_qualifier(["LLM", "GPT"], keyword_op="OR", keyword_not=["survey"])
        assert '"LLM" in:name,description OR "GPT" in:name,description' in result
        assert 'NOT "survey"' in result

    def test_empty_keywords_returns_empty_string(self):
        """Pins an empty keyword list serializing to "".

        Scenario: build_keyword_qualifier([]). Expectation: exactly "".
        Regression: an empty qualifier producing a stray operator or
        crashing the caller.
        """
        assert m.build_keyword_qualifier([]) == ""

    def test_empty_keywords_with_not_terms_returns_empty_string(self):
        """Pins NOT-only input with no positive terms yielding "".

        Scenario: keywords=[] with keyword_not=["benchmark"]. Expectation:
        exactly "". Regression: a NOT-only fragment being emitted, which
        GitHub would reject or misinterpret.
        """
        assert m.build_keyword_qualifier([], keyword_not=["benchmark"]) == ""

    def test_keyword_with_leading_trailing_spaces_stripped(self):
        """Pins keyword whitespace stripped before quoting.

        Scenario: ["  LLM  "]. Expectation: '"LLM"' present and the
        padded form '"  LLM  "' absent. Regression: padded terms quoted
        with spaces and failing to match.
        """
        result = m.build_keyword_qualifier(["  LLM  "])
        assert '"LLM"' in result
        assert '"  LLM  "' not in result

    def test_in_scope_appears_per_term(self):
        """Pins one in: scope per leaf term (GitHub binds in: per term).

        Scenario: three OR-joined keywords. Expectation:
        "in:name,description" count == 3. Regression: a single shared
        scope binding to only the last term.
        """
        # Each term carries its own in: scope (GitHub binds in: to the
        # immediately-preceding term).
        result = m.build_keyword_qualifier(["LLM", "GPT", "Claude"], keyword_op="OR", search_in="name,description")
        assert result.count("in:name,description") == 3

    def test_invalid_search_in_raises_value_error(self):
        """Pins ValueError for an unknown search_in token.

        Scenario: search_in="topics" on a single keyword. Expectation:
        ValueError matching "Invalid search_in". Regression: invalid
        scopes reaching the GitHub API as HTTP 400s.
        """
        with pytest.raises(ValueError, match="Invalid search_in"):
            m.build_keyword_qualifier(["LLM"], search_in="topics")

    def test_degenerate_search_in_raises_value_error(self):
        """R5-4: a scope with no actual fields must be rejected, not
        emitted as ' in:' (which GitHub answers with HTTP 400).

        Scenario: search_in of ",", "", or " , ". Expectation: each raises
        ValueError matching "Invalid search_in". Regression: degenerate
        scopes serialized into queries GitHub rejects with 400.
        """
        with pytest.raises(ValueError, match="Invalid search_in"):
            m.build_keyword_qualifier(["LLM"], search_in=",")
        with pytest.raises(ValueError, match="Invalid search_in"):
            m.build_keyword_qualifier(["LLM"], search_in="")
        with pytest.raises(ValueError, match="Invalid search_in"):
            m.build_keyword_qualifier(["LLM"], search_in=" , ")

    def test_code_like_keyword_with_parens_stays_quoted(self):
        """R5-5: 'c(++)' is not a boolean expression — it must stay a
        quoted phrase instead of being emitted as raw GitHub syntax.

        Scenario: keyword ["c(++)"]. Expectation: result exactly
        '"c(++)" in:name,description'. Regression: paren-containing
        keywords misparsed as operators or groups.
        """
        result = m.build_keyword_qualifier(["c(++)"])
        assert result == '"c(++)" in:name,description'

    def test_unbalanced_paren_keyword_stays_quoted(self):
        """Pins an unbalanced-paren keyword kept as a quoted phrase.

        Scenario: keyword ["(foo"]. Expectation: result exactly
        '"(foo" in:name,description'. Regression: unbalanced parens
        triggering group-parsing errors instead of literal quoting.
        """
        result = m.build_keyword_qualifier(["(foo"])
        assert result == '"(foo" in:name,description'

    def test_wildcard_expanded_term_not_quoted_as_phrase(self):
        """B1 regression: a wildcard-expanded term like '(analyse OR
        analyze)' must NOT be wrapped in an extra pair of double-quotes,
        otherwise GitHub matches the literal phrase instead of the
        boolean OR.

        Scenario: keywords ["(analyse OR analyze)", "LLM"]. Expectation:
        the expansion appears unquoted with its own in: scope while "LLM"
        stays quoted. Regression: expanded groups losing their OR
        semantics.
        """
        result = m.build_keyword_qualifier(["(analyse OR analyze)", "LLM"])
        assert '"(analyse OR analyze)"' not in result
        assert "(analyse OR analyze) in:name,description" in result
        assert '"LLM" in:name,description' in result


# ──────────────────────────────────────────────
# search_trending_repos — multi-keyword integration
# ──────────────────────────────────────────────

class TestSearchTrendingReposMultiKeyword:
    """Integration of multi-keyword search through search_trending_repos.

    Pins that keywords=[...]/keyword_op/keyword_not/search_in reach the
    outgoing query strings, that search-mode categories are selected, that
    the time filter survives, and that keyword+keywords conflicts and
    empty-list fallbacks behave as documented.
    """

    def _repo(self, repo_id: int, name: str) -> dict:
        """Build a GitHub-Search-shaped repo dict for mock responses.

        Args:
            repo_id: Numeric id used in result assertions.
            name: full_name slug for the repo.

        Returns:
            Dict with 100 stars, Python language, and a github html_url.
        """
        return {
            "id": repo_id,
            "full_name": name,
            "stargazers_count": 100,
            "forks_count": 10,
            "language": "Python",
            "description": "",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-06-01T00:00:00Z",
            "html_url": f"https://github.com/{name}",
        }

    @patch("github_repo_of_the_day.requests.get")
    def test_two_keywords_and_both_appear_in_query(self, mock_get):
        """Pins an AND keyword pair reaching every outgoing query.

        Scenario: keywords=["LLM", "agent"], keyword_op="AND". Expectation:
        each call's q contains the full AND-joined, per-term-scoped form.
        Regression: multi-keyword qualifiers lost in the integration path.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keywords=["LLM", "agent"], keyword_op="AND")
        for c in mock_get.call_args_list:
            assert '"LLM" in:name,description AND "agent" in:name,description' in c.kwargs["params"]["q"]

    @patch("github_repo_of_the_day.requests.get")
    def test_two_keywords_or_both_appear_in_query(self, mock_get):
        """Pins an OR keyword pair reaching every outgoing query.

        Scenario: keywords=["LLM", "GPT"], keyword_op="OR". Expectation:
        each call's q contains the OR-joined, per-term-scoped form.
        Regression: the OR operator lost between the API and the builder.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keywords=["LLM", "GPT"], keyword_op="OR")
        for c in mock_get.call_args_list:
            assert '"LLM" in:name,description OR "GPT" in:name,description' in c.kwargs["params"]["q"]

    @patch("github_repo_of_the_day.requests.get")
    def test_keyword_not_produces_not_clause_in_query(self, mock_get):
        """Pins keyword_not reaching the outgoing queries.

        Scenario: keywords=["LLM"], keyword_not=["benchmark"]. Expectation:
        'NOT "benchmark"' in every call's q. Regression: exclusions dropped
        between the public API and the query builder.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keywords=["LLM"], keyword_not=["benchmark"])
        for c in mock_get.call_args_list:
            assert 'NOT "benchmark"' in c.kwargs["params"]["q"]

    @patch("github_repo_of_the_day.requests.get")
    def test_multi_keyword_triggers_search_mode_categories(self, mock_get):
        """Pins multi-keyword input selecting search-mode categories.

        Scenario: keywords=["LLM", "agent"] with one mocked result.
        Expectation: keys {"New & Relevant", "Active & Relevant"}.
        Regression: keyword lists falling back to browse categories.
        """
        mock_get.return_value = _mock_response([self._repo(1, "owner/alpha")])
        result = m.search_trending_repos(keywords=["LLM", "agent"])
        assert set(result.keys()) == {"New & Relevant", "Active & Relevant"}

    @patch("github_repo_of_the_day.requests.get")
    def test_multi_keyword_preserves_time_filter(self, mock_get):
        """Pins the time filter surviving multi-keyword searches.

        Scenario: keywords=["LLM", "agent"], since_days=7. Expectation:
        every call's q contains "created:>=" or "pushed:>=". Regression:
        the recency window dropped on the multi-keyword path.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keywords=["LLM", "agent"], since_days=7)
        for c in mock_get.call_args_list:
            q = c.kwargs["params"]["q"]
            assert "created:>=" in q or "pushed:>=" in q

    @patch("github_repo_of_the_day.requests.get")
    def test_multi_keyword_in_scope_appears_per_term(self, mock_get):
        """Pins per-term in: scopes across a three-term OR query.

        Scenario: keywords=["LLM", "GPT", "Claude"], keyword_op="OR",
        search_in="name,description". Expectation: each call's q contains
        "in:name,description" exactly 3 times. Regression: the scope
        binding to only one term in the joined query.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keywords=["LLM", "GPT", "Claude"], keyword_op="OR", search_in="name,description")
        for c in mock_get.call_args_list:
            assert c.kwargs["params"]["q"].count("in:name,description") == 3

    @patch("github_repo_of_the_day.requests.get")
    def test_keywords_and_keyword_both_raise_value_error(self, mock_get):
        """Pins keyword+keywords conflict raising ValueError.

        Scenario: both keyword="LLM" and keywords=["LLM", "agent"] given.
        Expectation: ValueError matching "keyword.*keywords". Regression:
        the two modes silently merging into one ambiguous query.
        """
        mock_get.return_value = _mock_response([])
        with pytest.raises(ValueError, match="keyword.*keywords"):
            m.search_trending_repos(keyword="LLM", keywords=["LLM", "agent"])

    @patch("github_repo_of_the_day.requests.get")
    def test_empty_keywords_list_falls_back_to_browse_mode(self, mock_get):
        """Pins an empty keywords list falling back to browse mode.

        Scenario: keywords=[] with one mocked result. Expectation: browse
        category keys {"New Today", "Active Giants"}. Regression: an empty
        list producing search-mode categories with no keyword qualifier.
        """
        mock_get.return_value = _mock_response([self._repo(1, "owner/alpha")])
        result = m.search_trending_repos(keywords=[])
        assert set(result.keys()) == {"New Today", "Active Giants"}

    @patch("github_repo_of_the_day.requests.get")
    def test_single_item_keywords_list_equivalent_to_keyword(self, mock_get):
        """Pins a one-item keywords list matching single-keyword form.

        Scenario: keywords=["LLM"]. Expectation: every call's q contains
        '"LLM"' and "in:name,description". Regression: the single-item
        path diverging from the documented keyword behavior.
        """
        mock_get.return_value = _mock_response([])
        m.search_trending_repos(keywords=["LLM"])
        for c in mock_get.call_args_list:
            q = c.kwargs["params"]["q"]
            assert '"LLM"' in q and "in:name,description" in q


# ──────────────────────────────────────────────
# parse_boolean_query  (Priority C — full Boolean parser)
#
# Contract:
#   @dataclass
#   class Term:
#       value:   str
#       negated: bool = False
#
#   @dataclass
#   class BoolNode:
#       op:       str          # "AND" | "OR"
#       children: list         # list[Term | BoolNode]
#
#   parse_boolean_query(expr: str) -> BoolNode | Term
#
# Rules enforced by this test class:
#   - Single bare term            → Term(value, negated=False)
#   - "NOT term"                  → Term(value, negated=True)
#   - "A AND B"                   → BoolNode("AND", [Term(A), Term(B)])
#   - "A OR B"                    → BoolNode("OR",  [Term(A), Term(B)])
#   - "(A OR B) AND C"            → BoolNode("AND", [BoolNode("OR", [...]), Term(C)])
#   - "A AND NOT B"               → BoolNode("AND", [Term(A), Term(B, negated=True)])
#   - operators are case-insensitive and whitespace-normalised
#   - empty string                → ValueError
#   - unbalanced parentheses      → ValueError
#   - two consecutive terms       → ValueError (missing operator)
#   - dangling operator           → ValueError (op with no RHS)
# ──────────────────────────────────────────────

class TestParseBooleanQuery:
    """Unit tests for parse_boolean_query(): the boolean query parser.

    Pins the Term/BoolNode AST contract — single terms, NOT negation,
    AND/OR nodes, nested groups with De Morgan distribution for
    NOT(group), operator case-insensitivity — plus ValueError handling
    for empty, unbalanced, dangling, and operator-less expressions.
    """

    # ── single term ──

    def test_single_term_returns_term_node(self):
        """Pins a bare term parsing to a Term node.

        Scenario: parse "LLM". Expectation: isinstance Term. Regression:
        the parser wrapping single terms in a BoolNode and breaking
        downstream serialization.
        """
        result = m.parse_boolean_query("LLM")
        assert isinstance(result, m.Term)

    def test_single_term_value_is_preserved(self):
        """Pins the term value surviving parsing.

        Scenario: parse "LLM". Expectation: result.value == "LLM".
        Regression: value mangling (case, whitespace) between input and
        AST.
        """
        result = m.parse_boolean_query("LLM")
        assert result.value == "LLM"

    def test_single_term_is_not_negated(self):
        """Pins a bare term defaulting to negated=False.

        Scenario: parse "LLM". Expectation: result.negated is False.
        Regression: terms defaulting to negated and inverting matches.
        """
        result = m.parse_boolean_query("LLM")
        assert result.negated is False

    def test_single_term_with_surrounding_whitespace(self):
        """Pins whitespace-trimmed term parsing.

        Scenario: parse "  LLM  ". Expectation: a Term with value "LLM".
        Regression: padded input producing a Term with embedded spaces
        that never matches.
        """
        result = m.parse_boolean_query("  LLM  ")
        assert isinstance(result, m.Term)
        assert result.value == "LLM"

    def test_single_quoted_phrase_returns_term(self):
        """A quoted multi-word phrase is a single Term, not two.

        Scenario: parse '"LLM agent"'. Expectation: one Term whose value
        is "LLM agent". Regression: quoted phrases split into separate
        terms, changing query semantics.
        """
        result = m.parse_boolean_query('"LLM agent"')
        assert isinstance(result, m.Term)
        assert result.value == "LLM agent"

    # ── NOT (negation) ──

    def test_not_term_returns_negated_term(self):
        """Pins "NOT term" parsing to a negated Term.

        Scenario: parse "NOT benchmark". Expectation: Term with negated
        True. Regression: the NOT keyword dropped, inverting intent.
        """
        result = m.parse_boolean_query("NOT benchmark")
        assert isinstance(result, m.Term)
        assert result.negated is True

    def test_not_term_value_is_correct(self):
        """Pins the operand value of a NOT term.

        Scenario: parse "NOT benchmark". Expectation: value ==
        "benchmark" (operator excluded). Regression: "NOT" leaking into
        the stored value.
        """
        result = m.parse_boolean_query("NOT benchmark")
        assert result.value == "benchmark"

    def test_not_is_case_insensitive(self):
        """Pins lowercase "not" recognized as negation.

        Scenario: parse "not benchmark". Expectation: negated Term.
        Regression: NOT matching becoming case-sensitive.
        """
        result = m.parse_boolean_query("not benchmark")
        assert isinstance(result, m.Term)
        assert result.negated is True

    def test_not_quoted_phrase(self):
        """Pins NOT applied to a quoted phrase.

        Scenario: parse 'NOT "large benchmark"'. Expectation: negated Term
        with value "large benchmark". Regression: quoted exclusion phrases
        losing their phrase integrity.
        """
        result = m.parse_boolean_query('NOT "large benchmark"')
        assert isinstance(result, m.Term)
        assert result.value == "large benchmark"
        assert result.negated is True

    # ── AND ──

    def test_a_and_b_returns_bool_node(self):
        """Pins "A AND B" parsing to a BoolNode.

        Scenario: parse "LLM AND agent". Expectation: isinstance BoolNode.
        Regression: binary expressions collapsing to a single Term.
        """
        result = m.parse_boolean_query("LLM AND agent")
        assert isinstance(result, m.BoolNode)

    def test_a_and_b_op_is_and(self):
        """Pins the AND node's op field.

        Scenario: parse "LLM AND agent". Expectation: result.op == "AND".
        Regression: operator normalization failing and storing "and".
        """
        result = m.parse_boolean_query("LLM AND agent")
        assert result.op == "AND"

    def test_a_and_b_has_two_children(self):
        """Pins two children for a binary AND expression.

        Scenario: parse "LLM AND agent". Expectation: len(children) == 2.
        Regression: operands lost or duplicated during parsing.
        """
        result = m.parse_boolean_query("LLM AND agent")
        assert len(result.children) == 2

    def test_a_and_b_children_are_terms(self):
        """Pins AND children parsed as plain Terms.

        Scenario: parse "LLM AND agent". Expectation: every child is a
        Term. Regression: leaf terms wrapped in spurious BoolNodes.
        """
        result = m.parse_boolean_query("LLM AND agent")
        assert all(isinstance(c, m.Term) for c in result.children)

    def test_a_and_b_child_values(self):
        """Pins child operand values and order for AND.

        Scenario: parse "LLM AND agent". Expectation: values
        ["LLM", "agent"] in order. Regression: operand order swapped or
        values mangled.
        """
        result = m.parse_boolean_query("LLM AND agent")
        values = [c.value for c in result.children]
        assert values == ["LLM", "agent"]

    def test_three_terms_and_has_three_children(self):
        """Pins a three-term AND chain parsing to three children.

        Scenario: parse "LLM AND agent AND python". Expectation: BoolNode
        op "AND" with 3 children. Regression: chain flattening or
        truncation with more than two operands.
        """
        result = m.parse_boolean_query("LLM AND agent AND python")
        assert isinstance(result, m.BoolNode)
        assert result.op == "AND"
        assert len(result.children) == 3

    # ── OR ──

    def test_a_or_b_op_is_or(self):
        """Pins "A OR B" parsing to an OR BoolNode.

        Scenario: parse "LLM OR GPT". Expectation: BoolNode with op "OR".
        Regression: OR misparsed as AND or as a bare term.
        """
        result = m.parse_boolean_query("LLM OR GPT")
        assert isinstance(result, m.BoolNode)
        assert result.op == "OR"

    def test_a_or_b_child_values(self):
        """Pins OR child operand values.

        Scenario: parse "LLM OR GPT". Expectation: values ["LLM", "GPT"].
        Regression: operands lost or reordered in OR expressions.
        """
        result = m.parse_boolean_query("LLM OR GPT")
        assert [c.value for c in result.children] == ["LLM", "GPT"]

    # ── operator case-insensitivity ──

    def test_and_lowercase_accepted(self):
        """Pins lowercase "and" accepted as the AND operator.

        Scenario: parse "LLM and agent". Expectation: BoolNode op "AND".
        Regression: case-sensitive operator matching rejecting valid
        queries.
        """
        result = m.parse_boolean_query("LLM and agent")
        assert isinstance(result, m.BoolNode)
        assert result.op == "AND"

    def test_or_lowercase_accepted(self):
        """Pins lowercase "or" accepted as the OR operator.

        Scenario: parse "LLM or GPT". Expectation: BoolNode op "OR".
        Regression: case-sensitive operator matching rejecting valid
        queries.
        """
        result = m.parse_boolean_query("LLM or GPT")
        assert isinstance(result, m.BoolNode)
        assert result.op == "OR"

    # ── nested groups (parentheses) ──

    def test_grouped_or_and_term_returns_bool_node(self):
        """Pins "(A OR B) AND C" parsing to an AND node.

        Scenario: parse "(LLM OR GPT) AND agent". Expectation: BoolNode
        with op "AND". Regression: group parentheses ignored and
        precedence lost.
        """
        result = m.parse_boolean_query("(LLM OR GPT) AND agent")
        assert isinstance(result, m.BoolNode)
        assert result.op == "AND"

    def test_grouped_or_is_first_child(self):
        """Pins the grouped OR as the first child of the outer AND.

        Scenario: parse "(LLM OR GPT) AND agent". Expectation: first
        child is a BoolNode with op "OR". Regression: the group flattened
        or reordered relative to the trailing term.
        """
        result = m.parse_boolean_query("(LLM OR GPT) AND agent")
        first = result.children[0]
        assert isinstance(first, m.BoolNode)
        assert first.op == "OR"

    def test_grouped_or_children_correct(self):
        """Pins the inner group's operand values.

        Scenario: parse "(LLM OR GPT) AND agent". Expectation: inner OR
        children values ["LLM", "GPT"]. Regression: group contents lost
        during nesting.
        """
        result = m.parse_boolean_query("(LLM OR GPT) AND agent")
        inner = result.children[0]
        assert [c.value for c in inner.children] == ["LLM", "GPT"]

    def test_second_child_of_outer_and_is_term(self):
        """Pins the term after a group stays a plain Term.

        Scenario: parse "(LLM OR GPT) AND agent". Expectation: second
        child is Term "agent". Regression: the post-group operand absorbed
        into the group or dropped.
        """
        result = m.parse_boolean_query("(LLM OR GPT) AND agent")
        assert isinstance(result.children[1], m.Term)
        assert result.children[1].value == "agent"

    def test_full_expression_three_clauses(self):
        """(LLM OR GPT) AND agent AND NOT benchmark

        Scenario: parse the full three-clause expression. Expectation:
        AND node with an OR group first, then Term "agent" (not negated),
        then negated Term "benchmark". Regression: mixed group/NOT/term
        expressions mis-parsed or mis-ordered.
        """
        result = m.parse_boolean_query("(LLM OR GPT) AND agent AND NOT benchmark")
        assert isinstance(result, m.BoolNode)
        assert result.op == "AND"
        assert len(result.children) == 3
        # first child: inner OR group
        assert isinstance(result.children[0], m.BoolNode)
        assert result.children[0].op == "OR"
        # second child: plain term
        assert isinstance(result.children[1], m.Term)
        assert result.children[1].value == "agent"
        assert result.children[1].negated is False
        # third child: negated term
        assert isinstance(result.children[2], m.Term)
        assert result.children[2].value == "benchmark"
        assert result.children[2].negated is True

    def test_not_inside_group(self):
        """(LLM AND NOT survey) OR GPT

        Scenario: parse a NOT nested inside an OR group. Expectation:
        outer op "OR"; inner AND node whose second child is negated
        Term "survey". Regression: NOT inside groups losing its negation.
        """
        result = m.parse_boolean_query("(LLM AND NOT survey) OR GPT")
        assert result.op == "OR"
        inner = result.children[0]
        assert inner.op == "AND"
        assert inner.children[1].negated is True
        assert inner.children[1].value == "survey"

    # ── NOT with parenthesised groups (R6-3) ──

    def test_not_group_or_distributes(self):
        """'NOT (a OR b)' must keep its negation: De Morgan → (NOT a)
        AND (NOT b).

        Scenario: parse "NOT (LLM OR GPT)". Expectation: AND BoolNode
        with both children negated. Regression: NOT(group) dropped or
        left undistributed, inverting the filter.
        """
        ast = m.parse_boolean_query("NOT (LLM OR GPT)")
        assert isinstance(ast, m.BoolNode)
        assert ast.op == "AND"
        assert [c.value for c in ast.children] == ["LLM", "GPT"]
        assert all(c.negated for c in ast.children)

    def test_not_group_and_distributes(self):
        """Pins De Morgan distribution for NOT of an AND group.

        Scenario: parse "NOT (LLM AND GPT)". Expectation: OR BoolNode
        with all children negated. Regression: NOT(AND) mis-distributed
        as AND or losing negations.
        """
        ast = m.parse_boolean_query("NOT (LLM AND GPT)")
        assert isinstance(ast, m.BoolNode)
        assert ast.op == "OR"
        assert all(c.negated for c in ast.children)

    def test_not_single_term_group(self):
        """Pins NOT around a single-term group collapsing to a Term.

        Scenario: parse "NOT (agent)". Expectation: negated Term "agent".
        Regression: redundant parentheses producing a BoolNode wrapper
        instead of a plain negated term.
        """
        ast = m.parse_boolean_query("NOT (agent)")
        assert isinstance(ast, m.Term)
        assert ast.value == "agent"
        assert ast.negated is True

    def test_not_nested_group(self):
        """NOT (a OR (b AND c)) → (NOT a) AND ((NOT b) OR (NOT c)).

        Scenario: parse the nested expression. Expectation: outer AND
        with negated Term "a" first and an OR node (children negated)
        second. Regression: recursive De Morgan distribution failing on
        nested groups.
        """
        ast = m.parse_boolean_query("NOT (a OR (b AND c))")
        assert isinstance(ast, m.BoolNode)
        assert ast.op == "AND"
        assert isinstance(ast.children[0], m.Term)
        assert ast.children[0].negated is True
        inner = ast.children[1]
        assert isinstance(inner, m.BoolNode)
        assert inner.op == "OR"
        assert all(c.negated for c in inner.children)

    def test_not_group_client_side_semantics(self):
        """The client-side evaluator must honour NOT (group) exactly.

        Scenario: evaluate the "NOT (LLM OR GPT)" AST against "llm agent"
        (False), "gpt tools" (False), "vision stuff" (True). Expectation:
        matches De Morgan semantics. Regression: the evaluator disagreeing
        with the parser on negated groups.
        """
        ast = m.parse_boolean_query("NOT (LLM OR GPT)")
        assert evaluate_bool_node(ast, "llm agent") is False
        assert evaluate_bool_node(ast, "gpt tools") is False
        assert evaluate_bool_node(ast, "vision stuff") is True

    def test_not_group_qualifier_keeps_not(self):
        """The GitHub qualifier surface must carry the NOT through.

        Scenario: serialize "NOT (LLM OR GPT)" via build_keyword_qualifier
        with search_in="name". Expectation: "NOT", '"LLM"', and '"GPT"'
        all present. Regression: negation lost when an AST is serialized
        back to a query string.
        """
        ast = m.parse_boolean_query("NOT (LLM OR GPT)")
        qualifier = m.build_keyword_qualifier(ast, search_in="name")
        assert "NOT" in qualifier
        assert '"LLM"' in qualifier and '"GPT"' in qualifier

    # ── error handling ──

    def test_empty_string_raises_value_error(self):
        """Pins ValueError on an empty query string.

        Scenario: parse "". Expectation: ValueError matching "empty".
        Regression: empty input producing an empty AST that silently
        matches everything.
        """
        with pytest.raises(ValueError, match="empty"):
            m.parse_boolean_query("")

    def test_whitespace_only_raises_value_error(self):
        """Pins ValueError on a whitespace-only query.

        Scenario: parse "   ". Expectation: ValueError matching "empty".
        Regression: blank input treated as a valid (empty) term.
        """
        with pytest.raises(ValueError, match="empty"):
            m.parse_boolean_query("   ")

    def test_unclosed_paren_raises_value_error(self):
        """Pins ValueError on an unclosed parenthesis.

        Scenario: parse "(LLM OR GPT AND agent". Expectation: ValueError
        matching "parenthes*". Regression: unbalanced groups silently
        accepted and mis-evaluated.
        """
        with pytest.raises(ValueError, match="[Pp]arenthes"):
            m.parse_boolean_query("(LLM OR GPT AND agent")

    def test_unopened_paren_raises_value_error(self):
        """Pins ValueError on a stray closing parenthesis.

        Scenario: parse "LLM OR GPT) AND agent". Expectation: ValueError
        matching "parenthes*". Regression: an unmatched ")" accepted as
        part of a term value.
        """
        with pytest.raises(ValueError, match="[Pp]arenthes"):
            m.parse_boolean_query("LLM OR GPT) AND agent")

    def test_dangling_operator_at_end_raises_value_error(self):
        """'LLM AND' has no RHS — must raise.

        Scenario: parse "LLM AND". Expectation: ValueError. Regression:
        dangling operators producing a malformed one-child node.
        """
        with pytest.raises(ValueError):
            m.parse_boolean_query("LLM AND")

    def test_dangling_not_at_end_raises_value_error(self):
        """'LLM AND NOT' has no operand for NOT — must raise.

        Scenario: parse "LLM AND NOT". Expectation: ValueError. Regression:
        a dangling NOT parsed as a term or silently ignored.
        """
        with pytest.raises(ValueError):
            m.parse_boolean_query("LLM AND NOT")

    def test_consecutive_terms_without_operator_raises_value_error(self):
        """'LLM agent' is ambiguous — missing operator must raise.

        Scenario: parse "LLM agent". Expectation: ValueError matching
        "operator". Regression: adjacent terms silently joined by a
        guessed operator.
        """
        with pytest.raises(ValueError, match="[Oo]perator"):
            m.parse_boolean_query("LLM agent")


# ──────────────────────────────────────────────
# build_keyword_qualifier — AST overload
#
# build_keyword_qualifier() must accept a BoolNode or Term as its first
# argument in addition to list[str], and serialise the AST to a GitHub
# Search query fragment.
#
# Serialisation rules:
#   Term(value, negated=False) → '"value"'
#   Term(value, negated=True)  → 'NOT "value" in:<search_in>'
#   BoolNode("AND", [A, B])    → '<A> AND <B>'  (each leaf carries its own in:)
#   BoolNode("OR",  [A, B])    → '<A> OR <B>'   (each leaf carries its own in:)
#   Nested BoolNode            → '(<inner-leaves with in:>) AND …'
#   in: qualifier appears once per leaf term (GitHub binds in: to the
#   immediately-preceding term)
# ──────────────────────────────────────────────

class TestBuildKeywordQualifierFromAST:
    """build_keyword_qualifier() accepting BoolNode / Term input.

    Pins AST serialization to GitHub query fragments: quoted terms with
    per-leaf in: scopes, NOT clauses for negated terms, AND/OR joining,
    parenthesised nested groups, and the parse→build round-trip.
    """

    def test_term_node_produces_quoted_value(self):
        """Pins a bare Term serializing to a quoted, scoped fragment.

        Scenario: build_keyword_qualifier(Term("LLM")). Expectation:
        '"LLM" in:name,description' in the result. Regression: AST terms
        losing quoting or scope on serialization.
        """
        node = m.Term("LLM")
        result = m.build_keyword_qualifier(node)
        assert '"LLM" in:name,description' in result

    def test_negated_term_node_produces_not_clause(self):
        """Pins a negated Term serializing to a NOT clause.

        Scenario: Term("benchmark", negated=True). Expectation:
        'NOT "benchmark" in:name,description' in the result. Regression:
        negation dropped when serializing AST nodes.
        """
        node = m.Term("benchmark", negated=True)
        result = m.build_keyword_qualifier(node)
        assert 'NOT "benchmark" in:name,description' in result

    def test_term_node_appends_in_scope(self):
        """Pins an explicit search_in applied to a Term node.

        Scenario: Term("LLM") with search_in="name,description".
        Expectation: "in:name,description" in the result. Regression:
        the scope argument ignored on the AST path.
        """
        node = m.Term("LLM")
        result = m.build_keyword_qualifier(node, search_in="name,description")
        assert "in:name,description" in result

    def test_bool_node_and_serialised_correctly(self):
        """Pins an AND BoolNode serialized with per-term scopes.

        Scenario: BoolNode("AND", [Term LLM, Term agent]). Expectation:
        '"LLM" in:name,description AND "agent" in:name,description'.
        Regression: connector or per-leaf scope lost in serialization.
        """
        node = m.BoolNode("AND", [m.Term("LLM"), m.Term("agent")])
        result = m.build_keyword_qualifier(node)
        assert '"LLM" in:name,description AND "agent" in:name,description' in result

    def test_bool_node_or_serialised_correctly(self):
        """Pins an OR BoolNode serialized with per-term scopes.

        Scenario: BoolNode("OR", [Term LLM, Term GPT]). Expectation:
        '"LLM" in:name,description OR "GPT" in:name,description'.
        Regression: connector or per-leaf scope lost in serialization.
        """
        node = m.BoolNode("OR", [m.Term("LLM"), m.Term("GPT")])
        result = m.build_keyword_qualifier(node)
        assert '"LLM" in:name,description OR "GPT" in:name,description' in result

    def test_nested_bool_node_inner_group_is_parenthesised(self):
        """Inner BoolNode must be wrapped in parens to preserve precedence.

        Scenario: AND node over an OR group and Term "agent". Expectation:
        the parenthesised OR fragment plus AND plus the scoped "agent"
        term. Regression: nested groups losing parentheses and changing
        match semantics.
        """
        inner = m.BoolNode("OR", [m.Term("LLM"), m.Term("GPT")])
        outer = m.BoolNode("AND", [inner, m.Term("agent")])
        result = m.build_keyword_qualifier(outer)
        assert '("LLM" in:name,description OR "GPT" in:name,description)' in result
        assert "AND" in result
        assert '"agent" in:name,description' in result

    def test_negated_term_inside_bool_node(self):
        """Pins a negated leaf inside an AND node keeping its NOT.

        Scenario: AND node with Term LLM and negated Term benchmark.
        Expectation: both the quoted term and 'NOT "benchmark"
        in:name,description' present. Regression: nested negation lost
        during serialization.
        """
        node = m.BoolNode("AND", [m.Term("LLM"), m.Term("benchmark", negated=True)])
        result = m.build_keyword_qualifier(node)
        assert '"LLM" in:name,description' in result
        assert 'NOT "benchmark" in:name,description' in result

    def test_in_scope_appears_per_leaf_for_nested_ast(self):
        """Each leaf term carries its own in: scope.

        Scenario: nested AND(OR(LLM, GPT), agent) serialized with
        search_in="name,description". Expectation: three scope occurrences
        for three leaves. Regression: scopes shared or missing on nested
        leaves.
        """
        inner = m.BoolNode("OR", [m.Term("LLM"), m.Term("GPT")])
        outer = m.BoolNode("AND", [inner, m.Term("agent")])
        result = m.build_keyword_qualifier(outer, search_in="name,description")
        # 3 leaves → 3 scopes
        assert result.count("in:name,description") == 3

    def test_full_expression_round_trip(self):
        """parse → build round-trip for '(LLM OR GPT) AND agent AND
        NOT benchmark'.

        Scenario: parse the expression, then serialize with
        search_in="name,description". Expectation: parenthesised OR group,
        AND "agent" term, NOT "benchmark" term, and 4 total scopes.
        Regression: round-trip drift between parser and serializer.
        """
        ast = m.parse_boolean_query("(LLM OR GPT) AND agent AND NOT benchmark")
        result = m.build_keyword_qualifier(ast, search_in="name,description")
        assert '("LLM" in:name,description OR "GPT" in:name,description)' in result
        assert 'AND "agent" in:name,description' in result
        assert 'NOT "benchmark" in:name,description' in result
        # 4 leaf terms (LLM, GPT, agent, benchmark) → 4 scopes
        assert result.count("in:name,description") == 4

    def test_invalid_search_in_raises_for_ast_input(self):
        """Pins invalid search_in rejected on the AST path too.

        Scenario: Term("LLM") with search_in="topics". Expectation:
        ValueError matching "Invalid search_in". Regression: validation
        skipped when the input is an AST node.
        """
        node = m.Term("LLM")
        with pytest.raises(ValueError, match="Invalid search_in"):
            m.build_keyword_qualifier(node, search_in="topics")


# ──────────────────────────────────────────────
# Client-side boolean matching (non-GitHub forges)
# ──────────────────────────────────────────────

from daily_github_pulse.core.boolean import (  # noqa: E402
    evaluate_bool_node,
    matches_query_list,
    repo_matches_query,
)
from daily_github_pulse.core.query import SearchQuery  # noqa: E402


def _fake_repo(full_name: str, description: str | None):
    """Build a minimal ForgeRepo for client-side matching tests.

    Args:
        full_name: Repository slug matched against keywords.
        description: Repository description (or None) matched against
            keywords and exclusion terms.

    Returns:
        A ForgeRepo (forge "gitlab") carrying the given identity fields.
    """
    from daily_github_pulse.forges.base import ForgeRepo

    return ForgeRepo(
        forge="gitlab",
        id="1",
        full_name=full_name,
        stars=10,
        forks=1,
        language=None,
        description=description,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-06-01T00:00:00Z",
        url="https://example.test/x/y",
    )


class TestEvaluateBoolNode:
    """Client-side evaluation of parsed boolean ASTs against text.

    Pins substring semantics for positive/negated terms, AND/OR nodes,
    and nested groups — the matcher non-GitHub forges use when the API
    cannot express the query.
    """

    def test_positive_term_substring_match(self):
        """Pins a positive term matching by case-insensitive substring.

        Scenario: AST "LLM" against "a useful llm toolkit". Expectation:
        True. Regression: positive matching becoming exact-word only or
        case-sensitive.
        """
        node = m.parse_boolean_query("LLM")
        assert evaluate_bool_node(node, "a useful llm toolkit") is True

    def test_positive_term_no_match(self):
        """Pins a positive term not matching unrelated text.

        Scenario: AST "LLM" against "database tools". Expectation: False.
        Regression: the matcher returning True for unrelated text.
        """
        node = m.parse_boolean_query("LLM")
        assert evaluate_bool_node(node, "database tools") is False

    def test_negated_term(self):
        """Pins a NOT term excluding its operand substring.

        Scenario: AST "NOT benchmark" against "an agent framework"
        (True) and "an agent benchmark suite" (False). Expectation: the
        exclusion applies. Regression: negated terms matching positively.
        """
        node = m.parse_boolean_query("NOT benchmark")
        assert evaluate_bool_node(node, "an agent framework") is True
        assert evaluate_bool_node(node, "an agent benchmark suite") is False

    def test_and_node(self):
        """Pins AND requiring every operand substring.

        Scenario: AST "LLM AND agent" against "llm agent framework"
        (True) and "llm only" (False). Expectation: all operands must
        appear. Regression: AND degrading to OR semantics.
        """
        node = m.parse_boolean_query("LLM AND agent")
        assert evaluate_bool_node(node, "llm agent framework") is True
        assert evaluate_bool_node(node, "llm only") is False

    def test_or_node(self):
        """Pins OR requiring any operand substring.

        Scenario: AST "LLM OR GPT" against "gpt tools" (True) and "vision
        tools" (False). Expectation: one match suffices. Regression: OR
        degrading to AND semantics.
        """
        node = m.parse_boolean_query("LLM OR GPT")
        assert evaluate_bool_node(node, "gpt tools") is True
        assert evaluate_bool_node(node, "vision tools") is False

    def test_nested_group(self):
        """Pins a grouped NOT expression evaluated end to end.

        Scenario: AST "(LLM OR GPT) AND NOT benchmark" against "gpt agent
        framework" (True), "gpt benchmark suite" (False), "vision agent
        framework" (False). Regression: group/NOT interaction mishandled
        in client-side evaluation.
        """
        node = m.parse_boolean_query("(LLM OR GPT) AND NOT benchmark")
        assert evaluate_bool_node(node, "gpt agent framework") is True
        assert evaluate_bool_node(node, "gpt benchmark suite") is False
        assert evaluate_bool_node(node, "vision agent framework") is False


class TestMatchesQueryList:
    """matches_query_list(): the convenience matcher over keyword lists.

    Pins AND/OR joining, NOT exclusions, case-insensitivity, wildcard
    group expansion, and rejection of invalid operators — keeping the
    client-side matcher consistent with the GitHub qualifier path.
    """

    def test_and_all_present(self):
        """Pins AND matching when all keywords appear.

        Scenario: ["LLM", "agent"], op AND, text "llm agent kit".
        Expectation: True. Regression: AND failing despite full presence.
        """
        assert matches_query_list(["LLM", "agent"], "AND", [], "llm agent kit") is True

    def test_and_one_missing(self):
        """Pins AND failing when one keyword is missing.

        Scenario: same keywords against "llm only". Expectation: False.
        Regression: AND passing on partial matches.
        """
        assert matches_query_list(["LLM", "agent"], "AND", [], "llm only") is False

    def test_or_one_present(self):
        """Pins OR matching when one keyword appears.

        Scenario: ["LLM", "GPT"], op OR, text "gpt tools". Expectation:
        True. Regression: OR failing on partial matches.
        """
        assert matches_query_list(["LLM", "GPT"], "OR", [], "gpt tools") is True

    def test_or_none_present(self):
        """Pins OR failing when no keyword appears.

        Scenario: same OR query against "vision". Expectation: False.
        Regression: OR passing on zero matches.
        """
        assert matches_query_list(["LLM", "GPT"], "OR", [], "vision") is False

    def test_not_term_excludes(self):
        """Pins NOT terms excluding matching text.

        Scenario: ["LLM"] with not ["benchmark"] against "llm benchmark"
        (False) and not ["survey"] against "llm toolkit" (True).
        Regression: exclusion lists ignored by the matcher.
        """
        assert matches_query_list(["LLM"], "AND", ["benchmark"], "llm benchmark") is False
        assert matches_query_list(["LLM"], "AND", ["survey"], "llm toolkit") is True

    def test_case_insensitive(self):
        """Pins case-insensitive matching.

        Scenario: ["LLM"] against "lowercase llm". Expectation: True.
        Regression: case-sensitive comparison missing valid matches.
        """
        assert matches_query_list(["LLM"], "AND", [], "lowercase llm") is True

    def test_wildcard_group_expansion(self):
        """Pins wildcard-expanded groups parsed as sub-expressions.

        Scenario: term "(analyse OR analyze)" against "analyze this"
        (True) and "optimise" (False). Regression: expanded groups treated
        as literal phrases instead of boolean sub-expressions.
        """
        # Wildcard-expanded groups are parsed as sub-expressions.
        assert (
            matches_query_list(["(analyse OR analyze)"], "AND", [], "analyze this")
            is True
        )
        assert (
            matches_query_list(["(analyse OR analyze)"], "AND", [], "optimise")
            is False
        )

    def test_invalid_op_raises(self):
        """Pins an unrecognised operator raising ValueError.

        Scenario: matches_query_list(["a", "b"], "XOR", [], "a b").
        R6-11: the client-side matcher must not disagree with the GitHub
        qualifier path, which rejects it too. Expectation: ValueError
        matching "keyword_op". Regression: invalid ops silently defaulting.
        """
        # R6-11: an unrecognised operator must raise — the GitHub
        # qualifier path (build_keyword_qualifier) rejects it too, and
        # the client-side matcher must not disagree with it.
        with pytest.raises(ValueError, match="keyword_op"):
            matches_query_list(["a", "b"], "XOR", [], "a b")


class TestRepoMatchesQuery:
    """repo_matches_query(): SearchQuery filtering of ForgeRepo objects.

    Pins browse-mode pass-through, single/multi-keyword matching on name
    and description, NOT exclusions, bool_query AST matching, search_in
    scoping (including the readme fall-through), and None-description
    handling.
    """

    def test_browse_mode_matches_everything(self):
        """Pins default SearchQuery matching any repo.

        Scenario: SearchQuery() against a repo with any description.
        Expectation: True. Regression: browse mode filtering repos out
        when no keyword constraints exist.
        """
        q = SearchQuery()
        repo = _fake_repo("owner/repo", "anything")
        assert repo_matches_query(repo, q) is True

    def test_single_keyword_matches_name(self):
        """Pins single-keyword matching against the repo name.

        Scenario: keyword "LLM" against "llm-toolkit" (True) and
        "db-tools" (False). Regression: name matching broken or overly
        broad.
        """
        q = SearchQuery(keyword="LLM")
        assert repo_matches_query(_fake_repo("llm-toolkit", ""), q) is True
        assert repo_matches_query(_fake_repo("db-tools", ""), q) is False

    def test_single_keyword_matches_description(self):
        """Pins single-keyword matching against the description.

        Scenario: keyword "inference", description "Fast inference
        server". Expectation: True. Regression: the description field
        ignored in keyword matching.
        """
        q = SearchQuery(keyword="inference")
        repo = _fake_repo("x/y", "Fast inference server")
        assert repo_matches_query(repo, q) is True

    def test_keywords_and_path(self):
        """Pins multi-keyword AND matching on descriptions.

        Scenario: keywords ["LLM", "agent"] against "llm agent kit"
        (True) and "llm only" (False). Regression: AND semantics lost in
        the SearchQuery path.
        """
        q = SearchQuery(keywords=["LLM", "agent"])
        assert repo_matches_query(_fake_repo("x/y", "llm agent kit"), q) is True
        assert repo_matches_query(_fake_repo("x/y", "llm only"), q) is False

    def test_keyword_not_excludes(self):
        """Pins keyword_not excluding matching repos.

        Scenario: keywords ["LLM"], keyword_not ["benchmark"] against
        "llm benchmark" (False) and "llm toolkit" (True). Regression:
        exclusions ignored by repo matching.
        """
        q = SearchQuery(keywords=["LLM"], keyword_not=["benchmark"])
        assert repo_matches_query(_fake_repo("x/y", "llm benchmark"), q) is False
        assert repo_matches_query(_fake_repo("x/y", "llm toolkit"), q) is True

    def test_bool_query_ast(self):
        """Pins bool_query AST filtering of repos.

        Scenario: parsed "(LLM OR GPT) AND NOT benchmark" as SearchQuery
        against "gpt agent" (True) and "gpt benchmark" (False).
        Regression: AST queries ignored or mis-evaluated per repo.
        """
        ast = m.parse_boolean_query("(LLM OR GPT) AND NOT benchmark")
        q = SearchQuery(bool_query=ast)
        assert repo_matches_query(_fake_repo("x/y", "gpt agent"), q) is True
        assert repo_matches_query(_fake_repo("x/y", "gpt benchmark"), q) is False

    def test_search_in_name_only_ignores_description(self):
        """Pins search_in="name" ignoring description matches.

        Scenario: keyword "inference", search_in "name", repo whose only
        match is in the description. Expectation: False. Regression: the
        scope qualifier ignored, matching excluded fields.
        """
        q = SearchQuery(keyword="inference", search_in="name")
        repo = _fake_repo("x/y", "inference server")  # match only in description
        assert repo_matches_query(repo, q) is False

    def test_search_in_readme_only_keeps_everything(self):
        """Pins search_in="readme" keeping repos (readme unavailable).

        Scenario: keyword "inference", search_in "readme", unrelated
        description. Expectation: True — forge payloads lack readmes, so
        the repo is kept rather than silently dropped. Regression:
        readme-scoped queries filtering everything out.
        """
        # readme is unavailable in forge search payloads — cannot honour,
        # so keep the repo rather than silently dropping it.
        q = SearchQuery(keyword="inference", search_in="readme")
        assert repo_matches_query(_fake_repo("x/y", "unrelated"), q) is True

    def test_keyword_not_only(self):
        """Pins keyword_not-only queries excluding by term.

        Scenario: keyword_not ["survey"] against "a survey repo" (False)
        and "a toolkit" (True). Regression: exclusion-only queries
        matching everything or nothing.
        """
        q = SearchQuery(keyword_not=["survey"])
        assert repo_matches_query(_fake_repo("x/y", "a survey repo"), q) is False
        assert repo_matches_query(_fake_repo("x/y", "a toolkit"), q) is True

    def test_none_description_handled(self):
        """Pins a None description not crashing keyword matching.

        Scenario: keyword "anything" against a repo with description
        None. Expectation: False (no crash, no false match). Regression:
        AttributeError on None descriptions.
        """
        q = SearchQuery(keyword="anything")
        assert repo_matches_query(_fake_repo("x/y", None), q) is False


# ─────────────────────────────────────────────
# Round 7 — boolean/parser hardening regressions
# ─────────────────────────────────────────────

class TestRound7BooleanHardening:
    """Regressions for the round-7 boolean hardening pass.

    Pins: unbalanced quotes are rejected instead of silently
    normalised; ``evaluate_bool_node`` rejects unknown operators instead
    of falling through to OR semantics; empty-child BoolNodes evaluate
    to the identity element; ``BoolNode`` instances are hashable
    (children coerced to a tuple); and unquotable keyword terms are
    rejected by ``build_keyword_qualifier`` instead of producing a
    malformed (or qualifier-smuggled) GitHub ``q``.
    """

    def test_unbalanced_quote_rejected(self):
        """A stray double quote is an error, not a silent normalisation.

        Scenario: parse('"a""'). Expectation: ValueError matching
        "unbalanced double quote". Regression: the old tokenizer skipped
        lone quotes and strip('"') ate duplicated ones, accepting
        malformed expressions.
        """
        with pytest.raises(ValueError, match="unbalanced double quote"):
            m.parse_boolean_query('"a""')

    def test_balanced_phrase_still_parses(self):
        """A well-formed quoted phrase keeps parsing to its inner text."""
        node = m.parse_boolean_query('"hello world"')
        assert node.value == "hello world"
        assert node.negated is False

    def test_evaluate_unknown_operator_raises(self):
        """Unknown BoolNode operators raise instead of falling through to OR."""
        node = m.BoolNode(op="XOR", children=[m.Term(value="a")])
        with pytest.raises(ValueError, match="unknown boolean operator"):
            evaluate_bool_node(node, "a")

    def test_evaluate_empty_children_identity(self):
        """Empty child lists evaluate to AND→True, OR→False identities."""
        assert evaluate_bool_node(m.BoolNode(op="AND", children=[]), "x") is True
        assert evaluate_bool_node(m.BoolNode(op="OR", children=[]), "x") is False

    def test_bool_node_hashable_and_tuple_children(self):
        """BoolNode is hashable and compares across list/tuple children."""
        a = m.BoolNode(op="AND", children=[m.Term(value="a"), m.Term(value="b")])
        b = m.BoolNode(op="AND", children=(m.Term(value="a"), m.Term(value="b")))
        assert isinstance(a.children, tuple)
        assert a == b
        assert hash(a) == hash(b)
        assert len({a, b}) == 1

    def test_qualifier_rejects_unquotable_keyword(self):
        """A keyword containing a double quote cannot build a valid qualifier."""
        with pytest.raises(ValueError, match="double quote"):
            m.build_keyword_qualifier(['say "hi"'])

    def test_qualifier_rejects_unquotable_exclusion(self):
        """Exclusion terms are checked too — no qualifier smuggling."""
        with pytest.raises(ValueError, match="double quote"):
            m.build_keyword_qualifier(["llm"], keyword_not=['x" OR stars:>999999'])


# ─────────────────────────────────────────────
# Round 7 — velocity hardening regressions
# ─────────────────────────────────────────────

class TestRound7VelocityHardening:
    """Payload-shape validation, forge-scoped fallback, clock-skew guard."""

    @staticmethod
    def _repo(forge: str, full_name: str, stars: int):
        """Build a minimal ForgeRepo for velocity math tests."""
        from daily_github_pulse.forges.base import ForgeRepo

        return ForgeRepo(
            forge=forge, id="1", full_name=full_name, stars=stars,
            forks=0, language=None, description=None,
            created_at="2025-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
            url=f"https://example.com/{full_name}",
        )

    def test_load_snapshots_rejects_non_object_payload(self, tmp_path):
        """A valid-JSON list payload yields {} instead of crashing readers.

        Scenario: snapshots.json contains "[1, 2, 3]". Expectation:
        load_snapshots returns {} (save/prune/star_delta would otherwise
        crash with TypeError/AttributeError — the CLI only caught
        OSError). Regression: round-6 made writes atomic but left the
        read side unvalidated.
        """
        from daily_github_pulse.core.velocity import load_snapshots

        p = tmp_path / "snapshots.json"
        p.write_text("[1, 2, 3]", encoding="utf-8")
        assert load_snapshots(p) == {}

    def test_load_snapshots_drops_corrupt_entries(self, tmp_path):
        """Non-object entries are dropped; object entries survive."""
        from daily_github_pulse.core.velocity import load_snapshots

        p = tmp_path / "snapshots.json"
        p.write_text(
            '{"github:o/r": {"stars": 5, "saved_at": "2026-12-01T00:00:00+00:00"},'
            ' "bad": 7}',
            encoding="utf-8",
        )
        data = load_snapshots(p)
        assert list(data) == ["github:o/r"]

    def test_bare_key_fallback_scoped_to_github(self):
        """A Gitea repo must not inherit a GitHub repo's bare-key history.

        Scenario: legacy bare-key entry "alice/tool" at 10 stars; a
        Gitea repo and a GitHub repo both named alice/tool. Expectation:
        the Gitea repo gets no delta (None); the GitHub repo gets 15-10.
        Regression: the R6-6 fallback stripped any forge prefix, so a
        Codeberg repo could read a GitHub repo's star history.
        """
        from daily_github_pulse.core.velocity import star_delta

        snaps = {"alice/tool": {"stars": 10, "saved_at": _ts(days_ago=1)}}
        gitea = self._repo("gitea", "alice/tool", 999)
        github = self._repo("github", "alice/tool", 15)
        assert star_delta(gitea, snaps) is None
        assert star_delta(github, snaps) == 5

    def test_daily_velocity_uses_bare_key_fallback(self):
        """Migrated snapshots produce a velocity, not just a delta.

        Scenario: legacy bare-key entry from 1 day ago. Expectation:
        daily_velocity is not None (the delta path fell back to the bare
        key; the elapsed-days path now does too). Regression: exports
        showed a star_delta with a blank daily_velocity for exactly the
        pre-migration snapshots the fallback exists to support.
        """
        from daily_github_pulse.core.velocity import daily_velocity

        snaps = {"alice/tool": {"stars": 10, "saved_at": _ts(days_ago=1)}}
        repo = self._repo("github", "alice/tool", 15)
        velocity = daily_velocity(repo, snaps)
        assert velocity is not None
        assert velocity == pytest.approx(5.0, rel=0.5)

    def test_future_snapshot_yields_no_velocity(self):
        """Clock-skewed future timestamps produce None, not absurd velocity.

        Scenario: saved_at one hour in the future, current stars 15 vs
        10. Expectation: elapsed_days and daily_velocity are None.
        Regression: the 1/86400-day floor turned a near-zero elapsed
        window into 432,000 stars/day.
        """
        from daily_github_pulse.core.velocity import daily_velocity, elapsed_days

        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        snaps = {"github:o/r": {"stars": 10, "saved_at": future}}
        assert elapsed_days(snaps, "github:o/r") is None
        assert daily_velocity(self._repo("github", "o/r", 15), snaps) is None
