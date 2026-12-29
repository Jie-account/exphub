"""Configuration management for ExpHub with optional portable repo.toml and explicit lint rules."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from exphub.core.ignore import (
    DEFAULT_IGNORED_DIR_PATHS,
    DEFAULT_IGNORED_DIRS,
    IGNORE_KEYS,
    normalize_ignore_rule,
)

EmbedderMode = Literal["none", "local", "api"]
ChunkStrategy = Literal["markdown_hybrid", "whole_doc"]
LintSeverity = Literal["error", "warning", "info"]
LintPreset = Literal["generic", "zh-k-rules", "none"]
CustomRuleKind = Literal["forbidden_regex", "required_regex", "required_section", "required_field"]

_KNOWN_EXPERIENCE_DIRS = ("经验", "experiences", "entries", "notes", "knowledge")
_KNOWN_TEMPLATE_DIRS = ("复用材料", "templates", "_templates")
DEFAULT_META_FILES: tuple[str, ...] = (
    "AGENTS.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    "CHANGELOG.md",
    "LICENSE.md",
)
_ZH_META_CANDIDATES: tuple[str, ...] = ("来源与维护.md", "新项目复用.md")

_REPO_CONFIG_KEYS: tuple[str, ...] = (
    "experience_root",
    "template_root",
    "experience_categories_enabled",
    "template_categories_enabled",
    "experience_dirs",
    "template_dirs",
    "meta_files",
    *IGNORE_KEYS,
    "lint",
)

# 目录配置会影响相同 Markdown 的归类，Lint 配置仅影响检查结果。
INDEX_FIELDS = {"repo_path", "db_path", *_REPO_CONFIG_KEYS} - {"lint"}


@dataclass(frozen=True)
class DetectedRepoLayout:
    """Repository directory layout inferred on init/onboarding (or loaded from `.exphub/repo.toml`)."""

    experience_root: str
    template_root: str
    experience_dirs: list[str]
    template_dirs: list[str]
    meta_files: list[str]
    reason: str
    has_repo_config: bool = False
    experience_categories_enabled: bool = True
    template_categories_enabled: bool = True
    active_lint_rules: int = 0


def normalize_rel_dir(raw: str) -> str:
    """Normalize a repository-relative directory string to clean POSIX format."""
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip("/")
    return cleaned


def default_data_dir() -> Path:
    """Return the user-level ExpHub data directory (outside the Markdown repo)."""
    env_dir = os.environ.get("EXPHUB_HOME")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".exphub").resolve()


def normalize_path(path: str | Path) -> Path:
    """Resolve and normalize filesystem paths consistently across OSes."""
    return Path(path).expanduser().resolve()


def to_posix_relpath(file_path: Path, root: Path) -> str:
    """Return a normalized POSIX-style relative path for stable cross-OS IDs."""
    return file_path.resolve().relative_to(root.resolve()).as_posix()


def default_repo_config_path(repo_root: Path) -> Path:
    """Return the portable repository-level configuration path `<repo>/.exphub/repo.toml`."""
    return normalize_path(repo_root) / ".exphub" / "repo.toml"


def load_repo_config_raw(repo_root: Path) -> dict[str, Any] | None:
    """Load raw TOML dict from `<repo>/.exphub/repo.toml` if present."""
    path = default_repo_config_path(repo_root)
    if not path.exists() or not path.is_file():
        return None
    raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    return raw if isinstance(raw, dict) else None


def detect_repository_layout(repo_root: Path) -> DetectedRepoLayout:
    """Detect repository layout, preferring portable `<repo>/.exphub/repo.toml` when present."""
    root = normalize_path(repo_root)

    repo_raw = load_repo_config_raw(root)
    if repo_raw is not None:
        temp_cfg = ExpHubConfig.model_validate(
            {k: v for k, v in repo_raw.items() if k in _REPO_CONFIG_KEYS}
        )
        from exphub.core.linter import resolve_rule_plan

        specs, _ = resolve_rule_plan(temp_cfg)
        active_cnt = sum(1 for s in specs if s.enabled)
        return DetectedRepoLayout(
            experience_root=temp_cfg.clean_experience_root(),
            template_root=temp_cfg.clean_template_root(),
            experience_dirs=list(temp_cfg.experience_dirs),
            template_dirs=list(temp_cfg.template_dirs),
            meta_files=list(temp_cfg.meta_files),
            reason="Detected portable repository config (`.exphub/repo.toml`).",
            has_repo_config=True,
            experience_categories_enabled=temp_cfg.experience_categories_enabled,
            template_categories_enabled=temp_cfg.template_categories_enabled,
            active_lint_rules=active_cnt,
        )

    existing_dirs = {p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")}
    existing_root_files = {p.name for p in root.iterdir() if p.is_file()}

    detected_templates = [name for name in _KNOWN_TEMPLATE_DIRS if name in existing_dirs]
    template_root = detected_templates[0] if len(detected_templates) == 1 else ""
    template_dirs = [] if len(detected_templates) <= 1 else detected_templates

    detected_meta = list(DEFAULT_META_FILES)
    for zh_meta in _ZH_META_CANDIDATES:
        if zh_meta in existing_root_files and zh_meta not in detected_meta:
            detected_meta.append(zh_meta)

    matched_exp = [name for name in _KNOWN_EXPERIENCE_DIRS if name in existing_dirs]
    if len(matched_exp) == 1:
        return DetectedRepoLayout(
            experience_root=matched_exp[0],
            template_root=template_root,
            experience_dirs=[],
            template_dirs=template_dirs,
            meta_files=detected_meta,
            reason=f"Detected canonical experience directory (`{matched_exp[0]}/`).",
        )
    if len(matched_exp) > 1:
        return DetectedRepoLayout(
            experience_root="",
            template_root=template_root,
            experience_dirs=matched_exp,
            template_dirs=template_dirs,
            meta_files=detected_meta,
            reason=f"Detected multiple experience directories ({', '.join(matched_exp)}); configured as auxiliary tagging dirs.",
        )

    return DetectedRepoLayout(
        experience_root="",
        template_root=template_root,
        experience_dirs=[],
        template_dirs=template_dirs,
        meta_files=detected_meta,
        reason="No conventional subfolder found; unmatched Markdown files are marked 'unclassified' for guided or Agent classification.",
    )


class LocalEmbedderConfig(BaseModel):
    """Settings for the local ONNX embedding backend with idle memory release."""

    model_name: str = Field(
        default="BAAI/bge-small-zh-v1.5",
        description="ONNX embedding model identifier for fastembed.",
    )
    idle_ttl_seconds: int = Field(
        default=300,
        ge=1,
        description="Seconds of inactivity before unloading the local model to reclaim RAM.",
    )
    cache_dir: str | None = Field(
        default=None,
        description="Optional custom cache directory for downloaded ONNX model weights.",
    )


class ApiEmbedderConfig(BaseModel):
    """Settings for OpenAI-compatible remote embedding APIs."""

    base_url: str = Field(
        default="https://api.openai.com/v1",
        description="Base URL of an OpenAI-compatible embeddings endpoint.",
    )
    model: str = Field(
        default="text-embedding-3-small",
        description="Embedding model name.",
    )
    api_key_env: str = Field(
        default="EXPHUB_EMBEDDING_API_KEY",
        description="Environment variable storing the API key.",
    )
    timeout_seconds: float = Field(default=15.0, gt=0)

    def resolve_api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) or os.environ.get("OPENAI_API_KEY")


class EmbedderConfig(BaseModel):
    """Pluggable embedding configuration supporting graceful fallback."""

    mode: EmbedderMode = Field(
        default="none",
        description="Embedding mode: 'none' (FTS5 only), 'local' (ONNX), or 'api'.",
    )
    fallback_to_fts: bool = Field(
        default=True,
        description="Automatically fall back to FTS5 if the configured embedder is unavailable.",
    )
    local: LocalEmbedderConfig = Field(default_factory=LocalEmbedderConfig)
    api: ApiEmbedderConfig = Field(default_factory=ApiEmbedderConfig)


class LintRuleOverride(BaseModel):
    """Per-rule configuration allowing users to explicitly enable/disable or tune any rule."""

    enabled: bool | None = None
    severity: LintSeverity | None = None
    threshold: float | None = Field(default=None, gt=0.0, le=1.0)
    description: str | None = None
    kind: CustomRuleKind | None = None
    pattern: str | None = None
    applies_to: list[str] | None = None


class CustomLintRuleConfig(BaseModel):
    """Declarative user-defined lint rule added or removed freely via repo.toml (or config.toml)."""

    id: str
    severity: LintSeverity = "warning"
    enabled: bool = True
    applies_to: list[str] = Field(default_factory=lambda: ["experience"])
    kind: CustomRuleKind
    pattern: str
    message: str


class LintConfig(BaseModel):
    """Configurable dynamic lint engine settings (all built-in rules default OFF)."""

    preset: LintPreset = Field(
        default="none",
        description="Legacy base preset (defaults to 'none' so users explicitly choose every active rule).",
    )
    overrides: dict[str, LintRuleOverride] = Field(
        default_factory=dict,
        description="Explicit per-rule settings (also accepted from TOML `[lint.rules.<id>]`).",
    )
    removed_rules: list[str] = Field(
        default_factory=list,
        description="Built-in rule IDs deleted/hidden by the user for this repository.",
    )
    custom_rules: list[CustomLintRuleConfig] = Field(
        default_factory=list,
        description="Dynamically added declarative custom rules.",
    )

    @model_validator(mode="before")
    @classmethod
    def _merge_rules_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "rules" in data:
            merged = dict(data)
            rules_dict = merged.pop("rules")
            overrides_dict = dict(merged.get("overrides") or {})
            if isinstance(rules_dict, dict):
                # `[lint.rules.*]` takes precedence over legacy `[lint.overrides.*]` on collision
                combined = {**overrides_dict, **rules_dict}
                merged["overrides"] = combined
            return merged
        return data


class RetrievalConfig(BaseModel):
    """检索引擎分块与向量门控可选配置（支持通过 config.toml 调优与消融实验）。"""

    chunk_strategy: ChunkStrategy = Field(
        default="markdown_hybrid",
        description="文档分块策略：'markdown_hybrid'（四级自适应混合分块）或 'whole_doc'（整篇单向量基线）。",
    )
    short_doc_threshold: int = Field(
        default=550,
        ge=100,
        description="去 Frontmatter 后正文字符数不超过该阈值时整篇直通，不做切分。",
    )
    max_chunk_chars: int = Field(
        default=480,
        ge=150,
        description="单块正文最大目标字符数（不含上下文路径前缀），匹配 512-token 嵌入模型窗口。",
    )
    min_chunk_chars: int = Field(
        default=160,
        ge=40,
        description="短小节合并阈值，过短的同父级相邻小节将自动合并以减少碎片向量。",
    )
    chunk_overlap_chars: int = Field(
        default=80,
        ge=0,
        description="超长段落二次切分或滑动窗口切分时的重叠字符数。",
    )
    min_vector_similarity: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="RRF 融合时向量候选最低余弦相似度门控阈值（0.0 表示仅要求 > 0.0）。",
    )

    @model_validator(mode="after")
    def _validate_chunk_bounds(self) -> RetrievalConfig:
        if self.chunk_overlap_chars >= self.max_chunk_chars:
            raise ValueError(
                f"chunk_overlap_chars ({self.chunk_overlap_chars}) 必须小于 max_chunk_chars ({self.max_chunk_chars})。"
            )
        if self.min_chunk_chars > self.max_chunk_chars:
            raise ValueError(
                f"min_chunk_chars ({self.min_chunk_chars}) 不能大于 max_chunk_chars ({self.max_chunk_chars})。"
            )
        return self


class WatcherConfig(BaseModel):
    """Zero-dependency debounced background file watcher settings for the Desktop/Web UI."""

    enabled: bool = Field(
        default=True,
        description="Enable debounced background file watching in the Desktop/Web client.",
    )
    poll_interval_seconds: float = Field(
        default=2.0,
        ge=0.2,
        le=60.0,
        description="Polling interval (seconds) for lightweight os.scandir stat checks.",
    )
    debounce_seconds: float = Field(
        default=1.5,
        ge=0.1,
        le=30.0,
        description="Quiet window (seconds) after the last detected edit before syncing SQLite.",
    )


class ExpHubConfig(BaseModel):
    """Top-level configuration for ExpHub (legacy unknown fields such as schema_profile are safely ignored)."""

    repo_path: str = Field(
        default="",
        description="Path to the Git + Markdown experience repository (Single Source of Truth).",
    )
    db_path: str = Field(
        default_factory=lambda: str(default_data_dir() / "index.db"),
        description="Path to the rebuildable SQLite index and telemetry database.",
    )
    guidance_path: str = Field(
        default="",
        description="Optional path to guidance.toml (defaults to <repo_path>/.exphub/guidance.toml).",
    )
    experience_root: str = Field(
        default="",
        description="Optional single canonical directory holding all and only experience entries (enables 1-level categories).",
    )
    template_root: str = Field(
        default="",
        description="Optional single canonical directory holding all and only reusable templates (enables 1-level categories).",
    )
    experience_categories_enabled: bool = Field(
        default=True,
        description="Enable subfolder-based categories under experience_root (only effective when experience_root is set).",
    )
    template_categories_enabled: bool = Field(
        default=True,
        description="Enable subfolder-based categories under template_root (only effective when template_root is set).",
    )
    experience_dirs: list[str] = Field(
        default_factory=lambda: ["."],
        description="Auxiliary directories auto-tagged as experience when experience_root is not set (does not enable categories).",
    )
    template_dirs: list[str] = Field(
        default_factory=lambda: ["复用材料", "templates"],
        description="Auxiliary directories auto-tagged as template when template_root is not set (does not enable categories).",
    )
    meta_files: list[str] = Field(
        default_factory=lambda: list(DEFAULT_META_FILES),
        description="Root-level filenames classified as repository governance/meta documents.",
    )
    ignored_dirs: list[str] = Field(
        default_factory=lambda: list(DEFAULT_IGNORED_DIRS),
        description="Directory names skipped during repository scanning.",
    )
    ignored_dir_paths: list[str] = Field(
        default_factory=lambda: list(DEFAULT_IGNORED_DIR_PATHS),
        description="忽略指定相对目录及其子目录。",
    )
    ignored_files: list[str] = Field(default_factory=list, description="忽略指定相对文件路径。")
    embedder: EmbedderConfig = Field(default_factory=EmbedderConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    lint: LintConfig = Field(default_factory=LintConfig)
    watcher: WatcherConfig = Field(default_factory=WatcherConfig)

    @field_validator(*IGNORE_KEYS)
    @classmethod
    def _normalize_ignore_rules(cls, values: list[str], info: ValidationInfo) -> list[str]:
        return list(dict.fromkeys(normalize_ignore_rule(v, info.field_name) for v in values))

    def model_post_init(self, __context: object) -> None:
        exp_root = normalize_rel_dir(self.experience_root)
        tpl_root = normalize_rel_dir(self.template_root)
        if exp_root == ".":
            raise ValueError("唯一经验目录 (experience_root) 必须为独立子目录，不能设为仓库根目录 '.'。")
        if tpl_root == ".":
            raise ValueError("唯一模板目录 (template_root) 必须为独立子目录，不能设为仓库根目录 '.'。")
        if exp_root and tpl_root and (
            exp_root == tpl_root
            or exp_root.startswith(tpl_root + "/")
            or tpl_root.startswith(exp_root + "/")
        ):
            raise ValueError(
                f"唯一经验目录 ({exp_root!r}) 与唯一模板目录 ({tpl_root!r}) 不能相同或互相嵌套。"
            )
        object.__setattr__(self, "experience_root", exp_root)
        object.__setattr__(self, "template_root", tpl_root)
        if self.repo_path and (self.ignored_dir_paths or self.ignored_files):
            root = self.resolved_repo_path()
            for rule in (*self.ignored_dir_paths, *self.ignored_files):
                target = (root / rule).resolve()
                if target == root or not target.is_relative_to(root):
                    raise ValueError(f"忽略路径必须位于仓库内部（{rule}）。")

    def clean_experience_root(self) -> str:
        return normalize_rel_dir(self.experience_root)

    def clean_template_root(self) -> str:
        return normalize_rel_dir(self.template_root)

    def effective_experience_categories_enabled(self) -> bool:
        return bool(self.clean_experience_root()) and bool(self.experience_categories_enabled)

    def effective_template_categories_enabled(self) -> bool:
        return bool(self.clean_template_root()) and bool(self.template_categories_enabled)

    def resolved_repo_path(self) -> Path:
        if not self.repo_path:
            raise ValueError("repo_path is not configured. Run `exphub init --repo <path>` first.")
        return normalize_path(self.repo_path)

    def resolved_db_path(self) -> Path:
        return normalize_path(self.db_path)

    def resolved_guidance_path(self) -> Path:
        """Resolve guidance.toml: explicit config > <repo_path>/.exphub/guidance.toml > ~/.exphub/guidance.toml."""
        if self.guidance_path.strip():
            return normalize_path(self.guidance_path)
        if self.repo_path.strip():
            return self.resolved_repo_path() / ".exphub" / "guidance.toml"
        return default_data_dir() / "guidance.toml"

    def resolved_classification_path(self) -> Path:
        """Resolve `<repo_path>/.exphub/classification.toml`."""
        return self.resolved_repo_path() / ".exphub" / "classification.toml"

    def resolved_repo_config_path(self) -> Path:
        """Resolve `<repo_path>/.exphub/repo.toml`."""
        return default_repo_config_path(self.resolved_repo_path())

    def resolved_entry_template_path(self) -> Path:
        """Resolve optional custom entry template `<repo_path>/.exphub/entry-template.md`."""
        return self.resolved_repo_path() / ".exphub" / "entry-template.md"

    def resolved_workflow_hint_path(self) -> Path:
        """Resolve optional custom workflow hint `<repo_path>/.exphub/workflow-hint.md`."""
        return self.resolved_repo_path() / ".exphub" / "workflow-hint.md"


def default_config_path() -> Path:
    env_cfg = os.environ.get("EXPHUB_CONFIG")
    if env_cfg:
        return Path(env_cfg).expanduser().resolve()
    return default_data_dir() / "config.toml"


def _toml_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(f'"{_toml_escape(v)}"' for v in values) + "]"


def _toml_key(key: str) -> str:
    if all(ch.isalnum() or ch in ("_", "-") for ch in key):
        return key
    return f'"{_toml_escape(key)}"'


def _serialize_lint_section(lint: LintConfig) -> list[str]:
    """Serialize lint config cleanly (`[lint.rules.<id>]` when preset=='none', legacy format otherwise)."""
    lines: list[str] = []
    use_legacy_preset = lint.preset != "none"

    if use_legacy_preset:
        lines.extend(["", "[lint]", f'preset = "{lint.preset}"'])
    elif lint.overrides or lint.removed_rules or lint.custom_rules:
        lines.extend(["", "[lint]"])

    if lint.removed_rules:
        lines.append(f"removed_rules = {_toml_list(sorted(set(lint.removed_rules)))}")

    table_prefix = "lint.overrides" if use_legacy_preset else "lint.rules"
    for rule_id, override in sorted(lint.overrides.items()):
        # Under explicit mode (`preset == "none"`), skip redundant empty/off-only records
        if (
            not use_legacy_preset
            and override.enabled is not True
            and override.severity is None
            and override.threshold is None
            and override.description is None
            and override.kind is None
            and override.pattern is None
            and override.applies_to is None
        ):
            continue
        lines.append("")
        lines.append(f"[{table_prefix}.{_toml_key(rule_id)}]")
        if override.enabled is not None:
            lines.append(f"enabled = {'true' if override.enabled else 'false'}")
        if override.severity is not None:
            lines.append(f'severity = "{override.severity}"')
        if override.threshold is not None:
            lines.append(f"threshold = {override.threshold}")
        if override.description is not None:
            lines.append(f'description = "{_toml_escape(override.description)}"')
        if override.kind is not None:
            lines.append(f'kind = "{override.kind}"')
        if override.pattern is not None:
            lines.append(f'pattern = "{_toml_escape(override.pattern)}"')
        if override.applies_to is not None:
            lines.append(f"applies_to = {_toml_list(override.applies_to)}")

    for rule in lint.custom_rules:
        lines.extend(
            [
                "",
                "[[lint.custom_rules]]",
                f'id = "{_toml_escape(rule.id)}"',
                f'severity = "{rule.severity}"',
                f"enabled = {'true' if rule.enabled else 'false'}",
                f"applies_to = {_toml_list(rule.applies_to)}",
                f'kind = "{rule.kind}"',
                f'pattern = "{_toml_escape(rule.pattern)}"',
                f'message = "{_toml_escape(rule.message)}"',
            ]
        )

    return lines


def serialize_repo_config_toml(config: ExpHubConfig) -> str:
    """Serialize portable, Git-trackable repository settings for `<repo>/.exphub/repo.toml`."""
    lines = [
        "# ExpHub Portable Repository Config (Git-trackable; zero machine-specific paths)",
        f'experience_root = "{_toml_escape(config.clean_experience_root())}"',
        f'template_root = "{_toml_escape(config.clean_template_root())}"',
        f"experience_categories_enabled = {'true' if config.experience_categories_enabled else 'false'}",
        f"template_categories_enabled = {'true' if config.template_categories_enabled else 'false'}",
        f"experience_dirs = {_toml_list(config.experience_dirs)}",
        f"template_dirs = {_toml_list(config.template_dirs)}",
        f"meta_files = {_toml_list(config.meta_files)}",
        *(f"{key} = {_toml_list(getattr(config, key))}" for key in IGNORE_KEYS),
    ]
    lines.extend(_serialize_lint_section(config.lint))
    lines.append("")
    return "\n".join(lines)


def serialize_config_toml(config: ExpHubConfig, *, include_repo_fields: bool = True) -> str:
    """Serialize ExpHubConfig into clean, human-editable local TOML."""
    lines = ["# ExpHub configuration (Local-First Experience & Guidance Engine)"]
    if not include_repo_fields:
        lines.append("# Repository layout & lint rules are synced from `<repo_path>/.exphub/repo.toml`.")
    lines.extend(
        [
            f'repo_path = "{_toml_escape(config.repo_path)}"',
            f'db_path = "{_toml_escape(config.db_path)}"',
            *(
                [f'guidance_path = "{_toml_escape(config.guidance_path)}"']
                if config.guidance_path.strip()
                else []
            ),
        ]
    )
    if include_repo_fields:
        lines.extend(
            [
                f'experience_root = "{_toml_escape(config.clean_experience_root())}"',
                f'template_root = "{_toml_escape(config.clean_template_root())}"',
                f"experience_categories_enabled = {'true' if config.experience_categories_enabled else 'false'}",
                f"template_categories_enabled = {'true' if config.template_categories_enabled else 'false'}",
                f"experience_dirs = {_toml_list(config.experience_dirs)}",
                f"template_dirs = {_toml_list(config.template_dirs)}",
                f"meta_files = {_toml_list(config.meta_files)}",
                *(f"{key} = {_toml_list(getattr(config, key))}" for key in IGNORE_KEYS),
            ]
        )

    lines.extend(
        [
            "",
            "[embedder]",
            f'mode = "{config.embedder.mode}"',
            f"fallback_to_fts = {'true' if config.embedder.fallback_to_fts else 'false'}",
            "",
            "[embedder.local]",
            f'model_name = "{_toml_escape(config.embedder.local.model_name)}"',
            f"idle_ttl_seconds = {config.embedder.local.idle_ttl_seconds}",
        ]
    )
    if config.embedder.local.cache_dir:
        lines.append(f'cache_dir = "{_toml_escape(config.embedder.local.cache_dir)}"')
    lines.extend(
        [
            "",
            "[embedder.api]",
            f'base_url = "{_toml_escape(config.embedder.api.base_url)}"',
            f'model = "{_toml_escape(config.embedder.api.model)}"',
            f'api_key_env = "{_toml_escape(config.embedder.api.api_key_env)}"',
            f"timeout_seconds = {config.embedder.api.timeout_seconds}",
            "",
            "[watcher]",
            f"enabled = {'true' if config.watcher.enabled else 'false'}",
            f"poll_interval_seconds = {config.watcher.poll_interval_seconds}",
            f"debounce_seconds = {config.watcher.debounce_seconds}",
        ]
    )

    if config.retrieval != RetrievalConfig():
        lines.extend(
            [
                "",
                "[retrieval]",
                f'chunk_strategy = "{config.retrieval.chunk_strategy}"',
                f"short_doc_threshold = {config.retrieval.short_doc_threshold}",
                f"max_chunk_chars = {config.retrieval.max_chunk_chars}",
                f"min_chunk_chars = {config.retrieval.min_chunk_chars}",
                f"chunk_overlap_chars = {config.retrieval.chunk_overlap_chars}",
                f"min_vector_similarity = {config.retrieval.min_vector_similarity}",
            ]
        )

    if include_repo_fields:
        lines.extend(_serialize_lint_section(config.lint))

    lines.append("")
    return "\n".join(lines)


def save_repo_config(config: ExpHubConfig) -> Path:
    """Persist portable repository layout and lint rules to `<repo>/.exphub/repo.toml`."""
    target = config.resolved_repo_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(serialize_repo_config_toml(config), encoding="utf-8")
    return target


def _has_explicit_repo_settings(config: ExpHubConfig) -> bool:
    """Return True when the repo defines directory rules, custom meta files, or any lint configuration."""
    if config.clean_experience_root() or config.clean_template_root():
        return True
    if config.experience_dirs or config.template_dirs:
        return True
    if config.meta_files != list(DEFAULT_META_FILES):
        return True
    if (
        tuple(config.ignored_dirs) != DEFAULT_IGNORED_DIRS
        or tuple(config.ignored_dir_paths) != DEFAULT_IGNORED_DIR_PATHS
        or config.ignored_files
    ):
        return True
    if (
        config.lint.preset != "none"
        or config.lint.overrides
        or config.lint.removed_rules
        or config.lint.custom_rules
    ):
        return True
    return False


def save_config(config: ExpHubConfig, config_path: Path | None = None) -> Path:
    """Persist configuration using the fixed two-bucket model with lazy `.exphub/repo.toml` creation.

    - Machine settings (`repo_path`, `db_path`, `embedder`, `watcher`) always live in `config_path`.
    - Repository settings (directory rules & `[lint]`) live in `<repo>/.exphub/repo.toml`, created
      lazily once any directory rule or lint rule is configured (zero-intrusion on unconfigured repos).
    """
    target = normalize_path(config_path) if config_path else default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    repo_cfg_path: Path | None = None
    if config.repo_path.strip():
        candidate = config.resolved_repo_path()
        if candidate.exists() and candidate.is_dir():
            repo_cfg_path = default_repo_config_path(candidate)

    if repo_cfg_path is not None and (repo_cfg_path.exists() or _has_explicit_repo_settings(config)):
        save_repo_config(config)
        target.write_text(serialize_config_toml(config, include_repo_fields=False), encoding="utf-8")
        return target

    target.write_text(serialize_config_toml(config, include_repo_fields=True), encoding="utf-8")
    return target


def stored_ignore_rules(raw: dict[str, Any] | None) -> dict[str, Any]:
    """首次接入沿用模型默认值，旧配置缺少目录路径字段时保留原有扫描行为。"""
    if raw is None:
        return {}
    rules = {key: raw[key] for key in IGNORE_KEYS if key in raw}
    rules.setdefault("ignored_dir_paths", [])
    return rules


def onboarding_ignore_rules(
    repo_root: Path, repo_raw: dict[str, Any] | None, config_path: Path | None
) -> dict[str, Any]:
    """重新接入尚无 repo.toml 的仓库时，仅继承同一仓库的本机配置。"""
    if repo_raw is None:
        local_path = normalize_path(config_path) if config_path else default_config_path()
        if local_path.is_file():
            local = tomllib.loads(local_path.read_text(encoding="utf-8-sig"))
            if local.get("repo_path") and normalize_path(local["repo_path"]) == repo_root:
                return stored_ignore_rules(local)
    return stored_ignore_rules(repo_raw)


def load_config(config_path: Path | None = None) -> ExpHubConfig:
    """Load ExpHubConfig from local TOML, overlaying `<repo>/.exphub/repo.toml` when present."""
    target = normalize_path(config_path) if config_path else default_config_path()
    if not target.exists():
        return ExpHubConfig()
    raw = tomllib.loads(target.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        return ExpHubConfig()

    merged = dict(raw)
    repo_str = str(merged.get("repo_path", "")).strip()
    if repo_str:
        repo_root = normalize_path(repo_str)
        repo_raw = load_repo_config_raw(repo_root) if repo_root.is_dir() else None
        if repo_raw is not None:
            merged.update({key: repo_raw[key] for key in _REPO_CONFIG_KEYS if key in repo_raw})
        merged.update(stored_ignore_rules(repo_raw if repo_raw is not None else raw))

    return ExpHubConfig.model_validate(merged)
