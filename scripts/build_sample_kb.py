"""
一键生成 12 篇逼真的 AIOps 线上故障排查知识库文档（纯标准库，0 依赖）
运行方式：D:\conda_envs\cook-rag\python.exe scripts/build_sample_kb.py
"""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
TRIPLE_BACKTICK = "`" * 3

DOCS: dict[str, str] = {
    # ==================== 1. Runbooks（标准排查手册，5 篇） ====================
    "runbooks/nginx_502_bad_gateway.md": """---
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
~~~bash
# 1. 查看 Nginx 最近 50 条错误日志，确认报错是 Connection refused 还是 prematurely closed
tail -n 50 /var/log/nginx/error.log | grep -E "502|upstream"

# 2. 检查上游后端服务端口是否存活
ss -tlnp | grep 8080

# 3. 检查后端进程是否刚发生过 OOM 被系统强杀
dmesg -T | grep -i "killed process"
~~~

## 应急止损方案
- 若后端单节点挂掉：立即在 Nginx `upstream` 中摘除故障节点并 reload（`nginx -s reload`），优先恢复整体可用性。
- 若为 Keepalive 竞态导致的偶发 502：确保上游 `server.tomcat.keep-alive-timeout` 大于 Nginx 的 `keepalive_timeout`（建议上游 65s，Nginx 60s）。
""",

    "runbooks/nginx_504_gateway_timeout.md": """---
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
~~~bash
# 1. 检查 Nginx access.log 中 upstream_response_time 超过 30 秒的慢接口
awk '$NF > 30 {print $7, $9, $NF}' /var/log/nginx/access.log | tail -n 30

# 2. 查看当前 Nginx 代理超时参数配置
grep -rn "proxy_.*_timeout" /etc/nginx/conf.d/

# 3. 排查上游是否存在慢 SQL 或下游 RPC 阻塞（查看线程栈）
jstack <PID> | grep -A 15 "RUNNABLE|WAITING"
~~~

## 应急止损方案
1. **切勿盲目调大超时时间**：调大 `proxy_read_timeout` 可能导致 Nginx worker 连接被慢请求彻底打满，引发雪崩。
2. 优先对慢接口开启限流/降级，定位上游具体慢 SQL 或第三方接口卡死点；确属合理长耗时导出接口，再单独对该 `location` 放宽至 `proxy_read_timeout 120s`。
""",

    "runbooks/mysql_connection_pool_exhausted.md": """---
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
~~~sql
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
~~~

## 应急止损方案
1. **紧急 Kill 慢查询**：确认非核心写入后，对阻塞最久的只读慢查询执行 `KILL <process_id>;`。
2. **临时调大连接上限**（前提是 DB 内存充足）：`SET GLOBAL max_connections = 2000;`。
3. 根治措施：为高频慢 SQL 补加联合索引，严禁在数据库事务内发起远程 RPC/HTTP 调用。
""",

    "runbooks/k8s_pod_oomkilled.md": """---
title: Kubernetes Pod OOMKilled (Exit Code 137) 排查手册
service: kubernetes
doc_type: runbook
severity: P0
updated_at: 2025-12-01
error_codes: OOMKilled, Exit Code 137
---

# Kubernetes Pod OOMKilled (Exit Code 137) 排查手册

## 故障现象
Pod 状态频繁变为 `OOMKilled` 并不断重启，`kubectl describe pod` 显示 `Reason: OOMKilled` 且 `Exit Code: 137`（128 + 9，表示收到内核 `SIGKILL` 信号）。

## 常见根因
1. 容器内存使用量超过了 Pod 配置的 `resources.limits.memory`，触发 Linux cgroup OOM Killer。
2. Java 应用未正确配置容器内存感知参数（如 `-XX:MaxRAMPercentage=75.0`），导致堆内存 + 堆外内存叠加超出容器 limit。
3. 业务存在内存泄漏（如静态集合无限增长、大文件一次性读入内存）。

## 排查命令与步骤
~~~bash
# 1. 确认 Pod 上一次退出的具体原因和 Exit Code
kubectl describe pod <pod-name> -n <namespace> | grep -A 10 "Last State"

# 2. 查看节点内核 OOM 日志，确认具体被杀的进程和内存占用
dmesg -T | grep -i -E "oom|killed process"

# 3. 实时观察同服务其他健康 Pod 的内存增长趋势
kubectl top pod -l app=<app-name> -n <namespace>
~~~

## 应急止损与根治方案
- **止损**：临时调高 Deployment 的 `limits.memory`（例如从 `2Gi` 扩至 `4Gi`）并滚动发布，快速恢复线上流量。
- **取证**：在 JVM 启动参数加上 `-XX:+HeapDumpOnOutOfMemoryError -XX:HeapDumpPath=/data/dumps`，保留现场 `hprof` 文件供 MAT 分析泄漏点。
- **规范**：Java 容器堆上限建议设为容器 `limits.memory` 的 70%～75%，为 Metaspace、线程栈和 DirectBuffer 留出堆外空间。
""",

    "runbooks/redis_bigkey_latency.md": """---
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
~~~bash
# 1. 查看 Redis 慢查询日志（最近 20 条，单位微秒）
redis-cli -h <host> -p 6379 SLOWLOG GET 20

# 2. 在从节点（切勿直接在高负载主节点扫全库）扫描大 Key
redis-cli -h <slave-host> -p 6379 --bigkeys -i 0.1

# 3. 估算指定可疑 Key 的真实内存字节数
redis-cli -h <host> -p 6379 MEMORY USAGE <suspicious_key>
~~~

## 应急止损与根治方案
1. **严禁直接 `DEL` 大 Key**：同步删除百万级元素的 Hash 会直接卡死主线程！必须改用异步非阻塞删除命令 **`UNLINK <key>`**（Redis 4.0+）。
2. 禁止线上使用 `KEYS *`、`HGETALL` 遍历大集合，改用 `SCAN` / `HSCAN` 分批游标迭代。
3. 架构根治：对大 Hash 按 ID 取模拆分成多个小桶（如 `user:profile:{shard_id}`），大 String 开启 Gzip 压缩。
""",

    # ==================== 2. Postmortems（历史线上故障复盘，4 篇） ====================
    "postmortems/2025_03_order_mysql_deadlock.md": """---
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
~~~sql
-- 查看最近一次死锁的完整双方 SQL 与持锁/等锁详情
SHOW ENGINE INNODB STATUS\G
~~~

## 改进措施（Action Items）
1. **统一加锁顺序**：所有涉及多表更新的事务，强制按“先主表 `orders`、后子表 `order_items`”的顺序加锁。
2. **引入分布式幂等锁**：支付回调入口先通过 Redis `SETNX order:pay:{order_id}` 做幂等拦截，杜绝同一订单并发回调。
3. 事务隔离级别评估后，将非强依赖幻读防护的业务表从 `REPEATABLE READ` 评估调整为 `READ COMMITTED` 以减少间隙锁冲突。
""",

    "postmortems/2025_06_payment_nginx_504_incident.md": """---
title: 2025-06-12 支付网关全站 504 级联雪崩故障复盘
service: nginx
doc_type: postmortem
severity: P0
updated_at: 2025-06-12
error_codes: 504, 110: Connection timed out
---

# 2025-06-12 支付网关全站 504 级联雪崩故障复盘

## 故障摘要
- **影响服务**：支付网关（`payment-gateway`）及上游结算服务
- **故障等级**：P0（影响核心交易下单 18 分钟）
- **故障表现**：Nginx 网关出现大面积 `504 Gateway Timeout`，连带非支付类健康检查接口也超时失败。

## 根因分析
1. 第三方银行渠道接口突发抖动，平均响应时间从 200ms 飙升至 45s。
2. 支付服务调用第三方渠道时**未设置读超时（Read Timeout）且未做线程池隔离**，Tomcat 全部 200 个工作线程在 90 秒内被慢请求占满。
3. 上层 Nginx `proxy_read_timeout` 为 60s，且未对支付路由配置独立限流，最终拖垮整个网关。

## 应急止损动作
1. 在网关层对异常银行渠道接口开启熔断降级，直接快速失败（Fail-Fast），2 分钟内 Tomcat 线程池水位恢复正常。
2. 引导用户切换至备用支付通道。

## 长期整改
- 所有外部 HTTP/RPC 调用强制配置显式连接超时（2s）与读超时（5s），并接入 Sentinel / Resilience4j 熔断器。
- 核心交易与非核心接口实行线程池舱壁隔离。
""",

    "postmortems/2025_08_cache_avalanche_redis.md": """---
title: 2025-08-05 零点活动商品缓存雪崩 P0 故障复盘
service: redis
doc_type: postmortem
severity: P0
updated_at: 2025-08-05
error_codes: 503, Cache Avalanche, Too many connections
---

# 2025-08-05 零点活动商品缓存雪崩 P0 故障复盘

## 故障摘要
- **影响服务**：商品详情服务（`product-service`）
- **故障等级**：P0（00:00:05 爆发，持续 14 分钟）
- **故障表现**：零点整点大量商品接口响应飙升并触发 503 限流，底层 MySQL CPU 瞬间打满 100% 并报 `1040 Too many connections`。

## 根因分析
运营后台在活动预热时，将 8 万个热门商品的 Redis 缓存 TTL 全部写死了统一的 `86400` 秒（正好在次日 00:00:00 同时过期）。零点流量高峰一到，海量请求同时击穿缓存直打 MySQL，引发经典**缓存雪崩**。

## 止损与整改方案
1. **TTL 随机打散**：所有批量缓存写入必须加随机抖动，例如 `base_ttl + random(60, 600)` 秒，禁止整齐划一同时过期。
2. **互斥锁重建（Singleflight）**：缓存失效时，同一商品 Key 只允许 1 个线程回源查 DB，其余请求短暂等待或读取本地降级缓存。
3. 热点 Top 500 商品采用“逻辑过期 + 后台异步刷新”机制，永不物理失效。
""",

    "postmortems/2025_11_k8s_crashloopbackoff_config.md": """---
title: 2025-11-20 灰度发布配置缺失引发 Pod CrashLoopBackOff 复盘
service: kubernetes
doc_type: postmortem
severity: P1
updated_at: 2025-11-20
error_codes: CrashLoopBackOff, Exit Code 1
---

# 2025-11-20 灰度发布配置缺失引发 Pod CrashLoopBackOff 复盘

## 故障摘要
- **影响服务**：推荐召回服务（`rec-service`）
- **故障表现**：新版本灰度发布后，新启动的 Pod 反复重启并进入 `CrashLoopBackOff` 状态，退出码为 **`Exit Code: 1`**（注意：不是 OOMKilled 的 137）。

## 根因分析
新版本代码强依赖环境变量 `REDIS_CLUSTER_ADDR`，但测试环境已配置、生产环境 ConfigMap 漏配，导致进程启动初始化阶段直接抛出 `KeyError` 非零退出。

## 排查命令
~~~bash
# 查看上一次崩溃容器的标准输出日志（--previous 非常关键！）
kubectl logs <pod-name> -n <namespace> --previous --tail=100

# 核对 ConfigMap 是否包含目标配置项
kubectl get configmap rec-service-config -n <namespace> -o yaml
~~~

## 止损与整改
- 立即执行 `kubectl rollout undo deployment/rec-service -n prod` 回滚至上一稳定版本（30 秒恢复）。
- CI/CD 流水线增加启动前 ConfigMap 必填项校验门禁，防止漏配配置流入生产。
""",

    # ==================== 3. Error Codes（报错码与参数对照大表，3 篇） ====================
    "error_codes/http_gateway_error_table.md": """---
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
""",

    "error_codes/k8s_exit_codes_table.md": """---
title: Kubernetes 容器退出码（Exit Code）速查表
service: kubernetes
doc_type: error_table
severity: P2
updated_at: 2025-11-18
error_codes: Exit Code 0, Exit Code 1, Exit Code 126, Exit Code 127, Exit Code 137, Exit Code 139, Exit Code 143
---

# Kubernetes 容器退出码（Exit Code）速查表

## 常见 Exit Code 对照表

| Exit Code | 信号/含义 | 典型触发场景 | 首选排查命令 |
| :--- | :--- | :--- | :--- |
| **0** | 正常退出 | 批处理 Job 正常跑完，或主进程意外后台化导致前台退出 | 检查镜像 `ENTRYPOINT` 是否前台阻塞运行 |
| **1** | 应用级通用错误 | 代码异常崩溃、配置文件/环境变量缺失、依赖报错 | `kubectl logs <pod> --previous` |
| **126** | 命令不可执行 | 启动脚本缺少可执行权限（未 `chmod +x`）或格式不对 | 检查 Dockerfile 权限及换行符（CRLF vs LF） |
| **127** | 命令未找到 | 容器内缺少启动命令对应的二进制文件或 PATH 错误 | 检查镜像构建产物与启动命令拼写 |
| **137** | `SIGKILL` (128+9) | **最常见为内存超限触发 `OOMKilled`**，或优雅停机超时被强杀 | `kubectl describe pod` + 节点 `dmesg` |
| **139** | `SIGSEGV` (128+11) | 进程发生内存段错误（常见于 C/C++/JNI 原生扩展越界） | 检查核心转储文件（core dump）或原生库版本 |
| **143** | `SIGTERM` (128+15) | 收到 K8s 正常滚动更新或缩容发出的优雅停机信号 | 正常下线信号，关注业务是否正确处理优雅退出 |
""",

    "error_codes/jvm_oom_types_table.md": """---
title: Java JVM 常见 OutOfMemoryError 类型与排查对照表
service: java
doc_type: error_table
severity: P1
updated_at: 2025-12-05
error_codes: Java heap space, Metaspace, Direct buffer memory, unable to create native thread
---

# Java JVM 常见 OutOfMemoryError 类型与排查对照表

## 4 类高频 JVM OOM 对比表

| OOM 报错类型 | 发生内存区域 | 典型根因 | 关键调优/排查参数 |
| :--- | :--- | :--- | :--- |
| **`java.lang.OutOfMemoryError: Java heap space`** | 堆内存（Heap） | 对象泄漏无法 GC、大查询一次性加载百万行数据 | `-Xmx`、`-XX:MaxRAMPercentage=75.0`，用 `jmap` 导 dump |
| **`java.lang.OutOfMemoryError: Metaspace`** | 元空间（堆外） | 动态代理（CGLIB/反射）不断生成新类导致类加载器泄漏 | `-XX:MaxMetaspaceSize=512m`，用 `jstat -gcmetacapacity` 观察 |
| **`java.lang.OutOfMemoryError: Direct buffer memory`** | 直接内存（堆外） | Netty / NIO 申请堆外 `ByteBuffer` 未及时释放 | `-XX:MaxDirectMemorySize`，排查 Netty 内存泄漏检测日志 |
| **`java.lang.OutOfMemoryError: unable to create native thread`** | 操作系统线程数 | 线程池未复用导致线程无限创建，触及 Linux `ulimit -u` 或 `pids.max` | `jstack <PID>` 统计线程分布，检查 `ulimit -u` 与 `-Xss` |

## 线上紧急现场取证命令
~~~bash
# 1. 查看 JVM 各区域内存与 GC 频率（每秒打印一次，共 10 次）
jstat -gcutil <PID> 1000 10

# 2. 导出堆内存快照供 Eclipse MAT 分析大对象（注意导出瞬间会短暂停顿 STW）
jmap -dump:live,format=b,file=/data/dumps/heap_$(date +%F_%H%M).hprof <PID>

# 3. 统计当前进程线程总数与各状态分布
jstack <PID> | grep "java.lang.Thread.State" | sort | uniq -c
~~~
""",
}


def main() -> None:
    for rel_path, raw_content in DOCS.items():
        # 将占位符 ~~~ 还原成标准 Markdown 代码块反引号
        final_content = raw_content.replace("~~~", TRIPLE_BACKTICK).strip() + "\n"
        target = DATA_DIR / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(final_content, encoding="utf-8")
        print(f"已生成：{target.relative_to(BASE_DIR)}")
    print(f"\n全部完成！共生成 {len(DOCS)} 篇运维知识库文档。")


if __name__ == "__main__":
    main()