"""Public adapter contract and registry imports."""

from manji.adapters.base import AuthMode, SiteMetadata, SourceAdapter, Target
from manji.adapters.registry import (
    ENTRY_POINT_GROUP,
    AdapterRegistry,
    PluginLoadResult,
    get_registry,
    list_supported_sites,
    load_entry_points,
    register,
    reset_registry,
    resolve_for_url,
)

__all__ = [
    "ENTRY_POINT_GROUP",
    "AdapterRegistry",
    "AuthMode",
    "PluginLoadResult",
    "SiteMetadata",
    "SourceAdapter",
    "Target",
    "get_registry",
    "list_supported_sites",
    "load_entry_points",
    "register",
    "reset_registry",
    "resolve_for_url",
]
