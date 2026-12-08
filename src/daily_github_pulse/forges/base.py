"""
forges/base.py — Abstract base class and data models for forge API clients.

This module is the contract layer of the ``forges`` package. It defines the
normalized data models (:class:`ForgeRepo`, :class:`ForgeUser`) that every
forge implementation must produce, the :class:`ForgeClient` abstract base
class with the four operations the CLI relies on (``search_repos``,
``search_developers``, ``fetch_readme``, ``get_token_env_var``), and the
:func:`resolve_search_query` helper that reconciles the modern
:class:`~daily_github_pulse.core.query.SearchQuery` object with the legacy
keyword arguments older callers still pass.

Architecture: ``forges/`` holds one API client per hosting platform
(``github.py``, ``gitlab.py``, ``gitea.py``, ``bitbucket.py``), each a
``ForgeClient`` subclass that translates that platform's REST API into the
shared models defined here. The sibling ``forges/__init__.py`` exposes the
``register_forge`` decorator and the ``get_forge`` factory used by the CLI
to instantiate clients by name.

Key exports: :class:`ForgeRepo`, :class:`ForgeUser`, :class:`ForgeClient`,
:func:`resolve_search_query`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from daily_github_pulse.core.query import SearchQuery


@dataclass(frozen=True, eq=True)
class ForgeRepo:
    """Normalized repository data across all forges.

    This is the common data model that every :class:`ForgeClient`
    implementation must produce from its platform's raw API payloads. It
    decouples the display, analytics, and AI-filtering layers from the
    specific API shape of each forge (for example, Bitbucket calls stars
    ``stargazers_count`` and dates ``created_on``/``updated_on``, while
    GitHub uses ``created_at``/``updated_at``).

    The dataclass is frozen (``frozen=True, eq=True``): instances are
    immutable and compare by field value, so they can be safely shared
    across threads and used in ``set``/``dict`` contexts.
    """

    forge: str
    """Forge identifier: ``"github"``, ``"gitlab"``, ``"gitea"``, ``"bitbucket"``."""

    id: str
    """Unique identifier within the forge (string to support non-numeric IDs)."""

    full_name: str
    """Owner/name, e.g. ``"owner/repo"``."""

    stars: int
    """Star count, normalized across forges (``stargazers_count`` on
    GitHub/Gitea/Bitbucket, ``star_count`` on GitLab)."""

    forks: int
    """Fork count."""

    language: str | None
    """Primary programming language, or ``None`` when the forge does not
    report one (GitLab's project list payload never includes it)."""

    description: str | None
    """Short description, or ``None``."""

    created_at: str
    """ISO-8601 creation timestamp as returned by the forge."""

    updated_at: str
    """ISO-8601 last-update timestamp as returned by the forge."""

    url: str
    """HTML URL (clickable in terminals that support it)."""


@dataclass(frozen=True, eq=True)
class ForgeUser:
    """Normalized user/developer data across all forges.

    Common shape produced by every forge's ``search_developers``. Note
    that some platforms cannot honour all fields: GitLab's user list
    endpoint exposes no follower counts, so ``followers`` and
    ``following`` are ``0`` there by construction.

    The dataclass is frozen and compares by field value, matching
    :class:`ForgeRepo`.
    """

    forge: str
    """Forge identifier: ``"github"``, ``"gitlab"``, ``"gitea"``, ``"bitbucket"``."""

    login: str
    """Username / handle."""

    name: str | None
    """Display name, or ``None``."""

    company: str | None
    """Company / organization, or ``None``."""

    location: str | None
    """Location, or ``None``."""

    bio: str | None
    """Short bio, or ``None``."""

    public_repos: int
    """Public repository count."""

    followers: int
    """Follower count (``0`` on forges that do not expose it, e.g. GitLab)."""

    following: int
    """Following count (``0`` on forges that do not expose it)."""

    url: str
    """HTML URL of the user's profile page (clickable in terminals)."""


def resolve_search_query(
    query: object | None = None,
    **legacy_kwargs,
) -> "SearchQuery":
    """
    Resolve a :class:`SearchQuery` from either an object or legacy kwargs.

    Every ``search_repos`` implementation starts with this helper so that
    the modern call style (a pre-built, validated ``SearchQuery``) and the
    historical call style (individual keyword arguments passed straight
    through from the CLI) converge on one normalized, validated object.

    When ``query`` is ``None`` the legacy keyword arguments are handed to
    :meth:`SearchQuery.from_kwargs`, which rejects unknown field names and
    normalizes list inputs to tuples. Either way the result is validated
    (mutual exclusion of ``keyword``/``keywords``/``bool_query``, operator
    and field checks, ``top_n``/``since_days`` >= 1) before being returned.

    Args:
        query: Optional ``SearchQuery`` instance; takes precedence over
            ``legacy_kwargs`` when not ``None``.
        **legacy_kwargs: Historical keyword arguments used by older
            callers (same field names as :class:`SearchQuery`, e.g.
            ``language``, ``since_days``, ``top_n``, ``keywords``).

    Returns:
        A validated, frozen ``SearchQuery`` instance.

    Raises:
        TypeError: If ``query`` is provided but is not a ``SearchQuery``.
        ValueError: If the legacy kwargs contain unknown field names, or
            validation fails (multiple keyword modes set, invalid
            ``keyword_op`` or ``search_in`` values, ``top_n`` or
            ``since_days`` below 1).
    """
    from daily_github_pulse.core.query import SearchQuery

    if query is not None:
        if not isinstance(query, SearchQuery):
            raise TypeError(
                f"query must be SearchQuery, got {type(query).__name__}"
            )
        return query.validate()
    return SearchQuery.from_kwargs(**legacy_kwargs).validate()


class ForgeClient(ABC):
    """Abstract base class for forge API clients.

    Each forge implementation (``GitHubClient``, ``GitLabClient``,
    ``GiteaClient``, ``BitbucketClient``) subclasses this and implements
    all four abstract methods. The base class provides no default
    implementations — each forge has its own API quirks (qualifier
    support, authentication schemes, missing endpoints) that require
    custom logic.

    Concrete subclasses register themselves with the ``forges`` package
    via the ``@register_forge("<name>")`` decorator, which populates
    ``FORGE_REGISTRY`` and lets the :func:`~daily_github_pulse.forges.get_forge`
    factory instantiate them by name.

    All clients accept an optional ``token``; when it is ``None`` they fall
    back to their forge-specific environment variable (see
    :meth:`get_token_env_var`).
    """

    def __init__(self, token: str | None = None, **kwargs: object) -> None:
        """Accept an optional auth token.

        Subclasses override this to read their forge-specific environment
        variable defaults (e.g. ``GITHUB_TOKEN``).  The signature exists so
        the :func:`~daily_github_pulse.forges.get_forge` factory can pass
        ``token=`` to any registered client in a type-safe way.

        Args:
            token: Optional API token; ``None`` means "use the default
                environment variable for this forge".
            **kwargs: Forge-specific constructor arguments (e.g.
                ``base_url`` for Gitea instances). Swallowed here; each
                concrete client declares what it accepts.
        """
        self.token = token

    @abstractmethod
    def search_repos(
        self,
        language: str | None = None,
        since_days: int = 1,
        top_n: int = 10,
        keyword: str | None = None,
        keywords: list[str] | None = None,
        keyword_op: str = "AND",
        keyword_not: list[str] | None = None,
        search_in: str = "name,description",
        bool_query: object | None = None,
        query: SearchQuery | None = None,
    ) -> dict[str, list[ForgeRepo]]:
        """Search trending repositories.

        Returns a dict mapping category names (e.g. ``"New Today"``,
        ``"Active Giants"``) to lists of :class:`ForgeRepo`.

        The exact category keys and how they are populated are
        forge-specific: GitHub emits ``"New & Relevant"`` /
        ``"Active & Relevant"`` in search mode or ``"New Today"`` /
        ``"Active Giants"`` in browse mode, while GitLab, Gitea and
        Bitbucket emit only the subset of ``"New & Relevant"`` and
        ``"Active & Relevant"`` that has results (empty categories are
        omitted).

        Args:
            language:    Filter by programming language.
            since_days:  Look-back window in days.
            top_n:       Max results per category.
            keyword:     Single keyword filter (legacy).
            keywords:    Multiple keyword terms.
            keyword_op:  Boolean operator for keywords (``"AND"`` or ``"OR"``).
            keyword_not: Terms to exclude.
            search_in:   Comma-separated fields to search.
            bool_query:  Parsed boolean query AST (Term or BoolNode).
            query:       Preferred ``SearchQuery``; overrides the kwargs above.

        Returns:
            ``dict`` mapping category name to ``list[ForgeRepo]``.

        Raises:
            ValueError: From :func:`resolve_search_query` when the query
                arguments fail validation.
            TypeError: From :func:`resolve_search_query` when ``query`` is
                not a ``SearchQuery``.
            Network and HTTP errors (``RateLimitError``, ``HttpError``,
                ``requests.RequestException``) propagate from the
                forge's search call; individual forges may swallow some
                of these in best-effort paths.
        """
        ...

    @abstractmethod
    def search_developers(
        self,
        language: str | None = None,
        since_days: int = 1,
        top_n: int = 10,
    ) -> list[ForgeUser]:
        """Search trending developers.

        Returns a list of :class:`ForgeUser` sorted by relevance/recency.

        Each forge approximates "trending" differently, and some cannot
        honour all arguments (GitLab and Gitea ignore ``language`` and
        ``since_days``; Bitbucket has no user search at all and returns
        an empty list).

        Args:
            language:   Filter by programming language, if the forge's
                user API supports it.
            since_days: Look-back window in days, if applicable.
            top_n:      Maximum number of users to return.

        Returns:
            ``list`` of :class:`ForgeUser`, at most ``top_n`` entries.

        Raises:
            Network/HTTP errors propagate from the forge's user search
            call (e.g. ``requests.HTTPError`` via ``raise_for_status``,
            or ``RateLimitError``/``HttpError`` when routed through
            :func:`~daily_github_pulse.core.http.get_json`).
        """
        ...

    @abstractmethod
    def fetch_readme(self, full_name: str, max_chars: int = 800) -> str:
        """Fetch the first ``max_chars`` characters of a repo's README.

        Used by the AI relevance filter to provide context to the LLM.

        Args:
            full_name: Repository owner/name, e.g. ``"owner/repo"``.
            max_chars: Maximum number of characters to return.

        Returns:
            The README text truncated to ``max_chars``, or ``""`` when
            the repo has no readable README or the fetch failed.

        Raises:
            Implementations are expected to swallow network errors and
            return ``""`` rather than propagate them, so that AI
            filtering degrades gracefully.
        """
        ...

    @abstractmethod
    def get_token_env_var(self) -> str:
        """Return the environment variable name for this forge's auth token.

        Returns:
            The environment variable name(s) a user must set to
            authenticate with this forge. Bitbucket returns a combined
            string because it needs both a username and an app password.
        """
        ...
