"""
Тонкая обёртка над OpenRouter (Mistral) + робастная нормализация ответа

Ключевые идеи:
    Не падать при сетевых/квотных/форматных ошибках → всегда отдавать валидный dict
    Поддерживать минимально-достаточные поля:
        problems: list
        recommendations: list
        score: {"score": float}
    Добавлять отладочную секцию __debug (не влияет на остальной пайплайн)
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, TypedDict

import requests

# Обязательные верхнеуровневые ключи
REQUIRED_TOP_KEYS = ("problems", "recommendations", "score")

# Дефолтный полезный груз при фоллбэке
DEFAULT_PAYLOAD: Dict[str, Any] = {
    "problems": [],
    "recommendations": [],
    "score": {"score": 60.0},
}

# Включение подробных логов (печать в stdout)
AI_DEBUG = os.getenv("AI_DEBUG", "0") not in ("", "0", "false", "False")


# ---------------------------------------------------------------------------
# Типы для ясности
# ---------------------------------------------------------------------------


class Message(TypedDict):
    role: str
    content: str


# ---------------------------------------------------------------------------
# Низкоуровневая обёртка над OpenRouter Chat Completions
# ---------------------------------------------------------------------------


class MistralClient:
    """
    Мини-клиент для вызова chat completions через OpenRouter

    Инварианты:
        При выключенном ключе или любой ошибке возвращается пустая строка.
        В полях last_status/last_err копится диагностика последнего запроса.
    """

    BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")

    def __init__(self) -> None:
        self.api_key: Optional[str] = os.getenv("OPENROUTER_API_KEY")
        self.model: str = os.getenv("OPENROUTER_MODEL", "mistralai/mistral-nemo:free")
        self.enabled: bool = bool(self.api_key)
        self.timeout: float = float(os.getenv("OPENROUTER_TIMEOUT", "60"))

        # Диагностика последнего запроса
        self.last_status: Optional[int | str] = None
        self.last_err: Optional[str] = None
        self.last_url: Optional[str] = None

    def chat(self, messages: List[Message]) -> str:
        """
        Возвращает строку content первого choice, либо "" при любой ошибке
        Не бросает исключений наружу

        Диагностика:
            self.last_status := HTTP-код, "DISABLED" или "EXC"
            self.last_err    := текст последней ошибки (обрезанный)
        """
        if not self.enabled:
            self.last_status = "DISABLED"
            self.last_err = "No OPENROUTER_API_KEY"
            return ""

        try:
            url = f"{self.BASE_URL}/chat/completions"
            self.last_url = url

            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                # Рекомендованные заголовки OpenRouter (не обязательны, но полезны)
                "HTTP-Referer": os.getenv("OPENROUTER_REFERRER", "http://localhost"),
                "X-Title": os.getenv("OPENROUTER_TITLE", "marketing-backend"),
            }
            payload = {"model": self.model, "messages": messages}

            resp = requests.post(
                url, headers=headers, json=payload, timeout=self.timeout
            )
            self.last_status = resp.status_code

            if resp.status_code != 200:
                self.last_err = (resp.text or "")[:400]
                if AI_DEBUG:
                    print(f"[LLM] HTTP {resp.status_code}: {self.last_err}")
                return ""

            data = resp.json()
            text = (data.get("choices") or [{}])[0].get("message", {}).get(
                "content", ""
            ) or ""
            if not text:
                self.last_err = "Empty choices/message.content"
            return text

        except Exception as e:  # noqa: BLE001
            self.last_status = "EXC"
            self.last_err = f"{type(e).__name__}: {e}"
            if AI_DEBUG:
                print(f"[LLM] Exception: {self.last_err}")
            return ""


# ---------------------------------------------------------------------------
# Парсинг и нормализация
# ---------------------------------------------------------------------------


def _strip_md_fences(text: str) -> str:
    """
    Убираем ограды ```json ... ``` / ```JSON ... ``` / ``` ... ```
    """
    t = text.strip()
    if not t.startswith("```"):
        return t
    return (
        t.replace("```json", "```").replace("```JSON", "```").replace("```", "").strip()
    )


def _try_parse_json(text: str) -> Dict[str, Any]:
    """
    Робастный парсер: сначала прямая попытка, затем попытка вырезать первый {...} из строки
    Возвращает {} при неудаче
    """
    t = (text or "").strip()
    if not t:
        return {}

    t = _strip_md_fences(t)

    # Прямая попытка
    try:
        return json.loads(t)
    except Exception:
        pass

    # Попытка вырезать первый JSON-блок
    start, end = t.find("{"), t.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(t[start : end + 1])
        except Exception:
            return {}
    return {}


def _normalize_payload(raw: Dict[str, Any]) -> Dict[str, Any]:
    """
    Гарантируем схему ответа и корректные типы
        problems/recommendations → list
        score -> {"score": float} (иначе дефолт 60.0)
        добавляем недостающие топ-ключи из DEFAULT_PAYLOAD
    """
    data: Dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}

    # Добиваем обязательные ключи дефолтами
    for k in REQUIRED_TOP_KEYS:
        data.setdefault(k, DEFAULT_PAYLOAD[k])

    # Списки
    if not isinstance(data["problems"], list):
        data["problems"] = []
    if not isinstance(data["recommendations"], list):
        data["recommendations"] = []

    # Балл
    sc = data.get("score")
    val = sc.get("score") if isinstance(sc, dict) else sc
    try:
        data["score"] = {"score": float(val)}
    except Exception:
        data["score"] = {"score": 60.0}

    return data


# ---------------------------------------------------------------------------
# Публичная точка входа
# ---------------------------------------------------------------------------


def chat_json(messages: List[Message]) -> Dict[str, Any]:
    """
    Высокоуровневый вызов LLM:
        делает запрос
        пытается распарсить/нормализовать
        никогда не бросает исключений
        добавляет диагностическое поле __debug (не используется остальным кодом)
    """
    client = MistralClient()
    resp_text = client.chat(messages)  # строка (может быть пустой)

    if resp_text and AI_DEBUG:
        print("RAW LLM RESPONSE >>>", resp_text[:500])

    parsed = _try_parse_json(resp_text)
    data = _normalize_payload(parsed if parsed else DEFAULT_PAYLOAD)

    # Диагностика - прозрачная для пайплайна
    data["__debug"] = {
        "llm_enabled": client.enabled,
        "model": client.model,
        "status": client.last_status,
        "error": client.last_err,
        "raw_len": len(resp_text or ""),
    }
    return data
