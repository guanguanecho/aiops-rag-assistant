r"""
v0.4：持久化索引 + 混合检索（FAISS + BM25 + RRF）+ 元数据过滤 + 父文档回溯
==========================================================================
可直接运行体验缓存秒开与 RRF 诊断日志：
    D:\conda_envs\aiops-rag\python.exe src/v3_hybrid_rag.py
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
_hub_dir = Path(os.environ["HF_HOME"]) / "hub"
if (_hub_dir / "models--BAAI--bge-small-zh-v1.5").exists():
    os.environ.setdefault("HF_HUB_OFFLINE", "1")

from langchain_core.documents import Document
from src.data_prep import OpsDataPreparation
from src.index_store import OpsIndexStore
from src.hybrid_retriever import OpsHybridRetriever, HybridHit

DATA_DIR = BASE_DIR / "data"
INDEX_DIR = BASE_DIR / "vector_index"
EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"


class HybridOpsRAG:
    """v0.4 混合检索运维 RAG"""

    def __init__(
        self,
        data_dir: Path = DATA_DIR,
        index_dir: Path = INDEX_DIR,
        max_vector_distance: float = 0.85,
        min_bm25_score: float = 4.5,
    ):
        self.data_prep = OpsDataPreparation(data_dir)
        self.index_store = OpsIndexStore(model_name=EMBEDDING_MODEL, index_dir=index_dir)
        self.max_vector_distance = max_vector_distance
        self.min_bm25_score = min_bm25_score
        self.retriever: OpsHybridRetriever | None = None

    def build(self, force_rebuild: bool = False) -> None:
        self.data_prep.load_parent_documents()
        chunks = self.data_prep.split_to_child_chunks()
        vectorstore = self.index_store.build_or_load(chunks, force_rebuild=force_rebuild)
        self.retriever = OpsHybridRetriever(
            vectorstore=vectorstore,
            chunks=chunks,
            max_vector_distance=self.max_vector_distance,
            min_bm25_score=self.min_bm25_score,
        )
        print("[v0.4 HybridOpsRAG 初始化完成]\n")

    def _merge_hits_to_parents(
        self, hits: list[HybridHit]
    ) -> list[tuple[Document, float, list[str]]]:
        """
        将 RRF 命中的子块按 parent_id 去重并还原为完整父文档
        （注意：RRF 分数是越大越好，所以取最大 RRF 分并按从大到小排序！）
        """
        best_score: dict[str, float] = {}
        hit_sections: dict[str, list[str]] = defaultdict(list)

        for hit in hits:
            pid = hit.chunk.metadata["parent_id"]
            sec = hit.chunk.metadata.get("section_name", "未知章节")
            if pid not in best_score or hit.rrf_score > best_score[pid]:
                best_score[pid] = hit.rrf_score
            if sec not in hit_sections[pid]:
                hit_sections[pid].append(sec)

        sorted_pids = sorted(best_score.keys(), key=lambda pid: best_score[pid], reverse=True)
        return [
            (self.data_prep.parent_map[pid], best_score[pid], hit_sections[pid])
            for pid in sorted_pids
            if pid in self.data_prep.parent_map
        ]

    def retrieve(self, question: str, top_k: int = 3) -> list[tuple[Document, float]]:
        """与评测脚本保持统一接口：返回 [(完整父文档, RRF分), ...]"""
        if self.retriever is None:
            raise RuntimeError("请先调用 build()。")

        filters = self.retriever.extract_filters_from_query(question)
        hits = self.retriever.search(question, top_k=top_k * 2, filters=filters)
        if not hits:
            return []
        parent_results = self._merge_hits_to_parents(hits)
        return [(pdoc, score) for pdoc, score, _ in parent_results[:top_k]]

    def debug_query(self, question: str, top_k: int = 3) -> None:
        """打印完整的元数据过滤 + 双路排名 + RRF 融合诊断日志"""
        if self.retriever is None:
            raise RuntimeError("请先调用 build()。")

        filters = self.retriever.extract_filters_from_query(question)
        hits = self.retriever.search(question, top_k=top_k * 2, filters=filters)
        print("\n" + "=" * 72)
        print(f"【v0.4 诊断】问题：{question}")
        print(f"自动提取元数据过滤：{filters if filters else '无（全库搜索）'}")
        if not hits:
            print("结果：全部低于阈值，已直接拦截拒答（0 噪音）！")
            print("=" * 72)
            return

        for idx, h in enumerate(hits, 1):
            m = h.chunk.metadata
            v_str = f"第{h.vector_rank}名(距{h.vector_distance:.3f})" if h.vector_rank else "未过阈值"
            b_str = f"第{h.bm25_rank}名(分{h.bm25_score:.2f})" if h.bm25_rank else "未过阈值"
            print(f"  子块{idx} | {m['source']} · 《{m['section_name']}》 | 来源={h.sources} | 向量={v_str} | BM25={b_str} | RRF={h.rrf_score:.4f}")
        print("=" * 72)


if __name__ == "__main__":
    rag = HybridOpsRAG()
    rag.build()
    for test_q in [
        "Nginx 卡满 60 秒返回 504 Gateway Timeout，能不能直接调大 proxy_read_timeout？",
        "Kafka 消费者组频繁 Rebalance 导致消息积压上百万条，怎么排查处理？",
        "RabbitMQ 死信队列（DLX）消息堆积并触发内存告警如何应急处理？",
    ]:
        rag.debug_query(test_q)