# crawl/services/text/chunk_store.py
from __future__ import annotations
from typing import Optional
from django.db import transaction
from crawl.models import PageSnapshot, PageTextChunk
from .chunking import make_chunks_from_text


def ensure_chunks_for_snapshot(
    snapshot: PageSnapshot,
    *,
    max_tokens: int = 1200,
    min_tokens: int = 300,
    overlap_sentences: int = 1,
    replace_existing: bool = True,
) -> int:
    """
    Создаёт чанки для snapshot.text.
    Возвращает число чанков.
    """
    if not snapshot or not (snapshot.text or "").strip():
        return 0

    chunks = make_chunks_from_text(
        snapshot.text,
        max_tokens=max_tokens,
        min_tokens=min_tokens,
        overlap_sentences=overlap_sentences,
    )

    if not chunks:
        return 0

    with transaction.atomic():
        if replace_existing:
            PageTextChunk.objects.filter(snapshot=snapshot).delete()
        bulk = []
        for idx, content in enumerate(chunks):
            bulk.append(PageTextChunk(snapshot=snapshot, index=idx, content=content))
        PageTextChunk.objects.bulk_create(bulk)
    return len(chunks)
