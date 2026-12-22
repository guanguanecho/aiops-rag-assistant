r"""
v0.7 核心积木：动态知识库与 SQLite 账本管理器（OpsKnowledgeBaseManager）
======================================================================
核心能力（直接服务于 v1.0 Streamlit 网页端的“上传/查看/删除文档”功能）：
1. 多格式解析：同时支持 .md（YAML 标签 + 标题父子分块）、.pdf（按页解析保留页码）、.txt；
2. SQLite 注册账本（kb_registry.db）：记录每份文件的路径、元数据、切片数和 SHA256 内容指纹；
3. 自动防重与变更检测：
   - 内容指纹没变 -> 启动直接秒加载 FAISS 缓存，0 重算；
   - 重复上传同一文件 -> 自动识别 SHA256 相同直接跳过（SKIPPED_DUPLICATE）；
   - 新增/修改/删除文件 -> 同步更新 SQLite、FAISS 向量库与 BM25 索引，确保 0 脏数据残留！
"""

import hashlib
import os
import shutil
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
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
_local_reranker_dir = Path(os.environ["HF_HOME"]) / "bge-reranker-base"
if (_hub_dir / "models--BAAI--bge-small-zh-v1.5").exists():
    os.environ.setdefault("HF_HUB_OFFLINE", "1")

from langchain_core.documents import Document
from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter
from pypdf import PdfReader

from src.data_prep import OpsDataPreparation
from src.index_store import OpsIndexStore
from src.hybrid_retriever import OpsHybridRetriever
from src.reranker import OpsReranker

DATA_DIR = BASE_DIR / "data"
INDEX_DIR = BASE_DIR / "vector_index"
DB_PATH = BASE_DIR / "kb_registry.db"
EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"
RERANKER_MODEL = str(_local_reranker_dir) if _local_reranker_dir.exists() else "BAAI/bge-reranker-base"
SUPPORTED_EXTS = {".md", ".pdf", ".txt"}


class OpsKnowledgeBaseManager:
    """支持 PDF/MD/TXT 动态增删与 SQLite 哈希同步的运维知识库引擎"""

    def __init__(
        self,
        data_dir: Path = DATA_DIR,
        index_dir: Path = INDEX_DIR,
        db_path: Path = DB_PATH,
        min_rerank_score: float = 0.35,
    ):
        self.data_dir = Path(data_dir)
        self.index_dir = Path(index_dir)
        self.db_path = Path(db_path)
        self.min_rerank_score = min_rerank_score

        self.index_store = OpsIndexStore(model_name=EMBEDDING_MODEL, index_dir=self.index_dir)
        self.reranker: OpsReranker | None = None
        self.retriever: OpsHybridRetriever | None = None

        self.parent_map: dict[str, Document] = {}
        self.chunks: list[Document] = []

        self._init_db()

    # ---------------------------------------------------------
    # 1. SQLite 账本初始化与查询
    # ---------------------------------------------------------
    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    file_id     TEXT PRIMARY KEY,
                    rel_source  TEXT UNIQUE NOT NULL,
                    title       TEXT NOT NULL,
                    file_ext    TEXT NOT NULL,
                    service     TEXT NOT NULL,
                    doc_type    TEXT NOT NULL,
                    severity    TEXT NOT NULL,
                    sha256      TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    updated_at  TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def list_documents(self) -> list[dict]:
        """从 SQLite 账本读取全部已入库文档清单"""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT file_id, rel_source, title, file_ext, service, doc_type, severity, chunk_count, updated_at "
                "FROM documents ORDER BY rel_source"
            ).fetchall()
        return [dict(r) for r in rows]
    """
    用来校验这个文件名称有没有变，不管实际内容，因为比较短就直接用sha256校验即可
    """
    @staticmethod
    def _calc_sha256(file_path: Path) -> str:
        return hashlib.sha256(file_path.read_bytes()).hexdigest()
    """
    用来校验文件内容有没有更新，用的是md5
    """
    @staticmethod
    def _calc_file_id(rel_source: str) -> str:
        return hashlib.md5(rel_source.encode("utf-8")).hexdigest()[:12]

    # ---------------------------------------------------------
    # 2. 多格式文件解析与父子分块（.md / .pdf / .txt）
    # ---------------------------------------------------------
    def _parse_file_to_parent_and_chunks(
        self,
        file_path: Path,
        override_meta: dict[str, str] | None = None,
    ) -> tuple[Document, list[Document]]:
        """把单个 MD / PDF / TXT 文件解析为：(1 篇完整父文档, N 个结构化子块)"""
        rel_source = file_path.relative_to(self.data_dir).as_posix()
        parent_id = self._calc_file_id(rel_source)
        ext = file_path.suffix.lower()
        override_meta = override_meta or {}

        # A. Markdown 文件：沿用 YAML 标签解析 + 按 # / ## 标题切分子块
        if ext == ".md":
            raw_text = file_path.read_text(encoding="utf-8")
            front_meta, body = OpsDataPreparation._parse_frontmatter(raw_text)
            pmeta = {
                "parent_id": parent_id,
                "source": rel_source,
                "title": override_meta.get("title") or front_meta.get("title", file_path.stem),
                "service": (override_meta.get("service") or front_meta.get("service", "unknown")).lower(),
                "doc_type": override_meta.get("doc_type") or front_meta.get("doc_type", file_path.parent.name),
                "severity": (override_meta.get("severity") or front_meta.get("severity", "P2")).upper(),
                "error_codes": front_meta.get("error_codes", ""),
            }
            parent_doc = Document(page_content=body, metadata=pmeta)

            splitter = MarkdownHeaderTextSplitter(
                headers_to_split_on=[("#", "h1_title"), ("##", "section")],
                strip_headers=False,
            )
            child_chunks: list[Document] = []
            for idx, sp in enumerate(splitter.split_text(body)):
                sec = sp.metadata.get("section", "概述")
                prefix = (
                    f"[文档：{pmeta['title']} | 服务：{pmeta['service']} | "
                    f"类型：{pmeta['doc_type']} | 级别：{pmeta['severity']} | "
                    f"报错码：{pmeta['error_codes']} | 章节：{sec}]\n"
                )
                child_chunks.append(
                    Document(
                        page_content=prefix + sp.page_content.strip(),
                        metadata={**pmeta, "chunk_id": f"{parent_id}_c{idx}", "section_name": sec},
                    )
                )
            return parent_doc, child_chunks

        # B. PDF 文件：逐页提取文本并保留页码（作为章节名用于引用溯源）
        if ext == ".pdf":
            reader = PdfReader(str(file_path))
            page_texts: list[tuple[int, str]] = []
            for page_no, page in enumerate(reader.pages, start=1):
                txt = (page.extract_text() or "").strip()
                if txt:
                    page_texts.append((page_no, txt))

            full_body = "\n\n".join(f"【第 {p} 页】\n{t}" for p, t in page_texts) or "(空白PDF)"
            pmeta = {
                "parent_id": parent_id,
                "source": rel_source,
                "title": override_meta.get("title") or file_path.stem,
                "service": override_meta.get("service", "unknown").lower(),
                "doc_type": override_meta.get("doc_type", "pdf_doc"),
                "severity": override_meta.get("severity", "P2").upper(),
                "error_codes": override_meta.get("error_codes", ""),
            }
            parent_doc = Document(page_content=full_body, metadata=pmeta)

            text_splitter = RecursiveCharacterTextSplitter(chunk_size=500, chunk_overlap=60)
            child_chunks = []
            idx = 0
            for page_no, txt in page_texts:
                sec = f"第 {page_no} 页"
                for piece in text_splitter.split_text(txt):
                    prefix = (
                        f"[文档：{pmeta['title']} | 服务：{pmeta['service']} | "
                        f"级别：{pmeta['severity']} | 位置：{sec}]\n"
                    )
                    child_chunks.append(
                        Document(
                            page_content=prefix + piece.strip(),
                            metadata={**pmeta, "chunk_id": f"{parent_id}_c{idx}", "section_name": sec},
                        )
                    )
                    idx += 1
            return parent_doc, child_chunks

        # C. 纯文本 TXT 文件
        body = file_path.read_text(encoding="utf-8").strip()
        pmeta = {
            "parent_id": parent_id,
            "source": rel_source,
            "title": override_meta.get("title") or file_path.stem,
            "service": override_meta.get("service", "unknown").lower(),
            "doc_type": override_meta.get("doc_type", "txt_doc"),
            "severity": override_meta.get("severity", "P2").upper(),
            "error_codes": override_meta.get("error_codes", ""),
        }
        parent_doc = Document(page_content=body, metadata=pmeta)
        text_splitter = RecursiveCharacterTextSplitter(chunk_size=450, chunk_overlap=50)
        child_chunks = []
        for idx, piece in enumerate(text_splitter.split_text(body)):
            sec = f"段落 {idx + 1}"
            prefix = f"[文档：{pmeta['title']} | 服务：{pmeta['service']} | 级别：{pmeta['severity']} | {sec}]\n"
            child_chunks.append(
                Document(
                    page_content=prefix + piece.strip(),
                    metadata={**pmeta, "chunk_id": f"{parent_id}_c{idx}", "section_name": sec},
                )
            )
        return parent_doc, child_chunks

    # ---------------------------------------------------------
    # 3. 同步扫描目录 + 哈希变更检测 + 刷新双索引
    # ---------------------------------------------------------
    def sync_and_load(self, force_rebuild: bool = False) -> bool:
        """
        核心同步逻辑：
        1. 对比磁盘 data/ 与 SQLite 账本中每份文件的 SHA256 指纹；
        2. 只要有文件【新增 / 修改 / 被删除】，自动同步 SQLite 并刷新 FAISS 缓存；
        3. 若全部指纹一致且本地有缓存 -> 直接 0.001 秒加载缓存！
        返回：本次是否触发了索引重建（True/False）
        """
        disk_files = {
            f.relative_to(self.data_dir).as_posix(): f
            for f in sorted(self.data_dir.rglob("*"))
            if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS
        }

        with sqlite3.connect(self.db_path) as conn:
            db_hashes = dict(conn.execute("SELECT rel_source, sha256 FROM documents").fetchall())

        changed = force_rebuild or (set(disk_files.keys()) != set(db_hashes.keys()))

        self.parent_map = {}
        self.chunks = []
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with sqlite3.connect(self.db_path) as conn:
            # 删除磁盘上已不存在的旧记录（防脏数据！）
            for gone_source in set(db_hashes.keys()) - set(disk_files.keys()):
                conn.execute("DELETE FROM documents WHERE rel_source = ?", (gone_source,))
                print(f"[账本同步] 检测到文件已移除，已清理账本记录：{gone_source}")

            for rel_source, fpath in disk_files.items():
                file_hash = self._calc_sha256(fpath)
                if db_hashes.get(rel_source) != file_hash:
                    changed = True

                pdoc, cdocs = self._parse_file_to_parent_and_chunks(fpath)
                self.parent_map[pdoc.metadata["parent_id"]] = pdoc
                self.chunks.extend(cdocs)

                conn.execute(
                    """
                    INSERT OR REPLACE INTO documents
                    (file_id, rel_source, title, file_ext, service, doc_type, severity, sha256, chunk_count, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pdoc.metadata["parent_id"],
                        rel_source,
                        pdoc.metadata["title"],
                        fpath.suffix.lower(),
                        pdoc.metadata["service"],
                        pdoc.metadata["doc_type"],
                        pdoc.metadata["severity"],
                        file_hash,
                        len(cdocs),
                        now_str,
                    ),
                )
            conn.commit()

        # 若有变更则强制重建并落盘 FAISS；无变更则直接秒读缓存
        vectorstore = self.index_store.build_or_load(self.chunks, force_rebuild=changed)
        self.retriever = OpsHybridRetriever(
            vectorstore=vectorstore,
            chunks=self.chunks,
            max_vector_distance=1.05,
            min_bm25_score=2.0,
        )
        if self.reranker is None:
            self.reranker = OpsReranker(
                model_name=RERANKER_MODEL,
                device="cpu",
                min_score=self.min_rerank_score,
            )

        print(
            f"[知识库就绪] 共 {len(self.parent_map)} 篇文档 / {len(self.chunks)} 个子块"
            f"（{'已同步刷新索引' if changed else '指纹无变更，秒级复用缓存'}）。"
        )
        return changed

    # ---------------------------------------------------------
    # 4. 动态新增 & 彻底删除文档（带 SHA256 防重 + 索引自动同步）
    # ---------------------------------------------------------
    def add_document(self, src_file: str | Path, target_subdir: str = "uploads") -> str:
        """
        将外部 PDF/MD/TXT 动态导入知识库：
        - 若文件内容 SHA256 与库中已有文件完全一致 -> 返回 "SKIPPED_DUPLICATE"（防重复入库！）
        - 否则复制到 data/<target_subdir>/ 并立刻同步 SQLite + FAISS + BM25！
        """
        src_path = Path(src_file)
        if not src_path.exists():
            raise FileNotFoundError(f"找不到要上传的文件：{src_path}")
        if src_path.suffix.lower() not in SUPPORTED_EXTS:
            raise ValueError(f"暂不支持的文件格式：{src_path.suffix}（仅支持 .md / .pdf / .txt）")

        new_hash = self._calc_sha256(src_path)
        with sqlite3.connect(self.db_path) as conn:
            dup = conn.execute(
                "SELECT rel_source FROM documents WHERE sha256 = ?", (new_hash,)
            ).fetchone()
        if dup:
            print(f"[防重拦截] 文件内容与库中已有文档 {dup[0]} 完全一致（SHA256 相同），跳过重复入库！")
            return "SKIPPED_DUPLICATE"

        dest_dir = self.data_dir / target_subdir
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / src_path.name
        status = "UPDATED" if dest_path.exists() else "ADDED"
        shutil.copy2(src_path, dest_path)

        print(f"[动态入库] 已写入 {dest_path.relative_to(self.data_dir).as_posix()}，正在同步刷新索引...")
        self.sync_and_load(force_rebuild=True)
        return status

    def delete_document(self, rel_source: str) -> bool:
        """彻底删除指定文档（同步清除硬盘文件 + SQLite 记录 + FAISS/BM25 切片，0 脏数据）"""
        target_path = self.data_dir / rel_source
        if target_path.exists():
            target_path.unlink()

        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute("DELETE FROM documents WHERE rel_source = ?", (rel_source,))
            conn.commit()
            deleted = cur.rowcount > 0

        if deleted:
            print(f"[彻底删除] 已清除 {rel_source}，正在同步重建纯净索引...")
            self.sync_and_load(force_rebuild=True)
        return deleted

    # ---------------------------------------------------------
    # 5. 对外统一检索接口（与 v0.5 RerankOpsRAG 保持完全一致！）
    # ---------------------------------------------------------
    def retrieve(
        self,
        question: str,
        top_k: int = 3,
        explicit_filters: dict[str, str] | None = None,
    ) -> list[tuple[Document, float]]:
        """执行二阶段检索（支持网页端手动指定的 explicit_filters 覆盖自动过滤）"""
        if self.retriever is None or self.reranker is None:
            raise RuntimeError("请先调用 sync_and_load() 初始化知识库。")

        filters = explicit_filters if explicit_filters is not None else self.retriever.extract_filters_from_query(question)
        coarse_hits = self.retriever.search(question, top_k=10, filters=filters)
        if not coarse_hits:
            return []

        reranked = self.reranker.rerank(question, [h.chunk for h in coarse_hits], top_k=top_k * 2)
        if not reranked:
            return []

        best_score: dict[str, float] = {}
        for chunk, score in reranked:
            pid = chunk.metadata["parent_id"]
            if pid not in best_score or score > best_score[pid]:
                best_score[pid] = score

        sorted_pids = sorted(best_score.keys(), key=lambda pid: best_score[pid], reverse=True)
        return [
            (self.parent_map[pid], best_score[pid])
            for pid in sorted_pids[:top_k]
            if pid in self.parent_map
        ]