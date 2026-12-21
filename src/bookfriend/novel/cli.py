from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence

from .errors import EXIT_OK, NovelError
from .learning import CHAPTER_FORMAT_PROMPT
from .store import (
    chapters_payload,
    import_book,
    list_books,
    list_rules,
    load_book,
    read,
    remove_rule,
)


class _UsageError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise _UsageError(message)


def _add_common(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    if suppress:
        parser.add_argument(
            "--data-dir",
            default=argparse.SUPPRESS,
            metavar="DIR",
            help="数据目录（默认 data）",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help="输出机器可读 JSON",
        )
    else:
        parser.add_argument(
            "--data-dir",
            default=None,
            metavar="DIR",
            help="数据目录（默认 data）",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            default=False,
            help="输出机器可读 JSON",
        )


def build_parser() -> _ArgumentParser:
    parser = _ArgumentParser(
        prog="python -m bookfriend.novel",
        description="书友：TXT 小说导入、章节识别、全局规则库与读取。",
    )
    _add_common(parser, suppress=False)
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    import_parser = subparsers.add_parser("import", help="导入一本 TXT 小说")
    import_parser.add_argument("file", metavar="FILE", help="TXT 源文件路径")
    import_parser.add_argument("--title", default=None, help="书名（默认源文件名）")
    import_parser.add_argument("--author", default=None, help="作者（默认空）")
    import_parser.add_argument("--encoding", default=None, help="显式指定源文件编码")
    import_parser.add_argument(
        "--chapter-sample",
        dest="chapter_sample",
        action="append",
        default=None,
        metavar="SAMPLE",
        help="第一章标题行样例（可重复；不交互）",
    )
    _add_common(import_parser, suppress=True)

    books_parser = subparsers.add_parser("books", help="列出书库中的书")
    _add_common(books_parser, suppress=True)

    chapters_parser = subparsers.add_parser("chapters", help="列出某本书的章节")
    chapters_parser.add_argument("book_id", metavar="BOOK_ID")
    _add_common(chapters_parser, suppress=True)

    read_parser = subparsers.add_parser("read", help="读取章节正文")
    read_parser.add_argument("book_id", metavar="BOOK_ID")
    read_parser.add_argument("seq", type=int, metavar="SEQ", help="章节序号（从 1 开始）")
    read_parser.add_argument("--start-line", type=int, default=None, metavar="N")
    read_parser.add_argument("--end-line", type=int, default=None, metavar="M")
    _add_common(read_parser, suppress=True)

    rules_parser = subparsers.add_parser("rules", help="查看或移除全局用户规则")
    _add_common(rules_parser, suppress=True)
    rules_subparsers = rules_parser.add_subparsers(
        dest="rules_command", required=True, metavar="ACTION"
    )
    rules_list_parser = rules_subparsers.add_parser("list", help="列出内置与用户规则")
    _add_common(rules_list_parser, suppress=True)
    rules_remove_parser = rules_subparsers.add_parser("remove", help="移除一条用户规则")
    rules_remove_parser.add_argument("rule_id", metavar="RULE_ID")
    _add_common(rules_remove_parser, suppress=True)

    return parser


def _render_import(payload: dict[str, Any], data_dir: str) -> str:
    book = payload["book"]
    lines = [
        f"已导入《{book['title']}》（{book['id']}）："
        f"{book['chapterCount']} 个章节，{book['charCount']} 字符。"
    ]
    rule = payload.get("learnedRule")
    if isinstance(rule, dict):
        lines.append(
            f"已学习并应用用户规则 {rule['id']}：{rule['pattern']}"
            f"（样例：{rule['sample']}）"
        )
    else:
        try:
            meta = load_book(book["id"], data_dir)
        except NovelError:
            meta = None
        if meta is not None:
            user_used = [
                rule_id
                for rule_id in meta.get("rulesUsed", [])
                if isinstance(rule_id, str) and not rule_id.startswith("builtin:")
            ]
            if user_used:
                lines.append("使用了已有用户规则：" + "、".join(user_used) + "。")
            else:
                lines.append("使用内置规则识别章节。")
    return "\n".join(lines)


def _render_books(payload: dict[str, Any]) -> str:
    books = payload["books"]
    if not books:
        return "书库为空。"
    lines = []
    for book in books:
        lines.append(
            f"{book['id']}\t《{book['title']}》\t作者：{book['author'] or '未知'}"
            f"\t{book['chapterCount']} 章\t{book['charCount']} 字"
        )
    return "\n".join(lines)


def _render_chapters(payload: dict[str, Any]) -> str:
    book = payload["book"]
    lines = [
        f"《{book['title']}》（{book['id']}）："
        f"{book['chapterCount']} 个章节，{book['charCount']} 字符。"
    ]
    for chapter in payload["chapters"]:
        volume = f"\t卷：{chapter['volume']}" if chapter.get("volume") else ""
        lines.append(
            f"{chapter['seq']:>4}. {chapter['title']}\t[{chapter['kind']}]"
            f"\t{chapter['lineCount']} 行/{chapter['charCount']} 字{volume}"
        )
    return "\n".join(lines)


def _render_read(payload: dict[str, Any]) -> str:
    lines = [
        f"{payload['title']}（章节 {payload['chapter']}，共 {payload['totalLines']} 行，"
        f"显示第 {payload['startLine']}–{payload['endLine']} 行）"
    ]
    for item in payload["lines"]:
        lines.append(f"{item['line']:>5}\t{item['text']}")
    return "\n".join(lines)


def _render_rules(payload: dict[str, Any]) -> str:
    lines = []
    for rule in payload["rules"]:
        extra = f"\t样例：{rule['sample']}" if rule.get("sample") else ""
        flags = f" /{rule['flags']}" if rule.get("flags") else ""
        lines.append(
            f"{rule['id']}\t[{rule['kind']}]\t{rule['source']}"
            f"\t{rule['pattern']}{flags}{extra}"
        )
    return "\n".join(lines)


def _render_removed(payload: dict[str, Any]) -> str:
    removed = payload["removed"]
    return f"已移除用户规则 {removed['id']}（样例：{removed.get('sample') or '无'}）。"


def _interactive_import(args: argparse.Namespace, data_dir: str) -> dict[str, Any]:
    while True:
        print(CHAPTER_FORMAT_PROMPT, file=sys.stderr, flush=True)
        try:
            raw_line = sys.stdin.readline()
        except KeyboardInterrupt as exc:
            raise NovelError("CANCELLED", "已取消导入（未输入样例）。") from exc
        if raw_line == "":
            raise NovelError("CANCELLED", "已取消导入（未输入样例）。")
        sample = raw_line.strip()
        if not sample:
            raise NovelError("CANCELLED", "已取消导入（未输入样例）。")
        try:
            return import_book(
                args.file,
                data_dir=data_dir,
                title=args.title,
                author=args.author,
                encoding=args.encoding,
                samples=[sample],
            )
        except NovelError as exc:
            if exc.code in ("SAMPLE_INVALID", "CHAPTER_FORMAT_FAILED"):
                print(f"该样例无法使用：{exc.message}", file=sys.stderr, flush=True)
                continue
            raise


def _import_command(
    args: argparse.Namespace, data_dir: str, json_mode: bool
) -> dict[str, Any]:
    samples = getattr(args, "chapter_sample", None)
    if samples:
        return import_book(
            args.file,
            data_dir=data_dir,
            title=args.title,
            author=args.author,
            encoding=args.encoding,
            samples=samples,
        )
    if json_mode:
        return import_book(
            args.file,
            data_dir=data_dir,
            title=args.title,
            author=args.author,
            encoding=args.encoding,
        )
    try:
        return import_book(
            args.file,
            data_dir=data_dir,
            title=args.title,
            author=args.author,
            encoding=args.encoding,
        )
    except NovelError as exc:
        if exc.code != "NEEDS_CHAPTER_FORMAT":
            raise
    return _interactive_import(args, data_dir)


def _dispatch(
    args: argparse.Namespace, data_dir: str, json_mode: bool
) -> tuple[dict[str, Any], str]:
    command = args.command
    if command == "import":
        payload = _import_command(args, data_dir, json_mode)
        return payload, _render_import(payload, data_dir)
    if command == "books":
        payload = {"books": list_books(data_dir)}
        return payload, _render_books(payload)
    if command == "chapters":
        payload = chapters_payload(args.book_id, data_dir)
        return payload, _render_chapters(payload)
    if command == "read":
        payload = read(
            args.book_id,
            args.seq,
            start_line=args.start_line,
            end_line=args.end_line,
            data_dir=data_dir,
        )
        return payload, _render_read(payload)
    if command == "rules":
        if args.rules_command == "list":
            payload = {"rules": list_rules(data_dir)}
            return payload, _render_rules(payload)
        if args.rules_command == "remove":
            payload = {"removed": remove_rule(args.rule_id, data_dir)}
            return payload, _render_removed(payload)
    raise NovelError("INVALID_ARGUMENTS", f"未知命令：{command!r}")


def _emit_json(payload: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    stream = sys.stdout
    buffer = getattr(stream, "buffer", None)
    if buffer is not None:
        try:
            flush = getattr(stream, "flush", None)
            if callable(flush):
                flush()
            buffer.write((text + "\n").encode("utf-8"))
            buffer.flush()
            return
        except (AttributeError, OSError, TypeError, ValueError):
            pass
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, TypeError, ValueError):
            pass
    try:
        stream.write(text + "\n")
        flush = getattr(stream, "flush", None)
        if callable(flush):
            flush()
        return
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    stream.write(json.dumps(payload, ensure_ascii=True) + "\n")
    flush = getattr(stream, "flush", None)
    if callable(flush):
        flush()


def _emit_error(error: NovelError, json_mode: bool) -> int:
    if json_mode:
        _emit_json(error.to_error_dict())
    else:
        print(f"错误[{error.code}]：{error.message}", file=sys.stderr)
    return error.exit_code


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    json_requested = "--json" in raw
    parser = build_parser()
    try:
        args = parser.parse_args(raw)
    except _UsageError as exc:
        return _emit_error(NovelError("INVALID_ARGUMENTS", exc.message), json_requested)
    json_mode = bool(getattr(args, "json", False))
    data_dir = str(getattr(args, "data_dir", None) or "data")
    try:
        payload, human = _dispatch(args, data_dir, json_mode)
    except NovelError as exc:
        return _emit_error(exc, json_mode)
    if json_mode:
        _emit_json(payload)
    elif human:
        print(human)
    return EXIT_OK


__all__ = ["build_parser", "main"]
