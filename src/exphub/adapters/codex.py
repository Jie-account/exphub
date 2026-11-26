"""Codex harness adapter (AGENTS.md rule compilation + TOML MCP config)."""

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


def _toml_escape(value: str) -> str:
    return value.replace("\\", "/").replace('"', '\\"')


class CodexAdapter(HarnessAdapter):
    """Adapter for OpenAI Codex (AGENTS.md + ~/.codex/config.toml MCP server block)."""

    @property
    def name(self) -> str:
        return "codex"

    def detect(self, project_dir: Path) -> bool:
        root = project_dir.resolve()
        return (root / "AGENTS.md").exists() or (root / ".codex").exists()

    def compile_rules(
        self,
        guidance_items: list[GuidanceItem],
        project_dir: Path,
    ) -> list[GeneratedFile]:
        target_path = project_dir.resolve() / "AGENTS.md"
        existing = target_path.read_text(encoding="utf-8") if target_path.exists() else None
        selected = sorted(
            filter_guidance_for_harness(guidance_items, self.name),
            key=lambda item: (item.priority, item.item_id),
        )

        rules_part = [item for item in selected if item.category != "workflow"]
        workflow_part = [item for item in selected if item.category == "workflow"]

        lines = ["## ExpHub Local Experience & Personal Guidance (Managed)"]
        if rules_part:
            lines.extend(["", "### Personal Guidance Rules", ""])
            for item in rules_part:
                lines.append(f"- **{item.title}** (`{item.item_id}`): {item.body}")
        if workflow_part:
            lines.extend(["", "### ExpHub Workflow Directives", ""])
            for item in workflow_part:
                lines.append(f"- **{item.title}** (`{item.item_id}`): {item.body}")
        if not rules_part and not workflow_part:
            lines.extend(["", "_No active ExpHub guidance items configured for Codex._"])

        managed_body = "\n".join(lines)

        merged = merge_managed_block(
            existing,
            managed_body,
            header_if_new="# Project Agent Instructions (Codex)",
        )
        return [
            GeneratedFile(
                target_path=target_path,
                content=merged,
                description="Idempotent ExpHub managed section in Codex AGENTS.md",
            )
        ]

    def generate_mcp_config(self, command: str, args: list[str]) -> dict[str, Any]:
        final_args = _with_default_harness(args, self.name)
        return {
            "mcp_servers": {
                "exphub": {
                    "command": command.replace("\\", "/"),
                    "args": [arg.replace("\\", "/") for arg in final_args],
                    "env": {"PYTHONUTF8": "1"},
                }
            }
        }

    def format_mcp_config(self, command: str, args: list[str]) -> str:
        cfg = self.generate_mcp_config(command, args)["mcp_servers"]["exphub"]
        args_toml = ", ".join(f'"{_toml_escape(str(a))}"' for a in cfg["args"])
        lines = [
            "[mcp_servers.exphub]",
            f'command = "{_toml_escape(str(cfg["command"]))}"',
            f"args = [{args_toml}]",
            "",
            "[mcp_servers.exphub.env]",
            'PYTHONUTF8 = "1"',
        ]
        return "\n".join(lines)
