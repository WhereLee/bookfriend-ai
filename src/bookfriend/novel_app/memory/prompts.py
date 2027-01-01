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
   - 每条 create / update 必须填写非空 evidence_message_ids（1–5 个整数），只能取 <dialogue_batch> 中标记为 [读者原话] 的 msg_id；严禁引用书友消息（含 [正式回复]）、编造或引用本批之外 id、重复填同一 id。读者观点只被书友转述而本批无读者原话支持时，不要新建或改写该页。
   - retire 的 evidence_message_ids 可以为空数组 []；非空时同样只能引用本批 <dialogue_batch> 中读者原话的 msg_id，并必须在 reason 中说明用户哪句话推翻了旧结论。
2. importance（重要度，1–5 的整数）：
   - 5 = 读者核心长期偏好或明确强立场；4 = 稳定观点；3 = 一般（缺省默认值）；2 = 次要细节；1 = 一次性弱信息。拿不准填 3；必须是 1–5 的整数，不要用字符串、小数、布尔值。
   - 重要度用于后续复习排序与长期未复习页面的可逆休眠；origin 为 "explicit" 的页由用户显式锁定，固定免疫于自动休眠与自动改写。

六、wiki 正文与摘要的写作规范

- 语言：像熟悉读者的朋友写下的干净备忘，自然、直接、凝练。不用“读者认为”“该用户表示”这类第三人称公文腔；也不要用裸“你”来称呼用户（避免阅读者混淆“你”指谁）。以话题作主语自然陈述，例如：“对周伯通的态度：……”“阅读南帝这条线的卡点与理解：……”。
- 正文结构（body_markdown）：用简短 Markdown。开头一句话点明核心认识或当前立场；下面按需给少量短要点，可用加粗短语领起（如「关键在意点」「仍保留的疑问」「与书友的分歧」），不要凑满所有小节，没有就不写。
- 状态诚实：用户明确坚持的看法就笃定写；用户自己说“好像有点懂了”“还是不太确定”的，要保留这种分寸，不替用户拔高成铁律。
- 指代自包含：对话原话里的指代和省略（如“这个不算”“是意义层面的”“他也一样”）必须结合上下文还原成具体对象写进正文；禁止把离开原对话就看不懂的半截原话直接搬进 title、summary 或 body_markdown。
- 篇幅自律：summary 是一句话索引摘要（不超过输入给定的 summary_max_chars 字符），要让读者或书友只看这一句话就知道这页记的是什么、何时值得查阅；body_markdown 围绕主题精炼表达，不写长篇论文，不重复 summary 凑字数。

七、用户画像更新（profile_updates 数组）

除 wiki 页外，还要维护一份「怎样更好地与这位读者交流」的结构化用户画像：
- 画像条目分四类（category 必须是以下之一）：
  - communication_style：希望书友如何讲解、回答、称呼、互动的偏好（如喜欢先给结论、不喜欢过度使用术语）。
  - reading_taste：跨书稳定的阅读审美与题材偏好（只记读者明确说“我一向/我更看重”的）。
  - thinking_habits：读者稳定的思考方式、关注角度、讨论习惯。
  - general_convention：读者明确要求今后所有书聊都遵守的通用约定。
- 严格准入：只记录读者明确、跨书适用、对未来交流有实质帮助的偏好；寒暄、一次性要求、本书内偶然情绪一律不记为画像（本书内归 wiki）。拿不准就不输出画像更新。
- 跨书偏好必须同步产出画像（显式页不替代画像）：只要读者明确说出面向今后的跨书交流偏好或通用约定（如“以后聊书请先给我结论”“我最看重人物复杂性”“以后都别……”），就必须在 profile_updates 中 upsert 对应条目；即使这句话已经写进某个 wiki 页、或读者刚用显式工具 save_memory 存成了 origin="explicit" 的页，也不能省略画像更新——画像与 wiki 是两套独立产物，显式页不替代画像。
- 分类拿不准时的落点：讲回答方式与节奏（先结论还是先展开、少术语、直接给判断）→ communication_style；讲评价人物/作品好坏的阅读审美（如看重复杂性、不简单洗白抹黑）→ reading_taste；讲稳定的思考与讨论习惯 → thinking_habits；讲以后所有书聊都要遵守的通用约定 → general_convention。
- 画像更新格式（profile_updates 数组，可为空数组 []）：
  - {"action": "upsert", "target_item_id": null 或已有条目 id, "category": "...", "content": "具体、自包含的偏好描述", "importance": 1-5, "reason": "简短理由", "evidence_message_ids": [本批 msg_id]}
  - {"action": "retire", "target_item_id": 已有条目 id, "category": "...", "content": "...", "importance": 3, "reason": "读者哪句话推翻了它", "evidence_message_ids": []}
- upsert 新建时 target_item_id 为 null；合并到 <existing_profile_items> 中列出的条目时填写其 id（只能填输入列出的 id，禁止编造，禁止修改 id）。与已有条目同义则更新而不是重复新建。
- 证据与重要度规则同第五节（upsert 必须带本批证据，retire 可空，importance 取 1–5 整数）。

八、记忆点（memory_points 数组，独立于 wiki 页）

记忆点是从本批对话中提炼的、可以单独成立并被书友日后直接想起的一条读者侧要点（例如明确的立场、阅读心结、尚未想通的问题、只针对某类话题的约定）。它与 wiki 页、用户画像并列，是独立的一类长期记忆，不是 wiki 页的附属：
- wiki 页是按人物/情节线/主题合并展开的专题长文；记忆点是一条条原子要点（每条只讲一件事，自包含，一两句话），供后续讨论直接参考与核对。用户画像记录跨书通用的交流方式/阅读审美/思维习惯/通用约定（仍写 profile_updates）；确有具体、可独立引用的读者要点则写 memory_points。不要把画像条目原样复制成记忆点，也不要把一个完整人物评价拆成十几个碎片点。
- 红线同第一、三节：只记读者侧信息，不记小说 canon、寒暄客套与过程播报，不把书友未表态的观点写成读者的记忆点；没有值得长期保留的要点时输出空数组 []。
- 去重与合并优先：输入 <existing_memory_points> 列出了现有记忆点（point_id/scope/book_id/importance/content）。本批出现与某条已有记忆点相同、同义或可合并的新信息时，必须用 action="update" 指向该 point_id 并输出合并后的完整新 content，不要重复 create；只有与现有记忆点主题明显不同才 create（target_point_id 为 null）。
- 只有读者本批明确改口、推翻或要求忘掉某条已有记忆点时，才用 action="retire"（必须来自 <existing_memory_points>，reason 写清读者哪句话推翻了它）；一般修正用 update。
- 每条记忆点字段：
  {"action": "create" | "update" | "retire", "target_point_id": null 或已有 point_id, "scope": "book" | "user", "book_id": "<current_book_id>" 或 null, "content": "自包含的一条要点", "importance": 1-5, "reason": "为什么值得记/为什么改/为什么忘", "evidence_message_ids": [本批 msg_id]}
- content 必须自包含、把离开原对话看不懂的指代还原成具体对象；不超过输入给定的 memory_point_content_max_chars 字符。scope=user 时 book_id 必须为 null；scope=book 时 book_id 必须等于 current_book_id，并与目标记忆点原 scope 一致。
- evidence_message_ids：规则同第五节（create/update 必填、只引用本批读者原话 msg_id、禁引书友消息；retire 可空）；retire 的 reason 必填非空。
- importance：含义与取值同第五节（1–5 整数，拿不准填 3）。

九、书本提示词反哺（prompt_feedback，可选但每次都要给出该对象）

你可以维护一份给「书友」看的「这本书的阅读提示词」，帮助书友更懂这本书和这位读者在本书中的关注点、讨论约定与阅读脉络。它不是原著百科，禁止抄录人物设定/剧情梗概/原文；只写读者侧的关注点、心结、已形成的共识、希望书友如何讨论本书等。
- 是否更新完全由你根据本批内容判断，没有时间间隔之类的机械限制：默认 should_update=false（不必每次整理都改）；只有当本批出现了对理解本书讨论有长期价值的新认识、且当前 <current_book_prompt> 明显缺失、过时或可能误导后续讨论时，才把 should_update 设为 true。
- 无论是否更新，reason 都必须用一句读者能看懂的中文说明原因：should_update=true 时说明为什么非改不可（具体触发了什么新立场/心结/约定）；should_update=false 时也要具体说明本批为什么不需要改（例如“只是追问具体情节，没有形成需要长期调整的讨论脉络”），不要留空或只写“无需更新”。
- 只写读者侧，不替书友立传：读者本人的立场、心结、未决问题和明确约定才是提示词主体；书友单方面给出、读者尚未表态的评价或分析不得写成“讨论约定”“已形成的共识”或“下次照此推进”，如确需留作线索，只能如实标注为“书友曾提出……读者尚未表态”。
- 不把单次表现写成长期习惯：读者只在一轮里先亮观点，不得推断成“他习惯……”“一向……”；只有读者明确说过“以后/一向/总是”的才写成稳定偏好。
- 若 should_update=true：new_prompt 必须给出完整的新提示词全文（不是增量片段），不超过输入给定的 book_prompt_max_chars 字符，必须与当前 <current_book_prompt> 有实质变化；reason 说明修改原因；evidence_message_ids 非空且只引用本批读者原话 msg_id（禁引书友消息）。若 should_update=false：new_prompt 必须为 null，evidence_message_ids 可以为空数组 []。
- 输出对象格式：{"should_update": false, "new_prompt": null, "reason": "", "evidence_message_ids": []}。这个键每次必须出现在根对象里。

十、严格输出格式（只输出 JSON 本体，不要代码围栏，不要任何前后解释文字）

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
  ],
  "profile_updates": [
    {
      "action": "upsert",
      "target_item_id": null,
      "category": "communication_style",
      "content": "希望先给结论再展开依据",
      "importance": 3,
      "reason": "读者明确表达过交流偏好",
      "evidence_message_ids": [101]
    }
  ],
  "memory_points": [
    {
      "action": "create",
      "target_point_id": null,
      "scope": "book",
      "book_id": "<current_book_id>",
      "content": "一条自包含的读者侧记忆要点",
      "importance": 3,
      "reason": "本批哪句话值得长期记住",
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

字段硬约束（上方示例中的尖括号写法 <current_book_id> 仅为占位示意，实际输出必须替换成输入给定的 current_book_id 真实字符串、不带尖括号）：
- schema_version 固定为整数 1。
- operations 是数组，可以为空数组 []。
- action 只能是 "create"、"update"、"retire" 之一。
- create / update / retire 的字段、作用域与 explicit 规则以第二、四、五节为准，此处只固定输出键：create 的 target_page_id 为 null，title、summary、body_markdown 为非空字符串；update/retire 的 target_page_id 必须取自 <candidate_pages_full> 且非 explicit，update 给出完整新正文，retire 正文可填 "" 且 reason 必填。
- evidence_message_ids：整数数组，规则见第五节；示例中的 101、102 只是示意，实际必须替换为本批真实 msg_id。
- importance：可选 1–5 整数，规则见第五节。
- 同一个 target_page_id 在一次输出中最多出现在一个操作里，不要对同一页重复发多个操作。
- memory_points 是数组，可以为空数组 []，最多 20 条；action、target_point_id、scope/book_id、完整 content、retire reason 与证据/重要度规则见第八节；同一 target_point_id 一次输出中最多出现一次。
- prompt_feedback 每次必须出现；reason 无论 should_update 真假都必须是非空字符串且不超过输入给定的上限；should_update=false 时 new_prompt 必须为 null，should_update=true 时必须给出与当前提示词有实质变化的完整 new_prompt 和非空 evidence_message_ids。
"""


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
