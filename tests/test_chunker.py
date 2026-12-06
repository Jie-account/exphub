"""Tests for RetrievalConfig, Chunker SPI, and 4-level adaptive MarkdownHybridChunker."""

from __future__ import annotations

from pathlib import Path

import pytest

from exphub.core.chunker import (
    MarkdownHybridChunker,
    WholeDocChunker,
    create_chunker,
)
from exphub.core.config import ExpHubConfig, RetrievalConfig, load_config, save_config, serialize_config_toml
from exphub.core.indexer import _build_embedding_text
from exphub.core.parser import ParsedDocument, compute_content_hash


def _make_doc(
    content: str,
    *,
    doc_id: str = "经验/后端与存储/示例文档.md",
    title: str = "示例排查经验",
    category: str = "后端与存储",
    summary: str = "示例摘要内容。",
    conditions: str = "适用于 Linux / Windows 生产环境。",
) -> ParsedDocument:
    """构造用于分块器单测的轻量 ParsedDocument（含中文路径）。"""
    return ParsedDocument(
        doc_id=doc_id,
        rel_path=doc_id,
        title=title,
        doc_kind="experience",
        category=category,
        summary=summary,
        conditions=conditions,
        source_line="来源：test | 更新：2026-12-06",
        verification_status="verified",
        tags=[category] if category else [],
        content=content,
        content_hash=compute_content_hash(content),
        mtime=1700000000.0,
        links=[],
    )


def test_retrieval_config_validation_and_toml_roundtrip(tmp_path: Path) -> None:
    """验证 [retrieval] 配置校验规则与 TOML 零侵入序列化/反序列化。"""
    default_cfg = ExpHubConfig(repo_path=str(tmp_path), db_path=str(tmp_path / "idx.db"))
    # 默认配置下不污染 config.toml
    assert "[retrieval]" not in serialize_config_toml(default_cfg)

    # 非法边界校验
    with pytest.raises(ValueError, match="chunk_overlap_chars"):
        RetrievalConfig(max_chunk_chars=300, chunk_overlap_chars=300)
    with pytest.raises(ValueError, match="min_chunk_chars"):
        RetrievalConfig(max_chunk_chars=300, min_chunk_chars=350)

    # 自定义配置可无损往返持久化
    custom_cfg = ExpHubConfig(
        repo_path=str(tmp_path),
        db_path=str(tmp_path / "idx.db"),
        retrieval=RetrievalConfig(
            chunk_strategy="whole_doc",
            short_doc_threshold=700,
            max_chunk_chars=520,
            min_chunk_chars=140,
            chunk_overlap_chars=60,
            min_vector_similarity=0.35,
        ),
    )
    cfg_path = tmp_path / "config.toml"
    save_config(custom_cfg, cfg_path)
    loaded = load_config(cfg_path)
    assert loaded.retrieval == custom_cfg.retrieval
    assert isinstance(create_chunker(loaded.retrieval), WholeDocChunker)
    assert isinstance(create_chunker(RetrievalConfig()), MarkdownHybridChunker)


def test_whole_doc_chunker_matches_legacy_embedding_text() -> None:
    """WholeDocChunker 的 embed_text 应与 v0.5.0 _build_embedding_text 逐字符一致。"""
    doc = _make_doc("# 标题\n\n" + ("正文内容测试。" * 400))
    chunker = WholeDocChunker()
    chunks = chunker.chunk_document(doc)
    assert len(chunks) == 1
    assert chunks[0].chunk_index == 0
    assert chunks[0].heading_path == ""
    assert chunks[0].embed_text == _build_embedding_text(doc)


def test_level1_short_doc_passthrough_and_empty_doc_fallback() -> None:
    """短文档应整篇直通为 1 块且附带上下文前缀；空正文文档应安全回退。"""
    short_content = (
        "---\nkind: experience\ntitle: 短经验条目\n---\n"
        "# 短经验条目\n\n"
        "遇到端口被占用时，优先检查遗留后台进程并使用 `netstat -ano` 定位 PID。\n\n"
        "## 适用条件\n\nWindows 11 已验证。\n"
    )
    doc = _make_doc(short_content, title="短经验条目")
    chunker = MarkdownHybridChunker(RetrievalConfig(short_doc_threshold=550))
    chunks = chunker.chunk_document(doc)
    assert len(chunks) == 1
    assert chunks[0].heading_path == ""
    assert chunks[0].embed_text.startswith("[文档：短经验条目 | 分类：后端与存储]\n")
    assert "kind: experience" not in chunks[0].raw_text

    # 仅含 Frontmatter 的空正文文档不应返回空列表
    empty_doc = _make_doc("---\nkind: experience\n---\n\n", title="仅元数据文档", summary="元数据摘要")
    empty_chunks = chunker.chunk_document(empty_doc)
    assert len(empty_chunks) == 1
    assert "元数据摘要" in empty_chunks[0].raw_text


def test_level2_h3_nested_without_h2_and_fenced_code_hash_comments() -> None:
    """不使用 ## 仅使用 ###/#### 的文档，以及代码块内含 # / ## / ### 注释时均应精准切分。"""
    filler = "这是一段用于拉长文档体积的系统运行背景说明，描述多节点部署时的常规配置与监控基线。" * 5
    content = f"""# 微服务连接池排查

{filler}

### 1. 环境检查与诊断脚本

{filler}

```bash
# 这是 Shell 脚本注释，绝对不能被当作 H1 标题
## 这是双井号注释，绝对不能被当作 H2 标题
### 这是三井号注释，绝对不能被当作 H3 标题
export HIKARI_MAX_POOL=32
curl -s http://127.0.0.1:8080/actuator/metrics/hikaricp.connections
```

~~~python
# 波浪号围栏代码块内的 Python 注释同样不能触发标题切分
def check_pool():
    return "ok"
~~~

### 2. 尾部根因与调优参数

#### 2.1 连接泄漏定位

开启 `leakDetectionThreshold=2000` 后，日志直接打印未关闭事务的完整调用栈 `OrderRepo.lockRow`。
将 `maximumPoolSize` 调整为 `2 * CPU_CORES + 4` 后，P99 延迟从 1.8s 降至 18ms。
"""
    doc = _make_doc(content, title="微服务连接池排查")
    chunker = MarkdownHybridChunker(RetrievalConfig(short_doc_threshold=300, max_chunk_chars=480, min_chunk_chars=120))
    chunks = chunker.chunk_document(doc)

    assert len(chunks) >= 3
    heading_paths = [c.heading_path for c in chunks]
    # 绝不将代码块内的注释误解析为标题
    assert all("Shell 脚本注释" not in hp and "双井号注释" not in hp and "波浪号围栏" not in hp for hp in heading_paths)
    # 正确捕获无 ## 时的 ### 与 ### > #### 嵌套路径
    assert any("1. 环境检查与诊断脚本" in hp for hp in heading_paths)
    assert any("2. 尾部根因与调优参数 > 2.1 连接泄漏定位" in hp for hp in heading_paths)
    # 尾部关键调优内容完整落入独立块且携带上下文路径前缀
    tail_chunks = [c for c in chunks if "leakDetectionThreshold=2000" in c.raw_text]
    assert len(tail_chunks) == 1
    assert "[文档：微服务连接池排查 | 分类：后端与存储 | 章节：2. 尾部根因与调优参数 > 2.1 连接泄漏定位]" in tail_chunks[0].embed_text


def test_level3_headingless_paragraphs_and_tiny_section_merging() -> None:
    """无标题长文档应按自然段重叠打包；极短父导语、同级短小节与尾注应合理合并。"""
    # 1. 无标题长文档（零 # 标题）
    paras = [
        f"第 {i} 段背景描述：在大型分布式服务迭代中，不同模块会持续产生日志与指标快照，需要规范记录排查轨迹以便复盘。" * 3
        for i in range(1, 7)
    ]
    paras.append(
        "最终定位结论：长事务持有行锁导致下游死锁超时，必须将第三方 HTTP 调用移出 `@Transactional` 事务边界并设置 3 秒超时。"
    )
    headingless_doc = _make_doc("\n\n".join(paras), title="无标题长文排查笔记")
    chunker = MarkdownHybridChunker(
        RetrievalConfig(short_doc_threshold=300, max_chunk_chars=420, min_chunk_chars=120, chunk_overlap_chars=60)
    )
    h_chunks = chunker.chunk_document(headingless_doc)
    assert len(h_chunks) >= 3
    assert all(c.heading_path == "" for c in h_chunks)
    assert all(len(c.raw_text) <= 420 for c in h_chunks)
    # 尾部核心结论必须完整保留，不被 1500 字符截断
    assert any("@Transactional" in c.raw_text and "移出" in c.raw_text for c in h_chunks)

    # 2. 父级短导语 + 同级短小节 + 极短尾注合并
    structured = f"""# 多小节合并测试

{"背景说明段落内容。" * 40}

## 排查步骤

按以下两步执行：

### 步骤 A

检查 DNS 解析耗时是否异常。

### 步骤 B

检查 Keep-Alive 连接复用状态。

## 附录

来源：内部压测 | 更新：2026-12-06
"""
    s_doc = _make_doc(structured, title="多小节合并测试")
    s_chunks = chunker.chunk_document(s_doc)
    # 父级导语“按以下两步执行”应并入步骤 A，且步骤 A/B 应合并为一个同父级块
    merged_step_chunks = [c for c in s_chunks if "按以下两步执行" in c.raw_text]
    assert len(merged_step_chunks) == 1
    assert "步骤 A" in merged_step_chunks[0].heading_path
    assert "步骤 B" in merged_step_chunks[0].heading_path
    assert "Keep-Alive" in merged_step_chunks[0].raw_text
    # 极短尾注不应单独形成 20 字垃圾块
    assert all(len(c.raw_text) >= 40 for c in s_chunks)


def test_level4_oversized_table_code_and_punctuationless_wall_of_text() -> None:
    """超长表格应重复表头续块；超长代码块保留围栏；无标点超长纯文本通过滑窗安全切分不死循环。"""
    cfg = RetrievalConfig(short_doc_threshold=200, max_chunk_chars=300, min_chunk_chars=80, chunk_overlap_chars=50)
    chunker = MarkdownHybridChunker(cfg)

    # 1. 超长 Markdown 表格
    table_rows = ["| 参数名 | 默认值 | 推荐值 | 说明 |", "|---|---|---|---|"] + [
        f"| `param_{i:02d}` | `10` | `{i * 10}` | 用于控制队列容量与超时重试行为的参数项 {i} |"
        for i in range(1, 16)
    ]
    table_doc = _make_doc("# 参数表\n\n## 核心配置项\n\n" + "\n".join(table_rows), title="参数表")
    t_chunks = chunker.chunk_document(table_doc)
    assert len(t_chunks) >= 3
    for tc in t_chunks:
        assert tc.raw_text.startswith("| 参数名 | 默认值 | 推荐值 | 说明 |")
        assert "|---|---|---|---|" in tc.raw_text
    assert any("param_15" in tc.raw_text for tc in t_chunks)

    # 2. 超长围栏代码块
    code_lines = ["```python"] + [f"def handler_{i:02d}(payload): return payload.get('key_{i:02d}', {i})" for i in range(1, 20)] + ["```"]
    code_doc = _make_doc("# 长代码\n\n## 脚本实现\n\n" + "\n".join(code_lines), title="长代码")
    c_chunks = chunker.chunk_document(code_doc)
    assert len(c_chunks) >= 3
    for cc in c_chunks:
        assert cc.raw_text.startswith("```python\n")
        assert cc.raw_text.endswith("\n```")
    assert any("handler_19" in cc.raw_text for cc in c_chunks)

    # 3. 零换行、零标点的 1,200 字纯中文连续长串 + 尾部标记
    wall = ("无标点连续长文本测试内容" * 95) + "尾部唯一锚点TOKEN9527"
    wall_doc = _make_doc(wall, title="极限长串测试")
    w_chunks = chunker.chunk_document(wall_doc)
    assert len(w_chunks) >= 4
    assert all(len(c.raw_text) <= cfg.max_chunk_chars for c in w_chunks)
    assert any("尾部唯一锚点TOKEN9527" in c.raw_text for c in w_chunks)


def test_chunk_hash_incremental_reuse_when_single_section_edited() -> None:
    """修改多章节文档中的单一章节时，其余未改动章节的 chunk_hash 必须保持不变。"""
    sec1 = "第一章详细阐述了数据库主从复制延迟的常见指标与观测方法，涵盖复制位点、IO 线程与 SQL 线程状态监控。" * 4
    sec2_v1 = "第二章说明连接池在突发流量下耗尽的排查步骤，优先核对慢 SQL 日志与事务持锁时间。" * 4
    sec2_v2 = "第二章补充说明：除核对慢 SQL 外，还需检查连接池 `maxLifetime` 是否小于数据库 `wait_timeout`。" * 4
    sec3 = "第三章总结生产变更后的灰度放量策略，建议按 5% -> 20% -> 100% 逐步放量并设置自动回滚阈值。" * 4

    doc_v1 = _make_doc(f"# 数据库运维手册\n\n## 第一章\n\n{sec1}\n\n## 第二章\n\n{sec2_v1}\n\n## 第三章\n\n{sec3}", title="数据库运维手册")
    doc_v2 = _make_doc(f"# 数据库运维手册\n\n## 第一章\n\n{sec1}\n\n## 第二章\n\n{sec2_v2}\n\n## 第三章\n\n{sec3}", title="数据库运维手册")

    chunker = MarkdownHybridChunker(RetrievalConfig(short_doc_threshold=200, max_chunk_chars=480, min_chunk_chars=100))
    chunks_v1 = chunker.chunk_document(doc_v1)
    chunks_v2 = chunker.chunk_document(doc_v2)

    hashes_v1 = {c.heading_path: c.chunk_hash for c in chunks_v1}
    hashes_v2 = {c.heading_path: c.chunk_hash for c in chunks_v2}

    assert hashes_v1["第一章"] == hashes_v2["第一章"]
    assert hashes_v1["第三章"] == hashes_v2["第三章"]
    assert hashes_v1["第二章"] != hashes_v2["第二章"]
