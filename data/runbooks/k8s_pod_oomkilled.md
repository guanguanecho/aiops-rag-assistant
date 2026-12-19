---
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
```bash
# 1. 确认 Pod 上一次退出的具体原因和 Exit Code
kubectl describe pod <pod-name> -n <namespace> | grep -A 10 "Last State"

# 2. 查看节点内核 OOM 日志，确认具体被杀的进程和内存占用
dmesg -T | grep -i -E "oom|killed process"

# 3. 实时观察同服务其他健康 Pod 的内存增长趋势
kubectl top pod -l app=<app-name> -n <namespace>
```

## 应急止损与根治方案
- **止损**：临时调高 Deployment 的 `limits.memory`（例如从 `2Gi` 扩至 `4Gi`）并滚动发布，快速恢复线上流量。
- **取证**：在 JVM 启动参数加上 `-XX:+HeapDumpOnOutOfMemoryError -XX:HeapDumpPath=/data/dumps`，保留现场 `hprof` 文件供 MAT 分析泄漏点。
- **规范**：Java 容器堆上限建议设为容器 `limits.memory` 的 70%～75%，为 Metaspace、线程栈和 DirectBuffer 留出堆外空间。
