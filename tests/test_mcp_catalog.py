"""目录版本、跨进程失效与真实 MCP 传输回归。"""

from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import closing
from pathlib import Path

from mcp import Client
from starlette.testclient import TestClient

from exphub.core.catalog import MAX_CATALOG_CHARS, CatalogSnapshot
from exphub.core.config import ExpHubConfig, save_config, save_repo_config
from exphub.core.parser import parse_markdown_file
from exphub.core.store import ExpHubStore
from exphub.mcp.server import build_mcp_server

ENTRY = "经验/系统 环境/中文 标题.md"
TEMPLATE = "模板/测试 模板.md"


def _write(repo: Path, name: str, title: str) -> Path:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {title}\n\n正文\n", encoding="utf-8")
    return path


def _seed(base: Path) -> ExpHubConfig:
    repo = base / "中文 经验库"
    _write(repo, ENTRY, "配置经验")
    _write(repo, TEMPLATE, "示例模板")
    _write(repo, "未整理.md", "未整理")
    return ExpHubConfig(
        repo_path=str(repo), db_path=str(base / "index.db"),
        experience_root="经验", template_root="模板", experience_dirs=[], template_dirs=[],
    )


def _version(instructions: str | None) -> str:
    assert instructions and "catalog_changed=true" in instructions
    match = re.search(r"catalog_version: ([a-f0-9]{16})\b", instructions)
    assert match
    return match.group(1)


def test_mcp_catalog_schema_and_model_visible_responses(tmp_path: Path) -> None:
    config = _seed(tmp_path)
    mcp, runtime = build_mcp_server(config=config)
    version = _version(mcp.instructions)

    async def run() -> None:
        async with Client(mcp, mode="legacy") as client:
            assert _version(client.instructions) == version
            schema = {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}
            assert "include_catalog" in schema["get_index_status"]["properties"]
            args = {
                "get_index_status": {},
                "get_document_detail": {"doc_id": ENTRY},
                "search_experiences": {"query": "配置经验"},
                "list_documents": {},
                "get_entry_template": {},
                "find_similar_experiences": {"title": "配置经验"},
                "validate_draft": {"target_path": "经验/新草稿.md", "content": "# 配置经验"},
                "record_feedback": {"entry_id": ENTRY, "outcome": "adopted"},
                "lint_experience_base": {"reindex_first": False},
                "classify_documents": {"items": [{"doc_id": "未整理.md", "kind": "meta"}]},
            }
            assert schema.keys() == args.keys()
            for name, params in args.items():
                assert "catalog_version" in schema[name]["properties"]
                assert "catalog_version" not in schema[name].get("required", [])
                result = await client.call_tool(name, {**params, "catalog_version": version})
                assert not result.is_error, result.content
                data = result.structured_content
                assert json.loads(result.content[0].text) == data
                if name == "classify_documents":
                    assert data["updated_count"] == 1
                    assert data["catalog_changed"] is True and data["catalog_version"] != version
                    assert data["catalog"]["unclassified_count"] == 0
                else:
                    assert data["catalog_version"] == version
                    assert data["catalog_changed"] is False and "catalog" not in data

    with closing(runtime):
        asyncio.run(run())


def test_disk_edits_moves_templates_and_hidden_titles(tmp_path: Path) -> None:
    config = _seed(tmp_path)
    root = config.resolved_repo_path()
    for n in range(6):
        _write(root, f"经验/系统 环境/{n}.md", f"经验 {n}")
    mcp, runtime = build_mcp_server(config=config)
    tools = {tool.name: tool.fn for tool in mcp._tool_manager.list_tools()}
    with closing(runtime):
        initial = tools["get_index_status"]()
        assert initial["catalog"]["categories"][0]["titles"] == [f"经验 {n}" for n in range(6)]
        previous = initial["catalog_version"]

        def changed():
            nonlocal previous
            result = tools["get_entry_template"](catalog_version=previous)
            assert result["catalog_changed"] and previous != result["catalog_version"]
            previous = result["catalog_version"]
            return result["catalog"]

        hidden = _write(root, ENTRY, "新标题未展示")
        assert changed() == initial["catalog"]
        renamed = hidden.rename(hidden.with_name("最后 重命名.md"))
        assert changed() == initial["catalog"]
        (root / "经验/分类 B").mkdir()
        moved = renamed.rename(root / "经验/分类 B/移动.md")
        assert changed()["categories"][1]["name"] == "分类 B"
        moved.unlink()
        assert changed()["experience_count"] == 6
        template = _write(root, TEMPLATE, "修改后的标题")
        assert changed()["templates"] == ["修改后的标题"]
        template.unlink()
        assert changed()["template_count"] == 0
        _write(root, TEMPLATE, "示例模板")
        assert changed()["template_count"] == 1
        _write(root, "未分类 新增.md", "待分类")
        result = tools["record_feedback"](entry_id=TEMPLATE, outcome="helpful", catalog_version=previous)
        assert result["catalog_changed"] and result["catalog"]["unclassified_count"] == 2
        assert not runtime.embedder.is_loaded


def test_store_cache_filters_body_telemetry_and_vectors_across_connections(tmp_path: Path) -> None:
    config = _seed(tmp_path)
    root = config.resolved_repo_path()
    mcp, runtime = build_mcp_server(config=config)
    status = next(tool.fn for tool in mcp._tool_manager.list_tools() if tool.name == "get_index_status")
    with closing(runtime), ExpHubStore(config.resolved_db_path()) as writer:
        snapshot = runtime.store.get_catalog_snapshot()
        (root / ENTRY).write_text("# 配置经验\n\n只修改正文内容。\n", encoding="utf-8")
        assert not status(catalog_version=snapshot.version)["catalog_changed"]
        assert "只修改正文" in writer.get_document(ENTRY).content
        writer.record_telemetry(harness="test", event_type="feedback", outcome="helpful")
        writer.upsert_embedding(ENTRY, "test", "test", [1.0, 0.0], "test")
        assert runtime.store.get_catalog_snapshot() is snapshot
        # 另一连接直接修改索引，磁盘指纹没有变化。
        writer.delete_documents([ENTRY])
        assert status(catalog_version=snapshot.version)["catalog"]["experience_count"] == 0
        writer.upsert_document(parse_markdown_file(root / ENTRY, root, config))
        assert not status(catalog_version=snapshot.version)["catalog_changed"]


def test_version_is_portable_stable_and_bounded(tmp_path: Path) -> None:
    versions = set()
    first_machine = _seed(tmp_path / "电脑 A")
    second_machine = _seed(tmp_path / "电脑 B")
    os.utime(second_machine.resolved_repo_path() / ENTRY, (1000000000, 1000000000))
    for config in (first_machine, second_machine, second_machine):
        mcp, runtime = build_mcp_server(config=config)
        with closing(runtime):
            versions.add(_version(mcp.instructions))
    assert len(versions) == 1
    rows = [("experience", f"中文 目录/{i}/文档.md", f"分类 {i}", "超长标题" * 200) for i in range(300)]
    first = CatalogSnapshot.from_rows(rows)
    second = CatalogSnapshot.from_rows((k, p.replace("/", "\\"), c, t) for k, p, c, t in reversed(rows))
    assert first.version == second.version
    assert first.catalog["experience_count"] == 300 and first.catalog["truncated"]
    assert len(json.dumps(first.catalog, ensure_ascii=False)) <= MAX_CATALOG_CHARS
    assert len(first.format_instructions()) <= MAX_CATALOG_CHARS


def test_catalog_limits_apply_before_rendering_and_after_repository_empties(tmp_path: Path) -> None:
    config = _seed(tmp_path)
    root = config.resolved_repo_path()
    mcp, runtime = build_mcp_server(config=config)
    status = next(tool.fn for tool in mcp._tool_manager.list_tools() if tool.name == "get_index_status")
    with closing(runtime):
        original = _version(mcp.instructions)
        for path in root.rglob("*.md"):
            path.unlink()
        empty = status(catalog_version=original)
        assert empty["catalog_changed"]
        assert empty["catalog"] == {
            "experience_count": 0, "template_count": 0, "unclassified_count": 0,
            "categories": [], "templates": [],
        }
        assert not status(catalog_version=empty["catalog_version"])["catalog_changed"]

    rows = [("template", f"模板/{i}.md", "", "超长模板" * 60) for i in range(10)]
    rows += [("experience", f"经验/{i}.md", str(i // 6), "长标题" * 40) for i in range(36)]
    rows.append(("unclassified", "草稿.md", "", "草稿"))
    snapshot = CatalogSnapshot.from_rows(rows)
    assert len(snapshot.catalog["templates"]) == 8
    assert snapshot.catalog["truncated"]
    assert len(json.dumps(snapshot.catalog, ensure_ascii=False)) <= MAX_CATALOG_CHARS
    assert len(snapshot.format_instructions()) <= MAX_CATALOG_CHARS
    fields = snapshot.tool_fields(None)
    fields["catalog"]["templates"].clear()
    assert len(snapshot.catalog["templates"]) == 8


def test_external_config_ignore_restore_reclassify_and_switch_repo(tmp_path: Path) -> None:
    config = _seed(tmp_path)
    path = tmp_path / "config.toml"
    save_config(config, path)
    mcp, runtime = build_mcp_server(config_path=path)
    status = next(tool.fn for tool in mcp._tool_manager.list_tools() if tool.name == "get_index_status")
    with closing(runtime):
        original = _version(mcp.instructions)
        config.ignored_dir_paths = ["经验/系统 环境/"]
        save_repo_config(config)
        ignored = status(catalog_version=original)
        assert ignored["catalog_changed"] and ignored["catalog"]["experience_count"] == 0
        config.ignored_dir_paths = []
        save_repo_config(config)
        restored = status(catalog_version=ignored["catalog_version"])
        assert restored["catalog_changed"] and restored["catalog_version"] == original
        config.lint.preset = "generic"
        save_repo_config(config)
        assert not status(catalog_version=original)["catalog_changed"]
        config.experience_categories_enabled = False
        save_repo_config(config)
        regrouped = status(catalog_version=original)
        assert regrouped["catalog_changed"] and regrouped["catalog"]["categories"][0]["name"] == ""
        # 同一个数据库切换到目录结构及文件时间完全相同的另一仓库。
        other = _seed(tmp_path / "第二台机器")
        other.db_path = config.db_path
        other.experience_categories_enabled = False
        _write(other.resolved_repo_path(), ENTRY, "不同经验")
        for name in (ENTRY, TEMPLATE, "未整理.md"):
            ts = (config.resolved_repo_path() / name).stat().st_mtime_ns
            os.utime(other.resolved_repo_path() / name, ns=(ts, ts))
        save_config(other, path)
        switched = status(catalog_version=regrouped["catalog_version"])
        assert switched["catalog_changed"] and switched["catalog"]["categories"][0]["titles"] == ["不同经验"]


def test_stateless_http_catalog_recovery_and_independent_clients(tmp_path: Path) -> None:
    config = _seed(tmp_path)
    mcp, runtime = build_mcp_server(config=config)
    app = mcp.streamable_http_app(stateless_http=True, json_response=True)
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
    with closing(runtime), TestClient(app, base_url="http://127.0.0.1:8000", headers=headers) as client:
        def status(**kwargs):
            response = client.post("/mcp", json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "get_index_status", "arguments": kwargs},
            })
            assert response.status_code == 200, response.text
            return response.json()["result"]["structuredContent"]

        first = status()
        assert first["catalog_changed"] is True
        assert first["catalog"] == {
            "experience_count": 1, "template_count": 1, "unclassified_count": 1,
            "categories": [{"name": "系统 环境", "count": 1, "titles": ["配置经验"]}],
            "templates": ["示例模板"],
        }
        old = first["catalog_version"]
        for invalid in ("", " ", None, "unknown"):
            assert status(catalog_version=invalid) == first
        forced = status(catalog_version=old, include_catalog=True)
        assert forced["catalog_changed"] is False and forced["catalog"] == first["catalog"]
        _write(config.resolved_repo_path(), "经验/新增/其他.md", "新标题")
        latest = status(catalog_version=old)
        assert latest["catalog_changed"] and latest["catalog"]["experience_count"] == 2
        for version in (latest["catalog_version"], old, latest["catalog_version"], old):
            data = status(catalog_version=version)
            assert data["catalog_changed"] == (version == old) == ("catalog" in data)
            assert data["catalog_version"] == latest["catalog_version"]


def test_later_connections_refresh_handshake_before_first_tool(tmp_path: Path) -> None:
    config = _seed(tmp_path)
    mcp, runtime = build_mcp_server(config=config)
    initial = _version(mcp.instructions)

    async def run() -> None:
        previous = initial
        for mode in ("legacy", "auto"):
            title = f"新增标题 {mode}"
            _write(config.resolved_repo_path(), f"经验/会话/{mode}.md", title)
            async with Client(mcp, mode=mode) as client:
                current = _version(client.instructions)
                assert current != previous and title in client.instructions
                previous = current
                result = await client.call_tool("get_entry_template", {"catalog_version": current})
                assert result.structured_content["catalog_changed"] is False

    with closing(runtime):
        asyncio.run(run())
