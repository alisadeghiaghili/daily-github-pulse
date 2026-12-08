"""
Shared HTTP session helpers and rate-limit-aware JSON access.

Centralises how every forge client talks to its API: session creation
with auth headers (:func:`open_session`) and a single request wrapper
(:func:`get_json`) that classifies rate-limit responses (429, or 403
with exhausted quota) into :class:`RateLimitError` and other HTTP
failures into :class:`HttpError`. Both error types subclass
``RuntimeError`` and carry structured context (``retry_after`` /
``status_code``) so the CLI can print forge-specific guidance instead
of raw tracebacks.

Key public exports: :class:`HttpError`, :class:`RateLimitError`,
:func:`open_session`, :func:`get_json`, plus the :data:`DEFAULT_TIMEOUT`
constant (default request timeout in seconds).
"""

from __future__ import annotations

from typing import Any

import requests

DEFAULT_TIMEOUT = 15


class RateLimitError(RuntimeError):
    """Raised when an API responds with an exhausted rate limit.

    Subclasses :class:`RuntimeError` so callers can catch all core
    network errors with one ``except`` clause. Carries the server's
    ``Retry-After`` header value (when present) as a back-off hint.

    Attributes:
        retry_after: Raw ``Retry-After`` header value, or ``None``
            when the limiting response carried no such header.
    """

    def __init__(self, message: str, *, retry_after: str | None = None) -> None:
        """Initialise the error with a message and optional back-off hint.

        Args:
            message: Human-readable description; becomes the exception
                message (``str(exc)``).
            retry_after: Raw ``Retry-After`` header value from the
                limiting response, or ``None``. Keyword-only.
        """
        super().__init__(message)
        self.retry_after = retry_after


class HttpError(RuntimeError):
    """Raised for non-rate-limit HTTP failures after response inspection.

    Carries the HTTP status code so callers can branch on it without
    re-parsing the message. The message itself includes the status and
    the first 200 characters of the response body.

    Attributes:
        status_code: HTTP status code of the failing response.
    """

    def __init__(self, message: str, *, status_code: int) -> None:
        """Initialise the error with a message and HTTP status code.

        Args:
            message: Human-readable description; becomes the exception
                message (``str(exc)``).
            status_code: HTTP status code of the failing response.
                Keyword-only.
        """
        super().__init__(message)
        self.status_code = status_code


def open_session(
    token: str | None = None,
    *,
    extra_headers: dict[str, str] | None = None,
    bearer: bool = True,
) -> requests.Session:
    """
    Create a configured ``requests.Session``.

    Applies, in order:

    #. When *token* is truthy and *bearer* is true, sets
       ``Authorization: Bearer <token>``.
    #. Merges *extra_headers* into the session headers (overwriting
       same-named headers, including ``Authorization``).
    #. Sets ``User-Agent: daily-github-pulse`` only if not already
       present (``setdefault``), so callers can override it via
       *extra_headers*.

    Note that a *token* passed with ``bearer=False`` is silently
    ignored — callers of forges that use a custom auth header must
    pass the credential through *extra_headers* instead.

    Args:
        token: Optional API token.
        extra_headers: Additional headers merged into the session.
        bearer: Use Bearer scheme (GitHub/OpenAI). Set false for forges
            that use a custom header (callers should pass that via
            extra_headers). Default ``True``.

    Returns:
        An open :class:`requests.Session` ready for :func:`get_json`.
    """
    session = requests.Session()
    if token and bearer:
        session.headers["Authorization"] = f"Bearer {token}"
    if extra_headers:
        session.headers.update(extra_headers)
    session.headers.setdefault("User-Agent", "daily-github-pulse")
    return session


def _is_rate_limited(response: requests.Response) -> bool:
    """Return True when the response looks like an exhausted rate limit.

    Heuristic used by :func:`get_json`. A response counts as rate-
    limited when any of the following hold:

    #. its status is 429;
    #. its status is 403 with ``X-RateLimit-Remaining: 0``;
    #. its status is 403 whose lower-cased body contains the substring
       ``"rate limit"``.

    Any other 403 (e.g. a permissions error) is *not* treated as rate
    limiting.

    Args:
        response: Response to classify.

    Returns:
        True for rate-limit responses, False otherwise.
    """
    if response.status_code == 429:
        return True
    if response.status_code != 403:
        return False
    remaining = response.headers.get("X-RateLimit-Remaining")
    if remaining == "0":
        return True
    body = (response.text or "").lower()
    return "rate limit" in body


def get_json(
    session: requests.Session,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    method: str = "GET",
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    """
    Perform an HTTP request and return parsed JSON.

    Issues *method* against *url* through *session* (so session-level
    auth and headers apply), then classifies the response:

    #. Rate-limited (see :func:`_is_rate_limited`) →
       :class:`RateLimitError`, with the ``Retry-After`` header value
       attached when present.
    #. Any other non-success status → :class:`HttpError` whose message
       includes the status code and the first 200 characters of the
       response body.
    #. Success → ``response.json()``.

    Args:
        session: Configured session from :func:`open_session`.
        url: Absolute request URL.
        params: Query string parameters, or ``None``. Default ``None``.
        timeout: Request timeout in seconds. Default
            :data:`DEFAULT_TIMEOUT` (15).
        method: HTTP method. Default ``"GET"``.
        json_body: Optional JSON body (sent via ``json=``, so
            ``Content-Type: application/json`` is set automatically),
            for POST/PUT. Default ``None``.
        headers: Optional per-request headers merged over the session
            headers. Default ``None``.

    Returns:
        Parsed JSON payload (dict, list, or scalar).

    Raises:
        RateLimitError: On 429, or 403 with exhausted quota.
        HttpError: On other non-success status codes.
        requests.RequestException: On transport failures (DNS,
            connection, timeout), and when a success response body is
            not valid JSON (``requests.exceptions.JSONDecodeError``
            subclasses :class:`requests.RequestException`).
    """
    response = session.request(
        method,
        url,
        params=params,
        json=json_body,
        headers=headers,
        timeout=timeout,
    )
    if _is_rate_limited(response):
        retry_after = response.headers.get("Retry-After")
        raise RateLimitError(
            f"Rate limit exceeded for {url}. "
            "Authenticate with a token or wait before retrying.",
            retry_after=retry_after,
        )
    if not response.ok:
        raise HttpError(
            f"HTTP {response.status_code} for {url}: {response.text[:200]}",
            status_code=response.status_code,
        )
    return response.json()
