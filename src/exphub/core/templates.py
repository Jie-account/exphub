"""Unified bilingual entry template & schema guidance generator for coding agents."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from exphub.core.config import ExpHubConfig
from exphub.core.linter import resolve_rule_plan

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
    experience_root: str
    experience_dirs: list[str]
    experience_categories_enabled: bool
    active_rule_count: int
    template_markdown: str
    active_rules: list[dict[str, object]]
    workflow_hint: str


def render_entry_template(
    config: ExpHubConfig,
    *,
    profile: str | None = None,
) -> EntryTemplateGuidance:
    """Return the unified Markdown entry template (or `<repo>/.exphub/entry-template.md`) and active lint rules."""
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

    if config.repo_path.strip():
        custom_file = config.resolved_entry_template_path()
        custom_path_str = str(custom_file)
        if custom_file.exists() and custom_file.is_file():
            custom_text = custom_file.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip()
            if custom_text:
                template = custom_text + "\n"
                template_source = "repo-custom"

    exp_root = config.clean_experience_root()
    if exp_root:
        if config.effective_experience_categories_enabled():
            placement_hint = (
                f"2. Place new entries strictly inside `{exp_root}/<category>/` (max 1 subfolder level; "
                f"files placed directly under `{exp_root}/` get category=`root`).\n"
            )
        else:
            placement_hint = f"2. Place new entries strictly inside `{exp_root}/`.\n"
    elif config.experience_dirs:
        placement_hint = f"2. Place new entries under auxiliary directories {config.experience_dirs} (or tag via `classify_documents`).\n"
    else:
        placement_hint = "2. Place new entries anywhere in the repository and tag them via `classify_documents`.\n"

    workflow_hint = (
        "1. First call `search_experiences` to check whether an existing entry covers this problem "
        "(update existing entry instead of creating duplicates).\n"
        f"{placement_hint}"
        "3. Match the repository's existing language (keep only ONE language for headings/labels, do NOT copy bilingual `/` placeholders verbatim).\n"
        "4. Prefer clean natural Markdown without YAML Frontmatter (document kind/category is managed by directory rules or `classification.toml`); "
        "add Frontmatter ONLY if existing entries in this repository consistently use it.\n"
        "5. After saving, call `lint_experience_base` to verify active rules pass."
    )

    return EntryTemplateGuidance(
        template_source=template_source,
        custom_template_path=custom_path_str,
        experience_root=exp_root,
        experience_dirs=list(config.experience_dirs),
        experience_categories_enabled=config.effective_experience_categories_enabled(),
        active_rule_count=len(active_rules),
        template_markdown=template,
        active_rules=active_rules,
        workflow_hint=workflow_hint,
    )


def entry_template_as_dict(
    config: ExpHubConfig,
    *,
    profile: str | None = None,
) -> dict[str, object]:
    return asdict(render_entry_template(config, profile=profile))
