# Redis 集群主从切换后连接池超时与槽位迁移排查手册

分布式服务接入 Redis Cluster 时，偶发主节点故障转移或扩缩容槽位迁移后，服务端监控已全部恢复正常，但 Java 客户端却持续抛出 `RedisCommandTimeoutException` 直到进程重启才恢复。

## 一、背景与集群部署基线

在多可用区部署的高并发履约缓存集群中，客户端通常通过 Lettuce 共享单条长连接或多路复用连接池访问 Redis Cluster。日常巡检阶段，业务方往往重点监控服务端 CPU、内存碎片率、慢日志（`SLOWLOG`）以及网络往返 RTT，而忽略了客户端本地缓存的集群拓扑槽位映射表（Slot-to-Node Mapping）在节点角色切换后的刷新时效。

当线上突发故障告警时，值班同学第一时间登录 Redis 管理后台会看到全部主从节点健康、槽位 0~16383 全覆盖、QPS 与延迟均已回落；与此同时，部分历史应用实例的错误率却居高不下。由于日志中大量充斥着连接池等待超时与命令超时堆栈，排查方向极易被误导到「连接池最大连接数不够」或「单次查询返回大 Key 阻塞单线程」。

## 二、常见误判与止血排查步骤

1. **盲目调大连接池上限无效**：Lettuce 默认基于 Netty 单连接多路复用，瓶颈并不在连接池大小，盲目扩容只会放大向旧失效节点发起的无效重连风暴。
2. **先抓包确认 `MOVED` / `ASK` 重定向**：通过 `redis-cli --cluster check` 确认目标槽位已归属新主节点，并在应用侧打开 Lettuce `ClusterTopologyRefresh` DEBUG 日志，核查应用本地记录的拓扑版本号是否落后。
3. **检查容器 NAT 地址映射**：若 Redis 部署在容器网桥或云内网映射环境，节点 `CLUSTER NODES` 返回的内网 IP 与客户端实际连接地址不一致，可能触发客户端安全校验拒绝刷新拓扑。

## 三、尾部根因与自适应拓扑刷新修复方案

根本原因在于 Lettuce 默认关闭了自适应拓扑刷新与周期性刷新。主从切换或槽位迁移期间，服务端持续返回 `MOVED` / `ASK` 重定向或连接断开事件，但客户端未能及时重建本地槽位路由表，导致后续请求反复打向已降级或失联的旧主节点直至超时。

正确配置如下：

1. 显式开启自适应刷新触发器：配置 `ClusterTopologyRefreshOptions.builder().enableAllAdaptiveRefreshTriggers()`（至少涵盖 `MOVED_REDIRECT`、`ASK_REDIRECT`、`PERSISTENT_RECONNECTS`），并设置 `adaptiveRefreshTriggersTimeout(Duration.ofSeconds(30))` 防止刷新风暴。
2. 补充低频周期兜底刷新：启用 `.enablePeriodicRefresh(Duration.ofSeconds(30))`，确保静默拓扑变更（例如新增只读从节点或无流量时段迁移）也能按期同步。
3. 针对容器/NAT 映射场景：按需设置 `.validateClusterNodeMembership(false)` 避免节点握手因公告地址差异拒绝更新路由表，同时在发布前通过故障演练验证秒级自愈。

## 四、来源与适用条件

- 适用条件：Spring Data Redis + Lettuce 6.x 连接 Redis Cluster 6/7（单机/哨兵模式不涉及槽位迁移），已验证生效。
来源：ExpHub 演示经验库 | 更新：2026-12-06
