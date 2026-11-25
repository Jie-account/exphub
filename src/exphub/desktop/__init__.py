"""Desktop client launcher and Windows shortcut utilities for ExpHub."""

from exphub.desktop.icon import generate_exphub_ico
from exphub.desktop.launcher import launch_desktop_client, resolve_desktop_config_path
from exphub.desktop.shortcut import install_desktop_shortcuts

__all__ = [
    "generate_exphub_ico",
    "install_desktop_shortcuts",
    "launch_desktop_client",
    "resolve_desktop_config_path",
]
