---
title: Nginx 504 Gateway Timeout 排查手册
service: nginx
doc_type: runbook
severity: P1
updated_at: 2025-10-15
error_codes: 504, upstream timed out, 110: Connection timed out
---

# Nginx 504 Gateway Timeout 排查手册

## 故障现象
客户端等待较长时间（通常正好卡在 30s 或 60s）后收到 `HTTP 504 Gateway Timeout`。Nginx 错误日志出现 `upstream timed out (110: Connection timed out) while reading response header from upstream`。

## 与 502 的核心区别
- **502 Bad Gateway**：后端连接不上或连接中途异常断开（响应很快失败）。
- **504 Gateway Timeout**：TCP 连接成功了，但后端处理请求太慢，超过了 Nginx 的等待超时时间（`proxy_read_timeout`）。

## 排查命令与步骤
```bash
# 1. 检查 Nginx access.log 中 upstream_response_time 超过 30 秒的慢接口
awk '$NF > 30 {print $7, $9, $NF}' /var/log/nginx/access.log | tail -n 30

# 2. 查看当前 Nginx 代理超时参数配置
grep -rn "proxy_.*_timeout" /etc/nginx/conf.d/

# 3. 排查上游是否存在慢 SQL 或下游 RPC 阻塞（查看线程栈）
jstack <PID> | grep -A 15 "RUNNABLE|WAITING"
```

## 应急止损方案
1. **切勿盲目调大超时时间**：调大 `proxy_read_timeout` 可能导致 Nginx worker 连接被慢请求彻底打满，引发雪崩。
2. 优先对慢接口开启限流/降级，定位上游具体慢 SQL 或第三方接口卡死点；确属合理长耗时导出接口，再单独对该 `location` 放宽至 `proxy_read_timeout 120s`。
