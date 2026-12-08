"""
tests/test_rich_display.py — Unit tests for the Rich terminal renderer.

Covers ``daily_github_pulse.display.rich``: the RICH_AVAILABLE flag,
``format_velocity_markup`` styling rules, ``print_header``,
``print_repo_table`` and ``print_developer_table`` rendering (including
malformed-input robustness), ``make_ai_filter_progress``, and the B11
no-Rich plain-text fallback for ForgeRepo objects.

Mocking strategy: no mocks of business logic — Rich output is captured by
swapping the module-level console for an in-memory ``Console(file=...)``
(``_capture_console``) or via pytest's ``capsys``/``monkeypatch``. No
network access or real terminal is required.

Run:
    pytest tests/test_rich_display.py -v
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest

from daily_github_pulse.display import rich as rd


# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────

def _ts(days_ago: float = 0) -> str:
    """Build an ISO timestamp a fixed number of days in the past.

    Args:
        days_ago: How many days before "now" the timestamp should be.

    Returns:
        An ISO-8601 UTC timestamp ``days_ago`` days ago, used as a
        snapshot's ``saved_at`` value.
    """
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


def _capture_console(func, *args, **kwargs) -> str:
    """Run a display function against an in-memory Rich console.

    The module-level ``console`` is temporarily replaced by a plain
    ``Console`` writing to a StringIO buffer (no colour, 200 columns),
    restored afterwards even if the function raises.

    Args:
        func: Display function to invoke (e.g. ``rd.print_repo_table``).
        *args: Positional arguments passed through to ``func``.
        **kwargs: Keyword arguments passed through to ``func``.

    Returns:
        The text ``func`` printed, as captured from the buffer.
    """
    from rich.console import Console
    buf = io.StringIO()
    con = Console(file=buf, highlight=False, no_color=True, width=200)
    # Temporarily replace the module-level console
    from daily_github_pulse.display import rich as rd_rich
    original = rd.console
    original_pkg = rd_rich.console
    rd.console = con
    rd_rich.console = con
    try:
        func(*args, **kwargs)
    finally:
        rd.console = original
    rd_rich.console = original_pkg
    return buf.getvalue()


# ─────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────

@pytest.fixture()
def sample_repo() -> dict:
    """Provide a raw GitHub-style repo dict for table rendering.

    Returns:
        A dict with full_name "owner/repo", 15000 stars, language
        "Python", a description, and fixed created/updated dates.
    """
    return {
        "id": 1,
        "full_name": "owner/repo",
        "stargazers_count": 15000,
        "forks_count": 900,
        "language": "Python",
        "description": "A test repository for rich display",
        "created_at": "2025-01-01T00:00:00Z",
        "updated_at": "2026-06-01T00:00:00Z",
        "html_url": "https://github.com/owner/repo",
    }


@pytest.fixture()
def sample_snapshots() -> dict:
    """Provide a velocity snapshot for the fixture repo.

    Returns:
        A snapshots dict mapping "owner/repo" to 14800 stars saved one day
        ago, so the renderer can compute a +200 delta.
    """
    return {
        "owner/repo": {
            "stars": 14800,
            "saved_at": _ts(days_ago=1),
        }
    }


@pytest.fixture()
def sample_user() -> dict:
    """Provide a raw GitHub-style developer dict for table rendering.

    Returns:
        A dict for "octocat" with name, "@GitHub" company, location,
        bio, 8 repos, 17000 followers and 9 following.
    """
    return {
        "login": "octocat",
        "name": "The Octocat",
        "company": "@GitHub",
        "location": "San Francisco, CA",
        "bio": "A mysterious developer who loves octopuses and cats.",
        "public_repos": 8,
        "followers": 17000,
        "following": 9,
        "html_url": "https://github.com/octocat",
    }


# ─────────────────────────────────────────────
# RICH_AVAILABLE flag
# ─────────────────────────────────────────────

class TestRichAvailable:
    """Checks on the RICH_AVAILABLE feature flag.

    The flag gates every Rich code path; these tests pin its type and
    its expected True value given rich is a hard requirement.
    """

    def test_rich_available_is_bool(self):
        """RICH_AVAILABLE is a real bool.

        ``isinstance(rd.RICH_AVAILABLE, bool)`` must hold; catches the
        flag being a truthy object that would break ``is True`` checks.
        """
        assert isinstance(rd.RICH_AVAILABLE, bool)

    def test_rich_available_is_true_when_rich_installed(self):
        """RICH_AVAILABLE is True because rich is a hard dependency.

        Rich is pinned in requirements.txt, so the flag must be True in
        CI; catches a broken optional-import guard silently disabling all
        Rich rendering.
        """
        assert rd.RICH_AVAILABLE is True


# ─────────────────────────────────────────────
# format_velocity_markup
# ─────────────────────────────────────────────

class TestFormatVelocityMarkup:
    """Styling and formatting rules for star-delta markup.

    Verifies sign and colour conventions, first-run handling, the
    optional per-day velocity suffix, thousands separators, and that the
    emitted Rich markup is balanced — the visual language of the output.
    """

    def test_none_delta_contains_first_run(self):
        """A None delta (first run) renders a 'first run' marker.

        ``format_velocity_markup(None)`` must contain "first run" instead
        of a number; catches first-run rows showing a bogus zero delta.
        """
        assert "first run" in rd.format_velocity_markup(None)

    def test_none_delta_is_dim_styled(self):
        """The first-run marker is styled dim or yellow.

        The None-delta output must include "dim" or "yellow" markup;
        catches the de-emphasis styling being dropped.
        """
        result = rd.format_velocity_markup(None)
        assert "dim" in result or "yellow" in result

    def test_positive_delta_has_plus_sign(self):
        """A positive delta renders with an explicit '+' sign.

        ``format_velocity_markup(200)`` must contain "+200"; catches the
        growth sign being lost (growth looking flat).
        """
        assert "+200" in rd.format_velocity_markup(200)

    def test_positive_delta_is_green(self):
        """A positive delta carries green markup.

        The +200 output must include "green"; catches the growth colour
        convention breaking.
        """
        assert "green" in rd.format_velocity_markup(200)

    def test_negative_delta_has_minus(self):
        """A negative delta renders with its minus sign.

        ``format_velocity_markup(-50)`` must contain "-50"; catches sign
        loss on star loss.
        """
        result = rd.format_velocity_markup(-50)
        assert "-50" in result

    def test_negative_delta_is_red(self):
        """A negative delta carries red markup.

        The -50 output must include "red"; catches the decline colour
        convention breaking.
        """
        assert "red" in rd.format_velocity_markup(-50)

    def test_zero_delta_has_no_plus_or_minus_prefix(self):
        """A zero delta renders without any +/- prefix.

        ``format_velocity_markup(0)`` must contain neither "+-" nor "+0";
        catches stray sign markup on the flat case.
        """
        result = rd.format_velocity_markup(0)
        assert "+-" not in result
        assert "+0" not in result

    def test_with_velocity_includes_per_day(self):
        """Passing velocity adds a per-day rate to the output.

        ``format_velocity_markup(200, velocity=200.0)`` must mention
        "/day" (or "day"); catches the velocity suffix being dropped.
        """
        result = rd.format_velocity_markup(200, velocity=200.0)
        assert "/day" in result or "day" in result

    def test_without_velocity_no_per_day(self):
        """Omitting velocity renders no per-day rate.

        ``format_velocity_markup(200)`` must not contain "/day"; catches
        a fabricated rate appearing without data.
        """
        result = rd.format_velocity_markup(200)
        assert "/day" not in result

    def test_large_number_uses_comma(self):
        """Large deltas are rendered with thousands separators.

        ``format_velocity_markup(10000)`` must contain "10,000"; catches
        unformatted large numbers hurting readability.
        """
        assert "10,000" in rd.format_velocity_markup(10000)

    def test_returns_string(self):
        """The function always returns a plain string.

        ``format_velocity_markup(100)`` must be a ``str`` (markup text,
        not a Rich object); catches the return type changing under callers
        that embed it in f-strings.
        """
        assert isinstance(rd.format_velocity_markup(100), str)

    def test_closing_tag_present(self):
        """The emitted Rich markup is balanced.

        The output for a positive delta must contain a closing tag ("[/");
        catches unbalanced markup leaking into rendered tables.
        """
        result = rd.format_velocity_markup(100)
        assert "[/" in result


# ─────────────────────────────────────────────
# print_header
# ─────────────────────────────────────────────

class TestPrintHeader:
    """Content checks for the run header line.

    Verifies the header names the mode (repos vs developers) and the
    look-back window, so users can tell at a glance what was queried.
    """

    def test_repos_mode_label_in_output(self, capsys):
        """Repos mode prints a 'Trending' label.

        With mode="repos" and since_days=1, captured stdout/stderr must
        contain "Trending" (case-insensitive); catches the repos header
        losing its label.
        """
        rd.print_header(since_days=1, mode="repos")
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "Trending" in combined or "trending" in combined.lower()

    def test_developers_mode_label_in_output(self, capsys):
        """Developers mode prints a 'Developer' label.

        With mode="developers" and since_days=7, the output must contain
        "Developer" (case-insensitive); catches the developers header
        losing its label.
        """
        rd.print_header(since_days=7, mode="developers")
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "Developer" in combined or "developer" in combined.lower()

    def test_day_count_appears_in_output(self, capsys):
        """The look-back window size appears in the header.

        With since_days=7, the output must contain "7"; catches the
        requested window not being echoed to the user.
        """
        rd.print_header(since_days=7, mode="repos")
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "7" in combined

    def test_singular_day_label(self, capsys):
        """A one-day window still mentions 'day'.

        With since_days=1, the output must contain "day" (lowercased);
        catches singular windows dropping the time-unit wording.
        """
        rd.print_header(since_days=1, mode="repos")
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "day" in combined.lower()

    def test_plural_days_label(self, capsys):
        """A multi-day window mentions 'day' too.

        With since_days=3, the output must contain "day" (lowercased);
        catches plural windows dropping the time-unit wording.
        """
        rd.print_header(since_days=3, mode="repos")
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "day" in combined.lower()


# ─────────────────────────────────────────────
# print_repo_table
# ─────────────────────────────────────────────

class TestPrintRepoTable:
    """Rendering and robustness checks for the repo table.

    Verifies repo fields (name, stars, language, description, date,
    rank) appear in captured output, that multiple repos and categories
    all render, and that malformed input — empty categories, None
    description/language, missing snapshots — never raises.
    """

    def test_full_name_appears_in_output(self, sample_repo, sample_snapshots):
        """The repo's full name is rendered.

        Rendering one repo under "Test Category" must include
        "owner/repo" in the captured output; catches the name column
        being dropped or mis-keyed.
        """
        output = _capture_console(
            rd.print_repo_table,
            {"Test Category": [sample_repo]},
            sample_snapshots,
        )
        assert "owner/repo" in output

    def test_star_count_appears_in_output(self, sample_repo, sample_snapshots):
        """The star count renders comma-formatted.

        15000 stars must appear as "15,000" in the output; catches the
        count being dropped or left unformatted.
        """
        output = _capture_console(
            rd.print_repo_table,
            {"Test Category": [sample_repo]},
            sample_snapshots,
        )
        assert "15,000" in output

    def test_language_appears_in_output(self, sample_repo, sample_snapshots):
        """The language column is rendered.

        "Python" must appear in the output; catches the language column
        being dropped.
        """
        output = _capture_console(
            rd.print_repo_table,
            {"Test Category": [sample_repo]},
            sample_snapshots,
        )
        assert "Python" in output

    def test_description_appears_in_output(self, sample_repo, sample_snapshots):
        """The description text is rendered.

        "A test repository for rich display" must appear in the output;
        catches descriptions being truncated away entirely.
        """
        output = _capture_console(
            rd.print_repo_table,
            {"Test Category": [sample_repo]},
            sample_snapshots,
        )
        assert "A test repository for rich display" in output

    def test_multiple_repos_all_appear(self, sample_repo, sample_snapshots):
        """Every repo in a category is rendered.

        With two repos ("owner/repo" and "other/project") in one category,
        both full names must appear; catches iteration stopping after the
        first row.
        """
        repo2 = dict(sample_repo)
        repo2["full_name"] = "other/project"
        repo2["id"] = 2
        output = _capture_console(
            rd.print_repo_table,
            {"Test Category": [sample_repo, repo2]},
            sample_snapshots,
        )
        assert "owner/repo" in output
        assert "other/project" in output

    def test_empty_category_does_not_raise(self, sample_snapshots):
        """An empty category list renders without raising.

        ``print_repo_table({"Empty": []}, ...)`` must complete; the test
        explicitly fails on any exception, catching crashes on empty
        categories (e.g. all results filtered out).
        """
        try:
            _capture_console(
                rd.print_repo_table,
                {"Empty": []},
                sample_snapshots,
            )
        except Exception as exc:
            pytest.fail(f"print_repo_table raised on empty category: {exc}")

    def test_multiple_categories_both_rendered(self, sample_repo, sample_snapshots):
        """Multiple categories each render their repos.

        With "Category A" and "Category B" each holding one repo, both
        "owner/repo" and "second/repo" must appear; catches only the
        first category being rendered.
        """
        repo2 = dict(sample_repo)
        repo2["full_name"] = "second/repo"
        repo2["id"] = 2
        output = _capture_console(
            rd.print_repo_table,
            {"Category A": [sample_repo], "Category B": [repo2]},
            sample_snapshots,
        )
        assert "owner/repo" in output
        assert "second/repo" in output

    def test_repo_with_no_description_does_not_raise(self, sample_repo, sample_snapshots):
        """A repo with description=None renders without raising.

        Setting description to None must not crash the table; the test
        fails explicitly on any exception, catching unguarded description
        access on real-world repos without descriptions.
        """
        sample_repo["description"] = None
        try:
            _capture_console(
                rd.print_repo_table,
                {"Test": [sample_repo]},
                sample_snapshots,
            )
        except Exception as exc:
            pytest.fail(f"Raised on None description: {exc}")

    def test_repo_with_no_language_does_not_raise(self, sample_repo, sample_snapshots):
        """A repo with language=None renders without raising.

        Setting language to None must not crash the table; catches
        unguarded language access on language-less repos.
        """
        sample_repo["language"] = None
        try:
            _capture_console(
                rd.print_repo_table,
                {"Test": [sample_repo]},
                sample_snapshots,
            )
        except Exception as exc:
            pytest.fail(f"Raised on None language: {exc}")

    def test_no_snapshot_does_not_raise(self, sample_repo):
        """An empty snapshots dict renders without raising.

        With {} snapshots (no velocity data for any repo), the table must
        still render; catches velocity lookups crashing on first run.
        """
        try:
            _capture_console(
                rd.print_repo_table,
                {"Test": [sample_repo]},
                {},
            )
        except Exception as exc:
            pytest.fail(f"Raised with empty snapshots: {exc}")

    def test_rank_numbers_in_output(self, sample_repo, sample_snapshots):
        """Rank numbers are rendered per row.

        With two repos in one category, "1" and "2" must both appear in
        the output; catches the rank column being dropped.
        """
        repo2 = dict(sample_repo)
        repo2["id"] = 2
        repo2["full_name"] = "other/repo"
        output = _capture_console(
            rd.print_repo_table,
            {"Test": [sample_repo, repo2]},
            sample_snapshots,
        )
        assert "1" in output
        assert "2" in output

    def test_updated_date_appears(self, sample_repo, sample_snapshots):
        """The updated date is rendered in the table.

        The fixture's updated_at "2026-06-01T00:00:00Z" must appear as
        "2026-06-01"; catches the activity date being dropped or left as
        a raw timestamp.
        """
        output = _capture_console(
            rd.print_repo_table,
            {"Test": [sample_repo]},
            sample_snapshots,
        )
        assert "2026-06-01" in output


# ─────────────────────────────────────────────
# print_developer_table
# ─────────────────────────────────────────────

class TestPrintDeveloperTable:
    """Rendering and robustness checks for the developer table.

    Verifies developer fields (login, name, followers, location, bio,
    repo count, rank) appear, the company "@" prefix is stripped, and
    None/empty inputs never raise.
    """

    def test_login_appears_in_output(self, sample_user):
        """The developer login is rendered.

        "octocat" must appear in the captured output; catches the login
        column being dropped.
        """
        output = _capture_console(rd.print_developer_table, [sample_user])
        assert "octocat" in output

    def test_name_appears_in_output(self, sample_user):
        """The display name is rendered.

        "The Octocat" must appear in the output; catches the name column
        being dropped.
        """
        output = _capture_console(rd.print_developer_table, [sample_user])
        assert "The Octocat" in output

    def test_follower_count_appears(self, sample_user):
        """The follower count renders comma-formatted.

        17000 followers must appear as "17,000"; catches the count being
        dropped or left unformatted.
        """
        output = _capture_console(rd.print_developer_table, [sample_user])
        assert "17,000" in output

    def test_location_appears(self, sample_user):
        """The location is rendered.

        "San Francisco" (the prefix of the fixture location) must appear;
        catches the location column being dropped.
        """
        output = _capture_console(rd.print_developer_table, [sample_user])
        assert "San Francisco" in output

    def test_bio_appears(self, sample_user):
        """The bio is rendered.

        The bio fragment "octopuses" must appear in the output; catches
        bios being dropped from the table.
        """
        output = _capture_console(rd.print_developer_table, [sample_user])
        assert "octopuses" in output

    def test_company_stripped_of_at_sign(self, sample_user):
        """The company renders without its leading '@'.

        Company "@GitHub" must appear as "GitHub" and the raw "@GitHub"
        must be absent; catches the "@" prefix leaking into the table.
        """
        output = _capture_console(rd.print_developer_table, [sample_user])
        assert "GitHub" in output
        # @ sign should be stripped from company
        assert "@GitHub" not in output

    def test_multiple_developers_all_appear(self, sample_user):
        """Every developer in the list is rendered.

        With "octocat" and "torvalds" both present in the output for a
        two-user list; catches iteration stopping after the first row.
        """
        user2 = dict(sample_user)
        user2["login"] = "torvalds"
        user2["name"] = "Linus Torvalds"
        output = _capture_console(rd.print_developer_table, [sample_user, user2])
        assert "octocat" in output
        assert "torvalds" in output

    def test_empty_list_does_not_raise(self):
        """An empty developer list renders without raising.

        ``print_developer_table([])`` must complete; the test fails
        explicitly on any exception, catching crashes on zero results.
        """
        try:
            _capture_console(rd.print_developer_table, [])
        except Exception as exc:
            pytest.fail(f"Raised on empty list: {exc}")

    def test_missing_bio_does_not_raise(self, sample_user):
        """A developer with bio=None renders without raising.

        Setting bio to None must not crash the table; catches unguarded
        bio access on users without bios.
        """
        sample_user["bio"] = None
        try:
            _capture_console(rd.print_developer_table, [sample_user])
        except Exception as exc:
            pytest.fail(f"Raised on None bio: {exc}")

    def test_missing_location_does_not_raise(self, sample_user):
        """A developer with location=None renders without raising.

        Setting location to None must not crash the table; catches
        unguarded location access.
        """
        sample_user["location"] = None
        try:
            _capture_console(rd.print_developer_table, [sample_user])
        except Exception as exc:
            pytest.fail(f"Raised on None location: {exc}")

    def test_missing_company_does_not_raise(self, sample_user):
        """A developer with company=None renders without raising.

        Setting company to None must not crash the table; catches the
        "@"-stripping logic crashing on a missing company.
        """
        sample_user["company"] = None
        try:
            _capture_console(rd.print_developer_table, [sample_user])
        except Exception as exc:
            pytest.fail(f"Raised on None company: {exc}")

    def test_rank_numbers_in_output(self, sample_user):
        """Rank numbers are rendered per row.

        With two developers, "1" and "2" must both appear; catches the
        rank column being dropped.
        """
        user2 = dict(sample_user)
        user2["login"] = "user2"
        output = _capture_console(rd.print_developer_table, [sample_user, user2])
        assert "1" in output
        assert "2" in output

    def test_repo_count_appears(self, sample_user):
        """The public repo count is rendered.

        public_repos 8 must appear in the output; catches the repo-count
        column being dropped.
        """
        output = _capture_console(rd.print_developer_table, [sample_user])
        assert "8" in output


# ─────────────────────────────────────────────
# make_ai_filter_progress
# ─────────────────────────────────────────────

class TestMakeAiFilterProgress:
    """Progress-bar factory for the AI filter phase.

    Verifies a usable rich Progress is returned when rich is available,
    and None (graceful degradation) when RICH_AVAILABLE is patched False.
    """

    def test_returns_non_none_when_rich_available(self):
        """With rich installed, the factory returns a progress object.

        ``make_ai_filter_progress()`` must not return None; catches the
        factory bailing out even though rich is available.
        """
        result = rd.make_ai_filter_progress()
        assert result is not None

    def test_returns_progress_instance(self):
        """The factory returns a rich.progress.Progress instance.

        The returned object must be an instance of ``Progress``; catches
        the factory returning an incompatible stand-in.
        """
        from rich.progress import Progress
        result = rd.make_ai_filter_progress()
        assert isinstance(result, Progress)

    def test_progress_is_usable_as_context_manager(self):
        """The Progress works as a context manager with a real task.

        Entering the context, adding a task (total=3) and advancing it
        must raise nothing; the test fails explicitly on any exception,
        catching lifecycle bugs that would crash the filter phase.
        """
        prog = rd.make_ai_filter_progress()
        try:
            with prog:
                task = prog.add_task("Testing...", total=3)
                prog.advance(task)
        except Exception as exc:
            pytest.fail(f"Progress context manager raised: {exc}")

    def test_returns_none_when_rich_unavailable(self, monkeypatch):
        """With RICH_AVAILABLE patched False, the factory returns None.

        Patching the flag on both module references must make
        ``make_ai_filter_progress()`` return None; catches callers
        receiving a Progress object in no-Rich mode (crash or hang).
        """
        from daily_github_pulse.display import rich as rd_rich

        monkeypatch.setattr(rd, "RICH_AVAILABLE", False)
        monkeypatch.setattr(rd_rich, "RICH_AVAILABLE", False)
        result = rd.make_ai_filter_progress()
        assert result is None


# ─────────────────────────────────────────────
# No-Rich fallback with ForgeRepo objects (B11)
# ─────────────────────────────────────────────

class TestNoRichForgeRepoFallback:
    """B11 regression: the plain-text fallback must handle ForgeRepo
    objects, not only legacy dicts.
    """

    @pytest.fixture()
    def forge_repo(self):
        """Provide a ForgeRepo for the no-Rich fallback tests.

        Returns:
            A gitlab ``ForgeRepo`` (group/project, 777 stars, Rust) —
            the object shape the fallback previously failed on.
        """
        from daily_github_pulse.forges.base import ForgeRepo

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

    def test_print_repo_table_forge_repo_does_not_raise(
        self, monkeypatch, forge_repo, capsys
    ):
        """No-Rich print_repo_table renders a ForgeRepo end to end.

        With RICH_AVAILABLE patched False, printing {"Cat": [forge_repo]}
        must not raise and stdout must contain "group/project", "777" and
        "Rust"; catches the fallback path crashing on ForgeRepo objects.
        """
        from daily_github_pulse.display import rich as rd_rich

        monkeypatch.setattr(rd_rich, "RICH_AVAILABLE", False)
        rd_rich.print_repo_table({"Cat": [forge_repo]}, {})
        out = capsys.readouterr().out
        assert "group/project" in out
        assert "777" in out
        assert "Rust" in out

    def test_print_repo_plain_handles_forge_repo(self, forge_repo, capsys):
        """_print_repo_plain renders a ForgeRepo's name and URL.

        Printing the fixture repo must include "group/project" and its
        gitlab URL, and must not contain a hardcoded "[GITEA]" label;
        catches the plain renderer reading dict-only keys or forging a
        fixed forge label.
        """
        from daily_github_pulse.display import rich as rd_rich

        rd_rich._print_repo_plain(forge_repo, 1, {})
        out = capsys.readouterr().out
        assert "[GITEA]" not in out  # sanity: gitlab label not hardcoded
        assert "group/project" in out
        assert "https://gitlab.com/group/project" in out

# ─────────────────────────────────────────────
# Round 7: header stream routing + narrow tables
# ─────────────────────────────────────────────

def _capture_console_width(func, width: int, *args, **kwargs) -> str:
    """Run a display function against an in-memory console of *width* columns.

    Like :func:`_capture_console` but parameterised on terminal width,
    so narrow- and wide-table paths can both be pinned.
    """
    from rich.console import Console

    buf = io.StringIO()
    con = Console(file=buf, highlight=False, no_color=True, width=width)
    original = rd.console
    rd.console = con
    try:
        func(*args, **kwargs)
    finally:
        rd.console = original
    return buf.getvalue()


class TestHeaderStreamRouting:
    """The header is decoration and must never touch stdout (round 7).

    ``daily-github-pulse -o json | jq`` has to see pure JSON on stdout
    even when rich is installed, so the header panel — and its plain
    fallback — write to stderr only.
    """

    def test_rich_header_goes_to_stderr_not_stdout(self, capsys):
        """The rich header panel prints on stderr; stdout stays empty."""
        rd.print_header(since_days=1, mode="repos")
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Trending" in captured.err

    def test_developers_header_goes_to_stderr_not_stdout(self, capsys):
        """The developers header also stays off stdout."""
        rd.print_header(since_days=7, mode="developers")
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Developer" in captured.err

    def test_plain_header_fallback_goes_to_stderr(self, monkeypatch, capsys):
        """Without rich, the plain header lines go to stderr too."""
        monkeypatch.setattr(rd, "RICH_AVAILABLE", False)
        rd.print_header(since_days=3, mode="developers")
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Developer" in captured.err


class TestNarrowTableLayout:
    """Tables must keep primary content readable at 80 columns (round 7).

    Fixed-width columns used to sum past 80 columns, so Rich squeezed
    Repository/Developer to zero width. Below NARROW_TABLE_WIDTH the
    secondary columns are dropped instead; at wide widths everything
    renders as before.
    """

    def test_repo_table_narrow_keeps_names_drops_secondary(self, sample_repo, sample_snapshots):
        """At width 80 the repo name renders; Lang/Description are dropped."""
        out = _capture_console_width(
            rd.print_repo_table, 80, {"C": [sample_repo]}, sample_snapshots
        )
        assert "owner/repo" in out
        assert "Δ Stars" in out  # signature metric survives
        assert "Lang" not in out
        assert "Description" not in out

    def test_repo_table_wide_keeps_every_column(self, sample_repo, sample_snapshots):
        """At width 200 every column, including Lang and Description."""
        out = _capture_console_width(
            rd.print_repo_table, 200, {"C": [sample_repo]}, sample_snapshots
        )
        for expected in ("owner/repo", "15,000", "Python", "Δ Stars", "Forks", "Lang", "Description"):
            assert expected in out, f"wide table missing {expected!r}"

    def test_developer_table_narrow_keeps_logins(self):
        """At width 80 the login renders; Company/Location/Bio are dropped."""
        user = {
            "login": "octocat", "name": "The Octocat", "company": "@GitHub",
            "location": "San Francisco", "bio": "A mysterious developer.",
            "public_repos": 8, "followers": 17000, "following": 9,
            "html_url": "https://github.com/octocat",
        }
        out = _capture_console_width(rd.print_developer_table, 80, [user])
        assert "octocat" in out
        assert "17,000" in out
        assert "Company" not in out
        assert "Bio" not in out

    def test_developer_table_wide_keeps_every_column(self):
        """At width 200 Company/Location/Bio render again."""
        user = {
            "login": "octocat", "name": "The Octocat", "company": "@GitHub",
            "location": "San Francisco", "bio": "A mysterious developer.",
            "public_repos": 8, "followers": 17000, "following": 9,
            "html_url": "https://github.com/octocat",
        }
        out = _capture_console_width(rd.print_developer_table, 200, [user])
        for expected in ("octocat", "GitHub", "San Francisco", "mysterious", "Company", "Location", "Bio"):
            assert expected in out, f"wide dev table missing {expected!r}"

    def test_rank_1000_not_truncated(self, sample_repo, sample_snapshots):
        """The # column has no fixed width, so rank 1000 renders fully."""
        repos = [dict(sample_repo) for _ in range(1000)]
        out = _capture_console_width(rd.print_repo_table, 200, {"C": repos}, {})
        assert "1000" in out
