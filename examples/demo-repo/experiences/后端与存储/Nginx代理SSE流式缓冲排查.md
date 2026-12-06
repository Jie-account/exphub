# Nginx 反向代理 SSE 流式接口被缓冲导致输出卡顿排查

本篇演示**不使用 `##`、仅使用 `###` 标题且内含围栏代码块 `#` 注释**的文档形态：ExpHub 的自适应分块器会自动忽略代码块内的 `#` 注释，精准按 `###` 章节切分。

### 1. 现象与常规排查误区

在部署大语言模型流式问答（`text/event-stream`）或实时进度推送接口时，本地直连后端服务可以毫秒级逐字输出，但上线经过 Nginx 反向代理层后，前端页面会先长时间静默无响应，十几秒后突然一次性吐出整段文本，严重破坏流式交互体验。

开发排查初期常常怀疑后端 FastAPI / Spring WebFlux 生成器未及时 `flush`，或者浏览器端 `fetch` 读取流存在缓冲，但在网关前直接 `curl -N` 抓包即可证实后端确实在持续分片输出，问题完全出在中间代理层默认开启的响应缓冲机制上。

### 2. 示例 Nginx 配置片段（含注释验证）

```nginx
# 这里的单井号注释属于代码块内容，不应被分块器误识别为 H1 标题
## 双井号注释同样属于代码块，不应触发 H2 标题切分
location /api/stream {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    # 关闭代理缓冲与磁盘临时文件写入，确保 SSE 首包即刻下发
    proxy_buffering off;
    proxy_cache off;
    chunked_transfer_encoding on;
    proxy_read_timeout 300s;
}
```

### 3. 按请求粒度禁用缓冲与心跳保活

如果网关同时代理大量普通静态/JSON 接口、不适合全局关闭 `proxy_buffering`，推荐由上游后端在流式响应头中显式返回 `X-Accel-Buffering: no` 与 `Cache-Control: no-cache`，Nginx 会严格按单次请求粒度即时关闭缓冲，零副作用影响其他接口。同时建议服务端每 15 秒发送一条 `: keep-alive\n\n` SSE 注释心跳，防止中间四层负载均衡因空闲超时静默掐断长连接。

### 4. 适用条件与来源

- 适用条件：Nginx 1.18+ / OpenResty 反向代理 `text/event-stream` 与 MCP `streamable-http` 流式接口，已验证生效。
来源：ExpHub 演示经验库 | 更新：2026-12-06
