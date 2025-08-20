# crawl/services/text/chunking.py
from __future__ import annotations
import re
from typing import List, Tuple, Optional


# Попытка точного подсчёта токенов, иначе — эвристика
def _get_token_counter():
    try:
        import tiktoken  # type: ignore

        enc = tiktoken.get_encoding("cl100k_base")

        def count_fn(text: str) -> int:
            return len(enc.encode(text))

        return count_fn, True
    except Exception:
        avg_chars_per_token = 4  # грубо для латиницы/цифр; для смешанных текстов 3-5

        def count_fn(text: str) -> int:
            return max(1, len(text) // avg_chars_per_token)

        return count_fn, False


count_tokens, _TOKENS_EXACT = _get_token_counter()

_SENT_SPLIT = re.compile(r"(?<=[\.\!\?\n])\s+")


def _normalize(text: str) -> str:
    # легкая нормализация: убрать мусорные пробелы
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def split_into_sentences(text: str) -> List[str]:
    text = _normalize(text)
    parts = _SENT_SPLIT.split(text)
    # склейка слишком коротких хвостов
    out: List[str] = []
    buf = []
    for p in parts:
        s = p.strip()
        if not s:
            continue
        buf.append(s)
        if len(" ".join(buf)) > 120:  # эвристика
            out.append(" ".join(buf))
            buf = []
    if buf:
        out.append(" ".join(buf))
    return out


def greedy_pack(
    sentences: List[str],
    max_tokens: int,
    min_tokens: int = 200,
    overlap_sentences: int = 1,
) -> List[str]:
    """
    Собираем чанки по предложениям, не превышая max_tokens.
    Минимизируем недозаполненность (min_tokens) и даём перекрытие overlap_sentences.
    """
    chunks: List[str] = []
    i = 0
    n = len(sentences)

    while i < n:
        current: List[str] = []
        tok_sum = 0
        j = i
        while j < n:
            candidate = current + [sentences[j]]
            cand_text = " ".join(candidate)
            cand_tokens = count_tokens(cand_text)
            if cand_tokens > max_tokens:
                break
            current = candidate
            tok_sum = cand_tokens
            j += 1

        # если вообще не влезло ни одно предложение — форс-делим внутри
        if not current:
            # жёсткий отрезок по символам
            hard = sentences[j]
            # двигаем правую границу по токенам/символам
            lo, hi = 1, len(hard)
            best = 0
            while lo <= hi:
                mid = (lo + hi) // 2
                cand = hard[:mid]
                if count_tokens(cand) <= max_tokens:
                    best = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            piece = hard[: max(1, best)]
            chunks.append(piece.strip())
            # перекрытие внутри одного предложения не даём; двигаем курсор
            # остаток предложения возвращаем в список
            rest = hard[len(piece) :].strip()
            sentences[j] = rest if rest else ""
            if not sentences[j]:
                j += 1
            i = j
            continue

        # если недобор и можно прихватить ещё — уже нельзя (упрёмся в max), поэтому принимаем
        chunk_text = " ".join(current).strip()
        if tok_sum < min_tokens and j < n:
            # попробуем одно доп.предложение, если влезет
            extra = sentences[j]
            if count_tokens(chunk_text + " " + extra) <= max_tokens:
                chunk_text = (chunk_text + " " + extra).strip()
                j += 1

        chunks.append(chunk_text)

        # перекрытие: вернёмся на overlap_sentences назад
        if overlap_sentences > 0:
            i = max(j - overlap_sentences, i + 1)
        else:
            i = j

    # финальная чистка
    return [c for c in (c.strip() for c in chunks) if c]


def make_chunks_from_text(
    text: str,
    max_tokens: int = 1200,
    min_tokens: int = 300,
    overlap_sentences: int = 1,
) -> List[str]:
    if not text or not text.strip():
        return []
    sentences = split_into_sentences(text)
    if not sentences:
        return []
    return greedy_pack(
        sentences=sentences,
        max_tokens=max_tokens,
        min_tokens=min_tokens,
        overlap_sentences=overlap_sentences,
    )
