"""Unified bilingual entry template & schema guidance generator for coding agents."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from exphub.core.config import ExpHubConfig
from exphub.core.linter import resolve_rule_plan
from exphub.core.workflow import WorkflowMode, format_workflow_file, get_builtin_workflow_hint, parse_workflow_hint

TemplateSource = Literal["builtin", "repo-custom"]

_UNIFIED_ENTRY_TEMPLATE = """# <Problem-oriented title / 用可独立检索的问题作标题>

<1–3 sentences: core takeaway, decision, and applicability / 首段 1~3 句：直接给出核心认识、结论及适用场景。>

## Diagnosis & Resolution / 怎样判断与处理

1. <Step 1 / 关键排查或判断步骤 1>
2. <Step 2 / 关键排查或判断步骤 2>

## Example & Evidence / 本例的判断与处理

<Brief concrete case: environment/version, symptom, action taken, and verified outcome / 简短真实案例：环境版本、现象、采取的操作及验证结果。>

## Applicability / 来源与适用条件

- Applicability / 适用条件: <Explicit prerequisites, version boundaries, and caveats / 明确生效前提、版本范围与边界。>
- Verification / 验证范围: <Distinguish verified facts from pending assumptions / 区分已验证事实与待验证判断。>

Source / 来源: <Project, issue, commit, or doc link> | Updated / 更新: YYYY-MM-DD
"""


@dataclass(frozen=True)
class EntryTemplateGuidance:
    template_source: TemplateSource
    custom_template_path: str
    workflow_hint_source: TemplateSource
    custom_workflow_hint_path: str
    experience_root: str
    experience_dirs: list[str]
    experience_categories_enabled: bool
    active_rule_count: int
    template_markdown: str
    active_rules: list[dict[str, object]]
    workflow_hint: str
    workflow_hint_mode: WorkflowMode
    custom_workflow_hint: str

    def as_dict(self) -> dict[str, object]:
        """Agent 仅接收最终指引，编辑器单独读取仓库原文。"""
        payload = asdict(self)
        del payload["custom_workflow_hint"]
        return payload


def render_entry_template(
    config: ExpHubConfig,
    *,
    profile: str | None = None,
) -> EntryTemplateGuidance:
    """Return the unified Markdown entry template, workflow guidance, and active lint rules."""
    _ = profile  # Accepted silently for backward compatibility with older callers
    all_specs, _ = resolve_rule_plan(config)
    active_rules = [
        {
            "rule_id": spec.rule_id,
            "severity": spec.severity,
            "source": spec.source,
            "description": spec.description,
        }
        for spec in all_specs
        if spec.enabled
    ]

    template_source: TemplateSource = "builtin"
    custom_path_str = ""
    template = _UNIFIED_ENTRY_TEMPLATE

    workflow_hint_mode: WorkflowMode = "builtin"
    custom_workflow_hint = ""
    custom_workflow_path_str = ""
    workflow_hint = get_builtin_workflow_hint(config)

    if config.repo_path.strip():
        custom_file = config.resolved_entry_template_path()
        custom_path_str = str(custom_file)
        if custom_file.exists() and custom_file.is_file():
            custom_text = custom_file.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip()
            if custom_text:
                template = custom_text + "\n"
                template_source = "repo-custom"

        custom_wf_file = config.resolved_workflow_hint_path()
        custom_workflow_path_str = str(custom_wf_file)
        if custom_wf_file.exists() and custom_wf_file.is_file():
            workflow_hint_mode, custom_workflow_hint = parse_workflow_hint(
                custom_wf_file.read_text(encoding="utf-8-sig")
            )
            if workflow_hint_mode == "replace":
                workflow_hint = custom_workflow_hint
            elif workflow_hint_mode == "extend":
                workflow_hint += "\n\n## 仓库个性化规则\n\n" + custom_workflow_hint

    exp_root = config.clean_experience_root()

    return EntryTemplateGuidance(
        template_source=template_source,
        custom_template_path=custom_path_str,
        workflow_hint_source="builtin" if workflow_hint_mode == "builtin" else "repo-custom",
        workflow_hint_mode=workflow_hint_mode,
        custom_workflow_hint=custom_workflow_hint,
        custom_workflow_hint_path=custom_workflow_path_str,
        experience_root=exp_root,
        experience_dirs=list(config.experience_dirs),
        experience_categories_enabled=config.effective_experience_categories_enabled(),
        active_rule_count=len(active_rules),
        template_markdown=template,
        active_rules=active_rules,
        workflow_hint=workflow_hint,
    )


def get_builtin_entry_template() -> str:
    """返回 ExpHub 内置默认的中英兼容经验条目 Markdown 模板。"""
    return _UNIFIED_ENTRY_TEMPLATE


def _resolve_repo_managed_file_target(config: ExpHubConfig, target_path: Path, label: str) -> Path:
    """校验仓库配置并确保受控文件位于 `<repo>/.exphub/` 边界内。"""
    if not config.repo_path.strip():
        raise ValueError("尚未配置经验库目录 (repo_path)，请先在设置中接入本地仓库。")
    repo_root = config.resolved_repo_path()
    if not repo_root.exists() or not repo_root.is_dir():
        raise ValueError(f"经验库目录不存在或不可访问：{repo_root}")
    target = target_path.resolve()
    if not target.is_relative_to(repo_root.resolve()):
        raise ValueError(f"目标{label}路径越界，已拒绝访问。")
    return target


def _resolve_repo_entry_template_target(config: ExpHubConfig) -> Path:
    """校验仓库配置并返回受控路径 `<repo>/.exphub/entry-template.md`。"""
    return _resolve_repo_managed_file_target(config, config.resolved_entry_template_path(), "模板")


def _resolve_repo_workflow_hint_target(config: ExpHubConfig) -> Path:
    """校验仓库配置并返回受控路径 `<repo>/.exphub/workflow-hint.md`。"""
    return _resolve_repo_managed_file_target(config, config.resolved_workflow_hint_path(), "维护指引")


def save_custom_entry_template(config: ExpHubConfig, content: str) -> Path:
    """将自定义经验条目模板以 UTF-8 与 LF 换行保存至 `<repo>/.exphub/entry-template.md`。"""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise ValueError("模板正文不能为空；如需使用系统默认模板，请点击「恢复内置默认」。")
    target = _resolve_repo_entry_template_target(config)
    if target.exists() and not target.is_file():
        raise ValueError(f"目标路径不是普通文件，无法写入：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(normalized + "\n", encoding="utf-8", newline="\n")
    return target


def reset_custom_entry_template(config: ExpHubConfig) -> tuple[Path, bool]:
    """删除仓库自定义模板 `<repo>/.exphub/entry-template.md` 以恢复内置默认模板。"""
    target = _resolve_repo_entry_template_target(config)
    if not target.exists():
        return target, False
    if not target.is_file():
        raise ValueError(f"目标路径不是普通文件，无法移除：{target}")
    target.unlink()
    return target, True


def save_custom_workflow_hint(config: ExpHubConfig, content: str, *, mode: str = "replace") -> Path:
    """将自定义维护指引以 UTF-8 与 LF 换行保存至 `<repo>/.exphub/workflow-hint.md`。"""
    normalized = format_workflow_file(content, mode)
    target = _resolve_repo_workflow_hint_target(config)
    if target.exists() and not target.is_file():
        raise ValueError(f"目标路径不是普通文件，无法写入：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(normalized, encoding="utf-8", newline="\n")
    return target


def reset_custom_workflow_hint(config: ExpHubConfig) -> tuple[Path, bool]:
    """删除仓库自定义维护指引 `<repo>/.exphub/workflow-hint.md` 以恢复内置默认指引。"""
    target = _resolve_repo_workflow_hint_target(config)
    if not target.exists():
        return target, False
    if not target.is_file():
        raise ValueError(f"目标路径不是普通文件，无法移除：{target}")
    target.unlink()
    return target, True


def entry_template_as_dict(
    config: ExpHubConfig,
    *,
    profile: str | None = None,
) -> dict[str, object]:
    return render_entry_template(config, profile=profile).as_dict()
