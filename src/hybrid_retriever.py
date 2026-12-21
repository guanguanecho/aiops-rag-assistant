"""
v0.4 积木 2：混合检索引擎（OpsHybridRetriever）
==============================================
核心能力：
1. 运维定制分词器：正则保护英文报错码/参数名（如 proxy_read_timeout、--previous、504）+ jieba 切中文；
2. 元数据硬过滤：按 service / doc_type / severity 缩小检索圈；
3. 双路召回 + 阈值初筛：FAISS 语义检索（distance <= 0.85）+ BM25 关键词检索（score >= 4.5）；
4. RRF 倒数排名融合（k=60）：综合两路排名，奖励双榜提名的文档。
"""

import logging
import re
from dataclasses import dataclass, field
import jieba
from langchain_core.documents import Document
from langchain_community.vectorstores import FAISS
from rank_bm25 import BM25Okapi

jieba.setLogLevel(logging.WARNING)

# 过滤高频泛化词，防止 BM25 仅靠“排查/处理/告警”把无关文档误召回
OPS_STOPWORDS = {
    "的", "了", "吗", "呢", "是", "在", "和", "与", "或", "怎么", "如何", "什么",
    "哪些", "为什么", "应该", "可以", "请问", "出现", "导致", "引发", "触发",
    "排查", "处理", "解决", "方案", "应急", "怎么查", "故障", "问题", "报错",
    "意思", "区别", "代表", "分别", "查看", "检查", "不能", "直接",
}


@dataclass
class HybridHit:
    """单条混合检索命中结果（携带两路排名与分数，方便排障与日志展示）"""
    chunk: Document
    rrf_score: float
    vector_rank: int | None = None
    vector_distance: float | None = None
    bm25_rank: int | None = None
    bm25_score: float | None = None
    sources: list[str] = field(default_factory=list)


class OpsHybridRetriever:
    """AIOps 双路混合检索器（FAISS + BM25 + RRF + 元数据过滤 + 阈值初筛）"""

    SERVICE_KEYWORDS = {
        "nginx": ["nginx", "网关", "502", "504", "499", "upstream", "proxy_read_timeout"],
        "mysql": ["mysql", "innodb", "hikaripool", "死锁", "1040", "1213", "sql"],
        "redis": ["redis", "jedis", "缓存雪崩", "大 key", "大key", "unlink", "slowlog"],
        "kubernetes": ["kubernetes", "k8s", "pod", "kubectl", "oomkilled", "crashloopbackoff", "退出码", "exit code"],
        "java": ["java", "jvm", "metaspace", "direct buffer", "native thread", "jstack", "jmap"],
    }

    def __init__(
        self,
        vectorstore: FAISS,
        chunks: list[Document],
        max_vector_distance: float = 0.85,
        min_bm25_score: float = 4.5,
        rrf_k: int = 60,
    ):
        self.vectorstore = vectorstore
        self.chunks = chunks
        self.max_vector_distance = max_vector_distance
        self.min_bm25_score = min_bm25_score
        self.rrf_k = rrf_k

        # 构建运维定制 BM25 索引
        tokenized_corpus = [self._tokenize(c.page_content) for c in chunks]
        self.bm25 = BM25Okapi(tokenized_corpus)

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        """
        运维定制分词器：
        1. 先提取完整英文/数字/命令标识（如 proxy_read_timeout, --previous, 504, oomkilled）；
        2. 再对中文片段用 jieba 分词并去掉停用词。
        就是要把这个完整的命令给提取出来，并且把中文进行分词，然后把所有文档中都有的词语还要去掉
        """
        tokens: list[str] = []
        # 提取英文标识、报错码、带连字符/下划线的参数名
        tech_terms = re.findall(r"--?[a-zA-Z0-9_]+|[a-zA-Z0-9_]+(?:-[a-zA-Z0-9_]+)*", text.lower())
        tokens.extend(t for t in tech_terms if len(t) >= 2 or t.isdigit())

        # 提取中文部分并用 jieba 切词
        zh_text = "".join(re.findall(r"[\u4e00-\u9fa5]+", text))
        for w in jieba.lcut(zh_text):
            w = w.strip()
            if len(w) >= 2 and w not in OPS_STOPWORDS:
                tokens.append(w)
        return tokens

    @classmethod
    def extract_filters_from_query(cls, query: str) -> dict[str, str]:
        """
        从用户提问中自动识别结构化元数据过滤条件：
        - 只有明确命中【唯一】服务时才加 service 过滤（若一句同时提 2 个服务则不锁死，防误杀跨服务故障！）
        - 支持识别故障等级（P0/P1/P2）和文档类型（复盘/手册/速查表）
        """
        q_lower = query.lower()
        filters: dict[str, str] = {}

        matched_services = [
            svc
            for svc, kws in cls.SERVICE_KEYWORDS.items()
            if any(kw in q_lower for kw in kws)
        ]
        if len(matched_services) == 1:
            filters["service"] = matched_services[0]

        for sev in ("p0", "p1", "p2"):
            if re.search(rf"\b{sev}\b", q_lower):
                filters["severity"] = sev.upper()
                break

        if "复盘" in query or "事故" in query or "postmortem" in q_lower:
            filters["doc_type"] = "postmortem"
        elif "对照表" in query or "速查表" in query:
            filters["doc_type"] = "error_table"
        elif "排查手册" in query or "runbook" in q_lower:
            filters["doc_type"] = "runbook"

        return filters

    @staticmethod
    def _match_filters(metadata: dict, filters: dict[str, str] | None) -> bool:
        if not filters:
            return True
        return all(metadata.get(k) == v for k, v in filters.items())

    def vector_search(
        self, query: str, top_k: int = 8, filters: dict[str, str] | None = None
    ) -> list[tuple[Document, float]]:
        fetch_k = min(len(self.chunks), max(top_k * 5, 30))
        raw = self.vectorstore.similarity_search_with_score(query, k=fetch_k)
        results: list[tuple[Document, float]] = []
        for doc, dist in raw:
            if not self._match_filters(doc.metadata, filters):
                continue
            if dist > self.max_vector_distance:
                continue
            results.append((doc, float(dist)))
            if len(results) >= top_k:
                break
        return results

    def bm25_search(
        self, query: str, top_k: int = 8, filters: dict[str, str] | None = None
    ) -> list[tuple[Document, float]]:
        q_tokens = self._tokenize(query)
        if not q_tokens:
            return []

        scores = self.bm25.get_scores(q_tokens)
        results: list[tuple[Document, float]] = []
        for chunk, score in zip(self.chunks, scores):
            if score < self.min_bm25_score:
                continue
            if not self._match_filters(chunk.metadata, filters):
                continue
            results.append((chunk, float(score)))

        results.sort(key=lambda x: x[1], reverse=True)
        return results[:top_k]

    def search(
        self,
        query: str,
        top_k: int = 6,
        filters: dict[str, str] | None = None,
    ) -> list[HybridHit]:
        """执行双路召回 + RRF 倒数排名融合"""
        cand_k = max(top_k * 2, 10)
        vec_hits = self.vector_search(query, top_k=cand_k, filters=filters)
        bm25_hits = self.bm25_search(query, top_k=cand_k, filters=filters)

        merged: dict[str, HybridHit] = {}

        # 第 1 路：累加 FAISS 向量排名的 RRF 分数
        for rank, (doc, dist) in enumerate(vec_hits, start=1):
            cid = doc.metadata["chunk_id"]
            if cid not in merged:
                merged[cid] = HybridHit(chunk=doc, rrf_score=0.0)
            merged[cid].rrf_score += 1.0 / (self.rrf_k + rank)
            merged[cid].vector_rank = rank
            merged[cid].vector_distance = dist
            merged[cid].sources.append("向量")

        # 第 2 路：累加 BM25 关键词排名的 RRF 分数
        for rank, (doc, score) in enumerate(bm25_hits, start=1):
            cid = doc.metadata["chunk_id"]
            if cid not in merged:
                merged[cid] = HybridHit(chunk=doc, rrf_score=0.0)
            merged[cid].rrf_score += 1.0 / (self.rrf_k + rank)
            merged[cid].bm25_rank = rank
            merged[cid].bm25_score = score
            merged[cid].sources.append("BM25")

        ranked = sorted(merged.values(), key=lambda h: h.rrf_score, reverse=True)
        return ranked[:top_k]