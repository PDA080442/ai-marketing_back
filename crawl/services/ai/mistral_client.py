# crawl/services/ai/mistral_client.py
import os
import requests
import json
from typing import Dict, Any, List

REQUIRED_TOP_KEYS = ("problems", "recommendations", "score")
DEFAULT_PAYLOAD = {"problems": [], "recommendations": [], "score": {"score": 60.0}}


class MistralClient:
    BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")

    def __init__(self):
        self.api_key = os.getenv("OPENROUTER_API_KEY")
        self.model = os.getenv("OPENROUTER_MODEL", "mistralai/mistral-nemo:free")
        self.enabled = bool(self.api_key)

    def chat(self, messages: List[Dict[str, Any]]) -> str:
        """
        Делает запрос к OpenRouter Chat Completions и возвращает контент строки.
        Если ключа нет или случилась ошибка сети — возвращает пустую строку.
        """
        if not self.enabled:
            return ""

        try:
            url = f"{self.BASE_URL}/chat/completions"
            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                # рекомендации OpenRouter — полезно иметь:
                "HTTP-Referer": os.getenv("OPENROUTER_REFERRER", "http://localhost"),
                "X-Title": os.getenv("OPENROUTER_TITLE", "marketing-backend"),
            }
            payload = {"model": self.model, "messages": messages}

            resp = requests.post(url, headers=headers, json=payload, timeout=60)
            if resp.status_code != 200:
                # не валим процесс — тихо фоллбечимся
                return ""
            data = resp.json()
            return (data.get("choices") or [{}])[0].get("message", {}).get(
                "content", ""
            ) or ""
        except Exception:
            return ""


def _try_parse_json(text: str) -> Dict[str, Any]:
    """Робастный парсер: убираем ```json/``` и вырезаем первый {...}."""
    t = (text or "").strip()
    if not t:
        return {}

    # убрать ограды ```json ... ```
    if t.startswith("```"):
        t = t.replace("```json", "```").replace("```JSON", "```")
        t = t.replace("```", "").strip()

    # сначала прямая попытка
    try:
        return json.loads(t)
    except Exception:
        pass

    # вырезать первую JSON-скобу
    start, end = t.find("{"), t.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(t[start : end + 1])
        except Exception:
            return {}
    return {}


def chat_json(messages: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Вызывает MistralClient.chat(messages) и приводит результат к dict.
    Никогда не бросает исключений наружу — всегда возвращает словарь.
    """
    try:
        client = MistralClient()
        resp_text = client.chat(messages)  # строка (может быть пустой)
        if resp_text:
            print("RAW LLM RESPONSE >>>", resp_text[:500])
        data = _try_parse_json(resp_text)

        # если не разобрали — дефолт
        if not isinstance(data, dict) or not data:
            return DEFAULT_PAYLOAD.copy()

        # наличие ключей
        for k in REQUIRED_TOP_KEYS:
            if k not in data:
                data[k] = DEFAULT_PAYLOAD[k]

        # типы списков
        if not isinstance(data["problems"], list):
            data["problems"] = []
        if not isinstance(data["recommendations"], list):
            data["recommendations"] = []

        # score нормализуем
        sc = data.get("score")
        if isinstance(sc, dict):
            val = sc.get("score")
        else:
            val = sc
        try:
            data["score"] = {"score": float(val)}
        except Exception:
            data["score"] = {"score": 60.0}

        return data
    except Exception:
        # железный фоллбек
        return DEFAULT_PAYLOAD.copy()
