"""
Named look-back windows used by the CLI and forge clients.

Maps the user-facing ``--period`` option (``day`` / ``week`` /
``month``) onto the numeric ``--days`` window that every forge search
call ultimately uses, so the CLI, the multi-forge orchestrator, and
all forge clients share one definition of what "last week" means.
Period resolution happens once, early in :func:`cli._run`, and the
resulting integer flows into :class:`~daily_github_pulse.core.query.SearchQuery`.

Key public exports: :data:`PERIOD_DAYS` (read-only mapping of period
name to day count) and :func:`resolve_period`.
"""

from __future__ import annotations

from types import MappingProxyType

PERIOD_DAYS: dict[str, int] = MappingProxyType(
    {  # type: ignore[assignment]
        "day": 1,
        "week": 7,
        "month": 30,
    }
)


def resolve_period(period: str | None, days: int) -> int:
    """
    Resolve the effective look-back window in days.

    ``--period`` takes precedence over ``--days`` when both are
    supplied. The period token is matched case-insensitively with
    surrounding whitespace ignored (``" MONTH "`` resolves like
    ``"month"``).

    Args:
        period: Named period (``"day"``, ``"week"``, ``"month"``) or
            ``None`` to fall back to the numeric window.
        days: Numeric look-back window from ``--days``; returned
            unchanged when *period* is ``None``. No validation is
            performed on this value here.

    Returns:
        Resolved number of look-back days.

    Raises:
        ValueError: If *period* is not ``None`` and is not a recognised
            token; the message lists the valid options.

    Examples:
        resolve_period("week", 1)      # 7
        resolve_period(None, 3)        # 3
        resolve_period(" MONTH ", 1)   # 30
    """
    if period is None:
        return days
    key = period.strip().lower()
    if key not in PERIOD_DAYS:
        raise ValueError(
            f"Unknown period '{period}'. Valid options: "
            + ", ".join(PERIOD_DAYS)
        )
    return PERIOD_DAYS[key]
