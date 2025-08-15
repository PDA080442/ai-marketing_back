"""
Нормализация и валидация URL для PoC.
— добавляет схему https:// при отсутствии
— приводит схему/host к нижнему регистру
— конвертирует unicode-домены в punycode (IDNA)
— чистит фрагмент (#...)
— кодирует путь/квери
— проверяет схему, наличие хоста, длину, приватные адреса
"""

from __future__ import annotations

import ipaddress
import re
from typing import Optional, Tuple
from urllib.parse import urlsplit, urlunsplit, quote, urlencode, parse_qsl

# Константы/правила
ALLOWED_SCHEMES = {"http", "https"}
MAX_URL_LEN = 2048
ALLOW_PRIVATE = True  # для локального PoC часто удобно разрешить localhost/частные сети


_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+\-.]*://")


def _ensure_scheme(s: str) -> str:
    """Если в строке нет схемы — подставляет https://"""
    return s if _SCHEME_RE.match(s) else f"https://{s}"


def _idna(host: str) -> str:
    """Преобразует unicode-домен в punycode. Порт не трогаем."""
    if not host:
        return host
    # host может содержать :port — отделяет порт и кодирует только имя хоста.
    if ":" in host and not host.startswith("["):  # не IPv6 в []
        name, port = host.split(":", 1)
        return f"{name.encode('idna').decode('ascii')}:{port}"
    # IPv6 в квадратных скобках оставляет как есть.
    if host.startswith("[") and host.endswith("]"):
        return host
    return host.encode("idna").decode("ascii")


def _encode_path(path: str) -> str:
    """Процент-кодирование пути. По умолчанию делает хотя бы '/' и безопасные символы."""
    path = path or "/"
    return quote(path, safe="/:@-._~")  # не кодирует базовые безопасные символы


def _encode_query(raw_query: str) -> str:
    """
    Нормализует query:
    - разбирает пары, затем собираем обратно (корректное кодирование)
    - порядок пар сохранится для одинаковых ключей (doseq=True)
    Если query нестандартный — вернётся корректно закодированная строка.
    """
    if not raw_query:
        return ""
    pairs = parse_qsl(raw_query, keep_blank_values=True)
    return urlencode(pairs, doseq=True)


def _is_private_host(hostname: str) -> bool:
    """
    Проверяет приватные/локальные адреса. Для доменных имён не резолвим DNS — только IP.
    """
    if not hostname:
        return False
    # Удалит скобки IPv6 и порт
    h = hostname
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if ":" in h and h.count(":") == 1 and not ":" in h.split(":")[0]:
        # имя: порт — оставим только имя
        h = h.split(":", 1)[0]
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False  # это доменное имя — не считает приватным без резолва
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
    )


def normalize_url(raw: str) -> Tuple[bool, Optional[str], Optional[str]]:
    """
    Возвращает (ok, normalized, reason).
    reason ∈ {empty, disallowed_scheme, empty_host, too_long, private_address}
    """
    if raw is None:
        return False, None, "empty"
    s = raw.strip()
    if not s:
        return False, None, "empty"

    s = _ensure_scheme(s)

    parts = urlsplit(s)
    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        return False, None, "disallowed_scheme"

    # netloc может содержать логин/пароль/порт — возьмём hostname/port от urlsplit
    hostname = (parts.hostname or "").lower()
    if not hostname:
        return False, None, "empty_host"

    # Применяем IDNA только к имени хоста, порт добавим отдельно
    host_idna = _idna(hostname)
    netloc = host_idna
    if parts.port:
        netloc = f"{host_idna}:{parts.port}"
    # Логин/пароль в URL не поддерживаем в PoC специально (безопаснее). Если надо — добавь.

    # Приватные сети — блокируем, если ALLOW_PRIVATE=False
    if not ALLOW_PRIVATE and _is_private_host(hostname):
        return False, None, "private_address"

    path = _encode_path(parts.path)
    query = _encode_query(parts.query)

    normalized = urlunsplit((scheme, netloc, path, query, ""))  # фрагмент убираем

    if len(normalized) > MAX_URL_LEN:
        return False, None, "too_long"

    return True, normalized, None
