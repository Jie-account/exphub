"""Fast, zero-console desktop client launcher with stdlib single-instance guard & parallel boot."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

from exphub.desktop.icon import generate_exphub_ico
from exphub.desktop.splash import SplashScreen
from exphub.desktop.tray import SystemTrayIcon

DesktopBackend = Literal["auto", "webview", "edge"]

_LOADING_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<style>
  body {
    margin: 0; height: 100vh; display: flex; flex-direction: column;
    align-items: center; justify-content: center;
    background: #0f172a; color: #e2e8f0;
    font-family: "Segoe UI", "Microsoft YaHei", sans-serif;
  }
  .title { font-size: 24px; font-weight: 700; color: #38bdf8; margin-bottom: 10px; }
  .sub { font-size: 13px; color: #94a3b8; }
</style>
</head>
<body>
  <div class="title">ExpHub</div>
  <div class="sub">正在连接 ExpHub 本地引擎...</div>
</body>
</html>
"""


@dataclass(frozen=True)
class RunningInstance:
    url: str
    port: int
    pid: int
    mode: str
    config_path: str


def _normalize_path(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def _default_config_path_fast() -> Path:
    env_cfg = os.environ.get("EXPHUB_CONFIG")
    if env_cfg:
        return _normalize_path(env_cfg)
    env_home = os.environ.get("EXPHUB_HOME")
    base = _normalize_path(env_home) if env_home else (Path.home() / ".exphub").resolve()
    return base / "config.toml"


def resolve_desktop_config_path(explicit: Path | None = None) -> Path:
    """Resolve config.toml using stdlib only (avoids eager pydantic import on cold start)."""
    if explicit is not None:
        return _normalize_path(explicit)
    env_cfg = os.environ.get("EXPHUB_CONFIG")
    if env_cfg:
        return _normalize_path(env_cfg)
    local_cfg = (Path.cwd() / ".exphub" / "config.toml").resolve()
    if local_cfg.exists():
        return local_cfg
    pkg_root_cfg = Path(__file__).resolve().parents[3] / ".exphub" / "config.toml"
    if pkg_root_cfg.exists():
        return pkg_root_cfg
    return _default_config_path_fast()


def instance_state_path(config_path: Path) -> Path:
    return config_path.resolve().parent / "desktop-instance.json"


def pick_available_port(host: str = "127.0.0.1", preferred: int = 8766) -> int:
    """Prefer `preferred` port if free; otherwise ask the OS for an ephemeral free port."""
    for candidate in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, candidate))
                return int(sock.getsockname()[1])
            except OSError:
                continue
    return preferred


def _http_json_request(
    method: str,
    url: str,
    *,
    timeout: float = 0.8,
) -> tuple[int, dict[str, Any]]:
    """Zero-dependency loopback HTTP helper (replaces ~470 ms `import httpx`)."""
    data = b"" if method.upper() == "POST" else None
    req = urllib.request.Request(url, data=data, method=method.upper())
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw.strip() else {}
        return int(resp.status), payload


def probe_running_instance(state_file: Path, timeout: float = 0.6) -> RunningInstance | None:
    """Check whether an existing ExpHub desktop instance is alive and healthy."""
    if not state_file.exists():
        return None
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        url = str(data["url"])
        port = int(data["port"])
        pid = int(data["pid"])
        mode = str(data.get("mode", "webview"))
        cfg = str(data.get("config_path", ""))
    except Exception:
        return None

    try:
        status_code, payload = _http_json_request("GET", f"{url}/api/health", timeout=timeout)
        if status_code == 200 and payload.get("app") == "exphub":
            return RunningInstance(url=url, port=port, pid=pid, mode=mode, config_path=cfg)
    except Exception:
        pass
    return None


def wake_running_instance(instance: RunningInstance) -> bool:
    """Bring an already-running ExpHub desktop instance to the foreground."""
    try:
        status_code, _ = _http_json_request("POST", f"{instance.url}/api/focus", timeout=1.0)
        if status_code == 200:
            if instance.mode == "edge":
                _open_edge_app_window(instance.url)
            return True
    except Exception:
        pass
    return False


def _write_instance_state(state_file: Path, instance: RunningInstance) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps(
            {
                "url": instance.url,
                "port": instance.port,
                "pid": instance.pid,
                "mode": instance.mode,
                "config_path": instance.config_path,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _clear_instance_state(state_file: Path, expected_pid: int) -> None:
    if not state_file.exists():
        return
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if int(data.get("pid", -1)) == expected_pid:
            state_file.unlink(missing_ok=True)
    except Exception:
        pass


def _find_edge_or_chrome() -> str | None:
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if path and Path(path).exists():
            return path
    return None


def _open_edge_app_window(url: str) -> bool:
    browser_exe = _find_edge_or_chrome()
    if browser_exe:
        kwargs: dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        subprocess.Popen([browser_exe, f"--app={url}", "--window-size=1240,820"], **kwargs)
        return True
    webbrowser.open(url)
    return False


def _wait_until_healthy(url: str, timeout_seconds: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            status_code, _ = _http_json_request("GET", f"{url}/api/health", timeout=0.4)
            if status_code == 200:
                return True
        except Exception:
            time.sleep(0.08)
    return False


def create_closing_handler(
    *,
    is_quit_requested: Callable[[], bool],
    is_tray_active: Callable[[], bool],
    hide_window: Callable[[], None],
    defer_hide: bool = True,
) -> Callable[[], bool]:
    """构造窗口关闭拦截回调：托盘活跃且未触发真实退出时隐藏到后台。"""

    def _on_closing() -> bool:
        if is_quit_requested() or not is_tray_active():
            return True
        if defer_hide:
            threading.Timer(0.02, hide_window).start()
        else:
            hide_window()
        return False

    return _on_closing


def launch_desktop_client(
    *,
    config_path: Path | None = None,
    host: str = "127.0.0.1",
    preferred_port: int = 8766,
    backend: DesktopBackend = "auto",
    edge_idle_exit_seconds: float = 18.0,
    show_splash: bool = True,
    enable_tray: bool = True,
) -> int:
    """Launch ExpHub with instant splash feedback, parallel boot, and system tray residency."""
    resolved_cfg = resolve_desktop_config_path(config_path)
    state_file = instance_state_path(resolved_cfg)

    # Fast path (~30 ms, stdlib only): wake already-running instance without heavy imports
    existing = probe_running_instance(state_file)
    if existing is not None:
        wake_running_instance(existing)
        return 0

    # Lane 1: Pop borderless splash card immediately before any heavy imports
    splash = SplashScreen(enabled=show_splash)
    splash.start()

    icon_path: Path | None = None
    try:
        icon_path = generate_exphub_ico(resolved_cfg.parent / "exphub.ico")
    except Exception:
        icon_path = None

    port = pick_available_port(host=host, preferred=preferred_port)
    url = f"http://{host}:{port}"

    window_ref: dict[str, Any] = {}
    server_holder: dict[str, Any] = {}
    server_error: list[BaseException] = []
    last_heartbeat = [time.monotonic()]
    mode_holder = ["webview" if backend in ("auto", "webview") else "edge"]
    quit_requested = threading.Event()

    def _show_webview_window() -> None:
        win = window_ref.get("window")
        if win is not None:
            # 隐藏在托盘的窗口需先 show 再 restore，再短暂置顶以突破 Windows 前台锁
            for attr in ("show", "restore"):
                fn = getattr(win, attr, None)
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        pass
            try:
                setattr(win, "on_top", True)
                setattr(win, "on_top", False)
            except Exception:
                pass

    def _on_focus() -> None:
        _show_webview_window()

    def _on_tray_show() -> None:
        if mode_holder[0] == "edge":
            _open_edge_app_window(url)
        else:
            _show_webview_window()

    def _request_quit() -> None:
        if quit_requested.is_set():
            return
        quit_requested.set()
        win = window_ref.get("window")
        if win is not None:
            # 确保窗体已初始化后再调用 destroy，避免极端启动瞬间卡住
            shown_ev = getattr(getattr(win, "events", None), "shown", None)
            if shown_ev is not None and not shown_ev.is_set():
                shown_ev.wait(timeout=3.0)
            destroy_fn = getattr(win, "destroy", None)
            if callable(destroy_fn):
                try:
                    destroy_fn()
                except Exception:
                    pass

    def _on_heartbeat() -> None:
        last_heartbeat[0] = time.monotonic()

    tray = SystemTrayIcon(
        on_show=_on_tray_show,
        on_quit=_request_quit,
        icon_path=icon_path,
        enabled=enable_tray,
    )

    # Lane 2: Import uvicorn + exphub.web and start local HTTP server in parallel
    def _run_http_server() -> None:
        try:
            import uvicorn

            from exphub.web import create_web_app

            web_app, service, store = create_web_app(
                config_path=resolved_cfg,
                on_focus=_on_focus,
                on_heartbeat=_on_heartbeat,
                desktop_mode=mode_holder[0],
            )
            server_holder["service"] = service
            server_holder["store"] = store

            uv_config = uvicorn.Config(web_app, host=host, port=port, log_level="warning")
            server = uvicorn.Server(uv_config)
            server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
            server_holder["server"] = server
            server.run()
        except BaseException as exc:  # pragma: no cover - defensive background thread capture
            server_error.append(exc)

    server_thread = threading.Thread(target=_run_http_server, name="exphub-desktop-http", daemon=True)
    server_thread.start()

    # Lane 3 (Main thread): Import pywebview in parallel with HTTP server startup
    webview_mod = None
    if backend in ("auto", "webview"):
        try:
            import webview as _webview  # type: ignore[import-not-found]

            webview_mod = _webview
        except ImportError:
            if backend == "webview":
                splash.close()
                raise RuntimeError(
                    "pywebview is not installed. Run `uv sync --extra desktop` or use `--backend edge`."
                )

    effective_mode = "webview" if webview_mod is not None else "edge"
    mode_holder[0] = effective_mode
    pid = os.getpid()

    try:
        if webview_mod is not None:
            win = webview_mod.create_window(
                "ExpHub · 本地经验与 Agent 指令工作台",
                html=_LOADING_HTML,
                width=1240,
                height=820,
                min_size=(920, 620),
                background_color="#0f172a",
            )
            window_ref["window"] = win

            # 启动系统托盘图标（在窗体展示前注册完成，避免关闭瞬间竞态）
            tray.start(wait_ready_timeout=1.5)

            def _safe_hide() -> None:
                try:
                    win.hide()
                except Exception:
                    pass

            win.events.closing += create_closing_handler(
                is_quit_requested=quit_requested.is_set,
                is_tray_active=lambda: tray.is_active,
                hide_window=_safe_hide,
                defer_hide=True,
            )

            def _on_webview_ready() -> None:
                # Close splash as soon as the native window is alive, then navigate once HTTP is ready
                splash.close()
                if quit_requested.is_set():
                    try:
                        win.destroy()
                    except Exception:
                        pass
                    return
                if _wait_until_healthy(url, timeout_seconds=12.0):
                    _write_instance_state(
                        state_file,
                        RunningInstance(
                            url=url,
                            port=port,
                            pid=pid,
                            mode=effective_mode,
                            config_path=str(resolved_cfg),
                        ),
                    )
                    win.load_url(url)

            start_kwargs: dict[str, Any] = {}
            if icon_path is not None and icon_path.exists():
                start_kwargs["icon"] = str(icon_path)
            webview_mod.start(_on_webview_ready, **start_kwargs)
        else:
            if not _wait_until_healthy(url, timeout_seconds=12.0):
                err_msg = f": {server_error[0]}" if server_error else ""
                raise RuntimeError(f"ExpHub local server failed to start on {url}{err_msg}")
            _write_instance_state(
                state_file,
                RunningInstance(
                    url=url,
                    port=port,
                    pid=pid,
                    mode=effective_mode,
                    config_path=str(resolved_cfg),
                ),
            )
            tray.start(wait_ready_timeout=1.5)
            splash.close()
            _open_edge_app_window(url)
            grace_until = time.monotonic() + max(edge_idle_exit_seconds, 20.0)
            while server_thread.is_alive() and not quit_requested.is_set():
                if quit_requested.wait(timeout=0.5):
                    break
                if not tray.is_active:
                    now = time.monotonic()
                    if now > grace_until and (now - last_heartbeat[0]) > edge_idle_exit_seconds:
                        break
    finally:
        tray.stop()
        splash.close()
        srv = server_holder.get("server")
        if srv is not None:
            srv.should_exit = True
        server_thread.join(timeout=3.0)
        _clear_instance_state(state_file, pid)
        svc = server_holder.get("service")
        if svc is not None:
            svc.close()
        st = server_holder.get("store")
        if st is not None:
            st.close()

    return 0


def _configure_utf8_io() -> None:
    """在英文 Windows（cp1252）等窄字符终端下提前切换标准流为 UTF-8，避免中文帮助文案报错。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> None:
    """GUI entrypoint (`exphub-app` / `pythonw -m exphub.desktop`)."""
    _configure_utf8_io()
    parser = argparse.ArgumentParser(description="ExpHub Desktop Client")
    parser.add_argument("--config", "-c", type=Path, default=None, help="Path to ExpHub config.toml")
    parser.add_argument("--port", type=int, default=8766, help="Preferred local loopback port")
    parser.add_argument(
        "--backend",
        choices=("auto", "webview", "edge"),
        default="auto",
        help="Desktop window backend: auto (pywebview -> edge), webview, or edge",
    )
    parser.add_argument(
        "--no-splash",
        action="store_true",
        help="Disable the borderless startup splash card.",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="关闭系统托盘常驻模式（点击关闭按钮时直接退出进程）。",
    )
    args = parser.parse_args(argv)
    raise SystemExit(
        launch_desktop_client(
            config_path=args.config,
            preferred_port=args.port,
            backend=args.backend,
            show_splash=not args.no_splash,
            enable_tray=not args.no_tray,
        )
    )


if __name__ == "__main__":
    main()
