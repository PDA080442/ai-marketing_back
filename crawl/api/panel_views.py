# crawl/api/panel_views.py
from __future__ import annotations
from typing import List

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from drf_spectacular.utils import extend_schema, OpenApiResponse, OpenApiParameter


from crawl.models import PageSnapshot
from crawl.services.dom import html_to_dom_tree
from .panel_serializers import MetaTypeSer, DomNodeTypeSer, PageTextSer


def _latest_snapshot() -> PageSnapshot | None:
    return PageSnapshot.objects.order_by("-id").first()


@extend_schema(
    tags=["Panel"],
    summary="Get page metadata",
    description="Возвращает список метаданных из последнего снимка страницы",
    responses={200: MetaTypeSer(many=True)},
)
class MetadataView(APIView):
    """
    GET /panel/metadata/  -> Array<MetaType>
    Собираем метаданные из ps.meta + добираем из <head> HTML (meta, link, JSON-LD).
    """

    def get(self, request):
        ps = _latest_snapshot()
        if not ps:
            return Response([], status=status.HTTP_200_OK)

        meta = ps.meta or {}
        items: List[dict] = []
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

        # 1) То, что уже лежит в ps.meta (плоские ключи + группы)
        base_keys = (
            "title",
            "description",
            "keywords",
            "robots",
            "viewport",
            "author",
            "generator",
        )
        for k in base_keys:
            if k in meta:
                push(k, meta.get(k))

        links = meta.get("links", {})
        if isinstance(links, dict):
            if "canonical" in links:
                push("canonical", links["canonical"])
            if "icon" in links:
                push("icon", links["icon"])
            alt = links.get("alternate", {})
            if isinstance(alt, dict):
                for lang, href in alt.items():
                    push(f"alternate:{lang}", href)

        for group in ("og", "twitter", "ms", "apple"):
            g = meta.get(group, {})
            if isinstance(g, dict):
                for k, v in g.items():
                    push(f"{group}:{k}", v)

        special = {"links", "og", "twitter", "ms", "apple"}
        for k, v in meta.items():
            if k in special or k in base_keys:
                continue
            push(k, v)

        # 2) Добор из <head> HTML с помощью HTMLParser (надёжнее, чем regex)
        html = getattr(ps, "html", None)
        if html:
            try:
                import re
                from html.parser import HTMLParser
                from html import unescape
                import json

                # Возьмем только содержимое <head>, чтобы не грузить парсер
                head_match = re.search(
                    r"<head[^>]*>(.*?)</head>", html, flags=re.I | re.S
                )
                head = head_match.group(1) if head_match else html[:262_144]

                ALLOWED_LINK_RELS = {
                    "icon",
                    "canonical",
                    "alternate",
                    "apple-touch-icon",
                    "mask-icon",
                    "manifest",
                    "image_src",
                }

                class _HeadScanner(HTMLParser):
                    def __init__(self, on_kv):
                        super().__init__(convert_charrefs=True)
                        self.on_kv = on_kv
                        self._in_ldjson = False
                        self._ld_buf: list[str] = []

                    def handle_starttag(self, tag, attrs):
                        a = {k.lower(): v for k, v in attrs}
                        if tag.lower() == "meta":
                            # <meta charset="utf-8">
                            if "charset" in a and a["charset"]:
                                self.on_kv("charset", a["charset"])
                            # обычные мета-теги
                            nm = (
                                a.get("name")
                                or a.get("property")
                                or a.get("http-equiv")
                                or a.get("itemprop")
                            )
                            val = a.get("content")
                            if nm and val:
                                self.on_kv(unescape(nm), unescape(val))

                        elif tag.lower() == "link":
                            href = a.get("href")
                            rel_raw = (a.get("rel") or "").strip().lower()
                            if not href or not rel_raw:
                                return
                            # спецкейс: "shortcut icon"
                            if rel_raw == "shortcut icon":
                                rels = ["icon"]
                            else:
                                rels = [r.strip() for r in rel_raw.split() if r.strip()]

                            for rel in rels:
                                if rel not in ALLOWED_LINK_RELS:
                                    continue
                                if rel == "alternate":
                                    hreflang = (a.get("hreflang") or "").strip()
                                    key = (
                                        f"alternate:{hreflang}"
                                        if hreflang
                                        else "alternate"
                                    )
                                else:
                                    key = rel
                                self.on_kv(key, unescape(href))

                        elif tag.lower() == "script":
                            t = (a.get("type") or "").lower()
                            if t == "application/ld+json":
                                self._in_ldjson = True
                                self._ld_buf = []

                    def handle_data(self, data):
                        if self._in_ldjson:
                            self._ld_buf.append(data)

                    def handle_endtag(self, tag):
                        if tag.lower() == "script" and self._in_ldjson:
                            self._in_ldjson = False
                            raw = "".join(self._ld_buf).strip()
                            self._ld_buf = []
                            try:
                                obj = json.loads(raw)
                                self._emit_ld(obj)
                            except Exception:
                                pass

                    def _emit_ld(self, obj):
                        # Поддержим список скриптов и одиночный объект
                        def _emit_one(d):
                            if not isinstance(d, dict):
                                return
                            # Вытащим самые полезные поля
                            for k in (
                                "@type",
                                "name",
                                "description",
                                "url",
                                "image",
                                "datePublished",
                                "dateModified",
                            ):
                                if k in d:
                                    v = d[k]
                                    if isinstance(v, (list, tuple)):
                                        for i, vi in enumerate(v):
                                            self.on_kv(f"ldjson:{k}[{i}]", vi)
                                    else:
                                        self.on_kv(f"ldjson:{k}", v)
                            # Плоско пробежимся по publisher/author, если они словари
                            for rel in (
                                "publisher",
                                "author",
                                "creator",
                                "organization",
                            ):
                                if (
                                    rel in d
                                    and isinstance(d[rel], dict)
                                    and "name" in d[rel]
                                ):
                                    self.on_kv(f"ldjson:{rel}", d[rel]["name"])

                        if isinstance(obj, list):
                            for el in obj:
                                _emit_one(el)
                        else:
                            _emit_one(obj)

                def on_kv(k, v):
                    # Нормализуем "links:*" на случай, если такие ключи попадутся
                    if k.startswith("links:"):
                        tail = k.split(":", 1)[1]
                        if tail == "icon":
                            k = "icon"
                        elif tail == "canonical":
                            k = "canonical"
                        elif tail.startswith("alternate:"):
                            k = tail
                    push(k, v)

                parser = _HeadScanner(on_kv)
                parser.feed(head)
                parser.close()

            except Exception:
                # Не роняем процесс из-за кривого HTML
                pass

        data = MetaTypeSer(items, many=True).data
        return Response(data, status=status.HTTP_200_OK)


@extend_schema(
    tags=["Panel"],
    summary="Get DOM tree",
    description="Возвращает DOM-структуру (дерево) из последнего снимка страницы",
    responses={200: DomNodeTypeSer},
)
class DomView(APIView):
    """
    GET /panel/dom/  -> DomNodeType
    """

    def get(self, request):
        ps = _latest_snapshot()
        if not ps:
            return Response(
                {"id": "empty", "tag": "document"}, status=status.HTTP_200_OK
            )
        tree = html_to_dom_tree(ps.html)
        data = DomNodeTypeSer(tree).data
        return Response(data)


@extend_schema(
    tags=["Panel"],
    summary="Get extracted page text",
    description="Возвращает извлечённый из последнего снимка текст страницы",
    responses={200: PageTextSer},
)
class TextView(APIView):
    """
    GET /panel/text/ -> { id: number, content: string[] }
    """

    def get(self, request):
        import re

        ps = _latest_snapshot()
        if not ps:
            return Response(PageTextSer({"id": 0, "content": []}).data)

        raw = ps.text or ""

        # 1) нормализуем переносы строк
        txt = raw.replace("\r", "\n")
        txt = re.sub(r"\n{3,}", "\n\n", txt).strip()

        # 2) разбиваём на абзацы/строки
        paragraphs = [p.strip() for p in re.split(r"\n{2,}|\n", txt) if p.strip()]

        chunks: list[str] = []
        for p in paragraphs:
            # если абзац длинный — разбиваем на предложения по . ! ? …
            pieces = re.split(r"(?<=[\.\!\?…])\s+", p) if len(p) > 160 else [p]
            for s in pieces:
                s = s.strip()
                # отсеиваем мусор/очень короткие куски
                if len(s) < 8:
                    continue
                chunks.append(s)

        # 3) уберём дубли, сохраняя порядок
        seen: set[str] = set()
        dedup: list[str] = []
        for s in chunks:
            if s not in seen:
                seen.add(s)
                dedup.append(s)

        payload = {"id": ps.id, "content": dedup}
        return Response(PageTextSer(payload).data)
