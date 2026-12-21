"""
v0.4 积木 1：FAISS 向量索引持久化模块（OpsIndexStore）
=====================================================
解决 v0.2/v0.3 每次重启都重新算向量的痛点：
- 首次运行：向量化所有子块 -> 构建 FAISS -> 保存到 vector_index/ 目录；
- 后续启动：检测到 index.faiss 和 index.pkl -> 直接秒级加载进内存。
"""

import time
from pathlib import Path
from langchain_core.documents import Document
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_community.vectorstores import FAISS


class OpsIndexStore:
    """FAISS 向量索引构建与本地磁盘缓存管理器"""

    def __init__(
        self,
        model_name: str = "BAAI/bge-small-zh-v1.5",
        index_dir: str | Path = "./vector_index",
        device: str = "cpu",
    ):
        self.model_name = model_name
        self.index_dir = Path(index_dir)
        self.device = device
        self.embeddings: HuggingFaceEmbeddings | None = None
        self.vectorstore: FAISS | None = None

    def get_embeddings(self) -> HuggingFaceEmbeddings:
        if self.embeddings is None:
            self.embeddings = HuggingFaceEmbeddings(
                model_name=self.model_name,
                model_kwargs={"device": self.device},
                encode_kwargs={"normalize_embeddings": True},
            )
        return self.embeddings

    def has_cache(self) -> bool:
        return (self.index_dir / "index.faiss").exists() and (self.index_dir / "index.pkl").exists()

    def build_or_load(self, chunks: list[Document], force_rebuild: bool = False) -> FAISS:
        """有硬盘缓存直接秒加载；否则新建并持久化到硬盘"""
        embeddings = self.get_embeddings()

        if not force_rebuild and self.has_cache():
            t0 = time.perf_counter()
            self.vectorstore = FAISS.load_local(
                str(self.index_dir),
                embeddings,
                allow_dangerous_deserialization=True,
            )
            print(f"[索引缓存] 命中本地磁盘索引！加载耗时 {time.perf_counter() - t0:.3f} 秒。")
            return self.vectorstore

        t0 = time.perf_counter()
        self.vectorstore = FAISS.from_documents(chunks, embeddings)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self.vectorstore.save_local(str(self.index_dir))
        print(
            f"[索引缓存] 已新建 {len(chunks)} 个子块的向量索引并持久化至 {self.index_dir.name}/，"
            f"耗时 {time.perf_counter() - t0:.2f} 秒。"
        )
        return self.vectorstore