# shim for legacy imports: from crawl.services.text import extract_readable_chunks
# старый код ожидал функцию в модуле text.py; теперь прокидываем из text_legacy.py
try:
    from .. import text_legacy as _legacy  # type: ignore

    extract_readable_chunks = getattr(_legacy, "extract_readable_chunks")
except Exception:
    # если функции нет — определим безопасную заглушку
    def extract_readable_chunks(text: str, *_, **__):
        return [text] if text else []
