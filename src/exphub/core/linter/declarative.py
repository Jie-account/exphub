"""Declarative custom lint rule compiler for zero-code dynamic rule additions."""

from __future__ import annotations

import re

from exphub.core.config import CustomLintRuleConfig, LintSeverity
from exphub.core.linter.base import LintContext, LintFinding, LintRule, ResolvedRuleSpec

_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.MULTILINE)


class DeclarativeLintRule(LintRule):
    """Wraps a CustomLintRuleConfig from repo.toml/config.toml into an executable LintRule."""

    def __init__(self, cfg: CustomLintRuleConfig) -> None:
        self._cfg = cfg

    @property
    def rule_id(self) -> str:
        return self._cfg.id

    @property
    def rule_kind(self) -> str:
        return self._cfg.kind

    @property
    def default_pattern(self) -> str:
        return self._cfg.pattern

    @property
    def default_applies_to(self) -> tuple[str, ...]:
        return tuple(self._cfg.applies_to)

    @property
    def default_severity(self) -> LintSeverity:
        return self._cfg.severity

    @property
    def description(self) -> str:
        return self._cfg.message

    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        doc_kinds = tuple(self._cfg.applies_to) if self._cfg.applies_to else None
        findings: list[LintFinding] = []
        kind = self._cfg.kind
        pattern = self._cfg.pattern

        for doc in ctx.scoped_documents(doc_kinds):
            violated = False
            detail = ""

            if kind == "forbidden_regex":
                match = re.search(pattern, doc.content, flags=re.MULTILINE)
                if match:
                    violated = True
                    detail = f"命中禁用匹配模式 `{pattern}` -> `{match.group(0)}`"
            elif kind == "required_regex":
                if not re.search(pattern, doc.content, flags=re.MULTILINE):
                    violated = True
                    detail = f"文档未匹配必需正则模式 `{pattern}`。"
            elif kind == "required_section":
                headings = [m.group(1).strip().lower() for m in _HEADING_RE.finditer(doc.content)]
                if not any(pattern.lower() in h for h in headings):
                    violated = True
                    detail = f"缺少包含「{pattern}」的 Markdown 章节标题。"
            elif kind == "required_field":
                val = getattr(doc, pattern, None)
                if val is None or (isinstance(val, str) and not val.strip()) or (isinstance(val, list) and not val):
                    violated = True
                    detail = f"必需解析字段 `{pattern}` 为空。"

            if violated:
                if kind == "forbidden_regex":
                    suggestion = f"请移除或改写匹配禁用模式 `{pattern}` 的文本。"
                elif kind == "required_regex":
                    suggestion = f"请补充符合必需格式的内容（模式：`{pattern}`）。"
                elif kind == "required_section":
                    suggestion = f"请在文档中补充包含「{pattern}」的 Markdown 标题小节。"
                else:
                    suggestion = f"请补全文档必需字段 `{pattern}`。"
                findings.append(
                    LintFinding(
                        rule_id=self.rule_id,
                        severity=spec.severity,
                        doc_id=doc.doc_id,
                        message=self._cfg.message,
                        detail=detail,
                        suggestion=suggestion,
                    )
                )

        return findings
