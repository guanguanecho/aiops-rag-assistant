r"""
v0.7 端到端闭环验收脚本（src/v6_dynamic_kb_demo.py）
===================================================
自动演示 4 个生产级动态知识库场景：
1. 首次同步 12 篇运维文档到 SQLite 账本（kb_registry.db）；
2. 提问 Kafka 积压 -> 知识库里没有 -> 精排 0 命中（拦截）；
3. 动态上传一份新《Kafka 排查手册》 -> 重复上传触发 SHA256 防重拦截 -> 再问 Kafka 瞬间高分命中！
4. 彻底删除这份临时手册 -> 再问 Kafka 立刻恢复 0 命中（证明 0 脏数据残留！）。

运行方式：
    D:\conda_envs\aiops-rag\python.exe src/v6_dynamic_kb_demo.py
"""

import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.kb_manager import OpsKnowledgeBaseManager

TEMP_KAFKA_DOC = """---
title: Kafka 消费者组 Rebalance 与消息积压排查手册
service: kafka
doc_type: runbook
severity: P0
updated_at: 2025-12-20
error_codes: Rebalance, ConsumerLag, CommitFailedException
---

# Kafka 消费者组 Rebalance 与消息积压排查手册

## 故障现象
监控告警显示消费者组 Lag（消息积压）突破百万条，应用日志频繁打印 `CommitFailedException` 并不断触发 Consumer Group Rebalance。

## 常见根因
1. 单批拉取消息过多（`max.poll.records` 过大）或单条业务处理耗时过长，超过了 `max.poll.interval.ms`（默认 5 分钟），导致 Broker 认为消费者假死踢出消费组。
2. 消费者进程发生 Full GC 停顿超过 `session.timeout.ms`。

## 排查命令与应急止损
- 查看积压详情：`kafka-consumer-groups.sh --bootstrap-server <broker>:9092 --describe --group <group_id>`
- 调小 `max.poll.records`（如从 500 降至 100）并适当增大 `max.poll.interval.ms`。
- 紧急扩充同分区数上限内的消费者实例，并行加速消费积压消息。
"""


def main() -> None:
    kb = OpsKnowledgeBaseManager()
    kb.sync_and_load()

    print(f"\n【1. 当前 SQLite 账本登记文档数】：{len(kb.list_documents())} 篇")

    kafka_q = "Kafka 消费者组频繁 Rebalance 导致消息积压上百万条，怎么排查处理？"

    # 测试 A：入库前查 Kafka
    hits_before = kb.retrieve(kafka_q)
    print(f"\n【2. 入库前查 Kafka】命中文档数：{len(hits_before)}（预期 0，安全拦截）")

    # 在系统临时目录造一份外部待上传文件，模拟用户上传操作
    with tempfile.TemporaryDirectory() as tmpdir:
        upload_file = Path(tmpdir) / "kafka_rebalance_lag.md"
        upload_file.write_text(TEMP_KAFKA_DOC.strip() + "\n", encoding="utf-8")

        # 测试 B：动态入库 + 重复上传防重测试
        print("\n【3. 动态上传新《Kafka 排查手册》】")
        st1 = kb.add_document(upload_file, target_subdir="uploads")
        print(f"  - 第 1 次上传结果：{st1}")
        st2 = kb.add_document(upload_file, target_subdir="uploads")
        print(f"  - 第 2 次重复上传结果：{st2}（预期 SKIPPED_DUPLICATE）")

    # 测试 C：入库后立刻查 Kafka
    hits_after = kb.retrieve(kafka_q)
    print(f"\n【4. 动态入库后立刻查 Kafka】命中文档数：{len(hits_after)}")
    for doc, score in hits_after:
        print(f"  -> 命中：《{doc.metadata['title']}》 | 来源：{doc.metadata['source']} | 精排分：{score:.4f}")

    # 测试 D：彻底删除该临时文档并验证 0 脏数据
    print("\n【5. 彻底删除临时 Kafka 手册，验证 0 脏数据残留】")
    kb.delete_document("uploads/kafka_rebalance_lag.md")
    hits_deleted = kb.retrieve(kafka_q)
    print(f"  -> 删除后再查 Kafka 命中数：{len(hits_deleted)}（预期恢复为 0！）")


if __name__ == "__main__":
    main()