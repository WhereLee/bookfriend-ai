from __future__ import annotations

import json

from bookfriend.novel_app.memory.eval import (
    HashingEmbedder,
    evaluate,
    main,
)


def test_memory_eval_reports_channel_metrics() -> None:
    report = evaluate(embedder=HashingEmbedder(64), limit=5)
    assert report["cases"] >= 4
    modes = report["modes"]
    assert set(modes) == {"lexical", "vector", "hybrid", "hybrid_rerank"}
    for metrics in modes.values():
        assert 0.0 <= metrics["hitAtK"] <= 1.0
        assert 0.0 <= metrics["recallAtK"] <= 1.0
        assert 0.0 <= metrics["mrr"] <= 1.0
        assert metrics["wrongScopeHits"] == 0
        assert metrics["latencyMs"] >= 0
    assert modes["lexical"]["hitAtK"] == 1.0
    assert modes["hybrid"]["wrongScopeHits"] == 0


def test_memory_eval_cli_offline(capsys) -> None:
    assert main(["--provider", "offline", "--dim", "32", "--limit", "5"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "modes" in payload and "hybrid_rerank" in payload["modes"]
