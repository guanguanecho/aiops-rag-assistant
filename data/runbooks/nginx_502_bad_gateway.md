---
title: Nginx 502 Bad Gateway 排查手册
service: nginx
doc_type: runbook
severity: P1
updated_at: 2025-09-10
error_codes: 502, upstream prematurely closed connection, Connection refused
---

# Nginx 502 Bad Gateway 排查手册

## 故障现象
用户访问网关接口直接返回 `HTTP 502 Bad Gateway`，Nginx 错误日志 `/var/log/nginx/error.log` 频繁出现 `upstream prematurely closed connection while reading response header from upstream` 或 `connect() failed (111: Connection refused)`。

## 常见根因
1. 上游后端进程（如 Java/Python/PHP-FPM）已经崩溃、重启或根本未监听对应端口。
2. 后端服务因为 OOM 被操作系统 kill，导致 TCP 连接被突然重置（RST）。
3. Nginx 与上游之间的 `keepalive` 超时配置不匹配（上游空闲超时短于 Nginx）。

## 排查命令与步骤
```bash
# 1. 查看 Nginx 最近 50 条错误日志，确认报错是 Connection refused 还是 prematurely closed
tail -n 50 /var/log/nginx/error.log | grep -E "502|upstream"

# 2. 检查上游后端服务端口是否存活
ss -tlnp | grep 8080

# 3. 检查后端进程是否刚发生过 OOM 被系统强杀
dmesg -T | grep -i "killed process"
```

## 应急止损方案
- 若后端单节点挂掉：立即在 Nginx `upstream` 中摘除故障节点并 reload（`nginx -s reload`），优先恢复整体可用性。
- 若为 Keepalive 竞态导致的偶发 502：确保上游 `server.tomcat.keep-alive-timeout` 大于 Nginx 的 `keepalive_timeout`（建议上游 65s，Nginx 60s）。
