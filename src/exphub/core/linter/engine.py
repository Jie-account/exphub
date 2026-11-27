"""Dynamic Linter engine combining presets, overrides, and declarative custom rules."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass

from exphub.core.config import ExpHubConfig, LintPreset, LintSeverity
from exphub.core.linter.base import (
    LintContext,
    LintFinding,
    LintRule,
    ResolvedRuleSpec,
    RuleRegistry,
)
from exphub.core.linter.builtin_rules import builtin_rules
from exphub.core.linter.declarative import DeclarativeLintRule
from exphub.core.store import ExpHubStore


@dataclass(frozen=True)
class _PresetEntry:
    severity: LintSeverity
    code: str | None = None
    threshold: float | None = None


_PRESETS: dict[LintPreset, dict[str, _PresetEntry]] = {
    "generic": {
        "broken-internal-link": _PresetEntry(severity="error", code="LINK-1"),
        "missing-summary": _PresetEntry(severity="warning", code="META-1"),
        "lexical-duplicate": _PresetEntry(severity="warning", code="DUP-1"),
        "semantic-duplicate": _PresetEntry(severity="warning", code="DUP-2"),
        "canonical-root-structure": _PresetEntry(severity="warning", code="ROOT-1"),
        "unclassified-documents": _PresetEntry(severity="info", code="CLS-1"),
        "stale-classification-entries": _PresetEntry(severity="info", code="CLS-2"),
    },
    "zh-k-rules": {
        "missing-conditions": _PresetEntry(severity="warning", code="K2-COND"),
        "missing-source": _PresetEntry(severity="warning", code="K2-SRC"),
        "missing-verification-status": _PresetEntry(severity="info", code="K2-STAT"),
        "missing-summary": _PresetEntry(severity="warning", code="K3-SUM"),
        "lexical-duplicate": _PresetEntry(severity="warning", code="K3-DUP"),
        "semantic-duplicate": _PresetEntry(severity="warning", code="K3-SEM"),
        "broken-internal-link": _PresetEntry(severity="error", code="K4-LINK"),
        "broken-external-path": _PresetEntry(severity="info", code="K2-EXT"),
        "orphan-experience": _PresetEntry(severity="warning", code="K4-IDX"),
        "canonical-root-structure": _PresetEntry(severity="warning", code="ROOT-1"),
        "unclassified-documents": _PresetEntry(severity="info", code="CLS-1"),
        "stale-classification-entries": _PresetEntry(severity="info", code="CLS-2"),
    },
    "none": {},
}


@dataclass(frozen=True)
class LintReport:
    preset: str
    total_documents_checked: int
    active_rules: list[ResolvedRuleSpec]
    skipped_rules: dict[str, str]
    findings: list[LintFinding]
    error_count: int
    warning_count: int
    info_count: int
    passed: bool
    latency_ms: float


def create_default_rule_registry() -> RuleRegistry:
    registry = RuleRegistry()
    for rule in builtin_rules():
        registry.register(rule)
    return registry


def resolve_rule_plan(
    config: ExpHubConfig,
    registry: RuleRegistry | None = None,
) -> tuple[list[ResolvedRuleSpec], dict[str, LintRule]]:
    """Resolve the complete rule plan (enabled + disabled) from preset + overrides + custom_rules."""
    reg = registry or create_default_rule_registry()
    preset_map = _PRESETS.get(config.lint.preset, {})
    overrides = config.lint.overrides

    specs: list[ResolvedRuleSpec] = []
    executable_map: dict[str, LintRule] = {}

    for rule in reg.list_rules():
        executable_map[rule.rule_id] = rule
        preset_entry = preset_map.get(rule.rule_id)
        override = overrides.get(rule.rule_id)

        enabled = preset_entry is not None
        severity = preset_entry.severity if preset_entry else rule.default_severity
        code = (preset_entry.code if preset_entry and preset_entry.code else rule.default_code)
        threshold = (
            preset_entry.threshold
            if preset_entry and preset_entry.threshold is not None
            else rule.default_threshold
        )
        source = "preset" if preset_entry is not None else "builtin-disabled"

        if override is not None:
            source = "override"
            if override.enabled is not None:
                enabled = override.enabled
            if override.severity is not None:
                severity = override.severity
            if override.code is not None:
                code = override.code
            if override.threshold is not None:
                threshold = override.threshold

        specs.append(
            ResolvedRuleSpec(
                rule_id=rule.rule_id,
                code=code,
                severity=severity,
                enabled=enabled,
                source=source,
                description=rule.description,
                threshold=threshold,
            )
        )

    for custom_cfg in config.lint.custom_rules:
        custom_rule = DeclarativeLintRule(custom_cfg)
        executable_map[custom_rule.rule_id] = custom_rule
        specs.append(
            ResolvedRuleSpec(
                rule_id=custom_rule.rule_id,
                code=custom_rule.default_code,
                severity=custom_cfg.severity,
                enabled=custom_cfg.enabled,
                source="custom",
                description=custom_rule.description,
                threshold=None,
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
    documents = store.list_documents()
    all_links = store.list_links()
    links_by_doc: dict[str, list] = defaultdict(list)
    for lnk in all_links:
        links_by_doc[lnk.source_doc_id].append(lnk)

    target_doc_ids: set[str] | None = None
    if target_path and target_path.strip():
        normalized = target_path.strip().replace("\\", "/")
        matched = {
            doc.doc_id
            for doc in documents
            if doc.doc_id == normalized or doc.rel_path == normalized or doc.rel_path.startswith(normalized.rstrip("/") + "/")
        }
        target_doc_ids = matched

    ctx = LintContext(
        config=config,
        store=store,
        documents=documents,
        links_by_doc=dict(links_by_doc),
        target_doc_ids=target_doc_ids,
    )

    all_specs, rule_map = resolve_rule_plan(config, registry)
    active_specs = [spec for spec in all_specs if spec.enabled]

    findings: list[LintFinding] = []
    for spec in active_specs:
        rule = rule_map.get(spec.rule_id)
        if rule is None:
            continue
        findings.extend(rule.check(ctx, spec))

    severity_rank = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (severity_rank.get(f.severity, 9), f.doc_id, f.code, f.rule_id))

    error_count = sum(1 for f in findings if f.severity == "error")
    warning_count = sum(1 for f in findings if f.severity == "warning")
    info_count = sum(1 for f in findings if f.severity == "info")
    checked_count = len(target_doc_ids) if target_doc_ids is not None else len(documents)
    latency_ms = round((time.perf_counter() - started) * 1000.0, 2)

    return LintReport(
        preset=config.lint.preset,
        total_documents_checked=checked_count,
        active_rules=active_specs,
        skipped_rules=ctx.skipped_rules,
        findings=findings,
        error_count=error_count,
        warning_count=warning_count,
        info_count=info_count,
        passed=(error_count == 0),
        latency_ms=latency_ms,
    )
