"""Dynamic Linter engine combining presets, overrides, and declarative custom rules."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from typing import Any

from exphub.core.config import CustomLintRuleConfig, ExpHubConfig, LintPreset, LintSeverity
from exphub.core.ignore import IgnoreMatcher
from exphub.core.linter.base import (
    LintContext,
    LintFinding,
    LintRule,
    ResolvedRuleSpec,
    RuleRegistry,
)
from exphub.core.linter.builtin_rules import all_builtin_rules, default_builtin_rules
from exphub.core.linter.declarative import DeclarativeLintRule
from exphub.core.parser import ParsedDocument
from exphub.core.store import ExpHubStore, StoredDocument, StoredLink

_DEFAULT_BUILTIN_IDS: frozenset[str] = frozenset(r.rule_id for r in default_builtin_rules())
DECLARATIVE_RULE_KINDS: frozenset[str] = frozenset(
    {"forbidden_regex", "required_regex", "required_section", "required_field"}
)


@dataclass(frozen=True)
class _PresetEntry:
    severity: LintSeverity
    threshold: float | None = None


_PRESETS: dict[LintPreset, dict[str, _PresetEntry]] = {
    "generic": {
        "broken-internal-link": _PresetEntry(severity="error"),
        "missing-summary": _PresetEntry(severity="warning"),
        "lexical-duplicate": _PresetEntry(severity="warning"),
        "semantic-duplicate": _PresetEntry(severity="warning"),
        "canonical-root-structure": _PresetEntry(severity="warning"),
        "unclassified-documents": _PresetEntry(severity="info"),
        "stale-classification-entries": _PresetEntry(severity="info"),
    },
    "zh-k-rules": {
        "missing-conditions": _PresetEntry(severity="warning"),
        "missing-source": _PresetEntry(severity="warning"),
        "missing-verification-status": _PresetEntry(severity="info"),
        "missing-summary": _PresetEntry(severity="warning"),
        "lexical-duplicate": _PresetEntry(severity="warning"),
        "semantic-duplicate": _PresetEntry(severity="warning"),
        "broken-internal-link": _PresetEntry(severity="error"),
        "broken-external-path": _PresetEntry(severity="info"),
        "orphan-experience": _PresetEntry(severity="warning"),
        "canonical-root-structure": _PresetEntry(severity="warning"),
        "unclassified-documents": _PresetEntry(severity="info"),
        "stale-classification-entries": _PresetEntry(severity="info"),
    },
    "none": {},
}


@dataclass(frozen=True)
class LintReport:
    preset: str
    total_documents_checked: int
    total_rule_count: int
    active_rule_count: int
    active_rules: list[ResolvedRuleSpec]
    skipped_rules: dict[str, str]
    findings: list[LintFinding]
    error_count: int
    warning_count: int
    info_count: int
    passed: bool
    latency_ms: float

    def as_dict(self) -> dict[str, Any]:
        """MCP 正式检查与预检共用的摘要，省略整份规则定义。"""
        return {
            "passed": self.passed,
            "preset": self.preset,
            "active_rule_count": self.active_rule_count,
            "total_rule_count": self.total_rule_count,
            "total_documents_checked": self.total_documents_checked,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "info_count": self.info_count,
            "latency_ms": self.latency_ms,
            "skipped_rules": self.skipped_rules,
            "findings": [asdict(f) for f in self.findings],
        }


def create_default_rule_registry() -> RuleRegistry:
    registry = RuleRegistry()
    for rule in all_builtin_rules():
        registry.register(rule)
    return registry


def list_removed_builtin_rules(
    config: ExpHubConfig,
    registry: RuleRegistry | None = None,
) -> list[dict[str, str]]:
    """Return metadata for built-in default rules deleted/hidden by the user in this repository."""
    reg = registry or create_default_rule_registry()
    removed_set = set(config.lint.removed_rules)
    items: list[dict[str, str]] = []
    for rule in reg.list_rules():
        if rule.rule_id in removed_set and rule.rule_id in _DEFAULT_BUILTIN_IDS:
            items.append(
                {
                    "rule_id": rule.rule_id,
                    "severity": rule.default_severity,
                    "description": rule.description,
                }
            )
    return items


def list_engine_rule_kinds(
    config: ExpHubConfig,
    registry: RuleRegistry | None = None,
) -> list[dict[str, object]]:
    """Return algorithm/cross-document check kinds available in the unified rule editor."""
    reg = registry or create_default_rule_registry()
    current_specs, _ = resolve_rule_plan(config, reg)
    present_ids = {s.rule_id for s in current_specs}
    items: list[dict[str, object]] = []
    for rule in default_builtin_rules():
        if rule.rule_kind in DECLARATIVE_RULE_KINDS:
            continue
        items.append(
            {
                "kind": rule.rule_kind,
                "rule_id": rule.rule_id,
                "default_severity": rule.default_severity,
                "default_threshold": rule.default_threshold,
                "has_threshold": rule.default_threshold is not None,
                "description": rule.description,
                "already_present": rule.rule_id in present_ids,
            }
        )
    return items


def resolve_rule_plan(
    config: ExpHubConfig,
    registry: RuleRegistry | None = None,
) -> tuple[list[ResolvedRuleSpec], dict[str, LintRule]]:
    """Resolve the complete rule plan (enabled + disabled) into a single unified kind-driven schema."""
    reg = registry or create_default_rule_registry()
    preset_map = _PRESETS.get(config.lint.preset, {})
    overrides = config.lint.overrides
    removed_set = set(config.lint.removed_rules)

    specs: list[ResolvedRuleSpec] = []
    executable_map: dict[str, LintRule] = {}

    for rule in reg.list_rules():
        if rule.rule_id in removed_set:
            continue

        preset_entry = preset_map.get(rule.rule_id)
        override = overrides.get(rule.rule_id)

        # Compatibility rules (retired from fresh defaults) only appear when explicitly configured
        if rule.rule_id not in _DEFAULT_BUILTIN_IDS and override is None and preset_entry is None:
            continue

        enabled = preset_entry is not None
        severity = preset_entry.severity if preset_entry else rule.default_severity
        threshold = (
            preset_entry.threshold
            if preset_entry and preset_entry.threshold is not None
            else rule.default_threshold
        )
        description = rule.description
        kind = rule.rule_kind
        pattern = rule.default_pattern
        applies_to = list(rule.default_applies_to)
        source = "preset" if preset_entry is not None else ("disabled" if config.lint.preset == "none" else "builtin-disabled")

        use_custom_declarative = False
        if override is not None:
            if override.enabled is not None:
                enabled = override.enabled
            if override.severity is not None:
                severity = override.severity
            if override.threshold is not None:
                threshold = override.threshold
            if override.description is not None and override.description.strip():
                description = override.description.strip()
            if override.kind is not None:
                kind = override.kind
                use_custom_declarative = True
            if override.pattern is not None and override.pattern.strip():
                pattern = override.pattern.strip()
                use_custom_declarative = True
            if override.applies_to is not None and len(override.applies_to) > 0:
                applies_to = list(override.applies_to)
                use_custom_declarative = True
            if config.lint.preset == "none":
                source = "enabled" if enabled else "disabled"
            else:
                source = "override"

        if use_custom_declarative and kind in DECLARATIVE_RULE_KINDS and pattern:
            executable_map[rule.rule_id] = DeclarativeLintRule(
                CustomLintRuleConfig(
                    id=rule.rule_id,
                    severity=severity,
                    enabled=enabled,
                    applies_to=applies_to or ["experience"],
                    kind=kind,  # type: ignore[arg-type]
                    pattern=pattern,
                    message=description,
                )
            )
        else:
            executable_map[rule.rule_id] = rule

        is_decl = kind in DECLARATIVE_RULE_KINDS
        specs.append(
            ResolvedRuleSpec(
                rule_id=rule.rule_id,
                severity=severity,
                enabled=enabled,
                source=source,
                description=description,
                kind=kind,
                pattern=pattern,
                applies_to=applies_to,
                threshold=threshold,
                is_custom=False,
                has_threshold=rule.default_threshold is not None,
                custom_kind=kind if is_decl else "",
                custom_pattern=pattern if is_decl else "",
                custom_applies_to=applies_to if is_decl else [],
                custom_message=description if is_decl else "",
            )
        )

    for custom_cfg in config.lint.custom_rules:
        custom_rule = DeclarativeLintRule(custom_cfg)
        executable_map[custom_rule.rule_id] = custom_rule
        specs.append(
            ResolvedRuleSpec(
                rule_id=custom_rule.rule_id,
                severity=custom_cfg.severity,
                enabled=custom_cfg.enabled,
                source="custom",
                description=custom_rule.description,
                kind=custom_cfg.kind,
                pattern=custom_cfg.pattern,
                applies_to=list(custom_cfg.applies_to),
                threshold=None,
                is_custom=True,
                has_threshold=False,
                custom_kind=custom_cfg.kind,
                custom_pattern=custom_cfg.pattern,
                custom_applies_to=list(custom_cfg.applies_to),
                custom_message=custom_cfg.message,
            )
        )

    return specs, executable_map


def run_lint(
    config: ExpHubConfig,
    store: ExpHubStore,
    *,
    target_path: str | None = None,
    registry: RuleRegistry | None = None,
) -> LintReport:
    """Execute all active rules from the resolved dynamic rule plan."""
    started = time.perf_counter()
    ctx = build_lint_context(config, store, target_path=target_path)
    return evaluate_lint(ctx, started=started, registry=registry)


def build_lint_context(
    config: ExpHubConfig,
    store: ExpHubStore,
    *,
    target_path: str | None = None,
    draft: ParsedDocument | None = None,
) -> LintContext:
    """在内存中替换草稿的旧正文与出链，并使原先指向拟创建路径的入链生效。"""
    # CLI --no-reindex 可能读取的是规则变更前的索引。
    matcher = IgnoreMatcher(config)
    documents: list[ParsedDocument | StoredDocument] = [
        doc for doc in store.list_documents()
        if not matcher.ignores_file(doc.rel_path) and (draft is None or doc.doc_id != draft.doc_id)
    ]
    links_by_doc: dict[str, list[StoredLink]] = defaultdict(list)
    for link in store.list_links():
        if draft and link.target_kind == "internal" and link.resolved_rel_path == draft.doc_id:
            link = replace(link, is_valid=True)
        links_by_doc[link.source_doc_id].append(link)
    if draft is not None:
        target_path = draft.doc_id
        documents.append(draft)
        links_by_doc[draft.doc_id] = [
            StoredLink(draft.doc_id, link.raw_target, link.target_kind, link.resolved_rel_path, link.is_valid)
            for link in draft.links
        ]

    target_doc_ids: set[str] | None = None
    if target_path and target_path.strip():
        normalized = target_path.strip().replace("\\", "/")
        matched = {
            doc.doc_id
            for doc in documents
            if doc.doc_id == normalized or doc.rel_path == normalized or doc.rel_path.startswith(normalized.rstrip("/") + "/")
        }
        target_doc_ids = matched

    return LintContext(
        config=config,
        store=store,
        documents=documents,
        links_by_doc=dict(links_by_doc),
        target_doc_ids=target_doc_ids,
    )


def evaluate_lint(
    ctx: LintContext, *, started: float, registry: RuleRegistry | None = None
) -> LintReport:
    """正式校验与草稿预检共用规则解析、严重程度和报告统计。"""
    config = ctx.config
    all_specs, rule_map = resolve_rule_plan(config, registry)
    active_specs = [spec for spec in all_specs if spec.enabled]

    findings: list[LintFinding] = []
    for spec in active_specs:
        rule = rule_map.get(spec.rule_id)
        if rule is None or spec.rule_id in ctx.skipped_rules:
            continue
        findings.extend(rule.check(ctx, spec))

    severity_rank = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (severity_rank.get(f.severity, 9), f.doc_id, f.rule_id))

    error_count = sum(1 for f in findings if f.severity == "error")
    warning_count = sum(1 for f in findings if f.severity == "warning")
    info_count = sum(1 for f in findings if f.severity == "info")
    checked_count = len(ctx.target_doc_ids) if ctx.target_doc_ids is not None else len(ctx.documents)
    latency_ms = round((time.perf_counter() - started) * 1000.0, 2)

    return LintReport(
        preset=config.lint.preset,
        total_documents_checked=checked_count,
        total_rule_count=len(all_specs),
        active_rule_count=len(active_specs),
        active_rules=active_specs,
        skipped_rules={s.rule_id: ctx.skipped_rules[s.rule_id] for s in active_specs if s.rule_id in ctx.skipped_rules},
        findings=findings,
        error_count=error_count,
        warning_count=warning_count,
        info_count=info_count,
        passed=(error_count == 0),
        latency_ms=latency_ms,
    )
