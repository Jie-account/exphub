"""Harness adapters package (Codex, Antigravity, and extensible SPI registry)."""

from exphub.adapters.antigravity import AntigravityAdapter
from exphub.adapters.base import (
    AdapterRegistry,
    GeneratedFile,
    GuidanceItem,
    HarnessAdapter,
    default_exphub_guidance,
    filter_guidance_for_harness,
    merge_managed_block,
)
from exphub.adapters.codex import CodexAdapter

__all__ = [
    "AdapterRegistry",
    "AntigravityAdapter",
    "CodexAdapter",
    "GeneratedFile",
    "GuidanceItem",
    "HarnessAdapter",
    "create_default_registry",
    "default_exphub_guidance",
    "filter_guidance_for_harness",
    "merge_managed_block",
]


def create_default_registry() -> AdapterRegistry:
    """Create the default registry pre-populated with Codex and Antigravity adapters."""
    registry = AdapterRegistry()
    registry.register(CodexAdapter())
    registry.register(AntigravityAdapter())
    return registry
