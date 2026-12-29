"""Core SPI abstractions for ExpHub's configurable dynamic Linter engine."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from exphub.core.config import ExpHubConfig, LintSeverity
from exphub.core.parser import ParsedDocument
from exphub.core.similarity import Comparison
from exphub.core.store import ExpHubStore, StoredDocument, StoredLink


@dataclass(frozen=True)
class LintFinding:
    """Single deterministic or semantic lint finding on a repository document."""

    rule_id: str
    severity: LintSeverity
    doc_id: str
    message: str
    detail: str = ""
    suggestion: str = ""


@dataclass(frozen=True)
class ResolvedRuleSpec:
    """Resolved execution parameters for any lint rule (unified kind-driven schema)."""

    rule_id: str
    severity: LintSeverity
    enabled: bool
    source: str  # 'enabled' | 'disabled' | 'custom' | 'preset' | 'override'
    description: str
    kind: str = ""
    pattern: str = ""
    applies_to: list[str] = field(default_factory=list)
    threshold: float | None = None
    is_custom: bool = False
    has_threshold: bool = False
    custom_kind: str = ""
    custom_pattern: str = ""
    custom_applies_to: list[str] = field(default_factory=list)
    custom_message: str = ""


@dataclass
class LintContext:
    """Shared read-only snapshot passed to every LintRule during a lint run."""

    config: ExpHubConfig
    store: ExpHubStore
    documents: list[StoredDocument | ParsedDocument]
    links_by_doc: dict[str, list[StoredLink]]
    target_doc_ids: set[str] | None = None
    skipped_rules: dict[str, str] = field(default_factory=dict)

    # 草稿模式复用本次比较结果，避免使用旧正文向量或对整个经验库做两两比较。
    draft_comparison: Comparison | None = None

    def scoped_documents(self, doc_kinds: tuple[str, ...] | None = None) -> list[StoredDocument | ParsedDocument]:
        result: list[StoredDocument | ParsedDocument] = []
        for doc in self.documents:
            if doc_kinds is not None and doc.doc_kind not in doc_kinds:
                continue
            if self.target_doc_ids is not None and doc.doc_id not in self.target_doc_ids:
                continue
            result.append(doc)
        return result


class LintRule(ABC):
    """Plugin interface (SPI) for atomic or custom repository lint rules."""

    @property
    @abstractmethod
    def rule_id(self) -> str:
        """Unique stable rule identifier, e.g. 'broken-internal-link'."""

    @property
    @abstractmethod
    def default_severity(self) -> LintSeverity:
        """Default severity when enabled."""

    @property
    @abstractmethod
    def description(self) -> str:
        """Concise human- and agent-readable description of what this rule checks."""

    @property
    def default_threshold(self) -> float | None:
        return None

    @property
    def rule_kind(self) -> str:
        """Check kind identifier (declarative kinds or engine check kind)."""
        return self.rule_id.replace("-", "_")

    @property
    def default_pattern(self) -> str:
        return ""

    @property
    def default_applies_to(self) -> tuple[str, ...]:
        return ()

    @abstractmethod
    def check(self, ctx: LintContext, spec: ResolvedRuleSpec) -> list[LintFinding]:
        """Run the check and emit zero or more findings."""


class RuleRegistry:
    """Dynamic registry of LintRule plugins (built-in or third-party extensions)."""

    def __init__(self) -> None:
        self._rules: dict[str, LintRule] = {}

    def register(self, rule: LintRule) -> None:
        self._rules[rule.rule_id] = rule

    def unregister(self, rule_id: str) -> bool:
        return self._rules.pop(rule_id, None) is not None

    def get(self, rule_id: str) -> LintRule | None:
        return self._rules.get(rule_id)

    def list_rules(self) -> list[LintRule]:
        return [self._rules[key] for key in sorted(self._rules.keys())]
