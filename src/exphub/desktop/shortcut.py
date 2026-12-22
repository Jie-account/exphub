"""Windows desktop shortcut (.lnk) installer with true zero-console pythonw bootstrap."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Literal

from exphub.desktop.icon import generate_exphub_ico

ShortcutLocation = Literal["desktop", "start-menu", "both"]


def _resolve_venv_site_packages() -> Path:
    venv_root = Path(sys.prefix).resolve()
    win_site = venv_root / "Lib" / "site-packages"
    if win_site.exists():
        return win_site
    for p in sys.path:
        if "site-packages" in p and Path(p).exists():
            return Path(p).resolve()
    return win_site


def write_gui_bootstrap_script(config_path: Path) -> Path:
    """Write a tiny `.pyw` bootstrap script invoked by base `pythonw.exe` (bypassing uv trampoline)."""
    venv_scripts = Path(sys.executable).resolve().parent
    site_packages = _resolve_venv_site_packages()
    boot_path = config_path.resolve().parent / "launch_desktop.pyw"
    boot_path.parent.mkdir(parents=True, exist_ok=True)

    script = f'''"""Auto-generated zero-console ExpHub desktop launcher stub."""
import os
import site
import sys

_VENV_SCRIPTS = r"{venv_scripts}"
_SITE_PACKAGES = r"{site_packages}"

if _VENV_SCRIPTS not in os.environ.get("PATH", ""):
    os.environ["PATH"] = _VENV_SCRIPTS + os.pathsep + os.environ.get("PATH", "")

site.addsitedir(_SITE_PACKAGES)

from exphub.desktop.launcher import main

if __name__ == "__main__":
    main()
'''
    boot_path.write_text(script, encoding="utf-8")
    return boot_path


def resolve_gui_launch_target(config_path: Path) -> tuple[Path, str]:
    """返回无控制台终端弹窗的桌面端启动目标 `(executable, arguments)`。

    在 Windows 的 uv 虚拟环境中，`.venv/Scripts/pythonw.exe` 与 `exphub-app.exe` 跳板
    可能拉起控制台子系统的 `python.exe` 导致弹出黑窗；优先直连基础 CPython 的
    `pythonw.exe` 并配合轻量 `.pyw` 引导脚本，确保 100% 零终端且无 runpy 警告。
    """
    cfg_arg = f'--config "{config_path.resolve()}"'
    scripts_dir = Path(sys.executable).resolve().parent

    # 1. Windows 优先直连基础 CPython pythonw.exe + 轻量 .pyw 引导（绕开 uv 跳板弹终端）
    base_pythonw = Path(sys.base_prefix).resolve() / "pythonw.exe"
    if sys.platform == "win32" and base_pythonw.exists():
        boot_script = write_gui_bootstrap_script(config_path)
        return base_pythonw, f'"{boot_script}" {cfg_arg}'

    # 2. 非 Windows 或无基础 pythonw.exe 时，使用安装生成的 GUI 入口
    for candidate_name in ("exphub-app.exe", "exphub-app"):
        candidate = scripts_dir / candidate_name
        if candidate.exists():
            return candidate.resolve(), cfg_arg

    # 3. 其余布局兜底
    pythonw = scripts_dir / "pythonw.exe"
    if pythonw.exists():
        return pythonw.resolve(), f"-m exphub.desktop {cfg_arg}"

    return Path(sys.executable).resolve(), f"-m exphub.desktop {cfg_arg}"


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
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to create shortcut {shortcut_path}: {proc.stderr.strip() or proc.stdout.strip()}")
    return shortcut_path


def default_shortcut_targets(location: ShortcutLocation) -> list[Path]:
    """Return Desktop, Start Menu Programs, and any existing pinned TaskBar shortcut paths."""
    user_profile = Path(os.environ.get("USERPROFILE", str(Path.home())))
    appdata = Path(os.environ.get("APPDATA", str(user_profile / "AppData" / "Roaming")))
    desktop_dir = user_profile / "Desktop"
    if sys.platform == "win32":
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                capture_output=True,
                text=True,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
            resolved = proc.stdout.strip()
            if proc.returncode == 0 and resolved:
                desktop_dir = Path(resolved)
        except Exception:
            pass

    desktop_lnk = desktop_dir / "ExpHub.lnk"
    start_menu_lnk = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "ExpHub.lnk"
    pinned_taskbar_lnk = (
        appdata
        / "Microsoft"
        / "Internet Explorer"
        / "Quick Launch"
        / "User Pinned"
        / "TaskBar"
        / "ExpHub.lnk"
    )

    targets: list[Path] = []
    if location in ("desktop", "both"):
        targets.append(desktop_lnk)
    if location in ("start-menu", "both"):
        targets.append(start_menu_lnk)
    # Automatically refresh pinned TaskBar copy if user already pinned ExpHub
    if pinned_taskbar_lnk.exists():
        targets.append(pinned_taskbar_lnk)
    return targets


def install_desktop_shortcuts(
    *,
    config_path: Path,
    location: ShortcutLocation = "both",
    custom_dir: Path | None = None,
    name: str = "ExpHub",
) -> list[Path]:
    """Generate the ExpHub icon and create Windows .lnk shortcut(s) for zero-console GUI launch."""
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
