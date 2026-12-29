"""经验维护的固定入口、通用流程及仓库个性化规则。"""

from __future__ import annotations

from typing import Literal

from exphub.core.config import ExpHubConfig

WorkflowMode = Literal["builtin", "extend", "replace"]
EXTEND_MARKER = "<!-- exphub:workflow=extend -->"


def maintenance_entry(tool: str = "get_entry_template", *, language: Literal["en", "zh-CN"] = "en") -> str:
    """握手与客户端只分发入口，实际步骤随当前仓库动态读取。"""
    if language == "zh-CN":
        return f"提出归档建议或维护经验库（含分类）前，请调用 ExpHub 的 `{tool}`，遵循返回的 `workflow_hint`、正文模板和生效规则。"
    return (
        "Before proposing an archive or maintaining the experience base (including classification), "
        f"call `{tool}` and follow its current `workflow_hint`, template and active rules."
    )


def get_builtin_workflow_hint(config: ExpHubConfig) -> str:
    """按仓库实际目录配置生成维护流程。"""
    root = config.clean_experience_root()
    if root:
        if config.effective_experience_categories_enabled():
            placement = f"新经验放在 `{root}/<category>/`，最多一层分类，直属 `{root}/` 的条目归入 `root`。"
        else:
            placement = f"新经验放在 `{root}/`，当前未启用子目录分类。"
    elif config.experience_dirs:
        placement = f"优先使用辅助经验目录 {', '.join(config.experience_dirs)}，其他路径按需通过分类清单归类。"
    else:
        placement = "按仓库现有结构选择路径，必要时通过分类清单归类。"

    return (
        "按任务选用以下步骤，遵循用户授权及仓库审阅要求。\n"
        "1. 提议归档前用 `search_experiences` 检索，按需用 `get_document_detail` 展开原文。"
        "用 `find_similar_experiences` 比对拟定标题和摘要，修订时用 `exclude_doc_id` 排除原文。"
        "结合证据决定新建、补充、合并或放弃。\n"
        f"2. {placement}沿用仓库语言和 Markdown 风格，替换模板占位符，仅在既有规范要求时保留 Frontmatter。\n"
        "3. 合并、改名、移动、删除或改变引用目标前，用 `get_document_detail(include_backlinks=True, "
        "include_content=False)` 核对来源。结果截断时补查其余引用，同步修订受影响的链接。\n"
        "4. 新增或更新正文时，用 `validate_draft` 预检仓库相对路径和完整 Markdown，更新用 "
        "`operation=\"update\"`。核对分类、相似项、警告和跳过的检查。草稿查重和预检仅在用户明确授权后"
        "才可开启 `allow_remote_embedding`。完成审阅后写入获准内容。\n"
        "5. 整理待分类文档时用 `list_documents(doc_kind='unclassified')` 盘点，遵守唯一目录约束。"
        "分类方案经用户确认后用 `classify_documents` 应用。\n"
        "6. 保存后运行 `lint_experience_base` 复检全库，核对错误、警告与跳过项。"
    )


def parse_workflow_hint(text: str) -> tuple[WorkflowMode, str]:
    """只有显式标记才启用组合，未标记的旧文件保留完整覆盖语义。"""
    text = text.removeprefix("\ufeff").strip()
    first, _, body = text.partition("\n")
    if first.strip() == EXTEND_MARKER:
        return ("extend", body.strip()) if body.strip() else ("builtin", "")
    return ("replace", text) if text else ("builtin", "")


def format_workflow_file(content: str, mode: str) -> str:
    """保存个性化正文和模式，通用步骤始终由当前版本生成。"""
    if mode not in ("extend", "replace"):
        raise ValueError("维护模式应为 extend 或 replace。")
    text = content.replace("\r\n", "\n").replace("\r", "\n").removeprefix("\ufeff").strip()
    if not text:
        raise ValueError("维护指引不能为空。可点击「恢复默认指引」使用通用流程。")
    if text.partition("\n")[0].strip() == EXTEND_MARKER:
        raise ValueError("请通过模式选择器启用组合，并从正文中移除首行模式标记。")
    return (EXTEND_MARKER + "\n\n" if mode == "extend" else "") + text + "\n"
