"""Antigravity harness adapter (rules/ for always-on guidance + skills/ for on-demand workflow)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from exphub.adapters.base import (
    GeneratedFile,
    GuidanceItem,
    HarnessAdapter,
    filter_guidance_for_harness,
    merge_managed_block,
)


def _with_default_harness(args: list[str], harness_name: str) -> list[str]:
    if "--default-harness" in args or "-H" in args:
        return list(args)
    return [*args, "--default-harness", harness_name]


class AntigravityAdapter(HarnessAdapter):
    """Adapter for Google Antigravity splitting always-on rules from on-demand skill workflows."""

    @property
    def name(self) -> str:
        return "antigravity"

    def detect(self, project_dir: Path) -> bool:
        root = project_dir.resolve()
        return (
            (root / ".agent").exists()
            or (root / ".agents").exists()
            or (root / ".gemini").exists()
        )

    @staticmethod
    def _customization_root(target_dir: Path) -> Path:
        """Resolve customization root: `~/.gemini/config` directly uses `rules/` & `skills/`; projects use `.agent/`."""
        root = target_dir.resolve()
        if root.name in (".agent", ".agents") or (root.parent.name == ".gemini" and root.name == "config"):
            return root
        return root / ".agent"

    def compile_rules(
        self,
        guidance_items: list[GuidanceItem],
        project_dir: Path,
    ) -> list[GeneratedFile]:
        base_dir = self._customization_root(project_dir)
        is_direct_root = base_dir == project_dir.resolve()
        prefix_label = "" if is_direct_root else ".agent/"
        selected = sorted(
            filter_guidance_for_harness(guidance_items, self.name),
            key=lambda item: (item.priority, item.item_id),
        )
        always_on_rules = [item for item in selected if item.category != "workflow"]
        workflow_items = [item for item in selected if item.category == "workflow"]

        generated: list[GeneratedFile] = []

        # 1. On-demand Skill: ExpHub MCP usage & curation workflow
        skill_path = base_dir / "skills" / "exphub" / "SKILL.md"
        existing_skill = skill_path.read_text(encoding="utf-8") if skill_path.exists() else None
        skill_lines = ["## ExpHub Progressive-Disclosure Workflow", ""]
        if workflow_items:
            for idx, item in enumerate(workflow_items, start=1):
                skill_lines.append(f"{idx}. **{item.title}** (`{item.item_id}`): {item.body}")
        else:
            skill_lines.append("_No active workflow directives configured._")

        skill_header = (
            "---\n"
            "name: exphub\n"
            "description: Query, curate, and validate the user's local Git + Markdown experience base via ExpHub MCP.\n"
            "---\n\n"
            "# ExpHub Local Experience Skill"
        )
        generated.append(
            GeneratedFile(
                target_path=skill_path,
                content=merge_managed_block(existing_skill, "\n".join(skill_lines), header_if_new=skill_header),
                description=f"On-demand Antigravity skill ({prefix_label}skills/exphub/SKILL.md)",
            )
        )

        # 2. Always-on Rules: personal guidance & style constraints
        if always_on_rules:
            rules_path = base_dir / "rules" / "exphub-guidance.md"
            existing_rules = rules_path.read_text(encoding="utf-8") if rules_path.exists() else None
            rule_lines = ["## Personal Guidance Rules (Managed by ExpHub)", ""]
            for item in always_on_rules:
                rule_lines.append(f"- **{item.title}** (`{item.item_id}`): {item.body}")

            rules_header = (
                "---\n"
                "trigger: always_on\n"
                "description: Personal engineering and collaboration guidance compiled from ExpHub guidance.toml.\n"
                "---\n\n"
                "# ExpHub Personal Guidance Rules"
            )
            generated.append(
                GeneratedFile(
                    target_path=rules_path,
                    content=merge_managed_block(existing_rules, "\n".join(rule_lines), header_if_new=rules_header),
                    description=f"Always-on Antigravity personal rules ({prefix_label}rules/exphub-guidance.md)",
                )
            )

        return generated

    def generate_mcp_config(self, command: str, args: list[str]) -> dict[str, Any]:
        final_args = _with_default_harness(args, self.name)
        return {
            "mcpServers": {
                "exphub": {
                    "command": command.replace("\\", "/"),
                    "args": [arg.replace("\\", "/") for arg in final_args],
                    "env": {"PYTHONUTF8": "1"},
                }
            }
        }
