"""
tests/test_export.py — Export row builders and JSON/CSV serialisation.

Covers ``daily_github_pulse.core.export`` (round-6 gap, was 46% coverage):
row construction for legacy GitHub dicts and forge objects (repos and
developers), velocity fields derived from snapshots, description/language
sanitisation, JSON/CSV serialisation with CSV-injection escaping, and
``write_output`` file/stdout behaviour.

Mocking strategy: none needed — the export functions are pure
transformations, so tests use fixture dicts/objects and tmp_path/capsys
instead of mocks. No network access is required.

Run:
    pytest tests/test_export.py -v
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from daily_github_pulse.core.export import (
    build_dev_export_row,
    build_export_row,
    build_forge_dev_export_row,
    build_forge_export_row,
    export_csv,
    export_json,
    write_output,
)
from daily_github_pulse.forges.base import ForgeRepo, ForgeUser


@pytest.fixture()
def legacy_repo():
    """A legacy GitHub API repo dict.

    Returns:
        A dict shaped like the GitHub search API payload for one repo,
        including a multiline description and full ISO timestamps used to
        exercise sanitisation and date truncation.
    """
    return {
        "full_name": "owner/repo",
        "stargazers_count": 1000,
        "forks_count": 50,
        "language": "Python",
        "description": "A\nmultiline description",
        "created_at": "2025-01-01T00:00:00Z",
        "updated_at": "2026-06-01T00:00:00Z",
        "html_url": "https://github.com/owner/repo",
    }


@pytest.fixture()
def forge_repo():
    """A canonical ``ForgeRepo`` from a non-GitHub forge.

    Returns:
        A gitlab ``ForgeRepo`` with fixed metadata, used to verify the
        forge-aware export row builder.
    """
    return ForgeRepo(
        forge="gitlab",
        id="42",
        full_name="group/project",
        stars=777,
        forks=33,
        language="Rust",
        description="A forge repo",
        created_at="2025-06-01T00:00:00Z",
        updated_at="2026-06-01T00:00:00Z",
        url="https://gitlab.com/group/project",
    )


class TestBuildExportRow:
    """Row construction for legacy GitHub repo dicts.

    Verifies ``build_export_row`` maps API fields to export columns,
    truncates timestamps to dates, computes velocity from snapshots, and
    sanitises description/language for tabular output.
    """

    def test_fields_and_dates(self, legacy_repo):
        """Core fields are copied and ISO timestamps truncated to dates.

        The row must carry rank/category, full_name, stars, url, and
        created_at/updated_at reduced to "2025-01-01"/"2026-06-01";
        catches field mis-mapping or raw timestamps leaking into exports.
        """
        row = build_export_row(legacy_repo, rank=1, category="New Today", snapshots={})
        assert row["rank"] == 1
        assert row["category"] == "New Today"
        assert row["full_name"] == "owner/repo"
        assert row["stars"] == 1000
        assert row["created_at"] == "2025-01-01"
        assert row["updated_at"] == "2026-06-01"
        assert row["url"] == "https://github.com/owner/repo"

    def test_velocity_fields_none_on_first_run(self, legacy_repo):
        """With no snapshots (first run), velocity fields are None.

        star_delta and daily_velocity must be None — not 0 or an error —
        when the snapshots dict is empty; catches first-run exports
        pretending there was no growth.
        """
        row = build_export_row(legacy_repo, 1, "C", {})
        assert row["star_delta"] is None
        assert row["daily_velocity"] is None

    def test_velocity_fields_from_snapshots(self, legacy_repo):
        """Velocity is computed from a saved snapshot.

        With a snapshot from 2 days ago at 900 stars vs the current 1000,
        star_delta must be 100 and daily_velocity ≈ 50.0/day (20% rel
        tolerance for the elapsed-time rounding); catches delta/velocity
        arithmetic regressions.
        """
        saved = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        snaps = {"github:owner/repo": {"stars": 900, "saved_at": saved}}
        row = build_export_row(legacy_repo, 1, "C", snaps)
        assert row["star_delta"] == 100
        assert row["daily_velocity"] == pytest.approx(50.0, rel=0.2)

    def test_description_newlines_flattened(self, legacy_repo):
        """Newlines in descriptions are flattened out.

        The fixture description contains "\\n"; the exported description
        must not — catches line breaks corrupting single-line CSV/table
        output.
        """
        row = build_export_row(legacy_repo, 1, "C", {})
        assert "\n" not in row["description"]

    def test_missing_language_becomes_empty(self, legacy_repo):
        """A None language becomes an empty string.

        Setting language=None must yield row["language"] == "" rather than
        None; catches "None" appearing in exports or type errors downstream.
        """
        legacy_repo["language"] = None
        row = build_export_row(legacy_repo, 1, "C", {})
        assert row["language"] == ""


class TestBuildForgeExportRow:
    """Row construction for canonical ``ForgeRepo`` objects.

    Verifies ``build_forge_export_row`` includes forge identity, truncates
    over-long descriptions, and computes velocity via the canonical
    "forge:full_name" snapshot key.
    """

    def test_fields(self, forge_repo):
        """Forge identity, rank, stars and truncated date are exported.

        The row must carry forge="gitlab", rank=2, stars=777 and
        created_at="2025-06-01"; catches forge rows losing the forge tag
        or date-truncation regressions.
        """
        row = build_forge_export_row(forge_repo, 2, "Active & Relevant", {})
        assert row["forge"] == "gitlab"
        assert row["rank"] == 2
        assert row["stars"] == 777
        assert row["created_at"] == "2025-06-01"

    def test_description_truncated_to_200(self):
        """Over-long descriptions are truncated to exactly 200 chars.

        A repo with a 500-character description must export a description
        of length 200; catches unbounded descriptions bloating exports.
        """
        repo = ForgeRepo(
            forge="gitea",
            id="1",
            full_name="owner/repo",
            stars=1,
            forks=0,
            language=None,
            description="y" * 500,
            created_at="2025-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
            url="https://gitea.com/owner/repo",
        )
        row = build_forge_export_row(repo, 1, "C", {})
        assert len(row["description"]) == 200

    def test_velocity_from_canonical_snapshot_key(self):
        """Velocity uses the canonical "forge:full_name" snapshot key.

        With a github snapshot from 1 day ago at 100 stars vs current 150,
        star_delta must be 50 and daily_velocity ≈ 50.0/day; catches the
        forge builder looking up the wrong snapshot key.
        """
        repo = ForgeRepo(
            forge="github",
            id="1",
            full_name="owner/repo",
            stars=150,
            forks=0,
            language=None,
            description=None,
            created_at="2025-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
            url="https://github.com/owner/repo",
        )
        saved = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        snaps = {"github:owner/repo": {"stars": 100, "saved_at": saved}}
        row = build_forge_export_row(repo, 1, "C", snaps)
        assert row["star_delta"] == 50
        assert row["daily_velocity"] == pytest.approx(50.0, rel=0.2)


class TestDevExportRows:
    """Developer row builders (legacy dict and ForgeUser).

    Verifies ``build_dev_export_row`` and ``build_forge_dev_export_row``
    map user fields to export columns, including stripping the leading "@"
    from GitHub-style company names.
    """

    def test_legacy_dev_row_strips_at_company(self):
        """Legacy developer row copies login and strips '@' from company.

        A user dict with company "@GitHub" must export login "octocat" and
        company "GitHub"; catches the "@" prefix leaking into exports.
        """
        user = {
            "login": "octocat",
            "name": "The Octocat",
            "company": "@GitHub",
            "location": "SF",
            "public_repos": 8,
            "followers": 100,
            "following": 9,
            "html_url": "https://github.com/octocat",
        }
        row = build_dev_export_row(user, 1)
        assert row["login"] == "octocat"
        assert row["company"] == "GitHub"

    def test_forge_dev_row(self):
        """ForgeUser row carries forge, rank and followers.

        A ForgeUser exported at rank 3 must yield forge="github",
        rank=3 and followers=100; catches the forge developer builder
        mis-mapping fields.
        """
        user = ForgeUser(
            forge="github",
            login="octocat",
            name=None,
            company=None,
            location=None,
            bio=None,
            public_repos=8,
            followers=100,
            following=9,
            url="https://github.com/octocat",
        )
        row = build_forge_dev_export_row(user, 3)
        assert row["forge"] == "github"
        assert row["rank"] == 3
        assert row["followers"] == 100


class TestSerialisation:
    """JSON/CSV serialisation helpers.

    Verifies ``export_json`` round-trips rows exactly, ``export_csv``
    writes the requested header with None as an empty field, and
    spreadsheet formula injection is defused by quote-prefixing dangerous
    string cells.
    """

    def test_json_roundtrip(self):
        """export_json output parses back to the original rows.

        ``json.loads(export_json(rows))`` must equal the input rows list;
        catches encoding bugs that corrupt or reorder exported data.
        """
        rows = [{"rank": 1, "full_name": "a/b", "stars": 5}]
        assert json.loads(export_json(rows)) == rows

    def test_csv_header_and_none_becomes_empty(self):
        """CSV writes the header line and renders None as an empty cell.

        With columns rank,full_name,language and language=None, the output
        must start with "rank,full_name,language" and the data row must be
        "1,a/b,"; catches missing headers or "None" text in cells.
        """
        rows = [{"rank": 1, "full_name": "a/b", "language": None}]
        out = export_csv(rows, ["rank", "full_name", "language"])
        lines = out.strip().splitlines()
        assert lines[0] == "rank,full_name,language"
        assert lines[1] == "1,a/b,"

    def test_csv_injection_prefixes_escaped(self):
        """Formula-injection strings get a leading-quote escape.

        String cells starting with "=", "@" or sign characters ("=CMD|/A",
        "@x", "-2", "+1") must appear quote-prefixed ("'=CMD|/A" etc.) so
        spreadsheets treat them as text; catches CSV injection exposure.
        """
        rows = [
            {
                "rank": 1,
                "description": "=CMD|/A",
                "name": "@x",
                "c": "-2",
                "d": "+1",
            }
        ]
        out = export_csv(rows, ["rank", "description", "name", "c", "d"])
        assert "'=CMD|/A" in out
        assert "'@x" in out
        assert "'-2" in out
        assert "'+1" in out

    def test_csv_negative_int_not_escaped(self):
        """Negative integers pass through without quote-escaping.

        Only strings are injection-checked: exporting rank=-1 must render
        "-1" (no leading quote); catches over-eager escaping mangling
        legitimate numeric data.
        """
        # Only strings are injection-checked; ints pass through.
        out = export_csv([{"rank": -1}], ["rank"])
        assert "-1" in out


class TestWriteOutput:
    """Output writing for files and stdout.

    Verifies ``write_output`` saves UTF-8 files, prefixes CSV with the
    UTF-8 BOM for Excel, reports progress on stderr, and falls back to
    printing on stdout when no path is given.
    """

    def test_writes_file_utf8(self, tmp_path, capsys):
        """JSON content is written as UTF-8 and announced on stderr.

        Writing '[{"a": 1}]' to out.json must produce a file with exactly
        that content and print "Exported JSON" to stderr; catches encoding
        or confirmation-message regressions.
        """
        p = tmp_path / "out.json"
        write_output('[{"a": 1}]', str(p), "json")
        assert p.read_text(encoding="utf-8") == '[{"a": 1}]'
        assert "Exported JSON" in capsys.readouterr().err

    def test_writes_csv_with_bom(self, tmp_path):
        """CSV files are written with a UTF-8 BOM (utf-8-sig).

        The written CSV must start with b"\\xef\\xbb\\xbf" so Excel detects
        UTF-8; catches the BOM being dropped (mojibake in Excel).
        """
        p = tmp_path / "out.csv"
        write_output("rank,name\n1,a\n", str(p), "csv")
        assert p.read_bytes().startswith(b"\xef\xbb\xbf")  # utf-8-sig

    def test_stdout_when_no_file(self, capsys):
        """With no output path, content goes to stdout.

        write_output("hello", None, "json") must print "hello\\n" to
        stdout; catches the pipe/no-file mode being removed or adding
        stray output.
        """
        write_output("hello", None, "json")
        assert capsys.readouterr().out == "hello\n"

# ─────────────────────────────────────────────
# Round 7 hardening regressions
# ─────────────────────────────────────────────

class TestRound7ExportHardening:
    """Consistency and null-safety fixes across the row builders."""

    def test_legacy_description_truncated_to_200(self, legacy_repo):
        """The legacy dict path truncates descriptions like the forge path.

        Scenario: a 500-character description. Expectation: length 200.
        Regression: the two row builders disagreed on description length
        for the same run (legacy kept it whole, forge truncated).
        """
        legacy_repo["description"] = "y" * 500
        row = build_export_row(legacy_repo, 1, "C", {})
        assert len(row["description"]) == 200

    def test_legacy_null_date_coerces_to_empty(self, legacy_repo):
        """An explicit null timestamp exports "" instead of raising."""
        legacy_repo["created_at"] = None
        row = build_export_row(legacy_repo, 1, "C", {})
        assert row["created_at"] == ""

    def test_forge_dev_row_strips_company_whitespace(self):
        """ForgeUser company is whitespace-stripped like the dict builder.

        Scenario: company=" @GitHub ". Expectation: "GitHub". Regression:
        the forge builder lstripped "@" without stripping, so padded
        companies survived into CSV with the "@" attached.
        """
        user = ForgeUser(
            forge="github", login="octocat", name=None, company=" @GitHub ",
            location=None, bio=None, public_repos=1, followers=2,
            following=0, url="u",
        )
        row = build_forge_dev_export_row(user, 1)
        assert row["company"] == "GitHub"

    def test_forge_row_null_dates_coerce_to_empty(self):
        """Hand-built ForgeRepo objects with None timestamps export ""."""
        repo = ForgeRepo(
            forge="gitea", id="1", full_name="o/r", stars=1, forks=0,
            language=None, description=None, created_at=None,
            updated_at=None, url="u",
        )
        row = build_forge_export_row(repo, 1, "C", {})
        assert row["created_at"] == ""
        assert row["updated_at"] == ""
