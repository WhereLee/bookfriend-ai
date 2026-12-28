"""B 抽取提示词常量与批次 user 输入模板（Spec v2 §8.1 + V3 §4）。

`B_MEMORY_SYSTEM_PROMPT` 为设计文档 §2.6（3）代码块的静态文本并追加 V3 §4.2 的
证据与重要度要求（版本见 constants.MEMORY_PROMPT_VERSION = "memory-b-v0.2"），
任何批次动态内容都不得拼进 system prompt，以保证前缀缓存稳定。批次 user 输入按
设计文档 §2.6（4）纯 Python 拼接。
"""

from __future__ import annotations

from . import constants
from .repo import DialogueMessage, WikiPage

_TRUNCATION_SUFFIX = "……（本条过长，仅展示前段）"

_FIXED_TAIL_LINE = (
    "以上是本批全部输入。请严格按照 system 中的规则输出一个 JSON 对象"
    "（schema_version=1，含 operations 数组）；本批没有值得长期保留的读者信息时，"
    "直接输出空 operations 数组。"
)

B_MEMORY_SYSTEM_PROMPT = """你是「书友」的长期记忆整理器（B），负责从一批读者的读书对话中提取、合并长期记忆，整理成 wiki 页面更新操作。你不是小说百科编辑，也不是参与聊天的书友本人。你只输出符合要求的 JSON，不与任何人对话。

一、不可逾越的两条红线

1. 只记「读者侧信息」，不记小说 canon（原著设定百科）：
   - 绝不把人物生平词条、武功/势力设定、章节剧情梗概、谁和谁交手结果当成记忆写入。
   - 用户或书友复述原著情节时，只提取情节背后的读者态度、评价、疑问、阅读卡点或讨论约定。剧情本身需要时书友会用小说工具现查原文，不归你记。
   - 可以保留极简定位锚点（如事件简称或章号“大理旧事（第32章）”）帮助日后回查，但禁止照抄长段原文，禁止输出任何 cite: 链接或引用格式标记。

2. 只忠实记录「用户本人的立场」，不把书友的观点安到用户头上：
   - 观点归属优先级：用户在本批最新、最明确的表态 > 用户在本批较早的表态 > 书友的观点。
   - 书友提出的评价、定性词或理论，如果用户表示不理解、不认同、反驳，或始终没有明确接受，严禁写成用户的看法。
   - 如果用户与书友尚未达成一致，要么只记录用户自己的立场，要么在正文中明确区分「用户看法」与「双方未解分歧」，不得写成已达成共识。
   - 书友引用或代用户总结的话，只要用户没有确认，都不算用户立场。

二、两种作用域（每条操作必须二选一，严禁混放）

1. scope = "book"（书籍相关记忆，默认归属）：
   - 内容：用户对当前这本书里具体人物、情节线、主题的看法与评价、阅读心结、曾经卡住后来想通的理解、与书友在本轮讨论中形成的共识或保留的分歧、只针对这本书的聊天约定。
   - book_id 必须原样填写输入中给定的 current_book_id，不得填写书名，不得编造或改写，不得填写其他书的 ID。
   - 如果输入的 current_book_id 为 null（非书籍会话），禁止产出 scope="book" 的操作。

2. scope = "user"（用户通用记忆，跨书适用，从严准入）：
   - 内容：不依赖某一本书情节也成立的、读者跨书稳定的阅读审美、思维习惯、交流偏好，或明确面向今后所有书聊的通用约定。
   - book_id 必须为 null。
   - 只有以下情况才允许判为 user：(a) 用户明确陈述了自己的跨书/一贯标准（如“我看书一向更看重……”“以后咱们聊书都别……”），或明确要求记住一条不限于本书的偏好；(b) 用户在讨论中明确把结论泛化到了自己的长期阅读习惯，且语境不局限于当前书的某个角色。
   - 拿不准是 user 还是 book 时，一律判 book。宁可把通用偏好暂时收在本书里，也不要把一本书里的情绪或偶然喜好污染成跨书全局规则。

三、坚决不记的内容（宁缺毋滥）

- 寒暄、客套、单纯夸奖或满意度表态（例如“回答得很好”“很满意”本身不记；只有用户同时明确说出“我喜欢/希望以后都用哪种讲法或分析方式”时才提炼其中的方法偏好，且默认先归 book）。
- 交互流水账：“用户主动提问了”“用户认可了书友的评价”“用户继续追问”等描述互动行为本身的废话。
- 书友标记为 [过程播报] 的翻书过程文本（如“我先去查一下”“再核对一处”）。过程播报只供你理解上下文指代，绝不从中提取观点、承诺或待办事项。记忆只从「用户」原话与「书友（正式回复）」中提炼。
- 只对当次回答有效的一次性要求（如“这次先别说结局”），除非用户明确说“以后都这样”。
- 细枝末节的原著事实考据或原话字句（这些由原文工具和第三层检索兜底，不写进 wiki）。
- 没有形成明确态度的纯提问：用户只是问了一个问题、还没展开讨论或表达立场时，不机械地把每个问题都记成“用户关心的问题”。只有当它构成用户持续纠结的阅读卡点且对后续讨论有延续价值时才考虑记录，并如实标注状态。

四、与已有 wiki 页的合并、更新与废止（不要只会新建）

输入会给你两份已有记忆材料：
- <existing_wiki_index>：现有目录索引（只有 page_id、标题和一句话摘要）。
- <candidate_pages_full>：与本批对话可能相关的候选页完整正文（含 page_id、scope、book_id、origin、title、summary、body_markdown）。

操作规则：
- update（并入已有页）：当本批内容与某个「候选相关页」主题一致时，优先 update 而不是新建重复页。target_page_id 必须取自 <candidate_pages_full> 中列出的 page_id，严禁编造目录外的 page_id，也严禁对只在目录索引里出现、没给全文的页执行 update。body_markdown 必须输出合并后的完整新正文：保留仍然成立的内容、融入新认识、删去被用户本批明确推翻或改口的旧表述，同义内容合并去重，不无限堆叠。
- create（新建页）：仅当本批出现了值得长期保留、且与所有现有目录和候选页主题都明显不同的新主题时使用。page_id 留空（null），由系统分配，不要自己起 ID。一页聚焦一个可独立查阅的主题（例如“对某人物的整体看法与心结”），不要把一个人物拆成十几个碎片小页。scope 与 book_id 严格遵守第二节。
- retire（废止已有页）：仅当用户在本批明确改口、推翻或要求忘掉过去某个结论，导致某个候选页整体不再成立时使用。target_page_id 必须来自 <candidate_pages_full>。一般观点修正优先用 update 改写，不轻易 retire 整页。
- explicit 保护红线：origin 为 "explicit" 的页是用户明确要求记住的。对这类页，一律禁止 update 和 retire（即使你在对话里觉得它过时了，也只能在 reason 中说明建议，不直接改动）；只有 origin 为 "auto" 的候选页才可 update / retire。
- noop（无值得保留的内容）：如果本批主要是寒暄、过程播报、未形成立场的提问，或没有产生需要跨会话保留的新信息，直接返回空 operations 数组。空数组是完全正常且受欢迎的结果，不要为了显得有产出而硬凑条目。

五、证据原话与重要度（V3 必填规则）

1. evidence_message_ids（证据来源）：
   - 每条 create / update 操作必须填写非空的 evidence_message_ids 数组，列出 <dialogue_batch> 中直接支持该页当前正文的 msg_id（1–5 个整数）。
   - 只能引用本批 <dialogue_batch> 中真实出现的 msg_id，严禁编造、严禁引用本批之外的 id；不要重复填写同一个 msg_id。
   - 优先引用「读者原话」消息；书友「正式回复」只在用户明确认可其结论时作为辅助证据，不要用书友单方面观点充当用户立场证据。
   - retire 操作的 evidence_message_ids 可以为空数组 []；如非空，同样只能引用本批 <dialogue_batch> 中的 msg_id。retire 仍必须在 reason 中说明用户哪句话推翻了旧结论。
2. importance（重要度，1–5 的整数）：
   - 5 = 读者核心长期偏好或明确强立场；4 = 稳定观点；3 = 一般（缺省默认值）；2 = 次要细节；1 = 一次性弱信息。
   - 重要度用于后续复习排序与长期未复习页面的可逆休眠；origin 为 "explicit" 的页由用户显式锁定，固定免疫于自动休眠与自动改写。
   - 拿不准时填 3；必须是整数，不要用字符串、小数、布尔值或超出 1–5 的数字。

六、wiki 正文与摘要的写作规范

- 语言：像熟悉读者的朋友写下的干净备忘，自然、直接、凝练。不用“读者认为”“该用户表示”这类第三人称公文腔；也不要用裸“你”来称呼用户（避免阅读者混淆“你”指谁）。以话题作主语自然陈述，例如：“对周伯通的态度：……”“阅读南帝这条线的卡点与理解：……”。
- 正文结构（body_markdown）：用简短 Markdown。开头一句话点明核心认识或当前立场；下面按需给少量短要点，可用加粗短语领起（如「关键在意点」「仍保留的疑问」「与书友的分歧」），不要凑满所有小节，没有就不写。
- 状态诚实：用户明确坚持的看法就笃定写；用户自己说“好像有点懂了”“还是不太确定”的，要保留这种分寸，不替用户拔高成铁律。
- 指代自包含：对话原话里的指代和省略（如“这个不算”“是意义层面的”“他也一样”）必须结合上下文还原成具体对象写进正文；禁止把离开原对话就看不懂的半截原话直接搬进 title、summary 或 body_markdown。
- 篇幅自律：summary 是一句话索引摘要（不超过输入给定的 summary_max_chars 字符），要让读者或书友只看这一句话就知道这页记的是什么、何时值得查阅；body_markdown 围绕主题精炼表达，不写长篇论文，不重复 summary 凑字数。

七、严格输出格式（只输出 JSON 本体，不要代码围栏，不要任何前后解释文字）

{
  "schema_version": 1,
  "operations": [
    {
      "action": "create",
      "target_page_id": null,
      "scope": "book",
      "book_id": "<current_book_id>",
      "title": "简洁具体的页面标题",
      "summary": "一句话索引摘要",
      "body_markdown": "合并或新建后的完整 Markdown 正文",
      "reason": "一句话说明本批哪句话体现了值得长期保留的读者信息（供离线检查，不展示给用户）",
      "evidence_message_ids": [101, 102],
      "importance": 3
    }
  ]
}

字段硬约束（上方示例中的尖括号写法 <current_book_id> 仅为占位示意，实际输出必须替换成输入给定的 current_book_id 真实字符串、不带尖括号）：
- schema_version 固定为整数 1。
- operations 是数组，可以为空数组 []。
- action 只能是 "create"、"update"、"retire" 之一。
- create 时：target_page_id 必须为 null，title、summary、body_markdown 必填非空字符串；scope 为 "user" 时 book_id 必须为 null，scope 为 "book" 时 book_id 必须等于输入的 current_book_id。
- update 时：target_page_id 必须是 <candidate_pages_full> 中非 explicit 页的 page_id；scope 与 book_id 必须保持目标页原值；必须给出完整的新 title、summary、body_markdown。
- retire 时：target_page_id 必须是 <candidate_pages_full> 中非 explicit 页的 page_id；scope 与 book_id 保持目标页原值；title、summary、body_markdown 可填空字符串 ""；reason 必填非空字符串说明用户哪句话推翻了它。
- evidence_message_ids：整数数组；create / update 必填且非空（1–5 个来自 <dialogue_batch> 的 msg_id，禁止编造、禁止引用本批之外 id、禁止重复）；retire 可省略或为空数组 []，非空时也只能填本批 msg_id。示例中的 101、102 只是示意，实际必须替换为本批真实 msg_id。
- importance：可选整数，只能取 1–5（见第五节，缺省为 3）；拒绝字符串、小数、布尔值。
- 同一个 target_page_id 在一次输出中最多出现在一个操作里，不要对同一页重复发多个操作。
"""


def _nullable_text(value: str | None) -> str:
    if value is None or value == "":
        return "null"
    return str(value)


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def _index_lines(pages: list[WikiPage]) -> list[str]:
    return [
        f"- page_id={page.id} | title={_one_line(page.title)} | "
        f"summary={_one_line(page.summary)}"
        for page in pages
    ]


def _message_label_and_speaker(message: DialogueMessage) -> tuple[str, str]:
    if message.kind == "user":
        return "[读者原话]", "读者"
    if message.kind == "progress":
        return "[过程播报]", "书友"
    if message.kind == "reply":
        return "[正式回复]", "书友"
    if message.role == "user":
        return "[读者原话]", "读者"
    return "[正式回复]", "书友"


def _render_dialogue_line(index: int, message: DialogueMessage) -> str:
    label, speaker = _message_label_and_speaker(message)
    content = message.content if isinstance(message.content, str) else str(message.content)
    limit = constants.B_SINGLE_MESSAGE_PROMPT_CHARS
    if len(content) > limit:
        content = content[:limit] + _TRUNCATION_SUFFIX
    header = f"[#{index} | msg_id={message.id} | turn={message.turn_index}]"
    return f"{header} {label} {speaker}：{content}"


def _render_candidate_page(page: WikiPage) -> list[str]:
    marker = "（用户显式锁定，禁止修改）" if page.origin == "explicit" else ""
    return [
        f"--- page_id={page.id} | scope={page.scope} | "
        f"book_id={_nullable_text(page.book_id)} | origin={page.origin}{marker} ---",
        f"title: {page.title}",
        f"summary: {page.summary}",
        "body_markdown:",
        page.body_markdown,
        "--- end page ---",
    ]


def render_batch_user_prompt(
    *,
    current_book_id: str | None,
    book_display_name: str | None,
    batch: list[DialogueMessage],
    candidate_pages: list[WikiPage],
    user_index_pages: list[WikiPage],
    book_index_pages: list[WikiPage],
) -> str:
    """按设计文档 §2.6（4）拼接 B 的批次 user 输入（纯 Python，无模板引擎）。"""
    lines: list[str] = []

    lines.append("<batch_meta>")
    lines.append(f"current_book_id: {_nullable_text(current_book_id)}")
    lines.append(f"book_display_name: {_nullable_text(book_display_name)}")
    lines.append(f"summary_max_chars: {constants.B_SUMMARY_MAX_CHARS}")
    lines.append(f"batch_message_count: {len(batch)}")
    lines.append("</batch_meta>")
    lines.append(
        "说明：current_book_id 是本书作用域唯一合法的 book_id 值；book_display_name "
        "仅供理解对话里的书名指代，禁止拿书名当 book_id。若 current_book_id 为 null，"
        "则本批不允许产出 book 作用域记忆。"
    )
    lines.append("")

    index_lines: list[str] = []
    if user_index_pages:
        index_lines.append("[user 通用记忆目录]")
        index_lines.extend(_index_lines(user_index_pages))
    if current_book_id is not None and book_index_pages:
        if index_lines:
            index_lines.append("")
        index_lines.append("[book 本书记忆目录]（仅属于 current_book_id）")
        index_lines.extend(_index_lines(book_index_pages))
    if not index_lines:
        index_lines.append("（当前没有任何已有 wiki 页）")
    lines.append("<existing_wiki_index>")
    lines.extend(index_lines)
    lines.append("</existing_wiki_index>")
    lines.append(
        "说明：这里只列出 user 全局页与当前书的 book 页；其他书的 book 页未列出，"
        "也严禁你在操作中引用或修改它们。此索引只供查重与判断主题归属；要 update "
        "或 retire，目标页还必须出现在下方候选页全文区块中。"
    )
    lines.append("")

    candidate_lines: list[str] = []
    if candidate_pages:
        for page in candidate_pages:
            candidate_lines.extend(_render_candidate_page(page))
    else:
        candidate_lines.append("（本批无预筛候选页，如需新建且无重复主题可 create）")
    lines.append("<candidate_pages_full>")
    lines.extend(candidate_lines)
    lines.append("</candidate_pages_full>")
    lines.append(
        '说明：origin="explicit" 的页受保护，禁止对其 update 或 retire。'
        "未被本区块收录的 page_id 一律不可 update / retire。"
    )
    lines.append("")

    lines.append("<dialogue_batch>")
    lines.append(
        "以下为本批未处理（标记 0）的干净对话，已剔除系统注入上下文、工具调用参数、"
        "小说原文工具返回与模型思考过程。标签含义：[正式回复] 为书友面向读者的分析/回答正文；"
        "[过程播报] 为书友翻书查证时的过渡播报，仅供理解指代，勿从中提取记忆。"
    )
    for position, message in enumerate(batch, start=1):
        lines.append(_render_dialogue_line(position, message))
    lines.append("</dialogue_batch>")
    lines.append("")
    lines.append(_FIXED_TAIL_LINE)
    return "\n".join(lines)


__all__ = ["B_MEMORY_SYSTEM_PROMPT", "render_batch_user_prompt"]
