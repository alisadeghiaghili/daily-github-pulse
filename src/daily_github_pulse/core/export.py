"""
Export helpers: row builders, JSON/CSV serialisation, and writers.

Turns search results into flat, export-ready records for the CLI's
``--export-json`` / ``--export-csv`` output. The row builders cover
both payload shapes the CLI sees — legacy GitHub dicts and the
normalized :class:`~daily_github_pulse.forges.base.ForgeRepo` /
``ForgeUser`` models — and enrich repository rows with star-velocity
metrics from :mod:`daily_github_pulse.core.velocity`. The
serialisation helpers (:func:`export_json`, :func:`export_csv`) then
produce the final document string, and :func:`write_output` sends it
to a file or stdout.

Key public exports: :data:`EXPORT_FIELDS`, :data:`DEV_EXPORT_FIELDS`,
:func:`build_export_row`, :func:`build_dev_export_row`,
:func:`build_forge_export_row`, :func:`build_forge_dev_export_row`,
:func:`export_json`, :func:`export_csv`, :func:`write_output`.
"""

from __future__ import annotations

import csv
import io
import json
import sys
from pathlib import Path
from typing import Any

from daily_github_pulse.core.velocity import daily_velocity, star_delta

EXPORT_FIELDS = [
    "rank",
    "category",
    "full_name",
    "stars",
    "star_delta",
    "daily_velocity",
    "forks",
    "language",
    "description",
    "created_at",
    "updated_at",
    "url",
]

DEV_EXPORT_FIELDS = [
    "rank",
    "login",
    "name",
    "company",
    "location",
    "public_repos",
    "followers",
    "following",
    "url",
]

_DANGEROUS_CSV_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def build_export_row(repo: dict, rank: int, category: str, snapshots: dict) -> dict:
    """
    Build a flat export record from a legacy GitHub repo dict.

    Maps a raw GitHub Search API repository object onto the
    :data:`EXPORT_FIELDS` column order, computing ``star_delta`` and
    ``daily_velocity`` from *snapshots*. ``language`` and
    ``description`` fall back to ``""`` when absent or ``None``;
    newlines in the description are replaced with spaces; the two
    timestamps are truncated to their ``YYYY-MM-DD`` date part. The
    velocity fields are ``None`` on the first run before any snapshot
    exists.

    Args:
        repo:      Repo dict from GitHub API; must contain the keys
            ``full_name``, ``stargazers_count``, ``forks_count``,
            ``created_at``, ``updated_at``, and ``html_url``.
        rank:      1-based rank within its category.
        category:  Category label.
        snapshots: Loaded snapshot data (mapping from
            ``load_snapshots()``).

    Returns:
        Ordered dict with exactly the keys of :data:`EXPORT_FIELDS`,
        suitable for JSON serialisation or csv.DictWriter.

    Raises:
        KeyError: If *repo* is missing any of the required keys listed
            above (direct ``repo[...]`` indexing).
    """
    return {
        "rank": rank,
        "category": category,
        "full_name": repo["full_name"],
        "stars": repo["stargazers_count"],
        "star_delta": star_delta(repo, snapshots),
        "daily_velocity": daily_velocity(repo, snapshots),
        "forks": repo["forks_count"],
        "language": repo.get("language") or "",
        # Truncated like the ForgeRepo path (round 7) — the two row
        # builders used to disagree on description length for the same
        # run. Newlines become spaces; an explicit null date coerces.
        "description": (repo.get("description") or "").replace("\n", " ")[:200],
        "created_at": (repo["created_at"] or "")[:10],
        "updated_at": (repo["updated_at"] or "")[:10],
        "url": repo["html_url"],
    }


def build_dev_export_row(user: dict, rank: int) -> dict:
    """
    Build a flat export record from an enriched user dict.

    Every field is read with ``dict.get`` fallbacks, so partial user
    payloads never raise. ``company`` is whitespace-stripped and has a
    leading ``@`` removed; ``public_repos``, ``followers``, and
    ``following`` default to ``0``; missing strings become ``""``.

    Args:
        user: Enriched user dict (GitHub API shape).
        rank: 1-based display rank.

    Returns:
        Ordered dict with exactly the keys of :data:`DEV_EXPORT_FIELDS`,
        suitable for JSON serialisation or csv.DictWriter.
    """
    return {
        "rank": rank,
        "login": user.get("login") or "",
        "name": user.get("name") or "",
        "company": (user.get("company") or "").strip().lstrip("@"),
        "location": user.get("location") or "",
        "public_repos": user.get("public_repos") or 0,
        "followers": user.get("followers") or 0,
        "following": user.get("following") or 0,
        "url": user.get("html_url") or "",
    }


def build_forge_export_row(
    repo: Any, rank: int, category: str, snapshots: dict
) -> dict:
    """
    Build an export row from a ``ForgeRepo``.

    Same column set as :func:`build_export_row` plus an extra ``forge``
    key identifying the source forge (``"github"``, ``"gitlab"``,
    ``"gitea"``, ``"bitbucket"``). The description has newlines
    replaced with spaces and is truncated to 200 characters — the same
    bound :func:`build_export_row` applies since round 7, so both row
    shapes agree. ``star_delta`` / ``daily_velocity`` may be ``None``
    on the first run before any snapshot exists.

    Args:
        repo:       Normalized repository from a forge client
            (:class:`~daily_github_pulse.forges.base.ForgeRepo`).
        rank:       1-based rank within the category.
        category:   Category label used by the search path.
        snapshots:  Snapshot mapping from ``load_snapshots()``.

    Returns:
        Dict suitable for JSON/CSV export, including velocity fields.
        Note that :func:`export_csv` drops the extra ``forge`` key
        because it is not listed in :data:`EXPORT_FIELDS`.
    """
    return {
        "rank": rank,
        "forge": repo.forge,
        "category": category,
        "full_name": repo.full_name,
        "stars": repo.stars,
        "star_delta": star_delta(repo, snapshots),
        "daily_velocity": daily_velocity(repo, snapshots),
        "forks": repo.forks,
        "language": repo.language or "",
        "description": (repo.description or "").replace("\n", " ")[:200],
        # ``or ""`` guards hand-built ForgeRepo objects whose timestamps
        # are an explicit None (round 7).
        "created_at": (repo.created_at or "")[:10],
        "updated_at": (repo.updated_at or "")[:10],
        "url": repo.url,
    }


def build_forge_dev_export_row(user: Any, rank: int) -> dict:
    """Build an export row from a ``ForgeUser``.

    Same columns as :func:`build_dev_export_row` plus an extra
    ``forge`` key. Unlike the dict variant, attributes are read
    directly (a missing attribute raises ``AttributeError``); ``name``,
    ``company`` (leading ``@`` stripped), and ``location`` fall back to
    ``""`` when ``None``, while the numeric counters are passed through
    as-is.

    Args:
        user: Normalized user from a forge client
            (:class:`~daily_github_pulse.forges.base.ForgeUser`).
        rank: 1-based display rank.

    Returns:
        Dict with the developer-export keys plus ``forge``, suitable
        for JSON serialisation or csv.DictWriter (where the extra
        ``forge`` key is dropped because it is not in
        :data:`DEV_EXPORT_FIELDS`).

    Raises:
        AttributeError: If *user* lacks any expected attribute.
    """
    return {
        "rank": rank,
        "forge": user.forge,
        "login": user.login,
        "name": user.name or "",
        # Whitespace-stripped and leading-@ removed, exactly like the
        # legacy dict builder (round 7 — " @GitHub " used to survive).
        "company": (user.company or "").strip().lstrip("@"),
        "location": user.location or "",
        "public_repos": user.public_repos,
        "followers": user.followers,
        "following": user.following,
        "url": user.url,
    }


def export_json(rows: list[dict]) -> str:
    """Serialise export rows to a pretty-printed JSON string.

    Args:
        rows: List of row dicts from any of the ``build_*_row``
            helpers.

    Returns:
        JSON text with 2-space indentation and ``ensure_ascii=False``
        (non-ASCII characters are kept verbatim).

    Raises:
        TypeError: If any row contains values JSON cannot represent
            (propagated from :func:`json.dumps`).
    """
    return json.dumps(rows, indent=2, ensure_ascii=False)


def export_csv(rows: list[dict], fieldnames: list[str]) -> str:
    """
    Serialise export rows to a CSV string.

    Writes a header row from *fieldnames*, then one line per row via
    ``csv.DictWriter`` with ``extrasaction="ignore"`` (row keys outside
    *fieldnames* are dropped — this is how the extra ``forge`` key on
    forge repo rows disappears from CSV output) and a ``\\n`` line
    terminator.

    Injection hardening: ``None`` values become empty strings, and
    string values starting with any of :data:`_DANGEROUS_CSV_PREFIXES`
    (``=``, ``+``, ``-``, ``@``, tab, CR) are prefixed with a single
    quote to mitigate CSV injection.

    No BOM is added here: :func:`write_output` writes the returned
    string as UTF-8 with BOM (``utf-8-sig``) when the format is CSV,
    which is what provides the Excel compatibility.

    Args:
        rows: Row dicts to serialise.
        fieldnames: Column order; row keys missing from a dict are
            written as empty cells.

    Returns:
        Complete CSV document as a string, header included.
    """
    buf = io.StringIO()
    writer = csv.DictWriter(
        buf, fieldnames=fieldnames, lineterminator="\n", extrasaction="ignore"
    )
    writer.writeheader()

    for row in rows:
        safe_row = {}
        for k, v in row.items():
            if v is None:
                safe_row[k] = ""
            elif isinstance(v, str) and v.startswith(_DANGEROUS_CSV_PREFIXES):
                safe_row[k] = f"'{v}"
            else:
                safe_row[k] = v
        writer.writerow(safe_row)
    return buf.getvalue()


def write_output(content: str, output_file: str | None, fmt: str) -> None:
    """
    Write export content to a file or stdout.

    When *output_file* is given, the content is written to that path
    (parent directories are *not* created — the parent must exist),
    encoded ``utf-8-sig`` for CSV (BOM for Excel) and ``utf-8``
    otherwise, and a one-line confirmation is printed to stderr. With
    ``output_file=None`` the content is printed to stdout verbatim
    (no confirmation, no encoding change).

    Args:
        content:     String content to write (from :func:`export_json`
            or :func:`export_csv`).
        output_file: File path, or ``None`` to write to stdout.
        fmt:         Format label (``"csv"`` / ``"json"``); only
            selects the file encoding and the confirmation message.

    Returns:
        None.

    Raises:
        OSError: If the file cannot be written (e.g. missing parent
            directory or insufficient permissions).
    """
    if output_file:
        encoding = "utf-8-sig" if fmt == "csv" else "utf-8"
        Path(output_file).write_text(content, encoding=encoding)
        print(f"  Exported {fmt.upper()} → {output_file}", file=sys.stderr)
    else:
        print(content)
