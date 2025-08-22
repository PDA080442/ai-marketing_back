from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple

from django.db.models import QuerySet
from rest_framework import serializers

from crawl.models import (
    PageTextChunk,
    Problem,
    ProblemScore,
    Recommendation,
    PageSnapshot,
    CrawlJob,
    Scan,
)


# ============================== Общие утилиты ==============================


def _norm_token(s: str) -> str:
    """Нормализуем токен: убираем дефисы и пробелы"""
    return (s or "").replace("-", "").strip()


def _with_dashes(t: str) -> str:
    """32-символьный hex -> UUID с дефисами (для поиска Scan.token)"""
    t = (t or "").strip()
    if len(t) == 32:
        return f"{t[0:8]}-{t[8:12]}-{t[12:16]}-{t[16:20]}-{t[20:32]}"
    return t


def _truthy(v: str | None) -> bool:
    """Интерпретация булевых query-значений"""
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


# ============================ Базовые сериализаторы =========================


class PageTextChunkSerializer(serializers.ModelSerializer):
    class Meta:
        model = PageTextChunk
        fields = ["id", "content", "index"]


class ProblemSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="ext_id", read_only=True)

    class Meta:
        model = Problem
        fields = [
            "id",
            "title",
            "details",
            "severity",
            "category",
            "selector",
            "occurrences",
            "excerpt",
        ]


class ProblemScoreSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProblemScore
        fields = ["score"]


class RecommendationSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="ext_id")

    class Meta:
        model = Recommendation
        fields = [
            "id",
            "title",
            "details",
            "category",
            "priority",
            "impact",
            "effort",
            "excerpt",
        ]


# ======================= Query-валидаторы (панель/проблемы/реко) ============


class PanelTextQuerySer(serializers.Serializer):
    """
    Вход для /panel/text/:
        token: обязательный токен батча (в любом виде)
        all: если true — вернуть агрегат по всем страницам батча
    """

    token = serializers.CharField(required=True)
    all = serializers.BooleanField(required=False, default=False)

    def normalized(self) -> Tuple[str, bool, str, str]:
        """
        Возвращает: token_norm (без дефисов), want_all, token_raw, token_with_dashes
        """
        token_raw = self.validated_data["token"]
        token_norm = _norm_token(token_raw)
        token_dash = _with_dashes(token_norm)
        want_all = bool(self.validated_data.get("all") is True)
        return token_norm, want_all, token_raw, token_dash


class ProblemsQuerySer(serializers.Serializer):
    """
    Вход для /problems/list/ и /problems/score/:
    допускаем поиск по token И/ИЛИ snapshot_id/job_id/id (совместимость)
    """

    token = serializers.CharField(required=False, allow_blank=True)
    snapshot_id = serializers.IntegerField(required=False)
    job_id = serializers.IntegerField(required=False)
    id = serializers.IntegerField(required=False)

    def normalized(self) -> Dict[str, Any]:
        p = self.validated_data
        raw = p.get("token") or ""
        return {
            "token_raw": raw,
            "token_norm": _norm_token(raw),
            "token_dash": _with_dashes(_norm_token(raw)),
            "snapshot_id": p.get("snapshot_id") or p.get("id"),
            "job_id": p.get("job_id"),
        }


class RecommendationQuerySer(serializers.Serializer):
    """Вход для /recommendations/list/ - нужен token"""

    token = serializers.CharField(required=True)

    def normalized(self) -> Dict[str, str]:
        token_raw = self.validated_data["token"]
        token_norm = _norm_token(token_raw)
        return {
            "token_raw": token_raw,
            "token_norm": token_norm,
            "token_dash": _with_dashes(token_norm),
        }


class AnalyzeNowQuerySer(serializers.Serializer):
    """
    Вход для /problems/analyze/ (debug):
    можно передать token И/ИЛИ snapshot_id / job_id
    """

    token = serializers.CharField(required=False, allow_blank=True)
    snapshot_id = serializers.IntegerField(required=False)
    job_id = serializers.IntegerField(required=False)

    def normalized(self) -> Dict[str, Any]:
        p = self.validated_data
        raw = p.get("token") or ""
        return {
            "token_raw": raw,
            "token_norm": _norm_token(raw),
            "token_dash": _with_dashes(_norm_token(raw)),
            "snapshot_id": p.get("snapshot_id"),
            "job_id": p.get("job_id"),
        }


# ======================= «Построители» данных для вьюх ======================


class PanelTextOut(serializers.Serializer):
    """
    Выход для /panel/text/
    NB: Для режима агрегата в ответ дополнительно кладём "pages" и "pages_count",
    схема их не фиксирует жёстко, чтобы сохранить совместимость с фронтом
    """

    id = serializers.CharField()
    content = serializers.ListField(child=serializers.CharField())

    # --- Строим ответ (single/all) ---

    @classmethod
    def build_single(
        cls, token_norm: str, token_raw: str, token_dash: str
    ) -> Dict[str, Any]:
        """
        Режим одного снапшота: пытаемся найти чанки по token,
        иначе берём последний снапшот батча и его чанки/сырой текст
        """
        chunks = PageTextChunk.objects.filter(token=token_norm).order_by("index")
        if not chunks.exists():
            snap = (
                PageSnapshot.objects.filter(
                    job__scan__token__in=[token_dash, token_raw]
                )
                .order_by("-id")
                .first()
            )
            if snap:
                chunks = PageTextChunk.objects.filter(snapshot=snap).order_by("index")

        return {"id": token_norm, "content": [c.content for c in chunks]}

    @classmethod
    def build_aggregate(
        cls, token_norm: str, token_raw: str, token_dash: str
    ) -> Dict[str, Any]:
        """
        Режим агрегата: собираем все страницы батча (джобы), вытягиваем
        их последние снапшоты и текстовые фрагменты.
        """
        scan = (
            Scan.objects.filter(token__in=[token_dash, token_raw])
            .order_by("-id")
            .first()
        )
        pages: List[Dict[str, Any]] = []
        merged: List[str] = []

        if scan:
            jobs = CrawlJob.objects.filter(scan=scan).order_by("id")
            for job in jobs:
                snap = PageSnapshot.objects.filter(job=job).order_by("-id").first()
                lines: List[str] = []
                if snap:
                    qs = PageTextChunk.objects.filter(snapshot=snap).order_by("index")
                    if qs.exists():
                        lines = [c.content for c in qs]
                    elif (snap.text or "").strip():
                        lines = [snap.text.strip()]

                pages.append(
                    {
                        "job_id": job.id,
                        "snapshot_id": getattr(snap, "id", None),
                        "url": job.url,
                        "status": job.status,
                        "content": lines,
                    }
                )
                merged.extend(lines)
        else:
            # Фоллбек: соберём всё, что привязано к токену в чанках
            snap_ids = (
                PageTextChunk.objects.filter(token=token_norm)
                .values_list("snapshot_id", flat=True)
                .distinct()
            )
            snaps = PageSnapshot.objects.filter(id__in=snap_ids).order_by("id")
            for s in snaps:
                qs = PageTextChunk.objects.filter(snapshot=s).order_by("index")
                lines = [c.content for c in qs]
                merged.extend(lines)
                pages.append(
                    {
                        "job_id": s.job_id,
                        "snapshot_id": s.id,
                        "url": s.final_url or s.url,
                        "status": getattr(getattr(s, "job", None), "status", "done"),
                        "content": lines,
                    }
                )

        return {
            "id": token_norm,
            "content": merged,
            "pages": pages,
            "pages_count": len(pages),
        }


# --- Построители для Problems/Score/Recos ---


def build_problems_queryset(params: Dict[str, Any]) -> QuerySet[Problem]:
    """
    Возвращает QuerySet проблем по:
        token (прямое совпадение или через Scan -> все снапшоты батча),
        либо по snapshot_id/job_id
    Если ничего не найдено — пустой QuerySet
    """
    token_raw = params["token_raw"]
    token_norm = params["token_norm"]
    token_dash = params["token_dash"]
    snapshot_id = params["snapshot_id"]
    job_id = params["job_id"]

    base = Problem.objects.all()

    # 1) По токену
    if token_norm:
        qs_tok = base.filter(token=token_norm)
        if qs_tok.exists():
            return qs_tok.order_by("id")

        scan = (
            Scan.objects.filter(token__in=[token_dash, token_raw])
            .order_by("-id")
            .first()
        )
        if scan:
            snap_ids = (
                PageSnapshot.objects.filter(job__scan=scan)
                .values_list("id", flat=True)
                .distinct()
            )
            qs = base.filter(snapshot_id__in=snap_ids)
            if qs.exists():
                return qs.order_by("id")

    # 2) По snapshot_id / job_id
    if snapshot_id:
        qs = base.filter(snapshot_id=snapshot_id)
        if qs.exists():
            return qs.order_by("id")

    if job_id:
        snap_ids = PageSnapshot.objects.filter(job_id=job_id).values_list(
            "id", flat=True
        )
        qs = base.filter(snapshot_id__in=snap_ids)
        if qs.exists():
            return qs.order_by("id")

    return Problem.objects.none()


def build_scores(params: Dict[str, Any]) -> List[int]:
    """
    Возвращает список всех релевантных score:
        по token (прямо или через batched snapshots),
        либо по snapshot_id / job_id
    """
    token_raw = params["token_raw"]
    token_norm = params["token_norm"]
    token_dash = params["token_dash"]
    snapshot_id = params["snapshot_id"]
    job_id = params["job_id"]

    base = ProblemScore.objects.all()
    scores: List[int] = []

    if token_norm:
        qs_tok = base.filter(token=token_norm)
        if qs_tok.exists():
            return list(qs_tok.values_list("score", flat=True))

        scan = (
            Scan.objects.filter(token__in=[token_dash, token_raw])
            .order_by("-id")
            .first()
        )
        if scan:
            snap_ids = (
                PageSnapshot.objects.filter(job__scan=scan)
                .values_list("id", flat=True)
                .distinct()
            )
            return list(
                base.filter(snapshot_id__in=snap_ids).values_list("score", flat=True)
            )

    if snapshot_id:
        return list(
            base.filter(snapshot_id=snapshot_id).values_list("score", flat=True)
        )

    if job_id:
        snap_ids = PageSnapshot.objects.filter(job_id=job_id).values_list(
            "id", flat=True
        )
        return list(
            base.filter(snapshot_id__in=snap_ids).values_list("score", flat=True)
        )

    return scores


def build_recommendations_queryset(token_raw: str) -> QuerySet[Recommendation]:
    """
    Возвращает QuerySet рекомендаций:
        сперва прямое совпадение по token,
        иначе ищем Scan и берём все снапшоты батча
    """
    token_norm = _norm_token(token_raw)
    token_dash = _with_dashes(token_norm)

    if not token_norm:
        return Recommendation.objects.none()

    qs = Recommendation.objects.filter(token=token_norm)
    if qs.exists():
        return qs.order_by("id")

    scan = (
        Scan.objects.filter(token__in=[token_dash, token_raw]).order_by("-id").first()
    )
    if not scan:
        return Recommendation.objects.none()

    snap_ids = (
        PageSnapshot.objects.filter(job__scan=scan)
        .values_list("id", flat=True)
        .distinct()
    )
    return Recommendation.objects.filter(snapshot_id__in=snap_ids).order_by("id")
