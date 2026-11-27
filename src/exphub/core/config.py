"""Configuration management for ExpHub with layout auto-detection and dynamic lint rules."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

EmbedderMode = Literal["none", "local", "api"]
SchemaProfile = Literal["generic", "zh-natural"]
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


@dataclass(frozen=True)
class DetectedRepoLayout:
    """Repository directory layout and recommended schema/lint profile inferred on init."""

    experience_root: str
    template_root: str
    experience_dirs: list[str]
    template_dirs: list[str]
    meta_files: list[str]
    schema_profile: SchemaProfile
    lint_preset: LintPreset
    reason: str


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


def detect_repository_layout(repo_root: Path) -> DetectedRepoLayout:
    """Auto-detect canonical roots or auxiliary dirs, root meta files, and schema profile."""
    root = normalize_path(repo_root)
    existing_dirs = {p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")}
    existing_root_files = {p.name for p in root.iterdir() if p.is_file()}

    detected_templates = [name for name in _KNOWN_TEMPLATE_DIRS if name in existing_dirs]
    template_root = detected_templates[0] if len(detected_templates) == 1 else ""
    template_dirs = [] if len(detected_templates) <= 1 else detected_templates

    detected_meta = list(DEFAULT_META_FILES)
    for zh_meta in _ZH_META_CANDIDATES:
        if zh_meta in existing_root_files and zh_meta not in detected_meta:
            detected_meta.append(zh_meta)

    if "经验" in existing_dirs:
        return DetectedRepoLayout(
            experience_root="经验",
            template_root=template_root,
            experience_dirs=[],
            template_dirs=template_dirs,
            meta_files=detected_meta,
            schema_profile="zh-natural",
            lint_preset="zh-k-rules",
            reason="Detected Chinese canonical experience directory (`经验/`).",
        )

    matched_exp = [name for name in _KNOWN_EXPERIENCE_DIRS if name in existing_dirs]
    if len(matched_exp) == 1:
        return DetectedRepoLayout(
            experience_root=matched_exp[0],
            template_root=template_root,
            experience_dirs=[],
            template_dirs=template_dirs,
            meta_files=detected_meta,
            schema_profile="generic",
            lint_preset="generic",
            reason=f"Detected standard canonical experience directory (`{matched_exp[0]}/`).",
        )
    if len(matched_exp) > 1:
        return DetectedRepoLayout(
            experience_root="",
            template_root=template_root,
            experience_dirs=matched_exp,
            template_dirs=template_dirs,
            meta_files=detected_meta,
            schema_profile="generic",
            lint_preset="generic",
            reason=f"Detected multiple experience directories ({', '.join(matched_exp)}); configured as auxiliary tagging dirs.",
        )

    return DetectedRepoLayout(
        experience_root="",
        template_root=template_root,
        experience_dirs=[],
        template_dirs=template_dirs,
        meta_files=detected_meta,
        schema_profile="generic",
        lint_preset="generic",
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
    """Dynamic per-rule override allowing users to enable/disable or tune any built-in rule."""

    enabled: bool | None = None
    severity: LintSeverity | None = None
    code: str | None = None
    threshold: float | None = Field(default=None, gt=0.0, le=1.0)


class CustomLintRuleConfig(BaseModel):
    """Declarative user-defined lint rule added or removed freely via config.toml."""

    id: str
    code: str = ""
    severity: LintSeverity = "warning"
    enabled: bool = True
    applies_to: list[str] = Field(default_factory=lambda: ["experience"])
    kind: CustomRuleKind
    pattern: str
    message: str


class LintConfig(BaseModel):
    """Configurable dynamic lint engine settings."""

    preset: LintPreset = Field(
        default="generic",
        description="Base preset: 'generic', 'zh-k-rules', or 'none' (fully manual).",
    )
    overrides: dict[str, LintRuleOverride] = Field(
        default_factory=dict,
        description="Per-rule overrides keyed by built-in rule id.",
    )
    custom_rules: list[CustomLintRuleConfig] = Field(
        default_factory=list,
        description="Dynamically added declarative custom rules.",
    )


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
    """Top-level configuration for ExpHub."""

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
    schema_profile: SchemaProfile = Field(
        default="generic",
        description="Document style profile: 'generic' (Frontmatter-friendly) or 'zh-natural'.",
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
        default_factory=lambda: [".git", ".exphub", ".obsidian", "node_modules", ".venv"],
        description="Directory names skipped during repository scanning.",
    )
    embedder: EmbedderConfig = Field(default_factory=EmbedderConfig)
    lint: LintConfig = Field(default_factory=LintConfig)
    watcher: WatcherConfig = Field(default_factory=WatcherConfig)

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


def serialize_config_toml(config: ExpHubConfig) -> str:
    """Serialize ExpHubConfig into clean, human-editable TOML."""
    lines = [
        "# ExpHub configuration (Local-First Experience & Guidance Engine)",
        f'repo_path = "{_toml_escape(config.repo_path)}"',
        f'db_path = "{_toml_escape(config.db_path)}"',
        *(
            [f'guidance_path = "{_toml_escape(config.guidance_path)}"']
            if config.guidance_path.strip()
            else []
        ),
        f'schema_profile = "{config.schema_profile}"',
        f'experience_root = "{_toml_escape(config.clean_experience_root())}"',
        f'template_root = "{_toml_escape(config.clean_template_root())}"',
        f"experience_categories_enabled = {'true' if config.experience_categories_enabled else 'false'}",
        f"template_categories_enabled = {'true' if config.template_categories_enabled else 'false'}",
        f"experience_dirs = {_toml_list(config.experience_dirs)}",
        f"template_dirs = {_toml_list(config.template_dirs)}",
        f"meta_files = {_toml_list(config.meta_files)}",
        f"ignored_dirs = {_toml_list(config.ignored_dirs)}",
        "",
        "[embedder]",
        f'mode = "{config.embedder.mode}"',
        f"fallback_to_fts = {'true' if config.embedder.fallback_to_fts else 'false'}",
        "",
        "[embedder.local]",
        f'model_name = "{_toml_escape(config.embedder.local.model_name)}"',
        f"idle_ttl_seconds = {config.embedder.local.idle_ttl_seconds}",
    ]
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
            "",
            "[lint]",
            f'preset = "{config.lint.preset}"',
        ]
    )

    for rule_id, override in sorted(config.lint.overrides.items()):
        lines.append("")
        lines.append(f"[lint.overrides.{_toml_key(rule_id)}]")
        if override.enabled is not None:
            lines.append(f"enabled = {'true' if override.enabled else 'false'}")
        if override.severity is not None:
            lines.append(f'severity = "{override.severity}"')
        if override.code is not None:
            lines.append(f'code = "{_toml_escape(override.code)}"')
        if override.threshold is not None:
            lines.append(f"threshold = {override.threshold}")

    for rule in config.lint.custom_rules:
        lines.extend(
            [
                "",
                "[[lint.custom_rules]]",
                f'id = "{_toml_escape(rule.id)}"',
                f'code = "{_toml_escape(rule.code)}"',
                f'severity = "{rule.severity}"',
                f"enabled = {'true' if rule.enabled else 'false'}",
                f"applies_to = {_toml_list(rule.applies_to)}",
                f'kind = "{rule.kind}"',
                f'pattern = "{_toml_escape(rule.pattern)}"',
                f'message = "{_toml_escape(rule.message)}"',
            ]
        )

    lines.append("")
    return "\n".join(lines)


def save_config(config: ExpHubConfig, config_path: Path | None = None) -> Path:
    """Persist configuration to disk using UTF-8 encoding."""
    target = normalize_path(config_path) if config_path else default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(serialize_config_toml(config), encoding="utf-8")
    return target


def load_config(config_path: Path | None = None) -> ExpHubConfig:
    """Load ExpHubConfig from TOML, or return defaults if no file exists yet."""
    target = normalize_path(config_path) if config_path else default_config_path()
    if not target.exists():
        return ExpHubConfig()
    raw = tomllib.loads(target.read_text(encoding="utf-8"))
    return ExpHubConfig.model_validate(raw)
