"""Desktop client launcher and Windows shortcut utilities (lazy exports to avoid runpy warnings)."""

from __future__ import annotations

from typing import Any

__all__ = [
    "SystemTrayIcon",
    "generate_exphub_ico",
    "install_desktop_shortcuts",
    "launch_desktop_client",
    "resolve_desktop_config_path",
]


def __getattr__(name: str) -> Any:
    if name == "SystemTrayIcon":
        from exphub.desktop.tray import SystemTrayIcon

        return SystemTrayIcon
    if name == "generate_exphub_ico":
        from exphub.desktop.icon import generate_exphub_ico

        return generate_exphub_ico
    if name == "install_desktop_shortcuts":
        from exphub.desktop.shortcut import install_desktop_shortcuts

        return install_desktop_shortcuts
    if name in ("launch_desktop_client", "resolve_desktop_config_path"):
        from exphub.desktop import launcher

        return getattr(launcher, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
