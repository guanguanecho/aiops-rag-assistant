---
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
