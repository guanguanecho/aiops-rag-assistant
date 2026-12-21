r"""
v0.5：粗排（FAISS + BM25 + RRF）+ 精排（BGE-Reranker）二阶段运维 RAG
==================================================================
核心升级：
1. 粗排阶段适当放宽口径（先捞 Top-10 候选子块），保证“宁可多捞几个，绝不漏掉正确答案”；
2. 精排阶段交给 BGE-Reranker 逐个细查，把真正相关的顶到第 1 名，把无关噪音（Kafka/ES/RabbitMQ）直接打低分清零！
3. 可直接运行查看【精排前 vs 精排后】的分数变化：
   D:\conda_envs\aiops-rag\python.exe src/v4_rerank_rag.py
"""

import os
import sys
from collections import defaultdict
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
load_dotenv(BASE_DIR / ".env")

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HOME", r"D:\AIProject\cook-rag\model_cache")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# 关键细节：只有当 embedding 和 reranker 两个模型都已缓存到 D 盘时，才开启纯离线模式！
_hub_dir = Path(os.environ["HF_HOME"]) / "hub"
_local_reranker_dir = Path(os.environ["HF_HOME"]) / "bge-reranker-base"
if (_hub_dir / "models--BAAI--bge-small-zh-v1.5").exists():
    os.environ.setdefault("HF_HUB_OFFLINE", "1")

from langchain_core.documents import Document
from src.data_prep import OpsDataPreparation
from src.index_store import OpsIndexStore
from src.hybrid_retriever import OpsHybridRetriever
from src.reranker import OpsReranker

DATA_DIR = BASE_DIR / "data"
INDEX_DIR = BASE_DIR / "vector_index"
EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"
RERANKER_MODEL = str(_local_reranker_dir) if _local_reranker_dir.exists() else "BAAI/bge-reranker-base"


class RerankOpsRAG:
    """v0.5 二阶段检索（粗排 + Cross-Encoder 精排）运维 RAG"""

    def __init__(
        self,
        data_dir: Path = DATA_DIR,
        index_dir: Path = INDEX_DIR,
        min_rerank_score: float = 0.35,
    ):
        self.data_prep = OpsDataPreparation(data_dir)
        self.index_store = OpsIndexStore(model_name=EMBEDDING_MODEL, index_dir=index_dir)
        self.min_rerank_score = min_rerank_score
        self.retriever: OpsHybridRetriever | None = None
        self.reranker: OpsReranker | None = None

    def build(self, force_rebuild: bool = False) -> None:
        self.data_prep.load_parent_documents()
        chunks = self.data_prep.split_to_child_chunks()
        vectorstore = self.index_store.build_or_load(chunks, force_rebuild=force_rebuild)

        # 粗排阶段适当放宽阈值（保证高召回率），把“精准判生死”的任务交给精排模型！
        self.retriever = OpsHybridRetriever(
            vectorstore=vectorstore,
            chunks=chunks,
            max_vector_distance=1.05,
            min_bm25_score=2.0,
        )
        self.reranker = OpsReranker(
            model_name=RERANKER_MODEL,
            device="cpu",
            min_score=self.min_rerank_score,
        )
        print("[v0.5 RerankOpsRAG 初始化完成]\n")

    def _merge_reranked_to_parents(
        self, reranked_hits: list[tuple[Document, float]]
    ) -> list[tuple[Document, float, list[str]]]:
        """按精排分数从高到低，将子块去重聚合为完整父文档"""
        best_score: dict[str, float] = {}
        hit_sections: dict[str, list[str]] = defaultdict(list)

        for chunk, score in reranked_hits:
            pid = chunk.metadata["parent_id"]
            sec = chunk.metadata.get("section_name", "未知章节")
            if pid not in best_score or score > best_score[pid]:
                best_score[pid] = score
            if sec not in hit_sections[pid]:
                hit_sections[pid].append(sec)

        sorted_pids = sorted(best_score.keys(), key=lambda pid: best_score[pid], reverse=True)
        return [
            (self.data_prep.parent_map[pid], best_score[pid], hit_sections[pid])
            for pid in sorted_pids
            if pid in self.data_prep.parent_map
        ]

    def retrieve(self, question: str, top_k: int = 3) -> list[tuple[Document, float]]:
        """完整二阶段检索：粗排 Top-10 子块 -> 精排过滤 -> 父文档 Top-k"""
        if self.retriever is None or self.reranker is None:
            raise RuntimeError("请先调用 build()。")

        filters = self.retriever.extract_filters_from_query(question)
        coarse_hits = self.retriever.search(question, top_k=10, filters=filters)
        if not coarse_hits:
            return []

        candidate_chunks = [h.chunk for h in coarse_hits]
        reranked = self.reranker.rerank(question, candidate_chunks, top_k=top_k * 2)
        if not reranked:
            return []

        parent_results = self._merge_reranked_to_parents(reranked)
        return [(pdoc, score) for pdoc, score, _ in parent_results[:top_k]]

    def debug_query(self, question: str, top_k: int = 3) -> None:
        """直观打印【粗排候选】vs【Rerank 精排分数与拦截结果】"""
        if self.retriever is None or self.reranker is None:
            raise RuntimeError("请先调用 build()。")

        filters = self.retriever.extract_filters_from_query(question)
        coarse_hits = self.retriever.search(question, top_k=10, filters=filters)

        print("\n" + "=" * 76)
        print(f"【v0.5 精排诊断】问题：{question}")
        print(f"元数据过滤：{filters if filters else '无'} | 粗排捞出候选子块数：{len(coarse_hits)}")

        if not coarse_hits:
            print("-> 粗排阶段直接拦截（0 候选）。")
            print("=" * 76)
            return

        candidate_chunks = [h.chunk for h in coarse_hits]
        # 打印精排原始 0~1 概率分（包含被拦截掉的最高分，方便你亲眼看到 RabbitMQ 得了多少分！）
        all_scored = self.reranker.score_pairs(question, candidate_chunks)

        print("精排模型（BGE-Reranker）打分 Top-5（阈值 >= {:.2f} 才放行）：".format(self.min_rerank_score))
        for idx, (c, prob) in enumerate(all_scored[:5], 1):
            m = c.metadata
            status = "✅ 放行" if prob >= self.min_rerank_score else "❌ 拦截"
            print(f"  {idx}. [{status}] 精排分={prob:.4f} | {m['source']} · 《{m['section_name']}》")
        print("=" * 76)


if __name__ == "__main__":
    rag = RerankOpsRAG()
    rag.build()
    for q in [
        "Nginx 卡满 60 秒返回 504 Gateway Timeout，能不能直接调大 proxy_read_timeout？",
        "Kafka 消费者组频繁 Rebalance 导致消息积压上百万条，怎么排查处理？",
        "RabbitMQ 死信队列（DLX）消息堆积并触发内存告警如何应急处理？",
    ]:
        rag.debug_query(q)