---
title: MySQL 连接池耗尽与 1040 报错排查手册
service: mysql
doc_type: runbook
severity: P0
updated_at: 2025-11-02
error_codes: 1040, Too many connections, HikariPool-1 - Connection is not available
---

# MySQL 连接池耗尽与 1040 报错排查手册

## 故障现象
业务接口大量报错 `HikariPool-1 - Connection is not available, request timed out after 30000ms` 或数据库直接返回 `ERROR 1040 (HY000): Too many connections`。

## 常见根因
1. 存在未走索引的慢查询，导致大量数据库连接被长期占住无法归还。
2. 业务代码开启了长事务（例如在 `@Transactional` 事务内调用外部 HTTP 接口），拖慢连接释放。
3. 数据库 `max_connections` 过小，或微服务扩容后总连接池上限超过 MySQL 允许值。

## 排查命令与步骤
```sql
-- 1. 查看当前活跃连接数与最大允许连接数
SHOW STATUS LIKE 'Threads_connected';
SHOW VARIABLES LIKE 'max_connections';

-- 2. 找出执行时间最长、占着连接不放的 SQL（按 Time 倒序）
SELECT id, user, host, db, command, time, state, LEFT(info, 120) AS sql_snippet
FROM information_schema.processlist
WHERE command != 'Sleep'
ORDER BY time DESC
LIMIT 20;

-- 3. 检查是否存在长时间未提交的事务
SELECT trx_id, trx_state, trx_started, trx_mysql_thread_id, trx_query
FROM information_schema.innodb_trx
ORDER BY trx_started ASC;
```

## 应急止损方案
1. **紧急 Kill 慢查询**：确认非核心写入后，对阻塞最久的只读慢查询执行 `KILL <process_id>;`。
2. **临时调大连接上限**（前提是 DB 内存充足）：`SET GLOBAL max_connections = 2000;`。
3. 根治措施：为高频慢 SQL 补加联合索引，严禁在数据库事务内发起远程 RPC/HTTP 调用。
