from __future__ import annotations

import re
from typing import List


def extract_readable_chunks(
    raw: str, *, min_len: int = 8, long_thresh: int = 160
) -> List[str]:
    """
    Нормализует текст, разбивает на абзацы/предложения, удаляет мусор и дублирование
    - min_len: минимальная длина куска
    - long_thresh: с какой длины абзац режем на предложения
    """
    if not raw:
        return []

    txt = raw.replace("\r", "\n")
    txt = re.sub(r"\n{3,}", "\n\n", txt).strip()

    paragraphs = [p.strip() for p in re.split(r"\n{2,}|\n", txt) if p.strip()]

    chunks: list[str] = []
    for p in paragraphs:
        pieces = re.split(r"(?<=[\.\!\?…])\s+", p) if len(p) > long_thresh else [p]
        for s in pieces:
            s = s.strip()
            if len(s) >= min_len:
                chunks.append(s)

    # дедуп с сохранением порядка
    seen: set[str] = set()
    dedup: list[str] = []
    for s in chunks:
        if s not in seen:
            seen.add(s)
            dedup.append(s)

    return dedup
