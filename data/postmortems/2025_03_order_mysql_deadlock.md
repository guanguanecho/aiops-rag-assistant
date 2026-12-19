---
title: 2025-03-18 订单支付回调 MySQL 死锁故障复盘
service: mysql
doc_type: postmortem
severity: P1
updated_at: 2025-03-18
error_codes: 1213, Deadlock found when trying to get lock
---

# 2025-03-18 订单支付回调 MySQL 死锁故障复盘

## 故障摘要
- **影响服务**：订单核心服务（`order-service`）
- **持续时长**：22 分钟（14:10 - 14:32）
- **报错信息**：`SQLSTATE[40001]: Serialization failure: 1213 Deadlock found when trying to get lock; try restarting transaction`

## 根因分析
大促流量高峰期间，支付渠道对同一批订单并发发送两次回调，同时定时任务也在扫描未支付订单做状态回写：
- 事务 A 先更新 `orders` 表再更新 `order_items` 表；
- 事务 B 先更新 `order_items` 表再更新 `orders` 表；
加锁顺序相反，在 InnoDB 行锁 + 间隙锁（Gap Lock）叠加下高频触发死锁。

## 排查取证命令
```sql
-- 查看最近一次死锁的完整双方 SQL 与持锁/等锁详情
SHOW ENGINE INNODB STATUS\G
```

## 改进措施（Action Items）
1. **统一加锁顺序**：所有涉及多表更新的事务，强制按“先主表 `orders`、后子表 `order_items`”的顺序加锁。
2. **引入分布式幂等锁**：支付回调入口先通过 Redis `SETNX order:pay:{order_id}` 做幂等拦截，杜绝同一订单并发回调。
3. 事务隔离级别评估后，将非强依赖幻读防护的业务表从 `REPEATABLE READ` 评估调整为 `READ COMMITTED` 以减少间隙锁冲突。
