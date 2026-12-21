"""
v0.3 核心积木：运维数据准备模块（OpsDataPreparation）
=====================================================
解决 v0.2 硬切分的两大痛点：
1. 读取每篇运维文档顶部的 YAML Frontmatter 标签（service / doc_type / severity / error_codes），
   自动完成【元数据增强】，供后续按服务名、故障等级做精准过滤；
2. 采用“父子分块（小块检索，大块生成）”架构：
   - 按 Markdown 标题（# / ##）自然切分子块，保护排查命令代码块与错误码表格不被拦腰切断；
   - 子块头部注入元数据前缀，防止单独切出的“排查命令”段落丢掉所属服务和标题；
   - 检索命中子块后，按 parent_id 去重聚合，还原完整父文档交给大模型。
"""

import hashlib
from collections import defaultdict
from pathlib import Path
from langchain_core.documents import Document
from langchain_text_splitters import MarkdownHeaderTextSplitter


class OpsDataPreparation:
    """运维知识库数据准备器：YAML 解析 + 结构化父子分块 + 父文档回溯"""

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.parent_docs: list[Document] = []
        self.child_chunks: list[Document] = []
        self.parent_map: dict[str, Document] = {}

    @staticmethod
    def _parse_frontmatter(raw_text: str) -> tuple[dict[str, str], str]:
        """
        解析 Markdown 顶部的 --- YAML 标签头 ---
        返回：(元数据字典, 去掉标签头后的纯净正文)
        """
        lines = raw_text.splitlines()
        if len(lines) < 3 or lines[0].strip() != "---":
            return {}, raw_text.strip()

        meta: dict[str, str] = {}
        end_idx = None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                end_idx = i
                break
            if ":" in lines[i]:
                key, val = lines[i].split(":", 1)
                meta[key.strip()] = val.strip()

        if end_idx is None:
            return {}, raw_text.strip()

        body = "\n".join(lines[end_idx + 1 :]).strip()
        return meta, body

    def load_parent_documents(self) -> list[Document]:
        """第 1 步：加载所有运维文档作为【完整父文档】，并提取增强元数据"""
        self.parent_docs = []
        self.parent_map = {}
       

        for md_file in sorted(self.data_dir.rglob("*.md")):
            raw_text = md_file.read_text(encoding="utf-8")
            rel_source = md_file.relative_to(self.data_dir).as_posix()
            parent_id = hashlib.md5(rel_source.encode("utf-8")).hexdigest()[:12]
            """生成父id的，为每一个文件的相对路径生成12的id"""

            front_meta, body = self._parse_frontmatter(raw_text)
            metadata = {
                "parent_id": parent_id,
                "source": rel_source,
                "title": front_meta.get("title", md_file.stem),
                "service": front_meta.get("service", "unknown").lower(),
                "doc_type": front_meta.get("doc_type", md_file.parent.name),
                "severity": front_meta.get("severity", "P2").upper(),
                "updated_at": front_meta.get("updated_at", "unknown"),
                "error_codes": front_meta.get("error_codes", ""),
                "doc_type_level": "parent",
            }

            parent_doc = Document(page_content=body, metadata=metadata)
            self.parent_docs.append(parent_doc)
            self.parent_map[parent_id] = parent_doc

        print(f"[数据准备] 加载 {len(self.parent_docs)} 篇运维父文档，YAML 元数据增强完成。")
        return self.parent_docs

    def split_to_child_chunks(self) -> list[Document]:
        """第 2 步：按 Markdown # / ## 标题结构切分子块，保护代码块和表格完整性"""
        if not self.parent_docs:
            raise RuntimeError("请先调用 load_parent_documents()。")

        splitter = MarkdownHeaderTextSplitter(
            headers_to_split_on=[
                ("#", "h1_title"),
                ("##", "section"),
            ],
            strip_headers=False,
        )

        self.child_chunks = []
        for pdoc in self.parent_docs:
            pmeta = pdoc.metadata
            splits = splitter.split_text(pdoc.page_content)

            for idx, sp in enumerate(splits):
                section_name = sp.metadata.get("section", "概述")
                chunk_id = f"{pmeta['parent_id']}_c{idx}"

                # 上下文前缀注入：让每个孤立子块都带上所属文档、服务、级别和报错码线索
                prefix = (
                    f"[文档：{pmeta['title']} | 服务：{pmeta['service']} | "
                    f"类型：{pmeta['doc_type']} | 级别：{pmeta['severity']} | "
                    f"报错码：{pmeta['error_codes']} | 章节：{section_name}]\n"
                )
                child_meta = {
                    **pmeta,
                    "doc_type_level": "child",
                    "chunk_id": chunk_id,
                    "section_name": section_name,
                    "chunk_index": idx,
                }
                self.child_chunks.append(
                    Document(
                        page_content=prefix + sp.page_content.strip(),
                        metadata=child_meta,
                    )
                )

        print(
            f"[数据准备] 按 Markdown 标题切分为 {len(self.child_chunks)} 个结构完整子块"
            f"（平均每篇 {len(self.child_chunks) / len(self.parent_docs):.1f} 块）。"
        )
        return self.child_chunks

    def get_parent_documents(
        self, child_hits: list[tuple[Document, float]]
    ) -> list[tuple[Document, float, list[str]]]:
        """
        第 3 步：父文档去重与回溯
        输入：检索命中的 [(子块, 向量距离), ...]
        处理：按 parent_id 去重合并，记录每篇父文档的最佳距离和触发章节列表
        输出：[(完整父文档, 最佳向量距离, [触发章节名...]), ...]（按最佳距离从小到大排）
        """
        best_dist: dict[str, float] = {}
        hit_sections: dict[str, list[str]] = defaultdict(list)

        for chunk, dist in child_hits:
            pid = chunk.metadata["parent_id"]
            sec = chunk.metadata.get("section_name", "未知章节")
            if pid not in best_dist or dist < best_dist[pid]:
                best_dist[pid] = float(dist)
            if sec not in hit_sections[pid]:
                hit_sections[pid].append(sec)

        sorted_pids = sorted(best_dist.keys(), key=lambda pid: best_dist[pid])
        return [
            (self.parent_map[pid], best_dist[pid], hit_sections[pid])
            for pid in sorted_pids
            if pid in self.parent_map
        ]