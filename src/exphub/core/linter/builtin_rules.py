"""Built-in atomic lint rules decoupled from any hardcoded rule numbering."""

from __future__ import annotations

from exphub.core.linter.base import LintContext, LintFinding, LintRule, ResolvedRuleSpec
from exphub.core.parser import canonical_root_subparts, inspect_document_classification, is_navigation_file
from exphub.core.search import cosine_similarity
from exphub.core.store import StoredDocument, tokenize_for_fts


class BrokenInternalLinkRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "broken-internal-link"

    @property
    def default_code(self) -> str:
        return "LINK-1"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "error"

    @property
    def description(self) -> str:
        return "Internal Markdown links must resolve to existing files in the repository."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        findings: list[LintFinding] = []
        for doc in ctx.scoped_documents():
            for link in ctx.links_by_doc.get(doc.doc_id, []):
                if link.target_kind == "internal" and not link.is_valid:
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            code=spec.code,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"Broken internal link: `{link.raw_target}`",
                            detail=f"Resolved target `{link.resolved_rel_path}` does not exist.",
                            suggestion="核对相对路径层级与文件名拼写；若目标文档已迁移或删除，请更新或移除该链接。",
                        )
                    )
        return findings


class BrokenExternalPathRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "broken-external-path"

    @property
    def default_code(self) -> str:
        return "LINK-2"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "info"

    @property
    def description(self) -> str:
        return "Local absolute file links pointing outside the repo should exist on the current machine (optional)."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        findings: list[LintFinding] = []
        for doc in ctx.scoped_documents():
            for link in ctx.links_by_doc.get(doc.doc_id, []):
                if link.target_kind == "external_path" and not link.is_valid:
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            code=spec.code,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"Missing external local path: `{link.raw_target}`",
                            detail="Target file outside the repository was not found (or inaccessible) on this machine.",
                            suggestion="若文件已移动请更新路径；若属跨设备参考路径，可改为仓库内相对路径或在下方关闭此可选检测项。",
                        )
                    )
        return findings


class OrphanExperienceRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "orphan-experience"

    @property
    def default_code(self) -> str:
        return "IDX-1"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def description(self) -> str:
        return "Each experience entry should be linked from at least one index (README/index) page."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        index_docs = [
            doc
            for doc in ctx.documents
            if doc.doc_kind == "meta" and is_navigation_file(doc.rel_path)
        ]
        if not index_docs:
            ctx.skipped_rules[self.rule_id] = "No index/README documents present in repository."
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
                        code=spec.code,
                        severity=spec.severity,
                        doc_id=doc.doc_id,
                        message="Experience entry is not referenced by any README/index page.",
                        detail="Add a link in the root README.md or category README.md to keep navigation in sync.",
                        suggestion=f"在 `{target_readme}` 或根 `README.md` 补充导航链接：`- [{doc.title}]({file_name})`。",
                    )
                )
        return findings


class MissingSummaryRule(LintRule):
    @property
    def rule_id(self) -> str:
        return "missing-summary"

    @property
    def default_code(self) -> str:
        return "META-1"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def description(self) -> str:
        return "Experience entries should include a concise opening summary (or frontmatter summary)."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        zh = ctx.config.schema_profile == "zh-natural"
        suggestion = (
            "在一级标题（`# 标题`）下方补充 1~2 句核心结论摘要。"
            if zh
            else "在 YAML Frontmatter 补充 `summary` 字段，或在标题下方添加简短摘要段。"
        )
        return [
            LintFinding(
                rule_id=self.rule_id,
                code=spec.code,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="Missing concise opening summary.",
                detail="Provide a short summary paragraph immediately under `# Title` or set `summary` in frontmatter.",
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
    def default_code(self) -> str:
        return "META-2"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def description(self) -> str:
        return "Experience entries should state applicability conditions or scope boundaries."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        zh = ctx.config.schema_profile == "zh-natural"
        suggestion = (
            "补充「`## 适用条件`」小节，说明适用环境、前提或边界。"
            if zh
            else "补充「`## Applicability`」小节，或在 Frontmatter 中填写 `conditions` 字段。"
        )
        return [
            LintFinding(
                rule_id=self.rule_id,
                code=spec.code,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="Missing applicability conditions / scope section.",
                detail="Add a `## 适用条件` / `## Applicability` section or `conditions` frontmatter field.",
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
    def default_code(self) -> str:
        return "META-3"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def description(self) -> str:
        return "Experience entries should provide a locatable source or update timestamp."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        zh = ctx.config.schema_profile == "zh-natural"
        suggestion = (
            "在文末补充来源行，例如：`更新：YYYY-MM-DD；来源：对应项目或会话记录`。"
            if zh
            else "在文末补充 `Source: ...` 或在 Frontmatter 中填写 `source` / `updated` 字段。"
        )
        return [
            LintFinding(
                rule_id=self.rule_id,
                code=spec.code,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="Missing source / update attribution.",
                detail="Add a footer line like `更新：YYYY-MM-DD；来源：...` / `Source: ...` or `source` frontmatter.",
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
    def default_code(self) -> str:
        return "META-4"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "info"

    @property
    def description(self) -> str:
        return "Experience entries should clarify whether conclusions are verified or pending verification."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        zh = ctx.config.schema_profile == "zh-natural"
        suggestion = (
            "在文中明确注明「已验证」或「待验证」范围，避免后续误用未证实结论。"
            if zh
            else "在 Frontmatter 中设置 `status: verified` 或 `status: pending`。"
        )
        return [
            LintFinding(
                rule_id=self.rule_id,
                code=spec.code,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="Verification status is unspecified.",
                detail="Clarify verified scope vs pending assumptions, or set `status: verified|pending` in frontmatter.",
                suggestion=suggestion,
            )
            for doc in ctx.scoped_documents(("experience",))
            if doc.verification_status == "unspecified"
        ]


def _doc_lexical_tokens(doc: StoredDocument) -> set[str]:
    text = f"{doc.title} {doc.summary}"
    return {tok for tok in tokenize_for_fts(text).split() if len(tok) >= 2}


class LexicalDuplicateRule(LintRule):
    """Zero-dependency near-duplicate detector using CJK+EN token Jaccard similarity."""

    @property
    def rule_id(self) -> str:
        return "lexical-duplicate"

    @property
    def default_code(self) -> str:
        return "DUP-1"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def default_threshold(self) -> float:
        return 0.65

    @property
    def description(self) -> str:
        return "Detect experience entries with highly overlapping titles and summaries (works without embeddings)."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        threshold = spec.threshold if spec.threshold is not None else self.default_threshold
        experiences = [doc for doc in ctx.documents if doc.doc_kind == "experience"]
        token_map = {doc.doc_id: _doc_lexical_tokens(doc) for doc in experiences}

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
                union = tok_a | tok_b
                sim = len(tok_a & tok_b) / len(union) if union else 0.0
                if sim >= threshold:
                    primary = (
                        doc_b
                        if ctx.target_doc_ids and doc_b.doc_id in ctx.target_doc_ids and doc_a.doc_id not in ctx.target_doc_ids
                        else doc_a
                    )
                    peer = doc_a if primary is doc_b else doc_b
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            code=spec.code,
                            severity=spec.severity,
                            doc_id=primary.doc_id,
                            message=f"Potential duplicate with `{peer.doc_id}` (lexical similarity={sim:.2f}).",
                            detail="Consider merging overlapping entries into a single canonical document.",
                            suggestion=f"对比 `{primary.doc_id}` 与 `{peer.doc_id}`：若主题重叠请合并为单篇，或在旧条目注明适用差异/被替代关系。",
                        )
                    )
        return findings


class SemanticDuplicateRule(LintRule):
    """Embedding-based duplicate detector; activates automatically when cached vectors exist."""

    @property
    def rule_id(self) -> str:
        return "semantic-duplicate"

    @property
    def default_code(self) -> str:
        return "DUP-2"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def default_threshold(self) -> float:
        return 0.85

    @property
    def description(self) -> str:
        return "Detect semantically duplicate experience entries using cached embedding vectors."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        mode = ctx.config.embedder.mode
        if mode == "none":
            ctx.skipped_rules[self.rule_id] = "Embedder mode is 'none'; semantic duplicate check skipped."
            return []

        model_name = (
            ctx.config.embedder.local.model_name
            if mode == "local"
            else ctx.config.embedder.api.model
        )
        records = ctx.store.list_embeddings(mode, model_name, doc_kinds=("experience",))
        if len(records) < 2:
            ctx.skipped_rules[self.rule_id] = (
                f"Fewer than 2 cached embeddings for {mode}:{model_name}; run `exphub reindex`."
            )
            return []

        threshold = spec.threshold if spec.threshold is not None else self.default_threshold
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
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            code=spec.code,
                            severity=spec.severity,
                            doc_id=primary_id,
                            message=f"Potential semantic duplicate with `{peer_id}` (cosine={sim:.2f}).",
                            detail="Consider consolidating overlapping knowledge into a single entry.",
                            suggestion=f"对比高语义相似条目 `{primary_id}` 与 `{peer_id}`：合并重复结论，或在旧条目注明适用边界/替代关系。",
                        )
                    )
        return findings


class UnclassifiedDocumentsRule(LintRule):
    """Advisory check highlighting documents awaiting explicit classification."""

    @property
    def rule_id(self) -> str:
        return "unclassified-documents"

    @property
    def default_code(self) -> str:
        return "CLS-1"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "info"

    @property
    def description(self) -> str:
        return "Flag documents that did not match any convention or classification override."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        return [
            LintFinding(
                rule_id=self.rule_id,
                code=spec.code,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="Document is currently unclassified (`doc_kind=unclassified`).",
                detail="Unclassified files remain searchable with lower weight and skip experience-only lint rules.",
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
    def default_code(self) -> str:
        return "CLS-2"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "info"

    @property
    def description(self) -> str:
        return "Detect stale paths in .exphub/classification.toml pointing to deleted or renamed files."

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
        stale = find_stale_classifications(overrides, (doc.rel_path for doc in ctx.documents))
        findings: list[LintFinding] = []
        for entry in stale:
            if ctx.target_doc_ids is not None and entry.doc_id not in ctx.target_doc_ids:
                continue
            findings.append(
                LintFinding(
                    rule_id=self.rule_id,
                    code=spec.code,
                    severity=spec.severity,
                    doc_id=entry.doc_id,
                    message=f"Stale classification entry in `.exphub/classification.toml` (kind={entry.kind}).",
                    detail="Target Markdown file no longer exists in the repository (renamed or deleted).",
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
    def default_code(self) -> str:
        return "ROOT-1"

    @property
    def default_severity(self) -> str:  # type: ignore[override]
        return "warning"

    @property
    def description(self) -> str:
        return "Enforce max 1 subfolder level and exclusive kind containment for configured canonical root directories."

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        exp_root = ctx.config.clean_experience_root()
        tpl_root = ctx.config.clean_template_root()
        if not exp_root and not tpl_root:
            ctx.skipped_rules[self.rule_id] = "No canonical experience_root or template_root configured."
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
                            code=spec.code,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"Nested {len(exp_sub) - 1} levels under canonical experience_root `{exp_root}/` (max 1 subfolder allowed).",
                            detail=f"Current path `{doc.rel_path}` exceeds the 1-level category folder rule.",
                            suggestion=f"唯一经验目录 `{exp_root}/` 下仅允许最多嵌套 1 层分类文件夹，请将文件扁平化至 `{exp_root}/{exp_sub[0]}/{exp_sub[-1]}` 或 `{exp_root}/{exp_sub[-1]}`。",
                        )
                    )
                if fm_kind is not None and fm_kind != "experience":
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            code=spec.code,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"Frontmatter `kind: {fm_kind}` conflicts with canonical experience_root `{exp_root}/`.",
                            detail="Canonical experience_root may only hold experience entries (aside from README/index navigation pages).",
                            suggestion=f"请将该文档移出 `{exp_root}/`，或移除其顶部冲突的 `kind: {fm_kind}` 声明。",
                        )
                    )
            elif tpl_sub is not None and not is_nav:
                if len(tpl_sub) > 2:
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            code=spec.code,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"Nested {len(tpl_sub) - 1} levels under canonical template_root `{tpl_root}/` (max 1 subfolder allowed).",
                            detail=f"Current path `{doc.rel_path}` exceeds the 1-level category folder rule.",
                            suggestion=f"唯一模板目录 `{tpl_root}/` 下仅允许最多嵌套 1 层分类文件夹，请将文件扁平化至 `{tpl_root}/{tpl_sub[0]}/{tpl_sub[-1]}` 或 `{tpl_root}/{tpl_sub[-1]}`。",
                        )
                    )
                if fm_kind is not None and fm_kind != "template":
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            code=spec.code,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"Frontmatter `kind: {fm_kind}` conflicts with canonical template_root `{tpl_root}/`.",
                            detail="Canonical template_root may only hold reusable templates (aside from README/index navigation pages).",
                            suggestion=f"请将该文档移出 `{tpl_root}/`，或移除其顶部冲突的 `kind: {fm_kind}` 声明。",
                        )
                    )
            else:
                if exp_root and doc.doc_kind == "experience":
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            code=spec.code,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"Experience document lies outside configured canonical experience_root `{exp_root}/`.",
                            detail="When experience_root is configured, all experience entries must be placed inside it.",
                            suggestion=f"请将该文件移入 `{exp_root}/`（或其下 1 层分类目录），或在设置中取消唯一经验目录限制。",
                        )
                    )
                if tpl_root and doc.doc_kind == "template":
                    findings.append(
                        LintFinding(
                            rule_id=self.rule_id,
                            code=spec.code,
                            severity=spec.severity,
                            doc_id=doc.doc_id,
                            message=f"Template document lies outside configured canonical template_root `{tpl_root}/`.",
                            detail="When template_root is configured, all reusable templates must be placed inside it.",
                            suggestion=f"请将该文件移入 `{tpl_root}/`（或其下 1 层分类目录），或在设置中取消唯一模板目录限制。",
                        )
                    )
        return findings


def builtin_rules() -> list[LintRule]:
    """Return all built-in atomic lint rules."""
    return [
        BrokenInternalLinkRule(),
        BrokenExternalPathRule(),
        OrphanExperienceRule(),
        MissingSummaryRule(),
        MissingConditionsRule(),
        MissingSourceRule(),
        MissingVerificationStatusRule(),
        LexicalDuplicateRule(),
        SemanticDuplicateRule(),
        CanonicalRootStructureRule(),
        UnclassifiedDocumentsRule(),
        StaleClassificationEntriesRule(),
    ]
