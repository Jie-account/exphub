"""Dual-track Markdown parser: explicit Frontmatter first, bilingual heuristics fallback."""

from __future__ import annotations

import hashlib
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal

from exphub.core.classification import ClassificationOverride, load_classification_manifest, normalize_doc_id
from exphub.core.config import ExpHubConfig, to_posix_relpath
from exphub.core.ignore import walk_markdown

DocKind = Literal["experience", "template", "meta", "unclassified"]
ClassificationSource = Literal["canonical_root", "frontmatter", "manifest", "convention", "unclassified"]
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


def extract_headings(text: str, *, max_headings: int = 12, max_level: int = 2) -> list[str]:
    """Extract compact Markdown heading outline (default H1/H2) for progressive disclosure."""
    _, body = _parse_frontmatter(text)
    headings: list[str] = []
    for match in _HEADING_RE.finditer(body):
        level = len(match.group(1))
        if level > max_level:
            continue
        heading = _strip_inline_markdown(match.group(2))
        if heading:
            headings.append(f"{'#' * level} {heading}")
            if len(headings) >= max_headings:
                break
    return headings


def canonical_root_subparts(rel_path: str, root_dir: str) -> list[str] | None:
    """Return path segments relative to `root_dir` if `rel_path` resides inside it, else None."""
    norm_root = root_dir.strip().replace("\\", "/").strip("/")
    if not norm_root or norm_root == ".":
        return None
    norm_rel = normalize_doc_id(rel_path)
    prefix = norm_root + "/"
    if not norm_rel.startswith(prefix):
        return None
    return norm_rel[len(prefix) :].split("/")


def _derive_root_category(sub_parts: list[str], categories_enabled: bool) -> str:
    """Derive 1-level folder category inside a canonical root (`root` when placed directly under root)."""
    if not categories_enabled:
        return ""
    if len(sub_parts) <= 1:
        return "root"
    return sub_parts[0]


def _classify_document(
    rel_path: str,
    config: ExpHubConfig,
    meta: dict[str, str | list[str]],
    classification_overrides: dict[str, ClassificationOverride] | None = None,
) -> tuple[DocKind, str, ClassificationSource, str | None]:
    normalized_rel = normalize_doc_id(rel_path)
    parts = normalized_rel.split("/")
    filename = parts[-1].lower()
    is_nav = filename in _INDEX_FILENAMES

    explicit_kind = _meta_str(meta, "kind", "doc_kind").lower()
    if explicit_kind == "index":
        # Smooth backward compatibility for external repos declaring legacy `kind: index`
        explicit_kind = "meta"
    frontmatter_kind = explicit_kind if explicit_kind in _VALID_DOC_KINDS else None

    exp_root = config.clean_experience_root()
    tpl_root = config.clean_template_root()
    exp_sub = canonical_root_subparts(normalized_rel, exp_root)
    tpl_sub = canonical_root_subparts(normalized_rel, tpl_root)

    # 1. Canonical roots (exclusive, authoritative container; README/index remain navigation exceptions)
    if exp_sub is not None and not is_nav:
        return (
            "experience",
            _derive_root_category(exp_sub, config.effective_experience_categories_enabled()),
            "canonical_root",
            frontmatter_kind,
        )
    if tpl_sub is not None and not is_nav:
        return (
            "template",
            _derive_root_category(tpl_sub, config.effective_template_categories_enabled()),
            "canonical_root",
            frontmatter_kind,
        )

    # 2. Conventional navigation files (README.md / index.md) unless explicit Frontmatter overrides
    if is_nav and frontmatter_kind is None:
        return "meta", "", "convention", None

    # 3. Explicit YAML Frontmatter (outside canonical roots; category feature requires canonical root)
    if frontmatter_kind is not None:
        return (
            frontmatter_kind,  # type: ignore[return-value]
            "",
            "frontmatter",
            frontmatter_kind,
        )

    # 4. Explicit repository manifest (<repo>/.exphub/classification.toml)
    override = (classification_overrides or {}).get(normalized_rel)
    if override is not None and override.kind in _VALID_DOC_KINDS:
        return (
            override.kind,  # type: ignore[return-value]
            "",
            "manifest",
            None,
        )

    # 5. Auxiliary tagging directories (active only when canonical root for that kind is NOT set)
    if not tpl_root and any(
        _path_under_dir(normalized_rel, tdir) for tdir in config.template_dirs if tdir.strip() not in ("", ".")
    ):
        return "template", "", "convention", None

    root_meta_names = {name.strip().lower() for name in config.meta_files if name.strip()}
    if len(parts) == 1 and filename in root_meta_names:
        return "meta", "", "convention", None

    if not exp_root and any(
        _path_under_dir(normalized_rel, edir) for edir in config.experience_dirs if edir.strip()
    ):
        return "experience", "", "convention", None

    # 6. Unmatched documents remain explicitly `unclassified`
    return "unclassified", "", "unclassified", None


def inspect_document_classification(
    rel_path: str,
    config: ExpHubConfig,
    content: str,
    classification_overrides: dict[str, ClassificationOverride] | None = None,
) -> tuple[DocKind, str, ClassificationSource, str | None]:
    """Compute effective (doc_kind, category, source, frontmatter_kind) for any document."""
    meta, _ = _parse_frontmatter(content)
    return _classify_document(rel_path, config, meta, classification_overrides)


def _strip_inline_markdown(text: str) -> str:
    cleaned = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _extract_summary(body: str, max_chars: int = 360) -> str:
    """提取一级标题后的首段正文摘要，自动跳过围栏代码块内部内容。"""
    lines = body.splitlines()
    start_idx = 0
    for idx, line in enumerate(lines):
        if line.startswith("# "):
            start_idx = idx + 1
            break

    collected: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in lines[start_idx:]:
        stripped = line.strip()
        if fence_char is not None:
            # 仅当遇到同字符且长度不少于起始围栏的闭合行时退出代码块
            if stripped.startswith(fence_char * fence_len) and set(stripped) == {fence_char}:
                fence_char = None
                fence_len = 0
            continue

        fence_match = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence_match:
            if collected:
                break
            fence_token = fence_match.group(1)
            fence_char = fence_token[0]
            fence_len = len(fence_token)
            continue

        if re.match(r"^#{2,6}\s+", stripped):
            break
        if not stripped:
            if collected:
                break
            continue
        if stripped.startswith("|"):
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


def _extract_links(
    body: str,
    file_path: Path,
    repo_root: Path,
    *,
    rel_path: str | None = None,
    repo_root_resolved: Path | None = None,
    known_existing_rel_paths: set[str] | None = None,
    link_exists_cache: dict[str, bool] | None = None,
    check_external_paths: bool = True,
) -> list[ParsedLink]:
    links: list[ParsedLink] = []
    root_resolved = repo_root_resolved or repo_root.resolve()
    doc_rel_dir = posixpath.dirname(rel_path) if rel_path is not None else None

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
        if _WINDOWS_ABS_RE.match(target_without_anchor) or target_without_anchor.startswith(("/", "\\")):
            ext_exists = check_external_paths and _safe_path_exists(Path(target_without_anchor))
            links.append(ParsedLink(raw_target, "external_path", None, ext_exists))
            continue

        # 优先使用词法 POSIX 路径归约 + 已知文件集合校验，避免 Windows 上为每条链接触发 nt._getfinalpathname
        if doc_rel_dir is not None:
            rel_target = target_without_anchor.replace("\\", "/")
            joined = f"{doc_rel_dir}/{rel_target}" if doc_rel_dir else rel_target
            norm_rel = posixpath.normpath(joined)
            if norm_rel != ".." and not norm_rel.startswith("../"):
                if norm_rel == ".":
                    is_valid = True
                elif known_existing_rel_paths is not None and norm_rel in known_existing_rel_paths:
                    is_valid = True
                elif link_exists_cache is not None and norm_rel in link_exists_cache:
                    is_valid = link_exists_cache[norm_rel]
                else:
                    is_valid = _safe_path_exists(root_resolved / norm_rel)
                    if link_exists_cache is not None:
                        link_exists_cache[norm_rel] = is_valid
                links.append(ParsedLink(raw_target, "internal", norm_rel, is_valid))
                continue

        if not check_external_paths:
            links.append(ParsedLink(raw_target, "external_path", None, False))
            continue
        try:
            resolved = (file_path.parent / target_without_anchor).resolve()
        except OSError:
            links.append(ParsedLink(raw_target, "external_path", None, False))
            continue

        try:
            rel = resolved.relative_to(root_resolved).as_posix()
            is_valid = _safe_path_exists(resolved)
            links.append(ParsedLink(raw_target, "internal", rel, is_valid))
        except ValueError:
            links.append(ParsedLink(raw_target, "external_path", None, _safe_path_exists(resolved)))

    return links


def read_markdown_text(file_path: Path) -> str:
    """Read Markdown text safely: UTF-8 (stripping BOM) first, GB18030 fallback, normalized to LF."""
    raw = file_path.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse_markdown_file(
    file_path: Path,
    repo_root: Path,
    config: ExpHubConfig,
    *,
    classification_overrides: dict[str, ClassificationOverride] | None = None,
    repo_root_resolved: Path | None = None,
    already_resolved: bool = False,
    known_existing_rel_paths: set[str] | None = None,
    link_exists_cache: dict[str, bool] | None = None,
) -> ParsedDocument:
    """Parse a single Markdown file using canonical_root > Frontmatter > manifest > aux > unclassified."""
    root_resolved = repo_root_resolved or repo_root.resolve()
    resolved_file = file_path if already_resolved else file_path.resolve()
    if already_resolved:
        rel_path = resolved_file.relative_to(root_resolved).as_posix()
    else:
        rel_path = to_posix_relpath(resolved_file, root_resolved)
    return parse_markdown_text(
        read_markdown_text(resolved_file), rel_path, config,
        repo_root=root_resolved, mtime=resolved_file.stat().st_mtime,
        classification_overrides=classification_overrides,
        known_existing_rel_paths=known_existing_rel_paths,
        link_exists_cache=link_exists_cache,
    )


def parse_markdown_text(
    content: str,
    rel_path: str,
    config: ExpHubConfig,
    *,
    repo_root: Path | None = None,
    mtime: float = 0.0,
    classification_overrides: dict[str, ClassificationOverride] | None = None,
    known_existing_rel_paths: set[str] | None = None,
    link_exists_cache: dict[str, bool] | None = None,
    check_external_paths: bool = True,
) -> ParsedDocument:
    """解析已规范化的仓库相对路径和正文。无目标位置的查重草稿跳过文件系统检查。"""
    content = content.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    content_hash = compute_content_hash(content)
    resolved_overrides = classification_overrides
    if resolved_overrides is None and repo_root is not None:
        resolved_overrides = load_classification_manifest(repo_root)
    meta, body = _parse_frontmatter(content)
    doc_kind, category, _, _ = _classify_document(rel_path, config, meta, resolved_overrides)

    h1_match = _H1_RE.search(body)
    title = _meta_str(meta, "title") or (h1_match.group(1).strip() if h1_match else Path(rel_path).stem)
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

    links = _extract_links(
        body,
        repo_root / rel_path,
        repo_root,
        rel_path=rel_path,
        repo_root_resolved=repo_root,
        known_existing_rel_paths=known_existing_rel_paths,
        link_exists_cache=link_exists_cache,
        check_external_paths=check_external_paths,
    ) if repo_root is not None else []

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
    """按稳定的路径顺序返回扫描范围内的 Markdown 文件。"""
    return sorted(Path(entry.path) for _, entry in walk_markdown(repo_root.resolve(), config))
