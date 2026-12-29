"""在拟落盘位置预检单篇 Markdown，不创建文件或向索引写入草稿。"""

from __future__ import annotations

import time
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from exphub.core.classification import load_classification_manifest
from exphub.core.config import ExpHubConfig
from exphub.core.embedder import Embedder
from exphub.core.ignore import IgnoreMatcher
from exphub.core.linter.base import LintFinding
from exphub.core.linter.engine import build_lint_context, evaluate_lint
from exphub.core.parser import inspect_document_classification, parse_markdown_text
from exphub.core.similarity import compare_draft
from exphub.core.store import ExpHubStore, StoredDocument


def _target_issue(
    config: ExpHubConfig, root: Path | None, path: str, operation: str, content: str
) -> tuple[str, str] | None:
    """按仓库扫描边界校验目标，拒绝穿过链接或已有普通文件的路径。"""
    if root is None or not root.is_dir():
        return "repository-unavailable", "请先接入有效的经验库目录。"
    rel = PurePosixPath(path)
    if (
        rel.is_absolute() or ".." in rel.parts or rel.suffix.lower() != ".md" or path.endswith(("/", "/."))
        or any(ch in path for ch in ':*?"<>|') or any(ord(ch) < 32 for ch in path)
    ):
        return "invalid-target-path", "请提供仓库内的 Markdown 相对路径。"
    if operation not in ("create", "update"):
        return "invalid-operation", "操作应为 create 或 update。"
    target = root / rel
    if target.resolve() != target or target.is_symlink():
        return "invalid-target-path", "目标路径经过链接或超出仓库扫描范围。"
    if IgnoreMatcher(config).ignores_file(rel.as_posix()):
        return "ignored-path", "目标命中忽略规则，写入后无法被索引。"
    if any(p.is_file() for p in target.parents if p != root and p.is_relative_to(root)):
        return "invalid-target-path", "目标目录中有同名普通文件。"
    if operation == "create" and target.exists():
        return "target-exists", "目标已存在，请核对路径或改用更新模式。"
    if operation == "update" and not target.is_file():
        return "target-missing", "找不到需要更新的 Markdown 文件。"
    if not content.removeprefix("\ufeff").strip():
        return "empty-draft", "请提供完整 Markdown 草稿。"
    return None


def validate_draft(
    config: ExpHubConfig,
    store: ExpHubStore,
    embedder: Embedder,
    *,
    target_path: str,
    content: str,
    operation: Literal["create", "update"] = "create",
    check_duplicates: bool = True,
    allow_remote_embedding: bool = False,
) -> dict[str, Any]:
    """模拟写入后的分类和链接图，只报告与本篇草稿有关的规则结果。"""
    started = time.perf_counter()
    root = config.resolved_repo_path() if config.repo_path.strip() else None
    raw_path = target_path.strip().replace("\\", "/")
    path = PurePosixPath(raw_path).as_posix()
    result: dict[str, Any] = {"target_path": path, "operation": operation}
    issue = _target_issue(config, root, raw_path, operation, content)
    if issue:
        rule_id, message = issue
        return {
            **result, "passed": False, "error_count": 1, "warning_count": 0, "info_count": 0,
            "findings": [asdict(LintFinding(rule_id, "error", path, message))],
            "skipped_rules": {"lint": "请先修正预检错误。"},
        }

    assert root is not None
    overrides = load_classification_manifest(root)
    draft = parse_markdown_text(
        content, path, config, repo_root=root, classification_overrides=overrides,
        known_existing_rel_paths={path}, check_external_paths=False,
    )
    _, _, source, fm_kind = inspect_document_classification(path, config, draft.content, overrides)
    result.update(
        title=draft.title, predicted_kind=draft.doc_kind, predicted_category=draft.category,
        classification_source=source, frontmatter_kind=fm_kind,
        manifest_kind=overrides[path].kind if path in overrides else None,
    )
    ctx = build_lint_context(config, store, draft=draft)
    if any(link.target_kind == "external_path" for link in draft.links):
        ctx.skipped_rules["broken-external-path"] = "草稿只验证仓库内部链接，外部路径留待正式校验。"
    if check_duplicates and draft.doc_kind == "experience":
        peers = [doc for doc in ctx.documents if isinstance(doc, StoredDocument) and doc.doc_kind == "experience"]
        ctx.draft_comparison = compare_draft(
            draft, peers, config, store, embedder, allow_remote_embedding=allow_remote_embedding
        )
        result["similarity"] = ctx.draft_comparison.as_dict()
    else:
        reason = "本次关闭查重。" if not check_duplicates else "仅对经验正文查重。"
        ctx.skipped_rules.update({"lexical-duplicate": reason, "semantic-duplicate": reason})

    report = evaluate_lint(ctx, started=started)
    return {**result, **report.as_dict()}
