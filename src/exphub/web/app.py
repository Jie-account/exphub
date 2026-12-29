"""Lightweight local Starlette web app for ExpHub (`exphub ui` & `exphub-app`)."""

from __future__ import annotations

import shutil
import sys
from html import escape
from pathlib import Path
from typing import Callable

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from exphub import __version__
from exphub.core.config import ExpHubConfig, default_config_path, load_config
from exphub.core.store import ExpHubStore
from exphub.core.workflow import maintenance_entry
from exphub.web.service import DashboardService

_STATIC_DIR = Path(__file__).parent / "static"
_STATIC_INDEX = _STATIC_DIR / "index.html"


def _config_error(exc: Exception) -> JSONResponse:
    """表单仅展示校验原因，避免向用户回显整份配置及框架诊断信息。"""
    if isinstance(exc, ValidationError):
        error = exc.errors(include_input=False, include_url=False)[0]
        message = error["msg"].removeprefix("Value error, ")
    else:
        message = str(exc)
    return JSONResponse({"error": message}, status_code=400)


def _resolve_exphub_cli_path() -> str:
    """解析当前环境对应的 exphub 可执行文件绝对路径。

    桌面端在 Windows 上经基础 pythonw.exe + launch_desktop.pyw 引导启动时，
    sys.executable 指向基础解释器而非 .venv，需回退从引导脚本注入的 PATH 中定位。
    """
    exe_name = "exphub.exe" if sys.platform == "win32" else "exphub"
    venv_exe = Path(sys.executable).parent / exe_name
    if venv_exe.exists():
        return str(venv_exe.resolve())
    located = shutil.which(exe_name) or shutil.which("exphub")
    if located:
        return str(Path(located).resolve())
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
        prompt = maintenance_entry(language="zh-CN")
        return HTMLResponse(html.replace("{{maintenance_prompt}}", escape(prompt)))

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
        return JSONResponse({"ok": True, **service.get_watcher_status()})

    async def api_overview(request: Request) -> JSONResponse:
        days_raw = request.query_params.get("days")
        days = int(days_raw) if days_raw and days_raw.isdigit() else None
        harness = request.query_params.get("harness") or None
        return JSONResponse(service.get_overview(days=days, harness=harness))

    async def api_search(request: Request) -> JSONResponse:
        query = request.query_params.get("q", "")
        category = request.query_params.get("category") or None
        doc_kind = request.query_params.get("kind") or None
        all_kinds = request.query_params.get("all_kinds", "false").lower() == "true"
        top_k_raw = request.query_params.get("top_k", "8")
        top_k = int(top_k_raw) if top_k_raw.isdigit() else 8
        return JSONResponse(
            service.search(query, top_k=top_k, category=category, all_kinds=all_kinds, doc_kind=doc_kind)
        )

    async def api_document(request: Request) -> JSONResponse:
        entry_id = request.query_params.get("id", "")
        doc = service.get_document(entry_id)
        if doc is None:
            return JSONResponse({"error": "Document not found", "id": entry_id}, status_code=404)
        return JSONResponse(doc)

    async def api_reveal_file(request: Request) -> JSONResponse:
        payload = await request.json()
        doc_id = str(payload.get("doc_id", "")).strip()
        if not doc_id:
            return JSONResponse({"error": "doc_id is required"}, status_code=400)
        try:
            return JSONResponse(service.reveal_file(doc_id))
        except FileNotFoundError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_lint(request: Request) -> JSONResponse:
        reindex_first = request.query_params.get("reindex", "false").lower() == "true"
        return JSONResponse(service.get_lint(reindex_first=reindex_first))

    async def api_rules(_: Request) -> JSONResponse:
        return JSONResponse(service.get_rules())

    async def api_rules_update(request: Request) -> JSONResponse:
        payload = await request.json()
        try:
            return JSONResponse(
                service.update_lint_config(
                    preset=payload.get("preset"),
                    rule_id=payload.get("rule_id"),
                    enabled=payload.get("enabled"),
                    severity=payload.get("severity"),
                    description=payload.get("description"),
                    threshold=payload.get("threshold"),
                )
            )
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_rules_custom_upsert(request: Request) -> JSONResponse:
        payload = await request.json()
        try:
            return JSONResponse(service.upsert_custom_lint_rule(payload))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_rules_save(request: Request) -> JSONResponse:
        payload = await request.json()
        try:
            return JSONResponse(service.save_lint_rule(payload))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_rules_delete(request: Request) -> JSONResponse:
        rule_id = request.query_params.get("id", "").strip()
        if not rule_id:
            return JSONResponse({"error": "id is required"}, status_code=400)
        try:
            return JSONResponse(service.delete_lint_rule(rule_id))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_rules_restore(request: Request) -> JSONResponse:
        payload = await request.json() if (await request.body()) else {}
        try:
            return JSONResponse(service.restore_removed_lint_rules(rule_id=payload.get("rule_id")))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_config_get(_: Request) -> JSONResponse:
        return JSONResponse(service.get_config())

    async def api_ignore_preview(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("请提交包含忽略规则的配置对象。")
            return JSONResponse(service.preview_ignore(payload))
        except (ValueError, OSError) as exc:
            return _config_error(exc)

    async def api_config_update(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("请提交配置对象。")
            return JSONResponse(service.update_config(payload))
        except Exception as exc:
            return _config_error(exc)

    async def api_config_unload_embedder(_: Request) -> JSONResponse:
        return JSONResponse(service.unload_embedder())

    async def api_config_open_folder(request: Request) -> JSONResponse:
        payload = await request.json() if (await request.body()) else {}
        scope = str(payload.get("scope", "")).strip()
        try:
            return JSONResponse(service.open_config_folder(scope))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_probe_repo(request: Request) -> JSONResponse:
        repo_path = request.query_params.get("path", "").strip()
        if not repo_path:
            return JSONResponse({"error": "请先输入本地仓库路径"}, status_code=400)
        try:
            return JSONResponse(service.probe_repository(repo_path))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_onboard(request: Request) -> JSONResponse:
        payload = await request.json()
        repo_path = str(payload.get("repo_path", "")).strip()
        embedder_mode = str(payload.get("embedder_mode", "none")).strip() or "none"
        if not repo_path:
            return JSONResponse({"error": "请输入本地 Markdown 经验库目录路径"}, status_code=400)
        try:
            return JSONResponse(
                service.onboard_repository(
                    repo_path,
                    embedder_mode=embedder_mode,
                    experience_root=payload.get("experience_root"),
                    template_root=payload.get("template_root"),
                    experience_dirs=payload.get("experience_dirs"),
                    template_dirs=payload.get("template_dirs"),
                    experience_categories_enabled=payload.get("experience_categories_enabled"),
                    template_categories_enabled=payload.get("template_categories_enabled"),
                    use_form_dirs=bool(payload.get("use_form_dirs", False)),
                    watcher_enabled=payload.get("watcher_enabled"),
                )
            )
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_classifications_get(_: Request) -> JSONResponse:
        return JSONResponse(service.get_classifications())

    async def api_classifications_update(request: Request) -> JSONResponse:
        payload = await request.json()
        try:
            return JSONResponse(
                service.update_classifications(
                    items=payload.get("items"),
                    remove_doc_ids=payload.get("remove_doc_ids"),
                )
            )
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_graph(_: Request) -> JSONResponse:
        return JSONResponse(service.get_graph())

    async def api_reindex(request: Request) -> JSONResponse:
        force = request.query_params.get("force", "false").lower() == "true"
        return JSONResponse(service.reindex(force=force))

    async def api_sync_preview(request: Request) -> JSONResponse:
        project = request.query_params.get("project") or None
        scope = request.query_params.get("scope", "project")
        tags_raw = request.query_params.get("tags", "")
        tags = [t.strip() for t in tags_raw.split(",") if t.strip()] or None
        return JSONResponse(service.get_sync_preview(project_dir=project, scope=scope, tags=tags))

    async def api_sync_apply(request: Request) -> JSONResponse:
        payload = await request.json()
        harnesses = payload.get("harnesses")
        project = payload.get("project") or None
        scope = str(payload.get("scope", "project"))
        tags = payload.get("tags") or None
        try:
            return JSONResponse(
                service.apply_sync(harnesses=harnesses, project_dir=project, scope=scope, tags=tags)
            )
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_guidance_get(_: Request) -> JSONResponse:
        return JSONResponse(service.get_guidance())

    async def api_guidance_init(request: Request) -> JSONResponse:
        force = request.query_params.get("force", "false").lower() == "true"
        return JSONResponse(service.init_guidance(force=force))

    async def api_guidance_upsert(request: Request) -> JSONResponse:
        payload = await request.json()
        try:
            return JSONResponse(service.upsert_guidance(payload))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_guidance_toggle(request: Request) -> JSONResponse:
        payload = await request.json()
        try:
            return JSONResponse(
                service.toggle_guidance(
                    rule_id=payload.get("id") or None,
                    enabled=payload.get("enabled"),
                    include_builtin_workflow=payload.get("include_builtin_workflow"),
                )
            )
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_guidance_delete(request: Request) -> JSONResponse:
        rule_id = request.query_params.get("id", "").strip()
        if not rule_id:
            return JSONResponse({"error": "id is required"}, status_code=400)
        return JSONResponse(service.delete_guidance(rule_id))

    async def api_feedback(request: Request) -> JSONResponse:
        payload = await request.json()
        entry_id = str(payload.get("entry_id", "")).strip()
        outcome = str(payload.get("outcome", "")).strip()
        note = str(payload.get("note", "")).strip()
        if not entry_id or not outcome:
            return JSONResponse({"error": "entry_id and outcome are required"}, status_code=400)
        return JSONResponse(service.submit_feedback(entry_id=entry_id, outcome=outcome, note=note))

    async def api_telemetry_prune(request: Request) -> JSONResponse:
        """按指定条数清理历史调用记录（保留最近 keep_recent 条，0 表示清空全部）。"""
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"error": "请求体必须为合法 JSON"}, status_code=400)
        raw_keep = payload.get("keep_recent") if isinstance(payload, dict) else None
        if isinstance(raw_keep, bool) or raw_keep is None:
            return JSONResponse({"error": "keep_recent 必须为大于等于 0 的整数"}, status_code=400)
        if isinstance(raw_keep, int):
            keep_recent = raw_keep
        elif isinstance(raw_keep, str) and raw_keep.strip().isdigit():
            keep_recent = int(raw_keep.strip())
        else:
            return JSONResponse({"error": "keep_recent 必须为大于等于 0 的整数"}, status_code=400)
        try:
            return JSONResponse(service.prune_telemetry(keep_recent))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_entry_template_get(_: Request) -> JSONResponse:
        """读取当前生效的经验条目模板、内置默认模板及配套质检上下文。"""
        return JSONResponse(service.get_entry_template())

    def check_editor_version(request: Request, field: str, *, legacy_workflow: bool = False) -> JSONResponse | None:
        """校验浏览器读取时的版本。旧客户端无法区分组合后的全文与个性化原文。"""
        expected = request.headers.get("if-match")
        if expected is None and not legacy_workflow:
            return None
        current = service.get_entry_template()
        if expected is not None and expected != current[field]:
            return JSONResponse({"error": "仓库或文件已变更，请核对最新内容。", "current": current}, status_code=412)
        if legacy_workflow and current["workflow_hint_mode"] == "extend":
            return JSONResponse({"error": "当前仓库使用组合模式。请更新客户端后编辑个性化规则。"}, status_code=409)
        return None

    async def api_entry_template_save(request: Request) -> JSONResponse:
        """保存自定义经验条目模板至 `<repo>/.exphub/entry-template.md`。"""
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"error": "请求体必须为合法 JSON"}, status_code=400)
        if not isinstance(payload, dict) or not isinstance(payload.get("template_markdown"), str):
            return JSONResponse({"error": "template_markdown 必须为字符串"}, status_code=400)
        try:
            conflict = check_editor_version(request, "template_etag")
            return conflict or JSONResponse(service.save_entry_template(payload["template_markdown"]))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_entry_template_reset(request: Request) -> JSONResponse:
        """删除仓库自定义模板，恢复系统内置默认经验条目模板。"""
        try:
            conflict = check_editor_version(request, "template_etag")
            return conflict or JSONResponse(service.reset_entry_template())
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_workflow_hint_save(request: Request) -> JSONResponse:
        """保存自定义维护指引至 `<repo>/.exphub/workflow-hint.md`。"""
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"error": "请求体必须为合法 JSON"}, status_code=400)
        if not isinstance(payload, dict) or not isinstance(payload.get("workflow_hint"), str):
            return JSONResponse({"error": "workflow_hint 必须为字符串"}, status_code=400)
        try:
            conflict = check_editor_version(
                request, "workflow_etag", legacy_workflow="workflow_hint_mode" not in payload
            )
            if conflict:
                return conflict
            result = service.save_workflow_hint(payload["workflow_hint"], mode=payload.get("workflow_hint_mode", "replace"))
            return JSONResponse(result)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_workflow_hint_reset(request: Request) -> JSONResponse:
        """删除仓库自定义维护指引，恢复系统内置默认指引。"""
        try:
            conflict = check_editor_version(request, "workflow_etag")
            return conflict or JSONResponse(service.reset_workflow_hint())
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/focus", api_focus, methods=["POST"]),
        Route("/api/heartbeat", api_heartbeat, methods=["POST"]),
        Route("/api/overview", api_overview, methods=["GET"]),
        Route("/api/search", api_search, methods=["GET"]),
        Route("/api/document", api_document, methods=["GET"]),
        Route("/api/reveal-file", api_reveal_file, methods=["POST"]),
        Route("/api/lint", api_lint, methods=["GET", "POST"]),
        Route("/api/rules", api_rules, methods=["GET"]),
        Route("/api/rules", api_rules_delete, methods=["DELETE"]),
        Route("/api/rules/update", api_rules_update, methods=["POST"]),
        Route("/api/rules/custom", api_rules_custom_upsert, methods=["POST"]),
        Route("/api/rules/save", api_rules_save, methods=["POST"]),
        Route("/api/rules/restore", api_rules_restore, methods=["POST"]),
        Route("/api/entry-template", api_entry_template_get, methods=["GET"]),
        Route("/api/entry-template", api_entry_template_save, methods=["POST"]),
        Route("/api/entry-template/reset", api_entry_template_reset, methods=["POST"]),
        Route("/api/entry-template/workflow-hint", api_workflow_hint_save, methods=["POST"]),
        Route("/api/entry-template/workflow-hint/reset", api_workflow_hint_reset, methods=["POST"]),
        Route("/api/config", api_config_get, methods=["GET"]),
        Route("/api/config", api_config_update, methods=["POST"]),
        Route("/api/ignore/preview", api_ignore_preview, methods=["POST"]),
        Route("/api/config/unload-embedder", api_config_unload_embedder, methods=["POST"]),
        Route("/api/config/open-folder", api_config_open_folder, methods=["POST"]),
        Route("/api/probe-repo", api_probe_repo, methods=["GET"]),
        Route("/api/onboard", api_onboard, methods=["POST"]),
        Route("/api/classifications", api_classifications_get, methods=["GET"]),
        Route("/api/classifications/update", api_classifications_update, methods=["POST"]),
        Route("/api/graph", api_graph, methods=["GET"]),
        Route("/api/reindex", api_reindex, methods=["POST"]),
        Route("/api/sync-preview", api_sync_preview, methods=["GET"]),
        Route("/api/sync-apply", api_sync_apply, methods=["POST"]),
        Route("/api/guidance", api_guidance_get, methods=["GET"]),
        Route("/api/guidance/init", api_guidance_init, methods=["POST"]),
        Route("/api/guidance/rule", api_guidance_upsert, methods=["POST"]),
        Route("/api/guidance/rule", api_guidance_delete, methods=["DELETE"]),
        Route("/api/guidance/toggle", api_guidance_toggle, methods=["POST"]),
        Route("/api/feedback", api_feedback, methods=["POST"]),
        Route("/api/telemetry/prune", api_telemetry_prune, methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=str(_STATIC_DIR)), name="static"),
    ]

    app = Starlette(routes=routes)
    return app, service, store
