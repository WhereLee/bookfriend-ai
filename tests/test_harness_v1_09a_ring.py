from __future__ import annotations

from bookfriend.harness.jobs.ring import OutputRing, utf8_tail


def test_utf8_tail_keeps_whole_characters():
    text = "汉a"
    tail, size = utf8_tail(text, 2)
    assert tail == "a"
    assert size == 1
    tail, size = utf8_tail(text, 3)
    assert tail == "a"
    assert size == 1
    tail, size = utf8_tail(text, 4)
    assert tail == "汉a"
    assert size == 4


def test_append_tracks_absolute_byte_offsets():
    ring = OutputRing()
    assert ring.append("ab", cap=1024) is True
    assert ring.append("", cap=1024) is False
    assert ring.append("汉", cap=1024) is True
    assert ring.total == 5
    chunks, lossy = ring.read_from(0)
    assert [chunk.at for chunk in chunks] == [0, 2]
    assert [chunk.text for chunk in chunks] == ["ab", "汉"]
    assert lossy is False
    assert ring.earliest == 0


def test_trim_drops_oldest_whole_chunks_and_marks_gap():
    ring = OutputRing()
    ring.append("aaaa", cap=1024)
    ring.append("bbbb", cap=1024)
    ring.append("cccc", cap=1024)
    ring.trim(8)
    chunks, lossy = ring.read_from(0)
    assert [chunk.text for chunk in chunks] == ["bbbb", "cccc"]
    assert ring.earliest == 4
    assert lossy is True
    assert ring.read_from(4)[1] is False


def test_single_oversized_chunk_keeps_utf8_tail_with_gap():
    ring = OutputRing()
    ring.append("汉汉汉汉", cap=5)
    chunks, lossy = ring.read_from(0)
    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.text == "汉"
    assert chunk.at == 9
    assert chunk.gap_before is True
    assert ring.total == 12
    assert lossy is True
    assert ring.read_from(9)[1] is False


def test_read_from_filters_chunks_ending_before_offset():
    ring = OutputRing()
    ring.append("abc", cap=1024)
    ring.append("def", cap=1024)
    chunks, _ = ring.read_from(3)
    assert [chunk.text for chunk in chunks] == ["def"]
    chunks, _ = ring.read_from(6)
    assert chunks == ()
