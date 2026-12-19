---
title: Redis 大 Key 导致的超时与慢查询排查手册
service: redis
doc_type: runbook
severity: P1
updated_at: 2025-10-28
error_codes: JedisConnectionException, Read timed out, RedisCommandTimeoutException
---

# Redis 大 Key 导致的超时与慢查询排查手册

## 故障现象
Redis CPU 周期性飙升至 90% 以上，业务端大量抛出 `JedisConnectionException: java.net.SocketTimeoutException: Read timed out` 或 `RedisCommandTimeoutException`，但总 QPS 并未明显暴涨。

## 常见根因
Redis 核心命令执行是单线程的。一旦某个大 Key（例如 String 超过 1MB，或 Hash/List/ZSet 元素超过 10,000 个）执行 `HGETALL`、`LRANGE 0 -1` 或同步 `DEL`，会阻塞主线程数十到数百毫秒，拖垮后续所有普通请求。

## 排查命令与步骤
```bash
# 1. 查看 Redis 慢查询日志（最近 20 条，单位微秒）
redis-cli -h <host> -p 6379 SLOWLOG GET 20

# 2. 在从节点（切勿直接在高负载主节点扫全库）扫描大 Key
redis-cli -h <slave-host> -p 6379 --bigkeys -i 0.1

# 3. 估算指定可疑 Key 的真实内存字节数
redis-cli -h <host> -p 6379 MEMORY USAGE <suspicious_key>
```

## 应急止损与根治方案
1. **严禁直接 `DEL` 大 Key**：同步删除百万级元素的 Hash 会直接卡死主线程！必须改用异步非阻塞删除命令 **`UNLINK <key>`**（Redis 4.0+）。
2. 禁止线上使用 `KEYS *`、`HGETALL` 遍历大集合，改用 `SCAN` / `HSCAN` 分批游标迭代。
3. 架构根治：对大 Hash 按 ID 取模拆分成多个小桶（如 `user:profile:{shard_id}`），大 String 开启 Gzip 压缩。
