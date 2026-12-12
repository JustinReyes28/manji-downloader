"""Adapter registry, entry-point discovery, and URL routing."""

from __future__ import annotations

import importlib.metadata
import inspect
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Protocol, cast
from urllib.parse import urlsplit

from manji.adapters.base import SiteMetadata, SourceAdapter
from manji.errors import UnsupportedSiteError

_ALLOWED_SCHEMES = frozenset({"http", "https"})
ENTRY_POINT_GROUP = "manji.adapters"
_ADAPTER_METHODS = (
    "get_site_metadata",
    "can_handle",
    "validate_access",
    "resolve_series_catalog",
    "resolve_episode_variants",
)


class EntryPointLike(Protocol):
    """Minimal entry-point shape matching ``importlib.metadata.EntryPoint``."""

    @property
    def name(self) -> str: ...

    def load(self) -> object: ...


@dataclass(frozen=True, slots=True)
class PluginLoadResult:
    """Summary of plugin entry-point discovery."""

    loaded: tuple[str, ...]
    warnings: tuple[str, ...]


def _read_metadata(adapter: SourceAdapter) -> SiteMetadata:
    metadata = adapter.get_site_metadata()
    if not isinstance(metadata, SiteMetadata):
        raise ValueError("Adapter get_site_metadata() must return SiteMetadata.")
    return metadata


def _has_adapter_methods(obj: object) -> bool:
    return all(callable(getattr(obj, attr, None)) for attr in _ADAPTER_METHODS)


def _instantiate_adapter(
    target: object,
    *,
    client: object | None,
    config: object | None,
) -> SourceAdapter:
    if not isinstance(target, type) and _has_adapter_methods(target):
        return cast(SourceAdapter, target)
    if not callable(target):
        raise TypeError(f"Entry point target {target!r} is neither a SourceAdapter nor callable.")

    signature = inspect.signature(target)
    parameters = signature.parameters
    accepts_kwargs = any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in parameters.values()
    )
    kwargs: dict[str, object] = {}
    if accepts_kwargs or (
        "client" in parameters
        and parameters["client"].kind
        in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    ):
        kwargs["client"] = client
    if accepts_kwargs or (
        "config" in parameters
        and parameters["config"].kind
        in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    ):
        kwargs["config"] = config

    instance = target(**kwargs)
    if not _has_adapter_methods(instance):
        raise TypeError(
            f"Entry point target {target!r} returned {instance!r}, "
            "which does not implement SourceAdapter."
        )
    return cast(SourceAdapter, instance)


class AdapterRegistry:
    """Ordered collection of site adapters with URL routing."""

    def __init__(self) -> None:
        self._adapters: list[SourceAdapter] = []
        self._lock = threading.Lock()

    def register(self, adapter: SourceAdapter) -> None:
        metadata = _read_metadata(adapter)
        with self._lock:
            for existing in self._adapters:
                if _read_metadata(existing).id == metadata.id:
                    raise ValueError(f"Adapter {metadata.id!r} is already registered.")
            self._adapters.append(adapter)

    def load_entry_points(
        self,
        *,
        group: str = ENTRY_POINT_GROUP,
        client: object | None = None,
        config: object | None = None,
        entry_points_fn: Callable[..., Iterable[EntryPointLike]] | None = None,
    ) -> PluginLoadResult:
        """Discover and register external adapter plugins from Python entry points."""

        discover = entry_points_fn or importlib.metadata.entry_points
        raw_entry_points = discover(group=group)
        sorted_entry_points = sorted(raw_entry_points, key=lambda ep: ep.name)

        loaded: list[str] = []
        warnings: list[str] = []
        for entry_point in sorted_entry_points:
            try:
                target = entry_point.load()
                adapter = _instantiate_adapter(target, client=client, config=config)
                metadata = _read_metadata(adapter)
                with self._lock:
                    already = any(
                        _read_metadata(existing).id == metadata.id for existing in self._adapters
                    )
                    if already:
                        continue
                    self._adapters.append(adapter)
                loaded.append(metadata.id)
            except Exception as error:
                warnings.append(f"Failed to load adapter entry point {entry_point.name!r}: {error}")

        return PluginLoadResult(loaded=tuple(loaded), warnings=tuple(warnings))

    def resolve_for_url(self, url: str) -> SourceAdapter:
        parsed = urlsplit(url.strip())
        if parsed.scheme.lower() not in _ALLOWED_SCHEMES or not parsed.netloc:
            raise UnsupportedSiteError(
                f"Unsupported URL {url!r}. Provide a complete http or https URL."
            )
        with self._lock:
            adapters = tuple(self._adapters)
        for adapter in adapters:
            if adapter.can_handle(url):
                return adapter
        raise UnsupportedSiteError(
            f"No adapter supports {url!r}. Run 'manji adapters list' to see supported sites."
        )

    def list_supported_sites(self) -> tuple[SiteMetadata, ...]:
        with self._lock:
            adapters = tuple(self._adapters)
        return tuple(
            sorted((_read_metadata(adapter) for adapter in adapters), key=lambda meta: meta.id)
        )

    def get(self, site_id: str) -> SourceAdapter | None:
        with self._lock:
            adapters = tuple(self._adapters)
        for adapter in adapters:
            if _read_metadata(adapter).id == site_id:
                return adapter
        return None

    def clear(self) -> None:
        with self._lock:
            self._adapters.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._adapters)


_registry = AdapterRegistry()
_registry_lock = threading.Lock()


def get_registry() -> AdapterRegistry:
    """Return the process-wide registry used by the CLI."""

    return _registry


def reset_registry() -> None:
    """Clear the process-wide registry. Intended for tests and app wiring."""

    global _registry
    with _registry_lock:
        _registry = AdapterRegistry()


def register(adapter: SourceAdapter) -> None:
    get_registry().register(adapter)


def load_entry_points(
    *,
    group: str = ENTRY_POINT_GROUP,
    client: object | None = None,
    config: object | None = None,
    entry_points_fn: Callable[..., Iterable[EntryPointLike]] | None = None,
) -> PluginLoadResult:
    return get_registry().load_entry_points(
        group=group,
        client=client,
        config=config,
        entry_points_fn=entry_points_fn,
    )


def resolve_for_url(url: str) -> SourceAdapter:
    return get_registry().resolve_for_url(url)


def list_supported_sites() -> tuple[SiteMetadata, ...]:
    return get_registry().list_supported_sites()
