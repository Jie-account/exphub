"""Antigravity harness adapter (.agent/skills/exphub/SKILL.md + JSON MCP config)."""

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
    """Adapter for Google Antigravity (.agent/skills/exphub/SKILL.md + JSON MCP config)."""

    @property
    def name(self) -> str:
        return "antigravity"

    def detect(self, project_dir: Path) -> bool:
        root = project_dir.resolve()
        return (root / ".agent").exists() or (root / ".gemini").exists()

    def compile_rules(
        self,
        guidance_items: list[GuidanceItem],
        project_dir: Path,
    ) -> list[GeneratedFile]:
        target_path = project_dir.resolve() / ".agent" / "skills" / "exphub" / "SKILL.md"
        existing = target_path.read_text(encoding="utf-8") if target_path.exists() else None
        selected = filter_guidance_for_harness(guidance_items, self.name)

        lines = ["## ExpHub Progressive-Disclosure Workflow", ""]
        for idx, item in enumerate(selected, start=1):
            lines.append(f"{idx}. **{item.title}** (`{item.item_id}`): {item.body}")
        managed_body = "\n".join(lines)

        frontmatter_header = (
            "---\n"
            "name: exphub\n"
            "description: Query, curate, and validate the user's local Git + Markdown experience base via ExpHub MCP.\n"
            "---\n\n"
            "# ExpHub Local Experience Skill"
        )
        merged = merge_managed_block(
            existing,
            managed_body,
            header_if_new=frontmatter_header,
        )
        return [
            GeneratedFile(
                target_path=target_path,
                content=merged,
                description="Idempotent ExpHub Antigravity skill (.agent/skills/exphub/SKILL.md)",
            )
        ]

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
