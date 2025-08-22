from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from playwright.sync_api import sync_playwright, Error as PWError


# ───────────────────────── Конфигурация (из .env) ──────────────────────────
# ВАЖНО: оставляем семантику точь-в-точь как была (через int → bool),
# чтобы не менять поведение проекта

HEADLESS = bool(int(os.getenv("PLAYWRIGHT_HEADLESS", "1")))  # 1/0
NAV_TIMEOUT = int(os.getenv("PLAYWRIGHT_NAV_TIMEOUT", "45000"))  # мс
BLOCK_ASSETS = bool(int(os.getenv("PLAYWRIGHT_BLOCK_ASSETS", "0")))  # 1/0

# Куда складывать скриншоты:
# MEDIA_ROOT/screenshots/ (если MEDIA_ROOT не задан — ./media/screenshots)
_DEFAULT_MEDIA = Path(__file__).resolve().parents[2] / "media"
MEDIA_ROOT = Path(getattr(settings, "MEDIA_ROOT", _DEFAULT_MEDIA))
SCREEN_DIR = Path(getattr(settings, "SCREENSHOTS_DIR", MEDIA_ROOT / "screenshots"))
SCREEN_DIR.mkdir(parents=True, exist_ok=True)


# ────────────────────────── Типы/исключения ────────────────────────────────


@dataclass
class RenderResult:
    """
    Итог рендера одной страницы
        final_url: финальный адрес после редиректов
        http_status: HTTP-статус навигации (если известен)
        html: сериализованный HTML дерева документа
        text: текстовое содержимое <body> (если смогли получить)
        user_agent: использованный UA (пустая строка, если не задавали)
        screenshot: относительный путь (от MEDIA_ROOT) к PNG или абсолютный путь; "" если не делали
    """

    final_url: str
    http_status: int | None
    html: str
    text: str
    user_agent: str
    screenshot: str


class RenderError(Exception):
    """
    Унифицированная ошибка рендера
    code: короткий код ошибки (например, 'playwright_error' / 'nav_timeout')
    message: человекочитаемое описание
    """

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


# ────────────────────────── Вспомогательные ────────────────────────────────


def _safe_png_name(url: str) -> str:
    """
    Генерирует читаемое имя PNG:
        <host>-<YYYYmmdd-HHMMSS>-<rand8>.png
    """
    u = urlparse(url)
    host = (u.netloc or "page").replace(":", "_")
    ts = time.strftime("%Y%m%d-%H%M%S")
    return f"{host}-{ts}-{uuid.uuid4().hex[:8]}.png"


# ─────────────────────────── Основной рендер ───────────────────────────────


def render_page(
    url: str,
    *,
    user_agent: str | None = None,
    make_screenshot: bool = True,
) -> RenderResult:
    """
    Рендерит страницу в Chromium через Playwright и возвращает:
        HTML (page.content())
        текст body (page.inner_text("body")) — best effort
        HTTP-статус навигации (если доступен)
        финальный URL после редиректов
        (опционально) путь к полноэкранному PNG-скриншоту

    Параметры:
        user_agent — если задан, создаём контекст с конкретным UA
        make_screenshot — если True, делаем full_page скриншот

    Исключения:
        RenderError('playwright_error' | 'nav_timeout', <сообщение>) - оборачиваем любые сбои
    """
    try:
        with sync_playwright() as p:
            # Браузер без песочницы (частый кейс в контейнерах)
            browser = p.chromium.launch(headless=HEADLESS, args=["--no-sandbox"])
            context = (
                browser.new_context(user_agent=user_agent)
                if user_agent
                else browser.new_context()
            )
            page = context.new_page()

            # При желании можно отключить часть тяжелых ресурсов
            # Оставляем изображения для корректного скриншота
            if BLOCK_ASSETS:

                def route_handler(route):
                    req = route.request
                    # Блокируем шрифты/медиа. Скрипты и картинки пропускаем
                    if req.resource_type in ("font", "media"):
                        return route.abort()
                    return route.continue_()

                page.route("**/*", route_handler)

            # Времена ожидания и виртуальная ширина/высота окна
            page.set_default_navigation_timeout(NAV_TIMEOUT)
            page.set_viewport_size({"width": 1440, "height": 900})

            # Навигация: ждём DOMContentLoaded, затем пытаемся дождаться networkidle
            resp = page.goto(url, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                # Если страница «долго шумит» сетью - это не критично, просто идём дальше
                pass

            final_url = page.url
            status = resp.status if resp else None
            html = page.content()
            try:
                text = page.inner_text("body")
            except Exception:
                # Некоторые документы могут не иметь body или рендер блокируется - это не критично
                text = ""

            screenshot_path = ""
            if make_screenshot:
                fname = _safe_png_name(final_url)
                full = SCREEN_DIR / fname
                # Если скриншот не удастся, пусть это поднимет исключение:
                # в этом PoC логично упасть целиком, чтобы заметить проблему
                page.screenshot(path=str(full), full_page=True, type="png")
                # По возможности сохраняем относительный путь (от MEDIA_ROOT)
                try:
                    screenshot_path = str(full.relative_to(MEDIA_ROOT))
                except Exception:
                    # Если MEDIA_ROOT не общий предок (кастомный путь) - вернём абсолютный
                    screenshot_path = str(full)

            context.close()
            browser.close()

            return RenderResult(
                final_url=final_url,
                http_status=status,
                html=html,
                text=text,
                user_agent=user_agent or "",
                screenshot=screenshot_path,
            )

    except PWError as e:
        # Ошибки Playwright (краш браузера/контекста и т.п.)
        raise RenderError(
            "playwright_error", f"Playwright error for {url}: {e}"
        ) from None
    except Exception as e:  # noqa: BLE001 - оставляем общий перехват для PoC
        # Вся прочая навигационная экзотика - в единый код nav_timeout
        raise RenderError("nav_timeout", f"Navigation error for {url}: {e}") from None
