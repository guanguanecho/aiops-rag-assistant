"""
多版本自动化对比评测脚本（eval/evaluate.py）
==========================================
同时评测各版本 RAG 的 4 项核心指标：
1. Hit@1 / Hit@3：文档级命中率
2. MRR：平均倒数排名
3. Evidence Recall（关键证据完整率）：召回给大模型的上下文里，是否完整包含回答本题必须的命令/表格/关键要点
   （专门用来检验硬切分有没有把命令和表格腰斩！）
4. 无答案拒答拦截率：面对库里没有的故障，能否直接拦截
"""

import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.v1_naive_rag import NaiveOpsRAG
from src.v2_parent_child_rag import ParentChildOpsRAG

DATASET_PATH = BASE_DIR / "eval" / "eval_dataset.json"


def run_benchmark(version_name: str, rag_instance, dataset: list[dict], top_k: int = 3) -> dict:
    answerable_total = 0
    hit_at_1 = 0
    hit_at_3 = 0
    mrr_sum = 0.0
    evidence_recall_sum = 0.0

    unanswerable_total = 0
    unanswerable_rejected = 0
    missing_evidence_cases = []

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

            # 计算本道题的关键证据完整率（检查命令/表格关键词有没有被切丢）
            if must_contain:
                found_kw = [kw for kw in must_contain if kw.lower() in merged_context.lower()]
                missing_kw = [kw for kw in must_contain if kw.lower() not in merged_context.lower()]
                ev_recall = len(found_kw) / len(must_contain)
                evidence_recall_sum += ev_recall
                if missing_kw:
                    missing_evidence_cases.append(f"  * [{qid}] 缺失关键证据: {missing_kw}")

    summary = {
        "version": version_name,
        "hit_at_1": round(hit_at_1 / answerable_total, 4),
        "hit_at_3": round(hit_at_3 / answerable_total, 4),
        "mrr": round(mrr_sum / answerable_total, 4),
        "evidence_recall": round(evidence_recall_sum / answerable_total, 4),
        "unanswerable_rejection_rate": round(unanswerable_rejected / unanswerable_total, 4),
        "missing_evidence_cases": missing_evidence_cases,
    }
    return summary


def main() -> None:
    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

    v2 = NaiveOpsRAG()
    v2.build()
    res_v2 = run_benchmark("v0.2_naive_rag", v2, dataset, top_k=3)

    v3 = ParentChildOpsRAG()
    v3.build()
    res_v3 = run_benchmark("v0.3_parent_child", v3, dataset, top_k=3)

    # 保存对比结果到 JSON（写简历和 README 表格用）
    out_path = BASE_DIR / "eval" / "results_v0.3_compare.json"
    out_path.write_text(json.dumps([res_v2, res_v3], ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 78)
    print("【自动化对比成绩单：v0.2 硬切版  vs  v0.3 结构化父子分块版】")
    print("=" * 78)
    print(f"{'版本':<22} | {'Hit@1':>7} | {'Hit@3':>7} | {'MRR':>6} | {'关键证据完整率':>12} | {'无答案拦截':>8}")
    print("-" * 78)
    for r in (res_v2, res_v3):
        print(
            f"{r['version']:<22} | "
            f"{r['hit_at_1']*100:>6.1f}% | "
            f"{r['hit_at_3']*100:>6.1f}% | "
            f"{r['mrr']:>6.4f} | "
            f"{r['evidence_recall']*100:>11.1f}% | "
            f"{r['unanswerable_rejection_rate']*100:>7.1f}%"
        )
    print("=" * 78)

    if res_v2["missing_evidence_cases"]:
        print("\n【v0.2 硬切版：被切碎丢失的关键命令/表格证据明细】")
        for line in res_v2["missing_evidence_cases"]:
            print(line)

    if res_v3["missing_evidence_cases"]:
        print("\n【v0.3 父子分块版：缺失证据明细】")
        for line in res_v3["missing_evidence_cases"]:
            print(line)
    else:
        print("\n【v0.3 父子分块版】关键命令与表格证据 100% 完整保留，0 截断！")


if __name__ == "__main__":
    main()