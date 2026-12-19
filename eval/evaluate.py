"""
自动化检索评测脚本（eval/evaluate.py）
=====================================
用统一的 15 道运维测试题评估当前 RAG 版本，自动计算：
1. Hit@1 / Hit@3：正确文档是否进入 Top-1 / Top-3；
2. MRR（Mean Reciprocal Rank）：正确文档排名的倒数均值（越接近 1.0 越好）；
3. 无答案拦截率（Unanswerable Rejection Rate）：面对库里没有的故障，能否返回空结果直接拦截；
4. 自动输出所有未排第 1 的 Bad Cases，指导下一轮优化！
"""

import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.v1_naive_rag import NaiveOpsRAG

DATASET_PATH = BASE_DIR / "eval" / "eval_dataset.json"
RESULT_PATH = BASE_DIR / "eval" / "results_v0.2_naive.json"


def evaluate_naive_rag(top_k: int = 3) -> None:
    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

    rag = NaiveOpsRAG()
    rag.build()

    answerable_total = 0
    hit_at_1 = 0
    hit_at_3 = 0
    mrr_sum = 0.0

    unanswerable_total = 0
    unanswerable_rejected = 0

    details = []
    bad_cases = []

    print("\n" + "=" * 72)
    print("开始执行 v0.2 Naive RAG Baseline 自动化评测（共 15 题，纯检索评测不花 API 钱）...")
    print("=" * 72)

    for item in dataset:
        qid = item["id"]
        q = item["question"]
        expected = set(item["expected_sources"])
        is_unanswerable = item["is_unanswerable"]

        hits = rag.retrieve(q, top_k=top_k)

        # 按出现顺序提取不重复的命中文档路径
        retrieved_sources: list[str] = []
        top_distance = hits[0][1] if hits else None
        for doc, _ in hits:
            src = doc.metadata["source"]
            if src not in retrieved_sources:
                retrieved_sources.append(src)

        if is_unanswerable:
            unanswerable_total += 1
            rejected = len(hits) == 0
            if rejected:
                unanswerable_rejected += 1
            else:
                bad_cases.append(
                    f"[{qid} · 无答案未拦截] {q}\n"
                    f"    -> 系统硬凑了: {retrieved_sources} (最近距离={top_distance:.3f})"
                )
            details.append(
                {
                    "id": qid,
                    "type": "unanswerable",
                    "rejected": rejected,
                    "retrieved_sources": retrieved_sources,
                    "top_distance": round(float(top_distance), 4) if top_distance is not None else None,
                }
            )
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
                bad_cases.append(
                    f"[{qid} · {item['category']}] {q}\n"
                    f"    -> 期望: {list(expected)} | 实际召回: {retrieved_sources} | 排名={rank_found}"
                )

            details.append(
                {
                    "id": qid,
                    "type": item["category"],
                    "rank": rank_found,
                    "expected_sources": list(expected),
                    "retrieved_sources": retrieved_sources,
                    "top_distance": round(float(top_distance), 4) if top_distance is not None else None,
                }
            )

    summary = {
        "version": "v0.2_naive_rag",
        "answerable_count": answerable_total,
        "hit_at_1": round(hit_at_1 / answerable_total, 4),
        "hit_at_3": round(hit_at_3 / answerable_total, 4),
        "mrr": round(mrr_sum / answerable_total, 4),
        "unanswerable_count": unanswerable_total,
        "unanswerable_rejection_rate": round(unanswerable_rejected / unanswerable_total, 4),
        "details": details,
    }

    RESULT_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n【v0.2 Baseline 成绩单】")
    print(f"  - Hit@1（第 1 名直接命中率） : {summary['hit_at_1'] * 100:.1f}% ({hit_at_1}/{answerable_total})")
    print(f"  - Hit@3（前 3 名命中率）     : {summary['hit_at_3'] * 100:.1f}% ({hit_at_3}/{answerable_total})")
    print(f"  - MRR（平均倒数排名）        : {summary['mrr']:.4f}")
    print(
        f"  - 无答案拒答拦截率           : {summary['unanswerable_rejection_rate'] * 100:.1f}% "
        f"({unanswerable_rejected}/{unanswerable_total})"
    )
    print(f"\n详细成绩已保存至：{RESULT_PATH.relative_to(BASE_DIR)}")

    if bad_cases:
        print(f"\n【发现 {len(bad_cases)} 个待优化 Bad Cases（后续 v0.3 ~ v0.6 的靶子！）】")
        for bc in bad_cases:
            print("  *", bc)


if __name__ == "__main__":
    evaluate_naive_rag(top_k=3)