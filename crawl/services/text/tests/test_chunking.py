import pytest
from crawl.services.text.chunking import make_chunks_from_text, count_tokens


def test_make_chunks_basic():
    text = "A. " * 200  # короткие предложения
    chunks = make_chunks_from_text(
        text, max_tokens=120, min_tokens=60, overlap_sentences=1
    )
    assert len(chunks) > 1
    # проверяем, что не пустые и не слишком большие
    for c in chunks:
        assert c.strip()
        assert count_tokens(c) <= 120


def test_make_chunks_handles_long_sentence():
    long = "L" * 10000  # очень длинное предложение
    chunks = make_chunks_from_text(long, max_tokens=300)
    assert len(chunks) >= 1
    assert all(count_tokens(c) <= 300 for c in chunks)
