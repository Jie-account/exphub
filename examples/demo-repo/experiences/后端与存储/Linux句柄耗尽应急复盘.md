Linux 生产网关在高并发压测下偶发 `Too many open files` 报错，本篇演示完全不含 `#` 标题的纯自然段复盘笔记如何被 ExpHub 自适应按段落与语义重叠分块索引。

事故初期，研发同学按照传统运维习惯修改了 `/etc/security/limits.conf` 中的 `nofile` 软硬上限并重启服务，但在压测流量再次打到两千并发时，网关进程依然在约一千条连接处抛出 `EMFILE` 拒绝新连接，监控面板显示系统总内存和 CPU 均处于极低水位。

进一步通过 `cat /proc/<pid>/limits` 核查目标进程的真实运行时配额，发现 `Max open files` 依然停留在陈旧的 `1024`。原因在于现代 Linux 发行版通过 `systemd` 托管后台守护进程，`systemd` 启动的服务默认并不会读取 PAM 登录会话的 `/etc/security/limits.conf`，导致仅改 PAM 配置对后台服务完全无效。

同时使用 `lsof -p <pid> | grep CLOSE_WAIT | wc -l` 排查句柄去向，可以快速区分是并发基线配额不足还是上游未及时关闭 HTTP 响应体导致的连接泄漏。若存在大量持续增长的 `CLOSE_WAIT`，必须先修复客户端连接池未归还或响应流未 `close()` 的代码缺陷，单靠调大句柄上限只能推迟崩溃时间。

正确的持久配置方式是运行 `systemctl edit <service>` 创建独立的 `override.conf` 片段，在 `[Service]` 节点下显式声明 `LimitNOFILE=65535`，随后执行 `systemctl daemon-reload && systemctl restart <service>`，最后再次读取 `/proc/<pid>/limits` 并核对内核全局上限 `fs.file-max` 确认双双生效。

适用条件：CentOS / Ubuntu / Debian 等采用 systemd 托管服务的 Linux 生产环境（已验证生效）。

来源：ExpHub 演示经验库 | 更新：2026-12-06
