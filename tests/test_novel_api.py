from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from bookfriend.local.server import create_app
from support.local import make_novel_runtime

BASE = "http://127.0.0.1:8000"
UT8_BOOK = "第一回 初遇\n甲行\n乙行\n第二回 重逢\n丙行\n"
CUSTOM_BOOK = "【第一话】初遇\n初遇正文\n【第二话】重逢\n重逢正文\n"


def _client(tmp_path: Path, **overrides):
    runtime, _adapter, feature = make_novel_runtime(tmp_path / "data", **overrides)
    client = TestClient(create_app(runtime, features=(feature,)), base_url=BASE)
    return runtime, client


def _close(runtime, client) -> None:
    client.close()
    runtime.close()


def _json(response) -> dict:
    assert response.headers["content-type"].startswith("application/json"), (
        response.headers
    )
    return json.loads(response.content.decode("utf-8"))


def _err(response, status: int, code: str | None = None, *, prompt_zh: bool = False):
    assert response.status_code == status, (
        response.status_code,
        response.content[:300],
    )
    assert response.headers["content-type"].startswith("application/json"), (
        response.headers
    )
    raw = response.content.decode("utf-8")
    assert "Traceback" not in raw
    data = json.loads(raw)
    error = data.get("error")
    assert isinstance(error, dict), data
    assert isinstance(error.get("code"), str) and error["code"], error
    assert isinstance(error.get("message"), str) and error["message"], error
    assert isinstance(error.get("retryable"), bool), error
    assert data.get("detail") == error["message"], data
    assert set(data) == {"detail", "error"}, data
    if code is not None:
        assert error["code"] == code, error
    if prompt_zh:
        prompt = error.get("prompt", "")
        assert "第一章" in prompt and "标题" in prompt, error
    else:
        assert "prompt" not in error, error
    return data, error


def _upload(
    client,
    raw: bytes,
    filename: str | None = "book.txt",
    *,
    headers: dict[str, str] | None = None,
    **params: str,
):
    query = dict(params)
    if filename is not None:
        query["filename"] = filename
    merged = {"content-type": "application/octet-stream", "accept": "application/json"}
    if headers:
        merged.update(headers)
    return client.post("/api/novel/import", params=query, content=raw, headers=merged)


def _ok_import(client, raw: bytes, filename: str = "book.txt", **params: str) -> dict:
    response = _upload(client, raw, filename, **params)
    assert response.status_code == 200, (response.status_code, response.content[:300])
    return _json(response)


def _no_truncated(value) -> None:
    if isinstance(value, dict):
        assert "truncated" not in value, value
        for item in value.values():
            _no_truncated(item)
    elif isinstance(value, list):
        for item in value:
            _no_truncated(item)


def test_api_import_books_chapters_read_contract(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        assert _json(client.get("/api/novel/books")) == {"books": []}
        response = _upload(
            client,
            UT8_BOOK.encode("utf-8"),
            "天龙八部（节选）.txt",
            author="金庸",
        )
        assert response.status_code == 200, response.content[:300]
        data = _json(response)
        assert data["learnedRule"] is None
        book = data["book"]
        assert book["title"] == "天龙八部（节选）" and book["author"] == "金庸"
        assert book["chapterCount"] == 2 and book["charCount"] == 6
        book_id = book["id"]

        books = _json(client.get("/api/novel/books"))["books"]
        assert [item["id"] for item in books] == [book_id]
        assert books[0]["title"] == "天龙八部（节选）" and books[0]["author"] == "金庸"

        chapters = _json(client.get(f"/api/novel/books/{book_id}/chapters"))
        assert chapters["book"]["sourceName"] == "天龙八部（节选）.txt"
        assert [item["title"] for item in chapters["chapters"]] == [
            "第一回 初遇",
            "第二回 重逢",
        ]
        assert [item["seq"] for item in chapters["chapters"]] == [1, 2]
        assert [item["kind"] for item in chapters["chapters"]] == ["chapter", "chapter"]
        assert [item["lineCount"] for item in chapters["chapters"]] == [2, 1]

        full_response = client.get(f"/api/novel/books/{book_id}/chapters/1")
        full = _json(full_response)
        assert "truncated" not in full_response.text.lower()
        assert (full["startLine"], full["endLine"], full["totalLines"]) == (1, 2, 2)
        assert full["lines"] == [
            {"line": 1, "text": "甲行"},
            {"line": 2, "text": "乙行"},
        ]
        assert full["title"] == "第一回 初遇" and full["chapter"] == 1

        ranged = _json(
            client.get(
                f"/api/novel/books/{book_id}/chapters/1",
                params={"startLine": 2, "endLine": 2},
            )
        )
        assert (ranged["startLine"], ranged["endLine"], ranged["totalLines"]) == (
            2,
            2,
            2,
        )
        assert ranged["lines"] == [{"line": 2, "text": "乙行"}]
        _no_truncated(ranged)
    finally:
        _close(runtime, client)


def test_api_import_errors_and_no_side_effects(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        raw = CUSTOM_BOOK.encode("utf-8")
        _err(_upload(client, raw, None), 400, "INVALID_ARGUMENTS")
        _err(_upload(client, raw, "  "), 400, "INVALID_ARGUMENTS")
        _err(
            _upload(client, raw, "custom.txt"),
            422,
            "NEEDS_CHAPTER_FORMAT",
            prompt_zh=True,
        )
        _err(_upload(client, b"\xff\xff\xff", "bad.txt"), 422, "ENCODING_ERROR")
        _err(_upload(client, b"", "empty.txt"), 422, "EMPTY_FILE")
        _err(_upload(client, raw, "custom.txt", sample="初遇"), 422, "SAMPLE_INVALID")
        _err(
            _upload(client, raw, "custom.txt", sample="第1节 归来"),
            422,
            "CHAPTER_FORMAT_FAILED",
        )
        assert _json(client.get("/api/novel/books")) == {"books": []}
        rules = _json(client.get("/api/novel/rules"))["rules"]
        assert rules and all(item["source"] == "builtin" for item in rules)
        assert not (tmp_path / "data" / "novel" / "rules.json").exists()

        data = _ok_import(
            client,
            "第一章 初遇\n甲\n第二章 重逢\n乙\n".encode("utf-8"),
            "plain.txt",
            title="  ",
            author=" ",
            encoding=" ",
        )
        assert data["book"]["title"] == "plain" and data["book"]["author"] == ""
        assert (
            _json(client.get(f"/api/novel/books/{data['book']['id']}/chapters"))[
                "book"
            ]["encoding"].lower()
            == "utf-8"
        )
    finally:
        _close(runtime, client)


def test_api_custom_sample_global_rule_second_book_and_rule_delete(
    tmp_path: Path,
) -> None:
    runtime, client = _client(tmp_path)
    try:
        first = CUSTOM_BOOK.encode("utf-8")
        _err(
            _upload(client, first, "first.txt"),
            422,
            "NEEDS_CHAPTER_FORMAT",
            prompt_zh=True,
        )
        response = _upload(client, first, "first.txt", sample="【第一话】初遇")
        assert response.status_code == 200, response.content[:300]
        data = _json(response)
        learned = data["learnedRule"]
        assert learned["source"] == "user" and learned["sample"] == "【第一话】初遇"
        assert data["book"]["chapterCount"] == 2
        rules = _json(client.get("/api/novel/rules"))["rules"]
        user = [item for item in rules if item["source"] == "user"]
        assert [item["id"] for item in user] == [learned["id"]]
        assert user[0]["sample"] == "【第一话】初遇"
        builtin = [item for item in rules if item["source"] == "builtin"]
        assert builtin

        second = "【第一话】启程\n启程正文\n【第二话】风雨\n风雨正文\n".encode("utf-8")
        second_data = _ok_import(client, second, "second.txt")
        assert second_data["learnedRule"] is None
        assert second_data["book"]["chapterCount"] == 2
        assert len(_json(client.get("/api/novel/books"))["books"]) == 2

        removed = _json(client.delete(f"/api/novel/rules/{learned['id']}"))
        assert removed["removed"]["id"] == learned["id"]
        assert removed["removed"]["source"] == "user"
        user_after = [
            item
            for item in _json(client.get("/api/novel/rules"))["rules"]
            if item["source"] == "user"
        ]
        assert user_after == []
        third = "【第一话】启程\n启程正文\n【第二话】风雨\n风雨正文\n".encode("utf-8")
        _err(
            _upload(client, third, "third.txt"),
            422,
            "NEEDS_CHAPTER_FORMAT",
            prompt_zh=True,
        )
        _err(client.delete(f"/api/novel/rules/{builtin[0]['id']}"), 400, "BUILTIN_RULE")
        _err(client.delete("/api/novel/rules/missing-rule"), 404, "RULE_NOT_FOUND")
    finally:
        _close(runtime, client)


def test_api_large_chapter_full_read_and_bounds(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        line_count = 1050
        body = [
            f"第{index:04d}行 " + "长篇正文内容" * 10 + f"尾{index:04d}"
            for index in range(1, line_count + 1)
        ]
        text = "第一章 长章\n" + "\n".join(body) + "\n第二章 短章\n短章正文\n"
        data = _ok_import(client, text.encode("utf-8"), "large.txt")
        book_id = data["book"]["id"]
        assert data["book"]["chapterCount"] == 2
        response = client.get(f"/api/novel/books/{book_id}/chapters/1")
        assert response.status_code == 200
        assert "truncated" not in response.text.lower()
        full = _json(response)
        assert full["totalLines"] == line_count and len(full["lines"]) == line_count
        assert [item["text"] for item in full["lines"]] == body
        _no_truncated(full)
        ranged = _json(
            client.get(
                f"/api/novel/books/{book_id}/chapters/1",
                params={"startLine": 1041, "endLine": 1050},
            )
        )
        assert (ranged["startLine"], ranged["endLine"]) == (1041, 1050)
        assert [item["line"] for item in ranged["lines"]] == list(range(1041, 1051))
        assert [item["text"] for item in ranged["lines"]] == body[1040:1050]

        for params in (
            {"startLine": 0},
            {"startLine": 2, "endLine": 1},
            {"endLine": 1051},
            {"startLine": 1051},
        ):
            _err(
                client.get(f"/api/novel/books/{book_id}/chapters/1", params=params),
                400,
                "INVALID_LINE_RANGE",
            )
        _err(
            client.get(f"/api/novel/books/{book_id}/chapters/99"),
            404,
            "CHAPTER_NOT_FOUND",
        )
        _err(
            client.get("/api/novel/books/missing-book/chapters"),
            404,
            "BOOK_NOT_FOUND",
        )
        _err(
            client.get("/api/novel/books/missing-book/chapters/1"),
            404,
            "BOOK_NOT_FOUND",
        )
        _err(client.get("/api/novel/books/Bad%20Name/chapters"), 400, "INVALID_BOOK_ID")
    finally:
        _close(runtime, client)


def test_api_delete_book_keeps_rules_and_vice_versa(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        book_a = _ok_import(
            client,
            "第一章 初遇\n甲\n第二章 重逢\n乙\n".encode("utf-8"),
            "a.txt",
            title="Book A",
        )["book"]
        custom = _upload(
            client,
            CUSTOM_BOOK.encode("utf-8"),
            "b.txt",
            title="Book B",
            sample="【第一话】初遇",
        )
        assert custom.status_code == 200, custom.content[:300]
        book_b = _json(custom)["book"]
        rule_id = next(
            item["id"]
            for item in _json(client.get("/api/novel/rules"))["rules"]
            if item["source"] == "user"
        )
        removed = _json(client.delete(f"/api/novel/books/{book_a['id']}"))
        assert removed == {"removed": {"id": book_a["id"], "title": "Book A"}}
        assert [
            item["id"] for item in _json(client.get("/api/novel/books"))["books"]
        ] == [book_b["id"]]
        _err(
            client.get(f"/api/novel/books/{book_a['id']}/chapters"),
            404,
            "BOOK_NOT_FOUND",
        )
        assert any(
            item["id"] == rule_id
            for item in _json(client.get("/api/novel/rules"))["rules"]
        )
        _err(client.delete("/api/novel/books/Bad%20Name"), 400, "INVALID_BOOK_ID")
        _err(client.delete("/api/novel/books/missing-book"), 404, "BOOK_NOT_FOUND")
        _err(client.delete("/api/novel/books/Bad%20Name"), 400, "INVALID_BOOK_ID")
        assert (
            _json(client.delete(f"/api/novel/books/{book_b['id']}"))["removed"]["id"]
            == book_b["id"]
        )
        assert _json(client.get("/api/novel/books")) == {"books": []}
        assert any(
            item["id"] == rule_id
            for item in _json(client.get("/api/novel/rules"))["rules"]
        )
        assert (
            _json(client.delete(f"/api/novel/rules/{rule_id}"))["removed"]["id"]
            == rule_id
        )
        assert all(
            item["source"] == "builtin"
            for item in _json(client.get("/api/novel/rules"))["rules"]
        )
        _err(client.delete(f"/api/novel/books/{book_b['id']}"), 404, "BOOK_NOT_FOUND")
    finally:
        _close(runtime, client)


def test_api_upload_limit_override_and_normal_body_limit(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path, max_body_bytes=8 * 1024 * 1024)
    try:
        body = ("第一章 长章\n" + "长" * 3_000_000 + "\n第二章 短章\n短\n").encode(
            "utf-8"
        )
        assert 8 * 1024 * 1024 < len(body) <= 32 * 1024 * 1024
        response = _upload(client, body, "big.txt")
        assert response.status_code == 200, response.content[:300]
        data = _json(response)
        assert data["book"]["chapterCount"] == 2
        assert data["book"]["charCount"] == 3_000_001
        assert len(_json(client.get("/api/novel/books"))["books"]) == 1

        big_session = json.dumps({"text": "x" * 9_000_000}).encode("utf-8")
        rejected = client.post(
            "/api/sessions",
            content=big_session,
            headers={"content-type": "application/json"},
        )
        _err(rejected, 413, "REQUEST_TOO_LARGE")
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/sessions").json() == {"sessions": [], "errors": []}
    finally:
        _close(runtime, client)


def test_api_security_guards_cover_novel_endpoints(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        raw = UT8_BOOK.encode("utf-8")
        for headers, status, code in (
            ({"host": "evil.example"}, 421, "HOST_NOT_ALLOWED"),
            ({"origin": "http://evil.example"}, 403, "ORIGIN_NOT_ALLOWED"),
            ({"sec-fetch-site": "cross-site"}, 403, "CROSS_SITE_BLOCKED"),
        ):
            _err(client.get("/api/novel/books", headers=headers), status, code)
            _err(_upload(client, raw, "blocked.txt", headers=headers), status, code)
        assert _json(client.get("/api/novel/books")) == {"books": []}
        response = _upload(
            client,
            raw,
            "safe.txt",
            headers={"origin": BASE, "sec-fetch-site": "same-origin"},
        )
        assert response.status_code == 200, response.content[:300]
        assert len(_json(client.get("/api/novel/books"))["books"]) == 1
        assert client.get("/").status_code == 200
    finally:
        _close(runtime, client)


def test_api_error_envelopes_are_utf8_json_and_not_found_paths(tmp_path: Path) -> None:
    runtime, client = _client(tmp_path)
    try:
        book = _ok_import(
            client, "第一章 初遇\n甲\n第二章 重逢\n乙\n".encode("utf-8"), "ok.txt"
        )["book"]
        cases = [
            (client.delete("/api/novel/books/Bad%20Name"), 400, "INVALID_BOOK_ID"),
            (client.delete("/api/novel/books/missing-book"), 404, "BOOK_NOT_FOUND"),
            (
                client.get("/api/novel/books/missing-book/chapters"),
                404,
                "BOOK_NOT_FOUND",
            ),
            (
                client.get(f"/api/novel/books/{book['id']}/chapters/9"),
                404,
                "CHAPTER_NOT_FOUND",
            ),
            (
                client.get(
                    f"/api/novel/books/{book['id']}/chapters/1", params={"startLine": 0}
                ),
                400,
                "INVALID_LINE_RANGE",
            ),
            (client.delete("/api/novel/rules/missing-rule"), 404, "RULE_NOT_FOUND"),
            (client.delete("/api/novel/rules/builtin:zh-chapter"), 400, "BUILTIN_RULE"),
            (client.post("/api/novel/import", content=b"x"), 400, "INVALID_ARGUMENTS"),
        ]
        for response, status, code in cases:
            data, error = _err(response, status, code)
            raw = response.content.decode("utf-8")
            assert any("\u4e00" <= char <= "\u9fff" for char in error["message"]), error
            assert str(tmp_path) not in raw and "Traceback" not in raw
        _err(client.get("/api/novel/no-such"), 404, "NOT_FOUND")
        _err(client.get("/api/novel"), 404, "NOT_FOUND")
        bad_method = client.put("/api/novel/books")
        _, method_error = _err(bad_method, 405, "METHOD_NOT_ALLOWED")
        assert method_error["retryable"] is False
        assert "GET" in bad_method.headers.get("allow", "")
        assert client.get("/api/no-such").json() == {"detail": "Not Found"}
        assert client.get("/api/novelx").json() == {"detail": "Not Found"}
        default_405 = client.put("/api/sessions")
        assert default_405.status_code == 405
        assert default_405.json() == {"detail": "Method Not Allowed"}
        assert "GET" in default_405.headers.get("allow", "")
        assert _json(client.get("/api/novel/books"))["books"][0]["id"] == book["id"]
        rules_file = tmp_path / "data" / "novel" / "rules.json"
        rules_file.write_text("{broken", encoding="utf-8")
        _, corrupt_error = _err(client.get("/api/novel/rules"), 500, "RULES_CORRUPT")
        assert any("\u4e00" <= char <= "\u9fff" for char in corrupt_error["message"])
        assert rules_file.read_text(encoding="utf-8") == "{broken"
    finally:
        _close(runtime, client)
