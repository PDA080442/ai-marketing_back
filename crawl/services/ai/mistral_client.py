import os
import requests


class MistralClient:
    BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")

    def __init__(self):
        self.api_key = os.getenv("OPENROUTER_API_KEY")
        self.model = os.getenv("OPENROUTER_MODEL", "mistralai/mistral-nemo:free")
        if not self.api_key:
            raise ValueError("OPENROUTER_API_KEY is not set")

    def chat(self, messages):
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
        return data["choices"][0]["message"]["content"]
