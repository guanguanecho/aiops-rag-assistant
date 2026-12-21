"""
v0.3：结构化父子分块 + 运维元数据增强版 RAG
===========================================
对比 v0.2 的核心升级：
- 检索阶段：用按 Markdown 标题切分且带元数据前缀的【子块】做精准匹配（先捞 Top-5 子块）；
- 返回阶段：自动按 parent_id 去重，回溯【完整父文档】返回（命令和表格 100% 不再被腰斩！）。
"""

import os
import sys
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
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_community.vectorstores import FAISS
from src.data_prep import OpsDataPreparation

DATA_DIR = BASE_DIR / "data"
EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"


class ParentChildOpsRAG:
    """v0.3 父子分块运维 RAG"""

    def __init__(self, data_dir: Path = DATA_DIR):
        self.data_prep = OpsDataPreparation(data_dir)
        self.vectorstore: FAISS | None = None

    def build(self) -> None:
        self.data_prep.load_parent_documents()
        chunks = self.data_prep.split_to_child_chunks()

        embeddings = HuggingFaceEmbeddings(
            model_name=EMBEDDING_MODEL,
            model_kwargs={"device": "cpu"},
            encode_kwargs={"normalize_embeddings": True},
        )
        self.vectorstore = FAISS.from_documents(chunks, embeddings)
        print("[v0.3 ParentChildOpsRAG 初始化完成]\n")

    def retrieve(self, question: str, top_k: int = 3) -> list[tuple[Document, float]]:
        """先用子块捞 Top-(top_k*2)，再去重回溯为最多 top_k 篇完整父文档"""
        if self.vectorstore is None:
            raise RuntimeError("请先调用 build()。")

        child_hits = self.vectorstore.similarity_search_with_score(question, k=top_k * 2)
        parent_results = self.data_prep.get_parent_documents(child_hits)
        return [(pdoc, best_dist) for pdoc, best_dist, _ in parent_results[:top_k]]