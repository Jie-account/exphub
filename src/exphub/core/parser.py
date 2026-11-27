"""Dual-track Markdown parser: explicit Frontmatter first, bilingual heuristics fallback."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal

from exphub.core.config import ExpHubConfig, to_posix_relpath

DocKind = Literal["experience", "template", "meta"]
LinkKind = Literal["internal", "external_url", "external_path", "anchor"]

_VALID_DOC_KINDS: set[str] = {"experience", "template", "meta"}
_INDEX_FILENAMES = {"readme.md", "index.md"}


def is_navigation_file(rel_path: str) -> bool:
    """Return True if the document filename is a conventional navigation page (`README.md` / `index.md`)."""
    filename = rel_path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return filename in _INDEX_FILENAMES

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)
_H1_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
# Matches [text](<target>) or [text](target), excluding images ![alt](...)
_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\((?:<([^>]+)>|([^)\s]+))(?:\s+\"[^\"]*\")?\)")
_WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")
_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://")
_SOURCE_LINE_RE = re.compile(
    r"^(?:更新|来源|updated|last\s+updated|source|reference|references)[：:].+$",
    re.MULTILINE | re.IGNORECASE,
)
_CONDITION_HEADING_KEYWORDS = (
    # Chinese conventions (applicability/scope only; exclude pure reference link lists)
    "适用条件",
    "来源与适用条件",
    "验证范围",
    "适用范围",
    "前提与边界",
    # English conventions (matched case-insensitively)
    "applicability",
    "conditions",
    "when to use",
    "scope",
    "prerequisites",
    "caveats",
    "limitations",
)
_CONDITION_BODY_CUES = (
    "该条经验针对",
    "适用于",
    "适用条件",
    "验证范围",
    "applies to",
    "applicable when",
    "verified on",
    "scope:",
)


@dataclass(frozen=True)
class ParsedLink:
    """A Markdown hyperlink extracted from a document."""

    raw_target: str
    target_kind: LinkKind
    resolved_rel_path: str | None
    is_valid: bool


@dataclass(frozen=True)
class ParsedDocument:
    """Structured representation of a Markdown file in any compatible repository."""

    doc_id: str
    rel_path: str
    title: str
    doc_kind: DocKind
    category: str
    summary: str
    conditions: str
    source_line: str
    verification_status: str
    tags: list[str]
    content: str
    content_hash: str
    mtime: float
    links: list[ParsedLink] = field(default_factory=list)


def compute_content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _parse_frontmatter(text: str) -> tuple[dict[str, str | list[str]], str]:
    """Parse lightweight YAML frontmatter (scalars, inline lists, and multiline lists)."""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text

    raw_block = match.group(1)
    body = text[match.end() :]
    meta: dict[str, str | list[str]] = {}
    current_list_key: str | None = None

    for line in raw_block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        if current_list_key is not None and stripped.startswith("- "):
            item = stripped[2:].strip().strip("\"'")
            existing = meta.get(current_list_key)
            if isinstance(existing, list) and item:
                existing.append(item)
            continue

        current_list_key = None
        if ":" not in stripped:
            continue

        key, value = stripped.split(":", 1)
        key = key.strip().lower()
        value = value.strip()

        if not value:
            meta[key] = []
            current_list_key = key
        elif value.startswith("[") and value.endswith("]"):
            items = [
                item.strip().strip("\"'")
                for item in value[1:-1].split(",")
                if item.strip()
            ]
            meta[key] = items
        else:
            meta[key] = value.strip("\"'")

    return meta, body


def _meta_str(meta: dict[str, str | list[str]], *keys: str) -> str:
    for key in keys:
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, list):
            joined = "; ".join(item.strip() for item in val if item.strip())
            if joined:
                return joined
    return ""


def _path_under_dir(rel_path: str, folder: str) -> bool:
    normalized = folder.strip().strip("/")
    if normalized in ("", "."):
        return True
    return rel_path == normalized or rel_path.startswith(normalized + "/")


def _classify_document(
    rel_path: str,
    config: ExpHubConfig,
    meta: dict[str, str | list[str]],
) -> tuple[DocKind, str]:
    parts = rel_path.split("/")
    filename = parts[-1].lower()

    # Infer default category from path structure
    default_category = "general"
    if len(parts) >= 2:
        first_dir = parts[0]
        if first_dir in config.experience_dirs and first_dir != ".":
            default_category = parts[1] if len(parts) >= 3 else first_dir
        else:
            default_category = first_dir

    explicit_category = _meta_str(meta, "category")
    explicit_kind = _meta_str(meta, "kind", "doc_kind").lower()
    if explicit_kind == "index":
        # Smooth backward compatibility for external repos declaring legacy `kind: index`
        explicit_kind = "meta"
    if explicit_kind in _VALID_DOC_KINDS:
        return explicit_kind, (explicit_category or default_category)  # type: ignore[return-value]

    if filename in _INDEX_FILENAMES:
        cat = explicit_category or (parts[1] if len(parts) >= 3 and parts[0] in config.experience_dirs else (parts[0] if len(parts) > 1 else "root"))
        return "meta", cat

    if any(_path_under_dir(rel_path, tdir) for tdir in config.template_dirs if tdir not in ("", ".")):
        return "template", (explicit_category or parts[0])

    root_meta_names = {name.strip().lower() for name in config.meta_files if name.strip()}
    if len(parts) == 1 and filename in root_meta_names:
        return "meta", (explicit_category or "root")

    if any(_path_under_dir(rel_path, edir) for edir in config.experience_dirs):
        return "experience", (explicit_category or default_category)

    return "meta", (explicit_category or "root")


def _strip_inline_markdown(text: str) -> str:
    cleaned = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _extract_summary(body: str, max_chars: int = 360) -> str:
    """Extract the opening summary paragraph(s) between H1 and the first H2+ heading."""
    lines = body.splitlines()
    start_idx = 0
    for idx, line in enumerate(lines):
        if line.startswith("# "):
            start_idx = idx + 1
            break

    collected: list[str] = []
    for line in lines[start_idx:]:
        stripped = line.strip()
        if re.match(r"^#{2,6}\s+", stripped):
            break
        if not stripped:
            if collected:
                break
            continue
        if stripped.startswith("|") or stripped.startswith("```"):
            if collected:
                break
            continue
        collected.append(stripped)

    summary = _strip_inline_markdown(" ".join(collected))
    if len(summary) > max_chars:
        return summary[: max_chars - 1].rstrip() + "…"
    return summary


def _extract_sections(body: str) -> list[tuple[str, str]]:
    matches = list(_HEADING_RE.finditer(body))
    sections: list[tuple[str, str]] = []
    for idx, match in enumerate(matches):
        heading = match.group(2).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
        sections.append((heading, body[start:end].strip()))
    return sections


def _extract_conditions(body: str, max_chars: int = 360) -> str:
    sections = _extract_sections(body)
    parts: list[str] = []
    for heading, content in sections:
        heading_lower = heading.lower()
        if any(kw in heading_lower for kw in _CONDITION_HEADING_KEYWORDS):
            snippet = _strip_inline_markdown(content)
            if snippet:
                parts.append(snippet)

    if not parts:
        for line in body.splitlines():
            stripped = line.strip()
            lowered = stripped.lower()
            if any(cue in lowered for cue in _CONDITION_BODY_CUES):
                parts.append(_strip_inline_markdown(stripped))
                break

    combined = " ".join(parts).strip()
    if len(combined) > max_chars:
        return combined[: max_chars - 1].rstrip() + "…"
    return combined


def _extract_source_line(body: str) -> str:
    matches = _SOURCE_LINE_RE.findall(body)
    return matches[-1].strip() if matches else ""


def _infer_verification_status(meta: dict[str, str | list[str]], body: str) -> str:
    explicit = _meta_str(meta, "verification_status", "status")
    if explicit:
        return explicit

    lowered = body.lower()
    has_pending = ("待验证" in body) or bool(re.search(r"\b(unverified|pending|draft|wip)\b", lowered))
    has_verified = (
        ("已验证" in body)
        or ("验证范围" in body)
        or ("测试通过" in body)
        or bool(re.search(r"\b(verified|tested)\b", lowered))
    )
    if has_pending and has_verified:
        return "partially_verified"
    if has_pending:
        return "pending"
    if has_verified:
        return "verified"
    return "unspecified"


def _safe_path_exists(path: Path) -> bool:
    """Check whether a filesystem path exists without crashing on restricted OS paths."""
    try:
        return path.exists()
    except OSError:
        return False


def _extract_links(body: str, file_path: Path, repo_root: Path) -> list[ParsedLink]:
    links: list[ParsedLink] = []
    repo_root_resolved = repo_root.resolve()

    # Strip fenced code blocks to avoid false-positive link extraction
    body_no_code = re.sub(r"```.*?```", "", body, flags=re.DOTALL)

    for match in _LINK_RE.finditer(body_no_code):
        raw_target = (match.group(2) or match.group(3) or "").strip()
        if not raw_target:
            continue

        if raw_target.startswith("#"):
            links.append(ParsedLink(raw_target, "anchor", None, True))
            continue

        if raw_target.startswith(("http://", "https://", "mailto:")) or _URI_SCHEME_RE.match(raw_target):
            links.append(ParsedLink(raw_target, "external_url", None, True))
            continue

        target_without_anchor = raw_target.split("#", 1)[0].strip()
        if _WINDOWS_ABS_RE.match(target_without_anchor) or target_without_anchor.startswith("/"):
            ext_exists = _safe_path_exists(Path(target_without_anchor))
            links.append(ParsedLink(raw_target, "external_path", None, ext_exists))
            continue

        try:
            resolved = (file_path.parent / target_without_anchor).resolve()
        except OSError:
            links.append(ParsedLink(raw_target, "external_path", None, False))
            continue

        try:
            rel = resolved.relative_to(repo_root_resolved).as_posix()
            is_valid = _safe_path_exists(resolved)
            links.append(ParsedLink(raw_target, "internal", rel, is_valid))
        except ValueError:
            links.append(ParsedLink(raw_target, "external_path", None, _safe_path_exists(resolved)))

    return links


def parse_markdown_file(file_path: Path, repo_root: Path, config: ExpHubConfig) -> ParsedDocument:
    """Parse a single Markdown file using Frontmatter-first + bilingual heuristic fallback."""
    resolved_file = file_path.resolve()
    rel_path = to_posix_relpath(resolved_file, repo_root)
    content = resolved_file.read_text(encoding="utf-8")
    content_hash = compute_content_hash(content)
    mtime = resolved_file.stat().st_mtime

    meta, body = _parse_frontmatter(content)
    doc_kind, category = _classify_document(rel_path, config, meta)

    h1_match = _H1_RE.search(body)
    title = _meta_str(meta, "title") or (h1_match.group(1).strip() if h1_match else resolved_file.stem)
    summary = _meta_str(meta, "summary") or _extract_summary(body)
    conditions = _meta_str(meta, "conditions", "applicability", "scope") or _extract_conditions(body)
    source_line = _meta_str(meta, "source", "updated") or _extract_source_line(body)
    verification_status = _infer_verification_status(meta, body)

    tags: list[str] = []
    if category and category not in ("root", "general"):
        tags.append(category)
    meta_tags = meta.get("tags")
    if isinstance(meta_tags, list):
        for tag in meta_tags:
            if tag and tag not in tags:
                tags.append(tag)
    elif isinstance(meta_tags, str) and meta_tags:
        if meta_tags not in tags:
            tags.append(meta_tags)

    links = _extract_links(body, resolved_file, repo_root)

    return ParsedDocument(
        doc_id=rel_path,
        rel_path=rel_path,
        title=title,
        doc_kind=doc_kind,
        category=category,
        summary=summary,
        conditions=conditions,
        source_line=source_line,
        verification_status=verification_status,
        tags=tags,
        content=content,
        content_hash=content_hash,
        mtime=mtime,
        links=links,
    )


def scan_markdown_files(repo_root: Path, config: ExpHubConfig) -> Iterable[Path]:
    """Yield all Markdown files under repo_root, skipping ignored directories."""
    ignored = set(config.ignored_dirs)
    root = repo_root.resolve()
    for path in sorted(root.rglob("*.md")):
        rel_parts = path.relative_to(root).parts[:-1]
        if any(part in ignored for part in rel_parts):
            continue
        yield path
