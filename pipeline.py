"""Збір усіх джерел у CSV. Помилка одного джерела не зупиняє інші."""

from __future__ import annotations

import importlib
import logging
from typing import Any

import storage
from config import Settings, now_kyiv

log = logging.getLogger(__name__)

OPTIONAL_SOURCES: dict[str, str] = {
    "gsc": "collector.gsc",
    "instagram": "collector.instagram",
    "facebook": "collector.facebook",
    # Пошук згадок за ключовими словами й хештегами -> data/mentions.csv
    "news": "collector.mentions.web",
    "telegram": "collector.mentions.telegram",
    "ig_search": "collector.mentions.instagram_web",
    "fb_search": "collector.mentions.facebook_web",
    "threads": "collector.mentions.threads_web",
    "tiktok": "collector.mentions.tiktok",
    # Власні акаунти УАЛ: підписники й активність -> data/accounts.csv
    "accounts": "collector.accounts",
}
MENTION_SOURCES: list[str] = ["news", "telegram", "ig_search", "fb_search", "threads", "tiktok"]
ALL_SOURCES: list[str] = ["trends", *OPTIONAL_SOURCES]
# Порядок збору: Google Новини перед Trends, бо Trends вичерпує ліміт запитів Google для цієї адреси
COLLECT_ORDER: list[str] = ["news", *(s for s in ALL_SOURCES if s != "news")]
SOURCE_TITLES: dict[str, str] = {
    "trends": "Google Trends",
    "gsc": "Google Search Console",
    "instagram": "Instagram API (кількість постів)",
    "facebook": "Facebook: власна сторінка",
    "news": "Google Новини і вебпошук",
    "telegram": "Telegram",
    "ig_search": "Instagram: пошук постів",
    "fb_search": "Facebook: пошук постів",
    "threads": "Threads: пошук дописів",
    "tiktok": "TikTok",
    "accounts": "Акаунти УАЛ (підписники й активність)",
}


def record(status: dict[str, Any], name: str, state: str, rows: int = 0, message: str = "") -> None:
    """Оновлює статус джерела, зберігаючи час останнього успіху."""
    now = now_kyiv().isoformat(timespec="seconds")
    prev = status.get(name, {})
    status[name] = {
        "state": state,
        "rows": rows,
        "message": message,
        "checked_at": now,
        "last_ok": now if state in ("ok", "partial") else prev.get("last_ok"),
    }


def run_trends(settings: Settings, status: dict[str, Any]) -> bool:
    """Збирає Google Trends; повертає True, якщо були помилки."""
    try:
        trends = importlib.import_module("collector.trends")
        frames, errors = trends.collect(settings)
        rows = sum(storage.save(name, df) for name, df in frames.items())
    except Exception as exc:  # noqa: BLE001
        log.exception("Trends: збій")
        record(status, "trends", "error", message=str(exc))
        return True
    if errors and not frames:
        record(status, "trends", "error", message="; ".join(errors)[:500])
        return True
    if errors:
        record(status, "trends", "partial", rows, "; ".join(errors)[:500])
        return True
    record(status, "trends", "ok", rows)
    return False


class _Problems(logging.Handler):
    """Збирає попередження й помилки збирачів під час запуску одного джерела."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, rec: logging.LogRecord) -> None:
        if rec.name.startswith("collector"):
            msg = rec.getMessage()
            if msg not in self.messages:
                self.messages.append(msg)


def run_optional(name: str, settings: Settings, status: dict[str, Any]) -> bool:
    """Запускає опційне джерело; повертає True, якщо була помилка.

    Якщо джерело завершилося, але по дорозі були попередження чи помилки (недійсний cookie,
    блокування, частина запитів не вдалася), стан — «Частково» з текстом проблем.
    """
    problems = _Problems()
    logging.getLogger().addHandler(problems)
    try:
        module = importlib.import_module(OPTIONAL_SOURCES[name])
        if not module.is_configured():
            log.info("%s: не налаштовано, пропускаю", name)
            record(status, name, "skipped")
            return False
        result = module.collect(settings)
        frames = result if isinstance(result, dict) else {getattr(module, "DATASET", name): result}
        rows = sum(storage.save(dataset, df) for dataset, df in frames.items())
    except Exception as exc:  # noqa: BLE001
        log.exception("%s: збій", name)
        record(status, name, "error", message=str(exc))
        return True
    finally:
        logging.getLogger().removeHandler(problems)
    if problems.messages:
        record(status, name, "partial", rows, "; ".join(problems.messages)[:500])
        return True
    record(status, name, "ok", rows)
    return False


def collect_all(settings: Settings, sources: list[str] | None = None) -> tuple[dict[str, Any], bool]:
    """Запускає вибрані джерела; повертає (статус, чи були помилки)."""
    wanted = set(sources or ALL_SOURCES)
    selected = [s for s in COLLECT_ORDER if s in wanted]
    log.info("Збір: %s", ", ".join(selected) or "—")
    status = storage.load_status()
    failed = False
    for name in selected:
        failed |= run_trends(settings, status) if name == "trends" else run_optional(name, settings, status)
        storage.save_status(status)  # зберігаємо після кожного джерела
    log.info("Збір завершено%s", " з помилками" if failed else "")
    return status, failed
