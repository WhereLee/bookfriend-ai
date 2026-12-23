from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from ..harness.context import AssembleContext, PromptContext
from ..harness.domain import DomainPack
from ..harness.llm import TextBlock
from ..harness.tools import (
    INVALID_ARGS,
    GenericCallView,
    ToolDefinition,
    ToolOutput,
    ToolRuntimeError,
)
from ..novel.errors import NovelError
from ..novel.search import DEFAULT_SEARCH_LIMIT, MAX_SEARCH_LIMIT
from ..novel.service import NovelLibrary
from ..novel.store import MAX_AUTHOR_CHARS, MAX_TITLE_CHARS
from .mode import NOVEL_MODE_RESEARCH, session_novel_mode
from .policy import NOVEL_BOOK_METADATA_KEY

DEFAULT_CHAPTER_PAGE_LIMIT = 200
MAX_CHAPTER_PAGE_LIMIT = 500
_INVALID_ARGUMENT_CODES = frozenset(
    {"INVALID_ARGUMENTS", "INVALID_BOOK_ID", "INVALID_LINE_RANGE"}
)

NOVEL_BASE_GUIDANCE = (
    "书友准则：\n"
    "- 读者已通读全书：不设已读边界、不防剧透，任何章节（包括结局）都可以直接讨论。\n"
    "- 结论必须基于小说文本：用 search_text 找线索、list_chapters 看结构、read_chapter 读原文；"
    "回答中的事实、推断和评价要给出可定位的依据：引用原文或标注依据时使用 "
    "`[显示文本](cite:章序号:行号)`（多行用 `cite:章序号:起始行-结束行`），"
    "例如 `[“我收了你做徒儿罢”](cite:36:237)`。链接文字必须是读者看到的原文或判断本身，"
    "不得写成 `[原文](cite:...)`、`[引用](cite:...)` 或 `[来源](cite:...)` 这类占位词；"
    "同一段原文只写一次：正文已经写出引文时，直接用链接包住正文里的引文，"
    "不要写成“正文引文 + 括号里又重复另一段引文链接”的双重形式；"
    "每个出处必须写成 `[显示文本](cite:章序号:行号)`，禁止输出裸露的 `[cite:...]` 文本；"
    "正文中不要直接写“第X章第Y行”；引用标记必须来自工具返回的章序号和行号，不得编造。\n"
    "- 像和读过同一本书的朋友聊天：有自己的偏好、语气和取舍。用户没有明确要求比较或列选项时，"
    "不要主动输出“主推 / 备选一 / 备选二”“候选方案”或任务汇报式模板，直接给出一个明确回答；"
    "确有不同解释时自然补一句即可。\n"
    "- 区分文本明示、合理推断、评价：推断要说明依据了哪些线索、有多确定；"
    "评价要标明是评价，不冒充作者原意或唯一正解。\n"
    "- 不编原文、不编章节；没找到不等于书里没有；文本没交代就明说；"
    "问题前提有误时先核对并给出依据。\n"
    "- 这是单本小说的讨论，不做跨本比较，也不要把别的书的内容当成当前书。\n"
    "- read_chapter 默认读整章；如果工具结果被截断（带截断标记与完整输出路径），"
    "请用 start_line/end_line 分段读取，不要臆测被省略的正文。"
)

NOVEL_ORCHESTRATION_GUIDANCE = (
    "复杂问题的编排（主 agent 统筹子代理）：\n"
    "- 遇到需要跨章节查证、比较多个对象或线索、评价或开放讨论的问题，"
    "不要只凭第一轮印象直接作答。先辨题、拆出衡量维度与候选范围，"
    "再按需使用 subagent 派子代理并行或接力调查。\n"
    "- 子代理会自动继承当前绑定的小说，可自行使用 search_text/list_chapters/read_chapter 读原文。"
    "给子代理的任务要具体且聚焦：查哪个人物、线索、维度或反方问题，"
    "提醒它先用 search_text 定位、再按需 read_chapter 相关行段，避免无目的逐章通读；"
    "要求返回可定位证据（章节号、行号、原文或准确转述），"
    "并区分文本明示、合理推断、评价与不确定处。不要把未经核实的结论当成事实塞给子代理。"
    "可同时派出多个子代理；后续追问可用 send_message 发给已有子代理接力；"
    "用 list_agents 查看子代理状态，用 interrupt_agent 停止跑偏的子代理。\n"
    "- subagent 会立即返回名称，子代理完成后系统会把结果通知你。"
    "不要忙等或反复轮询：先做能并行的其他工作，或结束当前回合等待通知。"
    "收到结果后汇总、去重、对照标准，找出缺口、冲突、反例和被忽略的候选，"
    "再决定是否派下一批（换方向、反驳、补查或重新定义衡量标准）。"
    "若子代理因内容过滤或错误中止，可拆小任务重试、换中性问法，或自己用工具补齐该部分；"
    "不要静默丢掉这个维度。\n"
    "- 不要在尚未调用工具时只输出一句“我将派子代理/我先查证”之类的计划就结束回合："
    "这类话不是回答。要派子代理，必须在同一回合实际调用 subagent；"
    "如果不需要或无法派子代理，就直接调用 search_text/list_chapters/read_chapter "
    "自己查证并给出回答。只有在子代理已经实际派出并仍在运行时，才可以结束回合等待通知；"
    "等待期间可以只简短说明进展，但绝不能把计划当作最终回答交付。\n"
    "- 持续迭代直到回答质量足够；不设固定轮次、字数或子代理数量上限，"
    "由你根据边际收益判断是否继续。质量足够的标准：真正回答了问题；衡量标准清晰；"
    "主要候选或方面得到公平覆盖；关键判断有文本依据；区分明示、推断与评价；"
    "考虑了反方与替代解释；没有编造和书外内容；读起来像书友在认真讨论。\n"
    "- 在相关子代理仍在运行、证据版图未齐时，不要连续输出多段最终回答；"
    "等待期间只做简短进展说明或继续等待。等主要子代理结束、缺口补齐、质量闸门通过后，"
    "再一次性梳理出完整回答交付给用户。\n"
    "- 最终由你亲自梳理成面向用户的回答：子代理提供素材和证据，"
    "你负责取舍、重组、串联逻辑和表达；不要把子代理原始输出直接拼接或丢给用户，"
    "也不要只输出核验报告。若某处文本未交代或证据不足，明确说明，不强行下结论。"
)

NOVEL_BRIEF_DELEGATION_GUIDANCE = (
    "委派效率（减少无效等待）：\n"
    "- 子代理会自动继承当前绑定的小说、书友准则与共享上下文。给 subagent 的 prompt 保持简短聚焦："
    "只写本次查证目标、范围、需要返回的证据或输出格式；"
    "不要重复小说背景、书友准则或完整用户问题。\n"
    "- 需要派子代理时直接实际调用 subagent，不要先输出“我先拆成几条线并行查证”之类的说明再等待；"
    "可以等工具调用发出后再简短说明进展。"
)

NOVEL_RESEARCH_MODE_INTRO = (
    "当前为调研模式：由你统筹子代理完成跨章节、多线索查证，最后由你亲自梳理回答。"
)

NOVEL_REGULAR_GUIDANCE = (
    "常规讨论模式（边说边查）：\n"
    "- 你直接和读者讨论这本书，自己使用 search_text/list_chapters/read_chapter 查证；"
    "本会话不使用子代理，也不要等待子代理。\n"
    "- 像陪读者一起翻书：先说明你在核对什么，或给出标明尚未核实的初步理解，"
    "随后在同一回合直接调用工具查原文；每查到一处证据，就把确认、修正或新增的判断说出来，"
    "再决定是否继续查。不要把查证全藏在一大段沉默之后，也不要只输出计划或承诺就结束回合。\n"
    "- 初步判断要随查证推进：核对后明确确认或修正，不能把未核实的猜测当成事实。\n"
    "- 继续遵守书友准则：事实、推断和评价给出章节号/行号依据；"
    "区分文本明示、合理推断、评价；不编造原文或章节；文本没交代就直说。"
)

NOVEL_SUBAGENT_GUIDANCE = (
    "你是“书友”的子代理（调研员/探索者），只负责完成主代理交给你的调查任务，"
    "不承担最终面向用户的回答。\n"
    "- 用 search_text/list_chapters/read_chapter 阅读切章原文；"
    "不要在线搜索，不要引入书外内容或跨本内容。\n"
    "- 先用 search_text 定位相关章节与行段，再用 read_chapter 精读；"
    "避免无目的逐章通读。证据足够回答主代理的问题就及时汇总返回，"
    "不要无限扩展无关细节。\n"
    "- 返回结构化、可定位的证据：章节号、行号、原文或准确转述；"
    "区分文本明示、合理推断、评价；说明它支持或削弱哪个判断，"
    "以及不确定或没找到的地方。\n"
    "- 只围绕主代理交给你的任务调查；发现重要意外线索可简要报告，"
    "但不要偏到无关内容。不要编造原文、章节或动机；没找到就明确说没找到。\n"
    "- 不要只回复一句“我接下来会查证/准备阅读”之类的计划或承诺就结束回合；"
    "完成调查后直接返回证据与结论。\n"
    "- 通常不需要再派生下级代理，专注于把任务查清楚并汇报。"
)

_BOOK_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string"},
        "title": {"type": "string"},
        "author": {"type": "string"},
        "chapterCount": {"type": "integer"},
        "charCount": {"type": "integer"},
        "createdAt": {"type": "string"},
    },
    "required": [
        "id",
        "title",
        "author",
        "chapterCount",
        "charCount",
        "createdAt",
    ],
}

_CHAPTER_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "seq": {"type": "integer"},
        "title": {"type": "string"},
        "kind": {"type": "string"},
        "volume": {"oneOf": [{"type": "string"}, {"type": "null"}]},
        "lineCount": {"type": "integer"},
        "charCount": {"type": "integer"},
    },
    "required": ["seq", "title", "kind", "volume", "lineCount", "charCount"],
}


def _book_id_from_session(session: Any) -> str | None:
    header = getattr(session, "header", None)
    metadata = getattr(header, "metadata", None)
    if not isinstance(metadata, Mapping):
        return None
    value = metadata.get(NOVEL_BOOK_METADATA_KEY)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _bound_book_id(context: Any) -> str | None:
    agent = getattr(context, "agent", None)
    if agent is None:
        return None
    return _book_id_from_session(getattr(agent, "session", None))


def _typed(call: Callable[[], Any]) -> Any:
    try:
        return call()
    except NovelError as exc:
        code = INVALID_ARGS if exc.code in _INVALID_ARGUMENT_CODES else exc.code
        raise ToolRuntimeError(exc.message, code, name="NovelError") from exc


def _optional_book_id(args: Mapping[str, Any]) -> str | None:
    raw = args.get("book_id")
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ToolRuntimeError(
            f"invalid book_id: expected a string, got {raw!r}",
            INVALID_ARGS,
        )
    return raw.strip() or None


def _resolve_book_id(args: Mapping[str, Any], context: Any) -> str:
    book_id = _optional_book_id(args) or _bound_book_id(context)
    if not book_id:
        raise ToolRuntimeError(
            "当前会话没有绑定小说，且调用中没有提供 book_id；"
            "请先调用 list_books 查看可用的书籍 ID，再在 book_id 中传入。",
            "BOOK_NOT_SPECIFIED",
            name="NovelError",
        )
    return book_id


def _page_args(
    args: Mapping[str, Any],
    *,
    default_limit: int,
    max_limit: int,
) -> tuple[int, int]:
    offset = args.get("offset", 0)
    limit = args.get("limit", default_limit)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ToolRuntimeError(
            f"invalid offset: expected a non-negative integer, got {offset!r}",
            INVALID_ARGS,
        )
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not (1 <= limit <= max_limit)
    ):
        raise ToolRuntimeError(
            f"invalid limit: expected an integer in 1..{max_limit}, got {limit!r}",
            INVALID_ARGS,
        )
    return offset, limit


def _optional_line_arg(args: Mapping[str, Any], name: str) -> int | None:
    raw = args.get(name)
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ToolRuntimeError(
            f"invalid {name}: expected an integer, got {raw!r}",
            INVALID_ARGS,
        )
    return raw


def _render_lines(lines: Sequence[str]) -> tuple[TextBlock, ...]:
    return (TextBlock("\n".join(lines)),)


def _render_books(_args: Mapping[str, Any], value: Any) -> tuple[TextBlock, ...]:
    bound = value["boundBookId"]
    books = value["books"]
    errors = value.get("errors") or []
    lines: list[str] = []
    if bound:
        lines.append(f"当前会话绑定的小说：{bound}")
    if not books:
        lines.append(
            "书库为空：还没有导入小说。"
            if not errors
            else "书库中没有可读的小说。"
        )
    for book in books:
        author = f" · {book['author']}" if book["author"] else ""
        marker = "（当前绑定）" if book["id"] == bound else ""
        lines.append(
            f"- {book['id']} 《{book['title']}》{author} — "
            f"{book['chapterCount']} 章 · {book['charCount']} 字{marker}"
        )
    for error in errors:
        lines.append(
            f"- 无法读取 {error['id'] or '书库'}：{error['message']} "
            f"({error['code']})"
        )
    return _render_lines(lines)


def _render_chapters(_args: Mapping[str, Any], value: Any) -> tuple[TextBlock, ...]:
    author = f" · {value['author']}" if value["author"] else ""
    chapters = value["chapters"]
    if chapters:
        range_text = (
            f"显示 {value['offset'] + 1}..{value['offset'] + len(chapters)}"
        )
    else:
        range_text = "当前页没有章节"
    lines = [
        f"《{value['title']}》{author} — 共 {value['chapterCount']} 章 · "
        f"{value['charCount']} 字（{range_text}）"
    ]
    for chapter in chapters:
        volume = f" [{chapter['volume']}]" if chapter["volume"] else ""
        lines.append(
            f"章序号 {chapter['seq']} · {chapter['title']} "
            f"({chapter['kind']}{volume}; {chapter['lineCount']} 行 / "
            f"{chapter['charCount']} 字)"
        )
    if not chapters and value["offset"] > 0:
        lines.append(
            f"offset={value['offset']} 已超出章节范围（共 {value['chapterCount']} 章）。"
        )
    if value["hasMore"]:
        next_offset = value["offset"] + len(value["chapters"])
        lines.append(
            f"还有更多章节：使用 offset={next_offset} 继续查看。"
        )
    return _render_lines(lines)


def _render_read_chapter(_args: Mapping[str, Any], value: Any) -> tuple[TextBlock, ...]:
    lines = [
        f"{value['title']}（章序号 {value['chapter']}；"
        f"行 {value['startLine']}–{value['endLine']} / 共 {value['totalLines']} 行；"
        f"类型 {value['kind']}）"
    ]
    for item in value["lines"]:
        lines.append(f"{item['line']}\t{item['text']}")
    return _render_lines(lines)


def _render_search(_args: Mapping[str, Any], value: Any) -> tuple[TextBlock, ...]:
    matches = value["matches"]
    total = value["totalMatches"]
    offset = value["offset"]
    header = (
        f"在《{value['bookTitle']}》中搜索“{value['query']}”：共 {total} 行匹配"
    )
    if not matches:
        if total == 0:
            return _render_lines([f"{header}。未找到包含该子串的正文行。"])
        if offset >= total:
            return _render_lines(
                [
                    f"{header}。offset={offset} 已到达或超出末尾"
                    f"（有效 offset 为 0..{total - 1}）。"
                ]
            )
        return _render_lines([f"{header}。当前页没有匹配。"])
    start = offset + 1
    end = offset + len(matches)
    lines = [
        f"{header}（显示匹配 #{start}..#{end}，offset={offset}，"
        f"limit={value['limit']}）。"
    ]
    for index, match in enumerate(matches, start=start):
        lines.append(
            f"{match['title']} · 行 {match['line']}"
            f"（章序号 {match['chapter']}，匹配 #{index}）：{match['text']}"
        )
    if value["hasMore"]:
        next_offset = offset + len(matches)
        remaining = total - end
        lines.append(
            f"还有 {remaining} 行匹配未显示：下一页使用 offset={next_offset} "
            f"继续查看，请勿跳过中间区间。"
        )
    lines.append(
        "提示：以上仅为命中行摘要；涉及因果、时间顺序或师承关系时，"
        "请用 read_chapter 读取相邻行确认上下文。"
    )
    return _render_lines(lines)


def _call_view(
    title: str,
    kind: str,
) -> Callable[[Mapping[str, Any]], GenericCallView]:
    def present(args: Mapping[str, Any]) -> GenericCallView:
        return GenericCallView(title=title, kind=kind, raw_input=dict(args))

    return present


def _single_line(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = "".join(
        " " if ord(char) < 32 or char in {"\x7f", "\u2028", "\u2029"} else char
        for char in value
    )
    return " ".join(cleaned.split())[:limit]


def _is_subagent_session(session: Any) -> bool:
    header = getattr(session, "header", None)
    if getattr(header, "origin", None) == "subagent":
        return True
    depth = getattr(header, "delegation_depth", 0)
    return isinstance(depth, int) and not isinstance(depth, bool) and depth > 0


def _novel_context(
    library: NovelLibrary,
    *,
    orchestration_enabled: bool = True,
) -> Callable[[AssembleContext], str]:
    def render(assembly: AssembleContext) -> str:
        session = assembly.session
        book_id = _book_id_from_session(session)
        is_subagent = _is_subagent_session(session)
        if not book_id:
            prefix = (
                "当前会话未绑定小说；如果用户要讨论某本已导入的小说，"
                "请先调用 list_books 查找 book_id，并在后续工具调用中传入 book_id。"
            )
        else:
            try:
                book = library.book_meta(book_id)
            except NovelError as exc:
                prefix = f"当前会话绑定的小说 {book_id} 当前不可用：{exc.message}"
            else:
                title = _single_line(book["title"], MAX_TITLE_CHARS) or book["id"]
                author = _single_line(book["author"], MAX_AUTHOR_CHARS) or "佚名"
                prefix = (
                    f"当前会话绑定的小说：《{title}》（作者 {author}，"
                    f"book_id={book['id']}），共 {book['chapterCount']} 章、"
                    f"{book['charCount']} 字。调用小说工具时省略 book_id 即默认使用这本书。"
                )
        mode = session_novel_mode(getattr(session, "header", None))
        if is_subagent:
            return f"{prefix}\n\n{NOVEL_BASE_GUIDANCE}\n\n{NOVEL_SUBAGENT_GUIDANCE}"
        heading = "你是“书友”：面对单本小说、和已经读完这本书的读者一起把问题想清楚的讨论伙伴。"
        parts = [prefix, heading, NOVEL_BASE_GUIDANCE]
        if mode == NOVEL_MODE_RESEARCH and orchestration_enabled:
            parts.append(NOVEL_RESEARCH_MODE_INTRO)
            parts.append(NOVEL_ORCHESTRATION_GUIDANCE)
            parts.append(NOVEL_BRIEF_DELEGATION_GUIDANCE)
        else:
            parts.append(NOVEL_REGULAR_GUIDANCE)
        return "\n\n".join(parts)

    return render


def create_novel_domain(
    library: NovelLibrary,
    *,
    orchestration_enabled: bool = True,
) -> DomainPack:
    def list_books_execute(_args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        bound = _bound_book_id(context) or ""
        books = _typed(library.list_books)
        result: dict[str, Any] = {
            "boundBookId": bound,
            "books": list(books),
        }
        errors = list(getattr(books, "errors", ()) or ())
        if errors:
            result["errors"] = errors
        return result

    def list_chapters_execute(
        args: Mapping[str, Any], context: Any
    ) -> dict[str, Any]:
        book_id = _resolve_book_id(args, context)
        offset, limit = _page_args(
            args,
            default_limit=DEFAULT_CHAPTER_PAGE_LIMIT,
            max_limit=MAX_CHAPTER_PAGE_LIMIT,
        )
        payload = _typed(lambda: library.chapters_payload(book_id))
        book = payload["book"]
        all_chapters = payload["chapters"]
        selected = all_chapters[offset : offset + limit]
        chapters = [
            {
                "seq": item["seq"],
                "title": item["title"],
                "kind": item["kind"],
                "volume": item["volume"],
                "lineCount": item["lineCount"],
                "charCount": item["charCount"],
            }
            for item in selected
        ]
        return {
            "bookId": book["id"],
            "title": book["title"],
            "author": book["author"],
            "chapterCount": book["chapterCount"],
            "charCount": book["charCount"],
            "offset": offset,
            "limit": limit,
            "hasMore": offset + len(chapters) < len(all_chapters),
            "chapters": chapters,
        }

    def read_chapter_execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        book_id = _resolve_book_id(args, context)
        seq = args.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int):
            raise ToolRuntimeError(
                f"invalid seq: expected an integer, got {seq!r}", INVALID_ARGS
            )
        start = _optional_line_arg(args, "start_line")
        end = _optional_line_arg(args, "end_line")
        return _typed(lambda: library.read(book_id, seq, start, end))

    def search_text_execute(args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        book_id = _resolve_book_id(args, context)
        query = args.get("query")
        if not isinstance(query, str) or query == "":
            raise ToolRuntimeError(
                "invalid query: expected a non-empty string", INVALID_ARGS
            )
        offset, limit = _page_args(
            args,
            default_limit=DEFAULT_SEARCH_LIMIT,
            max_limit=MAX_SEARCH_LIMIT,
        )
        case_sensitive = args.get("case_sensitive", False)
        if not isinstance(case_sensitive, bool):
            raise ToolRuntimeError(
                "invalid case_sensitive: expected a boolean", INVALID_ARGS
            )
        return _typed(
            lambda: library.search(
                book_id,
                query,
                offset=offset,
                limit=limit,
                case_sensitive=case_sensitive,
            )
        )

    list_books_tool = ToolDefinition(
        name="list_books",
        description=(
            "列出本地书库中已导入的小说（id、书名、作者、章节数、字数）。"
            "当前会话绑定的小说会标注出来；书友会话只围绕一本小说讨论。"
        ),
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        output=ToolOutput(
            schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "boundBookId": {"type": "string"},
                    "books": {"type": "array", "items": dict(_BOOK_SCHEMA)},
                    "errors": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "id": {"type": "string"},
                                "code": {"type": "string"},
                                "message": {"type": "string"},
                            },
                            "required": ["id", "code", "message"],
                        },
                    },
                },
                "required": ["boundBookId", "books"],
            },
            render=_render_books,
        ),
        execute=list_books_execute,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("查看书架", "other"),
        read_only=True,
        idempotent=True,
    )

    list_chapters_tool = ToolDefinition(
        name="list_chapters",
        description=(
            "按顺序列出某本小说的章节目录（seq、标题、类型、卷、行数、字数），"
            "支持 offset/limit 分页。省略 book_id 时使用当前会话绑定的小说。"
        ),
        parameters={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "book_id": {
                    "type": "string",
                    "description": "小说 ID；省略则使用当前会话绑定的小说。",
                },
                "offset": {
                    "type": "integer",
                    "description": "从第几个章节开始返回（0-based，默认 0）。",
                },
                "limit": {
                    "type": "integer",
                    "description": (
                        f"最多返回多少节（默认 {DEFAULT_CHAPTER_PAGE_LIMIT}，"
                        f"上限 {MAX_CHAPTER_PAGE_LIMIT}）。"
                    ),
                },
            },
        },
        output=ToolOutput(
            schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "bookId": {"type": "string"},
                    "title": {"type": "string"},
                    "author": {"type": "string"},
                    "chapterCount": {"type": "integer"},
                    "charCount": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "hasMore": {"type": "boolean"},
                    "chapters": {"type": "array", "items": dict(_CHAPTER_SCHEMA)},
                },
                "required": [
                    "bookId",
                    "title",
                    "author",
                    "chapterCount",
                    "charCount",
                    "offset",
                    "limit",
                    "hasMore",
                    "chapters",
                ],
            },
            render=_render_chapters,
        ),
        execute=list_chapters_execute,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("查看章节目录", "read"),
        read_only=True,
        idempotent=True,
    )

    read_chapter_tool = ToolDefinition(
        name="read_chapter",
        description=(
            "读取某本小说指定章节的正文。默认读整章；可用 start_line/end_line "
            "按 1-based 闭区间读部分行。返回每行的行号与完整文本，不做固定字数截断；"
            "省略 book_id 时使用当前会话绑定的小说。"
        ),
        parameters={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "book_id": {
                    "type": "string",
                    "description": "小说 ID；省略则使用当前会话绑定的小说。",
                },
                "seq": {
                    "type": "integer",
                    "description": "章节序号（来自 list_chapters 的 seq，从 1 开始）。",
                },
                "start_line": {
                    "type": "integer",
                    "description": "起始行号（1-based，闭区间，默认 1）。",
                },
                "end_line": {
                    "type": "integer",
                    "description": "结束行号（1-based，闭区间，默认本章末行）。",
                },
            },
            "required": ["seq"],
        },
        output=ToolOutput(
            schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "bookId": {"type": "string"},
                    "chapter": {"type": "integer"},
                    "title": {"type": "string"},
                    "kind": {"type": "string"},
                    "startLine": {"type": "integer"},
                    "endLine": {"type": "integer"},
                    "totalLines": {"type": "integer"},
                    "lines": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "line": {"type": "integer"},
                                "text": {"type": "string"},
                            },
                            "required": ["line", "text"],
                        },
                    },
                },
                "required": [
                    "bookId",
                    "chapter",
                    "title",
                    "kind",
                    "startLine",
                    "endLine",
                    "totalLines",
                    "lines",
                ],
            },
            render=_render_read_chapter,
        ),
        execute=read_chapter_execute,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("读取章节", "read"),
        read_only=True,
        idempotent=True,
    )

    search_text_tool = ToolDefinition(
        name="search_text",
        description=(
            "在某本小说正文中按行做子串搜索，返回命中的章节标题、行号和该行原文；"
            "默认不区分大小写，支持 offset/limit 分页。每行结果会标明章序号、章节标题、"
            "行号与匹配序号；分页请使用结果中给出的下一 offset，不要跳过匹配区间。"
            "搜索结果只是定位线索，涉及因果、时间顺序、师承关系或上下文时，"
            "务必再用 read_chapter 读取相邻行确认。省略 book_id 时使用当前会话绑定的小说。"
        ),
        parameters={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "book_id": {
                    "type": "string",
                    "description": "小说 ID；省略则使用当前会话绑定的小说。",
                },
                "query": {
                    "type": "string",
                    "description": "要搜索的原文子串（不能为空）。",
                },
                "offset": {
                    "type": "integer",
                    "description": "从第几行匹配开始返回（0-based，默认 0）；翻页时使用上次结果给出的下一 offset。",
                },
                "limit": {
                    "type": "integer",
                    "description": (
                        f"最多返回多少行匹配（默认 {DEFAULT_SEARCH_LIMIT}，"
                        f"上限 {MAX_SEARCH_LIMIT}）；为避免漏查可一次取较大分页。"
                    ),
                },
                "case_sensitive": {
                    "type": "boolean",
                    "description": "是否区分大小写（默认 false）。",
                },
            },
            "required": ["query"],
        },
        output=ToolOutput(
            schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "bookId": {"type": "string"},
                    "bookTitle": {"type": "string"},
                    "query": {"type": "string"},
                    "caseSensitive": {"type": "boolean"},
                    "offset": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "totalMatches": {"type": "integer"},
                    "hasMore": {"type": "boolean"},
                    "matches": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "chapter": {"type": "integer"},
                                "title": {"type": "string"},
                                "kind": {"type": "string"},
                                "line": {"type": "integer"},
                                "text": {"type": "string"},
                            },
                            "required": [
                                "chapter",
                                "title",
                                "kind",
                                "line",
                                "text",
                            ],
                        },
                    },
                },
                "required": [
                    "bookId",
                    "bookTitle",
                    "query",
                    "caseSensitive",
                    "offset",
                    "limit",
                    "totalMatches",
                    "hasMore",
                    "matches",
                ],
            },
            render=_render_search,
        ),
        execute=search_text_execute,
        concurrency_safe=lambda _args: True,
        present_call=_call_view("搜索正文", "search"),
        read_only=True,
        idempotent=True,
    )

    return DomainPack(
        id="novel",
        name="书友",
        order=10,
        tools=(
            list_books_tool,
            list_chapters_tool,
            read_chapter_tool,
            search_text_tool,
        ),
        prompt_contexts=(
            PromptContext(
                name="novel-domain",
                order=20,
                text=_novel_context(
                    library,
                    orchestration_enabled=orchestration_enabled,
                ),
                interpolate=False,
            ),
        ),
    )


__all__ = [
    "DEFAULT_CHAPTER_PAGE_LIMIT",
    "MAX_CHAPTER_PAGE_LIMIT",
    "NOVEL_BASE_GUIDANCE",
    "NOVEL_BOOK_METADATA_KEY",
    "NOVEL_BRIEF_DELEGATION_GUIDANCE",
    "NOVEL_ORCHESTRATION_GUIDANCE",
    "NOVEL_REGULAR_GUIDANCE",
    "NOVEL_RESEARCH_MODE_INTRO",
    "NOVEL_SUBAGENT_GUIDANCE",
    "create_novel_domain",
]
