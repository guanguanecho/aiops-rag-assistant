---
title: 网关层常见 HTTP 4xx/5xx 错误码速查对照表
service: nginx
doc_type: error_table
severity: P2
updated_at: 2025-11-15
error_codes: 499, 500, 502, 503, 504
---

# 网关层常见 HTTP 4xx/5xx 错误码速查对照表

## 核心错误码对比表

| 状态码 | 标准含义 | 典型原因 | 第一排查方向 |
| :--- | :--- | :--- | :--- |
| **499** | Client Closed Request（Nginx 特有） | 服务端还没返回，客户端自己提前断开了连接 | 检查客户端超时设置是否过短，或服务端响应太慢 |
| **500** | Internal Server Error | 上游后端业务代码抛出未捕获异常 | 直接查后端应用错误日志（如空指针、SQL 语法错） |
| **502** | Bad Gateway | 上游服务挂掉、端口未监听、进程 OOM 被杀或 Keepalive 断开 | 查 `nginx/error.log`、`ss -tlnp`、节点 `dmesg` OOM 记录 |
| **503** | Service Unavailable | 上游过载触发限流、熔断，或 K8s Service 下无可用 Ready Pod | 查限流组件日志、`kubectl get endpoints` 是否有健康实例 |
| **504** | Gateway Timeout | 连上了上游，但上游处理超过 `proxy_read_timeout` 未返回 | 查上游慢 SQL、慢 RPC、`upstream_response_time` |

## 快速分诊口诀
- **瞬间失败**多为 `502`（连不上）或 `503`（被限流拒之门外）；
- **卡满整秒（如 30s / 60s）才失败**几乎必为 `504`（处理超时）；
- **日志有 499 但上游其实还在算**，说明客户端先等不及断开了。
