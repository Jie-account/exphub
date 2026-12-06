"""End-to-end validation for the bundled zero-privacy `examples/demo-repo` repository."""

from __future__ import annotations

from pathlib import Path

from exphub.core.chunker import MarkdownHybridChunker
from exphub.core.config import (
    ExpHubConfig,
    RetrievalConfig,
    detect_repository_layout,
    load_config,
    serialize_config_toml,
)
from exphub.core.embedder import NoneEmbedder
from exphub.core.guidance import load_guidance_book
from exphub.core.indexer import reindex_repository
from exphub.core.linter import run_lint
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore

_DEMO_REPO = Path(__file__).resolve().parents[1] / "examples" / "demo-repo"


def test_demo_repo_portable_config_indexing_chunking_search_and_lint(tmp_path: Path) -> None:
    """确保内置 `examples/demo-repo` 开箱即用：随仓配置、四形态分块、检索、质检与指令中心全链路通过。"""
    assert _DEMO_REPO.is_dir()

    layout = detect_repository_layout(_DEMO_REPO)
    assert layout.has_repo_config is True
    assert layout.experience_root == "experiences"
    assert layout.template_root == "templates"
    assert layout.active_lint_rules >= 5

    # 仅写入本机级 config.toml（零写入仓库目录），验证跨机拉取自动叠加 `.exphub/repo.toml`
    cfg_path = tmp_path / "demo-config.toml"
    db_path = tmp_path / "demo-index.db"
    seed_cfg = ExpHubConfig(repo_path=str(_DEMO_REPO), db_path=str(db_path))
    cfg_path.write_text(serialize_config_toml(seed_cfg, include_repo_fields=False), encoding="utf-8")
    cfg = load_config(cfg_path)
    assert cfg.experience_root == "experiences"
    assert cfg.template_root == "templates"

    # 指令中心加载 2 条演示规则
    book = load_guidance_book(cfg.resolved_guidance_path())
    assert len(book.rules) == 2

    with ExpHubStore(db_path) as store:
        idx = reindex_repository(cfg, store, embedder=NoneEmbedder())
        assert idx.total_files == 8
        stats = store.get_stats()
        assert stats["by_kind"]["experience"] == 5
        assert stats["by_kind"]["template"] == 1
        assert stats["by_kind"]["meta"] == 1
        assert stats["by_kind"]["unclassified"] == 1

        # 验证四级分块器对演示库四形态文档（短文 / ## 长文 / ###+代码块 / 无标题长文）均工作正常
        chunker = MarkdownHybridChunker(RetrievalConfig())
        redis_doc = store.get_document("experiences/后端与存储/Redis集群主从切换与槽位迁移排障手册.md")
        nginx_doc = store.get_document("experiences/后端与存储/Nginx代理SSE流式缓冲排查.md")
        linux_doc = store.get_document("experiences/后端与存储/Linux句柄耗尽应急复盘.md")
        ps_doc = store.get_document("experiences/系统与环境/PowerShell执行策略受限排查.md")
        assert redis_doc and nginx_doc and linux_doc and ps_doc

        assert len(chunker.chunk_document(ps_doc)) == 1
        assert len(chunker.chunk_document(redis_doc)) >= 3
        nginx_chunks = chunker.chunk_document(nginx_doc)
        assert len(nginx_chunks) >= 2
        assert all("单井号注释" not in c.heading_path for c in nginx_chunks)
        assert len(chunker.chunk_document(linux_doc)) >= 2

        # 检索命中演示长文档尾部
        engine = HybridSearchEngine(cfg, store, embedder=NoneEmbedder())
        try:
            resp = engine.search("ClusterTopologyRefreshOptions 拓扑刷新", top_k=3)
            assert resp.hits
            assert resp.hits[0].doc_id == "experiences/后端与存储/Redis集群主从切换与槽位迁移排障手册.md"
        finally:
            engine.close()

        # Linter 精准检出演示样例的 2 类刻意注入缺陷，且其余 4 篇合规经验零误报
        report = run_lint(cfg, store)
        defect_doc = "experiences/系统与环境/质量体检演示样例.md"
        defect_rules = {f.rule_id for f in report.findings if f.doc_id == defect_doc}
        assert "broken-internal-link" in defect_rules
        assert "missing-conditions" in defect_rules
        clean_findings = [f for f in report.findings if f.doc_id != defect_doc]
        assert clean_findings == []
