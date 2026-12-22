r"""
v0.6 完整版：多轮排障对话 + CRAG 自检纠错/拒答 + 精确引用流式助手（OpsPilotAssistant）
==================================================================================
串联整条生产级问答流水线：
  用户输入 -> [1. 多轮指代消解] -> [2. v0.5 二阶段检索 + CRAG 置信度自检与最多 1 次纠错重试]
           -> [3. 低置信度安全拒答 / 高置信度带 [1][2] 引用流式回答 + 写入滑动窗口记忆]

运行方式：
  1. 一键跑 4 轮综合验收剧本（涵盖：高置信直出 -> 多轮追问指代消解 -> 口语 CRAG 纠错 -> RabbitMQ 安全拒答）：
     D:\conda_envs\aiops-rag\python.exe src/v5_crag_assistant.py --demo
  2. 自由交互式多轮排障对话：
     D:\conda_envs\aiops-rag\python.exe src/v5_crag_assistant.py
"""

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
load_dotenv(BASE_DIR / ".env")

from langchain_core.documents import Document
from src.v4_rerank_rag import RerankOpsRAG
from src.crag_generator import OpsCRAGGenerator


@dataclass
class DiagnosisResult:
    """单轮诊断的完整结构化返回（方便后续 v1.0 Streamlit 网页端直接渲染右侧证据面板！）"""
    original_question: str
    standalone_question: str
    crag_status: str                     # HIGH_CONFIDENCE | CRAG_RECOVERED | SAFE_REFUSAL
    rewritten_query: str | None = None
    final_docs: list[tuple[Document, float]] = field(default_factory=list)
    answer: str = ""


class OpsPilotAssistant:
    """v0.6 OpsPilot 多轮排障智能助手"""

    def __init__(
        self,
        high_confidence_threshold: float = 0.65,
        min_rerank_score: float = 0.35,
        max_history_turns: int = 4,
    ):
        self.high_confidence_threshold = high_confidence_threshold
        self.min_rerank_score = min_rerank_score
        self.max_history_turns = max_history_turns

        self.rag = RerankOpsRAG(min_rerank_score=min_rerank_score)
        self.generator = OpsCRAGGenerator(
            api_key=os.getenv("LLM_API_KEY", "").strip(),
            base_url=os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").strip(),
            model_name=os.getenv("LLM_MODEL", "deepseek-chat").strip(),
        )
        self.history: list[tuple[str, str]] = []

    def initialize(self, force_rebuild: bool = False) -> None:
        self.rag.build(force_rebuild=force_rebuild)
        print("[v0.6 OpsPilot 多轮 CRAG 排障助手已就绪]\n")

    def clear_history(self) -> None:
        self.history.clear()

    def ask(
        self,
        question: str,
        top_k: int = 3,
        stream: bool = True,
        verbose: bool = True,
    ) -> DiagnosisResult:
        """执行一轮完整的多轮指代消解 + CRAG 检索自检 + 带引用流式生成"""
        # ---------------------------------------------------------
        # 第 1 板斧：多轮对话指代消解
        # ---------------------------------------------------------
        standalone_q = self.generator.condense_with_history(
            question, self.history, max_turns=self.max_history_turns
        )

        # ---------------------------------------------------------
        # 第 2 板斧：CRAG 自检闭环（首次精排 -> 置信度判断 -> 最多重试 1 次）
        # ---------------------------------------------------------
        docs_round1 = self.rag.retrieve(standalone_q, top_k=top_k)
        score_round1 = docs_round1[0][1] if docs_round1 else 0.0

        rewritten_q: str | None = None
        final_docs = docs_round1

        if score_round1 >= self.high_confidence_threshold:
            crag_status = "HIGH_CONFIDENCE"
        else:
            # 置信度不够高（< 0.65 或 0 命中）-> 触发 CRAG 自我纠错改写再搜第 2 轮！
            rewritten_q = self.generator.rewrite_for_crag(standalone_q)
            docs_round2 = self.rag.retrieve(rewritten_q, top_k=top_k)
            score_round2 = docs_round2[0][1] if docs_round2 else 0.0

            # 择优录取两轮中最高精排分的那一轮
            if score_round2 > score_round1:
                final_docs = docs_round2

            best_final_score = final_docs[0][1] if final_docs else 0.0
            if best_final_score >= self.min_rerank_score:
                crag_status = "CRAG_RECOVERED"
            else:
                crag_status = "SAFE_REFUSAL"
                final_docs = []

        if verbose:
            print("\n" + "=" * 76)
            print(f"【v0.6 全链路诊断】用户原问：{question}")
            if standalone_q != question:
                print(f"  1) 多轮指代消解  : {standalone_q}")
            else:
                print("  1) 多轮指代消解  : 无需补全（独立问题）")
            print(f"  2) 首次精排最高分: {score_round1:.4f} (高置信阈值={self.high_confidence_threshold})")
            if rewritten_q is not None:
                print(f"  3) CRAG 纠错改写 : {rewritten_q}")
                best_after = final_docs[0][1] if final_docs else 0.0
                print(f"     -> 纠错后最高分: {best_after:.4f} | 最终判定: {crag_status}")
            else:
                print(f"  3) CRAG 状态判定 : {crag_status}（直通生成，不触发二次检索）")
            print("=" * 76)

        # ---------------------------------------------------------
        # 第 3 板斧：安全拒答 或 带精确引用流式生成
        # ---------------------------------------------------------
        if crag_status == "SAFE_REFUSAL":
            refusal_msg = (
                "【安全拒答】当前运维知识库中未检索到与该故障高相关的排查手册或历史复盘"
                "（CRAG 二次纠错检索后仍低于置信度阈值）。\n"
                "为避免编造高危线上命令引发二次事故，建议您：\n"
                "1. 补充更具体的错误日志、服务名或报错码重试；\n"
                "2. 直接联系对应模块的值班 OnCall 工程师人工介入排查。"
            )
            print(f"\n【OpsPilot 排障助手】\n{refusal_msg}\n")
            return DiagnosisResult(
                original_question=question,
                standalone_question=standalone_q,
                crag_status=crag_status,
                rewritten_query=rewritten_q,
                final_docs=[],
                answer=refusal_msg,
            )

        print("\n【OpsPilot 排障助手】")
        chunks_out: list[str] = []
        for token in self.generator.generate_stream(standalone_q, final_docs):
            if stream:
                print(token, end="", flush=True)
            chunks_out.append(token)
        answer_text = "".join(chunks_out)
        if not stream:
            print(answer_text)

        refs_text = self.generator.format_references(final_docs)
        print("\n" + refs_text + "\n")

        # 写入滑动窗口对话记忆（保留独立问题与回答前段摘要）
        self.history.append((standalone_q, answer_text))
        if len(self.history) > self.max_history_turns:
            self.history = self.history[-self.max_history_turns :]

        return DiagnosisResult(
            original_question=question,
            standalone_question=standalone_q,
            crag_status=crag_status,
            rewritten_query=rewritten_q,
            final_docs=final_docs,
            answer=answer_text,
        )


def main() -> None:
    assistant = OpsPilotAssistant()
    assistant.initialize()

    if "--demo" in sys.argv:
        # 4 轮压轴验收剧本：一次测完 v0.6 全部三大能力！
        demo_turns = [
            "Nginx 报 504 Gateway Timeout 怎么排查？",
            "那它和 502 有啥区别？能直接调大超时时间吗？",
            "对了，如果零点一过商品页全卡死了、数据库也连不上，以前出过类似事故吗？",
            "顺便问下，RabbitMQ 死信队列堆积触发内存告警怎么处理？",
        ]
        for turn_idx, q in enumerate(demo_turns, start=1):
            print(f"\n{'#' * 25} 第 {turn_idx} 轮对话 {'#' * 25}")
            assistant.ask(q, stream=True, verbose=True)
        return

    print("命令：直接提问开始多轮排障 | /history 查看记忆 | /clear 清空记忆 | exit 退出\n")
    while True:
        q = input("运维提问 > ").strip()
        if not q:
            continue
        if q.lower() in {"exit", "quit", "q"}:
            print("已退出 OpsPilot。")
            break
        if q == "/clear":
            assistant.clear_history()
            print("已清空对话记忆。\n")
            continue
        if q == "/history":
            print(f"\n当前滑动窗口记忆（共 {len(assistant.history)} 轮）：")
            for i, (uq, _) in enumerate(assistant.history, 1):
                print(f"  第 {i} 轮：{uq}")
            print()
            continue

        assistant.ask(q, stream=True, verbose=True)


if __name__ == "__main__":
    main()