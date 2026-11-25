"""Desktop client launcher: pywebview native window + Edge --app fallback + single-instance guard."""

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
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx
import uvicorn

from exphub.core.config import default_config_path, normalize_path
from exphub.web import create_web_app

DesktopBackend = Literal["auto", "webview", "edge"]


@dataclass(frozen=True)
class RunningInstance:
    url: str
    port: int
    pid: int
    mode: str
    config_path: str


def resolve_desktop_config_path(explicit: Path | None = None) -> Path:
    """Resolve config.toml cleanly for GUI launches from any working directory."""
    if explicit is not None:
        return normalize_path(explicit)
    env_cfg = os.environ.get("EXPHUB_CONFIG")
    if env_cfg:
        return normalize_path(env_cfg)
    local_cfg = (Path.cwd() / ".exphub" / "config.toml").resolve()
    if local_cfg.exists():
        return local_cfg
    # Check workspace root relative to package editable install if applicable
    pkg_root_cfg = (Path(__file__).resolve().parents[3] / ".exphub" / "config.toml")
    if pkg_root_cfg.exists():
        return pkg_root_cfg
    return default_config_path()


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


def probe_running_instance(state_file: Path, timeout: float = 0.8) -> RunningInstance | None:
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
        resp = httpx.get(f"{url}/api/health", timeout=timeout)
        if resp.status_code == 200 and resp.json().get("app") == "exphub":
            return RunningInstance(url=url, port=port, pid=pid, mode=mode, config_path=cfg)
    except Exception:
        pass
    return None


def wake_running_instance(instance: RunningInstance) -> bool:
    """Bring an already-running ExpHub desktop instance to the foreground."""
    try:
        resp = httpx.post(f"{instance.url}/api/focus", timeout=1.0)
        if resp.status_code == 200:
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
        subprocess.Popen(
            [browser_exe, f"--app={url}", "--window-size=1240,820"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    webbrowser.open(url)
    return False


def _wait_until_healthy(url: str, timeout_seconds: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{url}/api/health", timeout=0.5)
            if resp.status_code == 200:
                return True
        except Exception:
            time.sleep(0.1)
    return False


def launch_desktop_client(
    *,
    config_path: Path | None = None,
    host: str = "127.0.0.1",
    preferred_port: int = 8766,
    backend: DesktopBackend = "auto",
    edge_idle_exit_seconds: float = 18.0,
) -> int:
    """Launch ExpHub as a single-instance desktop client (pywebview native -> Edge --app fallback)."""
    resolved_cfg = resolve_desktop_config_path(config_path)
    state_file = instance_state_path(resolved_cfg)

    existing = probe_running_instance(state_file)
    if existing is not None:
        wake_running_instance(existing)
        return 0

    webview_mod = None
    if backend in ("auto", "webview"):
        try:
            import webview as _webview  # type: ignore[import-not-found]

            webview_mod = _webview
        except ImportError:
            if backend == "webview":
                raise RuntimeError(
                    "pywebview is not installed. Run `uv sync --extra desktop` or use `--backend edge`."
                )

    effective_mode = "webview" if webview_mod is not None else "edge"
    port = pick_available_port(host=host, preferred=preferred_port)
    url = f"http://{host}:{port}"

    window_ref: dict[str, object] = {}
    last_heartbeat = [time.monotonic()]

    def _on_focus() -> None:
        win = window_ref.get("window")
        if win is not None:
            for attr in ("restore", "show"):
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

    def _on_heartbeat() -> None:
        last_heartbeat[0] = time.monotonic()

    web_app, service, store = create_web_app(
        config_path=resolved_cfg,
        on_focus=_on_focus,
        on_heartbeat=_on_heartbeat,
        desktop_mode=effective_mode,
    )

    uv_config = uvicorn.Config(web_app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(uv_config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    server_thread = threading.Thread(target=server.run, name="exphub-desktop-http", daemon=True)
    server_thread.start()

    if not _wait_until_healthy(url):
        server.should_exit = True
        service.close()
        store.close()
        raise RuntimeError(f"ExpHub local server failed to start on {url}")

    pid = os.getpid()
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

    try:
        if webview_mod is not None:
            win = webview_mod.create_window(
                "ExpHub · 本地经验与引导客户端",
                url,
                width=1240,
                height=820,
                min_size=(920, 620),
            )
            window_ref["window"] = win
            webview_mod.start()
        else:
            _open_edge_app_window(url)
            # Wait until page heartbeat stops after user closes the standalone window
            grace_until = time.monotonic() + max(edge_idle_exit_seconds, 20.0)
            while server_thread.is_alive():
                time.sleep(1.0)
                now = time.monotonic()
                if now > grace_until and (now - last_heartbeat[0]) > edge_idle_exit_seconds:
                    break
    finally:
        server.should_exit = True
        server_thread.join(timeout=3.0)
        _clear_instance_state(state_file, pid)
        service.close()
        store.close()

    return 0


def main(argv: list[str] | None = None) -> None:
    """GUI entrypoint (`exphub-app`) invoked directly by desktop/taskbar shortcuts."""
    parser = argparse.ArgumentParser(description="ExpHub Desktop Client")
    parser.add_argument("--config", "-c", type=Path, default=None, help="Path to ExpHub config.toml")
    parser.add_argument("--port", type=int, default=8766, help="Preferred local loopback port")
    parser.add_argument(
        "--backend",
        choices=("auto", "webview", "edge"),
        default="auto",
        help="Desktop window backend: auto (pywebview -> edge), webview, or edge",
    )
    args = parser.parse_args(argv)
    raise SystemExit(
        launch_desktop_client(
            config_path=args.config,
            preferred_port=args.port,
            backend=args.backend,
        )
    )


if __name__ == "__main__":
    main()
