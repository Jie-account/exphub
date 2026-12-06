"""End-to-end tests for chunk_embeddings, chunk_hash incremental reuse, Max-Sim search, and vector gating."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from exphub.core.config import ExpHubConfig, LintConfig, LintRuleOverride, RetrievalConfig
from exphub.core.embedder import Embedder
from exphub.core.indexer import reindex_repository
from exphub.core.linter import run_lint
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore


class _CountingSectionEmbedder(Embedder):
    """记录调用明细的确定性模拟向量器：按主题词映射 4 维正交向量，便于验证分块召回与增量复用。"""

    def __init__(self) -> None:
        self.embedded_batches: list[list[str]] = []

    @property
    def provider(self) -> str:
        return "local"

    @property
    def model_name(self) -> str:
        return "counting-section-mock"

    @property
    def total_encoded_texts(self) -> int:
        return sum(len(batch) for batch in self.embedded_batches)

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        batch = list(texts)
        self.embedded_batches.append(batch)
        out: list[list[float]] = []
        for text in batch:
            # 模拟真实 512-token 模型截断窗口（仅看到前 600 字符）
            window = text[:600]
            if any(k in window for k in ("拓扑刷新", "topology_refresh", "槽位迁移")):
                out.append([1.0, 0.0, 0.0, 0.0])
            elif any(k in window for k in ("Gradle", "缓存目录锁定")):
                out.append([0.0, 1.0, 0.0, 0.0])
            elif any(k in window for k in ("低相关噪声", "weak_signal")):
                out.append([0.2, 0.0, 0.98, 0.0])
            else:
                out.append([0.0, 0.0, 0.0, 1.0])
        return out


def test_chunk_max_sim_recalls_long_doc_tail_and_preserves_short_doc_compactness(tmp_path: Path) -> None:
    """长文档尾部知识在 whole_doc 下因截断漏检，在 markdown_hybrid 下通过 Max-Sim 精准召回并透传命中章节与片段。"""
    repo = tmp_path / "中文分块检索库"
    (repo / "经验" / "后端与存储").mkdir(parents=True)

    bg = "常规集群部署与基础监控巡检流程说明，描述多节点环境下日常连接池指标采集与基线核验步骤。" * 18
    long_doc = (
        "# Redis 集群高并发排障手册\n\n"
        f"## 一、基础巡检与背景\n\n{bg}\n\n"
        "## 二、常规慢日志核验\n\n"
        "先查看慢查询与客户端连接数，但该类表象往往掩盖底层路由陈旧问题。" * 8
        + "\n\n## 三、尾部拓扑刷新方案\n\n"
        "当发生槽位迁移时，必须开启客户端异步拓扑刷新参数 `cluster_topology_refresh`，避免持续向旧主节点重试导致雪崩。\n"
    )
    short_doc = "# Gradle 缓存目录锁定\n\n升级 Gradle 版本并清理临时锁文件即可恢复。\n"

    (repo / "经验" / "后端与存储" / "Redis排障.md").write_text(long_doc, encoding="utf-8")
    (repo / "经验" / "后端与存储" / "Gradle缓存.md").write_text(short_doc, encoding="utf-8")

    # 1. whole_doc 基线：尾部超过 600 字符窗口被截断，纯向量无法识别“拓扑刷新”
    db_path = tmp_path / "index.db"
    cfg_whole = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(db_path),
        experience_root="经验",
        experience_dirs=[],
        retrieval=RetrievalConfig(chunk_strategy="whole_doc"),
    )
    cfg_whole.embedder.mode = "local"

    cfg_hybrid = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(db_path),
        experience_root="经验",
        experience_dirs=[],
        retrieval=RetrievalConfig(
            chunk_strategy="markdown_hybrid",
            short_doc_threshold=300,
            max_chunk_chars=450,
            min_chunk_chars=100,
            chunk_overlap_chars=50,
        ),
    )
    cfg_hybrid.embedder.mode = "local"

    emb = _CountingSectionEmbedder()
    with ExpHubStore(db_path) as store:
        reindex_repository(cfg_whole, store, embedder=emb)
        reindex_repository(cfg_hybrid, store, embedder=emb)

        # 两种策略在同一个 index.db 中独立共存
        stats = store.get_stats()
        strategies = {item["chunk_strategy"] for item in stats["chunk_embeddings"]}
        assert strategies == {"whole_doc", "markdown_hybrid"}

        # 语义查询（故意不与正文完全词法重合，测试纯向量 Max-Sim 召回）
        eng_whole = HybridSearchEngine(cfg_whole, store, embedder=emb)
        eng_np = HybridSearchEngine(cfg_hybrid, store, embedder=emb, use_vector_cache=True, use_numpy=True)
        eng_py = HybridSearchEngine(cfg_hybrid, store, embedder=emb, use_vector_cache=True, use_numpy=False)
        eng_raw = HybridSearchEngine(cfg_hybrid, store, embedder=emb, use_vector_cache=False)
        try:
            r_whole = eng_whole.search("topology_refresh", top_k=3)
            # whole_doc 下尾部被截断，向量相似度为 0
            redis_whole = [h for h in r_whole.hits if h.doc_id == "经验/后端与存储/Redis排障.md"]
            assert not redis_whole or (redis_whole[0].vector_similarity or 0.0) == 0.0

            r_np = eng_np.search("topology_refresh", top_k=3)
            r_py = eng_py.search("topology_refresh", top_k=3)
            r_raw = eng_raw.search("topology_refresh", top_k=3)

            assert r_np.hits[0].doc_id == "经验/后端与存储/Redis排障.md"
            assert r_np.hits[0].vector_similarity == 1.0
            assert r_np.hits[0].matched_heading == "三、尾部拓扑刷新方案"
            assert r_np.hits[0].matched_snippet is not None
            assert "cluster_topology_refresh" in r_np.hits[0].matched_snippet

            # numpy / 纯 Python / 无缓存三路径完全等价
            for other in (r_py, r_raw):
                assert [h.doc_id for h in other.hits] == [h.doc_id for h in r_np.hits]
                assert other.hits[0].matched_heading == r_np.hits[0].matched_heading
                assert other.hits[0].matched_snippet == r_np.hits[0].matched_snippet

            # 短单块文档命中时保持卡片精简，不重复注入 matched_heading / matched_snippet
            r_short = eng_np.search("Gradle 缓存目录锁定", top_k=3)
            assert r_short.hits[0].doc_id == "经验/后端与存储/Gradle缓存.md"
            assert r_short.hits[0].matched_heading is None
            assert r_short.hits[0].matched_snippet is None
        finally:
            eng_whole.close()
            eng_np.close()
            eng_py.close()
            eng_raw.close()


def test_chunk_hash_incremental_reuse_and_mean_pool_linter_compatibility(tmp_path: Path) -> None:
    """修改多章节长文档中的单节时仅对该节调用模型编码；均值池化文档向量持续兼容 SemanticDuplicateRule。"""
    repo = tmp_path / "增量复用库"
    (repo / "经验" / "系统与环境").mkdir(parents=True)

    sec1 = "第一章详述 Linux 内核 TCP TIME_WAIT 连接回收与端口范围调优方法，涵盖 sysctl 关键参数基线。" * 4
    sec2_v1 = "第二章介绍连接池偶发阻塞时的线程栈抓取方法，通过 jstack 识别锁等待热点。" * 4
    sec2_v2 = "第二章更新：补充使用 async-profiler 采集锁竞争火焰图，并核对连接池最大生存时间配置。" * 4
    sec3 = "第三章总结生产发布后的灰度验证指标，包含错误率、P99 延迟与内存水位自动回滚策略。" * 4

    doc_file = repo / "经验" / "系统与环境" / "内核与连接调优.md"
    doc_file.write_text(
        f"# 内核与连接调优\n\n## 第一章\n\n{sec1}\n\n## 第二章\n\n{sec2_v1}\n\n## 第三章\n\n{sec3}\n",
        encoding="utf-8",
    )

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "reuse.db"),
        experience_root="经验",
        experience_dirs=[],
        retrieval=RetrievalConfig(
            chunk_strategy="markdown_hybrid",
            short_doc_threshold=200,
            max_chunk_chars=450,
            min_chunk_chars=100,
            chunk_overlap_chars=40,
        ),
        lint=LintConfig(
            preset="none",
            overrides={
                "semantic-duplicate": LintRuleOverride(enabled=True, severity="warning", threshold=0.95),
            },
        ),
    )
    cfg.embedder.mode = "local"
    emb = _CountingSectionEmbedder()

    with ExpHubStore(cfg.resolved_db_path()) as store:
        res1 = reindex_repository(cfg, store, embedder=emb)
        assert res1.embedded == 1
        first_encoded_chunks = emb.total_encoded_texts
        assert first_encoded_chunks >= 3

        # 仅修改第二章，再次增量索引时应仅重算 1 个改动分块
        doc_file.write_text(
            f"# 内核与连接调优\n\n## 第一章\n\n{sec1}\n\n## 第二章\n\n{sec2_v2}\n\n## 第三章\n\n{sec3}\n",
            encoding="utf-8",
        )
        emb.embedded_batches.clear()
        res2 = reindex_repository(cfg, store, embedder=emb)
        assert res2.embedded == 1
        assert emb.total_encoded_texts == 1
        assert "async-profiler" in emb.embedded_batches[0][0]

        # 写入另一篇语义一致文档，验证均值池化同步维护的 embeddings 表仍可被 SemanticDuplicateRule 检出
        (repo / "经验" / "系统与环境" / "相似调优副本.md").write_text(
            "# 相似调优副本\n\n描述通用系统调优内容。\n",
            encoding="utf-8",
        )
        reindex_repository(cfg, store, embedder=emb)
        doc_embs = store.list_embeddings(emb.provider, emb.model_name)
        assert len(doc_embs) == 2

        # 修改 config 的本地模型名与 mock 对齐后执行语义查重
        cfg.embedder.local.model_name = emb.model_name
        lint_report = run_lint(cfg, store)
        assert any(f.rule_id == "semantic-duplicate" for f in lint_report.findings)


def test_min_vector_similarity_gating_filters_low_similarity_noise(tmp_path: Path) -> None:
    """配置 min_vector_similarity 门控后，低于阈值的弱相关向量候选不得进入 RRF 排名。"""
    repo = tmp_path / "门控测试库"
    (repo / "经验" / "后端与存储").mkdir(parents=True)
    (repo / "经验" / "后端与存储" / "强相关.md").write_text(
        "# 拓扑刷新修复\n\n开启拓扑刷新参数修复迁移报错。\n",
        encoding="utf-8",
    )
    (repo / "经验" / "后端与存储" / "弱相关噪声.md").write_text(
        "# 弱相关记录\n\n包含低相关噪声与 weak_signal 示例文本。\n",
        encoding="utf-8",
    )

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "gate.db"),
        experience_root="经验",
        experience_dirs=[],
        retrieval=RetrievalConfig(chunk_strategy="markdown_hybrid", min_vector_similarity=0.5),
    )
    cfg.embedder.mode = "local"
    emb = _CountingSectionEmbedder()

    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store, embedder=emb)
        eng = HybridSearchEngine(cfg, store, embedder=emb)
        try:
            # 查询向量 [1, 0, 0, 0] 与强相关相似度=1.0，与弱相关噪声相似度=0.2 (< 0.5 门控)
            resp = eng.search("topology_refresh", top_k=5)
            by_id = {h.doc_id: h for h in resp.hits}
            assert "经验/后端与存储/强相关.md" in by_id
            assert "vector:local" in by_id["经验/后端与存储/强相关.md"].match_sources
            assert "经验/后端与存储/弱相关噪声.md" not in by_id
        finally:
            eng.close()
