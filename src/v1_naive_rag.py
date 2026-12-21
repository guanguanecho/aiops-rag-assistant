"""
v0.2 Baseline：最简朴素版 AIOps RAG（故意不加高级优化，用于建立量化基准线）
==========================================================================
特点（也是后续 v0.3 ~ v0.6 要逐一攻克的痛点）：
1. 固定 220 字硬切分 -> 容易把排查命令和错误码表格切碎；
2. 纯 FAISS 向量检索 -> 遇到精准错误码（如 502/504、Exit Code 1/137）容易混淆；
3. 无相关性阈值拦截 -> 问库里没有的故障（如 Kafka/ES）也会强行硬凑 3 个无关片段。
"""

import os
import sys
from pathlib import Path
from dotenv import load_dotenv

# 必须在导入 huggingface 库之前加载环境变量，确保复用 D 盘本地模型缓存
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
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_community.vectorstores import FAISS
from openai import OpenAI

DATA_DIR = BASE_DIR / "data"
EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"


class NaiveOpsRAG:
    """最简版运维问答 RAG（v0.2 基准对照版）"""

    def __init__(self, data_dir: Path = DATA_DIR, chunk_size: int = 220, chunk_overlap: int = 20):
        self.data_dir = data_dir
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.chunks: list[Document] = []
        self.vectorstore: FAISS | None = None

    def build(self) -> None:
        """第 1 步加载硬切 + 第 2 步建内存临时向量索引"""
        raw_docs: list[Document] = []
        for md_file in sorted(self.data_dir.rglob("*.md")):
            rel_source = md_file.relative_to(self.data_dir).as_posix()
            raw_docs.append(
                Document(
                    page_content=md_file.read_text(encoding="utf-8"),
                    metadata={"source": rel_source},
                )
            )

        # 朴素硬切分：只管字数，不管代码块和表格结构
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
        )
        self.chunks = splitter.split_documents(raw_docs)

        embeddings = HuggingFaceEmbeddings(
            model_name=EMBEDDING_MODEL,
            model_kwargs={"device": "cpu"},
            encode_kwargs={"normalize_embeddings": True},
        )
        self.vectorstore = FAISS.from_documents(self.chunks, embeddings)
        print(
            f"[NaiveRAG 初始化完成] 加载 {len(raw_docs)} 篇运维文档，"
            f"按 {self.chunk_size} 字硬切为 {len(self.chunks)} 个文本块。"
        )

    def retrieve(self, question: str, top_k: int = 3) -> list[tuple[Document, float]]:
        """纯向量检索：返回 [(文本块, 向量距离), ...]（不做任何过滤或阈值拦截）"""
        if self.vectorstore is None:
            raise RuntimeError("请先调用 build() 构建索引。")
        return self.vectorstore.similarity_search_with_score(question, k=top_k)

    def answer(self, question: str, top_k: int = 3) -> tuple[str, list[tuple[Document, float]]]:
        """完整问答：检索 + 拼 Prompt 调大模型"""
        hits = self.retrieve(question, top_k=top_k)

        api_key = os.getenv("LLM_API_KEY", "").strip()
        base_url = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").strip()
        model_name = os.getenv("LLM_MODEL", "deepseek-chat").strip()

        if not api_key or api_key == "请填入你的API_KEY":
            return "【提示】.env 未配置有效 LLM_API_KEY，跳过生成阶段。", hits

        context = "\n\n---\n\n".join(
            f"[来源: {doc.metadata['source']}]\n{doc.page_content}"
            for doc, _ in hits
        )
        client = OpenAI(api_key=api_key, base_url=base_url)
        resp = client.chat.completions.create(
            model=model_name,
            messages=[
                {
                    "role": "system",
                    "content": "你是线上运维排障助手，请根据参考片段回答用户问题；如无相关内容请说明未找到。",
                },
                {"role": "user", "content": f"【参考片段】\n{context}\n\n【问题】\n{question}"},
            ],
            temperature=0.2,
        )
        return resp.choices[0].message.content or "", hits


def main() -> None:
    rag = NaiveOpsRAG()
    rag.build()

    print("\n进入 v0.2 最简版交互测试（输入 exit 退出）：")
    print("推荐试问：1) Nginx 报 504 和 502 有什么区别？怎么查 504？")
    print("          2) Pod 退出码 137 是什么意思？怎么排查？")
    print("          3) Kafka 消费者积压怎么处理？（测无答案）\n")

    while True:
        q = input("运维提问 > ").strip()
        if not q:
            continue
        if q.lower() in {"exit", "quit", "q"}:
            break

        ans, hits = rag.answer(q, top_k=3)
        print("\n【诊断日志 · 召回的 Top-3 硬切片】")
        for i, (doc, score) in enumerate(hits, 1):
            preview = doc.page_content.strip().replace("\n", " ")[:90]
            print(f"  {i}. [{doc.metadata['source']}] 距离={score:.4f} | 内容预览: {preview}...")
        print("\n【大模型回答】")
        print(ans)
        print("\n" + "-" * 65 + "\n")


if __name__ == "__main__":
    main()