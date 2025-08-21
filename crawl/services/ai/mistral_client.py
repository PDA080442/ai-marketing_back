# crawl/services/ai/mistral_client.py
import os
import requests
import json
from typing import Dict, Any, List, Optional

REQUIRED_TOP_KEYS = ("problems", "recommendations", "score")
DEFAULT_PAYLOAD = {"problems": [], "recommendations": [], "score": {"score": 60.0}}

AI_DEBUG = os.getenv("AI_DEBUG", "0") not in ("", "0", "false", "False")


class MistralClient:
    BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")

    def __init__(self):
        self.api_key = os.getenv("OPENROUTER_API_KEY")
        self.model = os.getenv("OPENROUTER_MODEL", "mistralai/mistral-nemo:free")
        self.enabled = bool(self.api_key)

        # Диагностика последнего запроса
        self.last_status: Optional[int | str] = None
        self.last_err: Optional[str] = None
        self.last_url: Optional[str] = None

    def chat(self, messages: List[Dict[str, Any]]) -> str:
        """
        Делает запрос к OpenRouter Chat Completions и возвращает контент строки.
        Если ключа нет или случилась ошибка сети — возвращает пустую строку,
        при этом поля last_status/last_err заполняются.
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
                # Рекомендованные заголовки OpenRouter (не обязательны)
                "HTTP-Referer": os.getenv("OPENROUTER_REFERRER", "http://localhost"),
                "X-Title": os.getenv("OPENROUTER_TITLE", "marketing-backend"),
            }
            payload = {"model": self.model, "messages": messages}

            resp = requests.post(url, headers=headers, json=payload, timeout=60)
            self.last_status = resp.status_code

            if resp.status_code != 200:
                # Не валим процесс — тихо фоллбэчимся, но сохраняем текст ошибки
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
        except Exception as e:
            self.last_status = "EXC"
            self.last_err = f"{type(e).__name__}: {e}"
            if AI_DEBUG:
                print(f"[LLM] Exception: {self.last_err}")
            return ""


def _try_parse_json(text: str) -> Dict[str, Any]:
    """Робастный парсер: убираем ```json/``` и вырезаем первый {...}."""
    t = (text or "").strip()
    if not t:
        return {}

    # убрать ограды ```json ... ```
    if t.startswith("```"):
        t = (
            t.replace("```json", "```")
            .replace("```JSON", "```")
            .replace("```", "")
            .strip()
        )

    # прямая попытка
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
    Добавляет поле __debug c диагностикой (игнорируется остальным кодом).
    """
    client = MistralClient()
    resp_text = client.chat(messages)  # строка (может быть пустой)

    if resp_text and AI_DEBUG:
        print("RAW LLM RESPONSE >>>", resp_text[:500])

    data = _try_parse_json(resp_text)

    if not isinstance(data, dict) or not data:
        data = DEFAULT_PAYLOAD.copy()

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

    # Диагностика: не влияет на остальной пайплайн
    data["__debug"] = {
        "llm_enabled": client.enabled,
        "model": client.model,
        "status": client.last_status,
        "error": client.last_err,
        "raw_len": len(resp_text or ""),
    }
    return data
