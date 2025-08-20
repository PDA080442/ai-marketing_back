# crawl/services/ai/mistral_client.py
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

    def chat(self, messages: List[Dict[str, Any]]) -> str:
        """
        Делает запрос к OpenRouter Chat Completions и возвращает контент строки.
        """
        url = f"{self.BASE_URL}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": messages,
        }

        resp = requests.post(url, headers=headers, json=payload, timeout=60)
        if resp.status_code != 200:
            raise RuntimeError(f"API error {resp.status_code}: {resp.text}")

        data = resp.json()
        return data["choices"][0]["message"]["content"]


def chat_json(messages: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Вызывает MistralClient.chat(messages) и приводит результат к dict.
    Гарантирует наличие problems[], recommendations[], score{"score": number}.
    """
    client = MistralClient()
    resp = client.chat(messages)  # строка JSON от LLM

    # нормализация
    if isinstance(resp, str):
        text = resp.strip()
        if not text:
            raise ValueError("Empty response from Mistral")

        # убираем возможные markdown-ограды ```json ... ```
        if text.startswith("```"):
            text = text.replace("```json", "```").replace("```JSON", "```")
            text = text.replace("```", "").strip()

        print("RAW LLM RESPONSE >>>", text[:500])

        try:
            data = json.loads(text)
        except Exception:
            # fallback: вырезаем первый {...}
            start, end = text.find("{"), text.rfind("}")
            if start != -1 and end != -1 and end > start:
                try:
                    data = json.loads(text[start : end + 1])
                except Exception:
                    data = {
                        "problems": [],
                        "recommendations": [],
                        "score": {"score": 60.0},
                    }
            else:
                data = {"problems": [], "recommendations": [], "score": {"score": 60.0}}

    elif isinstance(resp, dict):
        data = resp
    else:
        raise ValueError(f"Unsupported response type: {type(resp)}")

    # проверка обязательных ключей
    for k in REQUIRED_TOP_KEYS:
        if k not in data:
            raise ValueError(f"Missing top-level key: {k}")

    # нормализация проблем/рекомендаций
    if not isinstance(data["problems"], list):
        data["problems"] = []
    if not isinstance(data["recommendations"], list):
        data["recommendations"] = []

    # нормализация score
    sc = data.get("score")
    if isinstance(sc, (int, float, str)):
        try:
            data["score"] = {"score": float(sc)}
        except Exception:
            data["score"] = {"score": 60.0}
    elif isinstance(sc, dict):
        inner = sc.get("score")
        try:
            data["score"] = {"score": float(inner)}
        except Exception:
            data["score"] = {"score": 60.0}
    else:
        data["score"] = {"score": 60.0}

    return data
