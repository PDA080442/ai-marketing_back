from __future__ import annotations

import hashlib
import json
import os
import random
from typing import List

# Базовый пул (реальные строки Chromium/Chrome разных версий и платформ)
DEFAULT_UA_POOL: List[str] = [
    # Linux desktop
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    # Windows desktop
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    # macOS desktop
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_5) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_3) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
]


def _load_pool_from_env() -> List[str]:
    """
    Можно переопределить пул через JSON в переменной окружения UA_POOL_JSON
    """
    raw = os.getenv("UA_POOL_JSON")
    if not raw:
        return DEFAULT_UA_POOL
    try:
        data = json.loads(raw)
        if isinstance(data, list) and data:
            return [str(x) for x in data]
    except Exception:
        pass
    return DEFAULT_UA_POOL


def pick_user_agent(token: str | None, url: str | None = None) -> str:
    """
    Выбор UA по стратегии:
        deterministic (по умолчанию): стабильный выбор по (token|url)
        random: случайный выбор из пула

    Стратегия задаётся UA_STRATEGY в .env: deterministic | random
    """
    pool = _load_pool_from_env()
    strategy = (os.getenv("UA_STRATEGY") or "deterministic").lower()
    if strategy == "random":
        return random.choice(pool)

    # deterministic: стабильный для одного пользователя и URL
    key = f"{token or ''}|{url or ''}"
    h = hashlib.sha256(key.encode("utf-8")).digest()
    idx = h[0] % len(pool)
    return pool[idx]
