"""
forges/registry.py — Forge-name → client-class registry (leaf module).

This module imports nothing else from the package on purpose: concrete
client modules (``github``, ``gitlab``, ``gitea``, ``bitbucket``)
register themselves here via :func:`register_forge` without importing
the package ``__init__``, so the lazy client imports inside
:func:`daily_github_pulse.forges.get_forge` cannot form an import
cycle. The package ``__init__`` re-exports ``FORGE_REGISTRY``,
``DEFAULT_FORGE`` and :func:`register_forge`, so the public surface
``daily_github_pulse.forges.*`` is unchanged.

Key exports: ``FORGE_REGISTRY``, ``DEFAULT_FORGE``,
:func:`register_forge`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .base import ForgeClient

# Registry: forge name → ForgeClient subclass
FORGE_REGISTRY: dict[str, type[ForgeClient]] = {}

# Default forge when none is specified
DEFAULT_FORGE = "github"


def register_forge(name: str):
    """Decorator to register a forge client class.

    Associates the decorated :class:`ForgeClient` subclass with *name* in
    :data:`FORGE_REGISTRY` and returns the class unchanged, so the
    decorator can be stacked directly on the class definition. Modules are
    imported lazily by
    :func:`daily_github_pulse.forges._ensure_forges_imported`, so
    registration happens on first use of the factory or the listing
    helpers rather than at package import time.

    Usage::

        @register_forge("github")
        class GitHubClient(ForgeClient):
            ...

    Args:
        name: Forge identifier to register the client class under (e.g.
            ``"github"``). Later registrations with the same name
            overwrite earlier ones.

    Returns:
        A decorator that stores *cls* in ``FORGE_REGISTRY[name]`` and
        returns the class itself.
    """
    def decorator(cls: type[ForgeClient]):
        """Store *cls* under the registered forge name and return it."""
        FORGE_REGISTRY[name] = cls
        return cls
    return decorator