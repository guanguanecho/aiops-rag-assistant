"""
四代演进自动化对比评测脚本（eval/evaluate.py）
============================================
并排对比：
- v0.2_naive_rag     ：硬切 + 纯向量
- v0.3_parent_child  ：父子分块 + YAML 元数据
- v0.4_hybrid_rrf    ：持久化 + 混合检索(FAISS+BM25+RRF) + 元数据过滤 + 阈值初筛
- v0.5_bge_rerank    ：二阶段检索（粗排 Top-10 + BGE-Reranker 深度精排）
"""

import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.v1_naive_rag import NaiveOpsRAG
from src.v2_parent_child_rag import ParentChildOpsRAG
from src.v3_hybrid_rag import HybridOpsRAG
from src.v4_rerank_rag import RerankOpsRAG

DATASET_PATH = BASE_DIR / "eval" / "eval_dataset.json"


def run_benchmark(version_name: str, rag_instance, dataset: list[dict], top_k: int = 3) -> dict:
    answerable_total = 0
    hit_at_1 = 0
    hit_at_3 = 0
    mrr_sum = 0.0
    evidence_recall_sum = 0.0

    unanswerable_total = 0
    unanswerable_rejected = 0
    leaked_unanswerable = []
    missed_answerable = []

    for item in dataset:
        qid = item["id"]
        q = item["question"]
        expected = set(item["expected_sources"])
        must_contain = item.get("must_contain", [])
        is_unanswerable = item["is_unanswerable"]

        hits = rag_instance.retrieve(q, top_k=top_k)

        retrieved_sources: list[str] = []
        merged_context = "\n".join(doc.page_content for doc, _ in hits)
        for doc, _ in hits:
            src = doc.metadata["source"]
            if src not in retrieved_sources:
                retrieved_sources.append(src)

        if is_unanswerable:
            unanswerable_total += 1
            if len(hits) == 0:
                unanswerable_rejected += 1
            else:
                leaked_unanswerable.append(f"  * [{qid}] 未拦截: {q} -> 漏出 {retrieved_sources}")
        else:
            answerable_total += 1
            rank_found = None
            for idx, src in enumerate(retrieved_sources, start=1):
                if src in expected:
                    rank_found = idx
                    break

            if rank_found == 1:
                hit_at_1 += 1
            if rank_found is not None and rank_found <= 3:
                hit_at_3 += 1
                mrr_sum += 1.0 / rank_found

            if rank_found != 1:
                missed_answerable.append(f"  * [{qid}] 期望 {list(expected)} | 实际 {retrieved_sources} | 排名={rank_found}")

            if must_contain:
                found_kw = [kw for kw in must_contain if kw.lower() in merged_context.lower()]
                evidence_recall_sum += len(found_kw) / len(must_contain)

    return {
        "version": version_name,
        "hit_at_1": round(hit_at_1 / answerable_total, 4),
        "hit_at_3": round(hit_at_3 / answerable_total, 4),
        "mrr": round(mrr_sum / answerable_total, 4),
        "evidence_recall": round(evidence_recall_sum / answerable_total, 4),
        "unanswerable_rejection_rate": round(unanswerable_rejected / unanswerable_total, 4),
        "missed_answerable": missed_answerable,
        "leaked_unanswerable": leaked_unanswerable,
    }


def main() -> None:
    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

    v2 = NaiveOpsRAG()
    v2.build()
    res_v2 = run_benchmark("v0.2_naive_rag", v2, dataset)

    v3 = ParentChildOpsRAG()
    v3.build()
    res_v3 = run_benchmark("v0.3_parent_child", v3, dataset)

    v4 = HybridOpsRAG()
    v4.build()
    res_v4 = run_benchmark("v0.4_hybrid_rrf", v4, dataset)

    v5 = RerankOpsRAG()
    v5.build()
    res_v5 = run_benchmark("v0.5_bge_rerank", v5, dataset)

    all_results = [res_v2, res_v3, res_v4, res_v5]
    out_path = BASE_DIR / "eval" / "results_v0.5_compare.json"
    out_path.write_text(json.dumps(all_results, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 82)
    print("【四代演进对比成绩单：v0.2 -> v0.3 -> v0.4 -> v0.5】")
    print("=" * 82)
    print(f"{'版本':<22} | {'Hit@1':>7} | {'Hit@3':>7} | {'MRR':>6} | {'关键证据完整率':>12} | {'无答案拦截':>8}")
    print("-" * 82)
    for r in all_results:
        print(
            f"{r['version']:<22} | "
            f"{r['hit_at_1']*100:>6.1f}% | "
            f"{r['hit_at_3']*100:>6.1f}% | "
            f"{r['mrr']:>6.4f} | "
            f"{r['evidence_recall']*100:>11.1f}% | "
            f"{r['unanswerable_rejection_rate']*100:>7.1f}%"
        )
    print("=" * 82)

    if res_v5["missed_answerable"]:
        print("\n【v0.5 正常题未排第 1 明细】")
        for line in res_v5["missed_answerable"]:
            print(line)
    if res_v5["leaked_unanswerable"]:
        print("\n【v0.5 无答案题未拦截明细】")
        for line in res_v5["leaked_unanswerable"]:
            print(line)


if __name__ == "__main__":
    main()