from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional, List

from playwright.sync_api import (
    sync_playwright,
    Error as PWError,
    TimeoutError as PWTimeoutError,
)


# Публичные типы результата/ошибки


@dataclass
class RenderResult:
    """То, что может приходить от браузера"""

    url: str  # исходный URL
    final_url: str  # финальный URL
    http_status: Optional[int]  # HTTP-код ответа (если доступен)
    html: str  # полный HTML после рендера (DOM)
    text: str  # видимый текст страницы
    user_agent: str  # UA, с которым ходили
    warnings: List[str] = field(default_factory=list)


class RenderError(Exception):
    """Удобная ошибка с кодом (для записи в БД/лог)"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# Внутренние настройки из ENV


def _env_bool(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).lower() not in {"0", "false", "no", ""}


HEADLESS = _env_bool("PLAYWRIGHT_HEADLESS", "1")
BLOCK_ASSETS = _env_bool("PLAYWRIGHT_BLOCK_ASSETS", "1")
NAV_TIMEOUT_MS = int(os.getenv("PLAYWRIGHT_NAV_TIMEOUT", "15000"))

# Базовый пул UA на будущее (пока один)
DEFAULT_UA = os.getenv(
    "PLAYWRIGHT_UA",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
)


# Вспомогательные фильтры

_ASSET_EXT = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".svg",
    ".ico",
    ".bmp",
    ".tiff",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".mp4",
    ".webm",
    ".mp3",
    ".avi",
    ".zip",
    ".rar",
    ".7z",
    ".pdf",
)


def _should_block(url: str) -> bool:
    """Блокируем тяжелые ассеты для ускорения рендера"""
    u = url.split("?", 1)[0].lower()
    return u.endswith(_ASSET_EXT)


# Основная функция рендера


def render_page(
    url: str,
    user_agent: Optional[str] = None,
    block_assets: Optional[bool] = None,
    nav_timeout_ms: Optional[int] = None,
) -> RenderResult:
    """
    Рендерит страницу в Chromium и возвращает DOM, текст и финальный URL
        Навигация: сначала 'domcontentloaded', затем даём сети успокоиться
        Блокировка ассетов по расширениям
        Все параметры по умолчанию читаются из ENV
    """

    ua = user_agent or DEFAULT_UA
    block = BLOCK_ASSETS if block_assets is None else block_assets
    timeout = NAV_TIMEOUT_MS if nav_timeout_ms is None else nav_timeout_ms

    try:
        with sync_playwright() as p:
            # В контейнерах часто требуется --no-sandbox
            browser = p.chromium.launch(
                headless=HEADLESS,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            try:
                context = browser.new_context(user_agent=ua)
                page = context.new_page()

                # лёгкая блокировка ассетов
                if block:
                    page.route(
                        "**/*",
                        lambda route: (
                            route.abort()
                            if _should_block(route.request.url)
                            else route.continue_()
                        ),
                    )

                # 1) идёт на страницу, ждёт DOM
                response = page.goto(
                    url, wait_until="domcontentloaded", timeout=timeout
                )

                # 2) короткая стабилизация сети
                try:
                    page.wait_for_load_state("networkidle", timeout=timeout // 2)
                except PWTimeoutError:
                    # Не критично — просто идёт дальше
                    pass

                final_url = page.url
                status = response.status if response else None

                # DOM (после выполнения JS)
                html = page.content()

                # Видимый текст документа
                text = page.evaluate(
                    "() => document.body ? document.body.innerText : ''"
                )

                return RenderResult(
                    url=url,
                    final_url=final_url,
                    http_status=status,
                    html=html,
                    text=text,
                    user_agent=ua,
                )

            finally:
                browser.close()

    except PWTimeoutError as e:
        raise RenderError("nav_timeout", f"Navigation timeout for {url}: {e}") from None
    except PWError as e:
        # Базовая ошибка Playwright (DNS, TLS, протокол и т.п.)
        raise RenderError(
            "playwright_error", f"Playwright error for {url}: {e}"
        ) from None
    except Exception as e:  # на всякий случай
        raise RenderError(
            "unknown_error", f"Unexpected render error for {url}: {e}"
        ) from None
