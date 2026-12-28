"""本地 ONNX 向量与重排模型封装（Spec v2 §9.1）。

张量签名以本机实测为准：输入严格只有 ``input_ids`` 与 ``attention_mask``（无 ``token_type_ids``）；
向量输出为 ``[batch, 1792]``，重排输出为 ``[batch, 1]`` logits。
"""

from __future__ import annotations

import math
import threading
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from . import constants

_ALLOWED_INPUT_NAMES = frozenset({"input_ids", "attention_mask"})


def _check_model_files(model_dir: Path) -> None:
    if not (model_dir / "model.onnx").is_file():
        raise FileNotFoundError(f"缺少 ONNX 模型文件: {model_dir / 'model.onnx'}")
    if not (model_dir / "tokenizer.json").is_file():
        raise FileNotFoundError(f"缺少分词器文件: {model_dir / 'tokenizer.json'}")


def _session_input_names(session: Any) -> list[str]:
    names = [item.name for item in session.get_inputs()]
    if "input_ids" not in names or not set(names) <= _ALLOWED_INPUT_NAMES:
        raise RuntimeError("unsupported ONNX input")
    return names


def _build_feed(names: list[str], encodings: list[Any]) -> dict[str, np.ndarray]:
    feed: dict[str, np.ndarray] = {}
    for name in names:
        if name == "input_ids":
            feed[name] = np.array([enc.ids for enc in encodings], dtype=np.int64)
        elif name == "attention_mask":
            feed[name] = np.array(
                [enc.attention_mask for enc in encodings], dtype=np.int64
            )
    return feed


class OnnxEmbedder:
    """``ritrieve-zh-v1-onnx-int8`` 向量编码封装（输出 1792 维、L2 归一化）。"""

    def __init__(
        self,
        model_dir: str | Path = constants.EMBEDDING_MODEL_DIR_DEFAULT,
        *,
        session: Any = None,
        tokenizer: Any = None,
    ) -> None:
        resolved_dir = Path(model_dir)
        _check_model_files(resolved_dir)
        self._session = session or ort.InferenceSession(
            str(resolved_dir / "model.onnx"), providers=["CPUExecutionProvider"]
        )
        self._tokenizer = tokenizer or Tokenizer.from_file(
            str(resolved_dir / "tokenizer.json")
        )
        self._tokenizer.enable_truncation(max_length=constants.EMBEDDING_MAX_TOKENS)
        self._tokenizer.enable_padding()
        self._lock = threading.Lock()

    def encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        for text in texts:
            if not isinstance(text, str) or not text.strip():
                raise ValueError("encode 输入必须是非空字符串")
        vectors: list[list[float]] = []
        batch_size = constants.EMBEDDING_BATCH_SIZE
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            with self._lock:
                encs = self._tokenizer.encode_batch(list(batch))
                names = _session_input_names(self._session)
                feed = _build_feed(names, encs)
                out = self._session.run(None, feed)[0]
            vectors.extend(self._normalize_rows(out, len(batch)))
        return vectors

    @staticmethod
    def _normalize_rows(out: Any, expected_rows: int) -> list[list[float]]:
        if out.ndim != 2 or out.shape[1] != constants.EMBEDDING_DIM:
            raise RuntimeError("embedding output dimension mismatch")
        if out.shape[0] != expected_rows:
            raise RuntimeError("embedding output batch size mismatch")
        normalized: list[list[float]] = []
        for row in out:
            vec = np.asarray(row, dtype=np.float64)
            norm = float(np.linalg.norm(vec))
            if not math.isfinite(norm) or norm <= 0.0:
                raise RuntimeError("invalid embedding vector")
            normalized.append((vec / norm).tolist())
        return normalized


class OnnxReranker:
    """``bge-reranker-v2-m3-onnx-int8`` pair 打分封装（输出 logits[:, 0]）。"""

    def __init__(
        self,
        model_dir: str | Path = constants.RERANK_MODEL_DIR_DEFAULT,
        *,
        session: Any = None,
        tokenizer: Any = None,
    ) -> None:
        resolved_dir = Path(model_dir)
        _check_model_files(resolved_dir)
        self._session = session or ort.InferenceSession(
            str(resolved_dir / "model.onnx"), providers=["CPUExecutionProvider"]
        )
        self._tokenizer = tokenizer or Tokenizer.from_file(
            str(resolved_dir / "tokenizer.json")
        )
        self._tokenizer.enable_truncation(max_length=constants.RERANK_MAX_TOKENS)
        self._tokenizer.enable_padding()
        self._lock = threading.Lock()

    def score(self, query: str, passages: list[str]) -> list[float]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("重排 query 必须是非空字符串")
        if not passages:
            return []
        for passage in passages:
            if not isinstance(passage, str) or not passage.strip():
                raise ValueError("重排 passage 必须是非空字符串")
        scores: list[float] = []
        batch_size = constants.RERANK_BATCH_SIZE
        for start in range(0, len(passages), batch_size):
            batch = passages[start : start + batch_size]
            with self._lock:
                encs = self._tokenizer.encode_batch([(query, p) for p in batch])
                names = _session_input_names(self._session)
                feed = _build_feed(names, encs)
                logits = self._session.run(None, feed)[0]
            scores.extend(self._extract_logits(logits, len(batch)))
        return scores

    @staticmethod
    def _extract_logits(logits: Any, expected_rows: int) -> list[float]:
        if (
            logits.ndim != 2
            or logits.shape[0] != expected_rows
            or logits.shape[1] != 1
        ):
            raise RuntimeError("rerank logits shape mismatch")
        return [float(logits[i][0]) for i in range(expected_rows)]


__all__ = ["OnnxEmbedder", "OnnxReranker"]
