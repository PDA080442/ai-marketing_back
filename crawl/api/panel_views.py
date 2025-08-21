# crawl/api/panel_views.py
from __future__ import annotations

import re
from typing import List

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiTypes

from crawl.models import PageSnapshot, PageTextChunk, Scan, CrawlJob
from crawl.services.dom import html_to_dom_tree
from crawl.services.head_scan import scan_head_extras  # добор из <head>
from crawl.services.text import extract_readable_chunks  # нормализация текста
from .panel_serializers import MetaItemSer, DomNodeSer, PageTextSer


# ---------- helpers ----------


def _latest_snapshot() -> PageSnapshot | None:
    return PageSnapshot.objects.order_by("-id").first()


def _norm_token(s: str) -> str:
    return (s or "").replace("-", "").strip()


def _with_dashes(t: str) -> str:
    t = (t or "").strip()
    if len(t) == 32:
        return f"{t[0:8]}-{t[8:12]}-{t[12:16]}-{t[16:20]}-{t[20:32]}"
    return t


def _normalize_lines(lines: List[str]) -> List[str]:
    """
    Делает из «слепленных» блоков аккуратные строки:
    - режет по \r?\n
    - схлопывает пробелы
    - выбрасывает пустые
    - очень длинные строки дополнительно режет по предложениям (.!?)
    - удаляет дубль-строки, сохраняя порядок
    """
    pieces: List[str] = []
    for s in lines or []:
        for part in re.split(r"[\r\n]+", s):
            part = re.sub(r"\s+", " ", part).strip()
            if not part:
                continue
            if len(part) > 800:
                # дополнительно порежем «портянку» по предложениям
                for sent in re.split(r"(?<=[\.\!\?])\s+", part):
                    sent = sent.strip()
                    if sent:
                        pieces.append(sent)
            else:
                pieces.append(part)

    seen: set[str] = set()
    out: List[str] = []
    for p in pieces:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _meta_items_from_snapshot(ps: PageSnapshot) -> List[dict]:
    items: list[dict] = []
    seen: set[str] = set()

    def push(name: str, value) -> None:
        if value is None:
            return
        key = str(name).strip()
        val = str(value).strip()
        if not key or not val:
            return
        sig = f"{key}={val}"
        if sig in seen:
            return
        seen.add(sig)
        items.append({"id": key, "name": key, "value": val})

    meta = ps.meta or {}

    for k in (
        "title",
        "description",
        "keywords",
        "robots",
        "viewport",
        "author",
        "generator",
    ):
        if k in meta:
            push(k, meta.get(k))

    links = meta.get("links", {}) or {}
    if "canonical" in links:
        push("canonical", links["canonical"])
    if "icon" in links:
        push("icon", links["icon"])
    alt = links.get("alternate", {}) or {}
    for lang, href in alt.items():
        push(f"alternate:{lang}", href)

    for group in ("og", "twitter", "ms", "apple"):
        g = meta.get(group, {}) or {}
        for k, v in g.items():
            push(f"{group}:{k}", v)

    special = {"links", "og", "twitter", "ms", "apple"}
    for k, v in meta.items():
        if k in special:
            continue
        if k in {
            "title",
            "description",
            "keywords",
            "robots",
            "viewport",
            "author",
            "generator",
        }:
            continue
        push(k, v)

    extras = scan_head_extras(ps.html or "")
    for k, v in extras:
        push(k, v)

    return items


# ---------- VIEWS ----------


@extend_schema(
    tags=["Panel"],
    summary="Get page metadata",
    description="Возвращает список метаданных из последнего снимка (ps.meta + добор из <head>).",
    responses={200: MetaItemSer(many=True)},
)
class MetadataView(APIView):
    """GET /panel/metadata/ → Array<MetaItem>"""

    def get(self, request):
        ps = _latest_snapshot()
        if not ps:
            return Response([], status=status.HTTP_200_OK)

        items = _meta_items_from_snapshot(ps)
        data = MetaItemSer(items, many=True).data
        return Response(data, status=status.HTTP_200_OK)


@extend_schema(
    tags=["Panel"],
    summary="Get DOM tree",
    description="Возвращает DOM-дерево из последнего снимка (облегчённая структура).",
    responses={200: DomNodeSer},
)
class DomView(APIView):
    """GET /panel/dom/ -> DomNode"""

    def get(self, request):
        ps = _latest_snapshot()
        if not ps:
            return Response(
                {"id": "empty", "tag": "document"}, status=status.HTTP_200_OK
            )
        tree = html_to_dom_tree(ps.html)
        data = DomNodeSer(tree).data
        return Response(data)


@extend_schema(
    tags=["Panel"],
    summary="Get extracted page text (merged for whole batch if token provided)",
    description=(
        "Если передан ?token= (uuid с/без дефисов), агрегирует текст по всем URL внутри батча "
        "(все CrawlJob, связанные со Scan(token)). Возвращает также разрез по страницам в поле `pages`."
    ),
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            required=False,
            description="Batch token (uuid с дефисами или 32-hex без дефисов).",
        ),
    ],
    responses={200: PageTextSer},
)
class TextView(APIView):
    """GET /panel/text/ -> { id: number, content: string[], pages?: [{job_id, snapshot_id, url, status, content[]}] }"""

    def get(self, request):
        raw_token = request.query_params.get("token") or ""
        token_norm = _norm_token(raw_token)

        # --- Агрегат по батчу, если есть токен ---
        if token_norm:
            td = _with_dashes(token_norm)
            scan = (
                Scan.objects.filter(token__in=[td, raw_token]).order_by("-id").first()
            )

            pages: list[dict] = []
            merged: list[str] = []

            if scan:
                jobs = CrawlJob.objects.filter(scan=scan).order_by("id")
                for job in jobs:
                    snap = PageSnapshot.objects.filter(job=job).order_by("-id").first()
                    raw_lines: List[str] = []

                    if snap:
                        qs = PageTextChunk.objects.filter(snapshot=snap).order_by(
                            "index"
                        )
                        if qs.exists():
                            raw_lines = list(qs.values_list("content", flat=True))
                        else:
                            txt = (snap.text or "").strip()
                            if txt:
                                raw_lines = extract_readable_chunks(txt)

                    norm_lines = _normalize_lines(raw_lines)
                    pages.append(
                        {
                            "job_id": job.id,
                            "snapshot_id": getattr(snap, "id", None),
                            "url": job.url,
                            "status": job.status,
                            "content": norm_lines,
                        }
                    )
                    merged.extend(norm_lines)

                payload = {
                    "id": scan.id,
                    "content": merged,
                    "pages": pages,
                    "pages_count": len(pages),
                }
                # PageTextSer совместим по основным полям; extra поля возвращаем как есть
                base = PageTextSer(
                    {"id": payload["id"], "content": payload["content"]}
                ).data
                base.update({"pages": pages, "pages_count": len(pages)})
                return Response(base)

            # Фоллбек: токенизированные чанки (старый путь)
            chunk_qs = PageTextChunk.objects.filter(token=token_norm).order_by("index")
            if chunk_qs.exists():
                norm = _normalize_lines([c.content for c in chunk_qs])
                return Response(PageTextSer({"id": 0, "content": norm}).data)

            return Response(PageTextSer({"id": 0, "content": []}).data)

        # --- Без токена: последний снапшот ---
        ps = _latest_snapshot()
        if not ps:
            return Response(PageTextSer({"id": 0, "content": []}).data)

        qs = PageTextChunk.objects.filter(snapshot=ps).order_by("index")
        if qs.exists():
            raw = [c.content for c in qs]
        else:
            raw = extract_readable_chunks(ps.text or "")

        content = _normalize_lines(raw)
        payload = {"id": ps.id, "content": content}
        return Response(PageTextSer(payload).data)
