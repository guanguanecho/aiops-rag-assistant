"""
v0.6 核心积木：多轮指代消解 + CRAG 查询改写 + 带引用溯源的流式生成（OpsCRAGGenerator）
==================================================================================
负责与大语言模型交互的 3 项核心能力：
1. condense_with_history() ：结合最近 4 轮滑动窗口历史，把“那它呢？”补全为独立完整问题；
2. rewrite_for_crag()      ：当首次精排置信度偏低时，把口语/模糊现象改写为运维专业检索词；
3. generate_stream()       ：给证据编上 [1][2][3]，强制大模型严格依据文档流式回答并标注角标。
"""

from collections.abc import Generator
from langchain_core.documents import Document
from openai import OpenAI


class OpsCRAGGenerator:
    """AIOps 多轮对话、CRAG 纠错改写与引用溯源生成模块"""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model_name: str,
        temperature: float = 0.2,
    ):
        self.model_name = model_name
        self.temperature = temperature
        self.client: OpenAI | None = None
        if api_key and api_key != "请填入你的API_KEY":
            self.client = OpenAI(api_key=api_key, base_url=base_url)

    def has_client(self) -> bool:
        return self.client is not None

    # ---------------------------------------------------------
    # 第 1 板斧：多轮对话指代消解（滑动窗口保留最近 4 轮）
    # ---------------------------------------------------------
    def condense_with_history(
        self,
        question: str,
        history: list[tuple[str, str]],
        max_turns: int = 4,
    ) -> str:
        """
        将用户的多轮追问（含“它”“这个报错”“下一步”等指代）改写为独立完整的新问题。
        - 第 1 轮（history 为空）直接返回原问题，0 额外延迟；
        - 若用户切换了全新话题，不强行拼接旧服务名，防止话题污染。
        """
        if not history or self.client is None:
            return question

        recent = history[-max_turns:]
        history_text = "\n".join(
            f"用户：{u}\n助手：{a[:160]}" for u, a in recent
        )

        prompt = f"""你是运维问答系统的多轮对话理解模块。请结合【最近对话历史】，将【当前用户追问】补全为一句独立、完整、无需上下文也能看懂的运维检索问题。

要求：
1. 如果当前追问里有指代词（如“它”“这个报错”“超时时间”“下一步”），请根据历史把具体服务名、报错码或主题补全进去。
2. 如果用户已经切换到了全新的话题（例如上轮聊 Nginx，这轮突然问 Redis 或 RabbitMQ），或者当前问题本身已经独立完整，请直接原样输出，切勿强行拼接上一轮的旧服务名！
3. 只输出补全后的一句话，不要加引号或多余解释。

【最近对话历史】
{history_text}

【当前用户追问】
{question}

【补全后的独立问题】："""

        try:
            resp = self.client.chat.completions.create(
                model=self.model_name,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
            )
            condensed = (resp.choices[0].message.content or "").strip().strip('"“”')
            return condensed if condensed else question
        except Exception as exc:
            print(f"[指代消解警告] 改写失败，使用原问题：{exc}")
            return question

    # ---------------------------------------------------------
    # 第 2 板斧：CRAG 低置信度查询改写（口语 -> 运维专业词）
    # ---------------------------------------------------------
    def rewrite_for_crag(self, question: str) -> str:
        """
        当首次检索最高精排分偏低（< 0.65）时触发：
        把口语化或症状描述改写为更贴近运维 Runbook / Postmortem 的专业检索词。
        """
        if self.client is None:
            return question

        prompt = f"""你是 AIOps 检索纠错专家（CRAG）。刚才用原问题检索运维知识库时相关度偏低，请把原问题改写为更精准的运维专业检索语句，帮助命中正确的排查手册、故障复盘或错误码表。

要求：
1. 把口语现象翻译为常见运维术语（例如“零点商品页全卡死、数据库连不上” -> “零点 活动 商品 缓存雪崩 Redis 过期 MySQL 连接数 1040”）。
2. 严禁篡改用户明确提到的组件名！如果用户问的是 Kafka、Elasticsearch、RabbitMQ 等，必须原样保留这些组件名，不要偷换成其他组件。
3. 只输出改写后的检索文本，不要多余解释。

原问题：{question}
改写后的专业检索词："""

        try:
            resp = self.client.chat.completions.create(
                model=self.model_name,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
            )
            rewritten = (resp.choices[0].message.content or "").strip().strip('"“”')
            return rewritten if rewritten else question
        except Exception as exc:
            print(f"[CRAG 改写警告] 改写失败，保持原问：{exc}")
            return question

    # ---------------------------------------------------------
    # 第 3 板斧：构造带 [1][2][3] 引用约束的防幻觉 Prompt
    # ---------------------------------------------------------
    @staticmethod
    def build_citation_messages(
        question: str,
        docs_with_scores: list[tuple[Document, float]],
    ) -> list[dict]:
        """将精排通过的完整父文档编号为 [1][2][3]，强约束大模型防幻觉并标注引用角标"""
        blocks: list[str] = []
        for idx, (doc, score) in enumerate(docs_with_scores, start=1):
            m = doc.metadata
            header = (
                f"[{idx}] 文档标题：《{m.get('title', '未知')}》 | "
                f"路径：{m.get('source', '')} | 服务：{m.get('service', '')} | "
                f"类型：{m.get('doc_type', '')} | 级别：{m.get('severity', '')} | "
                f"精排相关度：{score:.4f}"
            )
            blocks.append(f"{header}\n{doc.page_content}")

        context = "\n\n" + ("\n\n" + "=" * 50 + "\n\n").join(blocks)

        system_prompt = (
            "你是一位严谨、专业的资深 SRE / AIOps 线上故障排查专家。请严格依据下面提供的【参考运维文档】回答用户问题。\n"
            "必须遵守以下 4 条红线：\n"
            "1. 【严禁幻觉】只能依据参考文档里的命令、SQL、参数和结论作答，绝对禁止凭空编造文档中不存在的命令或阈值。\n"
            "2. 【强制引用】在每个关键排查步骤、命令或结论的句末，必须标注对应的文档编号角标（例如 `[1]` 或 `[1][2]`）。\n"
            "3. 【高危警示】若涉及线上高危操作（如禁止同步 DEL 大 Key、勿盲目调大超时、紧急 KILL 慢查询等），必须明确提醒风险。\n"
            "4. 【结构清晰】按「根因判断 → 排查命令 → 应急止损与整改」的清晰结构作答，方便工程师直接复制执行。"
        )
        user_prompt = f"【参考运维文档】{context}\n\n【用户问题】\n{question}"
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    def generate_stream(
        self,
        question: str,
        docs_with_scores: list[tuple[Document, float]],
    ) -> Generator[str, None, None]:
        """流式逐字生成带引用的回答"""
        if self.client is None:
            yield "【提示】.env 未配置有效的 LLM_API_KEY，跳过生成阶段。"
            return

        messages = self.build_citation_messages(question, docs_with_scores)
        stream = self.client.chat.completions.create(
            model=self.model_name,
            messages=messages,
            temperature=self.temperature,
            stream=True,
        )
        for chunk in stream:
            delta = chunk.choices[0].delta.content if chunk.choices else None
            if delta:
                yield delta

    @staticmethod
    def format_references(docs_with_scores: list[tuple[Document, float]]) -> str:
        """生成回答底部的【参考来源与证据链】清单"""
        lines = ["\n【参考来源与证据链】"]
        for idx, (doc, score) in enumerate(docs_with_scores, start=1):
            m = doc.metadata
            lines.append(
                f"  [{idx}] 《{m.get('title', '未知')}》"
                f"（{m.get('source', '')} | 服务:{m.get('service', '')} | "
                f"级别:{m.get('severity', '')} | 精排分:{score:.4f}）"
            )
        return "\n".join(lines)