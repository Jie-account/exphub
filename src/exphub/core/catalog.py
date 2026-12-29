"""经验库目录。全量元数据决定版本，展示快照独立限制长度。"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from functools import cached_property
from typing import Any

MAX_CATEGORY_TITLES = 6
MAX_TEMPLATE_TITLES = 8
MAX_CATALOG_CHARS = 4096
MAX_LABEL_CHARS = 100


def _label(value: str) -> str:
    """标题和分类只占一行，避免单条超长文本挤掉整个目录。"""
    value = "".join(ch for ch in " ".join(value.split()) if ch.isprintable())
    return value if len(value) <= MAX_LABEL_CHARS else value[:MAX_LABEL_CHARS - 1] + "…"


@dataclass(frozen=True)
class CatalogSnapshot:
    version: str
    categories: dict[str, list[str]]
    templates: list[str]
    template_counts: dict[str, int]
    unclassified_count: int

    @classmethod
    def from_rows(cls, rows: Iterable[tuple[str, str, str, str]]) -> CatalogSnapshot:
        """按类型、仓库相对路径排序。指纹覆盖展示上限之外的条目。"""
        entries = sorted(
            (kind, path.replace("\\", "/"), category, title)
            for kind, path, category, title in rows
        )
        encoded = json.dumps(entries, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        version = hashlib.sha256(encoded).hexdigest()[:16]
        categories: dict[str, list[str]] = defaultdict(list)
        templates: list[str] = []
        template_counts: Counter[str] = Counter()
        unclassified = 0
        for kind, _, category, title in entries:
            if kind == "experience":
                categories[category].append(title)
            elif kind == "template":
                templates.append(title)
                if category:
                    template_counts[category] += 1
            elif kind == "unclassified":
                unclassified += 1
        ordered = dict(sorted(categories.items(), key=lambda item: (-len(item[1]), item[0])))
        return cls(version, ordered, templates, dict(template_counts.most_common()), unclassified)

    @cached_property
    def catalog(self) -> dict[str, Any]:
        """先为分类名称与数量分配空间，再按轮次展示各分类的示例标题。"""
        groups: list[dict[str, Any]] = []
        data: dict[str, Any] = {
            "experience_count": sum(map(len, self.categories.values())),
            "template_count": len(self.templates),
            "unclassified_count": self.unclassified_count,
            "categories": groups,
            "templates": [_label(t) for t in self.templates[:MAX_TEMPLATE_TITLES]],
            "truncated": True,
        }
        # 以 JSON 字符数计量，另为握手中的版本行、待分类说明和取样提示留出空间。
        remaining = MAX_CATALOG_CHARS - len(json.dumps(data, ensure_ascii=False)) - 256
        truncated = len(self.templates) > MAX_TEMPLATE_TITLES or any(
            len(title) > MAX_LABEL_CHARS for title in self.templates[:MAX_TEMPLATE_TITLES]
        )
        for name, titles in self.categories.items():
            group = {"name": _label(name), "count": len(titles), "titles": []}
            size = len(json.dumps(group, ensure_ascii=False)) + 2
            if size > remaining:
                truncated = True
                break
            remaining -= size
            groups.append(group)
            truncated |= len(titles) > MAX_CATEGORY_TITLES or len(name) > MAX_LABEL_CHARS
        for i in range(MAX_CATEGORY_TITLES):
            for group, titles in zip(groups, self.categories.values()):
                if i >= len(titles):
                    continue
                title = _label(titles[i])
                truncated |= len(titles[i]) > MAX_LABEL_CHARS
                size = len(json.dumps(title, ensure_ascii=False)) + 2
                if size > remaining:
                    truncated = True
                    continue
                group["titles"].append(title)
                remaining -= size
        if not truncated:
            del data["truncated"]
        return data

    def tool_fields(self, known_version: str | None, *, include_catalog: bool = False) -> dict[str, Any]:
        """仅比较请求版本。主动查询可以获取相同版本的快照。"""
        changed = known_version != self.version
        fields: dict[str, Any] = {"catalog_changed": changed, "catalog_version": self.version}
        if changed or include_catalog:
            fields["catalog"] = deepcopy(self.catalog)
        return fields

    def format_instructions(self, max_titles_per_category: int = MAX_CATEGORY_TITLES) -> str:
        data = self.catalog
        lines = [
            f"ExpHub catalog_version: {self.version}",
            f"Current personal experience metadata ({data['experience_count']} entries):",
        ]
        for group in data["categories"]:
            titles = group["titles"][:max(1, max_titles_per_category)]
            suffix = " ..." if group["count"] > len(titles) else ""
            lines.append(f"- {group['name'] or '经验正文'} ({group['count']}): {' | '.join(titles)}{suffix}")
        if data["template_count"]:
            suffix = " ..." if data["template_count"] > len(data["templates"]) else ""
            lines.append(f"- [Templates] 复用模板 ({data['template_count']}): {' | '.join(data['templates'])}{suffix}")
        if self.unclassified_count:
            lines.append(
                f"- [Unclassified] 待分类文档 ({self.unclassified_count}): call `list_documents(doc_kind='unclassified')` "
                "to inspect outlines and `classify_documents` after confirming with the user."
            )
        if data.get("truncated"):
            lines.append("Catalog abbreviated. Search for additional topics and titles.")
        return "\n".join(lines)
