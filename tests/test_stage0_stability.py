"""
Stage 0 stability tests for the multi-forge entry point.

Covers regressions that broke the public CLI surface: ``VERSION`` binding
after a successful legacy import, forge-aware display/export resolving
snapshot keys as ``forge:full_name``, the repo-field adapter accepting
both payload shapes, and the AI relevance filter accepting both dict and
``ForgeRepo`` inputs.

Mocking strategy: all network and LLM calls are mocked with
``unittest.mock.patch`` on the README-fetch and LLM-call helpers, so no
real HTTP or LLM traffic occurs.

Run:
    pytest tests/test_stage0_stability.py -v
    pytest tests/ -v
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import daily_github_pulse as pulse
import github_repo_of_the_day as legacy
from daily_github_pulse.cli import (
    _build_arg_parser,
    build_forge_export_row,
    format_forge_repo,
)
from daily_github_pulse.forges.base import ForgeRepo


def _iso_days_ago(days: float) -> str:
    """Return a UTC ISO timestamp ``days`` in the past.

    Args:
        days: Number of days to subtract from the current UTC time.

    Returns:
        ISO-8601 timestamp string for that past moment, used to build
        snapshot ``saved_at`` values in tests.
    """
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


@pytest.fixture()
def forge_repo() -> ForgeRepo:
    """Build a minimal GitHub ``ForgeRepo`` for velocity and filter tests.

    Returns:
        A ForgeRepo for "owner/repo" with 150 stars, 10 forks, Python
        language, and description "Test repo".
    """
    return ForgeRepo(
        forge="github",
        id="1",
        full_name="owner/repo",
        stars=150,
        forks=10,
        language="Python",
        description="Test repo",
        created_at="2025-01-01T00:00:00Z",
        updated_at="2026-06-01T00:00:00Z",
        url="https://github.com/owner/repo",
    )


@pytest.fixture()
def forge_snapshots() -> dict:
    """Snapshot keyed the way ``save_snapshots`` persists ForgeRepo entries.

    Returns:
        Mapping with a single ``github:owner/repo`` entry recorded 2 days
        ago at 100 stars, so the delta against ``forge_repo`` is +50.
    """
    return {
        "github:owner/repo": {
            "stars": 100,
            "saved_at": _iso_days_ago(2),
        }
    }


class TestVersionBinding:
    """Guards the package-level VERSION binding and parser construction.

    A missing or desynced VERSION used to raise NameError at import or
    parser-build time, breaking the entire public CLI surface.
    """

    def test_version_is_defined(self):
        """Pins that ``pulse.VERSION`` exists and equals the legacy one.

        Scenario: import the package and the legacy module side by side.
        Expectation: both expose VERSION and the values are identical.
        Regression: a re-export refactor dropping or desyncing VERSION.
        """
        assert hasattr(pulse, "VERSION")
        assert pulse.VERSION == legacy.VERSION

    def test_arg_parser_builds_without_nameerror(self):
        """Pins that ``_build_arg_parser()`` builds cleanly.

        Scenario: call the parser factory directly. Expectation: a parser
        whose prog is "daily_github_pulse" is returned without raising.
        Regression: a NameError from an unbound VERSION during build.
        """
        parser = _build_arg_parser()
        assert parser.prog == "daily_github_pulse"


class TestForgeVelocityDisplay:
    """Forge-aware star-velocity display and export paths.

    Verifies delta/velocity computation over ``forge:full_name`` snapshot
    keys, the rendered repo line, the export row, and the legacy bare-key
    dict path — the surfaces that broke when multi-forge support landed.
    """

    def test_star_delta_uses_forge_prefix(self, forge_repo, forge_snapshots):
        """Pins star_delta against a forge-prefixed snapshot key.

        Scenario: ForgeRepo at 150 stars vs a "github:owner/repo" snapshot
        at 100 stars. Expectation: delta == 50. Regression: key resolution
        ignoring the ``forge:`` prefix and returning None.
        """
        assert legacy.star_delta(forge_repo, forge_snapshots) == 50

    def test_daily_velocity_non_zero(self, forge_repo, forge_snapshots):
        """Pins daily_velocity for a +50 delta over a 2-day-old snapshot.

        Scenario: same fixtures as the delta test. Expectation: velocity
        is not None and ≈ 25.0 stars/day (rel=0.1). Regression: velocity
        collapsing to None/0 for forge-prefixed snapshot entries.
        """
        velocity = legacy.daily_velocity(forge_repo, forge_snapshots)
        assert velocity is not None
        assert velocity == pytest.approx(25.0, rel=0.1)

    def test_format_forge_repo_includes_velocity(self, forge_repo, forge_snapshots):
        """Pins format_forge_repo output for a repo with snapshot history.

        Scenario: rank-1 repo with a 2-day-old snapshot at 100 stars.
        Expectation: text contains "owner/repo", the "[GITHUB]" forge tag,
        and "+50", and never "first run". Regression: the velocity line or
        forge tag lost in the display formatter.
        """
        text = format_forge_repo(forge_repo, rank=1, snapshots=forge_snapshots)
        assert "owner/repo" in text
        assert "[GITHUB]" in text
        assert "first run" not in text.lower()
        assert "+50" in text

    def test_build_forge_export_row_velocity(self, forge_repo, forge_snapshots):
        """Pins the export-row fields for a repo with snapshot history.

        Scenario: build_forge_export_row with category "New Today".
        Expectation: row["forge"] == "github", row["star_delta"] == 50,
        and row["daily_velocity"] is not None. Regression: export silently
        dropping velocity fields for ForgeRepo inputs.
        """
        row = build_forge_export_row(
            forge_repo, rank=1, category="New Today", snapshots=forge_snapshots
        )
        assert row["forge"] == "github"
        assert row["star_delta"] == 50
        assert row["daily_velocity"] is not None

    def test_legacy_dict_path_still_works(self, forge_snapshots):
        """Pins backward compatibility for legacy dict repos with bare keys.

        Scenario: a GitHub-dict repo at 200 stars vs a bare-key snapshot
        ("owner/other", 180 stars, 1 day old). Expectation: delta == 20.
        Regression: forge-prefixed key handling breaking old snapshot files.
        """
        repo = {
            "full_name": "owner/other",
            "stargazers_count": 200,
            "forks_count": 5,
            "language": "Go",
            "description": "legacy",
            "created_at": "2025-01-01T00:00:00Z",
            "updated_at": "2026-06-01T00:00:00Z",
            "html_url": "https://github.com/owner/other",
        }
        snaps = {"owner/other": {"stars": 180, "saved_at": _iso_days_ago(1)}}
        assert legacy.star_delta(repo, snaps) == 20


class TestRepoFieldAdapter:
    """repo_identity() normalization across repo payload shapes.

    Ensures the legacy adapter reads both GitHub-style dicts and
    ForgeRepo objects (tolerating missing descriptions), which the AI
    filter and velocity code both depend on.
    """

    def test_normalize_dict_repo(self):
        """Pins repo_identity on a minimal GitHub-style dict.

        Scenario: dict with full_name "a/b" and description "hello".
        Expectation: returns ("a/b", "hello"). Regression: the dict path
        breaking after ForgeRepo support was added.
        """
        repo = {"full_name": "a/b", "description": "hello"}
        full_name, description = legacy.repo_identity(repo)
        assert full_name == "a/b"
        assert description == "hello"

    def test_normalize_forge_repo(self, forge_repo):
        """Pins repo_identity on a ForgeRepo instance.

        Scenario: the forge_repo fixture ("owner/repo", "Test repo").
        Expectation: returns ("owner/repo", "Test repo"). Regression:
        ForgeRepo attributes not recognized by the adapter.
        """
        full_name, description = legacy.repo_identity(forge_repo)
        assert full_name == "owner/repo"
        assert description == "Test repo"

    def test_normalize_missing_description_dict(self):
        """Pins repo_identity when a dict has no description key.

        Scenario: dict with only full_name "x/y". Expectation: returns
        ("x/y", "") — an empty-string fallback, not None or a KeyError.
        Regression: missing-description crash in the adapter.
        """
        full_name, description = legacy.repo_identity({"full_name": "x/y"})
        assert full_name == "x/y"
        assert description == ""


class TestAIFilterForgeRepo:
    """AI relevance filter over ForgeRepo inputs with mocked LLM calls.

    Verifies is_repo_relevant and apply_ai_filter accept ForgeRepo objects
    (not just legacy dicts) by mocking the README fetch and the LLM call.
    """

    def test_is_repo_relevant_accepts_forge_repo(self, forge_repo):
        """Pins is_repo_relevant returning True for a ForgeRepo.

        Scenario: README fetch mocked to "readme text", LLM mocked to
        "YES: matches intent". Expectation: (True, reason containing
        "matches"). Regression: ForgeRepo input crashing or being
        mis-serialized into the LLM prompt.
        """
        config = legacy.AIFilterConfig(
            provider="openai",
            base_url="https://api.example/v1",
            model="test-model",
            api_key="k",
        )
        with patch(
            "daily_github_pulse.ai.filter.fetch_readme_snippet",
            return_value="readme text",
        ), patch(
            "daily_github_pulse.ai.filter.call_openai_compatible",
            return_value="YES: matches intent",
        ):
            relevant, reason = legacy.is_repo_relevant(forge_repo, "inference", config)
        assert relevant is True
        assert "matches" in reason

    def test_apply_ai_filter_keeps_relevant_forge_repos(self, forge_repo):
        """Pins apply_ai_filter keeping repos the LLM deems relevant.

        Scenario: one ForgeRepo under "All Forges"; LLM mocked "YES: ok".
        Expectation: the category list is unchanged (same repo kept).
        Regression: the filter dropping relevant ForgeRepo entries or
        mis-keying categories.
        """
        config = legacy.AIFilterConfig(api_key="k")
        repos_by_category = {"All Forges": [forge_repo]}
        with patch(
            "daily_github_pulse.ai.filter.fetch_readme_snippet", return_value=""
        ), patch(
            "daily_github_pulse.ai.filter.call_openai_compatible",
            return_value="YES: ok",
        ):
            result = legacy.apply_ai_filter(
                repos_by_category,
                query="python tools",
                config=config,
                verbose=False,
            )
        assert result["All Forges"] == [forge_repo]

    def test_apply_ai_filter_drops_irrelevant_forge_repos(self, forge_repo):
        """Pins apply_ai_filter dropping repos the LLM deems irrelevant.

        Scenario: same setup but the LLM mock answers "NO: unrelated".
        Expectation: "All Forges" becomes an empty list. Regression: the
        filter keeping irrelevant ForgeRepo entries.
        """
        config = legacy.AIFilterConfig(api_key="k")
        repos_by_category = {"All Forges": [forge_repo]}
        with patch(
            "daily_github_pulse.ai.filter.fetch_readme_snippet", return_value=""
        ), patch(
            "daily_github_pulse.ai.filter.call_openai_compatible",
            return_value="NO: unrelated",
        ):
            result = legacy.apply_ai_filter(
                repos_by_category,
                query="quantum",
                config=config,
                verbose=False,
            )
        assert result["All Forges"] == []
