# OpsPilot — 基于进阶 RAG 的线上故障排查与运维知识库助手

面向线上告警排查与运维知识沉淀场景，从零模块化构建的 **AIOps RAG 智能诊断系统**。支持结构化父子分块、双路混合检索、BGE-Reranker 二阶段精排、多轮指代消解、CRAG 置信度自检拒答、SQLite 动态文档管理与 Streamlit 白盒可视化工作台。

## 系统核心架构

```text
用户提问 + 对话历史
   │
   ▼
[1. 多轮指代消解] ──► 结合最近 4 轮滑动窗口历史，补全独立问题（防话题串味）
   │
   ▼
[2. 粗排召回 Top-10] ──► 持久化 FAISS 向量检索 + 运维定制 BM25（正则技术词+jieba）
   │                     + RRF（k=60）倒数排名融合 + 元数据硬过滤（service/severity/doc_type）
   ▼
[3. 精排打分 + CRAG 自检] ──► Cross-Encoder（BAAI/bge-reranker-base）深度打分
   │  ├── >= 0.65：高置信度直通
   │  ├── < 0.65 ：触发 CRAG 运维术语改写并重试 1 次
   │  └── 仍 < 0.35：安全拒答（杜绝编造高危运维命令，建议升级人工 OnCall）
   ▼
[4. 父文档去重回溯 + 带引用流式生成] ──► 还原完整命令与表格 + [1][2] 出处角标 + 右侧证据链展示
```

## 多版本消融评测对比（真实实测数据）

基于自建 15 题运维排障评测集（涵盖精准报错码、强干扰区分、表格速查、历史复盘及 3 道无答案陷阱题）：

| 版本 | 核心演进 | Hit@1 | Hit@3 | MRR | 关键证据完整率 (Evidence Recall) | 无答案拦截率 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **v0.2** | 固定 220 字硬切 + 纯向量（Baseline） | 100.0% | 100.0% | 1.0000 | **41.7%** | **0.0%** |
| **v0.3** | Markdown 结构感知父子分块 + YAML 元数据增强 | 100.0% | 100.0% | 1.0000 | **100.0%** | 0.0% |
| **v0.4** | FAISS 磁盘缓存（1ms 加载）+ 运维 BM25 + RRF + 过滤 | 100.0% | 100.0% | 1.0000 | 100.0% | **66.7%** |
| **v0.5** | 引入 `BAAI/bge-reranker-base` Cross-Encoder 精排 | 100.0% | 100.0% | 1.0000 | 100.0% | **100.0%** |

## 项目演进里程碑

- [x] **v0.1**：项目工程骨架初始化与 12 篇逼真运维知识库（Runbook / Postmortem / Error Table）
- [x] **v0.2**：Naive RAG Baseline 与自动化评测框架
- [x] **v0.3**：代码块/表格感知父子分块 + YAML 运维元数据增强 + Evidence Recall 评测
- [x] **v0.4**：FAISS 持久化索引 + 运维定制 BM25 混合检索 + RRF 融合 + 元数据过滤
- [x] **v0.5**：Cross-Encoder（BGE-Reranker）二阶段精排与四代消融对比
- [x] **v0.6**：多轮排障指代消解 + CRAG 自检纠错/拒答 + 精确出处引用流式生成
- [x] **v0.7**：SQLite 文档注册账本 + SHA256 防重 + PDF/MD/TXT 动态增删同步
- [x] **v1.0**：Streamlit 三栏白盒排障工作台与完整评测文档

## 快速启动

1. 安装依赖：
   ```cmd
   pip install -r requirements.txt
   ```
2. 复制 `.env.example` 为 `.env`，填入兼容 OpenAI 协议的大模型 API Key（如 DeepSeek / Kimi / 通义千问）。
3. 启动 Streamlit 三栏运维排障工作台：
   ```cmd
   set NO_PROXY=localhost,127.0.0.1
   python -m streamlit run app.py
   ```
4. 运行四代自动化对比评测：
   ```cmd
   python eval/evaluate.py
   ```