"""规模扩容、混合长度文档召回与动态 Linter 检出率基准评测脚本（阶段 1 基线 / 阶段 2 消融共用）。

核心评测维度：
1. 文档嵌套基线（逐层读 README.md）vs ExpHub MCP 渐进展开：上下文字符数、估算 Token 与 IO 轮次；
2. 多形态混合语料召回（短条目 / 长 ## 多章节 / 长 ### 含代码块注释 / 无标题纯自然段长文）与消融对比；
3. 100 / 1,000 / 5,000 篇规模下的建索引耗时与查询 P50 / P95 延迟扩展性曲线；
4. 动态规则 Linter 在已知违规注入集上的精确率、召回率与千级文档扫描耗时。
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from exphub.core.chunker import create_chunker
from exphub.core.config import (
    CustomLintRuleConfig,
    ExpHubConfig,
    LintConfig,
    LintRuleOverride,
    RetrievalConfig,
)
from exphub.core.embedder import Embedder, LocalOnnxEmbedder, NoneEmbedder
from exphub.core.indexer import _make_chunk_snippet, _mean_pool_vectors, reindex_repository
from exphub.core.linter import run_lint
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore, pack_vector, utc_now_iso

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-/]+")

CATEGORIES: tuple[str, ...] = (
    "系统与环境",
    "后端与存储",
    "构建与CI",
    "前端与桌面",
    "机器学习与算力",
    "网络与安全",
    "Agent协作",
    "文档与规范",
)


@dataclass(frozen=True)
class GoldenDocSpec:
    """单篇探针文档定义，用于稳定检验不同 Markdown 结构下的召回表现。"""

    rel_path: str
    category: str
    doc_style: str  # short_structured | long_h2_sections | long_h3_nested | long_headingless
    title: str
    content: str


@dataclass(frozen=True)
class EvalQuerySpec:
    """评测查询定义。"""

    query_id: str
    query_type: str  # exact_lexical | paraphrase_semantic | long_tail_detail | cross_lingual | zero_lexical_semantic
    doc_style: str
    query: str
    expected_doc_id: str


def estimate_tokens(text: str) -> int:
    """估算中英混合文本的近似 Token 数（中文约 0.75 token/字，英文词/符号约 1.15 token/词）。"""
    cjk_count = len(_CJK_CHAR_RE.findall(text))
    ascii_tokens = len(_ASCII_TOKEN_RE.findall(text))
    punct_other = max(0, len(text) - cjk_count - sum(len(m.group(0)) for m in _ASCII_TOKEN_RE.finditer(text)))
    return max(1, math.ceil(cjk_count * 0.75 + ascii_tokens * 1.15 + punct_other * 0.2))


def _percentile(values: Sequence[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(ratio * len(ordered)) - 1))
    return round(float(ordered[idx]), 2)


def _mean(values: Sequence[float]) -> float:
    return round(sum(values) / len(values), 2) if values else 0.0


def _long_background_block(topic: str, domain_notes: Sequence[str]) -> str:
    """生成充实且贴近真实研发记录的前半段上下文（确保长文档正文长度超过 1,600 字符）。"""
    paragraphs = [
        f"在多环境迭代与自动化回归期间，团队在 {topic} 模块反复观察到间歇性波动。"
        "早期排查通常聚焦在基础配置检查、监控指标面板巡检、日志采样与版本对齐，但由于测试环境并发量偏低，"
        "常规压测脚本与静态检查往往难以在第一时间暴露深层边界条件。因此我们系统梳理了从环境前置核验、"
        "默认参数行为、监控指标口径到灰度回滚预案的完整基线，避免每次值班都从零开始重复踩坑。",
        "在常规初始化与健康检查阶段，建议先核对服务启动参数、依赖组件小版本号、操作系统的内核与网络默认配额，"
        "并确认监控埋点采样率与日志级别处于一致状态。历史记录表明，大约四成的误判来源于预发与生产环境的配置漂移、"
        "第三方客户端默认重试倍率不一致或容器资源限额差异；若直接修改核心业务代码往往既无法复现问题，还会引入新的副作用。"
        "此外，多人在同一模块并行交付时，应优先通过只读诊断命令收集现场快照（包括当前进程状态、连接数分布、"
        "最近五分钟错误码直方图以及上下游超时预算），再逐层收敛根因范围。",
        "为了保证排障动作可回滚且不影响线上正常流量，变更前需要明确影响半径与观测指标窗口："
        "第一，所有配置调整必须在单一实例或金丝雀节点验证至少十五分钟，对比 P50、P95、P99 延迟与错误率曲线；"
        "第二，保留变更前的完整配置导出副本与时间戳，确保异常发生时可在三十秒内无损恢复；"
        "第三，将临时应急开关与长期架构治理拆分为两张独立变更单，防止临时绕过逻辑长期遗留在主干配置中。",
        "在历史复盘过程中，团队还专门整理了一套跨部门协同排障的通用观测清单：首先检查近期 24 小时内的全部发布记录、"
        "基础镜像升级记录与配置中心推送历史，排除由外部依赖自动升级引发的行为漂移；其次按主机、可用区、实例分组聚合错误日志，"
        "判断问题是单机宿主机硬件/内核异常还是全集群共性缺陷；再次对照压测基线与日常高峰流量曲线，核实是否存在突发性热点请求、"
        "重试放大风暴或定时离线任务叠加争抢资源。只有在这些共性外围因素逐一排除之后，才适合进入更深层的协议抓包、线程栈采样与底层参数调优。",
        "另外需要注意监控告警的口径一致性：不同监控系统在计算吞吐量、平均延迟和分位延迟时采用的聚合窗口长度（例如 10 秒、1 分钟或 5 分钟）"
        "以及异常样本剔除规则往往存在细微差异。跨团队沟通时应统一附带原始指标查询语句、精确起止时间戳（含时区）、实例主机名与代表性 TraceID，"
        "避免因为图表平滑窗口不一致而产生误导性判断。以上通用基线流程已在日常值班手册中沉淀为前置核对步骤，适用于多数线上稳定性排障场景。",
    ]
    paragraphs.extend(domain_notes)
    return "\n\n".join(paragraphs)


def build_golden_docs_and_queries() -> tuple[list[GoldenDocSpec], list[EvalQuerySpec]]:
    """构造 20 篇覆盖 4 种 Markdown 结构的探针文档及 32 道多难度评测题（零隐私、完全确定性）。"""
    docs: list[GoldenDocSpec] = [
        # ---- 1. short_structured (5 docs, ~350-520 chars) ----
        GoldenDocSpec(
            rel_path="experiences/系统与环境/Windows下PowerShell执行策略受限导致脚本无法运行.md",
            category="系统与环境",
            doc_style="short_structured",
            title="Windows 下 PowerShell 执行策略受限导致脚本无法运行",
            content=(
                "# Windows 下 PowerShell 执行策略受限导致脚本无法运行\n\n"
                "在未调整执行策略的 Windows 终端直接运行 `.ps1` 脚本会报 `PSSecurityException`（禁止运行脚本），"
                "优先仅为当前用户放行本地脚本而非全局关闭校验。\n\n"
                "## 怎样判断与处理\n\n"
                "1. 执行 `Get-ExecutionPolicy -List` 查看各级作用域生效策略。\n"
                "2. 运行 `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned` 仅对当前用户放行本地脚本。\n"
                "3. 临时单次执行可用 `powershell -ExecutionPolicy Bypass -File script.ps1`。\n\n"
                "## 来源与适用条件\n\n"
                "- 适用条件：Windows PowerShell 5.1 及 PowerShell 7；域策略强制覆盖 `MachinePolicy` 时需联系管理员。\n"
                "来源：内部开发机初始化记录 | 更新：2026-11-20\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/后端与存储/SQLite多线程并发写入报database_is_locked怎样处理.md",
            category="后端与存储",
            doc_style="short_structured",
            title="SQLite 多线程并发写入报 database is locked 怎样处理",
            content=(
                "# SQLite 多线程并发写入报 database is locked 怎样处理\n\n"
                "桌面端或本地服务在默认回滚日志模式下并发读写 SQLite 容易触发 `OperationalError: database is locked`，"
                "应组合开启 WAL 模式、设置等待超时与进程内写锁。\n\n"
                "## 怎样判断与处理\n\n"
                "1. 建连后立即执行 `PRAGMA journal_mode = WAL;` 与 `PRAGMA busy_timeout = 5000;`。\n"
                "2. 在 Python 应用层为写事务加 `threading.RLock()`，避免同进程多线程争抢写事务。\n"
                "3. 缩短单个写事务持有时间，禁止在事务块内发起网络或磁盘重 IO。\n\n"
                "## 来源与适用条件\n\n"
                "- 适用条件：本地单机磁盘上的 SQLite 3.35+；不适用于 NFS 等网络共享文件系统。\n"
                "来源：本地索引引擎并发压测 | 更新：2026-11-22\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/构建与CI/Git在Windows换行符CRLF导致Shell脚本在Linux报错.md",
            category="构建与CI",
            doc_style="short_structured",
            title="Git 在 Windows 换行符 CRLF 导致 Shell 脚本在 Linux 报错",
            content=(
                "# Git 在 Windows 换行符 CRLF 导致 Shell 脚本在 Linux 报错\n\n"
                "Windows 检出的 `.sh` 脚本若被 `core.autocrlf=true` 自动转为 CRLF，在 Linux 容器运行会报 `$'\\r': command not found`，"
                "应通过仓库级 `.gitattributes` 强制锁定 LF。\n\n"
                "## 怎样判断与处理\n\n"
                "1. 在仓库根目录 `.gitattributes` 添加 `*.sh text eol=lf` 与 `*.py text eol=lf`。\n"
                "2. 执行 `git add --renormalize .` 刷新索引中的换行规范。\n"
                "3. 现场应急可用 `sed -i 's/\\r$//' entrypoint.sh` 去除回车符。\n\n"
                "## 来源与适用条件\n\n"
                "- 适用条件：Windows 开发、Linux Docker / CI 执行的跨平台仓库。\n"
                "来源：CI 容器构建排障 | 更新：2026-11-18\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/网络与安全/Docker容器访问宿主机本地服务连接被拒绝怎样排查.md",
            category="网络与安全",
            doc_style="short_structured",
            title="Docker 容器访问宿主机本地服务连接被拒绝怎样排查",
            content=(
                "# Docker 容器访问宿主机本地服务连接被拒绝怎样排查\n\n"
                "容器内请求 `127.0.0.1` 指向的是容器自身网络命名空间而非宿主机，导致 `Connection refused`，"
                "需同时修正容器内目标域名与宿主机监听地址。\n\n"
                "## 怎样判断与处理\n\n"
                "1. 容器内改用 `host.docker.internal`（Linux 需在 `docker run` 补充 `--add-host=host.docker.internal:host-gateway`）。\n"
                "2. 确认宿主机服务监听在 `0.0.0.0` 或网桥网卡而非仅 `127.0.0.1`。\n"
                "3. 检查宿主机防火墙是否放行来自 `docker0` 网段的入站端口。\n\n"
                "## 来源与适用条件\n\n"
                "- 适用条件：Docker Desktop（Windows/macOS）及 Linux Docker Engine 20.10+。\n"
                "来源：本地联调网络排障 | 更新：2026-11-19\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/机器学习与算力/PyTorch数据加载多进程在Windows报BrokenPipeError怎样修复.md",
            category="机器学习与算力",
            doc_style="short_structured",
            title="PyTorch 数据加载多进程在 Windows 报 BrokenPipeError 怎样修复",
            content=(
                "# PyTorch 数据加载多进程在 Windows 报 BrokenPipeError 怎样修复\n\n"
                "Windows 多进程默认采用 `spawn` 启动方式，子进程会重新导入主脚本模块；若未保护顶层入口，会无限递归拉起子进程并抛出 `BrokenPipeError`。\n\n"
                "## 怎样判断与处理\n\n"
                "1. 将 `DataLoader` 创建与训练循环放入 `if __name__ == '__main__':` 入口保护块内。\n"
                "2. 确认自定义 `Dataset` 与 `collate_fn` 为顶层可序列化对象，避免使用局部 `lambda`。\n"
                "3. 快速排障时可先设 `num_workers=0` 验证单进程基线，再逐步上调进程数。\n\n"
                "## 来源与适用条件\n\n"
                "- 适用条件：Windows 平台 PyTorch 训练脚本；Linux 默认 `fork` 模式不易暴露该问题。\n"
                "来源：Windows 本地微调排障 | 更新：2026-11-21\n"
            ),
        ),
        # ---- 2. long_h2_sections (5 docs, ~2,000-2,600 chars, key fix > 1,600 chars) ----
        GoldenDocSpec(
            rel_path="experiences/后端与存储/Redis集群主从切换后连接池超时与槽位迁移排查指南.md",
            category="后端与存储",
            doc_style="long_h2_sections",
            title="Redis 集群主从切换后连接池超时与槽位迁移排查指南",
            content=(
                "# Redis 集群主从切换后连接池超时与槽位迁移排查指南\n\n"
                "生产环境 Redis Cluster 执行扩缩容或主节点故障切换时，Java 客户端偶发长达数分钟的请求超时，需从连接池配置、拓扑刷新与重定向触发三层联合排查。\n\n"
                "## 一、集群基础部署与常见连接池基线\n\n"
                + _long_background_block(
                    "Redis 缓存接入层",
                    [
                        "在 Lettuce 客户端默认配置下，单条共享 TCP 连接承载大量并发指令，平时延迟保持在亚毫秒级，CPU 与句柄占用极低。"
                        "运维侧常规检查往往只关注服务端 `cluster_state:ok`、`connected_clients` 以及慢日志 `SLOWLOG`，"
                        "当服务端已经完成选主恢复提供服务时，应用侧却依然持续抛出 `RedisCommandTimeoutException`。",
                    ],
                )
                + "\n\n## 二、常规排查为何容易误判\n\n"
                "开发同学遇到超时后常见动作是调大 `commandTimeout` 或扩大连接池最大连接数，但这两项改动在拓扑缓存陈旧场景下完全无效："
                "客户端依旧把流量发往已经下线或角色降级的旧主节点，直到周期刷新窗口到期或重启应用 Pod 才暂时恢复。\n\n"
                "## 三、槽位迁移触发的隐蔽超时与拓扑刷新修复\n\n"
                "真正根因在于 Lettuce 默认关闭了自适应拓扑刷新与周期拓扑刷新，主从切换后本地路由表未及时感知 `MOVED` / `ASK` 重定向与断连事件：\n"
                "1. 构建 `ClusterTopologyRefreshOptions`，显式开启 `enableAdaptiveRefreshTrigger(MOVED_REDIRECT, ASK_REDIRECT, PERSISTENT_RECONNECTS)`，并设置 `adaptiveRefreshTriggersTimeout(Duration.ofSeconds(15))`。\n"
                "2. 同时启用兜底周期刷新 `enablePeriodicRefresh(Duration.ofSeconds(30))`，防止静默节点变更未被触发。\n"
                "3. 若服务端启用 NAT 或容器虚拟 IP 映射，需设置 `validateClusterNodeMembership(false)` 避免节点握手阶段因地址不一致拒绝更新路由表。\n\n"
                "## 四、来源与适用条件\n\n"
                "- 适用条件：Spring Data Redis + Lettuce 6.x 连接 Redis Cluster 6/7；单机哨兵模式不涉及槽位迁移。\n"
                "来源：履约缓存故障演练复盘 | 更新：2026-11-24\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/后端与存储/MySQL长事务导致Undo日志暴涨与磁盘打满的在线应急手册.md",
            category="后端与存储",
            doc_style="long_h2_sections",
            title="MySQL 长事务导致 Undo 日志暴涨与磁盘打满的在线应急手册",
            content=(
                "# MySQL 长事务导致 Undo 日志暴涨与磁盘打满的在线应急手册\n\n"
                "高频更新库在业务低峰期突然出现磁盘使用率飙升至 90% 以上，业务数据行数并未明显增长，通常是未提交长事务阻塞 InnoDB Purge 线程所致。\n\n"
                "## 一、InnoDB MVCC 与磁盘容量监控基线\n\n"
                + _long_background_block(
                    "核心订单关系型数据库",
                    [
                        "InnoDB 为支持可重复读隔离级别下的多版本并发控制（MVCC），会把行更新前的旧版本保存在 Undo 表空间中。"
                        "正常情况下后台 Purge 线程会持续清理不再被任何活跃 ReadView 引用的历史版本，表空间文件大小保持稳定。",
                    ],
                )
                + "\n\n## 二、长事务堆积的典型前兆指标\n\n"
                "在磁盘告急前数小时，`SHOW ENGINE INNODB STATUS` 中的 `History list length` 会持续攀升至数百万甚至上千万级；"
                "此时即使删掉部分归档表数据，也无法回收已被独立 Undo 表空间占用的物理磁盘空间。\n\n"
                "## 三、在线截断 Undo 表空间与慢查隔离步骤\n\n"
                "定位与无损止血步骤如下：\n"
                "1. 执行 `SELECT trx_id, trx_mysql_thread_id, trx_started, trx_query FROM information_schema.innodb_trx ORDER BY trx_started ASC;` 锁定持续数小时的睡眠连接或报表导出会话，确认业务影响后 `KILL` 对应线程释放 ReadView。\n"
                "2. 检查并动态开启 `SET GLOBAL innodb_undo_log_truncate = ON;` 与 `SET GLOBAL innodb_max_undo_log_size = 1073741824;`（1 GiB），待 Purge 追平后引擎会自动在线截断膨胀的 `undo_001` / `undo_002` 表空间文件。\n"
                "3. 长期治理需将分析型大查询强制路由至只读从库，并在连接池层配置 `max_execution_time` 与空闲事务超时。\n\n"
                "## 四、来源与适用条件\n\n"
                "- 适用条件：MySQL 8.0+（独立 Undo 表空间默认启用）；MySQL 5.7 需预先在初始化时配置 `innodb_undo_tablespaces >= 2` 才支持在线截断。\n"
                "来源：数据库磁盘容量治理复盘 | 更新：2026-11-23\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/构建与CI/Maven多模块构建出现依赖传递冲突与NoSuchMethodError排查.md",
            category="构建与CI",
            doc_style="long_h2_sections",
            title="Maven 多模块构建出现依赖传递冲突与 NoSuchMethodError 排查",
            content=(
                "# Maven 多模块构建出现依赖传递冲突与 NoSuchMethodError 排查\n\n"
                "大型多模块 Java 服务编译完全通过，但部署启动后在运行路径上突然抛出 `NoSuchMethodError` 或 `ClassNotFoundException`，"
                "根因多为 Maven 最短路径优先仲裁选中了不兼容的旧版本传递依赖。\n\n"
                "## 一、多模块 POM 继承与依赖仲裁机制说明\n\n"
                + _long_background_block(
                    "Java 多模块构建流水线",
                    [
                        "Maven 解析依赖树时遵循“路径最短优先，同路径声明顺序优先”原则，而非自动选择语义化版本号更高的依赖。"
                        "当某个内部二方库直接引入了老版本 Guava、Netty 或 Jackson，而主工程通过三层传递才依赖新版本时，编译期 IDE 提示往往与最终 Fat Jar 打包结果存在偏差。",
                    ],
                )
                + "\n\n## 二、为何仅看 pom.xml 难以发现隐藏冲突\n\n"
                "由于父 POM 中的 `dependencyManagement` 与子模块局部声明叠加，肉眼阅读 POM 很难判断最终打入 `BOOT-INF/lib` 的真实版本，"
                "盲目添加 `<exclusion>` 还会误删其他组件所需的间接依赖。\n\n"
                "## 三、字节码级定位与 Enforcer 编译期门禁方案\n\n"
                "推荐按“定位真实来源 → 统一锁版 → 门禁拦截”三步闭环：\n"
                "1. 运行 `mvn dependency:tree -Dverbose -Dincludes=com.google.guava:guava` 查看被 `omitted for conflict` 丢弃的高版本路径。\n"
                "2. 在报错容器内对目标类执行 `javap -cp app.jar -v <ClassName>` 或通过 Arthas `sc -d <ClassName>` 确认实际加载的 Jar 路径与方法签名。\n"
                "3. 在父 POM 统一用 `dependencyManagement` 锁定高版本，并接入 `maven-enforcer-plugin` 启用 `requireUpperBoundDeps` 规则，在 CI 编译阶段直接阻断低版本覆盖高版本的依赖退化。\n\n"
                "## 四、来源与适用条件\n\n"
                "- 适用条件：Apache Maven 3.8+ 多模块工程；Gradle 工程对应可使用 `dependencyInsight` 与 `failOnVersionConflict()`。\n"
                "来源：微服务依赖治理记录 | 更新：2026-11-22\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/前端与桌面/WebView2桌面客户端白屏与跨线程UI死锁排查实录.md",
            category="前端与桌面",
            doc_style="long_h2_sections",
            title="WebView2 桌面客户端白屏与跨线程 UI 死锁排查实录",
            content=(
                "# WebView2 桌面客户端白屏与跨线程 UI 死锁排查实录\n\n"
                "基于 Python `pywebview` 封装 Windows 桌面客户端时，常见问题集中在冷启动白屏等待、窗口关闭按钮拦截卡死以及系统关机时阻止注销。\n\n"
                "## 一、本地 Web 桌面容器启动架构概述\n\n"
                + _long_background_block(
                    "Windows 原生桌面工作台",
                    [
                        "桌面启动器通常在后台线程启动 Starlette/Uvicorn 本地回环服务，在主线程初始化 Edge WebView2 宿主窗口。"
                        "如果主线程先阻塞等待 HTTP 服务就绪再创建窗体，用户点击快捷方式后会经历数秒无视觉反馈的空窗期；"
                        "而如果过早加载 URL，又会在服务端未绑定端口时出现网络错误白屏。",
                    ],
                )
                + "\n\n## 二、白屏与启动反馈的并行化处理\n\n"
                "通过在进入重依赖导入前弹出极轻量原生启动卡，并让窗口先渲染内嵌暗色加载页、待 `/api/health` 探测通过后再执行 `win.load_url(url)`，"
                "可以彻底消除白屏闪烁并把首帧视觉反馈压低至 60 毫秒以内。\n\n"
                "## 三、WinForms 关闭事件重入死锁与延迟隐藏方案\n\n"
                "接入系统托盘“点关闭隐藏到后台”功能时，若直接在 `win.events.closing` 回调内部同步调用 `win.hide()`，WinForms UI 线程会触发重入死锁导致整个窗口假死无响应：\n"
                "1. 在 `closing` 回调中仅返回 `False` 取消销毁，并使用 `threading.Timer(0.02, hide_window)` 将隐藏动作延迟抛给独立线程，彻底规避 WinForms `Closing` 事件重入锁。\n"
                "2. 为托盘消息窗口额外处理 `WM_QUERYENDSESSION` 与 `WM_ENDSESSION`，在 Windows 关机或注销时主动放行真实销毁，防止客户端阻塞系统关机。\n"
                "3. 同时监听 `RegisterWindowMessageW('TaskbarCreated')`，当 Explorer 崩溃重启后自动重新调用 `Shell_NotifyIconW(NIM_ADD)` 恢复托盘图标。\n\n"
                "## 四、来源与适用条件\n\n"
                "- 适用条件：Windows 10/11 + `pywebview` (WinForms + WebView2 后端) + Win32 `ctypes` 托盘。\n"
                "来源：原生桌面客户端稳定性排障 | 更新：2026-11-29\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/机器学习与算力/ONNXRuntime在CPU端推理内存持续攀升的排查与Arena调优.md",
            category="机器学习与算力",
            doc_style="long_h2_sections",
            title="ONNX Runtime 在 CPU 端推理内存持续攀升的排查与 Arena 调优",
            content=(
                "# ONNX Runtime 在 CPU 端推理内存持续攀升的排查与 Arena 调优\n\n"
                "在无独立 GPU 的开发机上常驻本地 Embedding 推理服务时，ONNX Runtime 的默认内存池分配策略容易导致常驻内存膨胀至 300 MiB 以上且推理结束后迟迟不归还操作系统。\n\n"
                "## 一、端侧轻量语义推理的资源约束背景\n\n"
                + _long_background_block(
                    "端侧本地向量推理模块",
                    [
                        "个人开发者本机通常同时开启 IDE、浏览器、Docker 与多个编码智能体，对后台常驻工具的内存极其敏感。"
                        "虽然 `bge-small-zh-v1.5` 量化或 FP32 权重文件本身仅有数十至百余 MB，但加载后经过推理会话图优化与中间张量缓冲，进程工作集会成倍放大。",
                    ],
                )
                + "\n\n## 二、为何单纯调用 gc.collect() 无法释放峰值内存\n\n"
                "实测发现只要 `InferenceSession` 实例依然被缓存对象强引用，ONNX Runtime 默认的 BFCArena 内存池会持续按倍增策略保留已分配的内存页以复用下一次推理，"
                "即便外部 Python 变量已经出作用域，WorkingSet RSS 仍停留在峰值附近。\n\n"
                "## 三、BFCArena 内存池策略与闲置 TTL 自动卸载方案\n\n"
                "经过分阶段 WorkingSet 采样验证，兼顾查询延迟与低常驻内存的落地做法为：\n"
                "1. 冷路径严格禁止实例化模型：静态体检、文档列表、状态查看与后台文件监听全程使用空实现（0 MB 模型加载）。\n"
                "2. 热查询采用懒加载并启动守护计时器，空闲超过 `idle_ttl_seconds` 后主动解除 `InferenceSession` 强引用并执行 `gc.collect()`，实测可归还约 67% 的增量工作集内存。\n"
                "3. 对极度内存受限环境，可在 `SessionOptions` 中关闭 `enable_cpu_mem_arena = False` 或在推理后调用 `shrink_memory_arena` 抑制峰值膨胀，代价是单次推理延迟略增 10%~20%。\n\n"
                "## 四、来源与适用条件\n\n"
                "- 适用条件：Windows / Linux CPU 端 `onnxruntime` + `fastembed` 本地向量服务。\n"
                "来源：本地语义引擎内存治理实测 | 更新：2026-11-26\n"
            ),
        ),
        # ---- 3. long_h3_nested (5 docs, ### headings + fenced code blocks with # comments) ----
        GoldenDocSpec(
            rel_path="experiences/系统与环境/Nginx反向代理SSE流式接口被缓冲导致输出卡顿排查.md",
            category="系统与环境",
            doc_style="long_h3_nested",
            title="Nginx 反向代理 SSE 流式接口被缓冲导致输出卡顿排查",
            content=(
                "# Nginx 反向代理 SSE 流式接口被缓冲导致输出卡顿排查\n\n"
                "大模型问答或 MCP 流式推送接口直连后端时逐字流畅返回，经过 Nginx 反向代理后却憋住几十秒才一次性吐出全部文本。\n\n"
                "### 背景与常规网络链路核验\n\n"
                + _long_background_block(
                    "流式接口网关代理层",
                    [
                        "排查初期容易怀疑后端模型推理慢或浏览器 EventSource 解析异常，但在容器内直接 `curl -N http://127.0.0.1:8000/stream` 观察到事件逐条即时到达，从而将问题锁定在中间反向代理层。",
                    ],
                )
                + "\n\n### 示例配置片段（含注释校验）\n\n"
                "```nginx\n"
                "# 注意：以下注释行不能被切分器误识别为 Markdown 标题\n"
                "location /api/stream {\n"
                "    # 启用 HTTP/1.1 长连接并清空 Connection 头\n"
                "    proxy_http_version 1.1;\n"
                "    proxy_set_header Connection \"\";\n"
                "    proxy_pass http://upstream_backend;\n"
                "}\n"
                "```\n\n"
                "### 关闭代理缓冲与防止长连接误断的关键参数\n\n"
                "Nginx 默认开启响应缓冲（`proxy_buffering on`）且会攒满 4k/8k 缓冲区再下发，导致 SSE 实时流被截留：\n"
                "1. 在对应 `location` 显式配置 `proxy_buffering off;`、`proxy_cache off;` 与 `chunked_transfer_encoding on;`。\n"
                "2. 若无法修改全局网关配置，可在后端 HTTP 响应头直接返回 `X-Accel-Buffering: no` 与 `Cache-Control: no-cache`，Nginx 会按请求粒度即时禁用缓冲。\n"
                "3. 同时调大 `proxy_read_timeout 300s;` 并让服务端每 15 秒发送一条 `: keep-alive\\n\\n` 注释心跳，防止中间层空闲超时断链。\n\n"
                "### 适用条件与来源\n\n"
                "- 适用条件：Nginx 1.18+ / OpenResty 代理 `text/event-stream` 与 `streamable-http` 流式接口。\n"
                "来源：AI 网关流式推送排障 | 更新：2026-11-25\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/后端与存储/Kafka消费者频繁Rebalance导致消息重复消费排查.md",
            category="后端与存储",
            doc_style="long_h3_nested",
            title="Kafka 消费者频繁 Rebalance 导致消息重复消费排查",
            content=(
                "# Kafka 消费者频繁 Rebalance 导致消息重复消费排查\n\n"
                "大促高峰期消费组频繁触发重平衡，消费延迟飙升并伴随大量重复处理日志，通常是因为单批业务处理耗时超过了拉取间隔上限。\n\n"
                "### 消费组运行现象与常规排查路径\n\n"
                + _long_background_block(
                    "异步消息消费集群",
                    [
                        "业务日志里频繁出现 `CommitFailedException: Offset commit cannot be completed since the consumer is not part of an active group`，"
                        "监控显示各节点 CPU 与网络带宽均未打满，但分区所有权每几分钟就在实例之间反复漂移。",
                    ],
                )
                + "\n\n### 消费者配置参考片段\n\n"
                "```properties\n"
                "# 禁止把代码注释当成 Markdown 一级标题\n"
                "enable.auto.commit=false\n"
                "# 缩小单次拉取批量，确保处理耗时稳定可控\n"
                "max.poll.records=50\n"
                "```\n\n"
                "### 根治 Rebalance 风暴的参数组合与协作式分配策略\n\n"
                "核心矛盾在于 `max.poll.records` 偏大导致两轮 `poll()` 间隔突破 `max.poll.interval.ms`，协调者判定该实例失活并将其踢出消费组：\n"
                "1. 调小 `max.poll.records`（如 500 降至 50）并结合业务单条耗时合理上调 `max.poll.interval.ms`（默认 300000 ms），保证每批最坏耗时远低于阈值。\n"
                "2. 合理区分心跳超时 `session.timeout.ms`（负责探活）与 `max.poll.interval.ms`（负责消费进度），避免误把网络抖动与慢消费混为一谈。\n"
                "3. 将分区分配策略切换为 `CooperativeStickyAssignor`（增量协作重平衡），避免单节点重启触发全组 Stop-The-World 式的分区全部回收重分配。\n\n"
                "### 适用条件与来源\n\n"
                "- 适用条件：Apache Kafka 2.4+ 客户端与 Broker 集群。\n"
                "来源：履约异步消息稳定性治理 | 更新：2026-11-24\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/网络与安全/gRPC长连接经过四层负载均衡静默断开的保活配置指南.md",
            category="网络与安全",
            doc_style="long_h3_nested",
            title="gRPC 长连接经过四层负载均衡静默断开的保活配置指南",
            content=(
                "# gRPC 长连接经过四层负载均衡静默断开的保活配置指南\n\n"
                "跨机房微服务通过 gRPC 通信时，低频接口在空闲几分钟后的首次调用总是报 `UNAVAILABLE: Connection reset by peer` 或触发高尾延迟。\n\n"
                "### HTTP/2 长连接复用与网关空闲回收现象\n\n"
                + _long_background_block(
                    "跨区域 RPC 通信链路",
                    [
                        "gRPC 基于 HTTP/2 单连接多路复用设计，本意是减少握手开销；但中间的四层负载均衡（L4 LB / NAT 网关）通常会维护 60~120 秒的 TCP 会话表，"
                        "空闲超时后直接静默清理映射且不向两端发送 RST，客户端直到下一次发包重传超时才察觉连接已死。",
                    ],
                )
                + "\n\n### 客户端通道保活代码示例\n\n"
                "```python\n"
                "# 配置 HTTP/2 Keepalive Ping 防止中间 NAT 静默断链\n"
                "options = [\n"
                "    # 每 40 秒发送一次保活探测\n"
                "    ('grpc.keepalive_time_ms', 40000),\n"
                "    ('grpc.keepalive_timeout_ms', 10000),\n"
                "]\n"
                "```\n\n"
                "### 避免触发 ENHANCE_YOUR_CALM 的双端 Keepalive 对齐方案\n\n"
                "仅在客户端把保活周期设得很短会引发更隐蔽的故障——服务端主动发送 HTTP/2 `GOAWAY` 附带 `ENHANCE_YOUR_CALM (too_many_pings)` 强制踢断连接：\n"
                "1. 客户端设置 `grpc.keepalive_time_ms` 小于四层网关空闲超时（如 40s），同时设置 `grpc.keepalive_permit_without_calls = 1` 确保无在途请求时仍持续探活。\n"
                "2. 服务端必须同步放宽 `grpc.http2.min_ping_interval_without_data_ms`（例如设为 20s）与 `grpc.keepalive_permit_without_calls = 1`，防止误判客户端 ping 过于频繁。\n"
                "3. 配合设置 `grpc.max_connection_age_ms` 定期优雅轮换长连接，兼顾新扩容后端节点的流量再均衡。\n\n"
                "### 适用条件与来源\n\n"
                "- 适用条件：gRPC Core (Python/C++/Go/Java) 经由云厂商 L4 SLB / NAT 网关部署场景。\n"
                "来源：RPC 尾延迟优化记录 | 更新：2026-11-23\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/Agent协作/多智能体MCP沙箱只读模式触发工具审批拦截的治理实践.md",
            category="Agent协作",
            doc_style="long_h3_nested",
            title="多智能体 MCP 沙箱只读模式触发工具审批拦截的治理实践",
            content=(
                "# 多智能体 MCP 沙箱只读模式触发工具审批拦截的治理实践\n\n"
                "本地开发的 MCP Server 在交互窗口能正常运行，但切换到非交互或只读沙箱（如 `codex exec --sandbox read-only`）时工具调用直接被策略拒绝。\n\n"
                "### 沙箱审批拦截现象与协议背景\n\n"
                + _long_background_block(
                    "本地 MCP 工具集成层",
                    [
                        "早期实现 MCP 工具时通常只关注函数签名与文档字符串，忽略了 MCP 规范中可选的工具元信息注解字段。"
                        "在严格沙箱策略下，宿主客户端无法仅凭函数名推断该工具是否会修改磁盘或访问公网，因此默认将其视作潜在写操作并拦截等待人工确认。",
                    ],
                )
                + "\n\n### Python MCP SDK v2 注解声明示例\n\n"
                "```python\n"
                "# 为只读本地检索工具显式声明安全边界\n"
                "from mcp.types import ToolAnnotations\n"
                "# 禁止外部网络副作用与破坏性修改\n"
                "READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False)\n"
                "```\n\n"
                "### 完整 ToolAnnotations 四元组与双保险协同方案\n\n"
                "消除审批摩擦并提升盲测主动召回率的关键配置如下：\n"
                "1. 对所有纯查询工具显式声明 `ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)`，让宿主客户端识别为安全本地只读调用。\n"
                "2. 对写入类工具严格区分 `read_only_hint=False` 并按需标注 `idempotent_hint`（如幂等覆盖写为 `True`，追加遥测为 `False`），既不误伤权限审计也不过度放权。\n"
                "3. 在 MCP 握手阶段动态注入受控长度的领域元数据摘要，与用户级指令区块形成双保险，实测可大幅削减外部盲搜并降低四成以上 Token 消耗。\n\n"
                "### 适用条件与来源\n\n"
                "- 适用条件：MCP SDK v2 (`MCPServer`) 对接支持 `ToolAnnotations` 的编码智能体客户端。\n"
                "来源：多端 MCP 消融实测复盘 | 更新：2026-11-26\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/构建与CI/GitHubActions跨平台构建缓存命中率低与路径失效治理.md",
            category="构建与CI",
            doc_style="long_h3_nested",
            title="GitHub Actions 跨平台构建缓存命中率低与路径失效治理",
            content=(
                "# GitHub Actions 跨平台构建缓存命中率低与路径失效治理\n\n"
                "在 GitHub Actions 矩阵构建（Windows + Linux）中启用了依赖缓存，但每次 PR 仍然全量重新下载 Python/Node 依赖，导致单次 CI 耗时翻倍。\n\n"
                "### 跨平台矩阵构建缓存未命中现状\n\n"
                + _long_background_block(
                    "跨平台持续集成流水线",
                    [
                        "流水线日志中 `Cache restored from key` 反复失败或出现缓存体积膨胀超过 10 GB 上限被自动驱逐，"
                        "开发者误以为是 GitHub 缓存服务抖动，实际上多数由缓存键设计与工作目录差异引起。",
                    ],
                )
                + "\n\n### Workflow 缓存配置片段\n\n"
                "```yaml\n"
                "# 按操作系统与锁文件哈希构造确定性缓存键\n"
                "- uses: astral-sh/setup-uv@v5\n"
                "  with:\n"
                "    # 启用自动裁剪防止缓存无限增长\n"
                "    enable-cache: true\n"
                "```\n\n"
                "### 缓存键隔离、uv 裁剪与路径规范化落地清单\n\n"
                "将跨平台缓存命中率稳定拉升至 90% 以上的核心要点：\n"
                "1. 缓存键必须显式包含 `${{ runner.os }}` 与 Python 主次版本号，避免 Windows 与 Linux 互读二进制 wheel 导致解压报错或缓存击穿。\n"
                "2. 使用 `hashFiles('**/uv.lock')` 时统一使用 POSIX 正斜杠而非反斜杠，并在结束步骤执行 `uv cache prune --ci` 仅保留构建必需归档，避免缓存体积膨胀触发 LRU 驱逐。\n"
                "3. 将测试产生的临时 SQLite 与覆盖率文件输出到 `runner.temp` 而非被缓存目录，防止动态临时文件反复改写导致无效回写上传。\n\n"
                "### 适用条件与来源\n\n"
                "- 适用条件：GitHub Actions `windows-latest` + `ubuntu-latest` 矩阵配合 `uv` / `pip` 构建。\n"
                "来源：开源仓库 CI 提速实践 | 更新：2026-11-27\n"
            ),
        ),
        # ---- 4. long_headingless (5 docs, ZERO #/##/### headings anywhere!) ----
        GoldenDocSpec(
            rel_path="experiences/系统与环境/Linux服务器句柄耗尽报TooManyOpenFiles的现场止血记录.md",
            category="系统与环境",
            doc_style="long_headingless",
            title="Linux 服务器句柄耗尽报 Too many open files 的现场止血记录",
            content=(
                "Linux 线上服务在高并发期间突发报错 Too many open files，接口大面积返回 502 且无法新建下游连接。\n\n"
                + _long_background_block(
                    "Linux 线上接入节点",
                    [
                        "值班人员第一反应通常是登录机器执行 `ulimit -n 65535` 并修改 `/etc/security/limits.conf`，"
                        "但重启 systemd 托管的服务进程后查看 `/proc/<pid>/limits` 却发现 Max open files 依然顽固停留在 1024 或 4096，故障毫无缓解。",
                    ],
                )
                + "\n\n"
                "这里最容易踩坑的地方在于 systemd 启动的守护进程默认不读取 `/etc/security/limits.conf` 的 PAM 限制，必须通过 systemd 单元配置单独覆盖。"
                "同时，在盲目调高上限之前一定要先区分是“正常高并发连接数超出配额”还是“代码未关闭文件/Socket 导致的句柄持续泄漏”。\n\n"
                "现场精准定位与彻底止血步骤分为两步：首先运行 `lsof -n -p <pid> | awk '{print $5}' | sort | uniq -c | sort -nr` 统计该进程按类型分布的句柄数量，"
                "如果 `CLOSE_WAIT` 套接字或 `deleted` 临时文件持续单调增长，则确认属于资源泄漏，需优先排查 HTTP 客户端连接未关闭或临时文件句柄未进 `with` 上下文。"
                "如果属于正常高并发业务需求，则在 `/etc/systemd/system/<service>.service.d/override.conf` 中显式写入 `[Service]` 下的 `LimitNOFILE=65535`，"
                "执行 `systemctl daemon-reload && systemctl restart <service>` 后复核 `/proc/<pid>/limits` 确认生效，并同步检查内核全局上限 `fs.file-max`。\n\n"
                "适用条件：CentOS / Ubuntu 等采用 systemd 托管服务的 Linux 生产环境；容器化场景还需核对宿主机 Docker daemon 默认 `default-ulimits`。来源：生产网关应急复盘 | 更新：2026-11-20\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/后端与存储/Elasticsearch分片不均衡与磁盘水印触发只读锁恢复笔记.md",
            category="后端与存储",
            doc_style="long_headingless",
            title="Elasticsearch 分片不均衡与磁盘水印触发只读锁恢复笔记",
            content=(
                "日志检索集群在磁盘告警清理完历史索引后，应用端写入 Elasticsearch 仍然持续报错 ClusterBlockException forbidden [FORBIDDEN/12/index read-only / allow delete (api)]。\n\n"
                + _long_background_block(
                    "全文检索与日志分析集群",
                    [
                        "很多同学发现磁盘使用率降回 70% 以下后，以为集群会自动恢复正常写入，于是反复重启采集端 Logstash 或 Filebeat，"
                        "却忽略了 Elasticsearch 在磁盘突破洪水阶段水印后给索引打上的持久化元数据块锁不会在某些版本中自动解除。",
                    ],
                )
                + "\n\n"
                "理解三档磁盘水位线是排查此类故障的基础：低水位（85%）停止向该节点分配新分片，高水位（90%）尝试把分片迁出该节点，"
                "而洪水阶段水位 `cluster.routing.allocation.disk.watermark.flood_stage`（默认 95%）一旦触发，集群会强制对受影响索引加上 `read_only_allow_delete` 只读保护锁以防节点彻底写爆损坏数据。\n\n"
                "清理磁盘空间并确保各数据节点可用空间回到低水位线以下后，必须手动调用索引设置接口解除只读锁："
                "执行 `PUT /_all/_settings` 传入 JSON 体 `{\"index.blocks.read_only_allow_delete\": null}`（注意是显式置 `null` 而非仅设为 `false`，以便彻底清除覆盖项）。"
                "随后通过 `_cat/allocation?v` 核查各节点分片与磁盘分布是否重新均衡，并在 ILM 生命周期策略中设置按单分片 30~50 GB 自动 Rollover 与过期删除，从源头避免再次触碰 95% 洪水线。\n\n"
                "适用条件：Elasticsearch 7.x / 8.x 集群运维（7.4+ 在磁盘恢复后支持自动解锁，但手动锁或低版本/跨版本升级集群仍需显式置 null）。来源：日志集群故障恢复记录 | 更新：2026-11-21\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/网络与安全/TLS双向认证证书链不完整导致Java客户端握手失败复盘.md",
            category="网络与安全",
            doc_style="long_headingless",
            title="TLS 双向认证证书链不完整导致 Java 客户端握手失败复盘",
            content=(
                "外部合作方更换 HTTPS 证书后，浏览器和 curl 访问均显示正常，但 Java 后端调用该接口持续抛出 SSLHandshakeException: PKIX path building failed。\n\n"
                + _long_background_block(
                    "外部 HTTPS 接口集成网关",
                    [
                        "由于 Chrome 浏览器具备 AIA（Authority Information Access）自动补全下载中间证书的能力，运维同学在浏览器里看到绿色小锁便断定证书完全没问题，"
                        "进而错误地引导研发去往 JVM `cacerts` 里反复导入根证书，结果重启应用后依然报 `unable to find valid certification path to requested target`。",
                    ],
                )
                + "\n\n"
                "实际上 Java 的默认 JSSE 信任管理器不会像浏览器那样自动联网拉取缺失的中间 CA 证书，如果服务端 Nginx 或网关只配置了叶子站点证书而漏拼接了中间证书链，"
                "就会出现“浏览器正常但 Java / Python 严格校验客户端全部握手失败”的典型分裂现象。\n\n"
                "快速核验只需在终端执行 `openssl s_client -connect target.example.com:443 -servername target.example.com -showcerts`，观察返回的 `Certificate chain` 列表是否只包含 depth=0 的站点证书而缺少 depth=1 的中间 CA 颁发者。"
                "正确修复方式是由服务端改用完整的 `fullchain.pem`（拼接顺序必须严格为：站点叶子证书在前、中间 CA 证书在后，无需包含根证书），切勿在客户端草率禁用主机名校验或信任全部证书。"
                "若同时启用 mTLS 双向认证，还需核对客户端 KeyStore 的私钥与证书链顺序是否完整。\n\n"
                "适用条件：JDK 11/17/21、Python `ssl`、Go TLS 客户端对接配置不当的 HTTPS 服务端。来源：第三方支付通道证书切换复盘 | 更新：2026-11-22\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/前端与桌面/浏览器EventSource重连风暴与服务端连接泄漏复盘笔记.md",
            category="前端与桌面",
            doc_style="long_headingless",
            title="浏览器 EventSource 重连风暴与服务端连接泄漏复盘笔记",
            content=(
                "内部运维看板使用原生 EventSource 订阅实时状态推送，某次后端短暂发布重启后，监控发现前端不断以极高频率重建 SSE 连接，导致网关并发连接数翻了十倍。\n\n"
                + _long_background_block(
                    "实时监控 Web 看板前端",
                    [
                        "最初排查以为是浏览器标签页过多或者 WebSocket 心跳配置失误，但抓包观察到每个打开的页面在收到服务端 503 或断链后，"
                        "都会在约三秒后齐刷刷发起新一轮建连请求，同时业务代码里又手写了一套额外定时重连逻辑，两者叠加瞬间放大了重连雪崩。",
                    ],
                )
                + "\n\n"
                "根据浏览器原生 SSE 规范，EventSource 在网络中断或收到非 204 的 5xx 响应后会自动无限重连，且默认退避间隔很短；如果前端代码再在 `onerror` 里手动 `new EventSource()` 却忘记关闭旧实例，就会造成单标签页同时挂起几十条僵尸流。\n\n"
                "彻底治理需要前后端协同遵守三项协议约定：第一，服务端在每条事件中输出递增 `id:` 并在重连请求头读取 `Last-Event-ID` 做断点续传，同时在首包下发 `retry: 5000`（毫秒）控制浏览器退避节奏；"
                "第二，当服务端希望主动终止流（例如任务已完成或鉴权失效）时，应返回 HTTP `204 No Content` 状态码，浏览器规范规定收到 204 会立即永久停止自动重连；"
                "第三，前端在页面卸载、切出组件或重新建连前必须显式调用 `es.close()`，绝不在 `onerror` 中盲目新建第二个实例。\n\n"
                "适用条件：现代浏览器原生 `EventSource` 对接 Starlette / FastAPI / Spring WebFlux SSE 接口。来源：实时看板稳定性治理 | 更新：2026-11-25\n"
            ),
        ),
        GoldenDocSpec(
            rel_path="experiences/机器学习与算力/分布式训练NCCL集合通信超时挂死的网络隔离排查笔记.md",
            category="机器学习与算力",
            doc_style="long_headingless",
            title="分布式训练 NCCL 集合通信超时挂死的网络隔离排查笔记",
            content=(
                "双机多卡运行 PyTorch DDP 分布式训练时，各节点单卡数据加载与前向计算都正常，但一进入首次梯度同步就会彻底卡死并在三十分钟后抛出 Watchdog caught collective operation timeout。\n\n"
                + _long_background_block(
                    "多机多卡分布式训练集群",
                    [
                        "由于训练脚本没有报错退出，初期很难分清是某张 GPU 显存死锁、数据样本数不对齐还是节点间网络通信不通。"
                        "实测用 `ping` 检测两台宿主机管理网 IP 完全互通，进一步掩盖了容器虚拟网卡被 NCCL 自动误选的真实问题。",
                    ],
                )
                + "\n\n"
                "多机宿主机上往往同时存在 `eth0`、`ib0`、`docker0` 以及多个虚拟网桥，如果不显式指定通信网卡，NCCL 自动探测可能选中彼此无法路由的 `docker0` 私有网段，"
                "导致 AllReduce 建链握手静默挂起，直到默认 1800 秒看门狗超时才释放进程，白白浪费昂贵的云卡计费时长。\n\n"
                "标准定位与隔离做法是在启动前导出三项关键环境变量：先设置 `NCCL_DEBUG=INFO` 与 `TORCH_NCCL_BLOCKING_WAIT=1` 让通信异常快速暴露具体建链网卡和报错栈；"
                "随后通过 `NCCL_SOCKET_IFNAME=eth0`（排除虚拟桥接网卡，也可写 `^docker0,lo`）强制绑定真实高速业务网卡；"
                "如果所在云主机未配置 InfiniBand 或 RDMA 驱动异常，需显式设置 `NCCL_IB_DISABLE=1` 回退至稳定 TCP Socket 通道，并在正式训练前先跑一条十秒的 `all_reduce` 连通性自检脚本确认各 rank 握手通过。\n\n"
                "适用条件：多机 PyTorch DDP / DeepSpeed + NCCL 2.x 训练环境（尤其含 Docker 容器与多网卡云主机）。来源：多机训练排障实录 | 更新：2026-11-26\n"
            ),
        ),
    ]

    queries: list[EvalQuerySpec] = [
        # ---- short_structured (8 queries) ----
        EvalQuerySpec("S01", "exact_lexical", "short_structured", "PowerShell PSSecurityException RemoteSigned CurrentUser", docs[0].rel_path),
        EvalQuerySpec("S02", "paraphrase_semantic", "short_structured", "Windows 运行本地脚本被系统安全策略拦住了怎么只给自己放行", docs[0].rel_path),
        EvalQuerySpec("S03", "exact_lexical", "short_structured", "SQLite OperationalError database is locked WAL busy_timeout", docs[1].rel_path),
        EvalQuerySpec("S04", "cross_lingual", "short_structured", "Fix SQLite concurrent multi-thread write lock error using WAL mode", docs[1].rel_path),
        EvalQuerySpec("S05", "exact_lexical", "short_structured", "Git Windows CRLF $'\\r': command not found gitattributes eol=lf", docs[2].rel_path),
        EvalQuerySpec("S06", "paraphrase_semantic", "short_structured", "在 Windows 写的 Shell 脚本放到 Linux 容器里跑报非法回车符怎么统一规范", docs[2].rel_path),
        EvalQuerySpec("S07", "paraphrase_semantic", "short_structured", "Docker 容器里面连不上宿主机本地启动的后端端口怎么排查", docs[3].rel_path),
        EvalQuerySpec("S08", "cross_lingual", "short_structured", "PyTorch DataLoader multiprocessing BrokenPipeError spawn on Windows", docs[4].rel_path),
        # ---- long_h2_sections (8 queries: 5 long_tail_detail + 2 paraphrase + 1 cross_lingual) ----
        EvalQuerySpec("H2_01", "long_tail_detail", "long_h2_sections", "ClusterTopologyRefreshOptions enableAdaptiveRefreshTrigger MOVED_REDIRECT validateClusterNodeMembership", docs[5].rel_path),
        EvalQuerySpec("H2_02", "paraphrase_semantic", "long_h2_sections", "Redis 集群主从切完以后服务端已经恢复但 Java 客户端路由表一直过期报超时怎么开自动刷新", docs[5].rel_path),
        EvalQuerySpec("H2_03", "long_tail_detail", "long_h2_sections", "innodb_undo_log_truncate innodb_max_undo_log_size information_schema.innodb_trx 在线截断回收空间", docs[6].rel_path),
        EvalQuerySpec("H2_04", "paraphrase_semantic", "long_h2_sections", "MySQL 数据量没涨但磁盘快满了怎么找卡住的旧事务并让系统在线把膨大的回滚表空间缩回去", docs[6].rel_path),
        EvalQuerySpec("H2_05", "long_tail_detail", "long_h2_sections", "maven-enforcer-plugin requireUpperBoundDeps javap -cp 阻止低版本依赖覆盖高版本", docs[7].rel_path),
        EvalQuerySpec("H2_06", "long_tail_detail", "long_h2_sections", "WinForms closing 事件同步调用 win.hide 重入死锁 threading.Timer 延迟隐藏 WM_ENDSESSION", docs[8].rel_path),
        EvalQuerySpec("H2_07", "long_tail_detail", "long_h2_sections", "ONNX Runtime enable_cpu_mem_arena BFCArena shrink_memory_arena 闲置释放工作集内存", docs[9].rel_path),
        EvalQuerySpec("H2_08", "cross_lingual", "long_h2_sections", "Prevent ONNX Runtime CPU BFCArena memory retention and reclaim RSS when idle", docs[9].rel_path),
        # ---- long_h3_nested (8 queries: 5 long_tail_detail + 2 paraphrase + 1 cross_lingual) ----
        EvalQuerySpec("H3_01", "long_tail_detail", "long_h3_nested", "X-Accel-Buffering: no proxy_buffering off chunked_transfer_encoding SSE 流式输出", docs[10].rel_path),
        EvalQuerySpec("H3_02", "paraphrase_semantic", "long_h3_nested", "大模型流式接口经过 Nginx 之后攒着很久才一把吐出来怎么按请求关掉代理缓存", docs[10].rel_path),
        EvalQuerySpec("H3_03", "long_tail_detail", "long_h3_nested", "CooperativeStickyAssignor max.poll.interval.ms 避免消费组 Stop-The-World 全量重平衡", docs[11].rel_path),
        EvalQuerySpec("H3_04", "long_tail_detail", "long_h3_nested", "ENHANCE_YOUR_CALM too_many_pings min_ping_interval_without_data_ms keepalive_permit_without_calls", docs[12].rel_path),
        EvalQuerySpec("H3_05", "paraphrase_semantic", "long_h3_nested", "gRPC 开了客户端保活以后反被服务端发 GOAWAY 踢断连接两端心跳间隔怎么对齐", docs[12].rel_path),
        EvalQuerySpec("H3_06", "long_tail_detail", "long_h3_nested", "ToolAnnotations read_only_hint idempotent_hint open_world_hint 只读沙箱免审批", docs[13].rel_path),
        EvalQuerySpec("H3_07", "long_tail_detail", "long_h3_nested", "uv cache prune --ci runner.os hashFiles 跨平台 CI 缓存膨胀被驱逐", docs[14].rel_path),
        EvalQuerySpec("H3_08", "cross_lingual", "long_h3_nested", "GitHub Actions cross-platform cache key runner.os and uv cache prune", docs[14].rel_path),
        # ---- long_headingless (8 queries: 5 long_tail_detail + 1 paraphrase + 2 cross_lingual) ----
        EvalQuerySpec("HL_01", "long_tail_detail", "long_headingless", "systemd override.conf LimitNOFILE=65535 lsof CLOSE_WAIT 句柄泄漏", docs[15].rel_path),
        EvalQuerySpec("HL_02", "paraphrase_semantic", "long_headingless", "改完 limits.conf 以后 Linux 服务的最大打开文件数还是 1024 没生效怎么让 systemd 认新配额", docs[15].rel_path),
        EvalQuerySpec("HL_03", "long_tail_detail", "long_headingless", "index.blocks.read_only_allow_delete null flood_stage 95% 解除索引只读保护锁", docs[16].rel_path),
        EvalQuerySpec("HL_04", "long_tail_detail", "long_headingless", "openssl s_client -showcerts fullchain.pem 中间证书链缺失 PKIX path building failed", docs[17].rel_path),
        EvalQuerySpec("HL_05", "cross_lingual", "long_headingless", "Java SSLHandshakeException PKIX path building failed missing intermediate CA fullchain.pem", docs[17].rel_path),
        EvalQuerySpec("HL_06", "long_tail_detail", "long_headingless", "EventSource Last-Event-ID retry 5000 HTTP 204 终止浏览器无限自动重连", docs[18].rel_path),
        EvalQuerySpec("HL_07", "long_tail_detail", "long_headingless", "NCCL_SOCKET_IFNAME eth0 NCCL_IB_DISABLE TORCH_NCCL_BLOCKING_WAIT 排除 docker0 虚拟网卡", docs[19].rel_path),
        EvalQuerySpec("HL_08", "cross_lingual", "long_headingless", "PyTorch DDP NCCL collective timeout hang bind eth0 avoid docker0 virtual bridge", docs[19].rel_path),
        # ---- zero_lexical_semantic (12 queries: 3 per doc style, 零/极低词面重叠的真实口语排障提问) ----
        EvalQuerySpec("ZL_S1", "zero_lexical_semantic", "short_structured", "本地写好的自动化批处理程序被系统权限拦住禁止启动怎么办", docs[0].rel_path),
        EvalQuerySpec("ZL_S2", "zero_lexical_semantic", "short_structured", "单文件嵌入式数据库同时读写发生争抢卡死如何优化", docs[1].rel_path),
        EvalQuerySpec("ZL_S3", "zero_lexical_semantic", "short_structured", "隔离运行环境里发请求连不到外面物理机跑的后台接口", docs[3].rel_path),
        EvalQuerySpec("ZL_H2_1", "zero_lexical_semantic", "long_h2_sections", "内存键值集群主备倒换完毕后调用方还是连着老机器一直报错", docs[5].rel_path),
        EvalQuerySpec("ZL_H2_2", "zero_lexical_semantic", "long_h2_sections", "关系型数据库表行数没变但硬盘容量暴涨怎么在线瘦身", docs[6].rel_path),
        EvalQuerySpec("ZL_H2_3", "zero_lexical_semantic", "long_h2_sections", "本地跑完深度学习模型后闲置着内存却死活不还给操作系统", docs[9].rel_path),
        EvalQuerySpec("ZL_H3_1", "zero_lexical_semantic", "long_h3_nested", "打字机式逐字推送经过网关转发后变成攒一大坨才一次性出来", docs[10].rel_path),
        EvalQuerySpec("ZL_H3_2", "zero_lexical_semantic", "long_h3_nested", "订阅端单台机器重启导致整个队列组全部暂停重分配而且重复消费", docs[11].rel_path),
        EvalQuerySpec("ZL_H3_3", "zero_lexical_semantic", "long_h3_nested", "长连接发保活探测太勤快反而被远端服务器嫌弃直接掐断", docs[12].rel_path),
        EvalQuerySpec("ZL_HL_1", "zero_lexical_semantic", "long_headingless", "搜索引擎集群因为硬盘快满自动锁死禁止写入清理完空间后怎么解锁", docs[16].rel_path),
        EvalQuerySpec("ZL_HL_2", "zero_lexical_semantic", "long_headingless", "浏览器打开加密站点正常但后端代码调用却报证书校验不信任", docs[17].rel_path),
        EvalQuerySpec("ZL_HL_3", "zero_lexical_semantic", "long_headingless", "服务端主动结束推送后网页端却停不下来疯狂重试建连怎么彻底叫停", docs[18].rel_path),
    ]
    return docs, queries


def _generate_distractor_doc(idx: int, rng: random.Random) -> tuple[str, str, str, str]:
    """生成逼真的背景干扰文档（共享高频工程领域词，覆盖多种文档长度与标题格式）。"""
    category = CATEGORIES[idx % len(CATEGORIES)]
    topics = [
        ("容器部署", "Docker Compose 环境变量注入与健康检查", "healthcheck"),
        ("数据库运维", "PostgreSQL 索引膨胀与自动清理参数调优", "autovacuum"),
        ("接口治理", "Spring Boot 优雅停机与线程池任务排空", "graceful-shutdown"),
        ("前端工程", "Vite 构建分包策略与静态资源缓存哈希", "chunk-hash"),
        ("模型训练", "混合精度 AMP 梯度缩放溢出回退记录", "grad-scaler"),
        ("网络代理", "HTTP 连接池复用与 DNS 缓存 TTL 刷新", "dns-ttl"),
        ("协作规范", "代码评审变更单拆分与回滚检查清单", "pr-checklist"),
        ("脚本工具", "Python 虚拟环境依赖锁定与跨平台编码", "utf8-venv"),
    ]
    sub_domain, base_title, slug = topics[(idx // len(CATEGORIES) + idx) % len(topics)]
    variant = idx + 1
    title = f"{base_title}实践记录 #{variant:04d}"
    rel_path = f"experiences/{category}/{slug}-{variant:04d}.md"

    style_pick = idx % 3
    noise_tags = rng.sample(
        ["Windows", "Linux", "Docker", "SQLite", "Redis", "MySQL", "Nginx", "Kafka", "PyTorch", "Maven", "gRPC", "PowerShell"],
        k=3,
    )
    if style_pick == 0:
        # 短干扰条目
        content = (
            f"# {title}\n\n"
            f"针对 {sub_domain} 场景下第 {variant} 号环境的常规配置巡检（涉及 {', '.join(noise_tags)} 联调），"
            f"核心做法是在变更前核对默认超时与重试阈值并保留回滚快照。\n\n"
            "## 排查步骤\n\n"
            f"1. 检查 `{slug}` 模块配置项 `worker_batch_size={16 + (variant % 64)}` 与队列水位。\n"
            f"2. 对比预发与生产环境日志指标，确认 P95 延迟低于 {40 + (variant % 120)} ms。\n\n"
            "## 来源与适用条件\n\n"
            f"- 适用条件：{category} 常规迭代环境（批次 #{variant}）。\n"
            "来源：合成基准语料 | 更新：2026-11-15\n"
        )
    elif style_pick == 1:
        # 中长带标题干扰文档
        content = (
            f"# {title}\n\n"
            f"在 {category} 日常巡检中整理了第 {variant} 号服务的稳定运行基线，重点围绕 {', '.join(noise_tags)} 组件的常规参数核验与监控告警收敛。\n\n"
            "### 监控基线与观测指标\n\n"
            f"常规监控需关注队列积压、CPU 利用率、GC 停顿与磁盘 IO 等待，避免单节点负载倾斜导致尾部抖动。"
            f"对于 `{slug}` 相关任务，建议将单次批处理上限控制在 {50 + (variant % 150)} 条以内，并将告警静默窗口设为 {3 + (variant % 10)} 分钟。\n\n"
            "```bash\n"
            f"# 示例巡检命令（编号 {variant}）\n"
            f"echo \"check {slug} batch={variant}\"\n"
            "```\n\n"
            "### 适用条件与来源\n\n"
            f"- 适用条件：通用 {sub_domain} 场景基线（批次 #{variant}）。\n"
            "来源：合成基准语料 | 更新：2026-11-16\n"
        )
    else:
        # 无标题自然段干扰笔记
        content = (
            f"{title}：记录在 {', '.join(noise_tags)} 混合部署环境中针对 {sub_domain} 的常规排查手记（批次 {variant}）。\n\n"
            f"实际运行中如果发现吞吐波动，优先通过只读监控面板核对上游流量突增与下游依赖耗时分布，不要在未保留现场快照前直接重启实例。"
            f"同时确认 `{slug}` 配置版本号与发布单一致，日志级别保持 INFO 避免高频 DEBUG 刷盘拖慢主流程。\n\n"
            f"适用条件：{category} 通用研发环境。来源：合成基准语料 | 更新：2026-11-17\n"
        )
    return rel_path, category, title, content


def build_synthetic_repository(
    repo_root: Path,
    *,
    total_docs: int,
    seed: int = 2026,
) -> tuple[list[GoldenDocSpec], list[EvalQuerySpec], dict[str, Path]]:
    """在 `repo_root` 下生成指定规模的混合结构合成经验库及层级 README 路由树。"""
    golden_docs, queries = build_golden_docs_and_queries()
    if total_docs < len(golden_docs):
        raise ValueError(f"total_docs ({total_docs}) 必须不小于探针文档数 ({len(golden_docs)})")

    rng = random.Random(seed)
    by_category: dict[str, list[tuple[str, str]]] = defaultdict(list)

    for g in golden_docs:
        target = repo_root / g.rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(g.content, encoding="utf-8", newline="\n")
        by_category[g.category].append((g.rel_path, g.title))

    distractor_count = total_docs - len(golden_docs)
    for i in range(distractor_count):
        rel_path, cat, title, content = _generate_distractor_doc(i, rng)
        target = repo_root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        by_category[cat].append((rel_path, title))

    # 生成模拟「文档嵌套基线」的根目录总 README.md 与各分类二级 README.md
    readme_paths: dict[str, Path] = {}
    root_lines = [
        "# 经验库总索引",
        "",
        "按主题目录逐层查阅经验条目：",
        "",
    ]
    for cat in sorted(by_category.keys()):
        entries = sorted(by_category[cat])
        cat_readme = repo_root / "experiences" / cat / "README.md"
        cat_lines = [f"# {cat} 索引（共 {len(entries)} 篇）", ""]
        for rel_path, title in entries:
            fname = Path(rel_path).name
            cat_lines.append(f"- [{title}]({fname})")
        cat_readme.write_text("\n".join(cat_lines) + "\n", encoding="utf-8", newline="\n")
        readme_paths[cat] = cat_readme
        root_lines.append(f"- [{cat}](experiences/{cat}/README.md)（{len(entries)} 篇）")

    root_readme = repo_root / "README.md"
    root_readme.write_text("\n".join(root_lines) + "\n", encoding="utf-8", newline="\n")
    readme_paths["__root__"] = root_readme
    return golden_docs, queries, readme_paths


def evaluate_nested_baseline_vs_exphub(
    repo_root: Path,
    golden_docs: Sequence[GoldenDocSpec],
    readme_paths: dict[str, Path],
    store: ExpHubStore,
    queries: Sequence[EvalQuerySpec],
    cached_search_responses: dict[str, Any],
) -> dict[str, Any]:
    """量化对比「文档嵌套基线逐层读取」vs「ExpHub MCP 渐进展开」的上下文开销与 IO 轮次。"""
    root_text = readme_paths["__root__"].read_text(encoding="utf-8")
    cat_texts = {
        cat: path.read_text(encoding="utf-8")
        for cat, path in readme_paths.items()
        if cat != "__root__"
    }
    doc_by_id = {g.rel_path: g for g in golden_docs}
    sorted_cats = sorted(cat_texts.keys())

    baseline_best_tokens: list[int] = []
    baseline_miss_tokens: list[int] = []
    exphub_tokens: list[int] = []
    baseline_best_chars: list[int] = []
    exphub_chars: list[int] = []

    for q in queries:
        target = doc_by_id[q.expected_doc_id]
        target_text = (repo_root / target.rel_path).read_text(encoding="utf-8")
        cat_text = cat_texts[target.category]

        # 基线最乐观路径（3 轮 IO）：总 README -> 正确分类 README -> 目标全文
        best_combined = root_text + "\n" + cat_text + "\n" + target_text
        baseline_best_chars.append(len(best_combined))
        baseline_best_tokens.append(estimate_tokens(best_combined))

        # 基线典型多看 1 个相邻分类路径（5 轮 IO）：总 README -> 误判分类 README -> 1 篇无关文 -> 正确分类 README -> 目标全文
        other_cat = sorted_cats[(sorted_cats.index(target.category) + 1) % len(sorted_cats)]
        other_cat_text = cat_texts[other_cat]
        miss_combined = best_combined + "\n" + other_cat_text + "\n" + target_text[:800]
        baseline_miss_tokens.append(estimate_tokens(miss_combined))

        # ExpHub MCP 渐进展开（固定 2 轮调用）：复用已检索的 Top-5 摘要卡片（含命中章节/片段）+ 展开 Top-1 全文
        resp = cached_search_responses[q.query_id]
        hit_cards: list[dict[str, Any]] = []
        for h in resp.hits:
            card: dict[str, Any] = {
                "doc_id": h.doc_id,
                "title": h.title,
                "category": h.category,
                "summary": h.summary,
                "conditions": h.conditions,
                "score": h.score,
            }
            if h.matched_heading:
                card["matched_heading"] = h.matched_heading
            if h.matched_snippet:
                card["matched_snippet"] = h.matched_snippet
            hit_cards.append(card)
        search_payload = json.dumps(
            {
                "query": resp.query,
                "mode_used": resp.mode_used,
                "hits": hit_cards,
            },
            ensure_ascii=False,
        )
        top_doc_text = ""
        if resp.hits:
            stored = store.get_document(resp.hits[0].doc_id)
            if stored is not None:
                top_doc_text = stored.content
        exphub_combined = search_payload + "\n" + top_doc_text
        exphub_chars.append(len(exphub_combined))
        exphub_tokens.append(estimate_tokens(exphub_combined))

    avg_base_best = _mean(baseline_best_tokens)
    avg_base_miss = _mean(baseline_miss_tokens)
    avg_exphub = _mean(exphub_tokens)
    saving_vs_best_pct = round((1.0 - avg_exphub / avg_base_best) * 100.0, 1) if avg_base_best > 0 else 0.0
    saving_vs_miss_pct = round((1.0 - avg_exphub / avg_base_miss) * 100.0, 1) if avg_base_miss > 0 else 0.0

    return {
        "baseline_best_io_rounds": 3,
        "baseline_one_miss_io_rounds": 5,
        "exphub_mcp_io_rounds": 2,
        "baseline_best_avg_chars": _mean(baseline_best_chars),
        "exphub_avg_chars": _mean(exphub_chars),
        "baseline_best_avg_tokens": avg_base_best,
        "baseline_one_miss_avg_tokens": avg_base_miss,
        "exphub_avg_tokens": avg_exphub,
        "token_saving_vs_best_pct": saving_vs_best_pct,
        "token_saving_vs_one_miss_pct": saving_vs_miss_pct,
    }


def _populate_strategy_embeddings_for_scale(
    cfg: ExpHubConfig,
    store: ExpHubStore,
    embedder: Embedder,
    golden_ids: set[str],
    *,
    chunk_strategy: str,
    real_embed_limit: int,
    real_chunk_cache: dict[tuple[str, str], tuple[str, list[tuple[int, str, str, str, list[float]]]]],
    seed: int = 2026,
    write_doc_embeddings: bool = True,
) -> dict[str, Any]:
    """为指定分块策略填充 `chunk_embeddings`（及可选 `embeddings` 文档均值向量）。

    - 在 `real_embed_limit` 以内使用真实 ONNX 分块编码并跨规模复用；
    - 超出上限的规模干扰文档仍执行真实 `MarkdownHybridChunker` / `WholeDocChunker` 分块计数，
      并基于真实干扰向量加微小受控扰动生成归一化向量批量落库，使千/五千级规模准确反映真实分块膨胀系数与矩阵扫描开销。
    """
    t0 = time.perf_counter()
    strategy_cfg = cfg.model_copy(
        update={"retrieval": cfg.retrieval.model_copy(update={"chunk_strategy": chunk_strategy})}
    )
    chunker = create_chunker(strategy_cfg.retrieval)
    docs = store.list_documents(doc_kinds=("experience",))

    if real_embed_limit <= 0 or len(docs) <= real_embed_limit:
        res = reindex_repository(strategy_cfg, store, embedder=embedder, force=False)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        # 缓存本档各文档的真实分块向量，供 1,000 / 5,000 档位直接复用
        blobs = store.list_chunk_embedding_blobs(embedder.provider, embedder.model_name, chunk_strategy)
        doc_map = {d.doc_id: d for d in docs}
        grouped: dict[str, list[tuple[int, bytes]]] = defaultdict(list)
        for doc_id, c_idx, doc_kind, _, _, blob in blobs:
            if doc_kind == "experience" and doc_id in doc_map:
                grouped[doc_id].append((c_idx, blob))

        from exphub.core.store import unpack_vector

        total_chunks = 0
        for doc_id, doc in doc_map.items():
            chunks = chunker.chunk_document(doc)
            total_chunks += len(chunks)
            blob_by_idx = dict(grouped.get(doc_id, []))
            cached_entries: list[tuple[int, str, str, str, list[float]]] = []
            for ch in chunks:
                blob = blob_by_idx.get(ch.chunk_index)
                if blob is not None:
                    cached_entries.append(
                        (
                            ch.chunk_index,
                            ch.heading_path,
                            _make_chunk_snippet(ch.raw_text),
                            ch.chunk_hash,
                            unpack_vector(blob),
                        )
                    )
            if cached_entries:
                real_chunk_cache[(chunk_strategy, doc_id)] = (doc.content_hash, cached_entries)

        return {
            "chunk_strategy": chunk_strategy,
            "embedding_coverage": "real_onnx_all",
            "real_embedded_docs": res.embedded,
            "synthetic_scale_docs": 0,
            "total_experience_docs": len(docs),
            "total_experience_chunks": total_chunks,
            "chunk_expansion_ratio": round(total_chunks / len(docs), 2) if docs else 0.0,
            "embed_ms": elapsed_ms,
        }

    # 先对全部探针文档 + 首批干扰文档复用或执行真实 ONNX 分块编码
    golden_docs = [d for d in docs if d.doc_id in golden_ids]
    other_docs = [d for d in docs if d.doc_id not in golden_ids]
    real_quota = max(len(golden_docs), real_embed_limit)
    real_batch = golden_docs + other_docs[: max(0, real_quota - len(golden_docs))]
    synth_batch = other_docs[max(0, real_quota - len(golden_docs)) :]

    missing_real = [
        d
        for d in real_batch
        if (chunk_strategy, d.doc_id) not in real_chunk_cache
        or real_chunk_cache[(chunk_strategy, d.doc_id)][0] != d.content_hash
    ]
    if missing_real:
        missing_chunks_per_doc = [(d, chunker.chunk_document(d)) for d in missing_real]
        flat_texts = [ch.embed_text for _, chs in missing_chunks_per_doc for ch in chs]
        encoded_vecs = embedder.embed_texts(flat_texts)
        cursor = 0
        for d, chs in missing_chunks_per_doc:
            entries: list[tuple[int, str, str, str, list[float]]] = []
            for ch in chs:
                entries.append(
                    (
                        ch.chunk_index,
                        ch.heading_path,
                        _make_chunk_snippet(ch.raw_text),
                        ch.chunk_hash,
                        encoded_vecs[cursor],
                    )
                )
                cursor += 1
            real_chunk_cache[(chunk_strategy, d.doc_id)] = (d.content_hash, entries)

    chunk_rows: list[tuple[str, int, str, str, int, bytes, str, str]] = []
    doc_emb_rows: list[tuple[str, str, str, Sequence[float], str]] = []
    touched_ids: list[str] = []
    distractor_seed_vecs: list[list[float]] = []

    for d in real_batch:
        touched_ids.append(d.doc_id)
        _, entries = real_chunk_cache[(chunk_strategy, d.doc_id)]
        doc_vecs: list[list[float]] = []
        for c_idx, hp, snip, c_hash, vec in entries:
            doc_vecs.append(vec)
            chunk_rows.append((d.doc_id, c_idx, hp, snip, len(vec), pack_vector(vec), c_hash, d.content_hash))
            if d.doc_id not in golden_ids:
                distractor_seed_vecs.append(vec)
        if write_doc_embeddings and doc_vecs:
            doc_emb_rows.append((d.doc_id, embedder.provider, embedder.model_name, _mean_pool_vectors(doc_vecs), d.content_hash))

    if not distractor_seed_vecs:
        distractor_seed_vecs = [real_chunk_cache[(chunk_strategy, real_batch[0].doc_id)][1][0][4]]
    dim = len(distractor_seed_vecs[0])
    rng = random.Random(seed + len(docs) + (17 if chunk_strategy == "markdown_hybrid" else 0))

    # 干扰文档使用真实分块器切分并生成受控扰动单位向量，真实还原多块存储与矩阵扫描规模
    for i, d in enumerate(synth_batch):
        touched_ids.append(d.doc_id)
        chunks = chunker.chunk_document(d)
        doc_vecs_synth: list[list[float]] = []
        for ch in chunks:
            base = distractor_seed_vecs[(i + ch.chunk_index) % len(distractor_seed_vecs)]
            perturbed = [val + rng.uniform(-0.08, 0.08) for val in base]
            norm = math.sqrt(sum(v * v for v in perturbed)) or 1.0
            unit_vec = [v / norm for v in perturbed]
            doc_vecs_synth.append(unit_vec)
            chunk_rows.append(
                (
                    d.doc_id,
                    ch.chunk_index,
                    ch.heading_path,
                    _make_chunk_snippet(ch.raw_text),
                    dim,
                    pack_vector(unit_vec),
                    ch.chunk_hash,
                    d.content_hash,
                )
            )
        if write_doc_embeddings and doc_vecs_synth:
            doc_emb_rows.append(
                (d.doc_id, embedder.provider, embedder.model_name, _mean_pool_vectors(doc_vecs_synth), d.content_hash)
            )

    store.replace_doc_chunk_embeddings_batch(
        embedder.provider,
        embedder.model_name,
        chunk_strategy,
        touched_ids,
        chunk_rows,
    )
    if write_doc_embeddings and doc_emb_rows:
        store.upsert_embeddings_batch(doc_emb_rows)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    total_chunks = len(chunk_rows)
    return {
        "chunk_strategy": chunk_strategy,
        "embedding_coverage": f"real_first_{len(real_batch)}_plus_synthetic_scale_{len(synth_batch)}",
        "real_embedded_docs": len(real_batch),
        "synthetic_scale_docs": len(synth_batch),
        "total_experience_docs": len(docs),
        "total_experience_chunks": total_chunks,
        "chunk_expansion_ratio": round(total_chunks / len(docs), 2) if docs else 0.0,
        "embed_ms": elapsed_ms,
        "vector_dim": dim,
    }


def evaluate_retrieval_queries(
    cfg: ExpHubConfig,
    store: ExpHubStore,
    embedder: Embedder,
    queries: Sequence[EvalQuerySpec],
    *,
    mode_label: str,
    chunk_strategy: str = "markdown_hybrid",
    min_vector_similarity: float = 0.0,
    vector_only: bool = False,
    top_k: int = 5,
    out_responses: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行完整查询集评测并按文档结构与查询类型拆解指标。"""
    eval_cfg = cfg.model_copy(
        update={
            "retrieval": cfg.retrieval.model_copy(
                update={
                    "chunk_strategy": chunk_strategy,
                    "min_vector_similarity": min_vector_similarity,
                }
            )
        }
    )
    engine = HybridSearchEngine(eval_cfg, store, embedder=embedder)
    latencies: list[float] = []
    top1_hits = 0
    top3_hits = 0
    mrr_sum = 0.0
    heading_hits = 0

    by_style: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"total": 0, "top1": 0, "top3": 0, "mrr_sum": 0.0, "latencies": []}
    )
    by_qtype: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"total": 0, "top1": 0, "top3": 0, "mrr_sum": 0.0, "latencies": []}
    )
    per_query: list[dict[str, Any]] = []

    try:
        for q in queries:
            matched_heading: str | None = None
            if vector_only:
                t0 = time.perf_counter()
                q_vec = embedder.embed_query(q.query)
                _, scored = engine.vector_cache.score_with_chunks(
                    store,
                    embedder.provider,
                    embedder.model_name,
                    q_vec,
                    chunk_strategy=chunk_strategy,
                    doc_kinds=("experience",),
                    limit=top_k,
                )
                hit_ids = [doc_id for doc_id, sim, _ in scored[:top_k] if sim > min_vector_similarity]
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            else:
                resp = engine.search(q.query, top_k=top_k, doc_kinds=("experience",), record_telemetry=False)
                if out_responses is not None:
                    out_responses[q.query_id] = resp
                hit_ids = [h.doc_id for h in resp.hits]
                latency_ms = resp.latency_ms
                if resp.hits and resp.hits[0].matched_heading:
                    matched_heading = resp.hits[0].matched_heading
                    heading_hits += 1

            rank = hit_ids.index(q.expected_doc_id) + 1 if q.expected_doc_id in hit_ids else None
            is_top1 = rank == 1
            is_top3 = rank is not None and rank <= 3
            rr = (1.0 / rank) if rank is not None else 0.0

            top1_hits += int(is_top1)
            top3_hits += int(is_top3)
            mrr_sum += rr
            latencies.append(latency_ms)

            for bucket in (by_style[q.doc_style], by_qtype[q.query_type]):
                bucket["total"] += 1
                bucket["top1"] += int(is_top1)
                bucket["top3"] += int(is_top3)
                bucket["mrr_sum"] += rr
                bucket["latencies"].append(latency_ms)

            per_query.append(
                {
                    "id": q.query_id,
                    "doc_style": q.doc_style,
                    "query_type": q.query_type,
                    "rank": rank,
                    "top1": is_top1,
                    "top3": is_top3,
                    "latency_ms": latency_ms,
                    "matched_heading": matched_heading,
                    "top3_returned": hit_ids[:3],
                }
            )
    finally:
        engine.close()

    def _summarize_buckets(raw: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for key, b in sorted(raw.items()):
            n = b["total"]
            out[key] = {
                "count": n,
                "top1_acc": round(b["top1"] / n, 4) if n else 0.0,
                "top3_acc": round(b["top3"] / n, 4) if n else 0.0,
                "mrr_at_5": round(b["mrr_sum"] / n, 4) if n else 0.0,
                "avg_latency_ms": _mean(b["latencies"]),
                "p95_latency_ms": _percentile(b["latencies"], 0.95),
            }
        return out

    total = len(queries)
    return {
        "mode": mode_label,
        "chunk_strategy": chunk_strategy,
        "min_vector_similarity": min_vector_similarity,
        "total_queries": total,
        "top1_acc": round(top1_hits / total, 4) if total else 0.0,
        "top3_acc": round(top3_hits / total, 4) if total else 0.0,
        "mrr_at_5": round(mrr_sum / total, 4) if total else 0.0,
        "top1_heading_hits": heading_hits,
        "avg_latency_ms": _mean(latencies),
        "p50_latency_ms": _percentile(latencies, 0.50),
        "p95_latency_ms": _percentile(latencies, 0.95),
        "by_doc_style": _summarize_buckets(by_style),
        "by_query_type": _summarize_buckets(by_qtype),
        "per_query": per_query,
    }


def evaluate_linter_detection(tmp_root: Path) -> dict[str, Any]:
    """在合成库中注入 6 类已知缺陷，实测动态规则 Linter 的检出率、精确率与千级文档耗时。"""
    repo = tmp_root / "lint-eval-repo"
    (repo / "experiences" / "系统与环境").mkdir(parents=True, exist_ok=True)
    (repo / "experiences" / "后端与存储" / "嵌套超深子目录").mkdir(parents=True, exist_ok=True)

    # 正常合规文档（阴性样本，不应误报）
    clean_doc = (
        "# 合规基准经验文档\n\n"
        "遇到本地构建缓存锁定问题时，优先升级工具链版本并清理临时锁文件。\n\n"
        "## 适用条件\n\n"
        "- 适用条件：Windows 11 + JDK 17，已验证生效。\n\n"
        "来源：内部测试基线 | 更新：2026-11-28\n"
    )
    (repo / "experiences" / "系统与环境" / "clean-ok.md").write_text(clean_doc, encoding="utf-8", newline="\n")

    # 缺陷 1：内部断链 (broken-internal-link)
    (repo / "experiences" / "系统与环境" / "defect-broken-link.md").write_text(
        "# 含断链文档\n\n参考不存在的[目标文档](./not-exist.md)。\n\n## 适用条件\n\n已验证。\n\n来源：test | 更新：2026-11-28\n",
        encoding="utf-8",
        newline="\n",
    )
    # 缺陷 2：超过 1 层子目录嵌套 (canonical-root-depth)
    (repo / "experiences" / "后端与存储" / "嵌套超深子目录" / "defect-too-deep.md").write_text(
        "# 超深嵌套文档\n\n摘要内容。\n\n## 适用条件\n\n已验证。\n\n来源：test | 更新：2026-11-28\n",
        encoding="utf-8",
        newline="\n",
    )
    # 缺陷 3：缺失适用条件章节 (missing-conditions)
    (repo / "experiences" / "系统与环境" / "defect-no-cond.md").write_text(
        "# 缺约束文档\n\n重启服务后接口恢复正常。\n\n来源：test | 更新：2026-11-28\n",
        encoding="utf-8",
        newline="\n",
    )
    # 缺陷 4：缺失来源行 (missing-source)
    (repo / "experiences" / "系统与环境" / "defect-no-source.md").write_text(
        "# 缺来源文档\n\n结论内容。\n\n## 适用条件\n\n已验证。\n",
        encoding="utf-8",
        newline="\n",
    )
    # 缺陷 5：包含禁止的本机绝对路径 (custom forbidden_regex)
    (repo / "experiences" / "系统与环境" / "defect-abs-path.md").write_text(
        "# 含本机绝对路径文档\n\n配置文件位于 C:\\Users\\dev\\secret.toml。\n\n## 适用条件\n\n已验证。\n\n来源：test | 更新：2026-11-28\n",
        encoding="utf-8",
        newline="\n",
    )
    # 缺陷 6：高相似度重复条目对 (lexical-duplicate)
    dup_body = (
        "在 Windows 上运行 PowerShell 写入注册表前应先使用 reg.exe export 备份原分支，"
        "修改后再用 Get-ItemProperty 回读核对，避免清空同路径已有键值。\n\n"
        "## 适用条件\n\n已验证于 Windows 11。\n\n来源：test | 更新：2026-11-28\n"
    )
    (repo / "experiences" / "系统与环境" / "defect-dup-a.md").write_text("# 注册表安全写入规范 A\n\n" + dup_body, encoding="utf-8", newline="\n")
    (repo / "experiences" / "系统与环境" / "defect-dup-b.md").write_text("# 注册表安全写入规范 B\n\n" + dup_body, encoding="utf-8", newline="\n")

    expected_cases: list[tuple[str, str]] = [
        ("broken-internal-link", "experiences/系统与环境/defect-broken-link.md"),
        ("canonical-root-structure", "experiences/后端与存储/嵌套超深子目录/defect-too-deep.md"),
        ("missing-conditions", "experiences/系统与环境/defect-no-cond.md"),
        ("missing-source", "experiences/系统与环境/defect-no-source.md"),
        ("no-local-abs-path", "experiences/系统与环境/defect-abs-path.md"),
        ("lexical-duplicate", "experiences/系统与环境/defect-dup-a.md"),
    ]

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_root / "lint-eval.db"),
        experience_root="experiences",
        experience_dirs=[],
        lint=LintConfig(
            preset="none",
            overrides={
                "broken-internal-link": LintRuleOverride(enabled=True, severity="error"),
                "canonical-root-structure": LintRuleOverride(enabled=True, severity="warning"),
                "missing-conditions": LintRuleOverride(enabled=True, severity="warning"),
                "missing-source": LintRuleOverride(enabled=True, severity="warning"),
                "lexical-duplicate": LintRuleOverride(enabled=True, severity="warning", threshold=0.65),
            },
            custom_rules=[
                CustomLintRuleConfig(
                    id="no-local-abs-path",
                    severity="error",
                    enabled=True,
                    applies_to=["experience"],
                    kind="forbidden_regex",
                    pattern=r"[A-Za-z]:\\Users\\",
                    message="禁止在经验正文中硬编码本机用户绝对路径。",
                )
            ],
        ),
    )

    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store, embedder=NoneEmbedder())
        report = run_lint(cfg, store)

    found_pairs = {(f.rule_id, f.doc_id) for f in report.findings}
    per_rule: list[dict[str, Any]] = []
    tp = 0
    for rule_id, doc_id in expected_cases:
        matched = (rule_id, doc_id) in found_pairs or (
            rule_id == "lexical-duplicate" and any(f.rule_id == "lexical-duplicate" for f in report.findings)
        )
        tp += int(matched)
        per_rule.append({"rule_id": rule_id, "target_doc": doc_id, "detected": matched})

    clean_false_positives = [f for f in report.findings if f.doc_id == "experiences/系统与环境/clean-ok.md"]
    total_expected = len(expected_cases)
    total_reported = len(report.findings)
    recall = round(tp / total_expected, 4) if total_expected else 0.0
    precision = round(tp / total_reported, 4) if total_reported else 0.0

    return {
        "injected_defect_classes": total_expected,
        "detected_defect_classes": tp,
        "total_findings": total_reported,
        "clean_doc_false_positives": len(clean_false_positives),
        "recall": recall,
        "precision": precision,
        "latency_ms": report.latency_ms,
        "per_rule": per_rule,
    }


def render_markdown_report(payload: dict[str, Any]) -> str:
    """将规模扩容与 5 路混合分块消融评测结果渲染为结构化 Markdown 报告。"""
    first_scale = payload["scales"][payload["scale_order"][0]]
    total_q = first_scale["modes"]["fts_only"]["total_queries"]
    lines = [
        f"# ExpHub 规模扩容与五路检索消融基准报告（`{payload['tag']}`）",
        "",
        f"- **评测时间 (UTC)**：`{payload['timestamp_utc']}`",
        f"- **评测标签**：`{payload['tag']}`",
        f"- **本地模型**：`{payload['model_name']}`（ONNX CPU + 进程内 L2 归一化矩阵缓存）",
        f"- **合成探针集**：20 篇四形态文档（短条目 / 长 `##` 多章节 / 长 `###` 含代码块 / 无标题纯段落各 5 篇）× {total_q} 道评测题（含 12 道零词面重叠纯语义难题）",
        f"- **原始数据**：[{payload['json_filename']}]({payload['json_filename']})",
        "",
        "## 1. 文档嵌套基线 vs ExpHub MCP 上下文开销随规模变化",
        "",
        "| 仓库规模 | 基线最优 (3轮 IO) Token | 基线误判1次 (5轮 IO) Token | ExpHub MCP (2轮调用) Token | 相比最优节省 | 相比误判1次节省 |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for scale_key in payload["scale_order"]:
        item = payload["scales"][scale_key]
        ctx = item["context_overhead"]
        lines.append(
            f"| {item['total_docs']} 篇 | {ctx['baseline_best_avg_tokens']} | "
            f"{ctx['baseline_one_miss_avg_tokens']} | **{ctx['exphub_avg_tokens']}** | "
            f"**{ctx['token_saving_vs_best_pct']}%** | **{ctx['token_saving_vs_one_miss_pct']}%** |"
        )

    lines.extend(
        [
            "",
            "## 2. 检索延迟、分块膨胀比与建库耗时随规模变化（100 → 1,000 → 5,000 篇）",
            "",
            "| 仓库规模 | FTS5 建库耗时 | 分块总数（膨胀比） | `none` 均/P95 | `whole_doc` RRF 均/P95 | `markdown_hybrid` RRF 均/P95 | `none` Top-3 / MRR@5 | `hybrid_chunk` Top-3 / MRR@5 |",
            "|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for scale_key in payload["scale_order"]:
        item = payload["scales"][scale_key]
        n_res = item["modes"]["fts_only"]
        hw_res = item["modes"]["hybrid_whole_doc"]
        hc_res = item["modes"]["hybrid_chunk"]
        ch_info = item["embedding_info"]["markdown_hybrid"]
        lines.append(
            f"| {item['total_docs']} 篇 | {item['fts_index_ms']} ms | "
            f"{ch_info['total_experience_chunks']} 块 (`{ch_info['chunk_expansion_ratio']}×`) | "
            f"{n_res['avg_latency_ms']} / {n_res['p95_latency_ms']} ms | "
            f"{hw_res['avg_latency_ms']} / {hw_res['p95_latency_ms']} ms | "
            f"**{hc_res['avg_latency_ms']} / {hc_res['p95_latency_ms']} ms** | "
            f"{n_res['top3_acc']*100:.1f}% / {n_res['mrr_at_5']:.3f} | "
            f"**{hc_res['top3_acc']*100:.1f}% / {hc_res['mrr_at_5']:.3f}** |"
        )

    modes = first_scale["modes"]
    lines.extend(
        [
            "",
            f"## 3. 全量真实 ONNX 五路消融拆解（{first_scale['total_docs']} 篇规模，全量 {total_q} 题）",
            "",
            "### 3.1 总体五路消融（纯 FTS5 vs 整篇单向量 vs 整篇 RRF vs 分块单向量 vs 分块混合 RRF）",
            "",
            "| 策略 | Top-1 准确率 | Top-3 准确率 | MRR@5 | 平均耗时 | P95 耗时 |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    strategy_order = (
        ("fts_only", "① 纯 FTS5 (`none`)"),
        ("vector_whole_doc", "② 纯整篇单向量 (`whole_doc` 基线)"),
        ("hybrid_whole_doc", "③ FTS5 + 整篇单向量 RRF (`whole_doc` 基线)"),
        ("vector_chunk_hybrid", "④ 纯自适应分块 Max-Sim (`markdown_hybrid`)"),
        ("hybrid_chunk", "**⑤ FTS5 + 自适应分块 Max-Sim RRF (`markdown_hybrid`)**"),
    )
    for mkey, label in strategy_order:
        if mkey not in modes:
            continue
        m = modes[mkey]
        lines.append(
            f"| {label} | {m['top1_acc']*100:.1f}% | {m['top3_acc']*100:.1f}% | "
            f"{m['mrr_at_5']:.3f} | {m['avg_latency_ms']} ms | {m['p95_latency_ms']} ms |"
        )

    lines.extend(
        [
            "",
            "### 3.2 按 Markdown 文档形态拆解（重点对比四形态下整篇截断 vs 自适应分块）",
            "",
            "| 文档形态 | 题数 | 纯 FTS5 Top-1/Top-3 | 整篇向量 Top-1/Top-3 | 分块向量 Top-1/Top-3 | 整篇 RRF Top-1/Top-3 | **分块 RRF Top-1/Top-3 (MRR)** |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    style_labels = {
        "short_structured": "短标准条目 (~400字)",
        "long_h2_sections": "长 `##` 多章节 (~2200字)",
        "long_h3_nested": "长 `###`+代码块 (~2200字)",
        "long_headingless": "无标题纯自然段 (~2000字)",
    }
    for skey in ("short_structured", "long_h2_sections", "long_h3_nested", "long_headingless"):
        fb = modes["fts_only"]["by_doc_style"][skey]
        vw = modes["vector_whole_doc"]["by_doc_style"][skey]
        vc = modes["vector_chunk_hybrid"]["by_doc_style"][skey]
        hw = modes["hybrid_whole_doc"]["by_doc_style"][skey]
        hc = modes["hybrid_chunk"]["by_doc_style"][skey]
        lines.append(
            f"| {style_labels[skey]} | {hc['count']} | "
            f"{fb['top1_acc']*100:.1f}% / {fb['top3_acc']*100:.1f}% | "
            f"{vw['top1_acc']*100:.1f}% / {vw['top3_acc']*100:.1f}% | "
            f"{vc['top1_acc']*100:.1f}% / {vc['top3_acc']*100:.1f}% | "
            f"{hw['top1_acc']*100:.1f}% / {hw['top3_acc']*100:.1f}% | "
            f"**{hc['top1_acc']*100:.1f}% / {hc['top3_acc']*100:.1f}% ({hc['mrr_at_5']:.3f})** |"
        )

    lines.extend(
        [
            "",
            "### 3.3 按查询难度类型拆解（含 `zero_lexical_semantic` 零词面重叠纯语义难题）",
            "",
            "| 查询类型 | 题数 | 纯 FTS5 Top-1/Top-3 | 整篇向量 Top-1/Top-3 | 分块向量 Top-1/Top-3 | 整篇 RRF Top-1/Top-3 | **分块 RRF Top-1/Top-3 (MRR)** |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for qtype in ("exact_lexical", "paraphrase_semantic", "long_tail_detail", "cross_lingual", "zero_lexical_semantic"):
        if qtype not in modes["hybrid_chunk"]["by_query_type"]:
            continue
        fb = modes["fts_only"]["by_query_type"][qtype]
        vw = modes["vector_whole_doc"]["by_query_type"][qtype]
        vc = modes["vector_chunk_hybrid"]["by_query_type"][qtype]
        hw = modes["hybrid_whole_doc"]["by_query_type"][qtype]
        hc = modes["hybrid_chunk"]["by_query_type"][qtype]
        lines.append(
            f"| `{qtype}` | {hc['count']} | "
            f"{fb['top1_acc']*100:.1f}% / {fb['top3_acc']*100:.1f}% | "
            f"{vw['top1_acc']*100:.1f}% / {vw['top3_acc']*100:.1f}% | "
            f"{vc['top1_acc']*100:.1f}% / {vc['top3_acc']*100:.1f}% | "
            f"{hw['top1_acc']*100:.1f}% / {hw['top3_acc']*100:.1f}% | "
            f"**{hc['top1_acc']*100:.1f}% / {hc['top3_acc']*100:.1f}% ({hc['mrr_at_5']:.3f})** |"
        )

    gating = first_scale.get("gating_ablation", [])
    if gating:
        lines.extend(
            [
                "",
                "### 3.4 向量相似度门控敏感性消融（`min_vector_similarity` on `hybrid_chunk`）",
                "",
                "| `min_vector_similarity` | 全量 44 题 Top-1 / Top-3 / MRR@5 | 零词面语义 12 题 Top-1 / Top-3 / MRR@5 | 长文档尾部 15 题 Top-1 / Top-3 |",
                "|---:|---:|---:|---:|",
            ]
        )
        for item_g in gating:
            zl = item_g["by_query_type"].get("zero_lexical_semantic", {})
            lt = item_g["by_query_type"].get("long_tail_detail", {})
            lines.append(
                f"| `{item_g['min_vector_similarity']:.2f}` | "
                f"{item_g['top1_acc']*100:.1f}% / {item_g['top3_acc']*100:.1f}% / {item_g['mrr_at_5']:.3f} | "
                f"{zl.get('top1_acc', 0.0)*100:.1f}% / {zl.get('top3_acc', 0.0)*100:.1f}% / {zl.get('mrr_at_5', 0.0):.3f} | "
                f"{lt.get('top1_acc', 0.0)*100:.1f}% / {lt.get('top3_acc', 0.0)*100:.1f}% |"
            )

    lint_res = payload["linter_benchmark"]
    lines.extend(
        [
            "",
            "## 4. 动态规则 Linter 缺陷检出率实测",
            "",
            f"- **注入缺陷类别**：{lint_res['injected_defect_classes']} 类 ｜ **检出类别**：{lint_res['detected_defect_classes']} 类 ｜ "
            f"**召回率**：`{lint_res['recall']*100:.1f}%` ｜ **精确率**：`{lint_res['precision']*100:.1f}%` ｜ "
            f"**合规文档误报数**：`{lint_res['clean_doc_false_positives']}` ｜ **耗时**：`{lint_res['latency_ms']} ms`",
            "",
            "| 规则 ID | 注入样本 | 检出状态 |",
            "|---|---|:---:|",
        ]
    )
    for pr in lint_res["per_rule"]:
        lines.append(f"| `{pr['rule_id']}` | `{pr['target_doc']}` | {'✅ 检出' if pr['detected'] else '❌ 漏检'} |")
    lines.append("")
    return "\n".join(lines)


def run_benchmark(
    *,
    scales: Sequence[int],
    model_name: str = "BAAI/bge-small-zh-v1.5",
    real_embed_limit: int = 100,
    seed: int = 2026,
    tag: str = "v0.6.0-chunk-ablation",
    embedder_override: Embedder | None = None,
) -> dict[str, Any]:
    """执行完整规模扩容、五路混合分块消融与 Linter 基准评测（支持注入轻量 Embedder 供单测）。"""
    scale_results: dict[str, Any] = {}
    scale_order: list[str] = []
    real_chunk_cache: dict[tuple[str, str], tuple[str, list[tuple[int, str, str, str, list[float]]]]] = {}

    with tempfile.TemporaryDirectory(prefix="exphub-scale-eval-") as tmpdir:
        tmp_root = Path(tmpdir)
        linter_benchmark = evaluate_linter_detection(tmp_root)

        owned_local = embedder_override is None
        active_embedder: Embedder
        if embedder_override is not None:
            active_embedder = embedder_override
        else:
            from exphub.core.config import LocalEmbedderConfig

            active_embedder = LocalOnnxEmbedder(LocalEmbedderConfig(model_name=model_name, idle_ttl_seconds=600))

        try:
            for total_docs in scales:
                scale_key = str(total_docs)
                scale_order.append(scale_key)
                repo_root = tmp_root / f"repo_{total_docs}"
                db_path = tmp_root / f"index_{total_docs}.db"

                print(f"[scale={total_docs}] generating synthetic repository...", flush=True)
                golden_docs, queries, readme_paths = build_synthetic_repository(
                    repo_root,
                    total_docs=total_docs,
                    seed=seed,
                )
                golden_ids = {g.rel_path for g in golden_docs}

                cfg = ExpHubConfig(
                    repo_path=str(repo_root),
                    db_path=str(db_path),
                    experience_root="experiences",
                    experience_dirs=[],
                    template_dirs=[],
                    retrieval=RetrievalConfig(chunk_strategy="markdown_hybrid"),
                )
                cfg.embedder.mode = "local"
                cfg.embedder.local.model_name = model_name

                with ExpHubStore(db_path) as store:
                    none_emb = NoneEmbedder()
                    t_fts = time.perf_counter()
                    idx_fts = reindex_repository(cfg, store, embedder=none_emb)
                    fts_index_ms = round((time.perf_counter() - t_fts) * 1000.0, 2)
                    print(f"[scale={total_docs}] FTS5 indexed {idx_fts.total_files} files in {fts_index_ms} ms", flush=True)

                    fts_res = evaluate_retrieval_queries(
                        cfg,
                        store,
                        none_emb,
                        queries,
                        mode_label="fts_only",
                        chunk_strategy="markdown_hybrid",
                        vector_only=False,
                    )

                    embed_whole = _populate_strategy_embeddings_for_scale(
                        cfg,
                        store,
                        active_embedder,
                        golden_ids,
                        chunk_strategy="whole_doc",
                        real_embed_limit=real_embed_limit,
                        real_chunk_cache=real_chunk_cache,
                        seed=seed,
                        write_doc_embeddings=False,
                    )
                    embed_hybrid = _populate_strategy_embeddings_for_scale(
                        cfg,
                        store,
                        active_embedder,
                        golden_ids,
                        chunk_strategy="markdown_hybrid",
                        real_embed_limit=real_embed_limit,
                        real_chunk_cache=real_chunk_cache,
                        seed=seed,
                        write_doc_embeddings=True,
                    )
                    print(
                        f"[scale={total_docs}] embeddings ready | whole={embed_whole['total_experience_chunks']} "
                        f"({embed_whole['embed_ms']} ms) | hybrid={embed_hybrid['total_experience_chunks']} chunks "
                        f"({embed_hybrid['chunk_expansion_ratio']}x, {embed_hybrid['embed_ms']} ms)",
                        flush=True,
                    )

                    # 预热 1 次查询避免将 ONNX 首次加载计入温态检索 P95
                    active_embedder.embed_query("warmup query")

                    modes_dict: dict[str, Any] = {"fts_only": fts_res}
                    gating_ablation: list[dict[str, Any]] = []

                    if total_docs == scales[0]:
                        modes_dict["vector_whole_doc"] = evaluate_retrieval_queries(
                            cfg,
                            store,
                            active_embedder,
                            queries,
                            mode_label="vector_whole_doc",
                            chunk_strategy="whole_doc",
                            vector_only=True,
                        )
                        modes_dict["vector_chunk_hybrid"] = evaluate_retrieval_queries(
                            cfg,
                            store,
                            active_embedder,
                            queries,
                            mode_label="vector_chunk_hybrid",
                            chunk_strategy="markdown_hybrid",
                            vector_only=True,
                        )

                    modes_dict["hybrid_whole_doc"] = evaluate_retrieval_queries(
                        cfg,
                        store,
                        active_embedder,
                        queries,
                        mode_label="hybrid_whole_doc",
                        chunk_strategy="whole_doc",
                        vector_only=False,
                    )

                    hybrid_responses: dict[str, Any] = {}
                    modes_dict["hybrid_chunk"] = evaluate_retrieval_queries(
                        cfg,
                        store,
                        active_embedder,
                        queries,
                        mode_label="hybrid_chunk",
                        chunk_strategy="markdown_hybrid",
                        vector_only=False,
                        out_responses=hybrid_responses,
                    )

                    if total_docs == scales[0]:
                        gating_ablation.append(modes_dict["hybrid_chunk"])
                        for gate in (0.45, 0.55):
                            gating_ablation.append(
                                evaluate_retrieval_queries(
                                    cfg,
                                    store,
                                    active_embedder,
                                    queries,
                                    mode_label=f"hybrid_chunk_gate_{gate:.2f}",
                                    chunk_strategy="markdown_hybrid",
                                    min_vector_similarity=gate,
                                    vector_only=False,
                                )
                            )

                    print(
                        f"[scale={total_docs}] hybrid_chunk avg={modes_dict['hybrid_chunk']['avg_latency_ms']} ms "
                        f"p95={modes_dict['hybrid_chunk']['p95_latency_ms']} ms "
                        f"Top1={modes_dict['hybrid_chunk']['top1_acc']*100:.1f}% "
                        f"Top3={modes_dict['hybrid_chunk']['top3_acc']*100:.1f}% "
                        f"MRR={modes_dict['hybrid_chunk']['mrr_at_5']:.3f}",
                        flush=True,
                    )

                    ctx_overhead = evaluate_nested_baseline_vs_exphub(
                        repo_root,
                        golden_docs,
                        readme_paths,
                        store,
                        queries,
                        hybrid_responses,
                    )

                    scale_results[scale_key] = {
                        "total_docs": total_docs,
                        "indexed_files": idx_fts.total_files,
                        "fts_index_ms": fts_index_ms,
                        "embedding_info": {
                            "whole_doc": embed_whole,
                            "markdown_hybrid": embed_hybrid,
                        },
                        "context_overhead": ctx_overhead,
                        "modes": modes_dict,
                        "gating_ablation": gating_ablation,
                    }
        finally:
            if owned_local:
                active_embedder.close()

    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tag": tag,
        "model_name": model_name,
        "seed": seed,
        "real_embed_limit": real_embed_limit,
        "scale_order": scale_order,
        "scales": scale_results,
        "linter_benchmark": linter_benchmark,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Scale, 5-way chunk ablation, and linter benchmark for ExpHub.")
    parser.add_argument("--scales", type=str, default="100,1000,5000", help="Comma-separated doc counts (e.g. 100,1000,5000).")
    parser.add_argument("--model", type=str, default="BAAI/bge-small-zh-v1.5")
    parser.add_argument(
        "--real-embed-limit",
        type=int,
        default=100,
        help="Max docs per scale to encode with real ONNX (0 = encode all docs with real ONNX).",
    )
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--tag", type=str, default="v0.6.0-chunk-ablation")
    parser.add_argument("--out-prefix", type=str, default="scale-ablation-v060")
    parser.add_argument("--out-dir", type=Path, default=Path("eval/results"))
    args = parser.parse_args()

    scales = [int(s.strip()) for s in args.scales.split(",") if s.strip()]
    payload = run_benchmark(
        scales=scales,
        model_name=args.model,
        real_embed_limit=args.real_embed_limit,
        seed=args.seed,
        tag=args.tag,
    )

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_name = f"{args.out_prefix}.json"
    md_name = f"{args.out_prefix}.md"
    payload["json_filename"] = json_name

    json_path = args.out_dir / json_name
    md_path = args.out_dir / md_name
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    md_path.write_text(render_markdown_report(payload), encoding="utf-8", newline="\n")

    print(f"Saved: {json_path}")
    print(f"Saved: {md_path}")
    for skey in payload["scale_order"]:
        item = payload["scales"][skey]
        fts = item["modes"]["fts_only"]
        hw = item["modes"]["hybrid_whole_doc"]
        hc = item["modes"]["hybrid_chunk"]
        ctx = item["context_overhead"]
        print(
            f"[N={item['total_docs']:>4}] FTS5 avg={fts['avg_latency_ms']:>6}ms Top3={fts['top3_acc']*100:>5.1f}% | "
            f"WholeRRF avg={hw['avg_latency_ms']:>6}ms Top3={hw['top3_acc']*100:>5.1f}% | "
            f"ChunkRRF avg={hc['avg_latency_ms']:>6}ms p95={hc['p95_latency_ms']:>6}ms "
            f"Top1={hc['top1_acc']*100:>5.1f}% Top3={hc['top3_acc']*100:>5.1f}% MRR={hc['mrr_at_5']:.3f} | "
            f"Token saving vs best={ctx['token_saving_vs_best_pct']}%"
        )
    lint = payload["linter_benchmark"]
    print(
        f"[Lint] recall={lint['recall']*100:.1f}% precision={lint['precision']*100:.1f}% "
        f"clean_fp={lint['clean_doc_false_positives']} latency={lint['latency_ms']}ms"
    )


if __name__ == "__main__":
    main()
