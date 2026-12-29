"""仓库扫描范围。规则按 POSIX 相对路径精确匹配，目录在遍历前剪枝。"""

from __future__ import annotations

import os
import stat
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from exphub.core.config import ExpHubConfig


DEFAULT_IGNORED_DIRS = (".git", ".exphub", ".obsidian", "node_modules", ".venv")
DEFAULT_IGNORED_DIR_PATHS = (".agent/",)
IGNORE_KEYS = ("ignored_dirs", "ignored_dir_paths", "ignored_files")


def normalize_ignore_rule(raw: str, key: str) -> str:
    """先检查绝对路径和越界，再合并分隔符、当前目录和末尾斜杠。"""
    value = raw.strip().replace("\\", "/")
    path = PurePosixPath(value)
    if (
        not path.parts or path.is_absolute() or ".." in path.parts
        or any(ch in value for ch in ":*?")
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
    ):
        raise ValueError(f"请填写仓库内的具体相对路径，不能使用根目录、上级路径或通配符（{raw!r}）。")
    if key == "ignored_dirs" and len(path.parts) != 1:
        raise ValueError("目录名称只能包含一层。指定多层目录时请选择「目录路径」。")
    if key == "ignored_files" and (value.endswith(("/", "/.")) or not path.name.lower().endswith(".md")):
        raise ValueError("文件路径应指向具体的 Markdown 文件（.md）。")
    return path.as_posix() + ("/" if key == "ignored_dir_paths" else "")


class IgnoreMatcher:
    """一次编译当前规则，供扫描、监听和单文件更新复用。"""

    def __init__(self, config: ExpHubConfig) -> None:
        self.names = set(config.ignored_dirs)
        self.dirs = set(config.ignored_dir_paths)
        self.files = set(config.ignored_files)

    def skips_directory(self, prefix: str, name: str) -> bool:
        """父目录已通过检查，prefix 为空或以 / 结尾。"""
        return name in self.names or f"{prefix}{name}/" in self.dirs

    def ignores_file(self, rel_path: str) -> bool:
        if rel_path in self.files:
            return True
        prefix = ""
        for part in rel_path.split("/")[:-1]:
            if self.skips_directory(prefix, part):
                return True
            prefix += part + "/"
        return False


def walk_markdown(root: Path, config: ExpHubConfig) -> Iterator[tuple[str, os.DirEntry[str]]]:
    """复用 DirEntry 的文件状态缓存。跳过链接，避免进入仓库外路径或循环目录。"""
    matcher = IgnoreMatcher(config)

    def walk(directory: Path | str, prefix: str) -> Iterator[tuple[str, os.DirEntry[str]]]:
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    name = entry.name
                    if entry.is_dir(follow_symlinks=False):
                        if matcher.skips_directory(prefix, name):
                            continue
                        if (
                            os.name == "nt"
                            and entry.stat(follow_symlinks=False).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
                        ):
                            continue
                        yield from walk(entry.path, f"{prefix}{name}/")
                    elif name.lower().endswith(".md") and entry.is_file(follow_symlinks=False):
                        rel_path = prefix + name
                        if rel_path not in matcher.files:
                            yield rel_path, entry
        except FileNotFoundError:
            # 编辑器保存时可能临时改名。
            return

    yield from walk(root, "")
