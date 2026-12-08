"""
forges/__init__.py — Forge registry and factory.

Package entry point for the ``forges`` subpackage, which holds one API
client per code-hosting platform behind the :class:`ForgeClient` ABC
(defined in ``forges/base.py``). Each concrete module (``github``,
``gitlab``, ``gitea``, ``bitbucket``) registers its client class at import
time via the :func:`register_forge` decorator, populating ``FORGE_REGISTRY``.

This module provides:

* ``FORGE_REGISTRY`` — mapping of forge name to ``ForgeClient`` subclass.
* ``DEFAULT_FORGE`` — the forge name used when the user does not pick one.
* :func:`register_forge` — decorator that adds a client class to the registry.
* :func:`get_forge` — factory that instantiates a client by name (the
  function the CLI and AI filter use).
* :func:`list_forges` — sorted list of registered forge names.
* :func:`_ensure_forges_imported` — lazy import helper that triggers the
  registration decorators without creating import cycles.

Key exports: :func:`get_forge`, :func:`list_forges`, ``FORGE_REGISTRY``,
``DEFAULT_FORGE``.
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
    imported lazily by :func:`_ensure_forges_imported`, so registration
    happens on first use of the factory or the listing helpers rather than
    at package import time.

    Usage::

        @register_forge("github")
        class GitHubClient(ForgeClient):
            ...

    Args:
        name: Forge identifier to register the class under (e.g.
            ``"github"``, ``"gitlab"``, ``"gitea"``, ``"bitbucket"``).
            Later registrations with the same name overwrite earlier ones.

    Returns:
        A decorator that stores ``cls`` in ``FORGE_REGISTRY[name]`` and
        returns ``cls`` itself.
    """
    def decorator(cls: type[ForgeClient]) -> type[ForgeClient]:
        """Store *cls* under the registered forge name and return it."""
        FORGE_REGISTRY[name] = cls
        return cls
    return decorator


def get_forge(name: str, token: str | None = None, **kwargs) -> ForgeClient:
    """Factory: return an initialized ForgeClient for the given forge.

    Looks up *name* in :data:`FORGE_REGISTRY` (importing all forge modules
    first if necessary) and constructs the registered class with *token*
    and any extra forge-specific keyword arguments.

    Args:
        name:  Forge identifier (``"github"``, ``"gitlab"``, ``"gitea"``,
               ``"bitbucket"``).
        token: Optional auth token override. If ``None``, the forge's
               default env var is checked.
        **kwargs: Additional forge-specific arguments (e.g. ``base_url``
                  for Gitea instances).

    Returns:
        An initialized :class:`ForgeClient` instance.

    Raises:
        ValueError: If the forge name is not registered. The message lists
            the currently available forge names.
    """
    # Ensure all forges are imported (triggers registration)
    _ensure_forges_imported()

    if name not in FORGE_REGISTRY:
        available = ", ".join(sorted(FORGE_REGISTRY.keys()))
        raise ValueError(
            f"Unknown forge: {name!r}. Available: {available}"
        )

    cls = FORGE_REGISTRY[name]
    return cls(token=token, **kwargs)


def list_forges() -> list[str]:
    """Return a sorted list of registered forge names.

    Ensures all forge modules are imported first so the result reflects
    every client decorated with :func:`register_forge`.

    Returns:
        Alphabetically sorted forge identifiers, e.g.
        ``["bitbucket", "gitea", "github", "gitlab"]``.
    """
    _ensure_forges_imported()
    return sorted(FORGE_REGISTRY.keys())


def _ensure_forges_imported():
    """Import all forge modules to trigger registration decorators.

    Each ``from . import <forge>`` executes that module, whose
    ``@register_forge(...)`` decorator adds its client class to
    :data:`FORGE_REGISTRY`. The imports are function-local (lazy) to
    avoid circular dependencies between this package and the concrete
    forge modules, which import :func:`register_forge` from here.

    Returns:
        ``None``; side effect is a populated ``FORGE_REGISTRY``.
    """
    # Lazy import to avoid circular dependencies
    from . import github  # noqa: F401
    from . import gitlab  # noqa: F401
    from . import gitea  # noqa: F401
    from . import bitbucket  # noqa: F401
