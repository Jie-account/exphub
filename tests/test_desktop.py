"""Tests for ExpHub desktop client icon, splash, zero-warning entrypoint, single-instance guard & shortcuts."""

from __future__ import annotations

import json
import struct
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from exphub.cli.main import app
from exphub.core.config import ExpHubConfig, LintConfig, save_config
from exphub.desktop.icon import generate_exphub_ico
from exphub.desktop.launcher import (
    RunningInstance,
    create_closing_handler,
    instance_state_path,
    probe_running_instance,
    resolve_desktop_config_path,
    wake_running_instance,
)
from exphub.desktop.shortcut import install_desktop_shortcuts, resolve_gui_launch_target
from exphub.desktop.splash import SplashScreen
from exphub.desktop.tray import NOTIFYICONDATAW, SystemTrayIcon
from exphub.web import create_web_app


def test_generate_exphub_ico_valid_header_and_size(tmp_path: Path) -> None:
    ico = generate_exphub_ico(tmp_path / "exphub.ico")
    assert ico.exists()
    raw = ico.read_bytes()
    reserved, ico_type, count = struct.unpack("<HHH", raw[:6])
    assert (reserved, ico_type, count) == (0, 1, 1)
    width, height = raw[6], raw[7]
    assert (width, height) == (32, 32)
    assert len(raw) == 4286


def test_desktop_module_has_zero_runpy_runtime_warning() -> None:
    """Running `-m exphub.desktop` or `-m exphub.desktop.launcher` must emit zero RuntimeWarning."""
    import os

    # 显式模拟英文 Windows（cp1252）窄字符环境，防止中文帮助文案在 CI 上回归 UnicodeEncodeError
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "cp1252"
    for mod in ("exphub.desktop", "exphub.desktop.launcher"):
        proc = subprocess.run(
            [sys.executable, "-m", mod, "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert "RuntimeWarning" not in proc.stderr


def test_splash_screen_disabled_noop() -> None:
    splash = SplashScreen(enabled=False)
    splash.start()
    splash.close()


def test_resolve_desktop_config_path_prefers_explicit_then_local(tmp_path: Path, monkeypatch) -> None:
    explicit = tmp_path / "custom.toml"
    assert resolve_desktop_config_path(explicit) == explicit.resolve()

    monkeypatch.delenv("EXPHUB_CONFIG", raising=False)
    local_dir = tmp_path / "proj"
    (local_dir / ".exphub").mkdir(parents=True)
    local_cfg = local_dir / ".exphub" / "config.toml"
    local_cfg.write_text("", encoding="utf-8")
    monkeypatch.chdir(local_dir)
    assert resolve_desktop_config_path(None) == local_cfg.resolve()


def test_single_instance_probe_and_wake(tmp_path: Path, monkeypatch) -> None:
    cfg_path = tmp_path / "config.toml"
    state_file = instance_state_path(cfg_path)
    state_file.write_text(
        json.dumps(
            {
                "url": "http://127.0.0.1:8766",
                "port": 8766,
                "pid": 12345,
                "mode": "webview",
                "config_path": str(cfg_path),
            }
        ),
        encoding="utf-8",
    )

    called: list[str] = []

    def _fake_http(method: str, url: str, *, timeout: float = 0.8):
        called.append(f"{method} {url}")
        if method == "GET":
            return 200, {"status": "ok", "app": "exphub"}
        return 200, {"focused": True}

    monkeypatch.setattr("exphub.desktop.launcher._http_json_request", _fake_http)

    running = probe_running_instance(state_file)
    assert running == RunningInstance(
        url="http://127.0.0.1:8766",
        port=8766,
        pid=12345,
        mode="webview",
        config_path=str(cfg_path),
    )
    assert wake_running_instance(running) is True
    assert called == [
        "GET http://127.0.0.1:8766/api/health",
        "POST http://127.0.0.1:8766/api/focus",
    ]


def test_dashboard_sync_preview_and_reindex(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "工程与环境" / "a.md").write_text("# 标题A\n\n摘要A。\n", encoding="utf-8")

    cfg_path = tmp_path / "config.toml"
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        schema_profile="zh-natural",
        experience_dirs=["经验"],
        lint=LintConfig(preset="zh-k-rules"),
    )
    save_config(cfg, cfg_path)

    web_app, service, store = create_web_app(config=cfg, config_path=cfg_path)
    try:
        route_paths = {route.path for route in web_app.routes}
        assert {"/api/health", "/api/focus", "/api/heartbeat", "/api/reindex", "/api/sync-preview"}.issubset(
            route_paths
        )

        # Auto-indexing populated a.md on startup when index.db was missing
        assert store.get_stats()["total_documents"] == 1

        # Incremental reindex picks up newly added Markdown files cleanly
        (repo / "经验" / "工程与环境" / "b.md").write_text("# 标题B\n\n摘要B。\n", encoding="utf-8")
        reindex_res = service.reindex(force=False)
        assert reindex_res["added"] == 1
        assert reindex_res["unchanged"] == 1

        preview = service.get_sync_preview()
        adapter_names = [a["name"] for a in preview["adapters"]]
        assert adapter_names == ["antigravity", "codex"]
        codex_entry = [a for a in preview["adapters"] if a["name"] == "codex"][0]
        assert "[mcp_servers.exphub]" in codex_entry["mcp_config_text"]
    finally:
        service.close()
        store.close()


def test_windows_shortcut_creation_in_custom_dir(tmp_path: Path) -> None:
    if sys.platform != "win32":
        return

    cfg_path = tmp_path / ".exphub" / "config.toml"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text("", encoding="utf-8")
    out_dir = tmp_path / "shortcuts"

    exe, args = resolve_gui_launch_target(cfg_path)
    base_pythonw = Path(sys.base_prefix).resolve() / "pythonw.exe"
    if base_pythonw.exists():
        # Windows 存在基础 pythonw.exe 时必须绕开 uv 跳板，直连 pythonw.exe + launch_desktop.pyw
        assert exe == base_pythonw
        assert "launch_desktop.pyw" in args
    else:
        assert exe.name.lower() in ("exphub-app.exe", "pythonw.exe")
        if exe.name.lower() == "pythonw.exe":
            assert ("launch_desktop.pyw" in args) or args.startswith("-m exphub.desktop ")

    created = install_desktop_shortcuts(
        config_path=cfg_path,
        custom_dir=out_dir,
        name="ExpHub-Test",
    )
    assert len(created) == 1
    assert created[0].exists()
    assert (cfg_path.parent / "exphub.ico").exists()

    runner = CliRunner()
    res = runner.invoke(
        app,
        ["shortcut", "--dir", str(out_dir), "--name", "ExpHub-CLI", "--config", str(cfg_path)],
    )
    assert res.exit_code == 0, res.output
    assert (out_dir / "ExpHub-CLI.lnk").exists()


def test_tray_disabled_noop_and_struct_size() -> None:
    import ctypes

    tray = SystemTrayIcon(on_show=lambda: None, on_quit=lambda: None, enabled=False)
    assert tray.start() is False
    assert tray.is_active is False
    tray.stop()

    if sys.platform == "win32":
        expected = 976 if ctypes.sizeof(ctypes.c_void_p) == 8 else 956
        assert ctypes.sizeof(NOTIFYICONDATAW) == expected


def test_window_closing_handler_minimizes_to_tray_until_quit() -> None:
    quit_flag = [False]
    tray_active = [True]
    hidden_calls: list[int] = []

    handler = create_closing_handler(
        is_quit_requested=lambda: quit_flag[0],
        is_tray_active=lambda: tray_active[0],
        hide_window=lambda: hidden_calls.append(1),
        defer_hide=False,
    )

    # 1. 托盘活跃且未请求退出：返回 False（取消关闭）并隐藏窗口到后台
    assert handler() is False
    assert len(hidden_calls) == 1

    # 2. 托盘未激活时兜底放行关闭，避免窗口隐藏后无法退出
    tray_active[0] = False
    assert handler() is True
    assert len(hidden_calls) == 1

    # 3. 托盘右键点击退出后：即使托盘仍活跃也直接放行真实关闭
    tray_active[0] = True
    quit_flag[0] = True
    assert handler() is True
    assert len(hidden_calls) == 1


def test_windows_tray_register_or_graceful_fallback(tmp_path: Path) -> None:
    """在真实桌面实测 Shell_NotifyIconW 注册与移除；在无任务栏隔离桌面验证安全降级。"""
    if sys.platform != "win32":
        return

    import ctypes

    ico = generate_exphub_ico(tmp_path / "exphub.ico")
    has_shell_tray = bool(ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None))
    tray = SystemTrayIcon(
        on_show=lambda: None,
        on_quit=lambda: None,
        icon_path=ico,
        enabled=True,
    )
    try:
        active = tray.start(wait_ready_timeout=2.0)
        if has_shell_tray:
            assert active is True, f"Tray failed to start on interactive desktop: {tray.last_error}"
            assert tray.is_active is True
            assert tray.hwnd is not None
        else:
            assert active is False
            assert tray.is_active is False
            assert tray.last_error
    finally:
        tray.stop()
    assert tray.is_active is False
    assert tray.hwnd is None


def test_tray_async_callback_invocation() -> None:
    import threading

    done = threading.Event()
    SystemTrayIcon._invoke_async(done.set, "test-tray-cb")
    assert done.wait(timeout=2.0) is True
