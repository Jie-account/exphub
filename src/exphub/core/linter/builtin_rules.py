"""Built-in atomic lint rules decoupled from any hardcoded rule numbering."""

from __future__ import annotations

from exphub.core.linter.base import LintContext, LintFinding, LintRule, ResolvedRuleSpec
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
        index_docs = [doc for doc in ctx.documents if doc.doc_kind == "index"]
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
                findings.append(
                    LintFinding(
                        rule_id=self.rule_id,
                        code=spec.code,
                        severity=spec.severity,
                        doc_id=doc.doc_id,
                        message="Experience entry is not referenced by any README/index page.",
                        detail="Add a link in the root README.md or category README.md to keep navigation in sync.",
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
        return [
            LintFinding(
                rule_id=self.rule_id,
                code=spec.code,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="Missing concise opening summary.",
                detail="Provide a short summary paragraph immediately under `# Title` or set `summary` in frontmatter.",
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
        return [
            LintFinding(
                rule_id=self.rule_id,
                code=spec.code,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="Missing applicability conditions / scope section.",
                detail="Add a `## 适用条件` / `## Applicability` section or `conditions` frontmatter field.",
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
        return [
            LintFinding(
                rule_id=self.rule_id,
                code=spec.code,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="Missing source / update attribution.",
                detail="Add a footer line like `更新：YYYY-MM-DD；来源：...` / `Source: ...` or `source` frontmatter.",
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
        return [
            LintFinding(
                rule_id=self.rule_id,
                code=spec.code,
                severity=spec.severity,
                doc_id=doc.doc_id,
                message="Verification status is unspecified.",
                detail="Clarify verified scope vs pending assumptions, or set `status: verified|pending` in frontmatter.",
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
    ]
