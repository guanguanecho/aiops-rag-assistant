---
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
```bash
# 查看上一次崩溃容器的标准输出日志（--previous 非常关键！）
kubectl logs <pod-name> -n <namespace> --previous --tail=100

# 核对 ConfigMap 是否包含目标配置项
kubectl get configmap rec-service-config -n <namespace> -o yaml
```

## 止损与整改
- 立即执行 `kubectl rollout undo deployment/rec-service -n prod` 回滚至上一稳定版本（30 秒恢复）。
- CI/CD 流水线增加启动前 ConfigMap 必填项校验门禁，防止漏配配置流入生产。
