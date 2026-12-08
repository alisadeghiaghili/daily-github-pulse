"""
rich.py  —  Beautiful terminal output for daily-github-pulse

Drop-in replacement for the plain-text format_* functions in
:mod:`daily_github_pulse.display.plain`. All public functions mirror the
originals but render with Rich. Every public entry point degrades
gracefully when the ``rich`` package is not importable: the module-level
:data:`RICH_AVAILABLE` flag tells callers (e.g. ``daily_github_pulse.cli``)
which backend to use, and the table printers additionally fall back to
plain-text rendering internally.

Both legacy GitHub dicts and normalized ``ForgeRepo`` / ``ForgeUser``
objects are supported; when any forge-typed item is present, an extra
``Forge`` column is added to the tables.

Public API
──────────
  print_repo_table(repos_by_category, snapshots)    → replaces loop in main()
  print_developer_table(developers)                 → replaces loop in main()
  print_header(since_days, mode)                    → decorative header
  format_velocity_markup(delta, velocity)           → rich markup string
  make_ai_filter_progress()                         → Progress context manager

Module-level state:
  RICH_AVAILABLE: ``True`` when ``rich`` imported successfully, else
                  ``False`` (the module remains importable either way).
  console:        Shared :class:`rich.console.Console` instance (stdout,
                  for result tables), or ``None`` when Rich is unavailable.
  header_console: Console writing to **stderr** — the run header is
                  decoration, kept off stdout so ``-o json | jq`` sees
                  JSON only. ``None`` when Rich is unavailable.
  NARROW_TABLE_WIDTH: Terminal width (columns) below which tables drop
                  secondary columns instead of squeezing primary ones.

Requires: pip install rich
"""

from __future__ import annotations

import sys
from typing import Any

try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn
    from rich.rule import Rule
    from rich.table import Table
    from rich.text import Text
    RICH_AVAILABLE = True
except ImportError:  # pragma: no cover
    RICH_AVAILABLE = False


console = Console() if RICH_AVAILABLE else None  # type: ignore[assignment]
# Decorative output (the run header) goes to stderr so that machine-readable
# stdout (-o json / -o csv, ``-o json | jq``) stays parseable even when rich
# is installed.  Tables are the actual result payload and stay on stdout.
header_console = Console(stderr=True) if RICH_AVAILABLE else None  # type: ignore[assignment]

# Below this many terminal columns the tables drop secondary columns
# (Forks/Lang/Description for repos, Company/Location/Bio for developers)
# instead of letting Rich squeeze the primary content columns to zero width.
NARROW_TABLE_WIDTH = 110


# ──────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ──────────────────────────────────────────────────────────────────────────────

def _star_delta_text(delta: int | None, velocity: float | None) -> "Text":
    """
    Build a Rich Text object for the star-delta / velocity badge.

    Composes the coloured ``Δ`` cell used in the repository table. When
    *delta* is ``None`` (first run — no previous snapshot) a dim yellow
    ``— first run`` placeholder is returned. Otherwise the delta is
    thousands-separated with a ``+`` prepended only for positive values
    (negative values carry their own ``-``), and when *velocity* is not
    ``None`` the ``~N/day`` rate is appended to the same Text in bold.

    Colour logic:
        green  → positive delta
        red    → negative delta
        yellow → zero or no data

    Args:
        delta: Stars gained since the previous snapshot, or ``None``
            when no snapshot exists for this repository.
        velocity: Stars per day, or ``None`` when not computable.

    Returns:
        A :class:`rich.text.Text` ready to be added as a table cell.

    Notes:
        ``Text`` is imported inside the function body so that this module
        can still be imported when ``rich`` is absent (the original
        comment's rationale); the function itself still requires ``rich``
        at call time and is only reached on the Rich code path.
    """
    from rich.text import Text  # local import so module loads even without rich

    if delta is None:
        return Text("— first run", style="dim yellow")

    sign = "+" if delta > 0 else ""
    colour = "green" if delta > 0 else ("red" if delta < 0 else "yellow")
    badge = Text(f"{sign}{delta:,} ⭐", style=colour)

    if velocity is not None:
        badge.append(f"  ~{velocity:,}/day", style=f"bold {colour}")

    return badge


def _language_style(lang: str | None) -> str:
    """
    Map common language names to a Rich colour.

    Looks *lang* up in a fixed palette of 16 popular languages (Python,
    JavaScript, TypeScript, Rust, Go, C, C++, Java, Kotlin, Swift, Ruby,
    PHP, Shell, Dockerfile, HTML, CSS — case-sensitive exact match) and
    returns the corresponding Rich style name used to colour the ``Lang``
    column of the repository table.

    Args:
        lang: Primary language name from the repo payload, or ``None``.

    Returns:
        A Rich style name; ``"white"`` for ``None`` and for any language
        not present in the palette.

    Example:
        >>> _language_style("Python")
        'yellow'
        >>> _language_style("Brainfuck")
        'white'
    """
    palette = {
        "Python": "yellow",
        "JavaScript": "bright_yellow",
        "TypeScript": "blue",
        "Rust": "red",
        "Go": "cyan",
        "C": "white",
        "C++": "bright_white",
        "Java": "bright_red",
        "Kotlin": "magenta",
        "Swift": "bright_magenta",
        "Ruby": "red",
        "PHP": "blue",
        "Shell": "green",
        "Dockerfile": "bright_cyan",
        "HTML": "bright_red",
        "CSS": "bright_blue",
    }
    return palette.get(lang or "", "white")


# ──────────────────────────────────────────────────────────────────────────────
# Public: markup helper (backwards-compatible with plain-text path)
# ──────────────────────────────────────────────────────────────────────────────

def format_velocity_markup(delta: int | None, velocity: float | None = None) -> str:
    """
    Return a Rich markup string for star delta + velocity.

    Suitable for embedding inside ``[rich markup]`` strings. Mirrors the
    colour logic of :func:`_star_delta_text` (green for positive, red for
    negative, yellow for zero) and emits a dim yellow ``— first run``
    placeholder when *delta* is ``None``. When *velocity* is given, the
    ``~N/day`` rate is appended inside the same colour span.

    This is the plain-string counterpart used by callers that build
    their own markup rather than Rich ``Text`` objects; unlike
    :func:`_star_delta_text` it never touches the ``rich`` runtime, so it
    is safe to call even when Rich is unavailable (the returned markup
    simply will not be rendered by a non-Rich console).

    Args:
        delta: Stars gained since the previous snapshot, or ``None``
            when no snapshot exists for this repository.
        velocity: Stars gained per day, or ``None`` to omit the rate.

    Returns:
        A Rich markup string (without surrounding markup tags added by
        the caller).

    Examples:
        >>> format_velocity_markup(None)
        '[dim yellow]— first run[/dim yellow]'
        >>> format_velocity_markup(500, 71.4)
        '[green]+500 ⭐  ~71.4/day[/green]'
    """
    if delta is None:
        return "[dim yellow]— first run[/dim yellow]"
    sign = "+" if delta > 0 else ""
    colour = "green" if delta > 0 else ("red" if delta < 0 else "yellow")
    base = f"[{colour}]{sign}{delta:,} ⭐"
    if velocity is not None:
        base += f"  ~{velocity:,}/day"
    return base + f"[/{colour}]"


# ──────────────────────────────────────────────────────────────────────────────
# Public: header
# ──────────────────────────────────────────────────────────────────────────────

def print_header(since_days: int, mode: str = "repos", wildcard: bool = False) -> None:
    """
    Print a decorative header panel.

    Shows the run title (``Trending Developers`` when *mode* is
    ``"developers"``, otherwise ``Trending Repositories``), the look-back
    window in days (with correct ``day``/``days`` pluralisation), the
    package version (read lazily from ``daily_github_pulse.VERSION`` at
    call time), and the GitHub authentication state derived from the
    ``GITHUB_TOKEN`` environment variable — ``Authenticated`` or a
    warning about the 10 req/min unauthenticated search limit. When
    *wildcard* is true, an extra ``Wildcard enabled`` hint is appended.

    Two rendering paths:

    * Rich available: a cyan ``DOUBLE_EDGE`` :class:`rich.panel.Panel`
      containing the markup lines above, rendered to
      :data:`header_console` (stderr).
    * Rich unavailable: plain ``print`` lines reproducing the same
      information (this restores the v2.x session header, including the
      ``Wildcard : enabled`` line), also on stderr.

    The header is decoration, not result data: it always goes to
    **stderr** so ``-o json`` / ``-o csv`` stdout stays machine-readable
    (``daily-github-pulse -o json | jq`` must see JSON only).

    Args:
        since_days: Look-back window in days used for trending search.
        mode:       ``"repos"`` or ``"developers"``; any other value
                    renders the repositories title.
        wildcard:   When True, marks wildcard search as enabled in the
                    header (both Rich and plain-text paths).

    Returns:
        ``None`` — output is printed to stderr.

    Notes:
        If ``RICH_AVAILABLE`` is true but ``header_console`` is
        ``None`` (an invariant that should never hold), the function
        returns without printing anything.

    Example:
        >>> print_header(7, mode="repos", wildcard=True)
    """
    from daily_github_pulse import VERSION
    import os as _os

    label = "Trending Developers" if mode == "developers" else "Trending Repositories"
    day_str = f"{since_days} day{'s' if since_days != 1 else ''}"

    if not RICH_AVAILABLE:
        print(f"\n🔍  {label}  (last {day_str})", file=sys.stderr)
        auth = "Authenticated" if _os.getenv("GITHUB_TOKEN") else "Unauthenticated (GitHub search: 10 req/min)"
        print(f"  Auth     : {auth}", file=sys.stderr)
        if wildcard:
            print("  Wildcard : enabled", file=sys.stderr)
        print(file=sys.stderr)
        return

    if header_console is None:  # invariant: RICH_AVAILABLE implies a console
        return

    info_lines = [
        f"[bold cyan]🔍  {label}[/bold cyan]  "
        f"[dim]— last {day_str}[/dim]",
        f"[dim]v{VERSION}  ·  "
        + ("[green]Authenticated[/green]" if _os.getenv("GITHUB_TOKEN") else "[yellow]Unauthenticated (GitHub search: 10 req/min)[/yellow]")
        + ("  ·  [cyan]Wildcard enabled[/cyan]" if wildcard else ""),
    ]
    header_console.print()
    header_console.print(
        Panel(
            "\n".join(info_lines),
            box=box.DOUBLE_EDGE,
            border_style="cyan",
            expand=False,
        )
    )
    header_console.print()


# ──────────────────────────────────────────────────────────────────────────────
# Public: repository display
# ──────────────────────────────────────────────────────────────────────────────

def print_repo_table(repos_by_category: dict, snapshots: dict) -> None:
    """
    Render all categories of repositories as Rich tables.

    One table per category of *repos_by_category*, preceded by a magenta
    ``Rule`` titled ``CATEGORY  (N results)``. Columns:

        #  |  Forge  |  Repository  |  Stars  |  Δ Stars  |  Forks  |  Lang  |  Description

    On terminals narrower than :data:`NARROW_TABLE_WIDTH` (110 columns —
    the classic 80-column default and piped output) the Forks, Lang and
    Description columns are omitted so Repository and Δ Stars keep a
    readable width instead of being squeezed to zero.

    The ``Forge`` column is added only when at least one item in the
    category is a :class:`~daily_github_pulse.forges.base.ForgeRepo`;
    forge labels are colour-coded (GitHub white, GitLab red, Gitea green,
    Bitbucket blue). The Repository cell shows the clickable ``full_name``
    (Rich ``link`` style to the repo URL) over a dim ``created → updated``
    date line; Δ Stars is the coloured delta/velocity badge from
    :func:`_star_delta_text`; Lang is coloured via :func:`_language_style`;
    Description is truncated to 120 characters (``No description`` when
    empty). Both legacy GitHub dicts (keys ``full_name``,
    ``stargazers_count``, ``forks_count``, ``language``, ``description``,
    ``created_at``, ``updated_at``, ``html_url``) and ``ForgeRepo``
    objects are supported; dict rows that lack a required key raise
    ``KeyError``.

    Graceful degradation: when ``RICH_AVAILABLE`` is false (or the shared
    ``console`` is ``None``, which should not happen), the function falls
    back to plain-text output — per-category headers plus blocks from
    :func:`daily_github_pulse.display.rich._print_repo_plain`.

    Args:
        repos_by_category: Mapping of category name → list of repos, as
            produced by ``ForgeClient.search_repos()`` (legacy/GitHub
            path) or the CLI's multi-forge search (which wraps the merged
            list as ``{"All Forges": [...]}``).
        snapshots:         Loaded snapshot data from ``load_snapshots()``,
            used to compute star deltas and daily velocity.

    Returns:
        ``None`` — output is printed to the terminal.

    Example:
        >>> print_repo_table({"All Forges": repos}, load_snapshots())  # doctest: +SKIP
    """
    if not RICH_AVAILABLE:
        # Graceful degradation: plain text
        for category, repos in repos_by_category.items():
            print(f"\n{'─' * 70}")
            print(f"  {category.upper()}  ({len(repos)} results)")
            print(f"{'─' * 70}\n")
            if not repos:
                print("  (no results)\n")
                continue
            for i, repo in enumerate(repos, start=1):
                _print_repo_plain(repo, i, snapshots)
        return

    if console is None:  # invariant: RICH_AVAILABLE implies a console
        return

    from daily_github_pulse.core.velocity import star_delta, daily_velocity
    from daily_github_pulse.forges.base import ForgeRepo as _ForgeRepo

    # Forge color map
    _forge_colors = {
        "github": "bright_white",
        "gitlab": "red",
        "gitea": "green",
        "bitbucket": "blue",
    }

    for category, repos in repos_by_category.items():
        console.print(Rule(f"[bold magenta]{category.upper()}  ({len(repos)} results)[/bold magenta]"))
        console.print()

        if not repos:
            console.print("  [dim](no results)[/dim]\n")
            continue

        # Determine if we have multi-forge repos
        has_forge = any(isinstance(r, _ForgeRepo) for r in repos)

        # Narrow terminals get a reduced column set: fixed-width columns
        # used to sum past 80 columns and Rich squeezed Repository /
        # Description to zero width, hiding the actual content. Secondary
        # columns are dropped below NARROW_TABLE_WIDTH instead.
        narrow = (console.width or 80) < NARROW_TABLE_WIDTH

        table = Table(
            box=box.ROUNDED,
            border_style="grey50",
            header_style="bold bright_white on grey23",
            show_lines=True,
            expand=True,
        )

        table.add_column("#",           style="dim",          justify="right", no_wrap=True)
        if has_forge:
            table.add_column("Forge",      style="bold",        width=9,  no_wrap=True)
        table.add_column("Repository",  style="bold cyan",    ratio=3 if not narrow else 1, min_width=16, no_wrap=False)
        table.add_column("Stars",        style="bright_white", width=9,  justify="right", no_wrap=True)
        table.add_column("Δ Stars",      justify="right",     no_wrap=True)
        if not narrow:
            table.add_column("Forks",        style="bright_white", width=8,  justify="right", no_wrap=True)
            table.add_column("Lang",         width=12,             no_wrap=True)
            table.add_column("Description",  ratio=2, min_width=20, no_wrap=False)

        for i, repo in enumerate(repos, start=1):
            if isinstance(repo, _ForgeRepo):
                # ForgeRepo object
                delta    = star_delta(repo, snapshots)
                velocity = daily_velocity(repo, snapshots)
                lang     = repo.language or "N/A"
                desc     = (repo.description or "No description")[:120]
                created  = repo.created_at[:10]
                updated  = repo.updated_at[:10]
                forge    = repo.forge
                full_name = repo.full_name
                stars = repo.stars
                forks = repo.forks
                url = repo.url
            else:
                # Legacy dict
                delta    = star_delta(repo, snapshots)
                velocity = daily_velocity(repo, snapshots)
                lang     = repo.get("language") or "N/A"
                desc     = (repo.get("description") or "No description")[:120]
                created  = repo["created_at"][:10]
                updated  = repo["updated_at"][:10]
                forge    = None
                full_name = repo["full_name"]
                stars = repo["stargazers_count"]
                forks = repo["forks_count"]
                url = repo["html_url"]

            # Repository cell: name + URL + dates
            repo_text = Text()
            repo_text.append(full_name, style="bold cyan link " + url)
            repo_text.append(f"\n{created} → {updated}", style="dim")

            # Language cell with colour
            lang_text = Text(lang, style=_language_style(lang))

            row: list[Any] = [str(i)]
            if has_forge:
                forge_label = forge.upper() if forge else ""
                forge_color = _forge_colors.get(forge or "", "white")
                row.append(Text(forge_label, style=f"bold {forge_color}"))
            row.extend([
                repo_text,
                f"{stars:,}",
                _star_delta_text(delta, velocity),
            ])
            if not narrow:
                row.extend([
                    f"{forks:,}",
                    lang_text,
                    desc,
                ])
            table.add_row(*row)

        console.print(table)
        console.print()


def _print_repo_plain(repo, rank: int, snapshots: dict) -> None:
    """
    Minimal plain-text fallback for a single repo (no Rich).

    Prints a 70-character ``=`` rule block containing the rank, full
    name, star/fork/language counts, the velocity badge from
    :func:`daily_github_pulse.display.plain.format_velocity` (computed
    via ``star_delta`` / ``daily_velocity`` against *snapshots*),
    creation/update dates (``YYYY-MM-DD`` prefixes), the description
    truncated to 80 characters (``No description`` when empty), and the
    repo URL. Accepts both ``ForgeRepo`` objects (attribute access) and
    legacy GitHub dicts (``full_name``, ``stargazers_count``,
    ``forks_count``, ``created_at``, ``updated_at``, ``html_url`` keys;
    ``language``/``description`` optional) — a dict missing a required
    key raises ``KeyError``.

    Used only from :func:`print_repo_table` when ``rich`` is not
    installed; note it does not show a ``[FORGE]`` label even for
    ``ForgeRepo`` inputs.

    Args:
        repo:      ``ForgeRepo`` or legacy GitHub repo dict.
        rank:      1-based position in the category, printed as ``#rank``.
        snapshots: Snapshot history for delta/velocity computation.

    Returns:
        ``None`` — the block is printed to stdout.
    """
    from daily_github_pulse.core.velocity import daily_velocity, star_delta
    from daily_github_pulse.display.plain import format_velocity
    from daily_github_pulse.forges.base import ForgeRepo as _ForgeRepo

    delta = star_delta(repo, snapshots)
    velocity = daily_velocity(repo, snapshots)

    if isinstance(repo, _ForgeRepo):
        full_name = repo.full_name
        stars = repo.stars
        forks = repo.forks
        lang = repo.language or "N/A"
        desc = (repo.description or "No description")[:80]
        created = repo.created_at[:10]
        updated = repo.updated_at[:10]
        url = repo.url
    else:
        full_name = repo["full_name"]
        stars = repo["stargazers_count"]
        forks = repo["forks_count"]
        lang = repo.get("language") or "N/A"
        desc = (repo.get("description") or "No description")[:80]
        created = repo["created_at"][:10]
        updated = repo["updated_at"][:10]
        url = repo["html_url"]

    print(
        f"{'=' * 70}\n"
        f"#{rank}  {full_name}\n"
        f"    Stars: {stars:,}  "
        f"Forks: {forks:,}  "
        f"Lang: {lang}\n"
        f"{format_velocity(delta, velocity)}\n"
        f"    Created: {created}  |  Updated: {updated}\n"
        f"    {desc}\n"
        f"    {url}\n"
    )


# ──────────────────────────────────────────────────────────────────────────────
# Public: developer display
# ──────────────────────────────────────────────────────────────────────────────

def print_developer_table(developers: list[Any]) -> None:
    """
    Render trending developers as a Rich table.

    Prints a magenta ``TRENDING DEVELOPERS`` rule, then one rounded
    table. Columns:

        #  |  Forge  |  Developer  |  Followers  |  Repos  |  Company  |  Location  |  Bio

    On terminals narrower than :data:`NARROW_TABLE_WIDTH` (110 columns)
    the Company, Location and Bio columns are omitted so the Developer
    column keeps a readable width.

    The ``Forge`` column appears only when at least one item is a
    :class:`~daily_github_pulse.forges.base.ForgeUser`; forge labels use
    the same colour map as :func:`print_repo_table`. The Developer cell
    shows the clickable login (Rich ``link`` style to the profile URL)
    followed by the display name in dim text when present. Company
    renders as ``—`` when empty (leading ``@`` stripped), location as
    ``N/A`` when missing, and the bio is truncated to 100 characters
    (``No bio`` when empty). Both legacy GitHub user dicts and
    ``ForgeUser`` objects are supported; for dicts, numeric fields
    default to ``0`` via ``.get``.

    Graceful degradation: when ``rich`` is unavailable, each developer is
    printed with :func:`daily_github_pulse.display.plain.format_forge_user`
    (``ForgeUser``) or :func:`daily_github_pulse.display.plain.format_developer`
    (dict). An empty *developers* list prints ``(no results)`` on the
    Rich path.

    Args:
        developers: List of ``ForgeUser`` objects or legacy GitHub user
            dicts, e.g. the output of the CLI's multi-forge developer
            search (``search_multi_forge_developers``).

    Returns:
        ``None`` — output is printed to the terminal.

    Example:
        >>> print_developer_table(developers)  # doctest: +SKIP
    """
    if not RICH_AVAILABLE:
        from daily_github_pulse.display.plain import format_developer, format_forge_user
        from daily_github_pulse.forges.base import ForgeUser as _ForgeUser

        for i, user in enumerate(developers, start=1):
            if isinstance(user, _ForgeUser):
                print(format_forge_user(user, i))
            else:
                print(format_developer(user, i))
        return

    if console is None:  # invariant: RICH_AVAILABLE implies a console
        return

    from daily_github_pulse.forges.base import ForgeUser as _ForgeUser

    # Forge color map
    _forge_colors = {
        "github": "bright_white",
        "gitlab": "red",
        "gitea": "green",
        "bitbucket": "blue",
    }

    console.print(Rule("[bold magenta]TRENDING DEVELOPERS[/bold magenta]"))
    console.print()

    if not developers:
        console.print("  [dim](no results)[/dim]\n")
        return

    # Determine if we have multi-forge users
    has_forge = any(isinstance(u, _ForgeUser) for u in developers)

    # Narrow terminals get a reduced column set (see print_repo_table):
    # the fixed-width columns used to sum past 80 columns and squeeze
    # Developer to zero width.
    narrow = (console.width or 80) < NARROW_TABLE_WIDTH

    table = Table(
        box=box.ROUNDED,
        border_style="grey50",
        header_style="bold bright_white on grey23",
        show_lines=True,
        expand=True,
    )

    table.add_column("#",          style="dim",           justify="right", no_wrap=True)
    if has_forge:
        table.add_column("Forge",     style="bold",        width=9,  no_wrap=True)
    table.add_column("Developer",  style="bold green",    ratio=2 if not narrow else 1, min_width=14, no_wrap=False)
    table.add_column("Followers",  style="bright_white",  width=10, justify="right", no_wrap=True)
    table.add_column("Repos",      style="bright_white",  width=7,  justify="right", no_wrap=True)
    if not narrow:
        table.add_column("Company",    width=16,              no_wrap=True)
        table.add_column("Location",   width=16,              no_wrap=True)
        table.add_column("Bio",        ratio=2, min_width=20,  no_wrap=False)

    for i, user in enumerate(developers, start=1):
        if isinstance(user, _ForgeUser):
            # ForgeUser object
            login    = user.login
            name     = user.name or ""
            company  = (user.company or "").strip().lstrip("@")
            location = user.location or "N/A"
            bio      = (user.bio or "No bio")[:100]
            url      = user.url
            forge    = user.forge
            followers = user.followers
            repos_count = user.public_repos
        else:
            # Legacy dict
            login    = user.get("login") or ""
            name     = user.get("name") or ""
            company  = (user.get("company") or "").strip().lstrip("@")
            location = user.get("location") or "N/A"
            bio      = (user.get("bio") or "No bio")[:100]
            url      = user.get("html_url") or ""
            forge    = None
            followers = user.get("followers", 0)
            repos_count = user.get("public_repos", 0)

        # Developer cell: login + real name + URL
        dev_text = Text()
        dev_text.append(login, style="bold green link " + url)
        if name:
            dev_text.append(f"  {name}", style="dim")

        row: list[Any] = [str(i)]
        if has_forge:
            forge_label = forge.upper() if forge else ""
            forge_color = _forge_colors.get(forge or "", "white")
            row.append(Text(forge_label, style=f"bold {forge_color}"))
        row.extend([
            dev_text,
            f"{followers:,}",
            f"{repos_count:,}",
        ])
        if not narrow:
            row.extend([
                company or "—",
                location,
                bio,
            ])
        table.add_row(*row)

    console.print(table)
    console.print()


# ──────────────────────────────────────────────────────────────────────────────
# Public: AI filter progress
# ──────────────────────────────────────────────────────────────────────────────

def make_ai_filter_progress() -> "Progress | None":
    """
    Return a Rich Progress context manager for AI filtering, or None.

    Builds a transient :class:`rich.progress.Progress` bound to the
    module-level ``console``, composed of a spinner, the task description,
    a bar, and a right-aligned percentage column. Callers add tasks and
    advance them while the LLM relevance filter processes repositories.

    Returns ``None`` when ``rich`` is not installed, so callers can guard
    with ``if progress is not None:`` (or use ``contextlib.nullcontext``)
    and skip progress reporting entirely.

    Returns:
        A configured :class:`rich.progress.Progress` instance, or ``None``
        when Rich is unavailable.

    Usage::

        with make_ai_filter_progress() as progress:
            task = progress.add_task("Filtering...", total=total_repos)
            for repo in repos:
                ...process...
                progress.advance(task)

    Notes:
        ``transient=True`` clears the display when the context manager
        exits, so completed progress bars do not clutter the final output.

        The CLI does not currently use this helper: ``apply_ai_filter``
        reports progress as per-repo ``✓``/``✗`` lines on stderr (which
        also keeps stdout machine-readable for ``-o json``). The function
        remains public API for library callers.
    """
    if not RICH_AVAILABLE:
        return None  # type: ignore[return-value]
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        console=console,
        transient=True,
    )
