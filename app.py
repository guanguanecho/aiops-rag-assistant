r"""
v1.0 终版：OpsPilot 线上故障排查与运维知识库工作台（Streamlit 三栏交互界面）
==========================================================================
完整串联前面搭建的全部 7 块积木：
- 左侧边栏：SQLite 账本统计 + PDF/MD/TXT 动态上传（SHA256 防重）+ 文档删除 + 手动过滤
- 中间主栏：一键快捷演示题 + 气泡式多轮排障对话 + 流式打字机输出 + [1][2] 引用角标
- 右侧面板：RAG 白盒证据链（多轮指代消解 + CRAG 置信度状态 + BGE-Reranker 精排分 + 完整原文展开）

启动方式（CMD）：
    cd /d D:\AIProject\aiops-rag-assistant
    set NO_PROXY=localhost,127.0.0.1
    D:\conda_envs\aiops-rag\python.exe -m streamlit run app.py
"""

import os
import sys
import tempfile
from pathlib import Path
from dotenv import load_dotenv
import streamlit as st

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
load_dotenv(BASE_DIR / ".env")

from src.kb_manager import OpsKnowledgeBaseManager
from src.crag_generator import OpsCRAGGenerator

# ---------------------------------------------------------
# 1. 页面基础配置
# ---------------------------------------------------------
st.set_page_config(
    page_title="OpsPilot · AIOps 智能排障工作台",
    page_icon="🛠️",
    layout="wide",
    initial_sidebar_state="expanded",
)

HIGH_CONFIDENCE_THRESHOLD = 0.65
MIN_RERANK_SCORE = 0.35
MAX_HISTORY_TURNS = 4


# ---------------------------------------------------------
# 2. 全局单例缓存：模型与知识库只在启动时加载 1 次，对话零重载
# ---------------------------------------------------------
@st.cache_resource(show_spinner="正在初始化本地嵌入模型、BGE-Reranker 精排模型与 SQLite 知识库...")
def load_engine() -> tuple[OpsKnowledgeBaseManager, OpsCRAGGenerator]:
    kb = OpsKnowledgeBaseManager(min_rerank_score=MIN_RERANK_SCORE)
    kb.sync_and_load()
    gen = OpsCRAGGenerator(
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        base_url=os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").strip(),
        model_name=os.getenv("LLM_MODEL", "deepseek-chat").strip(),
    )
    return kb, gen


kb, generator = load_engine()

# 初始化会话状态（聊天记录、滑动窗口记忆、最近一轮白盒诊断报告、快捷问题队列）
if "messages" not in st.session_state:
    st.session_state.messages = []
if "history" not in st.session_state:
    st.session_state.history = []
if "last_diag" not in st.session_state:
    st.session_state.last_diag = None
if "pending_question" not in st.session_state:
    st.session_state.pending_question = None


# ---------------------------------------------------------
# 3. 左侧边栏：知识库管理（v0.7）+ 手动元数据过滤 + 会话控制
# ---------------------------------------------------------
with st.sidebar:
    st.title("🛠️ OpsPilot 控制台")
    st.caption("AIOps 进阶 RAG 线上故障排查助手 v1.0")

    docs_list = kb.list_documents()
    c1, c2 = st.columns(2)
    c1.metric("已入库文档", f"{len(docs_list)} 篇")
    c2.metric("结构化子块", f"{len(kb.chunks)} 块")

    st.divider()

    # 3.1 元数据过滤控制
    st.subheader("🎯 检索过滤模式")
    svc_choice = st.selectbox(
        "限定服务（service）",
        ["自动识别", "全部（不限）", "nginx", "mysql", "redis", "kubernetes", "java"],
        index=0,
    )
    sev_choice = st.selectbox(
        "限定故障级别（severity）",
        ["自动识别", "全部（不限）", "P0", "P1", "P2"],
        index=0,
    )

    st.divider()

    # 3.2 动态上传新文档（PDF / MD / TXT，含 SHA256 防重）
    st.subheader("📤 上传运维手册 / 复盘")
    uploaded = st.file_uploader(
        "支持 .md / .pdf / .txt（自动 SHA256 防重）",
        type=["md", "pdf", "txt"],
    )
    if uploaded is not None and st.button("确认入库并刷新索引", use_container_width=True, type="primary"):
        with st.spinner(f"正在解析并索引 {uploaded.name} ..."):
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_file = Path(tmpdir) / uploaded.name
                tmp_file.write_bytes(uploaded.getvalue())
                status = kb.add_document(tmp_file, target_subdir="uploads")
        if status == "SKIPPED_DUPLICATE":
            st.warning(f"已拦截重复文件：{uploaded.name}（SHA256 指纹与库中已有文档完全一致）")
        elif status == "UPDATED":
            st.info(f"已覆盖更新文档并同步索引：{uploaded.name}")
            st.rerun()
        else:
            st.success(f"入库成功：{uploaded.name}，现在可以直接提问！")
            st.rerun()

    # 3.3 已入库文档列表 + 一键删除（0 脏数据）
    with st.expander(f"📚 管理已入库文档（{len(docs_list)} 篇）", expanded=False):
        for item in docs_list:
            col_info, col_del = st.columns([4, 1])
            col_info.markdown(
                f"**{item['title']}**  \n"
                f"`{item['service']}` · `{item['severity']}` · {item['chunk_count']} 块"
            )
            if col_del.button("删", key=f"del_{item['file_id']}", help=f"彻底删除 {item['rel_source']}"):
                with st.spinner("正在同步清理账本与索引..."):
                    kb.delete_document(item["rel_source"])
                st.rerun()

    st.divider()
    if st.button("🧹 清空多轮对话记忆", use_container_width=True):
        st.session_state.messages = []
        st.session_state.history = []
        st.session_state.last_diag = None
        st.rerun()


def resolve_filters(query: str) -> tuple[dict[str, str], str]:
    """根据左侧边栏下拉选择，决定走手动过滤还是自动提取元数据过滤"""
    auto_filters = kb.retriever.extract_filters_from_query(query) if kb.retriever else {}
    final_filters: dict[str, str] = {}

    if svc_choice == "自动识别":
        if "service" in auto_filters:
            final_filters["service"] = auto_filters["service"]
    elif svc_choice != "全部（不限）":
        final_filters["service"] = svc_choice

    if sev_choice == "自动识别":
        if "severity" in auto_filters:
            final_filters["severity"] = auto_filters["severity"]
    elif sev_choice != "全部（不限）":
        final_filters["severity"] = sev_choice

    if "doc_type" in auto_filters:
        final_filters["doc_type"] = auto_filters["doc_type"]

    mode_label = "自动识别" if (svc_choice == "自动识别" and sev_choice == "自动识别") else "手动 + 自动混合"
    return final_filters, mode_label


# ---------------------------------------------------------
# 4. 主界面双栏：中左（多轮流式对话） + 右侧（RAG 白盒证据链）
# ---------------------------------------------------------
st.markdown("### 🚨 OpsPilot — 线上故障排查与运维知识库智能助手")
st.caption("父子分块 + 持久化 FAISS + 运维 BM25 + RRF + BGE-Reranker 精排 + 多轮指代消解 + CRAG 自检拒答")

col_chat, col_diag = st.columns([3, 2], gap="large")

with col_chat:
    # 一键快捷演示按钮（面试现场投屏演示直接点！）
    st.markdown("**⚡ 一键演示快捷提问：**")
    q_cols = st.columns(4)
    quick_prompts = [
        ("Nginx 504 排查", "Nginx 报 504 Gateway Timeout 怎么排查？"),
        ("追问：与 502 区别", "那它和 502 有啥区别？能直接调大超时时间吗？"),
        ("口语 CRAG 纠错", "零点一过商品页全卡死了、数据库也连不上，以前出过类似事故吗？"),
        ("RabbitMQ 拒答测试", "RabbitMQ 死信队列堆积触发内存告警怎么处理？"),
    ]
    for idx, (btn_label, btn_q) in enumerate(quick_prompts):
        if q_cols[idx].button(btn_label, use_container_width=True):
            st.session_state.pending_question = btn_q

    st.divider()

    # 渲染历史对话气泡
    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    # 接收底部输入或快捷按钮提问
    user_input = st.chat_input("输入线上报错日志、错误码或排查问题（支持连续追问）...")
    active_question = user_input or st.session_state.pending_question
    st.session_state.pending_question = None

    if active_question:
        st.session_state.messages.append({"role": "user", "content": active_question})
        with st.chat_message("user"):
            st.markdown(active_question)

        with st.chat_message("assistant"):
            # 步骤 1：多轮对话指代消解
            with st.status("正在执行多轮理解、混合检索与 BGE-Reranker 精排...", expanded=False) as status_box:
                standalone_q = generator.condense_with_history(
                    active_question, st.session_state.history, max_turns=MAX_HISTORY_TURNS
                )
                filters_r1, filter_mode = resolve_filters(standalone_q)

                # 步骤 2：CRAG 自检闭环（首次精排 -> 低置信时改写重试 1 次）
                docs_r1 = kb.retrieve(standalone_q, top_k=3, explicit_filters=filters_r1)
                score_r1 = docs_r1[0][1] if docs_r1 else 0.0

                rewritten_q = None
                final_docs = docs_r1
                if score_r1 >= HIGH_CONFIDENCE_THRESHOLD:
                    crag_status = "HIGH_CONFIDENCE"
                else:
                    rewritten_q = generator.rewrite_for_crag(standalone_q)
                    filters_r2, _ = resolve_filters(rewritten_q)
                    docs_r2 = kb.retrieve(rewritten_q, top_k=3, explicit_filters=filters_r2)
                    score_r2 = docs_r2[0][1] if docs_r2 else 0.0
                    if score_r2 > score_r1:
                        final_docs = docs_r2
                        filters_r1 = filters_r2

                    best_final = final_docs[0][1] if final_docs else 0.0
                    if best_final >= MIN_RERANK_SCORE:
                        crag_status = "CRAG_RECOVERED"
                    else:
                        crag_status = "SAFE_REFUSAL"
                        final_docs = []

                status_box.update(label=f"检索与自检完成（状态：{crag_status}）", state="complete")

            # 步骤 3：安全拒答 或 带精确引用流式输出
            if crag_status == "SAFE_REFUSAL":
                full_answer = (
                    "**【安全拒答】** 当前运维知识库中未检索到与该故障高相关的排查手册或历史复盘"
                    "（CRAG 二次纠错检索后仍低于置信度阈值）。\n\n"
                    "为避免编造高危线上命令引发二次事故，建议您：\n"
                    "1. 补充更具体的错误日志、服务名或报错码重试；\n"
                    "2. 在左侧边栏上传对应组件的新运维手册后再次提问；\n"
                    "3. 直接联系对应模块的值班 OnCall 工程师人工介入。"
                )
                st.markdown(full_answer)
            else:
                answer_body = st.write_stream(generator.generate_stream(standalone_q, final_docs))
                refs_md = "\n\n---\n" + generator.format_references(final_docs).replace("\n", "  \n")
                st.markdown(refs_md)
                full_answer = answer_body + refs_md

                # 仅在有效回答时写入滑动窗口对话记忆
                st.session_state.history.append((standalone_q, answer_body))
                if len(st.session_state.history) > MAX_HISTORY_TURNS:
                    st.session_state.history = st.session_state.history[-MAX_HISTORY_TURNS:]

        # 保存本轮完整白盒诊断结果供右侧面板展示，并刷新页面同步两栏状态
        st.session_state.messages.append({"role": "assistant", "content": full_answer})
        st.session_state.last_diag = {
            "original_question": active_question,
            "standalone_question": standalone_q,
            "filter_mode": filter_mode,
            "filters": filters_r1,
            "score_round1": score_r1,
            "crag_status": crag_status,
            "rewritten_query": rewritten_q,
            "final_docs": final_docs,
        }
        st.rerun()


# 右侧栏：RAG 白盒证据链实时透视面板
with col_diag:
    st.subheader("🔍 RAG 白盒证据链透视")
    diag = st.session_state.last_diag

    if diag is None:
        st.info("在左侧发起提问（或点击上方快捷演示按钮），这里将实时展示：\n- 多轮指代消解结果\n- 元数据过滤条件\n- CRAG 置信度与纠错改写\n- BGE-Reranker 精排打分与命中原文")
    else:
        status = diag["crag_status"]
        if status == "HIGH_CONFIDENCE":
            st.success(f"🟢 CRAG 判定：高置信度直通（首轮精排最高分 `{diag['score_round1']:.4f}`）")
        elif status == "CRAG_RECOVERED":
            best_s = diag["final_docs"][0][1] if diag["final_docs"] else 0.0
            st.warning(f"🟡 CRAG 判定：触发纠错改写救回（首轮 `{diag['score_round1']:.4f}` → 纠错后 `{best_s:.4f}`）")
        else:
            st.error(f"🔴 CRAG 判定：低置信度安全拒答（首轮 `{diag['score_round1']:.4f}`，重试后仍低于 `{MIN_RERANK_SCORE}`）")

        st.markdown(f"**① 原始提问**：{diag['original_question']}")
        if diag["standalone_question"] != diag["original_question"]:
            st.markdown(f"**② 多轮指代消解**：`{diag['standalone_question']}`")
        else:
            st.markdown("**② 多轮指代消解**：独立问题，无需补全")

        if diag["rewritten_query"]:
            st.markdown(f"**③ CRAG 专业改写词**：`{diag['rewritten_query']}`")

        st.markdown(
            f"**④ 元数据过滤（{diag['filter_mode']}）**：`{diag['filters'] if diag['filters'] else '全库检索'}`"
        )

        st.divider()
        st.markdown(f"**⑤ 精排命中完整父文档（共 {len(diag['final_docs'])} 篇）**")
        if not diag["final_docs"]:
            st.caption("无文档通过精排阈值，已阻止无关噪音进入大模型。")
        else:
            for idx, (doc, score) in enumerate(diag["final_docs"], start=1):
                m = doc.metadata
                label = f"[{idx}] 《{m.get('title', '未知')}》 | 精排分 {score:.4f}"
                with st.expander(label, expanded=(idx == 1)):
                    st.caption(
                        f"来源：`{m.get('source', '')}` | 服务：`{m.get('service', '')}` | "
                        f"类型：`{m.get('doc_type', '')}` | 级别：`{m.get('severity', '')}`"
                    )
                    st.markdown(doc.page_content)