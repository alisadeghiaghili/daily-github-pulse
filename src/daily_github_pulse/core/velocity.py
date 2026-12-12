"""
Star-count snapshots and time-normalised velocity metrics.

Persists per-repository star counts between CLI runs in
``~/.daily-github-pulse/snapshots.json`` so consecutive runs can
report how many stars a repository gained (:func:`star_delta`) and
its time-normalised growth rate (:func:`daily_velocity`). Writes are
atomic (temp file + ``os.replace``) because a corrupted snapshot file
would silently reset every user's velocity history —
:func:`load_snapshots` treats unreadable files as empty, and validates
the payload shape on read (non-object payloads and corrupt entries are
treated as missing). Snapshot keys are ``forge:full_name`` so GitHub,
GitLab, Gitea, and Bitbucket entries share one key space; the legacy
bare-key migration fallback is scoped to ``github:`` only.

Key public exports: :data:`SNAPSHOT_DIR`, :data:`SNAPSHOT_FILE`,
:func:`load_snapshots`, :func:`save_snapshots`, :func:`prune_snapshots`,
:func:`star_delta`, :func:`elapsed_days`, :func:`daily_velocity`.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SNAPSHOT_DIR = Path.home() / ".daily-github-pulse"
SNAPSHOT_FILE = SNAPSHOT_DIR / "snapshots.json"


def _write_json_atomic(target: Path, data: dict) -> None:
    """Write *data* as JSON via a temp file + ``os.replace``.

    Creates *target*'s parent directory if needed, writes the JSON
    (2-space indent, ``ensure_ascii=False``) to ``<name>.tmp`` beside
    the target, then atomically replaces the target with
    :func:`os.replace`. A crash mid-write can no longer corrupt
    ``snapshots.json`` (and with it the whole velocity history, since
    ``load_snapshots`` silently treats unreadable files as empty).

    Args:
        target: Destination file path.
        data: JSON-serialisable mapping to persist.

    Raises:
        OSError: If the parent directory cannot be created or the
            temp file cannot be written/replaced.
        TypeError: If *data* is not JSON-serialisable.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    os.replace(tmp, target)


def load_snapshots(path: Path | None = None) -> dict:
    """
    Load previously saved star counts from disk.

    Args:
        path: Optional override for the snapshot file location;
            defaults to :data:`SNAPSHOT_FILE`.

    Returns:
        Mapping of snapshot key (``forge:full_name``) to
        ``{"stars": int, "saved_at": ISO string}``. Empty dict when
        the file does not exist or cannot be parsed (corrupted JSON
        or an ``OSError`` while reading).

    Notes:
        The payload shape is validated on read (round 7): a valid-JSON
        non-object payload (e.g. a list) used to be returned as-is and
        crashed downstream ``.get``/``.items`` callers with an
        ``AttributeError``/``TypeError``; it now yields ``{}``. Entries
        whose value is not an object are dropped — a corrupt entry is
        unreadable by every consumer, and keeping it would crash them
        all (the CLI's save path only catches ``OSError``).
    """
    target = path or SNAPSHOT_FILE
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def save_snapshots(
    repos_by_category: dict,
    path: Path | None = None,
    prune: bool = False,
    max_age_days: int = 90,
    max_entries: int = 5000,
) -> None:
    """
    Persist current star counts to disk, merging with existing data.

    Iterates every repository in *repos_by_category* (category → list
    of repo dicts or :class:`~daily_github_pulse.forges.base.ForgeRepo`),
    resolves each to a ``(key, stars)`` pair via
    :func:`_repo_star_key_and_count`, and merges ``{key: {"stars": ...,
    "saved_at": <now UTC ISO>}}`` into the previously saved mapping.
    Payloads that resolve to ``None`` (neither dict nor ``ForgeRepo``)
    are silently skipped. Entries for repos absent from this run are
    kept untouched, so the file accumulates history across runs.

    Args:
        repos_by_category: Category → list of repo payloads.
        path: Optional override for the snapshot file location;
            defaults to :data:`SNAPSHOT_FILE`.
        prune: When true, run :func:`prune_snapshots` on the merged
            result after writing. Default ``False``.
        max_age_days: Age cutoff passed to pruning. Default ``90``.
        max_entries: Cap on retained entries passed to pruning.
            Default ``5000``.

    Returns:
        None.

    Raises:
        KeyError: If a dict payload is missing ``full_name`` or
            ``stargazers_count`` (propagated from
            :func:`_repo_star_key_and_count`).
        OSError: From the atomic write when the file cannot be saved.
    """
    target = path or SNAPSHOT_FILE
    existing = load_snapshots(target)
    now = datetime.now(timezone.utc).isoformat()

    for repos in repos_by_category.values():
        for repo in repos:
            # One key space for every payload shape: ``forge:full_name``.
            # Legacy GitHub dicts are GitHub-only, so they key as
            # ``github:full_name`` (R6-6) — previously they wrote bare
            # ``full_name`` and the same repo ended up tracked twice.
            resolved = _repo_star_key_and_count(repo)
            if resolved is None:
                continue
            name, stars = resolved
            existing[name] = {"stars": stars, "saved_at": now}

    _write_json_atomic(target, existing)
    if prune:
        prune_snapshots(path=target, max_age_days=max_age_days, max_entries=max_entries)


def prune_snapshots(
    path: Path | None = None,
    max_age_days: int = 90,
    max_entries: int = 5000,
) -> int:
    """
    Remove stale and overflow snapshot entries.

    Two passes:

    #. **Age** — entries whose ``saved_at`` parses to a datetime older
       than *max_age_days* UTC days are dropped. Naive timestamps are
       assumed UTC. Entries with missing or unparseable ``saved_at``
       are kept (never delete data that cannot be dated).
    #. **Size** — when *max_entries* > 0 and more entries survive,
       only the newest *max_entries* are kept (sorted by ``saved_at``
       string descending; ISO-8601 strings sort chronologically).

    The pruned mapping is written back atomically even when nothing
    was removed.

    Args:
        path: Snapshot file location; defaults to :data:`SNAPSHOT_FILE`.
        max_age_days: Entries older than this many UTC days are
            removed. Default ``90``.
        max_entries: After age filtering, keep only the newest N
            entries; ``0`` disables the size cap. Default ``5000``.

    Returns:
        Number of entries removed (age + overflow combined).

    Examples:
        removed = prune_snapshots(max_age_days=30)
    """
    target = path or SNAPSHOT_FILE
    data = load_snapshots(target)
    if not data:
        return 0

    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    kept: dict[str, dict] = {}
    removed = 0

    for key, entry in data.items():
        saved_raw = (entry or {}).get("saved_at")
        try:
            saved_dt = datetime.fromisoformat(saved_raw) if saved_raw else None
            if saved_dt is not None and saved_dt.tzinfo is None:
                saved_dt = saved_dt.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            saved_dt = None

        if saved_dt is not None and saved_dt < cutoff:
            removed += 1
            continue
        kept[key] = entry

    if max_entries > 0 and len(kept) > max_entries:
        ordered = sorted(
            kept.items(),
            key=lambda kv: (kv[1] or {}).get("saved_at") or "",
            reverse=True,
        )
        overflow = len(kept) - max_entries
        kept = dict(ordered[:max_entries])
        removed += overflow

    _write_json_atomic(target, kept)
    return removed


def _repo_star_key_and_count(repo: Any) -> tuple[str, int] | None:
    """Return ``(snapshot_key, stars)`` for dict or ForgeRepo payloads.

    The snapshot key is always ``forge:full_name`` — legacy GitHub
    dicts belong to the ``github`` forge, so they key as
    ``github:full_name`` and share one key space with
    :class:`~daily_github_pulse.forges.base.ForgeRepo` entries (R6-6).

    Args:
        repo: A ``ForgeRepo``, a legacy GitHub repo dict, or anything
            else.

    Returns:
        ``(key, star_count)`` for recognised payloads; ``None`` for
        anything else (callers skip those).

    Raises:
        KeyError: If *repo* is a dict missing ``full_name`` or
            ``stargazers_count``.
    """
    # Duck-typed instead of isinstance(repo, ForgeRepo): importing
    # forges.base here would close a core → forges → core import cycle.
    # ForgeRepo is the only payload type carrying these three attributes.
    if hasattr(repo, "forge") and hasattr(repo, "full_name") and hasattr(repo, "stars"):
        return f"{repo.forge}:{repo.full_name}", repo.stars
    if isinstance(repo, dict):
        return f"github:{repo['full_name']}", repo["stargazers_count"]
    return None


def star_delta(repo: Any, snapshots: dict) -> int | None:
    """
    Stars gained since the last snapshot (raw, not time-normalised).

    Resolves the repo's snapshot key (see
    :func:`_repo_star_key_and_count`), looks up the previous entry,
    and returns ``current_stars - previous_stars``. For ``github:``
    keys with no entry, a bare ``full_name`` key is tried as a one-cycle
    migration fallback for snapshots written before the ``forge:``
    prefix existed — scoped to GitHub because the bare-key era was
    GitHub-only, so other forges never read a GitHub repo's history.

    Args:
        repo:      Repo dict from an API, or ``ForgeRepo``.
        snapshots: Loaded snapshot data.

    Returns:
        Integer delta (may be negative), or ``None`` when the repo has
        no previous snapshot, the payload is unrecognised, or the
        previous entry has no ``stars`` value.
    """
    resolved = _repo_star_key_and_count(repo)
    if resolved is None:
        return None
    name, stars = resolved
    prev = snapshots.get(name)
    if prev is None and name.startswith("github:"):
        # Snapshots written before the ``forge:`` key prefix existed used
        # bare ``full_name``. That era was GitHub-only (the legacy dict
        # payload path), so the fallback is scoped to ``github:`` — an
        # unscoped fallback let any forge read another forge's history
        # (a Codeberg repo inheriting a GitHub repo's star count, round
        # 7). Kept readable for one migration cycle.
        prev = snapshots.get(name.split(":", 1)[1])
    if prev is None:
        return None
    prev_stars = prev.get("stars")
    if prev_stars is None:
        return None
    return stars - prev_stars


def elapsed_days(snapshots: dict, full_name: str) -> float | None:
    """
    Days elapsed since the snapshot was saved (always > 0 when present).

    Parses the entry's ``saved_at`` ISO timestamp, assumes UTC when
    the timestamp is naive, and divides the seconds until now by
    86400. The result is floored at ``1/86400`` (one second, in days)
    so velocity division can never divide by zero or explode on
    just-saved entries. A **future**-dated entry (clock skew or
    hand-edit) returns ``None`` instead of a near-zero elapsed time
    that would blow the velocity up to an absurd stars/day figure
    (round 7).

    Args:
        snapshots:  Loaded snapshot data.
        full_name:  Snapshot key (``owner/repo`` or ``forge:owner/repo``).

    Returns:
        Fractional days elapsed, or ``None`` when the key is missing,
        ``saved_at`` is absent/empty, the timestamp cannot be parsed
        (a non-string value surfaces as ``TypeError``), or the timestamp
        lies in the future.

    Examples:
        elapsed_days(snapshots, "github:owner/repo")  # e.g. 0.5
    """
    entry = snapshots.get(full_name)
    if entry is None:
        return None
    saved_at_raw = entry.get("saved_at")
    if not saved_at_raw:
        return None
    try:
        saved_dt = datetime.fromisoformat(saved_at_raw)
        if saved_dt.tzinfo is None:
            saved_dt = saved_dt.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        delta_seconds = (now - saved_dt).total_seconds()
        if delta_seconds < 0:
            return None  # future-dated snapshot — velocity is meaningless
        return max(delta_seconds / 86400, 1 / 86400)
    except (ValueError, TypeError):
        return None


def daily_velocity(repo: Any, snapshots: dict) -> float | None:
    """
    Time-normalised star growth rate in stars per day.

    Computes :func:`star_delta` divided by :func:`elapsed_days` for
    the same repo, rounded to one decimal place. Returns ``None`` on
    the first run for a repo (no previous snapshot) or whenever the
    elapsed time cannot be determined.

    Args:
        repo:      Repo dict or ``ForgeRepo``.
        snapshots: Loaded snapshot data.

    Returns:
        Stars per day rounded to one decimal, or ``None`` on the first
        run (no previous snapshot) or when the snapshot's ``saved_at``
        is missing/unparseable.
    """
    delta = star_delta(repo, snapshots)
    if delta is None:
        return None

    resolved = _repo_star_key_and_count(repo)
    if resolved is None:
        return None
    name, _ = resolved

    days = elapsed_days(snapshots, name)
    if days is None and name.startswith("github:"):
        # Mirror star_delta's legacy bare-key fallback, scoped to
        # GitHub: pre-migration snapshots produced a delta but a blank
        # velocity, because only the delta path knew the old key (round
        # 7). The snapshot is at most one migration cycle old here.
        days = elapsed_days(snapshots, name.split(":", 1)[1])
    if days is None:
        return None
    return round(delta / days, 1)
