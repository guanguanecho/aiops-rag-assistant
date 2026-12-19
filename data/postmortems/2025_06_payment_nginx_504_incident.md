---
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
