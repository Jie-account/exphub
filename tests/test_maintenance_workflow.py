"""维护入口与仓库级规则在各端共用同一份生效指引。"""

from __future__ import annotations

import json
from contextlib import closing
from html import unescape
from pathlib import Path

from starlette.testclient import TestClient
from typer.testing import CliRunner

from exphub.adapters import create_default_registry, default_exphub_guidance
from exphub.cli.main import app
from exphub.core.config import ExpHubConfig, save_config
from exphub.core.templates import render_entry_template
from exphub.core.workflow import EXTEND_MARKER, maintenance_entry
from exphub.mcp.server import build_mcp_server
from exphub.web.app import create_web_app


def test_maintenance_entry_is_stable_across_adapters_and_handshake(tmp_path: Path) -> None:
    repo = tmp_path / "中文仓库"
    repo.mkdir()
    (repo / "待分类.md").write_text("# 待分类", encoding="utf-8")
    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "索引.db"))
    mcp, runtime = build_mcp_server(config=cfg)
    with closing(runtime):
        assert maintenance_entry() in mcp.instructions
        registry = create_default_registry()
        for name in ("codex", "antigravity"):
            files = registry.get(name).compile_rules(default_exphub_guidance(), tmp_path)
            generated = "\n".join(f.content for f in files)
            assert maintenance_entry("exphub.get_entry_template") in generated
            for tool in ("validate_draft", "find_similar_experiences", "classify_documents", "lint_experience_base"):
                assert tool not in generated and tool not in mcp.instructions
                assert tool in render_entry_template(cfg).workflow_hint


def test_maintenance_modes_live_across_desktop_mcp_and_cli(tmp_path: Path) -> None:
    repo = tmp_path / "中文 仓库"
    (repo / "个人经验" / "工程").mkdir(parents=True)
    path = repo / ".exphub" / "workflow-hint.md"
    cfg = ExpHubConfig(
        repo_path=str(repo), db_path=str(tmp_path / "测试.db"), experience_root="个人经验", experience_dirs=[]
    )
    cfg_path = tmp_path / "本机.toml"
    save_config(cfg, cfg_path)
    web, _, store = create_web_app(config=cfg, config_path=cfg_path)
    mcp, runtime = build_mcp_server(config_path=cfg_path)
    get = next(t.fn for t in mcp._tool_manager.list_tools() if t.name == "get_entry_template")
    endpoint = "/api/entry-template/workflow-hint"
    with closing(runtime), closing(store), TestClient(web) as client:
        assert maintenance_entry(language="zh-CN") in unescape(client.get("/").text)
        assert "get_entry_template" not in client.get("/static/js/core.js").text
        builtin = get()["workflow_hint"]
        assert "个人经验/<category>" in builtin and "include_backlinks" in builtin
        assert not path.exists()
        rules = "新增时展示完整正文。\n修订时展示完整片段。"
        form = {"workflow_hint": rules.replace("\n", "\r\n"), "workflow_hint_mode": "extend"}
        for _ in range(2):
            response = client.post(endpoint, json=form)
            assert response.status_code == 200
            data = response.json()
            assert data["workflow_hint_mode"] == "extend"
            assert data["custom_workflow_hint"] == rules
            assert data["builtin_workflow_hint"] == builtin
            assert path.read_bytes() == f"{EXTEND_MARKER}\n\n{rules}\n".encode("utf-8")
            assert "custom_workflow_hint" not in data["mcp_payload"]
            effective = get()["workflow_hint"]
            assert effective == data["mcp_payload"]["workflow_hint"] == data["workflow_hint"]
            assert effective.count(builtin) == effective.count(rules) == 1
            assert EXTEND_MARKER not in effective
        result = CliRunner().invoke(app, ["template", "--config", str(cfg_path), "--json"])
        assert result.exit_code == 0 and json.loads(result.stdout)["workflow_hint"] == effective

        for bad in ({"workflow_hint_mode": "unknown"}, {"workflow_hint_mode": None},
                    {"workflow_hint": EXTEND_MARKER}, {"workflow_hint": "  "}):
            assert client.post(endpoint, json={**form, **bad}).status_code == 400
            assert get()["workflow_hint"] == effective

        # 旧客户端可能把完整生效内容当成编辑正文，组合模式下拒绝无模式写入。
        for text in (rules, effective):
            assert client.post(endpoint, json={"workflow_hint": text}).status_code == 409
            assert get()["workflow_hint"] == effective
        for payload in ({**form, "workflow_hint_mode": "replace"}, {"workflow_hint": rules}):
            response = client.post(endpoint, json=payload)
            assert response.json()["workflow_hint_mode"] == "replace"
            assert get()["workflow_hint"] == rules
            assert path.read_bytes() == (rules + "\n").encode("utf-8")

        path.write_bytes(("\ufeff" + EXTEND_MARKER + "\r\n新规则").encode("utf-8"))
        assert get()["workflow_hint"].endswith("新规则")
        assert get()["workflow_hint_mode"] == "extend"
        assert client.post(endpoint + "/reset").json()["workflow_hint_mode"] == "builtin"
        assert get()["workflow_hint"] == builtin and not path.exists()


def test_editor_versions_bind_repository_file_and_mode(tmp_path: Path) -> None:
    repos = [tmp_path / "甲 库", tmp_path / "乙 库"]
    for repo in repos:
        (repo / ".exphub").mkdir(parents=True)
        (repo / ".exphub/entry-template.md").write_text("# 同名模板\n", encoding="utf-8")
        (repo / ".exphub/workflow-hint.md").write_text("同一规则\n", encoding="utf-8")
    cfg = ExpHubConfig(repo_path=str(repos[0]), db_path=str(tmp_path / "测试.db"))
    cfg.watcher.enabled = False
    web, _, store = create_web_app(config=cfg, config_path=tmp_path / "本机.toml")
    tpl = "/api/entry-template"
    wf = tpl + "/workflow-hint"
    with closing(store), TestClient(web) as client:
        first = client.get(tpl).json()
        assert first["repo_path"] == repos[0].resolve().as_posix()
        assert client.post("/api/config", json={"repo_path": str(repos[1])}).status_code == 200
        second = client.get(tpl).json()
        docs = (
            (tpl, "template_etag", {"template_markdown": "# 甲库草稿"}),
            (wf, "workflow_etag", {"workflow_hint": "甲库规则", "workflow_hint_mode": "extend"}),
        )
        # 内容相同也应阻止切库前发出的保存、删除请求。
        for endpoint, field, body in docs:
            assert first[field] != second[field]
            for url in (endpoint, endpoint + "/reset"):
                stale = client.post(url, json=body, headers={"If-Match": first[field]})
                assert stale.status_code == 412
                assert stale.json()["current"][field] == second[field]
        assert client.get(tpl).json() == second

        # 仅切换模式也应检出变动，模板的版本仍然有效。
        rules = repos[1] / ".exphub/workflow-hint.md"
        rules.write_text(EXTEND_MARKER + "\n\n同一规则\n", encoding="utf-8")
        stale = client.post(wf, json=docs[1][2], headers={"If-Match": second["workflow_etag"]})
        assert stale.status_code == 412
        latest = stale.json()["current"]
        assert latest["workflow_hint_mode"] == "extend"
        saved = client.post(tpl, json={"template_markdown": "# 乙库模板"}, headers={"If-Match": second["template_etag"]})
        assert saved.status_code == 200
        assert saved.json()["workflow_etag"] == latest["workflow_etag"]

        template = repos[1] / ".exphub/entry-template.md"
        template.write_text("# 外部修改\n", encoding="utf-8")
        assert client.post(tpl + "/reset", headers={"If-Match": saved.json()["template_etag"]}).status_code == 412
        assert template.read_text(encoding="utf-8") == "# 外部修改\n"
        reset = client.post(wf + "/reset", headers={"If-Match": latest["workflow_etag"]})
        assert reset.status_code == 200 and not rules.exists()
        assert client.post(wf, json=docs[1][2], headers={"If-Match": latest["workflow_etag"]}).status_code == 412
        assert not rules.exists()
