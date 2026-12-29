"""Built-in atomic lint rules decoupled from any hardcoded rule numbering."""

from __future__ import annotations

from exphub.core.linter.base import LintContext, LintFinding, LintRule, ResolvedRuleSpec
from exphub.core.parser import canonical_root_subparts, inspect_document_classification, is_navigation_file
from exphub.core.search import cosine_similarity
from exphub.core.similarity import LEXICAL_THRESHOLD, SEMANTIC_THRESHOLD, document_tokens, jaccard


class BrokenInternalLinkRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "broken-internal-link"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "error"

    @property
    def description(self) -> str:
        return "检查文档中的仓库内相对链接是否指向真实存在的文件。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        findings: list[LintFinding] = []
        for doc in ctx.scoped_documents():
            for link in ctx.links_by_doc.get(doc.doc_id, []):
                if link.target_kind == "internal" and not link.is_valid:
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"仓库内链接失效：`{link.raw_target}`",
                            detail=f"解析后的目标文件 `{link.resolved_rel_path}` 不存在。",
                            suggestion="核对相对路径层级与文件名拼写；若目标文档已迁移或删除，请更新或移除该链接。",
                        )
                    )
        return findings


class BrokenExternalPathRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "broken-external-path"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "info"

    @property
    def description(self) -> str:
        return "检查文档中指向仓库外的本机绝对路径文件是否存在。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        findings: list[LintFinding] = []
        for doc in ctx.scoped_documents():
            for link in ctx.links_by_doc.get(doc.doc_id, []):
                if link.target_kind == "external_path" and not link.is_valid:
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"外部本机路径不存在：`{link.raw_target}`",
                            detail="目标文件位于仓库外，在当前机器上未找到或无法访问。",
                            suggestion="若文件已移动请更新路径；若属跨设备参考路径，可改为仓库内相对路径或在下方关闭此检测项。",
                        )
                    )
        return findings


class OrphanExperienceRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "orphan-experience"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def description(self) -> str:
        return "检查每篇经验文档是否已被至少一个 README / index 索引页引用。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        index_docs = [
            doc
            for doc in ctx.documents
            if doc.doc_kind == "meta" and is_navigation_file(doc.rel_path)
        ]
        if not index_docs:
            ctx.skipped_rules[self.rule_id] = "仓库中不存在 README / index 索引文档，已跳过。"
            return []

        linked_targets: set[str] = set()
        for idx_doc in index_docs:
            for link in ctx.links_by_doc.get(idx_doc.doc_id, []):
                if link.target_kind == "internal" and link.is_valid and link.resolved_rel_path:
                    linked_targets.add(link.resolved_rel_path)

        findings: list[LintFinding] = []
        for doc in ctx.scoped_documents(("experience",)):
            if doc.rel_path not in linked_targets:
                parent_dir = doc.rel_path.rsplit("/", 1)[0] if "/" in doc.rel_path else ""
                file_name = doc.rel_path.rsplit("/", 1)[-1]
                target_readme = f"{parent_dir}/README.md" if parent_dir else "README.md"
                findings.append(
                    LintFinding(
                        rule_id=self.rule_id,
                        severity=spec.severity,
                        doc_id=doc.doc_id,
                        message="该经验文档未被任何 README / index 索引页引用。",
                        detail="建议在根目录或对应分类目录的 README.md 中补充导航链接。",
                        suggestion=f"在 `{target_readme}` 或根 `README.md` 补充导航链接：`- [{doc.title}]({file_name})`。",
                    )
                )
        return findings


class MissingSummaryRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "missing-summary"

    @property
    def rule_kind(self) -> str:
        return "required_field"

    @property
    def default_pattern(self) -> str:
        return "summary"

    @property
    def default_applies_to(self) -> tuple[str, ...]:
        return ("experience",)

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def description(self) -> str:
        return "检查经验文档是否包含首段核心摘要。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        suggestion = "在一级标题（`# 标题`）下方补充 1~2 句核心结论摘要（或在 Frontmatter 中填写 `summary` 字段）。"
        return [
            LintFinding(
                rule_id=self.rule_id,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="缺少首段核心摘要。",
                detail="未在一级标题下方找到摘要段落，也未在 Frontmatter 中声明 `summary`。",
                suggestion=suggestion,
            )
            for doc in ctx.scoped_documents(("experience",))
            if not doc.summary.strip()
        ]


class MissingConditionsRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "missing-conditions"

    @property
    def rule_kind(self) -> str:
        return "required_field"

    @property
    def default_pattern(self) -> str:
        return "conditions"

    @property
    def default_applies_to(self) -> tuple[str, ...]:
        return ("experience",)

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def description(self) -> str:
        return "检查经验文档是否写明适用条件、前提或生效边界。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        suggestion = (
            "补充「`## 适用条件`」/「`## Applicability`」小节（或在 Frontmatter 中填写 `conditions` 字段），"
            "说明适用环境、前提或边界。"
        )
        return [
            LintFinding(
                rule_id=self.rule_id,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="缺少适用条件或边界说明。",
                detail="未找到 `## 适用条件` / `## Applicability` 小节或 Frontmatter `conditions` 字段。",
                suggestion=suggestion,
            )
            for doc in ctx.scoped_documents(("experience",))
            if not doc.conditions.strip()
        ]


class MissingSourceRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "missing-source"

    @property
    def rule_kind(self) -> str:
        return "required_field"

    @property
    def default_pattern(self) -> str:
        return "source_line"

    @property
    def default_applies_to(self) -> tuple[str, ...]:
        return ("experience",)

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def description(self) -> str:
        return "检查经验文档是否包含可定位的来源或更新时间标注。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        suggestion = (
            "在文末补充来源行（如 `更新：YYYY-MM-DD；来源：...` 或 `Source: ...`），"
            "或在 Frontmatter 中填写 `source` / `updated` 字段。"
        )
        return [
            LintFinding(
                rule_id=self.rule_id,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="缺少来源或更新时间标注。",
                detail="建议在文末补充 `更新：YYYY-MM-DD；来源：...` / `Source: ...` 或 Frontmatter `source` 字段。",
                suggestion=suggestion,
            )
            for doc in ctx.scoped_documents(("experience",))
            if not doc.source_line.strip()
        ]


class MissingVerificationStatusRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "missing-verification-status"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "info"

    @property
    def description(self) -> str:
        return "检查经验文档是否明确区分「已验证」与「待验证」结论。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        suggestion = (
            "在文中明确注明「已验证」/「待验证」范围（或在 Frontmatter 中设置 `status: verified|pending`），"
            "避免后续误用未证实结论。"
        )
        return [
            LintFinding(
                rule_id=self.rule_id,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="未明确标注验证状态（已验证 / 待验证）。",
                detail="建议说明哪些结论已实际验证、哪些仍为待验证假设，或在 Frontmatter 中设置 `status`。",
                suggestion=suggestion,
            )
            for doc in ctx.scoped_documents(("experience",))
            if doc.verification_status == "unspecified"
        ]


def _duplicate_finding(spec: ResolvedRuleSpec, doc_id: str, peer_id: str, score: float) -> LintFinding:
    metric = "词法相似度" if spec.rule_id == "lexical-duplicate" else "余弦相似度"
    return LintFinding(
        rule_id=spec.rule_id,
        severity=spec.severity,
        doc_id=doc_id,
        message=f"与 `{peer_id}` 高度相似（{metric}={score:.2f}）。",
        detail="建议核对两篇文档是否表达相同结论。",
        suggestion=f"对比 `{doc_id}` 与 `{peer_id}`，合并重复结论，或注明适用差异和替代关系。",
    )


def _draft_duplicates(ctx: LintContext, spec: ResolvedRuleSpec, threshold: float) -> list[LintFinding]:
    comparison = ctx.draft_comparison
    assert comparison is not None and ctx.target_doc_ids
    doc_id = next(iter(ctx.target_doc_ids))
    semantic = spec.rule_id == "semantic-duplicate"
    if semantic and "semantic" in comparison.skipped_checks:
        ctx.skipped_rules[spec.rule_id] = comparison.skipped_checks["semantic"]
    findings = []
    for match in comparison.matches:
        score = match.semantic_similarity if semantic else match.lexical_similarity
        if score is not None and score >= threshold:
            findings.append(_duplicate_finding(spec, doc_id, match.doc_id, score))
    return findings


class LexicalDuplicateRule(LintRule):
    """Zero-dependency near-duplicate detector using CJK+EN token Jaccard similarity."""

    @property
    def rule_id(self) -> str:
        return "lexical-duplicate"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def default_threshold(self) -> float:
        return LEXICAL_THRESHOLD

    @property
    def description(self) -> str:
        return "通过标题与摘要的文本重叠度检测疑似重复经验。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        threshold = spec.threshold if spec.threshold is not None else self.default_threshold
        if ctx.draft_comparison is not None:
            return _draft_duplicates(ctx, spec, threshold)
        experiences = [doc for doc in ctx.documents if doc.doc_kind == "experience"]
        token_map = {doc.doc_id: document_tokens(doc) for doc in experiences}

        findings: list[LintFinding] = []
        for i in range(len(experiences)):
            doc_a = experiences[i]
            tok_a = token_map[doc_a.doc_id]
            if not tok_a:
                continue
            for j in range(i + 1, len(experiences)):
                doc_b = experiences[j]
                if ctx.target_doc_ids is not None and (
                    doc_a.doc_id not in ctx.target_doc_ids and doc_b.doc_id not in ctx.target_doc_ids
                ):
                    continue
                tok_b = token_map[doc_b.doc_id]
                if not tok_b:
                    continue
                sim = jaccard(tok_a, tok_b)
                if sim >= threshold:
                    primary = (
                        doc_b
                        if ctx.target_doc_ids and doc_b.doc_id in ctx.target_doc_ids and doc_a.doc_id not in ctx.target_doc_ids
                        else doc_a
                    )
                    peer = doc_a if primary is doc_b else doc_b
                    findings.append(_duplicate_finding(spec, primary.doc_id, peer.doc_id, sim))
        return findings


class SemanticDuplicateRule(LintRule):
    """Embedding-based duplicate detector; activates automatically when cached vectors exist."""

    @property
    def rule_id(self) -> str:
        return "semantic-duplicate"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def default_threshold(self) -> float:
        return SEMANTIC_THRESHOLD

    @property
    def description(self) -> str:
        return "通过本地缓存向量的余弦相似度检测语义重复经验。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        threshold = spec.threshold if spec.threshold is not None else self.default_threshold
        if ctx.draft_comparison is not None:
            return _draft_duplicates(ctx, spec, threshold)
        mode = ctx.config.embedder.mode
        if mode == "none":
            ctx.skipped_rules[self.rule_id] = "当前检索模式为纯词法 (none)，已跳过语义查重。"
            return []

        model_name = (
            ctx.config.embedder.local.model_name
            if mode == "local"
            else ctx.config.embedder.api.model
        )
        visible_ids = {doc.doc_id for doc in ctx.documents}
        records = [
            record for record in ctx.store.list_embeddings(mode, model_name, doc_kinds=("experience",))
            if record.doc_id in visible_ids
        ]
        if len(records) < 2:
            ctx.skipped_rules[self.rule_id] = (
                f"当前模型 {mode}:{model_name} 缓存向量不足 2 条，请先执行全量索引补建向量。"
            )
            return []

        findings: list[LintFinding] = []
        for i in range(len(records)):
            rec_a = records[i]
            for j in range(i + 1, len(records)):
                rec_b = records[j]
                if ctx.target_doc_ids is not None and (
                    rec_a.doc_id not in ctx.target_doc_ids and rec_b.doc_id not in ctx.target_doc_ids
                ):
                    continue
                sim = cosine_similarity(rec_a.vector, rec_b.vector)
                if sim >= threshold:
                    primary_id = (
                        rec_b.doc_id
                        if ctx.target_doc_ids and rec_b.doc_id in ctx.target_doc_ids and rec_a.doc_id not in ctx.target_doc_ids
                        else rec_a.doc_id
                    )
                    peer_id = rec_a.doc_id if primary_id == rec_b.doc_id else rec_b.doc_id
                    findings.append(_duplicate_finding(spec, primary_id, peer_id, sim))
        return findings


class UnclassifiedDocumentsRule(LintRule):
    """Advisory check highlighting documents awaiting explicit classification."""

    @property
    def rule_id(self) -> str:
        return "unclassified-documents"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "info"

    @property
    def description(self) -> str:
        return "检查尚未匹配目录规则或分类清单的待分类文档。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        return [
            LintFinding(
                rule_id=self.rule_id,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="该文档当前处于待分类状态（unclassified）。",
                detail="待分类文档仍可检索，但权重较低且不参与仅针对经验正文的质检项。",
                suggestion="可在桌面端「文档分类」页手动归类，或让 Agent 调用 `list_documents(doc_kind='unclassified')` 与 `classify_documents` 批量打标。",
            )
            for doc in ctx.scoped_documents(("unclassified",))
        ]


class StaleClassificationEntriesRule(LintRule):
    """Advisory check detecting manifest entries whose target Markdown files no longer exist."""

    @property
    def rule_id(self) -> str:
        return "stale-classification-entries"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "info"

    @property
    def description(self) -> str:
        return "检查 .exphub/classification.toml 中指向已删除或重命名文件的失效记录。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        if not ctx.config.repo_path.strip():
            return []
        from exphub.core.classification import find_stale_classifications, load_classification_manifest

        repo_root = ctx.config.resolved_repo_path()
        if not repo_root.exists():
            return []
        overrides = load_classification_manifest(repo_root)
        if not overrides:
            return []
        stale = find_stale_classifications(overrides, (doc.rel_path for doc in ctx.documents), repo_root=repo_root)
        findings: list[LintFinding] = []
        for entry in stale:
            if ctx.target_doc_ids is not None and entry.doc_id not in ctx.target_doc_ids:
                continue
            findings.append(
                LintFinding(
                    rule_id=self.rule_id,
                    severity=spec.severity,
                    doc_id=entry.doc_id,
                    message=f"分类清单 `.exphub/classification.toml` 中存在失效路径（kind={entry.kind}）。",
                    detail="目标 Markdown 文件在仓库中已不存在（可能已被删除或重命名）。",
                    suggestion="可在桌面端「文档分类」页一键清理失效条目，或调用 `classify_documents(remove_doc_ids=[...])` 移除。",
                )
            )
        return findings


class CanonicalRootStructureRule(LintRule):
    """Validate single-level nesting and kind consistency when canonical roots are configured."""

    @property
    def rule_id(self) -> str:
        return "canonical-root-structure"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def description(self) -> str:
        return "检查唯一经验/模板目录是否满足最多 1 层子目录且文档类型不冲突。"

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        exp_root = ctx.config.clean_experience_root()
        tpl_root = ctx.config.clean_template_root()
        if not exp_root and not tpl_root:
            ctx.skipped_rules[self.rule_id] = "未配置唯一经验目录或唯一模板目录，已跳过。"
            return []

        findings: list[LintFinding] = []
        for doc in ctx.scoped_documents():
            is_nav = is_navigation_file(doc.rel_path)
            exp_sub = canonical_root_subparts(doc.rel_path, exp_root)
            tpl_sub = canonical_root_subparts(doc.rel_path, tpl_root)
            _, _, _, fm_kind = inspect_document_classification(doc.rel_path, ctx.config, doc.content, {})

            if exp_sub is not None and not is_nav:
                if len(exp_sub) > 2:
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"唯一经验目录 `{exp_root}/` 下嵌套了 {len(exp_sub) - 1} 层子目录（最多允许 1 层）。",
                            detail=f"当前路径 `{doc.rel_path}` 超出单层分类目录约束。",
                            suggestion=f"唯一经验目录 `{exp_root}/` 下仅允许最多嵌套 1 层分类文件夹，请将文件扁平化至 `{exp_root}/{exp_sub[0]}/{exp_sub[-1]}` 或 `{exp_root}/{exp_sub[-1]}`。",
                        )
                    )
                if fm_kind is not None and fm_kind != "experience":
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"Frontmatter 中的 `kind: {fm_kind}` 与唯一经验目录 `{exp_root}/` 冲突。",
                            detail="唯一经验目录内（除 README/index 索引页外）只能存放经验文档。",
                            suggestion=f"请将该文档移出 `{exp_root}/`，或移除其顶部冲突的 `kind: {fm_kind}` 声明。",
                        )
                    )
            elif tpl_sub is not None and not is_nav:
                if len(tpl_sub) > 2:
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"唯一模板目录 `{tpl_root}/` 下嵌套了 {len(tpl_sub) - 1} 层子目录（最多允许 1 层）。",
                            detail=f"当前路径 `{doc.rel_path}` 超出单层分类目录约束。",
                            suggestion=f"唯一模板目录 `{tpl_root}/` 下仅允许最多嵌套 1 层分类文件夹，请将文件扁平化至 `{tpl_root}/{tpl_sub[0]}/{tpl_sub[-1]}` 或 `{tpl_root}/{tpl_sub[-1]}`。",
                        )
                    )
                if fm_kind is not None and fm_kind != "template":
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"Frontmatter 中的 `kind: {fm_kind}` 与唯一模板目录 `{tpl_root}/` 冲突。",
                            detail="唯一模板目录内（除 README/index 索引页外）只能存放复用模板。",
                            suggestion=f"请将该文档移出 `{tpl_root}/`，或移除其顶部冲突的 `kind: {fm_kind}` 声明。",
                        )
                    )
            else:
                if exp_root and doc.doc_kind == "experience":
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"经验文档位于唯一经验目录 `{exp_root}/` 之外。",
                            detail="配置唯一经验目录后，所有经验文档应统一存放在该目录下。",
                            suggestion=f"请将该文件移入 `{exp_root}/`（或其下 1 层分类目录），或在设置中取消唯一经验目录限制。",
                        )
                    )
                if tpl_root and doc.doc_kind == "template":
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"复用模板位于唯一模板目录 `{tpl_root}/` 之外。",
                            detail="配置唯一模板目录后，所有复用模板应统一存放在该目录下。",
                            suggestion=f"请将该文件移入 `{tpl_root}/`（或其下 1 层分类目录），或在设置中取消唯一模板目录限制。",
                        )
                    )
        return findings


def default_builtin_rules() -> list[LintRule]:
    """Return the 8 curated core built-in lint rules shown to fresh repositories (default OFF)."""
    return [
        BrokenInternalLinkRule(),
        CanonicalRootStructureRule(),
        StaleClassificationEntriesRule(),
        MissingSummaryRule(),
        MissingConditionsRule(),
        MissingSourceRule(),
        LexicalDuplicateRule(),
        SemanticDuplicateRule(),
    ]


def compat_builtin_rules() -> list[LintRule]:
    """Return legacy/optional built-in rules kept only for backward compatibility when explicitly configured."""
    return [
        BrokenExternalPathRule(),
        OrphanExperienceRule(),
        MissingVerificationStatusRule(),
        UnclassifiedDocumentsRule(),
    ]


def all_builtin_rules() -> list[LintRule]:
    """Return all built-in + compatibility rules for registry execution."""
    return [*default_builtin_rules(), *compat_builtin_rules()]


def builtin_rules() -> list[LintRule]:
    """Return the curated built-in rules (alias for default_builtin_rules)."""
    return default_builtin_rules()
