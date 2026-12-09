"""Cache helpers for API dependency providers."""

from collections.abc import Callable
from functools import lru_cache
from typing import ParamSpec, Protocol, TypeVar, cast

from qdash.api.lib.auth_cache import clear_auth_caches

P = ParamSpec("P")
R = TypeVar("R")
R_co = TypeVar("R_co", covariant=True)


class CachedDependencyProvider(Protocol[P, R_co]):
    """Callable dependency provider with an attached cache clear hook."""

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> R_co: ...

    def cache_clear(self) -> None: ...


_cached_dependency_providers: list[CachedDependencyProvider[..., object]] = []


def cached_dependency_provider(func: Callable[P, R]) -> CachedDependencyProvider[P, R]:
    """Cache and register a dependency provider for centralized reset."""
    # lru_cache erases the parameter list to hashable arguments; restore the provider's.
    cached = cast("CachedDependencyProvider[P, R]", lru_cache(maxsize=1)(func))
    _cached_dependency_providers.append(cached)
    return cached


def clear_dependency_caches() -> None:
    """Clear all registered dependency provider caches and the auth lookup caches."""
    for provider in _cached_dependency_providers:
        provider.cache_clear()
    clear_auth_caches()
