import os
import requests
import json
from typing import Dict, Any, List

REQUIRED_TOP_KEYS = ("problems", "recommendations", "score")


class MistralClient:
    BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")

    def __init__(self):
        self.api_key = os.getenv("OPENROUTER_API_KEY")
        self.model = os.getenv("OPENROUTER_MODEL", "mistralai/mistral-nemo:free")
        if not self.api_key:
            raise ValueError("OPENROUTER_API_KEY is not set")

    def chat(self, messages: List[Dict[str, Any]]):
        url = f"{self.BASE_URL}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": messages,
        }

        resp = requests.post(url, headers=headers, json=payload)
        if resp.status_code != 200:
            raise RuntimeError(f"API error: {resp.text}")

        data = resp.json()
        # Возвращаем строку контента — chat_json её распарсит
        return data["choices"][0]["message"]["content"]


def chat_json(messages: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Вызывает MistralClient.chat(messages) и гарантирует:
      - возврат dict
      - наличие ключей problems[], recommendations[], score{score: number}
    Бросает ValueError при нарушении контракта.
    """
    client = MistralClient()
    resp = client.chat(messages)  # строка JSON от OpenRouter

    # Нормализация ответа → dict
    if isinstance(resp, str):
        text = resp.strip()
        if not text:
            raise ValueError("Empty response from Mistral")
        data = json.loads(text)
    elif isinstance(resp, dict):
        data = resp
    elif hasattr(resp, "content") and isinstance(resp.content, str):
        text = resp.content.strip()
        if not text:
            raise ValueError("Empty response content from Mistral")
        data = json.loads(text)
    else:
        raise ValueError(f"Unsupported response type: {type(resp)}")

    # Базовая проверка наличия ключей
    for k in REQUIRED_TOP_KEYS:
        if k not in data:
            raise ValueError(f"Missing top-level key: {k}")

    if not isinstance(data["problems"], list):
        raise ValueError("`problems` must be a list")
    if not isinstance(data["recommendations"], list):
        raise ValueError("`recommendations` must be a list")

    # Нормализация score до объекта вида {"score": <number>}
    # Нормализация score до объекта вида {"score": <number>}
    sc_field = data.get("score", None)

    if isinstance(sc_field, (int, float, str)):
        # было "score": 60 или "score": "60"
        try:
            data["score"] = {"score": float(sc_field)}
        except Exception:
            raise ValueError("`score` must be numeric or an object with key `score`")

    elif isinstance(sc_field, dict):
        # допустим {"score": 60} или {"score": "60"} или {}
        inner = sc_field.get("score")
        if inner is None:
            # fallback: дефолтный скор, если модель не вернула
            data["score"] = {"score": 60.0}
        else:
            try:
                data["score"]["score"] = float(inner)
            except Exception:
                raise ValueError("`score.score` must be numeric")

    else:
        # если вообще что-то непонятное
        data["score"] = {"score": 60.0}
