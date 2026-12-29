"""Pluggable document chunker SPI and 4-level adaptive Markdown hybrid chunker.

设计目标：
1. 零重型框架依赖（纯 Python 标准库），完全兼容任意 Markdown 形态：
   - 短文档免切分直通（避免无意义向量膨胀）；
   - 任意层级 ATX 标题栈（`#`–`######`），绝不写死 `##`，严格忽略围栏代码块内的 `#` 注释；
   - 无标题纯段落文档按自然段 + 语义重叠打包；
   - 超长单段 / 列表 / 代码块 / 表格执行结构感知切分与中英文句号/标点递归兜底。
2. 遵循 Contextual Retrieval 思路，为每个块注入 `[文档 | 分类 | 章节路径]` 上下文前缀，
   并基于最终向量输入计算 `chunk_hash`，支持块级增量复用（改一节只重算一节）。
"""

from __future__ import annotations

import hashlib
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Protocol, Sequence

from exphub.core.config import RetrievalConfig
from exphub.core.parser import _FRONTMATTER_RE, _strip_inline_markdown

# CommonMark 围栏代码块起始行（支持 ``` 与 ~~~，允许至多 3 空格缩进）
_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
# CommonMark ATX 标题行（# 到 ######，允许尾随 #）
_ATX_HEADING_RE = re.compile(r"^[ ]{0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
# Markdown 表格分隔行（例如 | --- | :---: |）
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
# 中英文句子切分点（保留标点归属前句）
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；!?])|(?<=[.;])(?=\s+)")
# 中英文分句/逗号切分点（仅在单句超长时启用）
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[，、,])|(?<=,)(?=\s+)")


class ChunkableDocument(Protocol):
    """兼容 `ParsedDocument` 与 `StoredDocument` 的只读文档协议。"""

    doc_id: str
    title: str
    category: str
    summary: str
    conditions: str
    content: str


@dataclass(frozen=True)
class DocumentChunk:
    """单个语义分块结果，携带标题层级路径、字符偏移与内容哈希。"""

    doc_id: str
    chunk_index: int
    heading_path: str
    raw_text: str
    embed_text: str
    chunk_hash: str
    char_start: int
    char_end: int


@dataclass
class _AtomicBlock:
    """章节内部的最小结构单元（段落/列表、围栏代码块或表格）。"""

    kind: str  # "paragraph" | "code" | "table"
    text: str
    char_start: int
    char_end: int


@dataclass
class _RawSection:
    """按标题栈切分出的逻辑章节。"""

    heading_path: str
    blocks: list[_AtomicBlock]


@dataclass
class _DraftChunk:
    """合并与编号前的临时分块。"""

    heading_path: str
    raw_text: str
    char_start: int
    char_end: int


def compute_chunk_hash(embed_text: str) -> str:
    """计算最终向量化输入文本的 SHA-256，用于 chunk 级增量复用校验。"""
    return hashlib.sha256(embed_text.encode("utf-8")).hexdigest()


def strip_frontmatter(content: str) -> str:
    """剥离文档头部 YAML Frontmatter，仅保留正文内容。"""
    match = _FRONTMATTER_RE.match(content)
    return content[match.end() :] if match else content


def build_whole_doc_embedding_text(doc: ChunkableDocument) -> str:
    """构造与 v0.5.0 完全一致的整篇单向量输入文本（用于 `whole_doc` 基线与消融）。"""
    parts = [doc.title]
    if doc.category and doc.category != "root":
        parts.append(f"分类：{doc.category}")
    if doc.summary:
        parts.append(doc.summary)
    if doc.conditions:
        parts.append(f"适用条件：{doc.conditions}")
    body_snippet = doc.content[:1500].strip()
    if body_snippet:
        parts.append(body_snippet)
    return "\n".join(parts)


def format_contextual_chunk_text(
    doc: ChunkableDocument,
    heading_path: str,
    raw_text: str,
) -> str:
    """为分块正文注入 `[文档 | 分类 | 章节]` 上下文路径前缀（Anthropic Contextual Retrieval）。"""
    header_parts: list[str] = []
    title = doc.title.strip()
    if title:
        header_parts.append(f"文档：{title}")
    if doc.category and doc.category != "root":
        header_parts.append(f"分类：{doc.category}")
    if heading_path:
        header_parts.append(f"章节：{heading_path}")

    body = raw_text.strip()
    if not header_parts:
        return body
    prefix = "[" + " | ".join(header_parts) + "]"
    return f"{prefix}\n{body}" if body else prefix


class Chunker(ABC):
    """文档分块器 SPI，支持在 `whole_doc` 与 `markdown_hybrid` 等策略间无侵入切换。"""

    @property
    @abstractmethod
    def strategy_name(self) -> str:
        """返回策略名称标识。"""

    @abstractmethod
    def chunk_document(self, doc: ChunkableDocument) -> list[DocumentChunk]:
        """将单篇文档切分为一个或多个语义块。"""


class WholeDocChunker(Chunker):
    """整篇单向量基线分块器（与 v0.5.0 行为 100% 对齐，供配置切换与消融实验）。"""

    @property
    def strategy_name(self) -> str:
        return "whole_doc"

    def chunk_document(self, doc: ChunkableDocument) -> list[DocumentChunk]:
        body = strip_frontmatter(doc.content).strip()
        raw_text = body[:1500].strip() or doc.summary.strip() or doc.title.strip() or doc.doc_id
        embed_text = build_whole_doc_embedding_text(doc)
        return [
            DocumentChunk(
                doc_id=doc.doc_id,
                chunk_index=0,
                heading_path="",
                raw_text=raw_text,
                embed_text=embed_text,
                chunk_hash=compute_chunk_hash(embed_text),
                char_start=0,
                char_end=min(len(body), 1500),
            )
        ]


class MarkdownHybridChunker(Chunker):
    """四级自适应 Markdown 结构感知混合分块器。

    - Level 1：短文档（`<= short_doc_threshold`）整篇直通，零向量膨胀；
    - Level 2：围栏代码感知的任意层级 ATX 标题栈（`#`–`######`）+ 块级解析（段落/代码/表格）；
    - Level 3：超长章节按原子块贪心打包并保留边界重叠；过短同父级小节与尾注自动合并；
    - Level 4：超长单段 / 列表 / 代码块 / 表格执行结构感知切分与中英文句号/分句/滑窗兜底。
    """

    def __init__(self, config: RetrievalConfig | None = None) -> None:
        self._cfg = config or RetrievalConfig()

    @property
    def strategy_name(self) -> str:
        return "markdown_hybrid"

    def chunk_document(self, doc: ChunkableDocument) -> list[DocumentChunk]:
        body_raw = strip_frontmatter(doc.content)
        body = body_raw.strip()
        if not body:
            fallback_raw = doc.summary.strip() or doc.title.strip() or doc.doc_id
            embed_text = format_contextual_chunk_text(doc, "", fallback_raw)
            return [
                DocumentChunk(
                    doc_id=doc.doc_id,
                    chunk_index=0,
                    heading_path="",
                    raw_text=fallback_raw,
                    embed_text=embed_text,
                    chunk_hash=compute_chunk_hash(embed_text),
                    char_start=0,
                    char_end=0,
                )
            ]

        # Level 1：短文档直接整篇入块，保留完整语境且不增加向量数
        if len(body) <= self._cfg.short_doc_threshold:
            embed_text = format_contextual_chunk_text(doc, "", body)
            return [
                DocumentChunk(
                    doc_id=doc.doc_id,
                    chunk_index=0,
                    heading_path="",
                    raw_text=body,
                    embed_text=embed_text,
                    chunk_hash=compute_chunk_hash(embed_text),
                    char_start=0,
                    char_end=len(body),
                )
            ]

        # Level 2：围栏感知的任意深度标题栈 + 原子块解析
        doc_title_clean = _strip_inline_markdown(doc.title)
        sections = self._parse_sections(body, doc_title_clean)

        # Level 3a + Level 4：按章节拆分超长块并保留结构原子性与上下文重叠
        drafts: list[_DraftChunk] = []
        for section in sections:
            if not section.blocks:
                continue
            drafts.extend(self._split_section(section))

        if not drafts:
            # 极端情况（例如文档只有一堆空标题）：回退为整篇切片
            drafts = self._split_paragraph_recursive(
                _AtomicBlock("paragraph", body, 0, len(body)),
                heading_path="",
            )

        # Level 3b：合并过短的父级导语、同父级相邻小节及碎片尾注
        merged = self._merge_tiny_drafts(drafts)

        chunks: list[DocumentChunk] = []
        for idx, draft in enumerate(merged):
            raw_text = draft.raw_text.strip()
            if not raw_text:
                continue
            embed_text = format_contextual_chunk_text(doc, draft.heading_path, raw_text)
            chunks.append(
                DocumentChunk(
                    doc_id=doc.doc_id,
                    chunk_index=len(chunks),
                    heading_path=draft.heading_path,
                    raw_text=raw_text,
                    embed_text=embed_text,
                    chunk_hash=compute_chunk_hash(embed_text),
                    char_start=draft.char_start,
                    char_end=draft.char_end,
                )
            )
        return chunks

    @staticmethod
    def section_texts(doc: ChunkableDocument) -> list[tuple[str, str]]:
        """按正文标题分节供局部查重，短文档也保留标题，跳过无正文的章节。"""
        body = strip_frontmatter(doc.content).strip()
        sections = MarkdownHybridChunker._parse_sections(body, _strip_inline_markdown(doc.title))
        return [(s.heading_path, "\n".join(block.text for block in s.blocks)) for s in sections]

    @staticmethod
    def _parse_sections(body: str, doc_title_clean: str) -> list[_RawSection]:
        """逐行解析围栏代码块、表格、自然段与任意级别 ATX 标题栈。"""
        lines = body.splitlines(keepends=True)
        # 计算每行起始字符偏移
        line_offsets: list[int] = []
        cursor = 0
        for line in lines:
            line_offsets.append(cursor)
            cursor += len(line)

        sections: list[_RawSection] = []
        heading_stack: list[tuple[int, str]] = []
        current_path = ""
        current_blocks: list[_AtomicBlock] = []

        def _format_stack_path() -> str:
            parts = [
                text
                for lvl, text in heading_stack
                if text and not (lvl == 1 and doc_title_clean and text == doc_title_clean)
            ]
            return " > ".join(parts)

        def _flush_section() -> None:
            if current_blocks:
                sections.append(_RawSection(heading_path=current_path, blocks=list(current_blocks)))
                current_blocks.clear()

        para_lines: list[str] = []
        para_start: int | None = None
        para_end: int = 0

        def _flush_paragraph() -> None:
            nonlocal para_start, para_end
            if para_lines and para_start is not None:
                text = "".join(para_lines).strip()
                if text:
                    current_blocks.append(_AtomicBlock("paragraph", text, para_start, para_end))
                para_lines.clear()
                para_start = None

        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            line_no_nl = line.rstrip("\r\n")
            stripped = line_no_nl.strip()
            line_start = line_offsets[i]
            line_end = line_start + len(line)

            # 1. 检测围栏代码块（``` 或 ~~~）：代码块内部绝不触发标题切分
            fence_match = _FENCE_OPEN_RE.match(line_no_nl)
            if fence_match:
                fence_marker = fence_match.group(1)
                fence_info = fence_match.group(2)
                # CommonMark：反引号围栏的 info string 不能包含反引号（避免误判行内三反引号）
                if not (fence_marker[0] == "`" and "`" in fence_info):
                    _flush_paragraph()
                    fence_char = fence_marker[0]
                    fence_len = len(fence_marker)
                    close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$")
                    code_lines = [line]
                    code_start = line_start
                    code_end = line_end
                    i += 1
                    while i < n:
                        cur_line = lines[i]
                        code_lines.append(cur_line)
                        code_end = line_offsets[i] + len(cur_line)
                        if close_re.match(cur_line.rstrip("\r\n")):
                            i += 1
                            break
                        i += 1
                    code_text = "".join(code_lines).strip()
                    if code_text:
                        current_blocks.append(_AtomicBlock("code", code_text, code_start, code_end))
                    continue

            # 2. 检测任意层级 ATX 标题（#–######）
            heading_match = _ATX_HEADING_RE.match(line_no_nl)
            if heading_match:
                _flush_paragraph()
                level = len(heading_match.group(1))
                heading_text = _strip_inline_markdown(heading_match.group(2))
                # 仅当此前已收集到正文块时开启新节；连续嵌套标题（如 ## 后紧跟 ###）自动合并到同一标题栈
                _flush_section()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                if heading_text:
                    heading_stack.append((level, heading_text))
                current_path = _format_stack_path()
                i += 1
                continue

            # 3. 检测 Markdown 表格（表头行 + 分隔行 + 连续数据行）
            if (
                "|" in line_no_nl
                and i + 1 < n
                and _TABLE_SEP_RE.match(lines[i + 1].rstrip("\r\n"))
            ):
                _flush_paragraph()
                table_lines = [line, lines[i + 1]]
                table_start = line_start
                table_end = line_offsets[i + 1] + len(lines[i + 1])
                i += 2
                while i < n:
                    row_line = lines[i]
                    row_stripped = row_line.strip()
                    if not row_stripped or "|" not in row_stripped:
                        break
                    table_lines.append(row_line)
                    table_end = line_offsets[i] + len(row_line)
                    i += 1
                table_text = "".join(table_lines).strip()
                if table_text:
                    current_blocks.append(_AtomicBlock("table", table_text, table_start, table_end))
                continue

            # 4. 空行触发自然段提交
            if not stripped:
                _flush_paragraph()
                i += 1
                continue

            # 5. 普通正文 / 列表 / 引用行
            if para_start is None:
                para_start = line_start
            para_lines.append(line)
            para_end = line_end
            i += 1

        _flush_paragraph()
        _flush_section()
        return sections

    def _split_section(self, section: _RawSection) -> list[_DraftChunk]:
        """在单个章节内优先保持块完整性，超长时按块打包或递归切分。"""
        max_chars = self._cfg.max_chunk_chars
        overlap_chars = self._cfg.chunk_overlap_chars
        hp = section.heading_path

        joined_all = "\n\n".join(b.text for b in section.blocks)
        if len(joined_all) <= max_chars:
            return [
                _DraftChunk(
                    heading_path=hp,
                    raw_text=joined_all,
                    char_start=section.blocks[0].char_start,
                    char_end=section.blocks[-1].char_end,
                )
            ]

        drafts: list[_DraftChunk] = []
        buf_blocks: list[_AtomicBlock] = []
        buf_text = ""

        def _flush_buf() -> _DraftChunk | None:
            nonlocal buf_text
            if not buf_blocks:
                return None
            chunk = _DraftChunk(
                heading_path=hp,
                raw_text=buf_text,
                char_start=buf_blocks[0].char_start,
                char_end=buf_blocks[-1].char_end,
            )
            drafts.append(chunk)
            buf_blocks.clear()
            buf_text = ""
            return chunk

        for block in section.blocks:
            # 单个块本身超长：先刷出已累计内容，再对该块做类型感知切分
            if len(block.text) > max_chars:
                _flush_buf()
                if block.kind == "table":
                    drafts.extend(self._split_table_block(block, hp))
                elif block.kind == "code":
                    drafts.extend(self._split_code_block(block, hp))
                else:
                    drafts.extend(self._split_paragraph_recursive(block, hp))
                continue

            if not buf_blocks:
                # 若前一个已刷出的块是同章节自然段且当前也是自然段，注入适度尾部重叠防止跨段语义割裂
                if (
                    overlap_chars > 0
                    and drafts
                    and block.kind == "paragraph"
                    and drafts[-1].heading_path == hp
                ):
                    tail = self._extract_overlap_tail(drafts[-1].raw_text, overlap_chars)
                    candidate = f"{tail}\n\n{block.text}" if tail else block.text
                    if tail and len(candidate) <= max_chars:
                        buf_blocks.append(block)
                        buf_text = candidate
                        continue
                buf_blocks.append(block)
                buf_text = block.text
                continue

            candidate = f"{buf_text}\n\n{block.text}"
            if len(candidate) <= max_chars:
                buf_blocks.append(block)
                buf_text = candidate
            else:
                prev_chunk = _flush_buf()
                if (
                    overlap_chars > 0
                    and prev_chunk is not None
                    and block.kind == "paragraph"
                ):
                    tail = self._extract_overlap_tail(prev_chunk.raw_text, overlap_chars)
                    with_overlap = f"{tail}\n\n{block.text}" if tail else block.text
                    if tail and len(with_overlap) <= max_chars:
                        buf_blocks.append(block)
                        buf_text = with_overlap
                        continue
                buf_blocks.append(block)
                buf_text = block.text

        _flush_buf()
        return drafts

    def _extract_overlap_tail(self, text: str, max_overlap: int) -> str:
        """从前一块末尾提取自然句/行边界对齐的重叠片段（不切断代码块或表格）。"""
        if max_overlap <= 0:
            return ""
        stripped = text.strip()
        if not stripped or stripped.endswith("```") or stripped.endswith("~~~"):
            return ""
        # 避免把半截表格行带入下一段
        last_line = stripped.splitlines()[-1].strip()
        if last_line.startswith("|") and last_line.endswith("|"):
            return ""
        if len(stripped) <= max_overlap:
            return stripped

        window = stripped[-max_overlap:]
        # 优先在句号/分号/换行处对齐，避免从词句正中间截断
        for sep in ("\n", "。", "！", "？", "；", ". ", "! ", "? "):
            pos = window.find(sep)
            if 0 <= pos < len(window) - 12:
                aligned = window[pos + len(sep) :].strip()
                if aligned:
                    return aligned
        return window.strip()

    def _split_table_block(self, block: _AtomicBlock, heading_path: str) -> list[_DraftChunk]:
        """切分超长 Markdown 表格，自动为每个续块重复表头与分隔行以保持结构自洽。"""
        max_chars = self._cfg.max_chunk_chars
        lines = block.text.splitlines()
        if len(lines) <= 2:
            return self._split_paragraph_recursive(block, heading_path)

        header_prefix = "\n".join(lines[:2])
        use_header = len(header_prefix) < max_chars // 2
        data_rows = lines[2:] if use_header else lines

        chunks: list[_DraftChunk] = []
        current_rows: list[str] = [header_prefix] if use_header else []
        current_len = len(header_prefix) if use_header else 0

        for row in data_rows:
            add_len = len(row) + (1 if current_rows else 0)
            if current_rows and current_len + add_len > max_chars:
                # 防止只有表头时无限刷空块
                if not use_header or len(current_rows) > 1:
                    chunks.append(
                        _DraftChunk(
                            heading_path=heading_path,
                            raw_text="\n".join(current_rows),
                            char_start=block.char_start,
                            char_end=block.char_end,
                        )
                    )
                    current_rows = [header_prefix] if use_header else []
                    current_len = len(header_prefix) if use_header else 0
            current_rows.append(row)
            current_len += len(row) + (1 if len(current_rows) > 1 else 0)

        if current_rows and (not use_header or len(current_rows) > 1):
            chunks.append(
                _DraftChunk(
                    heading_path=heading_path,
                    raw_text="\n".join(current_rows),
                    char_start=block.char_start,
                    char_end=block.char_end,
                )
            )
        return chunks or [
            _DraftChunk(
                heading_path=heading_path,
                raw_text=block.text,
                char_start=block.char_start,
                char_end=block.char_end,
            )
        ]

    def _split_code_block(self, block: _AtomicBlock, heading_path: str) -> list[_DraftChunk]:
        """按行切分超长围栏代码块，为各子块保留语言围栏并附带少量行重叠。"""
        max_chars = self._cfg.max_chunk_chars
        lines = block.text.splitlines()
        if len(lines) <= 2:
            return self._split_paragraph_recursive(block, heading_path)

        open_fence = lines[0]
        close_fence = lines[-1] if _FENCE_OPEN_RE.match(lines[-1]) else "```"
        inner_lines = lines[1:-1] if lines[-1] == close_fence else lines[1:]
        wrapper_cost = len(open_fence) + len(close_fence) + 2
        inner_budget = max(80, max_chars - wrapper_cost)

        chunks: list[_DraftChunk] = []
        buf: list[str] = []
        buf_len = 0

        for line in inner_lines:
            # 单行代码本身超长时直接硬切，避免整块远超模型窗口
            if len(line) > inner_budget:
                if buf:
                    chunks.append(
                        _DraftChunk(
                            heading_path=heading_path,
                            raw_text="\n".join([open_fence, *buf, close_fence]),
                            char_start=block.char_start,
                            char_end=block.char_end,
                        )
                    )
                    buf = []
                    buf_len = 0
                step = max(1, inner_budget - min(self._cfg.chunk_overlap_chars, inner_budget // 3))
                for pos in range(0, len(line), step):
                    seg = line[pos : pos + inner_budget]
                    chunks.append(
                        _DraftChunk(
                            heading_path=heading_path,
                            raw_text=f"{open_fence}\n{seg}\n{close_fence}",
                            char_start=block.char_start,
                            char_end=block.char_end,
                        )
                    )
                    if pos + inner_budget >= len(line):
                        break
                continue

            add_len = len(line) + (1 if buf else 0)
            if buf and buf_len + add_len > inner_budget:
                chunks.append(
                    _DraftChunk(
                        heading_path=heading_path,
                        raw_text="\n".join([open_fence, *buf, close_fence]),
                        char_start=block.char_start,
                        char_end=block.char_end,
                    )
                )
                # 携带末尾最多 2 行作为代码上下文重叠（不超过 overlap 预算）
                overlap_lines: list[str] = []
                ov_len = 0
                for prev_line in reversed(buf[-2:]):
                    if ov_len + len(prev_line) + 1 <= min(self._cfg.chunk_overlap_chars, inner_budget // 3):
                        overlap_lines.insert(0, prev_line)
                        ov_len += len(prev_line) + 1
                    else:
                        break
                buf = overlap_lines
                buf_len = sum(len(x) for x in buf) + max(0, len(buf) - 1)

            buf.append(line)
            buf_len += len(line) + (1 if len(buf) > 1 else 0)

        if buf:
            chunks.append(
                _DraftChunk(
                    heading_path=heading_path,
                    raw_text="\n".join([open_fence, *buf, close_fence]),
                    char_start=block.char_start,
                    char_end=block.char_end,
                )
            )
        return chunks

    def _split_paragraph_recursive(self, block: _AtomicBlock, heading_path: str) -> list[_DraftChunk]:
        """Level 4 兜底：按行 → 中英文句号 → 逗号分句 → 滑动字符窗递归切分超长自然段或列表。"""
        max_chars = self._cfg.max_chunk_chars
        overlap_chars = self._cfg.chunk_overlap_chars

        units = self._break_into_units(block.text, max_chars)
        packed = self._pack_units_with_overlap(units, max_chars, overlap_chars)

        results: list[_DraftChunk] = []
        search_from = 0
        for piece in packed:
            piece_clean = piece.strip()
            if not piece_clean:
                continue
            # 尽量定位子块在原块内的真实字符偏移（带重叠时回退一小段以准确匹配）
            probe = piece_clean[: min(24, len(piece_clean))]
            rel_idx = block.text.find(probe, max(0, search_from - overlap_chars))
            if rel_idx >= 0:
                c_start = block.char_start + rel_idx
                c_end = min(block.char_end, c_start + len(piece_clean))
                search_from = rel_idx + max(1, len(piece_clean) - overlap_chars)
            else:
                c_start = block.char_start
                c_end = block.char_end
            results.append(
                _DraftChunk(
                    heading_path=heading_path,
                    raw_text=piece_clean,
                    char_start=c_start,
                    char_end=c_end,
                )
            )
        return results

    def _break_into_units(self, text: str, max_chars: int) -> list[str]:
        """将超长文本递归拆解为均不超过 `max_chars` 的语义最小单元序列。"""
        stripped = text.strip()
        if not stripped:
            return []
        if len(stripped) <= max_chars:
            return [stripped]

        # 第 1 级：按换行拆（适合长列表与多行自然段）
        if "\n" in stripped:
            lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
            if len(lines) > 1:
                out: list[str] = []
                for ln in lines:
                    out.extend(self._break_into_units(ln, max_chars))
                return out

        # 第 2 级：按中英文句末标点拆（保持标点在句尾）
        sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(stripped) if s.strip()]
        if len(sentences) > 1:
            out = []
            for sent in sentences:
                out.extend(self._break_into_units(sent, max_chars))
            return out

        # 第 3 级：按逗号/顿号分句拆
        clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(stripped) if c.strip()]
        if len(clauses) > 1:
            out = []
            for cl in clauses:
                out.extend(self._break_into_units(cl, max_chars))
            return out

        # 第 4 级：无标点超长串（例如超长日志/URL/连续中文），使用严格前进的字符滑动窗口
        overlap = min(self._cfg.chunk_overlap_chars, max_chars - 1)
        step = max(1, max_chars - overlap)
        windows: list[str] = []
        for start in range(0, len(stripped), step):
            windows.append(stripped[start : start + max_chars])
            if start + max_chars >= len(stripped):
                break
        return windows

    def _pack_units_with_overlap(
        self,
        units: Sequence[str],
        max_chars: int,
        overlap_chars: int,
    ) -> list[str]:
        """将已拆细的语义单元贪心装桶，并在相邻桶之间携带尾部语义单元重叠。"""
        if not units:
            return []

        def _join(parts: Sequence[str]) -> str:
            # 中文句子无需额外空格，ASCII/行间用空格或换行衔接
            if not parts:
                return ""
            out = parts[0]
            for nxt in parts[1:]:
                if out and nxt and out[-1].isascii() and nxt[0].isascii() and out[-1] not in (" ", "\n"):
                    out += " " + nxt
                else:
                    out += nxt
            return out

        chunks: list[str] = []
        buf: list[str] = []

        for unit in units:
            if not buf:
                buf.append(unit)
                continue
            candidate = _join([*buf, unit])
            if len(candidate) <= max_chars:
                buf.append(unit)
            else:
                chunks.append(_join(buf))
                # 从上一桶尾部反向挑选若干单元作为重叠前缀（严控不超过 overlap_chars 且保证能装入新 unit）
                ov_buf: list[str] = []
                if overlap_chars > 0:
                    ov_limit = min(overlap_chars, max(0, max_chars - len(unit) - 1))
                    for prev_u in reversed(buf):
                        trial = _join([prev_u, *ov_buf])
                        if len(trial) <= ov_limit:
                            ov_buf.insert(0, prev_u)
                        else:
                            break
                buf = [*ov_buf, unit]

        if buf:
            chunks.append(_join(buf))
        return chunks

    def _merge_tiny_drafts(self, drafts: list[_DraftChunk]) -> list[_DraftChunk]:
        """合并过短的父级导语、文档开篇短导语、同父级相邻小节及碎片尾注。"""
        if len(drafts) <= 1:
            return drafts

        max_chars = self._cfg.max_chunk_chars
        min_chars = self._cfg.min_chunk_chars

        # Pass 1：前向折叠过短的开篇导语或父级导语到其紧邻子章节
        pass1: list[_DraftChunk] = []
        i = 0
        while i < len(drafts):
            cur = drafts[i]
            if i + 1 < len(drafts) and len(cur.raw_text) < min_chars:
                nxt = drafts[i + 1]
                is_root_intro = cur.heading_path == "" and nxt.heading_path != ""
                is_parent_intro = bool(cur.heading_path) and nxt.heading_path.startswith(cur.heading_path + " > ")
                if (is_root_intro or is_parent_intro) and len(cur.raw_text) + len(nxt.raw_text) + 2 <= max_chars:
                    drafts[i + 1] = _DraftChunk(
                        heading_path=nxt.heading_path,
                        raw_text=f"{cur.raw_text}\n\n{nxt.raw_text}",
                        char_start=cur.char_start,
                        char_end=nxt.char_end,
                    )
                    i += 1
                    continue
            pass1.append(cur)
            i += 1

        # Pass 2：同父级相邻短小节合并（仅合并同属命名章节或同属无标题段落的兄弟块，不跨无标题导语吞并命名节）
        merged: list[_DraftChunk] = []
        for cur in pass1:
            if not merged:
                merged.append(cur)
                continue

            prev = merged[-1]
            combined_len = len(prev.raw_text) + len(cur.raw_text) + 2
            if combined_len <= max_chars:
                both_named = bool(prev.heading_path) and bool(cur.heading_path)
                both_unnamed = (not prev.heading_path) and (not cur.heading_path)
                same_parent = (both_unnamed) or (
                    both_named and _heading_parent(prev.heading_path) == _heading_parent(cur.heading_path)
                )
                if same_parent and (len(prev.raw_text) < min_chars or len(cur.raw_text) < min_chars):
                    merged[-1] = _DraftChunk(
                        heading_path=_combine_sibling_headings(prev.heading_path, cur.heading_path),
                        raw_text=f"{prev.raw_text}\n\n{cur.raw_text}",
                        char_start=prev.char_start,
                        char_end=cur.char_end,
                    )
                    continue

            merged.append(cur)

        # Pass 3：仅当文档最末块为极短尾注（< 60 字，如单独一行“来源/更新”）且可装入前块时向前回折
        if len(merged) >= 2 and len(merged[-1].raw_text) < 60:
            prev = merged[-2]
            tail = merged[-1]
            if len(prev.raw_text) + len(tail.raw_text) + 2 <= max_chars:
                merged[-2] = _DraftChunk(
                    heading_path=prev.heading_path,
                    raw_text=f"{prev.raw_text}\n\n{tail.raw_text}",
                    char_start=prev.char_start,
                    char_end=tail.char_end,
                )
                merged.pop()

        return merged


def _heading_parent(heading_path: str) -> str:
    """提取标题路径的父级前缀（例如 'A > B > C' → 'A > B'；顶层标题返回 ''）。"""
    if " > " not in heading_path:
        return ""
    return heading_path.rsplit(" > ", 1)[0]


def _combine_sibling_headings(path_a: str, path_b: str) -> str:
    """合并同父级相邻短小节的标题路径并去重（如 '排查 > A' + '排查 > B' → '排查 > A / B'）。"""
    if path_a == path_b:
        return path_a
    if not path_a:
        return path_b
    if not path_b:
        return path_a
    parent = _heading_parent(path_a)
    leaf_a = path_a.rsplit(" > ", 1)[-1]
    leaf_b = path_b.rsplit(" > ", 1)[-1]
    existing_leaves = [p.strip() for p in leaf_a.split(" / ") if p.strip()]
    for part in leaf_b.split(" / "):
        part_clean = part.strip()
        if part_clean and part_clean not in existing_leaves:
            existing_leaves.append(part_clean)
    combined_leaf = " / ".join(existing_leaves)
    return f"{parent} > {combined_leaf}" if parent else combined_leaf


def create_chunker(config: RetrievalConfig | None = None) -> Chunker:
    """根据 `RetrievalConfig.chunk_strategy` 构造对应的文档分块器实例。"""
    cfg = config or RetrievalConfig()
    if cfg.chunk_strategy == "whole_doc":
        return WholeDocChunker()
    if cfg.chunk_strategy == "markdown_hybrid":
        return MarkdownHybridChunker(cfg)
    raise ValueError(f"Unsupported chunk_strategy: {cfg.chunk_strategy!r}")
