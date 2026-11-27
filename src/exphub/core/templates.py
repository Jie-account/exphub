"""Entry template & schema guidance generator for coding agents."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from exphub.core.config import ExpHubConfig, SchemaProfile
from exphub.core.linter import resolve_rule_plan

_ZH_NATURAL_TEMPLATE = """# <用可独立检索的问题作标题，例如：Windows 下 XXX 失败时怎样处理>

<首段 1~3 句：直接给出核心认识、结论及适用场景。>

## 怎样判断与处理

1. <关键排查或判断步骤 1>
2. <关键排查或判断步骤 2>

## 本例的判断与处理

<简短真实案例：记录关键环境/版本、现象、采取的操作及验证结果。>

## 来源与适用条件

适用条件：<明确该结论生效的前提、版本范围与边界。>

验证范围：<区分已验证事实与待验证判断。>

更新：YYYY-MM-DD；来源：<项目/任务/文档入口>。
"""

_GENERIC_FRONTMATTER_TEMPLATE = """---
title: <Concise problem-oriented title>
kind: experience
category: <category-name>
summary: <1-2 sentence core takeaway and applicability>
conditions: <OS, framework versions, prerequisites, and scope boundaries>
source: <Project / issue / commit / reference link>
status: verified
tags:
  - <tag-1>
  - <tag-2>
---

# <Concise problem-oriented title>

<Core takeaway and when this guidance applies.>

## Diagnosis & Resolution

1. <Step 1>
2. <Step 2>

## Example & Evidence

<Brief concrete case with versions, observed behavior, and verified outcome.>

## Applicability

<Explicit boundaries, caveats, and what remains unverified.>

Source: <Project / reference> | Updated: YYYY-MM-DD
"""


@dataclass(frozen=True)
class EntryTemplateGuidance:
    profile: SchemaProfile
    experience_root: str
    experience_dirs: list[str]
    experience_categories_enabled: bool
    lint_preset: str
    template_markdown: str
    active_rules: list[dict[str, object]]
    workflow_hint: str


def render_entry_template(
    config: ExpHubConfig,
    *,
    profile: SchemaProfile | None = None,
) -> EntryTemplateGuidance:
    """Return the compliant Markdown template and active lint checklist for the repository."""
    effective_profile: SchemaProfile = profile or config.schema_profile
    all_specs, _ = resolve_rule_plan(config)
    active_rules = [
        {
            "rule_id": spec.rule_id,
            "code": spec.code,
            "severity": spec.severity,
            "source": spec.source,
            "description": spec.description,
        }
        for spec in all_specs
        if spec.enabled
    ]

    template = (
        _ZH_NATURAL_TEMPLATE
        if effective_profile == "zh-natural"
        else _GENERIC_FRONTMATTER_TEMPLATE
    )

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
        "3. If the repository uses README/index pages, add a link in the relevant index.\n"
        "4. After saving, call `lint_experience_base` to verify all active rules pass."
    )

    return EntryTemplateGuidance(
        profile=effective_profile,
        experience_root=exp_root,
        experience_dirs=list(config.experience_dirs),
        experience_categories_enabled=config.effective_experience_categories_enabled(),
        lint_preset=config.lint.preset,
        template_markdown=template,
        active_rules=active_rules,
        workflow_hint=workflow_hint,
    )


def entry_template_as_dict(
    config: ExpHubConfig,
    *,
    profile: SchemaProfile | None = None,
) -> dict[str, object]:
    return asdict(render_entry_template(config, profile=profile))
