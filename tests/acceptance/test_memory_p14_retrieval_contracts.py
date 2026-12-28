"""先红独立验收契约：记忆系统 P1.4（ONNX 向量/重排封装、BM25、RRF 混合检索）。

契约锚点（docs/memory-coding-spec.md）：
- §9.1 OnnxEmbedder / OnnxReranker：feed 键严格为 input_ids + attention_mask（绝无 token_type_ids）、
  dtype int64、L2 归一化、输出维度 1792、零向量/NaN/未知输入名/非法 logits shape 显式抛错
- §9.2 tokenize_zh 与 Bm25Index：先按书过滤再取 Top K（不被别书高分挤占）、
  corpus_version 变化后下次检索必重建、无匹配/标点返回 []
- §9.3 HybridSearchEngine：参数校验抛 MemoryInvalidInputError 不 clamp、双路召回计数、
  RRF（k=60，rank 从 1 起）手算排序、rerank 覆盖 RRF、同分按 created_at_ms DESC, id ASC、
  10 键输出与 text 截断、scope=book/all 过滤、progress 不进入检索
- §4.2 数字登记（EMBEDDING_DIM=1792、RAG_RRF_K=60、RAG_ITEM_MAX_CHARS=1200 等）
- §13.2 验收锚点：ONNX 封装张量断言、BM25 跨书高分不挤占、RRF 独立手算、rerank 覆盖、非法 limit 抛错

先红约束：不在模块顶层 import `bookfriend.novel_app.memory.*`，全部延迟到测试函数/helper 内部；
模块顶层只 import stdlib / pytest / numpy，保证 pytest 能收集全部用例并逐个 failed。
测试绝不加载 D:\\Models 真实 ONNX 模型（一律注入 FakeSession / FakeTokenizer 或 tmp_path 占位文件）。
"""

from __future__ import annotations

import math
from dataclasses import FrozenInstanceError

import numpy as np
import pytest

EMBEDDING_DIM = 1792
EXPECTED_HIT_KEYS = {
    "messageId",
    "role",
    "speaker",
    "bookId",
    "sessionId",
    "createdAtMs",
    "rerankScore",
    "similarity",
    "text",
    "truncated",
}

# RRF 手算常量（独立字面量，不 import 生产常量）：k = 60，rank 从 1 起
RRF_RANK_1 = 1.0 / (60 + 1)
RRF_RANK_2 = 1.0 / (60 + 2)


# ---------------------------------------------------------------------------
# 通用 helper
# ---------------------------------------------------------------------------


def _new_repo():
    from bookfriend.novel_app.memory.repo import InMemoryMemoryRepo

    return InMemoryMemoryRepo()


def _add_message(
    repo,
    *,
    session_id: str,
    seq: int,
    book_id: str | None,
    turn_index: int,
    role: str,
    kind: str,
    content: str,
    created_at_ms: int,
) -> int:
    from bookfriend.novel_app.memory.repo import DialogueMessageInput

    row = DialogueMessageInput(
        session_id=session_id,
        seq=seq,
        book_id=book_id,
        turn_index=turn_index,
        role=role,
        kind=kind,
        content=content,
        created_at_ms=created_at_ms,
    )
    return repo.insert_messages_and_advance_cursor(
        session_id=session_id,
        book_id=book_id,
        rows=[row],
        next_last_seq=seq,
        now_ms=created_at_ms + 1,
    )


def _ids_by_content(repo) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for message_id, _book_id, content in repo.fetch_bm25_corpus():
        mapping[content] = message_id
    return mapping


def _vec(index: int, value: float = 1.0, dim: int = EMBEDDING_DIM) -> list[float]:
    vector = [0.0] * dim
    vector[index] = value
    return vector


# ---------------------------------------------------------------------------
# Fake ONNX session / tokenizer（仅替代模型推理边界，不替代被测封装）
# ---------------------------------------------------------------------------


class _FakeInput:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeEncoding:
    def __init__(self, ids, attention_mask) -> None:
        self.ids = list(ids)
        self.attention_mask = list(attention_mask)


class _FakeSession:
    def __init__(self, *, input_names=("input_ids", "attention_mask"), outputs=()) -> None:
        self._input_names = list(input_names)
        self._outputs = list(outputs)
        self.feeds: list[dict] = []

    def get_inputs(self):
        return [_FakeInput(name) for name in self._input_names]

    def run(self, output_names, feed):
        self.feeds.append(dict(feed))
        if not self._outputs:
            raise AssertionError("unexpected session.run call")
        return [self._outputs.pop(0)]


class _FakeTokenizer:
    def __init__(self, handler=None) -> None:
        self.handler = handler
        self.truncations: list = []
        self.padding_calls = 0
        self.batch_calls: list[list] = []

    def enable_truncation(self, max_length=None, *args, **kwargs) -> None:
        if max_length is None and "max_length" in kwargs:
            max_length = kwargs["max_length"]
        self.truncations.append(max_length)

    def enable_padding(self, *args, **kwargs) -> None:
        self.padding_calls += 1

    def encode_batch(self, items):
        batch = list(items)
        self.batch_calls.append(batch)
        if self.handler is None:
            raise AssertionError("unexpected encode_batch call")
        return self.handler(batch)


def _model_dir(tmp_path, name: str = "model", *, with_model: bool = True, with_tokenizer: bool = True):
    directory = tmp_path / name
    directory.mkdir()
    if with_model:
        (directory / "model.onnx").write_bytes(b"fake-onnx")
    if with_tokenizer:
        (directory / "tokenizer.json").write_text("{}", encoding="utf-8")
    return directory


def _embedding_rows(rows: list[list[float]], dim: int = EMBEDDING_DIM) -> np.ndarray:
    array = np.zeros((len(rows), dim), dtype=np.float32)
    for row_index, row in enumerate(rows):
        for col_index, value in enumerate(row):
            array[row_index, col_index] = value
    return array


def _flat_encodings(items, *, width: int = 4):
    return [
        _FakeEncoding([index + 1 for index in range(width)], [1] * width)
        for _ in items
    ]


def _unexpected_encode(items):
    raise AssertionError("unexpected tokenizer.encode_batch call")


# ---------------------------------------------------------------------------
# A. OnnxEmbedder（Spec §9.1）
# ---------------------------------------------------------------------------


def test_onnx_embedder_encode_empty_returns_empty(tmp_path) -> None:
    """锚点：Spec §9.1（encode([]) 直接返回 []，不调用分词器与 session）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxEmbedder

    model_dir = _model_dir(tmp_path)
    session = _FakeSession(outputs=[])
    tokenizer = _FakeTokenizer(handler=_unexpected_encode)
    embedder = OnnxEmbedder(model_dir=str(model_dir), session=session, tokenizer=tokenizer)
    assert embedder.encode([]) == []
    assert session.feeds == []
    assert tokenizer.batch_calls == []


@pytest.mark.parametrize(
    "bad_text",
    ["", "   ", "\n\t", None],
    ids=["empty", "spaces", "newline_tab", "none"],
)
def test_onnx_embedder_rejects_blank_or_non_string_text(tmp_path, bad_text) -> None:
    """锚点：Spec §9.1（encode 元素必须是非空字符串，空白/空/非字符串抛 ValueError）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxEmbedder

    model_dir = _model_dir(tmp_path)
    session = _FakeSession(outputs=[])
    tokenizer = _FakeTokenizer(handler=_unexpected_encode)
    embedder = OnnxEmbedder(model_dir=str(model_dir), session=session, tokenizer=tokenizer)
    with pytest.raises(ValueError):
        embedder.encode([bad_text])
    with pytest.raises(ValueError):
        embedder.encode(["正常文本", bad_text])
    assert session.feeds == []


def test_onnx_embedder_feed_keys_dtype_shape_and_l2_normalization(tmp_path) -> None:
    """锚点：Spec §9.1 与 §13.2（feed 键严格为 input_ids+attention_mask、int64、shape 正确、L2 归一化手算值）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxEmbedder

    model_dir = _model_dir(tmp_path)

    def handler(items):
        if items == ["第一段文本", "第二段文本"]:
            return [
                _FakeEncoding([101, 202, 303, 102], [1, 1, 1, 1]),
                _FakeEncoding([101, 404, 505, 102], [1, 1, 0, 0]),
            ]
        if items == ["第三段文本"]:
            return [_FakeEncoding([101, 606, 102], [1, 1, 1])]
        raise AssertionError(f"unexpected batch {items!r}")

    tokenizer = _FakeTokenizer(handler=handler)
    session = _FakeSession(
        outputs=[
            _embedding_rows([[3.0, 4.0], [0.0, -5.0]]),
            _embedding_rows([[0.0, 5.0]]),
        ]
    )
    embedder = OnnxEmbedder(model_dir=str(model_dir), session=session, tokenizer=tokenizer)

    result = embedder.encode(["第一段文本", "第二段文本"])
    assert isinstance(result, list)
    assert len(result) == 2
    assert all(isinstance(vector, list) for vector in result)
    assert len(result[0]) == EMBEDDING_DIM
    assert len(result[1]) == EMBEDDING_DIM
    assert all(isinstance(value, float) for value in result[0])

    assert len(session.feeds) == 1
    feed = session.feeds[0]
    assert set(feed.keys()) == {"input_ids", "attention_mask"}
    assert "token_type_ids" not in feed
    ids_tensor = feed["input_ids"]
    mask_tensor = feed["attention_mask"]
    assert ids_tensor.dtype == np.dtype("int64")
    assert mask_tensor.dtype == np.dtype("int64")
    assert ids_tensor.shape == (2, 4)
    assert mask_tensor.shape == (2, 4)
    assert ids_tensor.tolist() == [[101, 202, 303, 102], [101, 404, 505, 102]]
    assert mask_tensor.tolist() == [[1, 1, 1, 1], [1, 1, 0, 0]]

    # [3,4]/5 = [0.6,0.8]；[0,-5]/5 = [0,-1]
    assert result[0][0] == pytest.approx(0.6, abs=1e-9)
    assert result[0][1] == pytest.approx(0.8, abs=1e-9)
    assert result[0][2] == pytest.approx(0.0, abs=1e-12)
    assert result[1][0] == pytest.approx(0.0, abs=1e-12)
    assert result[1][1] == pytest.approx(-1.0, abs=1e-9)
    assert result[1][2] == pytest.approx(0.0, abs=1e-12)
    norm_first = math.sqrt(sum(value * value for value in result[0]))
    norm_second = math.sqrt(sum(value * value for value in result[1]))
    assert norm_first == pytest.approx(1.0, abs=1e-9)
    assert norm_second == pytest.approx(1.0, abs=1e-9)
    inner = sum(a * b for a, b in zip(result[0], result[1]))
    assert inner == pytest.approx(-0.8, abs=1e-9)

    result_second = embedder.encode(["第三段文本"])
    assert len(result_second) == 1
    assert len(session.feeds) == 2
    second_feed = session.feeds[1]
    assert set(second_feed.keys()) == {"input_ids", "attention_mask"}
    assert second_feed["input_ids"].dtype == np.dtype("int64")
    assert second_feed["attention_mask"].dtype == np.dtype("int64")
    assert second_feed["input_ids"].shape == (1, 3)
    assert second_feed["input_ids"].tolist() == [[101, 606, 102]]
    assert result_second[0][1] == pytest.approx(1.0, abs=1e-9)

    assert tokenizer.truncations
    assert all(value == 512 for value in tokenizer.truncations)
    assert tokenizer.padding_calls >= 1
    assert tokenizer.batch_calls[0] == ["第一段文本", "第二段文本"]


def test_onnx_embedder_batches_in_chunks_of_16(tmp_path) -> None:
    """锚点：Spec §9.1 与 §4.2（EMBEDDING_BATCH_SIZE=16，超过 16 条按批切分）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxEmbedder

    model_dir = _model_dir(tmp_path)
    texts = [f"文本{i}" for i in range(17)]
    tokenizer = _FakeTokenizer(handler=_flat_encodings)
    session = _FakeSession(
        outputs=[
            _embedding_rows([[3.0, 4.0]] * 16),
            _embedding_rows([[0.0, 5.0]]),
        ]
    )
    embedder = OnnxEmbedder(model_dir=str(model_dir), session=session, tokenizer=tokenizer)
    result = embedder.encode(texts)
    assert len(result) == 17
    assert [len(batch) for batch in tokenizer.batch_calls] == [16, 1]
    assert len(session.feeds) == 2
    assert session.feeds[0]["input_ids"].shape == (16, 4)
    assert session.feeds[1]["input_ids"].shape == (1, 4)
    assert result[0][0] == pytest.approx(0.6, abs=1e-9)
    assert result[16][1] == pytest.approx(1.0, abs=1e-9)


@pytest.mark.parametrize(
    "bad_output_kind",
    ["wrong_dim_1024", "one_dimensional", "zero_vector", "nan_vector"],
)
def test_onnx_embedder_invalid_output_raises_runtime_error(tmp_path, bad_output_kind) -> None:
    """锚点：Spec §9.1 与 §13.2（输出维度非 1792 / 零向量 / NaN 必须显式抛 RuntimeError）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxEmbedder

    model_dir = _model_dir(tmp_path)
    if bad_output_kind == "wrong_dim_1024":
        output = np.ones((1, 1024), dtype=np.float32)
    elif bad_output_kind == "one_dimensional":
        output = np.ones((EMBEDDING_DIM,), dtype=np.float32)
    elif bad_output_kind == "zero_vector":
        output = np.zeros((1, EMBEDDING_DIM), dtype=np.float32)
    else:
        output = np.ones((1, EMBEDDING_DIM), dtype=np.float32)
        output[0, 10] = np.nan
    tokenizer = _FakeTokenizer(handler=_flat_encodings)
    session = _FakeSession(outputs=[output])
    embedder = OnnxEmbedder(model_dir=str(model_dir), session=session, tokenizer=tokenizer)
    with pytest.raises(RuntimeError):
        embedder.encode(["正常文本"])


def test_onnx_embedder_extra_session_input_name_raises_runtime_error(tmp_path) -> None:
    """锚点：Spec §9.1（session 输入名出现 input_ids/attention_mask 之外的名字时抛 RuntimeError，不猜张量）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxEmbedder

    model_dir = _model_dir(tmp_path)
    tokenizer = _FakeTokenizer(handler=_flat_encodings)
    session = _FakeSession(
        input_names=("input_ids", "attention_mask", "token_type_ids"), outputs=[]
    )
    with pytest.raises(RuntimeError):
        embedder = OnnxEmbedder(
            model_dir=str(model_dir), session=session, tokenizer=tokenizer
        )
        embedder.encode(["正常文本"])
    assert session.feeds == []


@pytest.mark.parametrize(
    "layout",
    ["no_files", "only_model", "only_tokenizer"],
    ids=["no_files", "only_model", "only_tokenizer"],
)
def test_onnx_embedder_missing_model_files_raise_file_not_found(tmp_path, layout) -> None:
    """锚点：Spec §9.1（model_dir 必须存在 model.onnx 与 tokenizer.json，缺失抛 FileNotFoundError）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxEmbedder

    model_dir = _model_dir(
        tmp_path,
        with_model=layout != "no_files" and layout != "only_tokenizer",
        with_tokenizer=layout != "no_files" and layout != "only_model",
    )
    session = _FakeSession(outputs=[])
    tokenizer = _FakeTokenizer(handler=_unexpected_encode)
    with pytest.raises(FileNotFoundError):
        OnnxEmbedder(model_dir=str(model_dir), session=session, tokenizer=tokenizer)


# ---------------------------------------------------------------------------
# B. OnnxReranker（Spec §9.1）
# ---------------------------------------------------------------------------


def test_onnx_reranker_empty_passages_returns_empty(tmp_path) -> None:
    """锚点：Spec §9.1（score 的 passages 为空列表时直接返回 []，不调用分词器与 session）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxReranker

    model_dir = _model_dir(tmp_path)
    session = _FakeSession(outputs=[])
    tokenizer = _FakeTokenizer(handler=_unexpected_encode)
    reranker = OnnxReranker(model_dir=str(model_dir), session=session, tokenizer=tokenizer)
    assert reranker.score("周伯通为什么离开大理", []) == []
    assert session.feeds == []
    assert tokenizer.batch_calls == []


def test_onnx_reranker_scores_pairs_with_feed_and_returns_floats(tmp_path) -> None:
    """锚点：Spec §9.1 与 §1.3（tokenizer 收到 (query, passage) 二元组列表、feed 仅两键、取 logits[:,0] 为 float 列表）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxReranker

    model_dir = _model_dir(tmp_path)
    tokenizer = _FakeTokenizer(handler=_flat_encodings)
    session = _FakeSession(
        outputs=[np.array([[5.5], [-7.25]], dtype=np.float32)]
    )
    reranker = OnnxReranker(model_dir=str(model_dir), session=session, tokenizer=tokenizer)
    scores = reranker.score("周伯通为什么离开大理", ["段落甲", "段落乙"])
    assert isinstance(scores, list)
    assert len(scores) == 2
    assert all(isinstance(score, float) for score in scores)
    assert scores == pytest.approx([5.5, -7.25], abs=1e-6)

    assert tokenizer.batch_calls == [
        [("周伯通为什么离开大理", "段落甲"), ("周伯通为什么离开大理", "段落乙")]
    ]
    assert len(session.feeds) == 1
    feed = session.feeds[0]
    assert set(feed.keys()) == {"input_ids", "attention_mask"}
    assert "token_type_ids" not in feed
    assert feed["input_ids"].dtype == np.dtype("int64")
    assert feed["attention_mask"].dtype == np.dtype("int64")
    assert feed["input_ids"].shape == (2, 4)
    assert feed["attention_mask"].shape == (2, 4)

    assert tokenizer.truncations
    assert all(value == 512 for value in tokenizer.truncations)
    assert tokenizer.padding_calls >= 1


@pytest.mark.parametrize(
    ("query", "passages"),
    [
        ("", ["段落甲"]),
        ("   ", ["段落甲"]),
        ("正常问题", ["段落甲", "   "]),
        ("正常问题", [""]),
    ],
    ids=["empty_query", "blank_query", "blank_passage", "empty_passage"],
)
def test_onnx_reranker_rejects_blank_query_or_passage(tmp_path, query, passages) -> None:
    """锚点：Spec §9.1（query 与 passages 内元素必须非空字符串，否则抛 ValueError）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxReranker

    model_dir = _model_dir(tmp_path)
    session = _FakeSession(outputs=[])
    tokenizer = _FakeTokenizer(handler=_flat_encodings)
    reranker = OnnxReranker(model_dir=str(model_dir), session=session, tokenizer=tokenizer)
    with pytest.raises(ValueError):
        reranker.score(query, passages)
    assert session.feeds == []


@pytest.mark.parametrize(
    "logits_kind",
    ["one_dimensional", "two_columns", "row_mismatch"],
    ids=["one_dimensional", "two_columns", "row_mismatch"],
)
def test_onnx_reranker_invalid_logits_shape_raises_runtime_error(tmp_path, logits_kind) -> None:
    """锚点：Spec §9.1 与 §13.2（logits shape 必须为 [batch, 1]，不符抛 RuntimeError）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxReranker

    model_dir = _model_dir(tmp_path)
    if logits_kind == "one_dimensional":
        logits = np.array([1.0, 2.0], dtype=np.float32)
    elif logits_kind == "two_columns":
        logits = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float32)
    else:
        logits = np.array([[1.0], [2.0], [3.0]], dtype=np.float32)
    tokenizer = _FakeTokenizer(handler=_flat_encodings)
    session = _FakeSession(outputs=[logits])
    reranker = OnnxReranker(model_dir=str(model_dir), session=session, tokenizer=tokenizer)
    with pytest.raises(RuntimeError):
        reranker.score("正常问题", ["段落甲", "段落乙"])


def test_onnx_reranker_batches_in_chunks_of_16_pairs(tmp_path) -> None:
    """锚点：Spec §9.1 与 §4.2（RERANK_BATCH_SIZE=16，超过 16 对按批切分并汇总分数）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxReranker

    model_dir = _model_dir(tmp_path)
    passages = [f"段落{i}" for i in range(17)]
    tokenizer = _FakeTokenizer(handler=_flat_encodings)
    first_logits = np.array([[float(i)] for i in range(16)], dtype=np.float32)
    second_logits = np.array([[99.5]], dtype=np.float32)
    session = _FakeSession(outputs=[first_logits, second_logits])
    reranker = OnnxReranker(model_dir=str(model_dir), session=session, tokenizer=tokenizer)
    scores = reranker.score("问题", passages)
    assert len(scores) == 17
    assert [len(batch) for batch in tokenizer.batch_calls] == [16, 1]
    assert tokenizer.batch_calls[0] == [("问题", passage) for passage in passages[:16]]
    assert tokenizer.batch_calls[1] == [("问题", passages[16])]
    assert len(session.feeds) == 2
    assert scores[0] == pytest.approx(0.0, abs=1e-6)
    assert scores[15] == pytest.approx(15.0, abs=1e-6)
    assert scores[16] == pytest.approx(99.5, abs=1e-6)


@pytest.mark.parametrize(
    "layout",
    ["no_files", "only_model", "only_tokenizer"],
    ids=["no_files", "only_model", "only_tokenizer"],
)
def test_onnx_reranker_missing_model_files_raise_file_not_found(tmp_path, layout) -> None:
    """锚点：Spec §9.1（重排模型目录缺失 model.onnx 或 tokenizer.json 抛 FileNotFoundError）。"""
    from bookfriend.novel_app.memory.onnx_models import OnnxReranker

    model_dir = _model_dir(
        tmp_path,
        with_model=layout != "no_files" and layout != "only_tokenizer",
        with_tokenizer=layout != "no_files" and layout != "only_model",
    )
    session = _FakeSession(outputs=[])
    tokenizer = _FakeTokenizer(handler=_unexpected_encode)
    with pytest.raises(FileNotFoundError):
        OnnxReranker(model_dir=str(model_dir), session=session, tokenizer=tokenizer)


# ---------------------------------------------------------------------------
# C. tokenize_zh（Spec §9.2）
# ---------------------------------------------------------------------------


def test_tokenize_zh_lowercases_keeps_words_drops_punctuation() -> None:
    """锚点：Spec §9.2（小写化、保留 len>=2 词、剔除纯标点）。"""
    from bookfriend.novel_app.memory.retrieval import tokenize_zh

    tokens = tokenize_zh("周伯通 大理 瑛姑 不喜欢 读书！")
    assert "周伯通" in tokens
    assert "大理" in tokens
    assert "瑛姑" in tokens
    assert "读书" in tokens
    assert "！" not in tokens
    assert " " not in tokens
    assert all(token.strip() != "" for token in tokens)

    latin = tokenize_zh("Python 读书")
    assert "python" in latin
    assert "Python" not in latin


def test_tokenize_zh_keeps_single_chinese_and_alnum_tokens() -> None:
    """锚点：Spec §9.2（长度 1 但属于中文字符/英文字母数字的词保留）。"""
    from bookfriend.novel_app.memory.retrieval import tokenize_zh

    tokens = tokenize_zh("我 在 书 里")
    assert set(tokens) == {"我", "在", "书", "里"}
    assert len(tokens) == 4

    alnum = tokenize_zh("A B 9")
    assert set(alnum) == {"a", "b", "9"}
    assert len(alnum) == 3


@pytest.mark.parametrize(
    "raw_text",
    ["", "   ", "，。！？ ", "！？。，"],
    ids=["empty", "spaces", "mixed_punct", "punct"],
)
def test_tokenize_zh_empty_or_punctuation_only_returns_blank_token(raw_text: str) -> None:
    """锚点：Spec §9.2（空 token 列表替换为 [""]，避免 rank_bm25 除零问题）。"""
    from bookfriend.novel_app.memory.retrieval import tokenize_zh

    assert tokenize_zh(raw_text) == [""]


# ---------------------------------------------------------------------------
# D. Bm25Index（Spec §9.2 / §13.2）
# ---------------------------------------------------------------------------


def _new_bm25():
    from bookfriend.novel_app.memory.retrieval import Bm25Index

    return Bm25Index()


def _seed_bm25_cross_book_repo():
    repo = _new_repo()
    _add_message(
        repo,
        session_id="sess-a",
        seq=1,
        book_id="book-A",
        turn_index=1,
        role="user",
        kind="user",
        content="周伯通 在 大理 犯错 被困 桃花岛",
        created_at_ms=1000,
    )
    _add_message(
        repo,
        session_id="sess-a",
        seq=2,
        book_id="book-A",
        turn_index=1,
        role="assistant",
        kind="reply",
        content="周伯通 和 郭靖 玩",
        created_at_ms=2000,
    )
    _add_message(
        repo,
        session_id="sess-b",
        seq=1,
        book_id="book-B",
        turn_index=1,
        role="user",
        kind="user",
        content="周伯通 周伯通 周伯通",
        created_at_ms=3000,
    )
    _add_message(
        repo,
        session_id="sess-b",
        seq=2,
        book_id="book-B",
        turn_index=1,
        role="assistant",
        kind="reply",
        content="周伯通 周伯通 周伯通 周伯通",
        created_at_ms=4000,
    )
    return repo, _ids_by_content(repo)


def test_bm25_filtered_book_never_returns_other_book_high_scores() -> None:
    """锚点：Spec §9.2 与 §13.2（先按书过滤再取 Top K，别书更高分绝不挤占本书结果）。"""
    repo, ids = _seed_bm25_cross_book_repo()
    book_a_ids = {ids["周伯通 在 大理 犯错 被困 桃花岛"], ids["周伯通 和 郭靖 玩"]}
    book_b_ids = {ids["周伯通 周伯通 周伯通"], ids["周伯通 周伯通 周伯通 周伯通"]}
    assert book_a_ids.isdisjoint(book_b_ids)

    hits = _new_bm25().search(
        "周伯通",
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=2,
        repo=repo,
    )
    assert len(hits) == 2
    returned_ids = {message_id for message_id, _score in hits}
    assert returned_ids == book_a_ids
    assert returned_ids.isdisjoint(book_b_ids)
    for _message_id, score in hits:
        assert isinstance(score, float)
        assert score > 0.0
    assert hits[0][1] >= hits[1][1]


def test_bm25_restrict_to_null_book_matches_only_null_book_rows() -> None:
    """锚点：Spec §9.2（restrict_to_book=True 且 book_id_filter=None 时只匹配 book_id 为 NULL 的行）。"""
    repo, ids = _seed_bm25_cross_book_repo()
    _add_message(
        repo,
        session_id="sess-n",
        seq=1,
        book_id=None,
        turn_index=1,
        role="user",
        kind="user",
        content="周伯通 无书 记录",
        created_at_ms=5000,
    )
    ids = _ids_by_content(repo)
    none_book_id = ids["周伯通 无书 记录"]
    hits = _new_bm25().search(
        "周伯通",
        book_id_filter=None,
        restrict_to_book=True,
        limit=5,
        repo=repo,
    )
    assert [message_id for message_id, _score in hits] == [none_book_id]


def test_bm25_unrestricted_returns_global_top_including_other_book() -> None:
    """锚点：Spec §9.2（restrict_to_book=False 时跨书取全局最高分，book-B 高频短文本排第一）。"""
    repo, ids = _seed_bm25_cross_book_repo()
    top_book_b_id = ids["周伯通 周伯通 周伯通 周伯通"]
    index = _new_bm25()
    hits = index.search(
        "周伯通",
        book_id_filter=None,
        restrict_to_book=False,
        limit=4,
        repo=repo,
    )
    assert len(hits) == 4
    assert hits[0][0] == top_book_b_id
    scores = [score for _message_id, score in hits]
    assert scores == sorted(scores, reverse=True)
    single = index.search(
        "周伯通",
        book_id_filter=None,
        restrict_to_book=False,
        limit=1,
        repo=repo,
    )
    assert [message_id for message_id, _score in single] == [top_book_b_id]


def test_bm25_limit_is_applied_after_book_filtering() -> None:
    """锚点：Spec §9.2 与 §13.2（limit 在过滤本批候选之后截断，别书高分不会导致本书返回不足）。"""
    repo = _new_repo()
    for offset, suffix in enumerate(["一", "二", "三"]):
        _add_message(
            repo,
            session_id="sess-a",
            seq=offset + 1,
            book_id="book-A",
            turn_index=1,
            role="user",
            kind="user",
            content=f"周伯通 {suffix}",
            created_at_ms=1000 + offset,
        )
    _add_message(
        repo,
        session_id="sess-b",
        seq=1,
        book_id="book-B",
        turn_index=1,
        role="user",
        kind="user",
        content="周伯通 周伯通 周伯通 周伯通 周伯通",
        created_at_ms=2000,
    )
    _add_message(
        repo,
        session_id="sess-b",
        seq=2,
        book_id="book-B",
        turn_index=1,
        role="assistant",
        kind="reply",
        content="周伯通 周伯通 周伯通 周伯通 周伯通 周伯通",
        created_at_ms=3000,
    )
    ids = _ids_by_content(repo)
    book_a_ids = {ids["周伯通 一"], ids["周伯通 二"], ids["周伯通 三"]}
    index = _new_bm25()
    limited = index.search(
        "周伯通",
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=2,
        repo=repo,
    )
    assert len(limited) == 2
    assert {message_id for message_id, _score in limited}.issubset(book_a_ids)
    full = index.search(
        "周伯通",
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=5,
        repo=repo,
    )
    assert len(full) == 3
    assert {message_id for message_id, _score in full} == book_a_ids


@pytest.mark.parametrize(
    "query",
    ["完全无关的词藻", "，。！？"],
    ids=["no_match", "punctuation_only"],
)
def test_bm25_no_match_query_returns_empty(query: str) -> None:
    """锚点：Spec §9.2（无匹配或纯标点查询：BM25 分数 <= 0 全部剔除，返回空列表）。"""
    repo, _ids = _seed_bm25_cross_book_repo()
    index = _new_bm25()
    assert (
        index.search(
            query,
            book_id_filter="book-A",
            restrict_to_book=True,
            limit=5,
            repo=repo,
        )
        == []
    )
    assert (
        index.search(
            query,
            book_id_filter=None,
            restrict_to_book=False,
            limit=5,
            repo=repo,
        )
        == []
    )


def test_bm25_empty_repo_returns_empty() -> None:
    """锚点：Spec §9.2（空库 search 返回 [] 且不崩溃）。"""
    repo = _new_repo()
    index = _new_bm25()
    assert (
        index.search(
            "周伯通",
            book_id_filter="book-A",
            restrict_to_book=True,
            limit=5,
            repo=repo,
        )
        == []
    )
    assert (
        index.search(
            "周伯通",
            book_id_filter=None,
            restrict_to_book=False,
            limit=5,
            repo=repo,
        )
        == []
    )


def test_bm25_rebuilds_when_corpus_version_changes() -> None:
    """锚点：Spec §9.2 与 §13.2（corpus_version 变化后下次检索立即重建，能搜到新插入词）。"""
    repo = _new_repo()
    _add_message(
        repo,
        session_id="sess-a",
        seq=1,
        book_id="book-A",
        turn_index=1,
        role="user",
        kind="user",
        content="周伯通 在 大理",
        created_at_ms=1000,
    )
    version_before = repo.get_corpus_version()
    ids = _ids_by_content(repo)
    old_id = ids["周伯通 在 大理"]
    index = _new_bm25()
    first = index.search(
        "周伯通",
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=5,
        repo=repo,
    )
    assert [message_id for message_id, _score in first] == [old_id]

    _add_message(
        repo,
        session_id="sess-a",
        seq=2,
        book_id="book-A",
        turn_index=2,
        role="user",
        kind="user",
        content="瑛姑 在 黑龙潭",
        created_at_ms=2000,
    )
    assert repo.get_corpus_version() > version_before
    ids = _ids_by_content(repo)
    new_id = ids["瑛姑 在 黑龙潭"]
    second = index.search(
        "瑛姑",
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=5,
        repo=repo,
    )
    assert [message_id for message_id, _score in second] == [new_id]
    still_old = index.search(
        "周伯通",
        book_id_filter="book-A",
        restrict_to_book=True,
        limit=5,
        repo=repo,
    )
    assert [message_id for message_id, _score in still_old] == [old_id]


# ---------------------------------------------------------------------------
# E. HybridSearchEngine / SearchOutcome（Spec §9.3）
# ---------------------------------------------------------------------------


class _MapEmbedder:
    def __init__(self, mapping=None, *, default=None) -> None:
        self.mapping = dict(mapping or {})
        self.default = default
        self.calls: list[list[str]] = []

    def encode(self, texts):
        batch = list(texts)
        self.calls.append(batch)
        vectors = []
        for text in batch:
            if text in self.mapping:
                vectors.append(list(self.mapping[text]))
            elif self.default is not None:
                vectors.append(list(self.default))
            else:
                raise AssertionError(f"unexpected embed text {text!r}")
        return vectors


class _FakeReranker:
    def __init__(self, scores=None, *, default: float = 0.0) -> None:
        self.scores = dict(scores or {})
        self.default = default
        self.calls: list[tuple[str, list[str]]] = []

    def score(self, query, passages):
        batch = list(passages)
        self.calls.append((query, batch))
        return [float(self.scores.get(passage, self.default)) for passage in batch]


def _make_engine(repo, embedder, reranker, bm25_index=None):
    from bookfriend.novel_app.memory.retrieval import HybridSearchEngine

    if bm25_index is None:
        return HybridSearchEngine(repo, embedder, reranker)
    return HybridSearchEngine(repo, embedder, reranker, bm25_index)


def _invalid_input_error():
    from bookfriend.novel_app.memory.repo import MemoryInvalidInputError

    return MemoryInvalidInputError


def _outcome_type():
    from bookfriend.novel_app.memory.retrieval import SearchOutcome

    return SearchOutcome


def test_retrieval_constants_registered() -> None:
    """锚点：Spec §4.2 数字登记（EMBEDDING_DIM=1792、RAG_RRF_K=60、RAG_ITEM_MAX_CHARS=1200 等）。"""
    from bookfriend.novel_app.memory import constants

    assert constants.EMBEDDING_DIM == 1792
    assert constants.RAG_RRF_K == 60
    assert constants.RAG_FINAL_LIMIT_DEFAULT == 5
    assert constants.RAG_FINAL_LIMIT_MAX == 10
    assert constants.RAG_ITEM_MAX_CHARS == 1200
    assert constants.RAG_RERANK_TOP_N == 30
    assert constants.EMBEDDING_BATCH_SIZE == 16
    assert constants.RERANK_BATCH_SIZE == 16


def test_search_outcome_is_frozen_dataclass_with_expected_fields() -> None:
    """锚点：Spec §9.3（SearchOutcome 为 frozen dataclass，字段 hits/vector_hits/bm25_hits）。"""
    outcome_type = _outcome_type()
    outcome = outcome_type(hits=[], vector_hits=0, bm25_hits=0)
    assert outcome.hits == []
    assert outcome.vector_hits == 0
    assert outcome.bm25_hits == 0
    with pytest.raises(FrozenInstanceError):
        setattr(outcome, "vector_hits", 9)


@pytest.mark.parametrize(
    "bad_query",
    ["", "   ", "\n\t", None, 123],
    ids=["empty", "spaces", "newline_tab", "none", "int"],
)
def test_hybrid_search_rejects_invalid_query(bad_query) -> None:
    """锚点：Spec §9.3 第 1 条（query 必须非空字符串，非法抛 MemoryInvalidInputError 且不调用模型）。"""
    repo = _new_repo()
    embedder = _MapEmbedder(default=_vec(0))
    reranker = _FakeReranker(default=0.0)
    engine = _make_engine(repo, embedder, reranker)
    with pytest.raises(_invalid_input_error()):
        engine.search(
            query=bad_query,
            current_book_id="book-A",
            scope="book",
            limit=5,
        )
    assert embedder.calls == []
    assert reranker.calls == []


@pytest.mark.parametrize(
    "bad_scope",
    ["alll", "user", "", None],
    ids=["typo", "user", "empty", "none"],
)
def test_hybrid_search_rejects_invalid_scope(bad_scope) -> None:
    """锚点：Spec §9.3 第 1 条（scope 只能 book / all，非法抛 MemoryInvalidInputError）。"""
    repo = _new_repo()
    embedder = _MapEmbedder(default=_vec(0))
    reranker = _FakeReranker(default=0.0)
    engine = _make_engine(repo, embedder, reranker)
    with pytest.raises(_invalid_input_error()):
        engine.search(
            query="周伯通",
            current_book_id="book-A",
            scope=bad_scope,
            limit=5,
        )
    assert embedder.calls == []
    assert reranker.calls == []


@pytest.mark.parametrize(
    "bad_limit",
    [0, -1, 11, 99, True, False, "5", 2.5, None],
    ids=["zero", "negative", "eleven", "ninety_nine", "true", "false", "str", "float", "none"],
)
def test_hybrid_search_rejects_invalid_limit_without_clamping(bad_limit) -> None:
    """锚点：Spec §9.3 第 1 条与 §13.2（limit 必须严格 int 且 1..10，非法抛 MemoryInvalidInputError 不 clamp）。"""
    repo = _new_repo()
    embedder = _MapEmbedder(default=_vec(0))
    reranker = _FakeReranker(default=0.0)
    engine = _make_engine(repo, embedder, reranker)
    with pytest.raises(_invalid_input_error()):
        engine.search(
            query="周伯通",
            current_book_id="book-A",
            scope="book",
            limit=bad_limit,
        )
    assert embedder.calls == []
    assert reranker.calls == []


@pytest.mark.parametrize("limit", [1, 5, 10], ids=["min", "default", "max"])
def test_hybrid_search_empty_repo_returns_empty_outcome(limit: int) -> None:
    """锚点：Spec §9.3 第 5 条（两路全空返回 hits=[] 且 vector_hits=0、bm25_hits=0，不抛异常）。"""
    repo = _new_repo()
    embedder = _MapEmbedder({"周伯通": _vec(0)})
    reranker = _FakeReranker(default=0.0)
    engine = _make_engine(repo, embedder, reranker)
    outcome = engine.search(
        query="周伯通",
        current_book_id="book-A",
        scope="book",
        limit=limit,
    )
    assert isinstance(outcome, _outcome_type())
    assert outcome.hits == []
    assert outcome.vector_hits == 0
    assert outcome.bm25_hits == 0
    assert embedder.calls == [["周伯通"]]


CONTENT_A = "郭靖 在 襄阳 守城 练功"
CONTENT_B = "桃花岛 桃花岛 桃花岛 周伯通"
CONTENT_C = "桃花岛 瑛姑"


def _seed_rrf_repo():
    """造 3 条 book-A 消息：A/B 有向量（A rank1、B rank2），B/C 命中 BM25（B rank1、C rank2）。

    向量：query=[1,0..]；A=[1,0..]（sim 1.0）、B=[0,1..]（sim 0.0）；C 无向量。
    BM25：query="桃花岛"；A 不含关键词（0 分被剔除）；B 含 3 次、C 含 1 次 → B 分高于 C。
    """
    repo = _new_repo()
    _add_message(
        repo,
        session_id="sess-1",
        seq=1,
        book_id="book-A",
        turn_index=1,
        role="user",
        kind="user",
        content=CONTENT_A,
        created_at_ms=2000,
    )
    _add_message(
        repo,
        session_id="sess-1",
        seq=2,
        book_id="book-A",
        turn_index=2,
        role="assistant",
        kind="reply",
        content=CONTENT_B,
        created_at_ms=3000,
    )
    _add_message(
        repo,
        session_id="sess-1",
        seq=3,
        book_id="book-A",
        turn_index=3,
        role="user",
        kind="user",
        content=CONTENT_C,
        created_at_ms=1000,
    )
    ids = _ids_by_content(repo)
    repo.save_embeddings(
        items=[(ids[CONTENT_A], _vec(0)), (ids[CONTENT_B], _vec(1))]
    )
    return repo, ids


def test_hybrid_search_rrf_fuses_two_channels_and_orders_by_rrf() -> None:
    """锚点：Spec §9.3 第 6 条与 §13.2（RRF=Σ1/(60+rank) 手算：B=1/62+1/61 > A=1/61 > C=1/62；rerank 同分时按对账顺序决胜）。

    手算：推导见 _seed_rrf_repo；RRF 顺序 [B, A, C]，created_at_ms 设为 B(3000) > A(2000) > C(1000) 使同分决胜后仍为 [B, A, C]。
    """
    repo, ids = _seed_rrf_repo()
    embedder = _MapEmbedder({"桃花岛": _vec(0)})
    reranker = _FakeReranker(default=0.0)
    engine = _make_engine(repo, embedder, reranker)

    outcome = engine.search(
        query=" 桃花岛 ",
        current_book_id="book-A",
        scope="book",
        limit=5,
    )
    assert isinstance(outcome, _outcome_type())
    assert outcome.vector_hits == 2
    assert outcome.bm25_hits == 2
    assert [hit["messageId"] for hit in outcome.hits] == [
        ids[CONTENT_B],
        ids[CONTENT_A],
        ids[CONTENT_C],
    ]
    assert embedder.calls == [["桃花岛"]]
    assert len(reranker.calls) == 1
    assert reranker.calls[0][0] == "桃花岛"
    assert reranker.calls[0][1] == [CONTENT_B, CONTENT_A, CONTENT_C]
    assert all(hit["rerankScore"] == 0.0 for hit in outcome.hits)

    # RRF 数值独立核对：B 在两路都出现，理应高于只在一路排名第 1 的 A
    rrf_b = RRF_RANK_2 + RRF_RANK_1
    rrf_a = RRF_RANK_1
    rrf_c = RRF_RANK_2
    assert rrf_b > rrf_a > rrf_c

    # 默认 scope="book"、limit=5
    default_outcome = engine.search(query="桃花岛", current_book_id="book-A")
    assert [hit["messageId"] for hit in default_outcome.hits] == [
        ids[CONTENT_B],
        ids[CONTENT_A],
        ids[CONTENT_C],
    ]


def test_hybrid_search_rerank_score_overrides_rrf_order() -> None:
    """锚点：Spec §9.3 第 7 条与 §13.2（最终顺序以 rerank 分为准：C>A>B 覆盖 RRF 的 B>A>C，limit 生效）。"""
    repo, ids = _seed_rrf_repo()
    embedder = _MapEmbedder({"桃花岛": _vec(0)})
    reranker = _FakeReranker({CONTENT_C: 9.5, CONTENT_A: 4.25, CONTENT_B: -1.5})
    engine = _make_engine(repo, embedder, reranker, bm25_index=_new_bm25())

    outcome = engine.search(
        query="桃花岛",
        current_book_id="book-A",
        scope="book",
        limit=3,
    )
    hits = outcome.hits
    assert [hit["messageId"] for hit in hits] == [
        ids[CONTENT_C],
        ids[CONTENT_A],
        ids[CONTENT_B],
    ]
    assert [hit["rerankScore"] for hit in hits] == [9.5, 4.25, -1.5]
    # C 仅 BM25 命中 → similarity 为 None；B 向量相似度恰为 0.0（不是 None）
    assert hits[0]["similarity"] is None
    assert hits[1]["similarity"] == 1.0
    assert hits[2]["similarity"] == 0.0
    assert [hit["speaker"] for hit in hits] == ["读者", "读者", "书友"]

    limited = engine.search(
        query="桃花岛",
        current_book_id="book-A",
        scope="book",
        limit=2,
    )
    assert [hit["messageId"] for hit in limited.hits] == [
        ids[CONTENT_C],
        ids[CONTENT_A],
    ]


def test_hybrid_search_equal_rerank_tie_breaks_by_created_at_desc_then_id_asc() -> None:
    """锚点：Spec §9.3 第 7 条（rerank 同分按 created_at_ms DESC、再 message id ASC 决胜）。"""
    repo = _new_repo()
    _add_message(
        repo,
        session_id="sess-1",
        seq=1,
        book_id="book-A",
        turn_index=1,
        role="user",
        kind="user",
        content="桃花岛 一",
        created_at_ms=1000,
    )
    _add_message(
        repo,
        session_id="sess-1",
        seq=2,
        book_id="book-A",
        turn_index=2,
        role="user",
        kind="user",
        content="桃花岛 二",
        created_at_ms=3000,
    )
    _add_message(
        repo,
        session_id="sess-1",
        seq=3,
        book_id="book-A",
        turn_index=3,
        role="user",
        kind="user",
        content="桃花岛 三",
        created_at_ms=3000,
    )
    ids = _ids_by_content(repo)
    assert ids["桃花岛 二"] < ids["桃花岛 三"]
    embedder = _MapEmbedder({"桃花岛": _vec(0)})
    reranker = _FakeReranker(default=2.5)
    engine = _make_engine(repo, embedder, reranker)
    outcome = engine.search(
        query="桃花岛",
        current_book_id="book-A",
        scope="book",
        limit=3,
    )
    assert outcome.vector_hits == 0
    assert outcome.bm25_hits == 3
    assert [hit["messageId"] for hit in outcome.hits] == [
        ids["桃花岛 二"],
        ids["桃花岛 三"],
        ids["桃花岛 一"],
    ]
    assert all(hit["rerankScore"] == 2.5 for hit in outcome.hits)
    assert all(hit["similarity"] is None for hit in outcome.hits)


def test_hybrid_search_hit_dict_has_exact_ten_keys_and_types() -> None:
    """锚点：Spec §9.3 第 8 条（每条命中恰好 10 个键且类型/speaker 映射正确）。"""
    repo, ids = _seed_rrf_repo()
    embedder = _MapEmbedder({"桃花岛": _vec(0)})
    reranker = _FakeReranker(default=0.0)
    engine = _make_engine(repo, embedder, reranker)
    outcome = engine.search(
        query="桃花岛",
        current_book_id="book-A",
        scope="book",
        limit=5,
    )
    assert len(outcome.hits) == 3
    by_id = {hit["messageId"]: hit for hit in outcome.hits}
    for hit in outcome.hits:
        assert set(hit.keys()) == EXPECTED_HIT_KEYS
        assert type(hit["messageId"]) is int
        assert hit["role"] in {"user", "assistant"}
        assert hit["speaker"] == ("读者" if hit["role"] == "user" else "书友")
        assert hit["bookId"] == "book-A"
        assert hit["sessionId"] == "sess-1"
        assert type(hit["createdAtMs"]) is int
        assert type(hit["rerankScore"]) is float
        assert hit["similarity"] is None or type(hit["similarity"]) is float
        assert isinstance(hit["text"], str)
        assert hit["truncated"] is False
    assert by_id[ids[CONTENT_A]]["speaker"] == "读者"
    assert by_id[ids[CONTENT_A]]["text"] == CONTENT_A
    assert by_id[ids[CONTENT_A]]["createdAtMs"] == 2000
    assert by_id[ids[CONTENT_B]]["speaker"] == "书友"
    assert by_id[ids[CONTENT_B]]["role"] == "assistant"
    assert by_id[ids[CONTENT_B]]["createdAtMs"] == 3000
    assert by_id[ids[CONTENT_C]]["speaker"] == "读者"
    assert by_id[ids[CONTENT_C]]["similarity"] is None


def test_hybrid_search_rounds_scores_to_four_decimals() -> None:
    """锚点：Spec §9.3 第 8 条（similarity 与 rerankScore 保留 4 位小数；similarity 独立手算）。"""
    repo = _new_repo()
    content = "桃花岛 记一"
    _add_message(
        repo,
        session_id="sess-1",
        seq=1,
        book_id="book-A",
        turn_index=1,
        role="user",
        kind="user",
        content=content,
        created_at_ms=1000,
    )
    ids = _ids_by_content(repo)
    doc_vector = [1.0, 0.8] + [0.0] * (EMBEDDING_DIM - 2)
    repo.save_embeddings(items=[(ids[content], doc_vector)])
    embedder = _MapEmbedder({"桃花岛": _vec(0)})
    reranker = _FakeReranker(default=1.23456789)
    engine = _make_engine(repo, embedder, reranker)
    outcome = engine.search(
        query="桃花岛",
        current_book_id="book-A",
        scope="book",
        limit=5,
    )
    assert len(outcome.hits) == 1
    hit = outcome.hits[0]
    # 余弦 = 1 / sqrt(1 + 0.8^2) = 0.780868... → round 4 = 0.7809
    assert hit["similarity"] == 0.7809
    assert hit["rerankScore"] == 1.2346


def test_hybrid_search_scope_filters_and_progress_rows_never_returned() -> None:
    """锚点：Spec §9.3 与 §2.1（book 作用域只返回当前书；all 才跨书；book_id=None 只匹配 None 书；progress 两路均剔除）。"""
    repo = _new_repo()
    _add_message(
        repo,
        session_id="sess-a",
        seq=1,
        book_id="book-A",
        turn_index=1,
        role="user",
        kind="user",
        content="桃花岛 记一",
        created_at_ms=1000,
    )
    _add_message(
        repo,
        session_id="sess-a",
        seq=2,
        book_id="book-A",
        turn_index=1,
        role="assistant",
        kind="reply",
        content="桃花岛 回一",
        created_at_ms=2000,
    )
    _add_message(
        repo,
        session_id="sess-b",
        seq=1,
        book_id="book-B",
        turn_index=1,
        role="user",
        kind="user",
        content="桃花岛 记二",
        created_at_ms=1500,
    )
    _add_message(
        repo,
        session_id="sess-n",
        seq=1,
        book_id=None,
        turn_index=1,
        role="user",
        kind="user",
        content="桃花岛 记三",
        created_at_ms=1200,
    )
    _add_message(
        repo,
        session_id="sess-a",
        seq=3,
        book_id="book-A",
        turn_index=2,
        role="assistant",
        kind="progress",
        content="桃花岛 过程播报",
        created_at_ms=1800,
    )
    ids = _ids_by_content(repo)
    progress_id = max(ids.values()) + 1
    repo.save_embeddings(
        items=[
            (ids["桃花岛 记一"], _vec(0)),
            (ids["桃花岛 回一"], _vec(0)),
            (ids["桃花岛 记二"], _vec(0)),
            (ids["桃花岛 记三"], _vec(0)),
            (progress_id, _vec(0)),
        ]
    )
    embedder = _MapEmbedder({"桃花岛": _vec(0)})
    reranker = _FakeReranker(default=0.0)
    engine = _make_engine(repo, embedder, reranker)

    book_a_ids = {ids["桃花岛 记一"], ids["桃花岛 回一"]}
    book_b_id = ids["桃花岛 记二"]
    none_book_id = ids["桃花岛 记三"]

    scoped = engine.search(
        query="桃花岛",
        current_book_id="book-A",
        scope="book",
        limit=10,
    )
    assert scoped.vector_hits == 2
    assert scoped.bm25_hits == 2
    scoped_ids = {hit["messageId"] for hit in scoped.hits}
    assert scoped_ids == book_a_ids
    assert progress_id not in scoped_ids
    assert book_b_id not in scoped_ids
    assert none_book_id not in scoped_ids
    assert all(hit["bookId"] == "book-A" for hit in scoped.hits)
    assert "桃花岛 过程播报" not in [hit["text"] for hit in scoped.hits]
    speaker_by_id = {hit["messageId"]: hit["speaker"] for hit in scoped.hits}
    assert speaker_by_id[ids["桃花岛 记一"]] == "读者"
    assert speaker_by_id[ids["桃花岛 回一"]] == "书友"

    every = engine.search(
        query="桃花岛",
        current_book_id="book-A",
        scope="all",
        limit=10,
    )
    assert every.vector_hits == 4
    assert every.bm25_hits == 4
    every_ids = {hit["messageId"] for hit in every.hits}
    assert every_ids == {*book_a_ids, book_b_id, none_book_id}
    assert progress_id not in every_ids
    assert {hit["bookId"] for hit in every.hits} == {"book-A", "book-B", None}
    assert "桃花岛 过程播报" not in [hit["text"] for hit in every.hits]

    null_book = engine.search(
        query="桃花岛",
        current_book_id=None,
        scope="book",
        limit=10,
    )
    assert null_book.vector_hits == 1
    assert null_book.bm25_hits == 1
    assert [hit["messageId"] for hit in null_book.hits] == [none_book_id]
    assert null_book.hits[0]["bookId"] is None


def test_hybrid_search_truncates_long_text_and_marks_truncated_flag() -> None:
    """锚点：Spec §9.3 第 8 条与 §4.2（text 超过 1200 字符截取前 1200 并置 truncated=True；恰 1200 不截断）。"""
    repo = _new_repo()
    long_content = "甲" * 1200 + "尾巴标记XYZ"
    exact_content = "乙" * 1200
    _add_message(
        repo,
        session_id="sess-1",
        seq=1,
        book_id="book-A",
        turn_index=1,
        role="user",
        kind="user",
        content=long_content,
        created_at_ms=1000,
    )
    _add_message(
        repo,
        session_id="sess-1",
        seq=2,
        book_id="book-A",
        turn_index=2,
        role="user",
        kind="user",
        content=exact_content,
        created_at_ms=2000,
    )
    ids = _ids_by_content(repo)
    repo.save_embeddings(
        items=[(ids[long_content], _vec(0)), (ids[exact_content], _vec(0))]
    )
    embedder = _MapEmbedder({"不相关查询": _vec(0)})
    reranker = _FakeReranker({long_content: 8.0, exact_content: 7.0})
    engine = _make_engine(repo, embedder, reranker)
    outcome = engine.search(
        query="不相关查询",
        current_book_id="book-A",
        scope="book",
        limit=5,
    )
    assert outcome.vector_hits == 2
    assert outcome.bm25_hits == 0
    assert len(outcome.hits) == 2
    first, second = outcome.hits
    assert first["messageId"] == ids[long_content]
    assert len(first["text"]) == 1200
    assert first["text"] == "甲" * 1200
    assert "尾巴标记XYZ" not in first["text"]
    assert first["truncated"] is True
    assert first["rerankScore"] == 8.0
    assert second["messageId"] == ids[exact_content]
    assert second["text"] == exact_content
    assert second["truncated"] is False
    assert second["rerankScore"] == 7.0
