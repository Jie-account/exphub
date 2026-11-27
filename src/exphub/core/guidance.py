"""Centralized personal guidance store (`guidance.toml`) with UTF-8 TOML persistence."""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from exphub.adapters.base import GuidanceItem, default_exphub_guidance

GuidanceCategory = Literal["rule", "workflow"]


class GuidanceRule(BaseModel):
    """A single user-maintained guidance rule or reusable workflow directive."""

    id: str = Field(..., min_length=1, description="Stable unique identifier (also used for telemetry).")
    title: str = Field(..., min_length=1, description="Concise display title.")
    body: str = Field(..., min_length=1, description="Guidance content compiled into harness files.")
    category: GuidanceCategory = Field(
        default="rule",
        description="'rule' (always-on behavioral guidance) or 'workflow' (on-demand skill/playbook).",
    )
    targets: list[str] = Field(
        default_factory=lambda: ["*"],
        description="Target harnesses, e.g. ['codex'], ['antigravity'], or ['*'] for all.",
    )
    tags: list[str] = Field(
        default_factory=list,
        description="Optional domain/tech-stack tags for selective filtering during sync.",
    )
    priority: int = Field(
        default=50,
        ge=0,
        le=999,
        description="Ordering priority (smaller numbers appear earlier).",
    )
    enabled: bool = Field(default=True, description="Toggle rule without deleting it.")

    @field_validator("id", "title", "body")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be empty.")
        return cleaned

    @field_validator("targets", mode="before")
    @classmethod
    def _normalize_targets(cls, value: object) -> list[str]:
        if value is None:
            return ["*"]
        if isinstance(value, str):
            items = [part.strip().lower() for part in value.split(",") if part.strip()]
            return items or ["*"]
        if isinstance(value, list):
            items = [str(part).strip().lower() for part in value if str(part).strip()]
            return items or ["*"]
        return ["*"]

    @field_validator("tags", mode="before")
    @classmethod
    def _normalize_tags(cls, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        if isinstance(value, list):
            return [str(part).strip() for part in value if str(part).strip()]
        return []

    def to_guidance_item(self) -> GuidanceItem:
        normalized_targets: tuple[str, ...] = (
            ()
            if (not self.targets or "*" in self.targets)
            else tuple(self.targets)
        )
        return GuidanceItem(
            item_id=self.id,
            title=self.title,
            body=self.body,
            scope="global",
            category=self.category,
            priority=self.priority,
            target_harnesses=normalized_targets,
            tags=tuple(self.tags),
        )


class GuidanceSettings(BaseModel):
    """Global settings stored inside `guidance.toml`."""

    include_builtin_workflow: bool = Field(
        default=True,
        description="Include ExpHub's built-in MCP recall & post-curation workflow items when syncing.",
    )


class GuidanceBook(BaseModel):
    """Root model for `<repo_path>/.exphub/guidance.toml`."""

    settings: GuidanceSettings = Field(default_factory=GuidanceSettings)
    rules: list[GuidanceRule] = Field(default_factory=list)


def starter_guidance_book(*, platform: str | None = None) -> GuidanceBook:
    """Create a cross-platform starter guidance book ready for personal customization."""
    effective_platform = (platform if platform is not None else sys.platform).lower()
    rules = [
        GuidanceRule(
            id="codex-no-over-defensive",
            title="避免过度防御性编程",
            category="rule",
            priority=10,
            targets=["codex"],
            tags=["coding-style"],
            enabled=True,
            body=(
                "内部模块遵循既定调用契约，不要对每个私有辅助函数都套宽泛 try/except 或冗余兜底；"
                "只在系统边界（IO、网络、外部输入）做明确校验，让真实异常尽早暴露。"
            ),
        ),
        GuidanceRule(
            id="design-extensibility-ask",
            title="方案设计兼顾兼容性并主动询问权衡",
            category="rule",
            priority=20,
            targets=["*"],
            tags=["design", "workflow"],
            enabled=True,
            body=(
                "产生架构或功能设计时，若引入兼容性与可扩展性对整体开发成本和实现难度无明显负面影响，"
                "优先避免把特定目录、格式或规则写死；扩展收益与复杂度拿捏不准时，先列出权衡并主动询问用户。"
            ),
        ),
    ]
    if effective_platform.startswith("win"):
        rules.append(
            GuidanceRule(
                id="windows-utf8-path",
                title="Windows 中文路径与 UTF-8 规范",
                category="rule",
                priority=30,
                targets=["*"],
                tags=["windows", "python", "java"],
                enabled=True,
                body=(
                    "在 Windows 环境下读写文本文件显式指定 UTF-8 编码，内部存储与对比路径统一规范化为 POSIX 斜杠，"
                    "并在测试中覆盖含中文目录与文件名的边界用例。"
                ),
            )
        )
    return GuidanceBook(
        settings=GuidanceSettings(include_builtin_workflow=True),
        rules=rules,
    )


def _toml_basic_string(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r\n", "\n")
        .replace("\n", "\\n")
    )
    return f'"{escaped}"'


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml_basic_string(v) for v in values) + "]"


def serialize_guidance_toml(book: GuidanceBook) -> str:
    """Serialize a GuidanceBook to clean, diff-friendly UTF-8 TOML."""
    lines = [
        "# ExpHub Personal Guidance Store (Single Source of Truth)",
        "# Managed via `exphub guidance` CLI or the ExpHub Desktop Client.",
        "",
        "[settings]",
        f"include_builtin_workflow = {'true' if book.settings.include_builtin_workflow else 'false'}",
    ]

    ordered_rules = sorted(book.rules, key=lambda r: (r.priority, r.id))
    for rule in ordered_rules:
        lines.extend(
            [
                "",
                "[[rules]]",
                f"id = {_toml_basic_string(rule.id)}",
                f"title = {_toml_basic_string(rule.title)}",
                f"category = {_toml_basic_string(rule.category)}",
                f"priority = {rule.priority}",
                f"enabled = {'true' if rule.enabled else 'false'}",
                f"targets = {_toml_list(rule.targets)}",
                f"tags = {_toml_list(rule.tags)}",
                f"body = {_toml_basic_string(rule.body)}",
            ]
        )

    lines.append("")
    return "\n".join(lines)


def load_guidance_book(path: Path) -> GuidanceBook:
    """Load GuidanceBook from `guidance.toml`, returning an empty default book if absent."""
    if not path.exists():
        return GuidanceBook()
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    return GuidanceBook.model_validate(raw)


def save_guidance_book(book: GuidanceBook, path: Path) -> Path:
    """Persist GuidanceBook to `guidance.toml` using UTF-8 encoding."""
    resolved = path.expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(serialize_guidance_toml(book), encoding="utf-8")
    return resolved


def init_guidance_book(
    path: Path,
    *,
    force: bool = False,
    platform: str | None = None,
) -> tuple[Path, bool]:
    """Create starter `guidance.toml` if missing (or when `force=True`). Returns `(path, created)`."""
    resolved = path.expanduser().resolve()
    if resolved.exists() and not force:
        return resolved, False
    save_guidance_book(starter_guidance_book(platform=platform), resolved)
    return resolved, True


def upsert_guidance_rule(book: GuidanceBook, rule: GuidanceRule) -> GuidanceBook:
    """Insert or replace a rule by `rule.id` and return a new GuidanceBook."""
    remaining = [existing for existing in book.rules if existing.id != rule.id]
    remaining.append(rule)
    remaining.sort(key=lambda r: (r.priority, r.id))
    return GuidanceBook(settings=book.settings, rules=remaining)


def toggle_guidance_rule(
    book: GuidanceBook,
    rule_id: str,
    *,
    enabled: bool | None = None,
) -> tuple[GuidanceBook, GuidanceRule]:
    """Toggle (or explicitly set) a rule's enabled flag by ID."""
    updated_rules: list[GuidanceRule] = []
    target_rule: GuidanceRule | None = None
    for rule in book.rules:
        if rule.id == rule_id:
            new_enabled = (not rule.enabled) if enabled is None else enabled
            target_rule = rule.model_copy(update={"enabled": new_enabled})
            updated_rules.append(target_rule)
        else:
            updated_rules.append(rule)
    if target_rule is None:
        raise KeyError(f"Guidance rule not found: '{rule_id}'")
    return GuidanceBook(settings=book.settings, rules=updated_rules), target_rule


def remove_guidance_rule(book: GuidanceBook, rule_id: str) -> tuple[GuidanceBook, bool]:
    """Remove a rule by ID. Returns `(new_book, removed)`."""
    remaining = [rule for rule in book.rules if rule.id != rule_id]
    removed = len(remaining) != len(book.rules)
    return GuidanceBook(settings=book.settings, rules=remaining), removed


def collect_compiled_guidance(
    book: GuidanceBook,
    *,
    tags: list[str] | None = None,
) -> list[GuidanceItem]:
    """Convert enabled user rules (+ optional built-in workflow items) into GuidanceItems."""
    required_tags = {t.strip().lower() for t in (tags or []) if t.strip()}
    items: list[GuidanceItem] = []

    if book.settings.include_builtin_workflow:
        items.extend(default_exphub_guidance())

    ordered = sorted(book.rules, key=lambda r: (r.priority, r.id))
    for rule in ordered:
        if not rule.enabled:
            continue
        if required_tags:
            rule_tags = {t.lower() for t in rule.tags}
            if not (rule_tags & required_tags):
                continue
        items.append(rule.to_guidance_item())

    items.sort(key=lambda item: (item.priority, item.item_id))
    return items
