"""Core SPI abstractions for ExpHub's configurable dynamic Linter engine."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from exphub.core.config import ExpHubConfig, LintSeverity
from exphub.core.store import ExpHubStore, StoredDocument, StoredLink


@dataclass(frozen=True)
class LintFinding:
    """Single deterministic or semantic lint finding on a repository document."""

    rule_id: str
    code: str
    severity: LintSeverity
    doc_id: str
    message: str
    detail: str = ""
    suggestion: str = ""


@dataclass(frozen=True)
class ResolvedRuleSpec:
    """Resolved execution parameters for a rule after applying preset + overrides + custom rules."""

    rule_id: str
    code: str
    severity: LintSeverity
    enabled: bool
    source: str  # 'preset' | 'override' | 'custom' | 'builtin-disabled'
    description: str
    threshold: float | None = None


@dataclass
class LintContext:
    """Shared read-only snapshot passed to every LintRule during a lint run."""

    config: ExpHubConfig
    store: ExpHubStore
    documents: list[StoredDocument]
    links_by_doc: dict[str, list[StoredLink]]
    target_doc_ids: set[str] | None = None
    skipped_rules: dict[str, str] = field(default_factory=dict)

    def scoped_documents(self, doc_kinds: tuple[str, ...] | None = None) -> list[StoredDocument]:
        result: list[StoredDocument] = []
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
    def default_code(self) -> str:
        """Default display code (overridable via config), e.g. 'LINK-1'."""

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
