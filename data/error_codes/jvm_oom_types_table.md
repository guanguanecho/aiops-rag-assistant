---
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
```bash
# 1. 查看 JVM 各区域内存与 GC 频率（每秒打印一次，共 10 次）
jstat -gcutil <PID> 1000 10

# 2. 导出堆内存快照供 Eclipse MAT 分析大对象（注意导出瞬间会短暂停顿 STW）
jmap -dump:live,format=b,file=/data/dumps/heap_$(date +%F_%H%M).hprof <PID>

# 3. 统计当前进程线程总数与各状态分布
jstack <PID> | grep "java.lang.Thread.State" | sort | uniq -c
```
