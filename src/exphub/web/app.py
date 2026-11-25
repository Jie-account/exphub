"""Lightweight local Starlette web app for ExpHub (`exphub ui` & `exphub-app`)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from exphub import __version__
from exphub.core.config import ExpHubConfig, default_config_path, load_config
from exphub.core.store import ExpHubStore
from exphub.web.service import DashboardService

_STATIC_INDEX = Path(__file__).parent / "static" / "index.html"


def _resolve_exphub_cli_path() -> str:
    venv_exe = Path(sys.executable).parent / ("exphub.exe" if sys.platform == "win32" else "exphub")
    if venv_exe.exists():
        return str(venv_exe.resolve())
    return "exphub"


def create_web_app(
    config: ExpHubConfig | None = None,
    *,
    config_path: Path | None = None,
    on_focus: Callable[[], None] | None = None,
    on_heartbeat: Callable[[], None] | None = None,
    desktop_mode: str = "browser",
) -> tuple[Starlette, DashboardService, ExpHubStore]:
    """Assemble the Starlette local dashboard app and return (app, service, store)."""
    resolved_cfg_path = config_path or default_config_path()
    resolved_config = config or load_config(resolved_cfg_path)
    store = ExpHubStore(resolved_config.resolved_db_path())
    service = DashboardService(
        resolved_config,
        store,
        config_path=resolved_cfg_path,
        exphub_command=_resolve_exphub_cli_path(),
    )

    async def index(_: Request) -> HTMLResponse:
        html = _STATIC_INDEX.read_text(encoding="utf-8")
        return HTMLResponse(html)

    async def api_health(_: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "app": "exphub",
                "version": __version__,
                "desktop_mode": desktop_mode,
                "config_path": str(resolved_cfg_path),
            }
        )

    async def api_focus(_: Request) -> JSONResponse:
        if on_focus is not None:
            on_focus()
        return JSONResponse({"focused": True})

    async def api_heartbeat(_: Request) -> JSONResponse:
        if on_heartbeat is not None:
            on_heartbeat()
        return JSONResponse({"ok": True})

    async def api_overview(request: Request) -> JSONResponse:
        days_raw = request.query_params.get("days")
        days = int(days_raw) if days_raw and days_raw.isdigit() else None
        harness = request.query_params.get("harness") or None
        return JSONResponse(service.get_overview(days=days, harness=harness))

    async def api_search(request: Request) -> JSONResponse:
        query = request.query_params.get("q", "")
        category = request.query_params.get("category") or None
        all_kinds = request.query_params.get("all_kinds", "false").lower() == "true"
        top_k_raw = request.query_params.get("top_k", "8")
        top_k = int(top_k_raw) if top_k_raw.isdigit() else 8
        return JSONResponse(service.search(query, top_k=top_k, category=category, all_kinds=all_kinds))

    async def api_document(request: Request) -> JSONResponse:
        entry_id = request.query_params.get("id", "")
        doc = service.get_document(entry_id)
        if doc is None:
            return JSONResponse({"error": "Document not found", "id": entry_id}, status_code=404)
        return JSONResponse(doc)

    async def api_lint(request: Request) -> JSONResponse:
        reindex_first = request.query_params.get("reindex", "false").lower() == "true"
        return JSONResponse(service.get_lint(reindex_first=reindex_first))

    async def api_rules(_: Request) -> JSONResponse:
        return JSONResponse(service.get_rules())

    async def api_graph(_: Request) -> JSONResponse:
        return JSONResponse(service.get_graph())

    async def api_reindex(request: Request) -> JSONResponse:
        force = request.query_params.get("force", "false").lower() == "true"
        return JSONResponse(service.reindex(force=force))

    async def api_sync_preview(_: Request) -> JSONResponse:
        return JSONResponse(service.get_sync_preview())

    async def api_feedback(request: Request) -> JSONResponse:
        payload = await request.json()
        entry_id = str(payload.get("entry_id", "")).strip()
        outcome = str(payload.get("outcome", "")).strip()
        note = str(payload.get("note", "")).strip()
        if not entry_id or not outcome:
            return JSONResponse({"error": "entry_id and outcome are required"}, status_code=400)
        return JSONResponse(service.submit_feedback(entry_id=entry_id, outcome=outcome, note=note))

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/focus", api_focus, methods=["POST"]),
        Route("/api/heartbeat", api_heartbeat, methods=["POST"]),
        Route("/api/overview", api_overview, methods=["GET"]),
        Route("/api/search", api_search, methods=["GET"]),
        Route("/api/document", api_document, methods=["GET"]),
        Route("/api/lint", api_lint, methods=["GET", "POST"]),
        Route("/api/rules", api_rules, methods=["GET"]),
        Route("/api/graph", api_graph, methods=["GET"]),
        Route("/api/reindex", api_reindex, methods=["POST"]),
        Route("/api/sync-preview", api_sync_preview, methods=["GET"]),
        Route("/api/feedback", api_feedback, methods=["POST"]),
    ]

    app = Starlette(routes=routes)
    return app, service, store
