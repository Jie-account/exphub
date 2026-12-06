"""评测脚本防回归单元测试：覆盖 v0.5.0 配置兼容、合成多形态语料与 Linter 检出基准。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from exphub.core.config import ExpHubConfig, save_config
from exphub.core.embedder import Embedder

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script_module(rel_path: str, module_name: str) -> Any:
    """按文件路径动态加载 `eval/scripts/` 中的评测脚本模块。"""
    script_path = _REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


class _DeterministicHashEmbedder(Embedder):
    """轻量确定性假向量模型（毫秒级测试用，不加载任何 ONNX 权重）。"""

    provider = "local"
    model_name = "fake-eval-hash-v1"

    def __init__(self, dim: int = 32) -> None:
        self._dim = dim

    @property
    def is_enabled(self) -> bool:
        return True

    @property
    def is_loaded(self) -> bool:
        return True

    def _encode_one(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        for ch in text.lower():
            vec[ord(ch) % self._dim] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [self._encode_one(t) for t in texts]

    def embed_query(self, query: str) -> list[float]:
        return self._encode_one(query)


def test_existing_eval_scripts_build_v050_config_with_chinese_paths(tmp_path: Path) -> None:
    """验证修复后的检索/内存评测脚本兼容 v0.5.0 仓库配置且支持中文目录。"""
    retrieval_mod = _load_script_module("eval/scripts/run_retrieval_eval.py", "exphub_eval_retrieval")
    memory_mod = _load_script_module("eval/scripts/run_memory_lifecycle_eval.py", "exphub_eval_memory")

    # 场景 1：无 repo.toml 的中文结构化仓库（自动探测唯一经验目录）
    plain_repo = tmp_path / "中文评测库"
    (plain_repo / "经验" / "系统与环境").mkdir(parents=True)
    (plain_repo / "经验" / "系统与环境" / "条目.md").write_text("# 测试\n\n摘要。\n", encoding="utf-8")

    cfg_r = retrieval_mod.build_eval_config(plain_repo, tmp_path / "r.db", model_name="BAAI/bge-small-zh-v1.5")
    assert cfg_r.experience_root == "经验"
    assert cfg_r.embedder.mode == "local"
    assert cfg_r.embedder.local.model_name == "BAAI/bge-small-zh-v1.5"

    cfg_m = memory_mod.build_eval_config(plain_repo, tmp_path / "m.db")
    assert cfg_m.experience_root == "经验"
    assert cfg_m.embedder.mode == "none"

    # 场景 2：带 `.exphub/repo.toml` 的仓库应自动继承目录规则
    portable_repo = tmp_path / "随库配置经验库"
    (portable_repo / "lessons").mkdir(parents=True)
    seed_cfg = ExpHubConfig(
        repo_path=str(portable_repo),
        db_path=str(tmp_path / "seed.db"),
        experience_root="lessons",
        experience_categories_enabled=False,
        experience_dirs=[],
    )
    save_config(seed_cfg, tmp_path / "seed_cfg.toml")

    cfg_inherited = retrieval_mod.build_eval_config(portable_repo, tmp_path / "r2.db")
    assert cfg_inherited.experience_root == "lessons"
    assert cfg_inherited.experience_categories_enabled is False


def test_scale_and_ablation_eval_corpus_structure_and_pipeline() -> None:
    """验证混合长度合成语料形态约束、规模评测流水线与 Linter 检出基准。"""
    scale_mod = _load_script_module("eval/scripts/run_scale_and_ablation_eval.py", "exphub_eval_scale")

    docs, queries = scale_mod.build_golden_docs_and_queries()
    assert len(docs) == 20
    assert len(queries) == 32

    by_style: dict[str, list[Any]] = {}
    for d in docs:
        by_style.setdefault(d.doc_style, []).append(d)
    assert set(by_style.keys()) == {"short_structured", "long_h2_sections", "long_h3_nested", "long_headingless"}
    assert all(len(v) == 5 for v in by_style.values())

    # 验证长文档均超过单向量 1500 字符截断边界，且无标题/H3 结构严格符合约定
    for style in ("long_h2_sections", "long_h3_nested", "long_headingless"):
        for d in by_style[style]:
            assert len(d.content) > 1600, f"{d.rel_path} length={len(d.content)}"

    for d in by_style["long_headingless"]:
        assert not any(line.lstrip().startswith("#") for line in d.content.splitlines()), d.rel_path

    for d in by_style["long_h3_nested"]:
        assert "### " in d.content and "```" in d.content, d.rel_path
        assert "\n## " not in d.content, d.rel_path

    # 端到端轻量运行 30 篇规模基准（使用确定性假向量）
    payload = scale_mod.run_benchmark(
        scales=[30],
        model_name="fake-eval-hash-v1",
        real_embed_limit=30,
        seed=2026,
        tag="unit-test",
        embedder_override=_DeterministicHashEmbedder(),
    )
    payload["json_filename"] = "unit-test.json"

    assert payload["scale_order"] == ["30"]
    s30 = payload["scales"]["30"]
    assert s30["total_docs"] == 30
    assert s30["modes"]["fts_only"]["total_queries"] == 32
    assert s30["modes"]["vector_only"]["total_queries"] == 32
    assert s30["modes"]["hybrid_local"]["total_queries"] == 32
    assert s30["context_overhead"]["exphub_mcp_io_rounds"] == 2
    assert s30["context_overhead"]["baseline_best_io_rounds"] == 3

    # 注入的 6 类违规必须 100% 检出且合规样本零误报
    lint_res = payload["linter_benchmark"]
    assert lint_res["recall"] == 1.0
    assert lint_res["clean_doc_false_positives"] == 0

    md = scale_mod.render_markdown_report(payload)
    assert "文档嵌套基线 vs ExpHub MCP" in md
    assert "动态规则 Linter 缺陷检出率实测" in md
