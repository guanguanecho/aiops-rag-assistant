r"""
v2.0 核心积木（一）：AIOps 只读诊断工具沙箱（OpsToolRegistry）
==============================================================
设计亮点：
1. 仿真企业级可观测性数据源：内置 3 组经典“表面症状 vs 底层真凶”的线上联动故障现场；
2. RAG-as-a-Tool：将 v0.7 的混合检索 + BGE-Reranker 知识库封装为 `search_ops_kb` 工具，
   由 Agent 自主决定何时检索、用什么专业关键词检索；
3. 安全红线（Read-Only Safety）：严格校验工具白名单，仅暴露只读诊断接口，杜绝高危误操作。
"""

import json
from typing import Any
from langchain_core.documents import Document
from src.kb_manager import OpsKnowledgeBaseManager


# ============================================================
# 仿真线上环境实时数据（模拟 Prometheus 监控 / Loki 日志 / K8s API）
# ============================================================
MOCK_METRICS: dict[str, dict[str, Any]] = {
    "payment-gateway": {
        "service": "payment-gateway",
        "cluster": "prod-cn-east-1",
        "cpu_usage": "28%",
        "memory_usage": "41%",
        "qps": 1420,
        "error_5xx_rate": "36.4% (主要为 504 Gateway Timeout)",
        "p99_latency_ms": 60012,
        "upstream_dependencies": ["order-service", "user-service"],
        "alert_summary": "Nginx 入口层大量请求卡满 60s 返回 504，但网关自身 CPU/内存正常，耗时全部卡在 upstream_response_time。",
    },
    "order-service": {
        "service": "order-service",
        "cluster": "prod-cn-east-1",
        "cpu_usage": "42%",
        "memory_usage": "64%",
        "qps": 980,
        "error_5xx_rate": "41.8%",
        "p99_latency_ms": 30450,
        "db_pool_active": "100 / 100 (已完全打满!)",
        "db_pool_waiting_threads": 268,
        "upstream_dependencies": ["mysql-order-master"],
        "alert_summary": "HikariCP 数据库连接池 100% 耗尽，大量业务线程阻塞等待获取数据库连接。",
    },
    "feed-service": {
        "service": "feed-service",
        "cluster": "prod-cn-east-1",
        "cpu_usage": "35%",
        "memory_usage": "52%",
        "qps": 3100,
        "error_5xx_rate": "18.2%",
        "p99_latency_ms": 4850,
        "redis_cluster_cpu": "99.2% (单核打满!)",
        "redis_slowlog_count_5m": 412,
        "upstream_dependencies": ["redis-feed-cluster"],
        "alert_summary": "信息流接口周期性毛刺超时，下游 Redis 主节点单核 CPU 飙升至 99%，慢查询激增。",
    },
    "report-worker": {
        "service": "report-worker",
        "cluster": "prod-cn-east-1",
        "cpu_usage": "61%",
        "memory_usage": "99.8% (4092Mi / 4096Mi)",
        "qps": 12,
        "error_5xx_rate": "N/A (异步离线任务)",
        "p99_latency_ms": 18200,
        "upstream_dependencies": ["mysql-bi-replica"],
        "alert_summary": "每晚整点生成大报表时容器内存直线飙升，随后进程突然中断失联。",
    },
}

MOCK_LOGS: dict[str, list[str]] = {
    "payment-gateway": [
        "[2026-12-23 03:11:02] ERROR [nginx] upstream timed out (110: Connection timed out) while reading response header from upstream, request: 'POST /api/v1/pay/confirm', upstream: 'http://order-service:8080/internal/order/lock', upstream_response_time: 60.004s",
        "[2026-12-23 03:11:05] ERROR [nginx] upstream timed out (110: Connection timed out), upstream: 'http://order-service:8080/internal/order/lock', status: 504",
        "[2026-12-23 03:11:09] WARN  [gateway] 下游 order-service 连续 50 次请求超时，尚未触发熔断。",
    ],
    "order-service": [
        "[2026-12-23 03:10:48] ERROR [HikariPool-1] HikariPool-1 - Connection is not available, request timed out after 30001ms. (active=100, idle=0, waiting=268)",
        "[2026-12-23 03:10:51] ERROR [OrderDao] java.sql.SQLTransientConnectionException: MySQL Error 1040 Too many connections / pool exhausted",
        "[2026-12-23 03:10:55] WARN  [SlowSQL] 检测到未走索引的全表更新事务长时间未提交：UPDATE t_order SET status=2 WHERE user_tag='vip_promo' (已持有行锁 142s，阻塞后续 89 个事务)",
    ],
    "feed-service": [
        "[2026-12-23 14:22:01] ERROR [RedisClient] redis.clients.jedis.exceptions.JedisConnectionException: java.net.SocketTimeoutException: Read timed out (2000ms)",
        "[2026-12-23 14:22:04] WARN  [RedisMonitor] SLOWLOG 捕获慢命令：HGETALL hot:feed:timeline:global 耗时 1840ms，该 Hash Key 大小约 210MB（包含 48 万个 field）！",
        "[2026-12-23 14:22:08] ERROR [FeedController] 获取首页推荐流失败，降级返回空列表。",
    ],
    "report-worker": [
        "[2026-12-23 02:00:15] INFO  [ExportJob] 开始导出月度全量交易明细（共 320 万行）...",
        "[2026-12-23 02:01:42] WARN  [JVM] GC pause (G1 Evacuation Pause) 耗时 3.4s，堆内存占用 3.6GB/3.8GB",
        "[2026-12-23 02:01:58] ERROR [System] 进程无优雅退出日志，连接突然断开（疑似被宿主机内核强杀）。",
    ],
}

MOCK_K8S_PODS: dict[str, dict[str, Any]] = {
    "payment-gateway": {
        "deployment": "payment-gateway",
        "replicas": "4/4 Ready",
        "status": "Running",
        "restarts_last_1h": 0,
        "last_exit_code": 0,
        "last_termination_reason": "None",
        "recent_events": ["Normal: Pod 健康检查正常，无重启或驱逐事件。"],
    },
    "order-service": {
        "deployment": "order-service",
        "replicas": "6/6 Ready",
        "status": "Running",
        "restarts_last_1h": 0,
        "last_exit_code": 0,
        "last_termination_reason": "None",
        "recent_events": ["Warning: Readiness probe 偶发超时（业务线程池阻塞）。"],
    },
    "feed-service": {
        "deployment": "feed-service",
        "replicas": "8/8 Ready",
        "status": "Running",
        "restarts_last_1h": 0,
        "last_exit_code": 0,
        "last_termination_reason": "None",
        "recent_events": ["Normal: 容器运行稳定，无 OOM 或 CrashLoop。"],
    },
    "report-worker": {
        "deployment": "report-worker",
        "replicas": "0/1 Ready",
        "status": "CrashLoopBackOff",
        "restarts_last_1h": 6,
        "last_exit_code": 137,
        "last_termination_reason": "OOMKilled",
        "memory_limit": "4Gi",
        "recent_events": [
            "Warning: Back-off restarting failed container report-worker",
            "Warning: Container report-worker was OOMKilled (Exit Code 137, 内存触发 cgroup 4Gi 上限被内核强杀)",
        ],
    },
}


# ============================================================
# OpenAI Function Calling 标准工具说明书（JSON Schema）
# ============================================================
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_service_metrics",
            "description": (
                "查询指定线上微服务的实时监控指标（CPU、内存、QPS、5xx 错误率、P99 延迟、连接池状态及下游依赖）。"
                "当用户报告某个具体服务出现故障、超时、卡顿或告警时，优先调用此工具排查现场。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service_name": {
                        "type": "string",
                        "description": "线上服务名，例如 payment-gateway、order-service、feed-service、report-worker",
                    }
                },
                "required": ["service_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_service_logs",
            "description": (
                "拉取指定线上服务最近 5 分钟的 ERROR / WARN 实时报错日志。"
                "适合定位具体的报错码、异常堆栈、慢 SQL 或慢查询 Key。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service_name": {
                        "type": "string",
                        "description": "线上服务名，例如 payment-gateway、order-service、feed-service、report-worker",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "可选的日志过滤关键词（留空则返回最近全部关键告警日志）",
                    },
                },
                "required": ["service_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_k8s_pod_status",
            "description": (
                "查询指定服务在 Kubernetes 集群中的 Pod 运行状态、重启次数、最后一次退出码（如 Exit Code 137 OOMKilled）和近期事件。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service_name": {
                        "type": "string",
                        "description": "K8s Deployment / 服务名，例如 report-worker、payment-gateway",
                    }
                },
                "required": ["service_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_ops_kb",
            "description": (
                "检索企业内部运维知识库（Runbook 排查手册、历史故障复盘、错误码对照表）。"
                "在通过监控/日志锁定故障现象或报错码后，必须调用此工具获取权威排查命令、高危操作禁忌和标准处置方案！"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "精准的运维检索语句，例如 'MySQL HikariPool 连接池耗尽 1040 排查' 或 'K8s Pod OOMKilled Exit Code 137'",
                    },
                    "service": {
                        "type": "string",
                        "description": "可选组件过滤：nginx / mysql / redis / kubernetes / java（不确定时留空）",
                    },
                },
                "required": ["query"],
            },
        },
    },
]


class OpsToolRegistry:
    """只读运维工具注册表与安全执行器"""

    ALLOWED_TOOLS = {
        "get_service_metrics",
        "query_service_logs",
        "get_k8s_pod_status",
        "search_ops_kb",
    }

    def __init__(self, kb: OpsKnowledgeBaseManager):
        self.kb = kb

    @staticmethod
    def get_schemas() -> list[dict[str, Any]]:
        return TOOL_SCHEMAS

    def execute(
        self, tool_name: str, raw_arguments: str
    ) -> tuple[str, list[tuple[Document, float]]]:
        """
        执行单个只读工具。
        返回：(给大模型阅读的文本结果, 本次若检索知识库命中的 [(父文档, 精排分), ...])
        raw_arguments 原始参数
        """
        # 安全护栏：严格白名单校验，绝不允许执行未注册或写操作工具
        if tool_name not in self.ALLOWED_TOOLS:
            return (
                json.dumps(
                    {"error": f"安全拦截：工具 '{tool_name}' 不在只读白名单中，禁止执行。"},
                    ensure_ascii=False,
                ),
                [],
            )

        try:
            args = json.loads(raw_arguments) if raw_arguments else {}
        except json.JSONDecodeError:
            return (
                json.dumps({"error": f"工具参数 JSON 解析失败：{raw_arguments}"}, ensure_ascii=False),
                [],
            )

        if tool_name == "get_service_metrics":
            return self._get_service_metrics(args.get("service_name", "")), []
        if tool_name == "query_service_logs":
            return self._query_service_logs(args.get("service_name", ""), args.get("keyword", "")), []
        if tool_name == "get_k8s_pod_status":
            return self._get_k8s_pod_status(args.get("service_name", "")), []
        if tool_name == "search_ops_kb":
            return self._search_ops_kb(args.get("query", ""), args.get("service", ""))

        return "未知工具", []

    @staticmethod
    def _normalize_service(name: str) -> str:
        return name.strip().lower()

    def _get_service_metrics(self, service_name: str) -> str:
        svc = self._normalize_service(service_name)
        data = MOCK_METRICS.get(svc)
        if not data:
            return json.dumps(
                {
                    "status": "NOT_FOUND",
                    "message": f"未找到服务 '{service_name}' 的实时监控。当前在线可查服务：{list(MOCK_METRICS.keys())}",
                },
                ensure_ascii=False,
            )
        return json.dumps(data, ensure_ascii=False, indent=2)

    def _query_service_logs(self, service_name: str, keyword: str = "") -> str:
        svc = self._normalize_service(service_name)
        logs = MOCK_LOGS.get(svc)
        if not logs:
            return json.dumps(
                {
                    "status": "NOT_FOUND",
                    "message": f"未找到服务 '{service_name}' 的日志。可查服务：{list(MOCK_LOGS.keys())}",
                },
                ensure_ascii=False,
            )
        if keyword.strip():
            kw = keyword.strip().lower()
            matched = [line for line in logs if kw in line.lower()]
            # 若关键词过滤太严导致为空，则兜底返回全量报错日志，避免漏掉关键线索
            logs = matched if matched else logs
        return json.dumps({"service": svc, "recent_logs": logs}, ensure_ascii=False, indent=2)

    def _get_k8s_pod_status(self, service_name: str) -> str:
        svc = self._normalize_service(service_name)
        pod = MOCK_K8S_PODS.get(svc)
        if not pod:
            return json.dumps(
                {
                    "status": "NOT_FOUND",
                    "message": f"K8s 集群中未找到 '{service_name}'。可查服务：{list(MOCK_K8S_PODS.keys())}",
                },
                ensure_ascii=False,
            )
        return json.dumps(pod, ensure_ascii=False, indent=2)

    def _search_ops_kb(self, query: str, service: str = "") -> tuple[str, list[tuple[Document, float]]]:
        explicit_filters = {"service": service.strip().lower()} if service and service.strip() else None
        docs = self.kb.retrieve(query, top_k=2, explicit_filters=explicit_filters)

        # 若带了过滤没捞到，自动回退做一次全库检索防漏召回
        if not docs and explicit_filters is not None:
            docs = self.kb.retrieve(query, top_k=2, explicit_filters={})

        if not docs:
            return (
                "【知识库检索结果】未检索到高相关的运维手册或历史复盘（低于精排置信度阈值）。"
                "严禁凭空编造未查到的命令，请如实说明知识库无对应手册。",
                [],
            )

        blocks = []
        for idx, (doc, score) in enumerate(docs, start=1):
            m = doc.metadata
            blocks.append(
                f"[知识库文档 {idx}] 《{m.get('title', '未知')}》"
                f"（来源:{m.get('source', '')} | 服务:{m.get('service', '')} | "
                f"级别:{m.get('severity', '')} | 精排分:{score:.4f}）\n"
                f"{doc.page_content}"
            )
        return "\n\n" + ("\n\n" + "-" * 40 + "\n\n").join(blocks), docs