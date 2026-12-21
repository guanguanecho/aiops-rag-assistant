"""
v0.5 核心积木：二阶段精排模块（OpsReranker）
===========================================
原理（Cross-Encoder 交叉编码器）：
- 将 (问题, 候选子块) 拼接后送入 BAAI/bge-reranker-base 做逐字深度交叉注意力打分；
- 模型原始输出为 logit（可正可负），经过 Sigmoid 函数映射到 0 ~ 1 区间（越接近 1 越相关）；
- 低于 min_score（默认 0.35）的候选直接淘汰，精准拦截“同类告警但不同中间件”的伪相似噪音
  （例如库里没有 RabbitMQ，却因“内存告警”被粗排误召回的 Redis/K8s 文档）。
"""

import torch
from langchain_core.documents import Document
from sentence_transformers import CrossEncoder


class OpsReranker:
    """基于 BAAI/bge-reranker-base 的二阶段精排器"""

    def __init__(
        self,
        model_name: str = "BAAI/bge-reranker-base",
        device: str = "cpu",
        min_score: float = 0.35,
    ):
        self.model_name = model_name
        self.device = device
        self.min_score = min_score
        print(f"[精排模块] 正在加载 Cross-Encoder 模型：{model_name} ...")
        # 显式指定 activation_fn=Sigmoid()，确保所有版本 sentence-transformers 统一输出单次归一化后的 0~1 概率分
        self.model = CrossEncoder(
            model_name,
            device=device,
            activation_fn=torch.nn.Sigmoid(),
        )
        print(f"[精排模块] 精排模型就绪（相关度拦截阈值 min_score={min_score}）。")

    def score_pairs(self, question: str, candidates: list[Document]) -> list[tuple[Document, float]]:
        """返回所有候选子块的 0~1 精排概率分（按分数从高到低排，不做阈值截断，供诊断展示）"""
        if not candidates:
            return []
        pairs = [(question, doc.page_content) for doc in candidates]
        probs = self.model.predict(pairs)
        scored = [(doc, float(p)) for doc, p in zip(candidates, probs)]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored

    def rerank(
        self,
        question: str,
        candidates: list[Document],
        top_k: int = 5,
    ) -> list[tuple[Document, float]]:
        """
        对粗排候选子块进行深度重排与低分过滤
        输入：用户问题、粗排召回的候选子块列表
        输出：[(精排保留的子块, 0~1 相关度分数), ...]（按分数从高到低排）
        """
        scored = self.score_pairs(question, candidates)
        passed = [(doc, prob) for doc, prob in scored if prob >= self.min_score]
        return passed[:top_k]