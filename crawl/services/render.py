# crawl/services/render.py
from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from playwright.sync_api import sync_playwright, Error as PWError


# ---- Конфиги из .env (ничего не меняем, только читаем) ----------------------

HEADLESS = bool(int(os.getenv("PLAYWRIGHT_HEADLESS", "1")))
NAV_TIMEOUT = int(os.getenv("PLAYWRIGHT_NAV_TIMEOUT", "45000"))
BLOCK_ASSETS = bool(int(os.getenv("PLAYWRIGHT_BLOCK_ASSETS", "0")))

# Куда складывать скриншоты:
# MEDIA_ROOT/screenshots/ (если MEDIA_ROOT не задан — ./media/screenshots)
_DEFAULT_MEDIA = Path(__file__).resolve().parents[2] / "media"
MEDIA_ROOT = Path(getattr(settings, "MEDIA_ROOT", _DEFAULT_MEDIA))
SCREEN_DIR = Path(getattr(settings, "SCREENSHOTS_DIR", MEDIA_ROOT / "screenshots"))
SCREEN_DIR.mkdir(parents=True, exist_ok=True)


# ---- Типы/исключения --------------------------------------------------------


@dataclass
class RenderResult:
    final_url: str
    http_status: int | None
    html: str
    text: str
    user_agent: str
    screenshot: str  # относительный путь от MEDIA_ROOT либо абсолютный; "" если нет


class RenderError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


# ---- Вспомогательное --------------------------------------------------------


def _safe_png_name(url: str) -> str:
    """Читаемое имя файла: <host>-<YYYYmmdd-HHMMSS>-<rand8>.png"""
    u = urlparse(url)
    host = (u.netloc or "page").replace(":", "_")
    ts = time.strftime("%Y%m%d-%H%M%S")
    return f"{host}-{ts}-{uuid.uuid4().hex[:8]}.png"


# ---- Основной рендер --------------------------------------------------------


def render_page(
    url: str,
    *,
    user_agent: str | None = None,
    make_screenshot: bool = True,
) -> RenderResult:
    """
    Рендерит страницу Chromium (Playwright) и возвращает HTML/текст/статус.
    Если make_screenshot=True — делает полноэкранный PNG и возвращает путь.
    """
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=HEADLESS, args=["--no-sandbox"])
            context = (
                browser.new_context(user_agent=user_agent)
                if user_agent
                else browser.new_context()
            )
            page = context.new_page()

            # Можно отключить тяжёлые ресурсы (кроме изображений — для скриншота оставляем)
            if BLOCK_ASSETS:

                def route_handler(route):
                    req = route.request
                    if req.resource_type in ("font", "media"):
                        return route.abort()
                    return route.continue_()

                page.route("**/*", route_handler)

            page.set_default_navigation_timeout(NAV_TIMEOUT)
            page.set_viewport_size({"width": 1440, "height": 900})

            resp = page.goto(url, wait_until="domcontentloaded")
            # try дождаться «networkidle» — не критично для PoC
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass

            final_url = page.url
            status = resp.status if resp else None
            html = page.content()
            try:
                text = page.inner_text("body")
            except Exception:
                text = ""

            screenshot_path = ""
            if make_screenshot:
                fname = _safe_png_name(final_url)
                full = SCREEN_DIR / fname
                page.screenshot(path=str(full), full_page=True, type="png")
                # предпочтительно хранить относительный путь от MEDIA_ROOT
                try:
                    screenshot_path = str(full.relative_to(MEDIA_ROOT))
                except Exception:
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
        raise RenderError(
            "playwright_error", f"Playwright error for {url}: {e}"
        ) from None
    except Exception as e:  # noqa: BLE001 — для PoC допустимо
        raise RenderError("nav_timeout", f"Navigation error for {url}: {e}") from None
