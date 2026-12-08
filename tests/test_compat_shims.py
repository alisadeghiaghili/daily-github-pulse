"""
tests/test_compat_shims.py — the root compatibility surface must stay
identity-equal to the canonical package.

The shims (root ``forges/``, ``rich_display.py``, the
``github_repo_of_the_day`` façade) exist only for backward compatibility.
These tests are deliberately thin: if any re-export drifts from the
package, they fail. When the shims are retired (planned for v4.0.0),
delete this file together with them.

Mocking strategy: only ``daily_github_pulse.cli.main`` is patched (to
observe that ``python -m`` routes to it); everything else asserts object
identity between shim and package, so no network access is required.

R6-10 / original D7.

Run:
    pytest tests/test_compat_shims.py -v
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class TestRootForgesShim:
    """Identity checks for the root ``forges`` compatibility shim.

    Old code imported ``forges`` from the project root; these tests pin
    that the shim re-exports the package's registry, client, and model
    objects by identity so state never diverges between the two paths.
    """

    def test_registry_reexports_are_identical(self):
        """Registry-level names are identity-equal across shim and package.

        For DEFAULT_FORGE, FORGE_REGISTRY, get_forge, list_forges and
        register_forge, ``forges.X is daily_github_pulse.forges.X`` must
        hold; catches the shim binding a copy (mutable registry drift).
        """
        import forges
        from daily_github_pulse import forges as pkg

        for name in (
            "DEFAULT_FORGE",
            "FORGE_REGISTRY",
            "get_forge",
            "list_forges",
            "register_forge",
        ):
            assert getattr(forges, name) is getattr(pkg, name), name

    def test_client_and_model_reexports(self):
        """Client and model classes re-exported identically by the shim.

        ForgeClient, ForgeRepo, ForgeUser and the four forge clients on the
        root ``forges`` shim must be the identical classes defined in
        ``daily_github_pulse.forges``; catches isinstance() checks failing
        across the two import paths.
        """
        import forges
        from daily_github_pulse.forges import base, bitbucket, github, gitlab, gitea

        assert forges.ForgeClient is base.ForgeClient
        assert forges.ForgeRepo is base.ForgeRepo
        assert forges.ForgeUser is base.ForgeUser
        assert forges.GitHubClient is github.GitHubClient
        assert forges.GitLabClient is gitlab.GitLabClient
        assert forges.GiteaClient is gitea.GiteaClient
        assert forges.BitbucketClient is bitbucket.BitbucketClient


class TestRichDisplayShim:
    """Identity checks for the root ``rich_display`` compatibility shim.

    Verifies the display surface re-exported at the project root is the
    very same module content as ``daily_github_pulse.display.rich``.
    """

    def test_reexports_are_identical(self):
        """Display names on the shim are identity-equal to the package.

        RICH_AVAILABLE, console, format_velocity_markup,
        make_ai_filter_progress, print_developer_table, print_header and
        print_repo_table must be the identical objects from
        ``daily_github_pulse.display.rich``; catches drift where root and
        package renderers diverge.
        """
        import rich_display
        from daily_github_pulse.display import rich

        for name in (
            "RICH_AVAILABLE",
            "console",
            "format_velocity_markup",
            "make_ai_filter_progress",
            "print_developer_table",
            "print_header",
            "print_repo_table",
        ):
            assert getattr(rich_display, name) is getattr(rich, name), name


class TestLegacyFacade:
    """Backward-compatibility checks for the ``github_repo_of_the_day`` façade.

    The façade must re-export the canonical functions by identity and keep
    its own GitHub-only helpers until the planned v4.0.0 removal.
    """

    def test_reexports_are_identical(self):
        """Every legacy re-export is identity-equal to the package member.

        VERSION and the velocity/boolean/period/export/plain/ai-filter
        functions on the façade must be the identical objects from
        ``daily_github_pulse``; catches the façade wrapping or copying
        functions so behaviour and state diverge.
        """
        import github_repo_of_the_day as legacy
        from daily_github_pulse import VERSION
        from daily_github_pulse.ai import filter as ai_filter
        from daily_github_pulse.core import boolean, export, periods, velocity
        from daily_github_pulse.display import plain

        assert legacy.VERSION == VERSION
        assert legacy.star_delta is velocity.star_delta
        assert legacy.daily_velocity is velocity.daily_velocity
        assert legacy.load_snapshots is velocity.load_snapshots
        assert legacy.save_snapshots is velocity.save_snapshots
        assert legacy.parse_boolean_query is boolean.parse_boolean_query
        assert legacy.build_keyword_qualifier is boolean.build_keyword_qualifier
        assert legacy.apply_wildcards_to_keywords is boolean.apply_wildcards_to_keywords
        assert legacy.resolve_period is periods.resolve_period
        assert legacy.export_csv is export.export_csv
        assert legacy.export_json is export.export_json
        assert legacy.write_output is export.write_output
        assert legacy.build_export_row is export.build_export_row
        assert legacy.format_repo is plain.format_repo
        assert legacy.format_velocity is plain.format_velocity
        assert legacy.apply_ai_filter is ai_filter.apply_ai_filter
        assert legacy.is_repo_relevant is ai_filter.is_repo_relevant
        assert legacy.load_ai_filter_config is ai_filter.load_ai_filter_config

    def test_facade_own_github_helpers_remain(self):
        """The façade's own GitHub helpers stay callable public surface.

        search_trending_repos, search_trending_developers, get_headers and
        main must still exist and be callable on the façade; catches them
        being removed early (breaking old scripts before v4.0.0).
        """
        import github_repo_of_the_day as legacy

        # GitHub-only helpers owned by the façade (raw-dict returns) are
        # part of its public surface and must stay until the v4 removal.
        for name in (
            "search_trending_repos",
            "search_trending_developers",
            "get_headers",
            "main",
        ):
            assert callable(getattr(legacy, name)), name


class TestEntryPoints:
    """Package entry-point wiring.

    Verifies that running the package as a module routes execution to the
    CLI's main(), the single entry point users invoke.
    """

    def test_python_dash_m_routes_to_cli_main(self):
        """``python -m daily_github_pulse`` calls cli.main() exactly once.

        Running the package via runpy as __main__ (with cli.main patched to
        record calls) must append exactly one call; catches __main__ no
        longer invoking the CLI entry point.
        """
        calls: list[int] = []
        with patch(
            "daily_github_pulse.cli.main", side_effect=lambda: calls.append(1)
        ):
            runpy.run_module("daily_github_pulse", run_name="__main__")
        assert calls == [1]