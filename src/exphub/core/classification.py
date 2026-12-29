"""Repository-local document classification manifest (`<repo>/.exphub/classification.toml`).

Provides a Git-tracked, zero-intrusion persistence layer for explicit document
kind/category assignments without modifying original Markdown files.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Literal

AssignableDocKind = Literal["experience", "template", "meta"]
ASSIGNABLE_DOC_KINDS: tuple[str, ...] = ("experience", "template", "meta")


@dataclass(frozen=True)
class ClassificationOverride:
    """Explicit classification assignment stored in `<repo>/.exphub/classification.toml`."""

    doc_id: str
    kind: AssignableDocKind
    category: str | None = None
    note: str = ""


def normalize_doc_id(doc_id: str) -> str:
    """Normalize a repository-relative document identifier to POSIX forward slashes."""
    cleaned = doc_id.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def default_classification_path(repo_root: Path) -> Path:
    """Return `<repo_root>/.exphub/classification.toml`."""
    return repo_root.resolve() / ".exphub" / "classification.toml"


def _toml_escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "")
        .replace("\n", "\\n")
    )


def load_classification_manifest(repo_root: Path) -> dict[str, ClassificationOverride]:
    """Load explicit classification overrides from `<repo>/.exphub/classification.toml`."""
    target = default_classification_path(repo_root)
    if not target.exists():
        return {}
    raw = tomllib.loads(target.read_text(encoding="utf-8"))
    docs_table = raw.get("documents")
    if not isinstance(docs_table, dict):
        return {}

    overrides: dict[str, ClassificationOverride] = {}
    for raw_key, entry in docs_table.items():
        if not isinstance(entry, dict):
            continue
        doc_id = normalize_doc_id(str(raw_key))
        if not doc_id:
            continue
        raw_kind = str(entry.get("kind", "")).strip().lower()
        if raw_kind == "index":
            raw_kind = "meta"
        if raw_kind not in ASSIGNABLE_DOC_KINDS:
            continue
        raw_cat = entry.get("category")
        category = str(raw_cat).strip() if isinstance(raw_cat, str) and raw_cat.strip() else None
        raw_note = entry.get("note")
        note = str(raw_note).strip() if isinstance(raw_note, str) else ""
        overrides[doc_id] = ClassificationOverride(
            doc_id=doc_id,
            kind=raw_kind,  # type: ignore[arg-type]
            category=category,
            note=note,
        )
    return overrides


def serialize_classification_toml(overrides: dict[str, ClassificationOverride]) -> str:
    """Serialize classification overrides into clean, human-editable UTF-8 TOML."""
    lines = [
        "# ExpHub repository document classification manifest",
        "# Tracks explicit kind/category assignments without modifying Markdown files.",
        "version = 1",
    ]
    for doc_id in sorted(overrides):
        item = overrides[doc_id]
        lines.append("")
        lines.append(f'[documents."{_toml_escape(doc_id)}"]')
        lines.append(f'kind = "{item.kind}"')
        if item.category:
            lines.append(f'category = "{_toml_escape(item.category)}"')
        if item.note:
            lines.append(f'note = "{_toml_escape(item.note)}"')
    lines.append("")
    return "\n".join(lines)


def save_classification_manifest(
    repo_root: Path,
    overrides: dict[str, ClassificationOverride],
) -> Path:
    """Persist classification overrides to `<repo>/.exphub/classification.toml` using UTF-8."""
    target = default_classification_path(repo_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(serialize_classification_toml(overrides), encoding="utf-8")
    return target


def find_stale_classifications(
    overrides: dict[str, ClassificationOverride],
    existing_rel_paths: Iterable[str],
    *,
    repo_root: Path | None = None,
) -> list[ClassificationOverride]:
    """未入索引的文档仍可能被忽略，只有原文件已不存在时才允许清理。"""
    existing = {normalize_doc_id(p) for p in existing_rel_paths}
    return [
        overrides[doc_id]
        for doc_id in sorted(overrides)
        if normalize_doc_id(doc_id) not in existing
        and (repo_root is None or not (repo_root / doc_id).is_file())
    ]
