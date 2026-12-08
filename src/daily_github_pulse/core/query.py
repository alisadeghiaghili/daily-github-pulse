"""
Shared search request model used by forge clients and the CLI.

Defines :class:`SearchQuery`, the single frozen, validated request
object that the CLI builds from parsed arguments and that every forge
client's ``search_repos`` consumes (typically via
:func:`daily_github_pulse.forges.base.resolve_search_query`).
Centralising the keyword/Boolean options here keeps the four forge
clients from drifting apart in how they interpret ``--keywords``,
``--keyword-not``, ``--bool-query``, and ``--search-in``.

Key public exports: :class:`SearchQuery`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any


@dataclass(frozen=True)
class SearchQuery:
    """
    Normalized parameters for a forge repository search.

    Frozen (immutable) value object; equality is by field value, so
    queries can be cached or compared safely. Construct it directly,
    via :meth:`from_kwargs` (which rejects unknown CLI kwargs), or
    copy it with :meth:`with_language`. Call :meth:`validate` to
    enforce the CLI's mutual-exclusion and range rules before handing
    the query to a forge client.

    Attributes:
        language:    Programming language filter (e.g. ``"python"``).
        since_days:  Look-back window in days.
        top_n:       Maximum results per category.
        keyword:     Single legacy keyword.
        keywords:    Multi-term boolean keywords.
        keyword_op:  Connector for ``keywords``: ``"AND"`` or ``"OR"``.
        keyword_not: Terms to exclude (list path only).
        search_in:   Comma-separated search scope fields.
        bool_query:  Pre-parsed boolean AST (``Term`` / ``BoolNode``).

    Examples:
        query = SearchQuery(language="python", top_n=5).validate()
        query.language     # 'python'
        query.since_date   # e.g. '2026-12-07' when since_days=1
    """

    language: str | None = None
    """Programming language filter (e.g. ``"python"``), or ``None``."""

    since_days: int = 1
    """Look-back window in days, counting today inclusively; ``1`` means
    today only, ``7`` the past seven days including today."""

    top_n: int = 10
    """Maximum results per category."""

    keyword: str | None = None
    """Single legacy keyword filter, or ``None``."""

    keywords: tuple[str, ...] | None = None
    """Multi-term boolean keywords; coerced to a tuple in ``__post_init__``."""

    keyword_op: str = "AND"
    """Connector for ``keywords``: ``"AND"`` or ``"OR"``."""

    keyword_not: tuple[str, ...] | None = None
    """Exclusion terms (list path only); coerced to a tuple."""

    search_in: str = "name,description"
    """Comma-separated scope fields (``name``/``description``/``readme``)."""

    bool_query: Any = None
    """Pre-parsed boolean AST (``Term`` / ``BoolNode``), or ``None``."""

    def __post_init__(self) -> None:
        """Coerce list inputs to tuples for immutability.

        ``keywords`` and ``keyword_not`` arrive as lists from the CLI
        (``argparse`` with ``action="append"``); they are re-bound as
        tuples via ``object.__setattr__`` because the dataclass is
        frozen. ``None`` values are left untouched.

        Notes:
            An empty list becomes an empty tuple, which :meth:`validate`
            then treats as "no keywords set" (it tests
            ``bool(self.keywords)``).
        """
        if self.keywords is not None:
            object.__setattr__(self, "keywords", tuple(self.keywords))
        if self.keyword_not is not None:
            object.__setattr__(self, "keyword_not", tuple(self.keyword_not))

    @classmethod
    def from_kwargs(cls, **kwargs: Any) -> "SearchQuery":
        """
        Build a query from CLI/client kwargs, normalising list inputs.

        Rejects unknown field names up front so a typo like ``tp_n``
        fails fast instead of silently becoming a default, then
        delegates to ``cls(**kwargs)`` (which runs the
        :meth:`__post_init__` tuple coercion). Does *not* call
        :meth:`validate` — callers that need the CLI's constraint
        checks must invoke it themselves.

        Args:
            **kwargs: Same field names as :class:`SearchQuery`
                (``language``, ``since_days``, ``top_n``, ``keyword``,
                ``keywords``, ``keyword_op``, ``keyword_not``,
                ``search_in``, ``bool_query``). List values for
                ``keywords``/``keyword_not`` are coerced to tuples.

        Returns:
            A frozen :class:`SearchQuery`.

        Raises:
            ValueError: If any kwarg name is not a known field; the
                message lists the unknown names and the known ones.
        """
        known = {f for f in cls.__dataclass_fields__}
        unknown = sorted(set(kwargs) - known)
        if unknown:
            raise ValueError(
                f"Unknown SearchQuery field(s): {unknown}. "
                f"Known fields: {sorted(known)}"
            )
        return cls(**kwargs)

    @property
    def since_date(self) -> str:
        """ISO calendar date for the start of the look-back window (UTC).

        The window is **inclusive**: *since_days* counts today as its
        last day, so ``since_days=1`` yields today (``created:>=<today>``
        matches today only) and ``since_days=7`` spans the past seven
        days including today. Previously ``today - since_days`` made
        ``--days 1`` span two calendar days, contradicting the field's
        own contract. Computed at access time from the current UTC date,
        so the value shifts as days pass; ``datetime`` is imported lazily
        inside the property body.

        Returns:
            Date string in ``YYYY-MM-DD`` format.
        """
        from datetime import datetime, timezone

        today_utc = datetime.now(timezone.utc).date()
        return (today_utc - timedelta(days=self.since_days - 1)).isoformat()

    def validate(self) -> "SearchQuery":
        """
        Validate mutual exclusion and operator constraints.

        Enforces the CLI's rules:

        #. ``keyword``, ``keywords``, and ``bool_query`` are mutually
           exclusive — at most one mode may be set (an empty
           ``keywords`` tuple counts as unset).
        #. ``keyword_op`` (stripped, upper-cased) must be ``AND`` or
           ``OR``.
        #. ``search_in`` must name only valid fields (delegated to
           :func:`daily_github_pulse.core.boolean._validate_search_in`).
        #. ``top_n`` and ``since_days`` must each be >= 1.
        #. Keyword, exclusion, and ``language`` values must not contain
           double quotes or control characters (delegated to
           :func:`daily_github_pulse.core.boolean.validate_term`), and
           ``language`` must not be blank.

        Returns:
            ``self``, for fluent chaining.

        Raises:
            ValueError: On any violated rule above.
        """
        from daily_github_pulse.core.boolean import (
            VALID_KEYWORD_OPS,
            _validate_search_in,
            validate_term,
        )

        modes = sum(
            [
                self.keyword is not None,
                bool(self.keywords),
                self.bool_query is not None,
            ]
        )
        if modes > 1:
            raise ValueError(
                "'keyword', 'keywords', and 'bool_query' are mutually exclusive."
            )
        if self.keyword_op.strip().upper() not in VALID_KEYWORD_OPS:
            raise ValueError(
                f"Invalid keyword_op '{self.keyword_op}'. "
                f"Valid options: {sorted(VALID_KEYWORD_OPS)}"
            )
        _validate_search_in(self.search_in)
        if self.top_n < 1:
            raise ValueError("top_n must be >= 1")
        if self.since_days < 1:
            raise ValueError("since_days must be >= 1")
        # Reject terms that cannot be embedded in a GitHub ``q`` string
        # (a raw quote closes the phrase early; control characters break
        # the single-line query) — fail at validation time instead of
        # producing a malformed or smuggled query (round 7).
        if self.keyword is not None:
            validate_term(self.keyword, "keyword")
        for term in self.keywords or ():
            validate_term(term, "keywords")
        for term in self.keyword_not or ():
            validate_term(term, "keyword_not")
        if self.language is not None:
            if not self.language.strip():
                raise ValueError("language must not be blank")
            validate_term(self.language, "language")
        return self

    def with_language(self, language: str | None) -> "SearchQuery":
        """Return a copy with a different language filter.

        Uses :func:`dataclasses.replace`, so the ``__post_init__``
        tuple coercion runs again on the copy.

        Args:
            language: New language filter value (``None`` clears it).

        Returns:
            A new frozen :class:`SearchQuery` identical to ``self``
            except for ``language``.
        """
        return replace(self, language=language)
