"""AI relevance-filtering package for daily-github-pulse.

This package provides the optional LLM pass that runs after forge
searches: for each candidate repository it assembles the user's
natural-language intent, the repo description, and a README snippet,
asks a chat model whether the repo is relevant, and keeps only the
``YES`` answers.

Backends (selected via the ``AI_PROVIDER`` environment variable):

* OpenAI-compatible chat completions (default) — any endpoint exposing
  ``/chat/completions`` (OpenAI, OpenRouter, Ollama, LM Studio, ...),
  configured through ``AI_API_KEY`` / ``AI_BASE_URL`` / ``AI_MODEL``.
* Anthropic Messages API — configured through ``ANTHROPIC_API_KEY`` /
  ``ANTHROPIC_MODEL``; requires the optional ``anthropic`` package.

Public API re-exported from :mod:`daily_github_pulse.ai.filter`:

* :class:`AIFilterConfig` — provider/model/credential configuration.
* :func:`load_ai_filter_config` — build a config from environment
  variables, or ``None`` when no credentials exist.
* :func:`is_repo_relevant` — ask the LLM about a single repository.
* :func:`apply_ai_filter` — filter whole ``category → repos`` mappings
  with ``"fail"`` or ``"passthrough"`` degradation behaviour.
* :func:`repo_identity` — extract ``(full_name, description)`` from a
  repo payload (dict or ``ForgeRepo``).
"""

from daily_github_pulse.ai.filter import (
    AIFilterConfig,
    apply_ai_filter,
    is_repo_relevant,
    load_ai_filter_config,
    repo_identity,
)

__all__ = [
    "AIFilterConfig",
    "apply_ai_filter",
    "is_repo_relevant",
    "load_ai_filter_config",
    "repo_identity",
]
