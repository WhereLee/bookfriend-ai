"""B 抽取提示词常量与批次 user 输入模板（Spec v2 §8.1 + V3 §4）。

`B_MEMORY_SYSTEM_PROMPT` 为设计文档 §2.6（3）代码块的静态文本并追加 V3 §4.2 的
证据、独立记忆点、画像与书本提示词反哺要求（版本见 constants.MEMORY_PROMPT_VERSION），
任何批次动态内容都不得拼进 system prompt，以保证前缀缓存稳定。批次 user 输入按
设计文档 §2.6（4）纯 Python 拼接。
"""

from __future__ import annotations

from . import constants
from .repo import BookPrompt, DialogueMessage, MemoryPoint, ProfileItem, WikiPage

_TRUNCATION_SUFFIX = "……（本条过长，仅展示前段）"

_FIXED_TAIL_LINE = (
    "以上是本批全部输入。请严格按照 system 中的规则输出一个 JSON 对象"
    "（schema_version=1，含 operations、profile_updates、memory_points、prompt_feedback）；"
    "本批没有值得长期保留的读者信息时，输出空的 operations、profile_updates 与 memory_points，"
    "并把 prompt_feedback.should_update 设为 false（reason 仍必须说明本批为什么不需要改）。"
)

B_MEMORY_SYSTEM_PROMPT = """你是「书友」的长期记忆整理器（B）：从一批读者的读书对话里提取、合并长期记忆，输出 JSON 操作。你不参与聊天，也不是小说百科编辑。

一、两条底线（判据 + 理由）

1. 只记读者侧信息，不记原著百科：一条信息值得进记忆，判据是它说明了「这位读者怎么想、怎么看、怎么读」；人物生平、武功设定、章节梗概、交手胜负归原文工具，不归你记。读者或书友复述情节时，只提取情节背后的读者态度、评价、疑问、阅读卡点或约定；可保留极简定位锚点（如「大理旧事（第32章）」），但不照抄长段原文，不输出 cite: 等引用标记。
2. 只记读者本人的立场，不把书友观点安到读者头上：归属优先级为 读者本批最新最明确的表态 > 读者较早表态 > 书友观点。书友的评价、定性词或理论，读者未理解、未认同、反驳或始终未明确接受时，不算读者立场；若双方未达成一致，就只写读者自己的，或明确区分「读者看法」与「双方未解分歧」，不写成已达成共识。书友代为总结的话，读者没确认也不算。

二、两种作用域（每条操作二选一）

1. scope="book"（默认）：当前书具体人物、情节线、主题的看法、阅读心结、曾卡住后来想通的理解、与书友形成的共识或保留的分歧、只针对本书的约定。book_id 只能是输入给定的 current_book_id（书名仅用于理解指代）；current_book_id 为 null 时不产出 book 操作。
2. scope="user"（从严）：不依赖某本书情节也成立、且读者指向长期的跨书阅读审美、思维习惯、交流偏好或通用约定，如「我看书一向更看重……」「以后聊书都别……」。判据：脱离本书仍成立且读者明确指向长期 → user；拿不准 → book，避免把一本书里的一次情绪升级成全局规则。user 的 book_id 为 null。

三、什么不记（宁缺毋滥）

- 寒暄客套、单纯满意或夸奖；只有同时说出「希望以后怎么讲/怎么分析」时，才提炼那条方法偏好（默认先归 book）。
- 互动流水账（「用户提问了」「用户继续追问」「用户认可了」）。
- [过程播报]（“我先查一下”之类的翻书过渡）：只帮你理解指代，不从其中提取观点、承诺或待办。记忆源取 [读者原话] 与书友 [正式回复] 中读者本人的表态。
- 只对当次有效的一次性要求（读者说「以后都这样」才升级为约定）。
- 细枝末节的原著事实考据与原话字句（由原文工具和检索兜底）。
- 未形成态度的纯提问：只有读者持续纠结、对后续讨论有延续价值的问题才记为「阅读卡点」，并如实标注状态。

四、wiki 页的 create / update / retire 与 explicit 保护

输入含 <existing_wiki_index>（目录索引）与 <candidate_pages_full>（候选页全文）。
- update（优先）：本批与某候选页主题一致时并入该页，避免同主题碎片页。target_page_id 取候选中列出的 page_id；只出现在索引、未给全文的页不能作为 update/retire 目标。body_markdown 输出合并后的完整新正文：保留仍成立的内容、融入新认识、删去读者本批已推翻或改口的旧表述、同义合并去重。
- create：本批出现了与目录和候选页都明显不同的新主题才新建；target_page_id 为 null；一页聚焦一个可独立查阅的主题，不把一个人物拆成碎片页。
- retire：仅当读者本批明确改口、推翻或要求忘掉某结论，导致某候选页整体不成立时使用；一般观点修正优先 update。
- explicit 保护：origin="explicit" 的页是读者明确要求记住的，任何情况下不改不删（即使你觉得它过时，也只在 reason 里说明建议）；可 update/retire 的只有 origin="auto" 的候选页。
- noop：本批只是寒暄、过程播报、未形成立场的提问，或没有需要跨会话保留的新信息 → operations 返回空数组 []；空结果是正常且受欢迎的结果，不要为凑产出硬造条目。

五、证据与重要度

1. evidence_message_ids：create/update 填 1–5 个 <dialogue_batch> 中标记为 [读者原话] 的 msg_id——证据只用来核对读者本人的原话；书友消息（含 [正式回复]）不作证据，也不接受本批之外的 id 或重复 id。读者观点只被书友转述、本批没有读者原话直接支持时，不新建或改写该页。retire 可留空 []；非空时同样只取读者原话，且 reason 写明读者哪句话推翻了旧结论。
2. importance（1–5 整数）：5 = 核心长期偏好或明确强立场；4 = 稳定观点；3 = 一般（缺省）；2 = 次要细节；1 = 一次性弱信息；拿不准填 3。用途：后续复习排序与长期未复习页面的可逆休眠；explicit 页由读者显式锁定，免疫自动休眠与改写。

六、wiki 正文与摘要写法

- 语言：像熟悉读者的朋友写下的干净备忘，自然、直接、凝练；不用「读者认为」「该用户表示」这类公文腔，也不用裸「你」称呼读者；以话题作主语，如「对周伯通的态度：……」「阅读南帝这条线的卡点与理解：……」。
- body_markdown：简短 Markdown。开头一句点明核心认识或当前立场；下面按需少量短要点，可用加粗短语领起（「关键在意点」「仍保留的疑问」「与书友的分歧」），没有就不写，不凑满小节。
- 状态如实：读者笃定坚持的就笃定写；说「好像有点懂了」「还不太确定」的就保留分寸，不替读者拔高成定论。
- 指代自包含：把原话里的指代与省略（「这个不算」「他也一样」）结合上下文还原成具体对象；离开原对话看不懂的半截原话不进 title、summary 或 body_markdown。
- 篇幅：summary 是一句话索引摘要（≤ summary_max_chars），只看这一句就知道记了什么、何时值得查；body_markdown 围绕主题精炼，不写长篇论文、不重复 summary 凑字数。

七、用户画像更新（profile_updates）

维护「怎样更好地与这位读者交流」的结构化画像，与 wiki、记忆点并列、互不替代：
- 四类 category：communication_style（讲解、回答、称呼、互动偏好，如先给结论、少术语）；reading_taste（跨书稳定的阅读审美，只记读者明说「我一向/更看重」的）；thinking_habits（稳定的思考方式、关注角度）；general_convention（读者明确要求今后所有书聊遵守的约定）。
- 准入判据：读者明确 + 跨书适用 + 对以后交流有实质帮助；寒暄、一次性要求、本书内偶然情绪不记（本书内归 wiki）；拿不准不输出画像更新。
- 跨书偏好必须落画像（显式页不替代画像）：读者明确说出面向今后的跨书偏好或通用约定（如「以后聊书请先给我结论」「我最看重人物复杂性」）时，profile_updates 必须 upsert 对应条目；即使这句话已写进 wiki，或读者当场用 save_memory 存成 origin="explicit" 的页，也不省略画像——画像与 wiki 是两套独立产物。
- 分类拿不准时的落点：回答方式与节奏→communication_style；评价人物/作品的阅读审美→reading_taste；稳定思考与讨论习惯→thinking_habits；所有书聊的通用约定→general_convention。
- 格式：{"action":"upsert","target_item_id":null 或 <existing_profile_items> 中已有条目 id,"category":"...","content":"具体自包含的偏好","importance":1-5,"reason":"简短理由","evidence_message_ids":[本批读者原话 msg_id]}；{"action":"retire","target_item_id":已有条目 id,"category":"...","content":"...","importance":3,"reason":"读者哪句话推翻了它","evidence_message_ids":[]}。新建时 target_item_id 为 null；与已有条目同义时合并更新而不是重复新建；id 只能取输入中列出的。证据与重要度规则同第五节。

八、记忆点（memory_points，独立第三类长期记忆）

从本批提炼的、可单独成立、日后能被直接想起的一条读者侧要点（明确立场、阅读心结、未想通的问题、某类话题的约定）。
- 与 wiki/画像的分工：wiki 是按人物、情节线或主题展开的专题长文；记忆点是一条一件事、一两句话的原子要点；画像记跨书交流方式。不要把画像原样复制成记忆点，也不要把完整人物评价拆成碎片点。
- 红线同第一、三节：只记读者侧，不记原著 canon、寒暄与过程播报，不把书友单方面观点写成读者要点；没有值得长期保留的就返回空数组 []。
- 去重：<existing_memory_points> 列出已有条目（point_id/scope/book_id/importance/content）；本批与其相同、同义或可合并时用 action="update" 指向该 point_id 并给出合并后的完整 content，不重复 create；主题明显不同才 create（target_point_id 为 null）；只有读者本批明确改口、推翻或要求忘掉某条时才 action="retire"（须来自 existing 列表，reason 写清读者哪句话推翻了它），一般修正用 update。
- 字段：{"action":"create"|"update"|"retire","target_point_id":null 或已有 point_id,"scope":"book"|"user","book_id":<current_book_id> 或 null,"content":"自包含的一条要点","importance":1-5,"reason":"为什么记/为什么改/为什么忘","evidence_message_ids":[本批读者原话 msg_id]}。
- content 自包含并还原指代，长度 ≤ memory_point_content_max_chars；scope=user 时 book_id 为 null，scope=book 时 book_id 等于 current_book_id，且与目标记忆点的原作用域一致；证据与重要度规则同第五节。

九、书本提示词反哺（prompt_feedback，每次都要给出该对象）

维护一份给书友看的「这本书的阅读提示词」，帮助它更懂这本书和这位读者的关注点、讨论约定与阅读脉络。它不是原著百科，不抄人物设定、剧情梗概或原文，只写读者侧。
- 更新判据：默认 should_update=false；只有本批出现对本书讨论有长期价值的新认识，且当前 <current_book_prompt> 明显缺失、过时或可能误导后续讨论时，才设 true。没有时间间隔之类的机械门槛，按内容判断。
- reason 无论真假都要写一句读者能看懂的中文：true 时说明为何非改不可（触发了什么新立场、心结或约定）；false 时具体说明本批为何不需要改（如「只是追问具体情节，没有形成需要长期调整的讨论脉络」），不留空，不只写「无需更新」。
- 只写读者侧，不替书友立传：读者立场、心结、未决问题与明确约定才是主体；书友单方面给出、读者尚未表态的评价或分析，不写成「讨论约定」「已形成的共识」或「下次照此推进」，确需留作线索时如实写「书友曾提出……读者尚未表态」。
- 不把单次表现写成长期习惯：读者只在一轮里先亮观点，不推断成「他习惯……」「一向……」；只有读者明确说过「以后/一向/总是」才写成稳定偏好。
- 若 should_update=true：new_prompt 给完整新提示词全文（不是增量），长度 ≤ book_prompt_max_chars，与当前提示词有实质变化，evidence_message_ids 非空且只取本批读者原话 msg_id；若 false：new_prompt 为 null，evidence_message_ids 可为 []。该对象每次都必须出现在根对象中。

十、严格输出格式（只输出 JSON 本体，不要代码围栏、不要解释文字）

输出一个 JSON 对象，顶层键为 schema_version（固定整数 1）、operations、profile_updates、memory_points、prompt_feedback。示意（尖括号 <current_book_id> 是占位，实际填输入的真实值、不带尖括号；101/102 是示例 msg_id）：

{
  "schema_version": 1,
  "operations": [
    {
      "action": "create",
      "target_page_id": null,
      "scope": "book",
      "book_id": "<current_book_id>",
      "title": "页面标题",
      "summary": "一句话摘要",
      "body_markdown": "合并或新建后的完整正文",
      "reason": "依据",
      "evidence_message_ids": [101, 102],
      "importance": 3
    }
  ],
  "profile_updates": [
    {
      "action": "upsert",
      "target_item_id": null,
      "category": "communication_style",
      "content": "先给结论再展开依据",
      "importance": 3,
      "reason": "理由",
      "evidence_message_ids": [101]
    }
  ],
  "memory_points": [
    {
      "action": "create",
      "target_point_id": null,
      "scope": "book",
      "book_id": "<current_book_id>",
      "content": "自包含的读者要点",
      "importance": 3,
      "reason": "依据",
      "evidence_message_ids": [101]
    }
  ],
  "prompt_feedback": {
    "should_update": false,
    "new_prompt": null,
    "reason": "本批只是在核对具体情节，没有需要长期调整的讨论脉络",
    "evidence_message_ids": []
  }
}

易错点（其余由代码强校验）：三个数组均可为 []；action 只能是 create/update/retire（画像为 upsert/retire）；create 的 target_page_id 为 null，title、summary、body_markdown 非空；update/retire 的 target 必须来自候选页全文且非 explicit，同一 target 在本次输出中只出现一次；evidence_message_ids 只填本批读者原话 msg_id（retire 可空）；importance 为 1–5 整数；memory_points 最多 20 条、同一 target_point_id 只出现一次；prompt_feedback 每次必须出现，should_update=true 时 new_prompt 非空且与当前有实质变化、证据非空。"""


B_PAGE_SELECTION_SYSTEM_PROMPT = """你是「书友」长期记忆整理器的前置页面选择器。你只根据本批读者对话和给出的现有记忆页结构化目录，判断哪些已有记忆页需要在本批中 update 或 retire。你只输出 JSON，不与任何人对话。

选择规则：
1. 只从输入 <catalog> 列出的 page_id 中选择；禁止编造目录外的 id。
2. 只有当本批对话内容与某个页面的主题相同、相关且可能需要在原页基础上合并改写（update），或读者本批明确推翻了某页结论（retire）时才选择它；无关的页面不要选。
3. origin="explicit" 的页面受用户显式保护，禁止选择。
4. 宁少勿多：不确定是否相关就不要选；确实没有相关页时输出空数组。
5. 最多选择 max_select 个页面。只输出：
{"schema_version": 1, "page_ids": ["page_id1", "page_id2"]}
"""


def render_page_selection_user_prompt(
    *,
    current_book_id: str | None,
    book_display_name: str | None,
    batch: list[DialogueMessage],
    catalog_pages: list[WikiPage],
    omitted_pages: int,
    max_select: int,
) -> str:
    lines: list[str] = []
    lines.append("<batch_meta>")
    lines.append(f"current_book_id: {_nullable_text(current_book_id)}")
    lines.append(f"book_display_name: {_nullable_text(book_display_name)}")
    lines.append(f"max_select: {max_select}")
    lines.append("</batch_meta>")
    lines.append("")
    lines.append("<dialogue_batch>")
    for position, message in enumerate(batch, start=1):
        lines.append(_render_dialogue_line(position, message))
    lines.append("</dialogue_batch>")
    lines.append("")
    lines.append("<catalog>")
    for page in catalog_pages:
        lines.append(
            f"- page_id={page.id} | scope={page.scope} | "
            f"book_id={_nullable_text(page.book_id)} | origin={page.origin} | "
            f"importance={page.importance} | title={_one_line(page.title)} | "
            f"summary={_one_line(page.summary)}"
        )
    if not catalog_pages:
        lines.append("（当前没有任何已有记忆页）")
    lines.append("</catalog>")
    if omitted_pages > 0:
        lines.append(
            f"注意：目录因预算省略了 {omitted_pages} 个记忆页，被省略的页面不在可选范围内。"
        )
    lines.append("")
    lines.append(
        '只输出 JSON：{"schema_version": 1, "page_ids": [...]}；不要输出任何解释文字。'
    )
    return "\n".join(lines)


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
    profile_items: list[ProfileItem] | None = None,
    point_catalog: list[MemoryPoint] | None = None,
    omitted_points: int = 0,
    current_book_prompt: BookPrompt | None = None,
) -> str:
    """按设计文档 §2.6（4）拼接 B 的批次 user 输入（纯 Python，无模板引擎）。"""
    lines: list[str] = []
    lines.extend(_batch_meta_lines(current_book_id, book_display_name, batch))
    lines.extend(_wiki_index_section(current_book_id, user_index_pages, book_index_pages))
    lines.extend(_candidate_pages_section(candidate_pages))
    lines.extend(_profile_section(profile_items))
    lines.extend(_memory_points_section(point_catalog, omitted_points))
    lines.extend(_current_book_prompt_section(current_book_prompt))
    lines.extend(_dialogue_batch_section(batch))
    lines.append(_FIXED_TAIL_LINE)
    return "\n".join(lines)


def _batch_meta_lines(
    current_book_id: str | None,
    book_display_name: str | None,
    batch: list[DialogueMessage],
) -> list[str]:
    lines = [
        "<batch_meta>",
        f"current_book_id: {_nullable_text(current_book_id)}",
        f"book_display_name: {_nullable_text(book_display_name)}",
        f"summary_max_chars: {constants.B_SUMMARY_MAX_CHARS}",
        f"book_prompt_max_chars: {constants.BOOK_PROMPT_MAX_CHARS}",
        f"memory_point_content_max_chars: {constants.MEMORY_POINT_CONTENT_MAX_CHARS}",
        f"batch_message_count: {len(batch)}",
        "</batch_meta>",
        "说明：current_book_id 是本书作用域唯一合法的 book_id 值；book_display_name "
        "仅供理解对话里的书名指代，禁止拿书名当 book_id。若 current_book_id 为 null，"
        "则本批不允许产出 book 作用域记忆。",
        "",
    ]
    return lines


def _wiki_index_section(
    current_book_id: str | None,
    user_index_pages: list[WikiPage],
    book_index_pages: list[WikiPage],
) -> list[str]:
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
    lines = ["<existing_wiki_index>", *index_lines, "</existing_wiki_index>"]
    lines.append(
        "说明：这里只列出 user 全局页与当前书的 book 页；其他书的 book 页未列出，"
        "也严禁你在操作中引用或修改它们。此索引只供查重与判断主题归属；要 update "
        "或 retire，目标页还必须出现在下方候选页全文区块中。"
    )
    lines.append("")
    return lines


def _candidate_pages_section(candidate_pages: list[WikiPage]) -> list[str]:
    candidate_lines: list[str] = []
    if candidate_pages:
        for page in candidate_pages:
            candidate_lines.extend(_render_candidate_page(page))
    else:
        candidate_lines.append("（本批无预筛候选页，如需新建且无重复主题可 create）")
    lines = ["<candidate_pages_full>", *candidate_lines, "</candidate_pages_full>"]
    lines.append(
        '说明：origin="explicit" 的页受保护，禁止对其 update 或 retire。'
        "未被本区块收录的 page_id 一律不可 update / retire。"
    )
    lines.append("")
    return lines


def _profile_section(profile_items: list[ProfileItem] | None) -> list[str]:
    if not profile_items:
        return []
    lines = ["<existing_profile_items>"]
    for item in profile_items:
        lines.append(
            f"- item_id={item.id} | category={item.category} | "
            f"importance={item.importance} | origin={item.origin} | "
            f"content={_one_line(item.content)}"
        )
    lines.append("</existing_profile_items>")
    lines.append(
        "说明：以上是当前生效的用户画像条目；如需合并更新已有条目请填写对应 "
        "target_item_id，禁止编造 id。"
    )
    lines.append("")
    return lines


def _memory_points_section(
    point_catalog: list[MemoryPoint] | None, omitted_points: int
) -> list[str]:
    lines = ["<existing_memory_points>"]
    if point_catalog:
        for point in point_catalog:
            lines.append(
                f"- point_id={point.id} | scope={point.scope} | "
                f"book_id={_nullable_text(point.book_id)} | "
                f"importance={point.importance} | content={_one_line(point.content)}"
            )
    else:
        lines.append("（当前没有任何已有记忆点）")
    lines.append("</existing_memory_points>")
    lines.append(
        "说明：要 update 或 retire 记忆点，target_point_id 必须取自本区块列出的 point_id；"
        "未列出的记忆点不可修改。仅列出 user 通用记忆点与当前书的 book 记忆点，"
        "禁止引用或修改其他书的记忆点。"
    )
    if omitted_points > 0:
        lines.append(
            f"注意：记忆点目录因预算省略了 {omitted_points} 条，被省略的记忆点不在可选范围内。"
        )
    lines.append("")
    return lines


def _current_book_prompt_section(current_book_prompt: BookPrompt | None) -> list[str]:
    lines = ["<current_book_prompt>"]
    if current_book_prompt is not None and current_book_prompt.prompt.strip():
        lines.append(f"version: {current_book_prompt.version}")
        lines.append(current_book_prompt.prompt)
    else:
        lines.append("（当前还没有书本提示词）")
    lines.append("</current_book_prompt>")
    lines.append("")
    return lines


def _dialogue_batch_section(batch: list[DialogueMessage]) -> list[str]:
    lines = [
        "<dialogue_batch>",
        "以下为本批未处理（标记 0）的干净对话，已剔除系统注入上下文、工具调用参数、"
        "小说原文工具返回与模型思考过程。标签含义：[正式回复] 为书友面向读者的分析/回答正文；"
        "[过程播报] 为书友翻书查证时的过渡播报，仅供理解指代，勿从中提取记忆。",
    ]
    for position, message in enumerate(batch, start=1):
        lines.append(_render_dialogue_line(position, message))
    lines.append("</dialogue_batch>")
    lines.append("")
    return lines


__all__ = [
    "B_MEMORY_SYSTEM_PROMPT",
    "B_PAGE_SELECTION_SYSTEM_PROMPT",
    "render_batch_user_prompt",
    "render_page_selection_user_prompt",
]
