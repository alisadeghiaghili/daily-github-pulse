"""Plain-text formatters used when Rich is unavailable.

Dependency-free presentation backend for daily-github-pulse. Every
function here returns a plain ``str`` (or prints nothing itself) so the
CLI can render results in terminals without ``rich`` installed, and so
:mod:`daily_github_pulse.display.rich` can reuse the same blocks as its
internal fallback.

Public API:

* :func:`format_velocity` — star-delta / daily-velocity badge line.
* :func:`format_repo` — block for a legacy GitHub repo dict.
* :func:`format_developer` — block for a legacy GitHub user dict.
* :func:`format_forge_repo` — block for a normalized ``ForgeRepo``.
* :func:`format_forge_user` — compact line for a ``ForgeUser``.

Velocity math is delegated to :mod:`daily_github_pulse.core.velocity`
(``star_delta`` / ``daily_velocity``) against the snapshot history
loaded by ``load_snapshots()``.
"""

from __future__ import annotations


from daily_github_pulse.core.velocity import daily_velocity, star_delta


def format_velocity(delta: int | None, velocity: float | None = None) -> str:
    """
    Render star delta and daily velocity as a human-readable badge.

    Builds the ``Δ`` line embedded in every plain-text repository block.
    Three shapes are possible:

    * ``delta is None`` (no previous snapshot for this repo): a
      fixed first-run placeholder is returned.
    * ``velocity is None`` but ``delta`` known: stars-only badge. A
      ``+`` sign is prepended only for positive deltas; negative deltas
      already carry their own ``-`` from the integer formatting.
    * Both known: stars total plus the time-normalised ``~N ⭐/day``
      rate after a ``|`` separator.

    Counts are formatted with thousands separators via ``:,``.

    Args:
        delta: Stars gained since the previous snapshot (as returned by
            :func:`~daily_github_pulse.core.velocity.star_delta`), or
            ``None`` on the first run for this repository.
        velocity: Stars gained per day (as returned by
            :func:`~daily_github_pulse.core.velocity.daily_velocity`),
            or ``None`` when velocity cannot be computed.

    Returns:
        The badge string, including its two leading spaces.

    Examples:
        >>> format_velocity(None, None)
        '  Δ  — (first run — no velocity data yet)'
        >>> format_velocity(700, 100.0)
        '  Δ +700 ⭐ total  |  ~100.0 ⭐/day'
        >>> format_velocity(-5)
        '  Δ -5 ⭐'
    """
    if delta is None:
        return "  Δ  — (first run — no velocity data yet)"
    sign = "+" if delta > 0 else ""
    if velocity is None:
        return f"  Δ {sign}{delta:,} ⭐"
    return f"  Δ {sign}{delta:,} ⭐ total  |  ~{velocity:,} ⭐/day"


def format_repo(repo: dict, rank: int, snapshots: dict) -> str:
    """
    Format a single legacy repo dict into a terminal block.

    Renders a 70-character ``=`` rule, then rank, ``full_name``, star /
    fork / language counts, the velocity badge from :func:`format_velocity`
    (computed via :func:`~daily_github_pulse.core.velocity.star_delta`
    and :func:`~daily_github_pulse.core.velocity.daily_velocity` against
    *snapshots*), creation/update dates truncated to their ``YYYY-MM-DD``
    prefix, the description truncated to 80 characters, and the
    ``html_url``.

    Args:
        repo: Legacy GitHub repo dict. Required keys: ``full_name``,
            ``stargazers_count``, ``forks_count``, ``created_at``,
            ``updated_at``, ``html_url``. Optional: ``language`` and
            ``description`` (missing/None render as ``N/A`` and
            ``No description`` respectively).
        rank: 1-based position in the results list, shown as ``#rank``.
        snapshots: Snapshot history loaded by ``load_snapshots()``.

    Returns:
        Multi-line plain-text block ending with a trailing newline.

    Raises:
        KeyError: If any required key is missing from *repo* (the
            function uses direct ``repo[...]`` subscripting for them).

    Example:
        >>> block = format_repo(repo, 1, snapshots)
        >>> print(block, end="")
    """
    delta = star_delta(repo, snapshots)
    velocity = daily_velocity(repo, snapshots)
    return (
        f"{'=' * 70}\n"
        f"#{rank}  {repo['full_name']}\n"
        f"    Stars: {repo['stargazers_count']:,}  "
        f"Forks: {repo['forks_count']:,}  "
        f"Lang: {repo.get('language') or 'N/A'}\n"
        f"{format_velocity(delta, velocity)}\n"
        f"    Created: {repo['created_at'][:10]}  |  Updated: {repo['updated_at'][:10]}\n"
        f"    {(repo.get('description') or 'No description')[:80]}\n"
        f"    {repo['html_url']}\n"
    )


def format_developer(user: dict, rank: int) -> str:
    """
    Format a single enriched user dict into a terminal block.

    Renders a 70-character ``=`` rule, then rank, ``login`` and display
    name (falling back to the login when ``name`` is missing), follower /
    public-repo / following counts, company (leading ``@`` stripped,
    ``N/A`` when empty), location (``N/A`` when missing), the bio
    truncated to 80 characters (``No bio`` when missing), and the
    profile ``html_url``.

    All fields are read with ``dict.get`` and sensible defaults, so no
    exception is raised for missing keys — though a ``None`` value stored
    under a numeric key (e.g. ``{"followers": None}``) would break the
    ``:,`` formatting.

    Args:
        user: Enriched GitHub user dict (see keys above).
        rank: 1-based position in the results list, shown as ``#rank``.

    Returns:
        Multi-line plain-text block ending with a trailing newline.

    Example:
        >>> print(format_developer(user, 3), end="")
    """
    name = user.get("name") or user.get("login", "")
    company = (user.get("company") or "").strip().lstrip("@")
    location = user.get("location") or "N/A"
    bio = (user.get("bio") or "No bio")[:80]
    return (
        f"{'=' * 70}\n"
        f"#{rank}  {user.get('login', '')}  ({name})\n"
        f"    Followers: {user.get('followers', 0):,}  "
        f"Repos: {user.get('public_repos', 0):,}  "
        f"Following: {user.get('following', 0):,}\n"
        f"    Company : {company or 'N/A'}\n"
        f"    Location: {location}\n"
        f"    {bio}\n"
        f"    {user.get('html_url', '')}\n"
    )


def format_forge_repo(repo, rank: int, snapshots: dict) -> str:
    """
    Format a ``ForgeRepo`` for plain-text display.

    Same block layout as :func:`format_repo`, but the repository is a
    normalized :class:`~daily_github_pulse.forges.base.ForgeRepo`
    dataclass instead of a GitHub dict: the forge identifier is shown
    as an upper-case ``[FORGE]`` label before the full name, and the
    star delta / velocity badge is computed from *snapshots* exactly as
    in the dict path.

    Args:
        repo: A ``ForgeRepo`` instance (attributes ``forge``,
            ``full_name``, ``stars``, ``forks``, ``language``,
            ``description``, ``created_at``, ``updated_at``, ``url``).
        rank: 1-based position in the results list, shown as ``#rank``.
        snapshots: Snapshot history loaded by ``load_snapshots()``.

    Returns:
        Multi-line plain-text block ending with a trailing newline.

    Raises:
        AttributeError: If *repo* is not a ``ForgeRepo``-shaped object
            (attribute access is used throughout, with no defaults).

    Example:
        >>> print(format_forge_repo(forge_repo, 1, snapshots), end="")
    """
    delta = star_delta(repo, snapshots)
    velocity = daily_velocity(repo, snapshots)
    forge_label = f"[{repo.forge.upper()}]"
    desc = (repo.description or "No description")[:80]
    return (
        f"{'=' * 70}\n"
        f"#{rank}  {forge_label} {repo.full_name}\n"
        f"    Stars: {repo.stars:,}  "
        f"Forks: {repo.forks:,}  "
        f"Lang: {repo.language or 'N/A'}\n"
        f"{format_velocity(delta, velocity)}\n"
        f"    Created: {repo.created_at[:10]}  |  Updated: {repo.updated_at[:10]}\n"
        f"    {desc}\n"
        f"    {repo.url}\n"
    )


def format_forge_user(user, rank: int) -> str:
    """
    Format a ``ForgeUser`` for plain-text display.

    Renders a compact two-line entry (note: unlike the other formatters
    in this module it has no ``=`` rule header and no trailing newline):
    rank, an upper-case ``[FORGE]`` label, the login and display name
    (falling back to the login), then follower / public-repo counts,
    company (leading ``@`` stripped, ``N/A`` when empty), location
    (``N/A`` when empty), and the profile URL. The bio field of the
    ``ForgeUser`` is intentionally not shown here.

    Args:
        user: A :class:`~daily_github_pulse.forges.base.ForgeUser`
            instance (attributes ``forge``, ``login``, ``name``,
            ``company``, ``location``, ``followers``, ``public_repos``,
            ``url``).
        rank: 1-based position in the results list, shown as ``#rank``.

    Returns:
        Two-line plain-text block without a trailing newline.

    Raises:
        AttributeError: If *user* is not a ``ForgeUser``-shaped object
            (attribute access is used throughout, with no defaults).

    Example:
        >>> print(format_forge_user(forge_user, 2))
    """
    forge_label = f"[{user.forge.upper()}]"
    company = (user.company or "").strip().lstrip("@")
    return (
        f"#{rank}  {forge_label} {user.login}  ({user.name or user.login})\n"
        f"    Followers: {user.followers:,}  "
        f"Repos: {user.public_repos:,}  "
        f"Company: {company or 'N/A'}  "
        f"Location: {user.location or 'N/A'}\n"
        f"    {user.url}\n"
    )
