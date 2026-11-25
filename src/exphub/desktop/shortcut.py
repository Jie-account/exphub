"""Windows desktop shortcut (.lnk) installer for ExpHub Desktop Client."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Literal

from exphub.desktop.icon import generate_exphub_ico

ShortcutLocation = Literal["desktop", "start-menu", "both"]


def resolve_gui_launch_target(config_path: Path) -> tuple[Path, str]:
    """Return `(executable, arguments)` for a windowless Windows GUI launch.

    Prefers `exphub-app.exe`; falls back to `.venv/Scripts/pythonw.exe -m exphub.desktop.launcher`
    so shortcuts work seamlessly even if `exphub.exe` is currently locked by an MCP client.
    """
    scripts_dir = Path(sys.executable).parent
    cfg_arg = f'--config "{config_path.resolve()}"'

    for candidate_name in ("exphub-app.exe", "exphub-app"):
        candidate = scripts_dir / candidate_name
        if candidate.exists():
            return candidate.resolve(), cfg_arg

    pythonw = scripts_dir / "pythonw.exe"
    if pythonw.exists():
        return pythonw.resolve(), f"-m exphub.desktop.launcher {cfg_arg}"

    for candidate_name in ("exphub.exe", "exphub"):
        candidate = scripts_dir / candidate_name
        if candidate.exists():
            return candidate.resolve(), f"desktop {cfg_arg}"

    return Path(sys.executable).resolve(), f"-m exphub.desktop.launcher {cfg_arg}"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def create_windows_shortcut(
    *,
    shortcut_path: Path,
    target_exe: Path,
    arguments: str,
    working_dir: Path,
    icon_path: Path,
    description: str = "ExpHub Local Experience & Guidance Desktop Client",
) -> Path:
    """Create a Windows .lnk shortcut using built-in WScript.Shell COM (zero extra deps)."""
    if sys.platform != "win32":
        raise RuntimeError("Windows .lnk shortcut creation is only supported on Windows.")

    shortcut_path.parent.mkdir(parents=True, exist_ok=True)
    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut({_ps_quote(str(shortcut_path))}); "
        f"$sc.TargetPath = {_ps_quote(str(target_exe))}; "
        f"$sc.Arguments = {_ps_quote(arguments)}; "
        f"$sc.WorkingDirectory = {_ps_quote(str(working_dir))}; "
        f"$sc.IconLocation = {_ps_quote(str(icon_path) + ',0')}; "
        f"$sc.Description = {_ps_quote(description)}; "
        "$sc.Save()"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to create shortcut {shortcut_path}: {proc.stderr.strip() or proc.stdout.strip()}")
    return shortcut_path


def default_shortcut_targets(location: ShortcutLocation) -> list[Path]:
    """Return Desktop and/or Start Menu Programs shortcut paths on Windows."""
    user_profile = Path(os.environ.get("USERPROFILE", str(Path.home())))
    appdata = Path(os.environ.get("APPDATA", str(user_profile / "AppData" / "Roaming")))
    desktop_lnk = user_profile / "Desktop" / "ExpHub.lnk"
    start_menu_lnk = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "ExpHub.lnk"

    if location == "desktop":
        return [desktop_lnk]
    if location == "start-menu":
        return [start_menu_lnk]
    return [desktop_lnk, start_menu_lnk]


def install_desktop_shortcuts(
    *,
    config_path: Path,
    location: ShortcutLocation = "both",
    custom_dir: Path | None = None,
    name: str = "ExpHub",
) -> list[Path]:
    """Generate the ExpHub icon and create Windows .lnk shortcut(s) for 1-click GUI launch."""
    icon_path = generate_exphub_ico(config_path.parent / "exphub.ico")
    target_exe, arguments = resolve_gui_launch_target(config_path)
    working_dir = config_path.parent.resolve()

    if custom_dir is not None:
        targets = [custom_dir.resolve() / f"{name}.lnk"]
    else:
        targets = [p.with_name(f"{name}.lnk") for p in default_shortcut_targets(location)]

    created: list[Path] = []
    for lnk in targets:
        created.append(
            create_windows_shortcut(
                shortcut_path=lnk,
                target_exe=target_exe,
                arguments=arguments,
                working_dir=working_dir,
                icon_path=icon_path,
            )
        )
    return created
