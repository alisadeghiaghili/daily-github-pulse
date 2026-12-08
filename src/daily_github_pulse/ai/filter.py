"""LLM-based relevance filtering for search results.

Optional post-search pipeline that asks a chat LLM whether each trending
repository matches the user's natural-language intent (``--ai-filter`` /
``--ai-filter-query`` in the CLI). Per repository the module:

1. extracts ``(full_name, description)`` via :func:`repo_identity`
   (works with both legacy GitHub dicts and ``ForgeRepo`` objects);
2. fetches a README snippet via :func:`fetch_readme_snippet` (forge-aware,
   never raises — unavailable READMEs degrade to ``""``);
3. builds a prompt from :data:`RELEVANCE_SYSTEM_PROMPT` (system) plus a
   user message containing the intent, full name, description, and README
   snippet;
4. calls the configured provider — an OpenAI-compatible chat completions
   endpoint (:func:`call_openai_compatible`, the default) or the Anthropic
   Messages API (:func:`call_anthropic`) — and parses the one-line
   ``YES: reason`` / ``NO: reason`` verdict in :func:`is_repo_relevant`;
5. aggregates per-repo verdicts in :func:`apply_ai_filter`, which supports
   ``"fail"`` (abort on LLM error) and ``"passthrough"`` (show all results
   unfiltered) fallback modes.

Configuration comes from :func:`load_ai_filter_config`, which reads the
environment (the CLI loads a ``.env`` file first via ``python-dotenv``):

* ``AI_PROVIDER`` — ``"openai"`` (default, any OpenAI-compatible API) or
  ``"anthropic"``;
* OpenAI-compatible: ``AI_API_KEY`` (required), ``AI_BASE_URL`` (default
  ``https://api.openai.com/v1``), ``AI_MODEL`` (default ``gpt-4o-mini``);
* Anthropic: ``ANTHROPIC_API_KEY`` (required), ``ANTHROPIC_MODEL``
  (default ``claude-haiku-4-5``), plus the optional ``anthropic`` package.

Public API: :class:`AIFilterConfig`, :func:`load_ai_filter_config`,
:func:`repo_identity`, :func:`fetch_readme_snippet`,
:func:`call_openai_compatible`, :func:`call_anthropic`,
:func:`is_repo_relevant`, :func:`apply_ai_filter`.

This module also re-exports :class:`~daily_github_pulse.core.boolean.BoolNode`
and :class:`~daily_github_pulse.core.boolean.Term` from
``daily_github_pulse.core.boolean`` for backwards-compatible import
paths (see the ``# noqa: F401 re-export surface`` import above).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

import requests

from daily_github_pulse.core.boolean import (  # noqa: F401  re-export surface
    BoolNode,
    Term,
)

RELEVANCE_SYSTEM_PROMPT = (
    "You are a precise relevance classifier for GitHub repositories. "
    "Given a user's intent and a repository's description plus README snippet, "
    "decide if the repository is relevant to the user's intent. "
    "Reply with exactly one line: start with YES or NO, "
    "then a colon and a brief reason (max 15 words). "
    "Example: YES: implements the exact pattern the user described."
)


@dataclass
class AIFilterConfig:
    """
    Configuration for the LLM-based relevance filter.

    Plain dataclass bundle of everything :func:`is_repo_relevant` needs
    to reach one LLM backend: which provider to call, the endpoint/model,
    credentials, and request limits. Instances are normally produced by
    :func:`load_ai_filter_config` from environment variables rather than
    constructed by hand.

    Attributes:
        provider: Backend selector. ``"anthropic"`` routes to
            :func:`call_anthropic`; any other value (the default is
            ``"openai"``) routes to the OpenAI-compatible HTTP client
            :func:`call_openai_compatible`.
        base_url: Root URL of the OpenAI-compatible API. The chat call
            posts to ``f"{base_url}/chat/completions"``, so a trailing
            slash must be absent (``load_ai_filter_config`` strips one).
            Unused for the anthropic provider (set to ``""`` there).
        model: Model identifier sent to the provider, e.g.
            ``"gpt-4o-mini"`` or ``"claude-haiku-4-5"``.
        api_key: API key; sent as ``Bearer`` for OpenAI-compatible
            endpoints and as ``api_key`` for the Anthropic client. An
            empty key will fail at request time, not at construction.
        max_tokens: Completion cap passed as ``max_tokens`` to both
            providers (the relevance verdict is one short line).
        timeout: Per-request timeout in seconds; applied to the
            ``requests`` call and to the ``anthropic`` client.

    Example:
        >>> config = AIFilterConfig(api_key="sk-...", model="gpt-4o-mini")
        >>> relevant, reason = is_repo_relevant(repo, "cli tools", config)
    """

    provider: str = "openai"
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    api_key: str = ""
    max_tokens: int = 64
    timeout: int = 30


def load_ai_filter_config() -> AIFilterConfig | None:
    """
    Build an ``AIFilterConfig`` from environment variables.

    Reads ``AI_PROVIDER`` (stripped, lower-cased; default ``"openai"``)
    and branches:

    * ``"anthropic"``: requires ``ANTHROPIC_API_KEY``; model comes from
      ``ANTHROPIC_MODEL`` (default ``"claude-haiku-4-5"``); ``base_url``
      is left empty because the Anthropic SDK owns its endpoint.
    * Any other value (OpenAI-compatible): requires ``AI_API_KEY``;
      endpoint from ``AI_BASE_URL`` (default ``https://api.openai.com/v1``,
      trailing ``/`` stripped so ``{base_url}/chat/completions`` stays
      well-formed); model from ``AI_MODEL`` (default ``"gpt-4o-mini"``).

    All values are ``.strip()``-ed. The CLI loads a ``.env`` file via
    ``python-dotenv`` before calling this, so credentials may come from
    the project ``.env`` as well as the process environment.

    Returns:
        A populated :class:`AIFilterConfig` when the selected provider's
        API key is present, otherwise ``None`` (callers such as the CLI
        treat ``None`` as "no AI credentials" and apply their own
        fail/passthrough policy).

    Example:
        >>> config = load_ai_filter_config()  # doctest: +SKIP
        >>> config.provider if config else "AI disabled"
        'openai'
    """
    provider = os.getenv("AI_PROVIDER", "openai").strip().lower()

    if provider == "anthropic":
        api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        model = os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5").strip()
        if not api_key:
            return None
        return AIFilterConfig(
            provider="anthropic",
            base_url="",
            model=model,
            api_key=api_key,
        )

    api_key = os.getenv("AI_API_KEY", "").strip()
    base_url = os.getenv("AI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
    model = os.getenv("AI_MODEL", "gpt-4o-mini").strip()
    if not api_key:
        return None
    return AIFilterConfig(
        provider="openai",
        base_url=base_url,
        model=model,
        api_key=api_key,
    )


def repo_identity(repo) -> tuple[str, str]:
    """
    Extract ``(full_name, description)`` from a repo payload.

    Normalises the two repo shapes the pipeline accepts:

    * :class:`~daily_github_pulse.forges.base.ForgeRepo` — returns its
      ``full_name`` attribute and ``description`` (``""`` when ``None``).
    * ``dict`` (legacy GitHub payload) — returns ``repo["full_name"]``
      and ``repo.get("description") or ""``.

    Anything else is rejected.

    Args:
        repo: Mapping with ``full_name`` / ``description`` keys, or a
            ``ForgeRepo`` instance.

    Returns:
        ``(full_name, description)``; description is ``""`` when missing
        or ``None``.

    Raises:
        ValueError: If *repo* is neither a ``ForgeRepo`` nor a ``dict``.
        KeyError: If *repo* is a ``dict`` without a ``"full_name"`` key
            (direct subscript access; the error is not converted).

    Example:
        >>> repo_identity({"full_name": "a/b", "description": None})
        ('a/b', '')
    """
    from daily_github_pulse.forges.base import ForgeRepo

    if isinstance(repo, ForgeRepo):
        return repo.full_name, (repo.description or "")
    if isinstance(repo, dict):
        return repo["full_name"], (repo.get("description") or "")
    raise ValueError(f"Unsupported repo type for identity: {type(repo)!r}")


def fetch_readme_snippet(
    full_name: str,
    max_chars: int = 800,
    token: str | None = None,
    forge: str | None = None,
    gitea_url: str | None = None,
) -> str:
    """
    Fetch the first ``max_chars`` characters of a repo's README.

    Two dispatch paths:

    * **Non-GitHub forge** (*forge* set and not ``"github"``): lazily
      import :func:`daily_github_pulse.forges.get_forge`, build a client
      for *forge* (for ``"gitea"`` with *gitea_url* given, point it at
      ``f"{gitea_url.rstrip('/')}/api/v1`` so the snippet comes from the
      user's own instance, not gitea.com), and call its ``fetch_readme``.
      No token is forwarded here — the forge client falls back to its own
      environment variable (``GITLAB_TOKEN``, ``GITEA_TOKEN``, ...). The
      entire path is wrapped in ``except Exception`` and returns ``""``
      on any failure (unknown forge, network error, API error).
    * **GitHub** (*forge* is ``None`` or ``"github"``): ``GET``
      ``https://api.github.com/repos/{full_name}/readme`` with
      ``Accept: application/vnd.github.raw+json`` and a 10-second
      timeout. The ``Authorization: Bearer`` header is set from *token*
      or, when that is ``None``/empty, from the ``GITHUB_TOKEN``
      environment variable. A ``404`` (no README) returns ``""``; any
      other non-2xx status raises ``requests.HTTPError`` via
      ``raise_for_status()``, which is caught below.

    This function never propagates request failures: ``requests``
    exceptions and ``UnicodeDecodeError`` are swallowed and ``""``
    returned, so callers can treat an empty string as "no README
    available" and keep filtering with description-only context.

    Args:
        full_name: Repository full name, e.g. ``"owner/repo"``.
        max_chars: Maximum characters of README text to return (the raw
            response body is sliced to this length).
        token: Optional GitHub token for the GitHub path; falls back to
            the ``GITHUB_TOKEN`` environment variable when ``None``.
        forge:  Optional forge identifier.  When set and not ``"github"``
                the corresponding forge client's ``fetch_readme()`` is
                used instead of the hardcoded GitHub endpoint.
        gitea_url: Optional custom Gitea/Codeberg base URL (as passed to
                ``--gitea-url``); forwarded to the Gitea client so README
                snippets come from the user's instance, not gitea.com.

    Returns:
        README snippet (up to *max_chars* characters), or ``""`` if
        unavailable, missing, or any error occurred.

    Example:
        >>> snippet = fetch_readme_snippet("psf/requests")  # doctest: +SKIP
        >>> len(snippet) <= 800
        True
    """
    if forge and forge != "github":
        try:
            from daily_github_pulse.forges import get_forge

            client_kwargs = {}
            if forge == "gitea" and gitea_url:
                client_kwargs["base_url"] = f"{gitea_url.rstrip('/')}/api/v1"
            client = get_forge(forge, **client_kwargs)
            return client.fetch_readme(full_name, max_chars=max_chars)
        except Exception:
            return ""

    import os as _os

    headers = {"Accept": "application/vnd.github.raw+json"}
    effective = token or _os.getenv("GITHUB_TOKEN")
    if effective:
        headers["Authorization"] = f"Bearer {effective}"

    try:
        resp = requests.get(
            f"https://api.github.com/repos/{full_name}/readme",
            headers=headers,
            timeout=10,
        )
        if resp.status_code == 404:
            return ""
        resp.raise_for_status()
        return resp.text[:max_chars]
    except (requests.RequestException, UnicodeDecodeError):
        return ""


def call_openai_compatible(
    config: AIFilterConfig,
    system_prompt: str,
    user_message: str,
) -> str:
    """
    Call any OpenAI-compatible chat completions endpoint.

    Issues a single ``POST`` to ``f"{config.base_url}/chat/completions"``
    with ``Authorization: Bearer {config.api_key}`` and a JSON body
    containing ``model``, the two-message conversation (system + user),
    ``max_tokens`` from the config, and ``temperature: 0`` for
    deterministic verdicts. The request uses ``timeout=config.timeout``
    seconds. There is no retry loop: one attempt per call.

    On success, extracts and strips
    ``data["choices"][0]["message"]["content"]`` from the JSON response.

    Args:
        config: Backend configuration (endpoint, model, key, limits).
        system_prompt: System-message content (e.g.
            :data:`RELEVANCE_SYSTEM_PROMPT`).
        user_message: User-message content (the assembled relevance
            prompt).

    Returns:
        The assistant's reply text, stripped of surrounding whitespace.

    Raises:
        requests.HTTPError: If the endpoint returns a non-2xx status
            (``raise_for_status``); also for 401/403 bad-key errors.
        requests.RequestException: Network/DNS/timeout failures
            (propagates from ``requests.post``).
        ValueError: If the HTTP call succeeds but the JSON body lacks
            ``choices[0].message.content`` (``KeyError``/``IndexError``
            are re-raised as ``ValueError`` with the raw payload in the
            message). Malformed JSON raises ``requests.exceptions.
            JSONDecodeError`` (a ``RequestException`` subclass) instead.

    Example:
        >>> config = AIFilterConfig(api_key="sk-...")
        >>> reply = call_openai_compatible(config, "Be terse.", "Hi")
    """
    resp = requests.post(
        f"{config.base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": config.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "max_tokens": config.max_tokens,
            "temperature": 0,
        },
        timeout=config.timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    try:
        return data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError) as exc:
        raise ValueError(f"Unexpected LLM response shape: {data}") from exc


def call_anthropic(
    config: AIFilterConfig,
    system_prompt: str,
    user_message: str,
) -> str:
    """
    Call the Anthropic Messages API.

    Lazily imports the optional ``anthropic`` package (raising a
    helpful ``ImportError`` with install instructions when it is
    missing), constructs an ``Anthropic`` client with
    ``api_key=config.api_key`` and ``timeout=config.timeout``, and issues
    one ``messages.create`` call carrying ``model``, ``max_tokens``, the
    system prompt, and a single user message. ``config.base_url`` is
    intentionally ignored — the SDK owns the endpoint.

    The reply text is taken from the first content block only
    (``msg.content[0]``); since ``content`` is a union of block types,
    the block's ``.text`` attribute is read via ``getattr`` and must be
    a ``str``, otherwise a ``RuntimeError`` is raised.

    Args:
        config: Backend configuration (key, model, limits).
        system_prompt: System-prompt content for the Messages API.
        user_message: The assembled relevance prompt (user turn).

    Returns:
        The assistant's reply text, stripped of surrounding whitespace.

    Raises:
        ImportError: If the ``anthropic`` package is not installed
            (chained from the original ``ImportError``, with a
            ``pip install anthropic`` hint).
        RuntimeError: If the first response content block carries no
            ``text`` string (e.g. a tool-use or thinking block); the
            block's type name is included in the message.
        anthropic API errors: Any SDK-raised exception (authentication,
            rate limit, API error, timeout) propagates unchanged —
            callers such as :func:`is_repo_relevant` wrap it in a
            ``RuntimeError``.
        IndexError: If ``msg.content`` is an empty list (direct
            ``msg.content[0]`` subscript; not converted).

    Example:
        >>> config = AIFilterConfig(provider="anthropic",
        ...                        api_key="sk-ant-...",
        ...                        model="claude-haiku-4-5")
        >>> reply = call_anthropic(config, "Be terse.", "Hi")
    """
    try:
        import anthropic as _anthropic  # type: ignore
    except ImportError as exc:
        raise ImportError(
            "The 'anthropic' package is required for AI_PROVIDER=anthropic. "
            "Install it with: pip install anthropic"
        ) from exc

    client = _anthropic.Anthropic(
        api_key=config.api_key,
        timeout=config.timeout,
    )
    msg = client.messages.create(
        model=config.model,
        max_tokens=config.max_tokens,
        system=system_prompt,
        messages=[{"role": "user", "content": user_message}],
    )
    # ``content`` is a union of block types; only text blocks carry .text.
    block = msg.content[0]
    text = getattr(block, "text", None)
    if not isinstance(text, str):
        raise RuntimeError(
            f"Anthropic response contained no text block (got {type(block).__name__})"
        )
    return text.strip()


def is_repo_relevant(
    repo,
    query: str,
    config: AIFilterConfig,
    gitea_url: str | None = None,
) -> tuple[bool, str]:
    """
    Ask the LLM whether a repository is relevant to ``query``.

    Full per-repo pipeline:

    1. :func:`repo_identity` extracts ``(full_name, description)``;
       the description is stripped.
    2. The forge is determined for README dispatch: ``ForgeRepo`` inputs
       carry ``.forge``; legacy dicts are *guessed* from substring
       matches in ``html_url`` (``"gitlab"`` → gitlab, ``"gitea"`` or
       ``"codeberg"`` → gitea, ``"bitbucket"`` → bitbucket, otherwise
       ``None`` meaning the GitHub path).
    3. :func:`fetch_readme_snippet` fetches up to the default 800
       characters of README (never raises; ``""`` when unavailable — no
       token is passed, so the GitHub path uses ``GITHUB_TOKEN`` from
       the environment and other forges use their own env vars).
    4. The user message is assembled as::

           User intent: {query}

           Repository: {full_name}
           Description: {description or 'N/A'}
           README snippet:
           {readme or 'N/A'}

       and sent with :data:`RELEVANCE_SYSTEM_PROMPT` as the system
       prompt — via :func:`call_anthropic` when
       ``config.provider == "anthropic"``, otherwise via
       :func:`call_openai_compatible`.
    5. Verdict parsing: ``relevant`` is ``True`` iff the raw reply
       (upper-cased) starts with ``"YES"`` — so ``"MAYBE ..."`` counts
       as not relevant. ``reason`` is the text after the first ``":"``
       (stripped) when the reply contains a colon, else the whole reply.

    Args:
        repo:   Repository dict (legacy GitHub payload), or ``ForgeRepo``.
        query:  Natural-language description of user intent.
        config: Backend credentials and model.
        gitea_url: Optional custom Gitea/Codeberg base URL, forwarded to
            :func:`fetch_readme_snippet` for Gitea-forge READMEs.

    Returns:
        ``(relevant, reason)`` — boolean verdict plus the model's brief
        justification (or the raw reply when no colon was present).

    Raises:
        RuntimeError: Wraps *any* exception from the LLM call (network,
            auth, malformed response, missing ``anthropic`` package) as
            ``RuntimeError(f"LLM call failed for {full_name}: {exc}")``,
            chained from the original. Note this wrapping happens only
            around the provider call.
        ValueError: Propagated un-wrapped from :func:`repo_identity` for
            unsupported repo types (raised before the ``try`` block).
        KeyError: Propagated un-wrapped from :func:`repo_identity` when
            a dict repo lacks ``"full_name"``.

    Example:
        >>> config = load_ai_filter_config()  # doctest: +SKIP
        >>> relevant, reason = is_repo_relevant(  # doctest: +SKIP
        ...     repo, "fast CLI json parser", config)
        >>> print(relevant, reason)  # doctest: +SKIP
        True implements the exact pattern the user described
    """
    full_name, description_raw = repo_identity(repo)
    description = description_raw.strip()
    # Determine forge for README dispatch (ForgeRepo has .forge; dict may have 'html_url')
    forge = None
    from daily_github_pulse.forges.base import ForgeRepo as _FR

    if isinstance(repo, _FR):
        forge = repo.forge
    elif isinstance(repo, dict):
        html_url = repo.get("html_url", "")
        if "gitlab" in html_url:
            forge = "gitlab"
        elif "gitea" in html_url or "codeberg" in html_url:
            forge = "gitea"
        elif "bitbucket" in html_url:
            forge = "bitbucket"
    readme = fetch_readme_snippet(full_name, forge=forge, gitea_url=gitea_url)

    user_message = (
        f"User intent: {query}\n\n"
        f"Repository: {full_name}\n"
        f"Description: {description or 'N/A'}\n"
        f"README snippet:\n{readme or 'N/A'}"
    )

    try:
        if config.provider == "anthropic":
            raw = call_anthropic(config, RELEVANCE_SYSTEM_PROMPT, user_message)
        else:
            raw = call_openai_compatible(config, RELEVANCE_SYSTEM_PROMPT, user_message)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"LLM call failed for {full_name}: {exc}") from exc

    upper = raw.upper()
    relevant = upper.startswith("YES")
    reason = raw.split(":", 1)[-1].strip() if ":" in raw else raw
    return relevant, reason


def apply_ai_filter(
    repos_by_category: dict,
    query: str,
    config: AIFilterConfig,
    fallback: str = "fail",
    verbose: bool = True,
    gitea_url: str | None = None,
) -> dict:
    """
    Filter categories to only LLM-relevant repositories.

    Iterates every category and every repo in *repos_by_category*,
    asking :func:`is_repo_relevant` for a verdict, and builds a new dict
    with the same category keys mapping to the lists of repos judged
    relevant (order preserved).

    Degradation behaviour on LLM failure (``is_repo_relevant`` raising
    ``RuntimeError``):

    * ``fallback="fail"`` (default): the ``RuntimeError`` is re-raised
      immediately, aborting the whole filter — the CLI turns this into an
      exit code 1.
    * ``fallback="passthrough"``: a ``⚠ LLM unavailable — showing all
      results unfiltered.`` warning (including the wrapped error text) is
      printed to stderr and the **original** *repos_by_category* object is
      returned immediately — unfiltered, and not a copy; categories not
      yet processed are skipped.

    Only ``RuntimeError`` triggers the fallback policy. Exceptions that
    escape earlier in the pipeline — ``ValueError``/``KeyError`` from
    :func:`repo_identity` for malformed repo payloads — propagate
    regardless of *fallback*.

    Args:
        repos_by_category: Search output mapping category → repos
            (lists of dicts or ``ForgeRepo``).
        query:             Natural-language relevance query passed to
                             the LLM for every repo.
        config:            LLM backend config from
                             :func:`load_ai_filter_config`.
        fallback:          ``"fail"`` or ``"passthrough"`` (any other
                            value is rejected before any network call).
        verbose:           When true, print a per-repo ``✓``/``✗`` line
                            with the repo full name and the model's
                            reason to stderr.
        gitea_url:         Custom Gitea base URL for README snippets,
                            forwarded to :func:`is_repo_relevant`.

    Returns:
        New dict with the same structure as *repos_by_category*,
        containing only the relevant repos (or the original unfiltered
        dict when passthrough kicks in mid-run).

    Raises:
        ValueError: If *fallback* is not ``"fail"`` or ``"passthrough"``
            (validated up front).
        RuntimeError: An LLM call failed and *fallback* is ``"fail"``
            (the per-repo ``RuntimeError`` from :func:`is_repo_relevant`,
            re-raised unchanged).

    Example:
        >>> config = load_ai_filter_config()  # doctest: +SKIP
        >>> filtered = apply_ai_filter(  # doctest: +SKIP
        ...     repos_by_category,
        ...     query="cli tools for git",
        ...     config=config,
        ...     fallback="passthrough",
        ... )
    """
    if fallback not in ("fail", "passthrough"):
        raise ValueError(
            f"Invalid fallback '{fallback}'. Valid options: 'fail', 'passthrough'."
        )

    filtered: dict = {}

    for category, repos in repos_by_category.items():
        kept: list = []
        for repo in repos:
            try:
                relevant, reason = is_repo_relevant(
                    repo, query, config, gitea_url=gitea_url
                )
            except RuntimeError as exc:
                if fallback == "passthrough":
                    print(
                        "  ⚠  LLM unavailable — showing all results unfiltered.\n"
                        f"     ({exc})",
                        file=sys.stderr,
                    )
                    return repos_by_category
                raise

            if verbose:
                mark = "✓" if relevant else "✗"
                full_name, _ = repo_identity(repo)
                print(f"  {mark} {full_name}  — {reason}", file=sys.stderr)
            if relevant:
                kept.append(repo)

        filtered[category] = kept

    return filtered
