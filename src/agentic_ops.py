r"""
v2.0 核心积木（二）：Agentic AIOps 实时排障引擎（OpsAgent）
===========================================================
实现标准 ReAct（Thought -> Action / Tool Calling -> Observation -> Final Answer）闭环：
1. 自动判断是否需要调用线上监控、日志、K8s Pod 工具查现场；
2. 查到表面现象后能够继续深挖下游依赖（如 payment-gateway 504 -> 追查 order-service 慢 SQL）；
3. 锁定根因后自动调用 `search_ops_kb` 翻阅企业运维手册，融合【实时现场证据 + 权威文档】作答；
4. 内置最大步数熔断（max_steps）与全链路耗时/Token 统计。

命令行直接体验：
    D:\conda_envs\aiops-rag\python.exe src/agentic_ops.py
"""

import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from dotenv import load_dotenv
from langchain_core.documents import Document
from openai import OpenAI

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
load_dotenv(BASE_DIR / ".env")

from src.kb_manager import OpsKnowledgeBaseManager
from src.ops_tools import OpsToolRegistry


@dataclass
class ToolStep:
    """单次工具调用轨迹（供右侧白盒面板与 v2.1 Trace 日志展示）"""
    step_no: int
    tool_name: str
    arguments: str
    observation: str
    latency_ms: float
    kb_docs: list[tuple[Document, float]] = field(default_factory=list)


@dataclass
class AgentRunResult:
    """单次 Agent 完整诊断结果"""
    question: str
    answer: str
    steps: list[ToolStep] = field(default_factory=list)
    cited_docs: list[tuple[Document, float]] = field(default_factory=list)
    total_latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    stopped_by_max_steps: bool = False


AGENT_SYSTEM_PROMPT = """你是一位顶级的资深 SRE / AIOps 智能排障专家（OpsPilot Agent）。
你不仅拥有企业运维知识库（`search_ops_kb`），还拥有实时只读诊断工具（查监控 `get_service_metrics`、查日志 `query_service_logs`、查 K8s 状态 `get_k8s_pod_status`）。

请严格遵守以下 5 条企业级排障规范：
1. 【先查现场，拒绝盲猜】当用户提到具体线上服务（如 payment-gateway、order-service、feed-service、report-worker）发生故障时，先调用监控/日志/K8s 工具摸清实时真相。
2. 【顺藤摸瓜，深挖根因】如果日志或监控显示问题出在下游依赖服务（例如网关 504 是因为下游 order-service 超时），必须继续追查下游服务的监控和日志，直到找到真正元凶！
3. 【查完现场必查手册】锁定故障组件或报错码后，必须调用 `search_ops_kb` 检索企业运维手册，确保你给出的排查命令、SQL 和高危操作警示严格来自内部权威文档，绝不凭空编造。
4. 【知识库兜底与拒答】如果查不到某服务实时数据且知识库也没有相关手册（如 Kafka / RabbitMQ），必须坦诚说明未查到，严禁编造线上命令。
5. 【输出结构清晰】最终报告请按以下结构输出：
   - **一、实时现场诊断链**（列出你查到的关键指标、报错日志和根因传导路径）
   - **二、知识库权威排查命令与止血方案**（引用对应手册标题，标明高危操作禁忌）
   - **三、长期整改建议**（仅提供建议命令，提醒需由值班工程师人工审批执行）
"""


class OpsAgent:
    """结合 Tool Calling 实时诊断与 RAG 知识库的 Agentic AIOps 引擎"""

    def __init__(
        self,
        kb: OpsKnowledgeBaseManager,
        api_key: str,
        base_url: str,
        model_name: str,
        temperature: float = 0.2,
    ):
        self.kb = kb
        self.tools = OpsToolRegistry(kb)
        self.model_name = model_name
        self.temperature = temperature
        self.client: OpenAI | None = None
        if api_key and api_key != "请填入你的API_KEY":
            self.client = OpenAI(api_key=api_key, base_url=base_url)

    def has_client(self) -> bool:
        return self.client is not None

    def run(
        self,
        question: str,
        history: list[tuple[str, str]] | None = None,
        max_steps: int = 6,
        on_step: Callable[[ToolStep], None] | None = None,
    ) -> AgentRunResult:
        """执行多步 ReAct 工具调用循环并返回结构化诊断报告"""
        t_start = time.perf_counter()

        if self.client is None:
            return AgentRunResult(
                question=question,
                answer="【提示】.env 未配置有效的 LLM_API_KEY，无法运行 Agentic 诊断。",
            )

        # 组装对话上下文（保留最近 3 轮历史，控制上下文长度）
        messages: list[dict] = [{"role": "system", "content": AGENT_SYSTEM_PROMPT}]
        if history:
            for u_q, a_ans in history[-3:]:
                messages.append({"role": "user", "content": u_q})
                messages.append({"role": "assistant", "content": a_ans[:500]})
        messages.append({"role": "user", "content": question})

        steps: list[ToolStep] = []
        cited_map: dict[str, tuple[Document, float]] = {}
        prompt_tokens = 0
        completion_tokens = 0
        step_counter = 0

        for _ in range(max_steps):
            resp = self.client.chat.completions.create(
                model=self.model_name,
                messages=messages,
                tools=self.tools.get_schemas(),
                tool_choice="auto",
                temperature=self.temperature,
            )

            # 统计本轮 Token 消耗
            if getattr(resp, "usage", None):
                prompt_tokens += resp.usage.prompt_tokens or 0
                completion_tokens += resp.usage.completion_tokens or 0

            msg = resp.choices[0].message
            tool_calls = getattr(msg, "tool_calls", None)

            # 情况 A：大模型没有再开“派工单”，说明证据齐全，直接返回最终答案！
            if not tool_calls:
                final_answer = (msg.content or "").strip()
                total_ms = (time.perf_counter() - t_start) * 1000
                cited_docs = sorted(cited_map.values(), key=lambda x: x[1], reverse=True)
                return AgentRunResult(
                    question=question,
                    answer=final_answer,
                    steps=steps,
                    cited_docs=cited_docs,
                    total_latency_ms=total_ms,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=prompt_tokens + completion_tokens,
                    stopped_by_max_steps=False,
                )

            # 情况 B：大模型开出了“派工单”，先把 assistant 的派工单消息写入历史
            serialized_calls = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments or "{}",
                    },
                }
                for tc in tool_calls
            ]
            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": serialized_calls,
                }
            )

            # 逐个执行工具并把真实结果塞回 messages
            for tc in tool_calls:
                step_counter += 1
                t_tool = time.perf_counter()
                obs_text, kb_docs = self.tools.execute(
                    tc.function.name, tc.function.arguments or "{}"
                )
                tool_ms = (time.perf_counter() - t_tool) * 1000

                # 收集本次工具命中的知识库父文档（按 parent_id 去重保留最高分）
                for doc, score in kb_docs:
                    pid = doc.metadata.get("parent_id", doc.metadata.get("source", ""))
                    if pid not in cited_map or score > cited_map[pid][1]:
                        cited_map[pid] = (doc, score)

                step_record = ToolStep(
                    step_no=step_counter,
                    tool_name=tc.function.name,
                    arguments=tc.function.arguments or "{}",
                    observation=obs_text,
                    latency_ms=tool_ms,
                    kb_docs=kb_docs,
                )
                steps.append(step_record)
                if on_step:
                    on_step(step_record)

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": obs_text,
                    }
                )

        # 安全熔断：达到 max_steps 仍未结束时，撤掉 tools 强制收尾汇总，杜绝死循环！
        messages.append(
            {
                "role": "user",
                "content": "已达到最大工具调用步数上限，请立即基于目前收集到的所有证据给出最终根因诊断与处置建议。",
            }
        )
        final_resp = self.client.chat.completions.create(
            model=self.model_name,
            messages=messages,
            temperature=self.temperature,
        )
        if getattr(final_resp, "usage", None):
            prompt_tokens += final_resp.usage.prompt_tokens or 0
            completion_tokens += final_resp.usage.completion_tokens or 0

        total_ms = (time.perf_counter() - t_start) * 1000
        cited_docs = sorted(cited_map.values(), key=lambda x: x[1], reverse=True)
        return AgentRunResult(
            question=question,
            answer=(final_resp.choices[0].message.content or "").strip(),
            steps=steps,
            cited_docs=cited_docs,
            total_latency_ms=total_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            stopped_by_max_steps=True,
        )


if __name__ == "__main__":
    kb = OpsKnowledgeBaseManager(min_rerank_score=0.35)
    kb.sync_and_load()

    agent = OpsAgent(
        kb=kb,
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        base_url=os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").strip(),
        model_name=os.getenv("LLM_MODEL", "deepseek-chat").strip(),
    )

    test_cases = [
        "紧急告警！payment-gateway 刚刚突然大量报 504 超时，帮我查一下线上实时状态并定位真正根因，给出处置方案！",
        "report-worker 昨晚跑报表任务老是莫名其妙中断，帮我看看 K8s 容器是不是出问题了，怎么解决？",
    ]

    for idx, q in enumerate(test_cases, start=1):
        print("\n" + "=" * 80)
        print(f"【v2.0 Agent 实战演练 #{idx}】用户提问：{q}")
        print("=" * 80)

        def _print_step(s: ToolStep) -> None:
            preview = s.observation.replace("\n", " ")[:140]
            print(f"  🔧 [第 {s.step_no} 步调用工具] {s.tool_name}({s.arguments}) | 耗时 {s.latency_ms:.1f}ms")
            print(f"     └─ 现场反馈：{preview}...")

        res = agent.run(q, on_step=_print_step)
        print("\n" + "-" * 80)
        print("📋 【Agent 最终诊断报告】")
        print(res.answer)
        print("-" * 80)
        print(
            f"📊 统计：共调用 {len(res.steps)} 次工具 | 引用知识库 {len(res.cited_docs)} 篇 | "
            f"总耗时 {res.total_latency_ms / 1000:.2f}s | Token 消耗 {res.total_tokens}"
        )
        