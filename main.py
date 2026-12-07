"""Точка входу: збирає всі джерела, зберігає CSV, генерує docs/index.html.

Помилка одного джерела не зупиняє інші. Коди виходу:
0 — усе гаразд; 1 — не вдалося згенерувати звіт; 2 — звіт є, але якесь джерело впало.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import sys
from typing import Any

from dotenv import load_dotenv

import report
import storage
from config import ROOT, Settings, load_settings, now_kyiv

log = logging.getLogger("ual_stats")

OPTIONAL_SOURCES: dict[str, str] = {
    "gsc": "collector.gsc",
    "instagram": "collector.instagram",
    "facebook": "collector.facebook",
}
ALL_SOURCES = ["trends", *OPTIONAL_SOURCES]


def setup_logging(level: str) -> None:
    """Логування у stderr з часом."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )
    for noisy in ("urllib3", "googleapiclient.discovery_cache"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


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


def run_optional(name: str, settings: Settings, status: dict[str, Any]) -> bool:
    """Запускає опційне джерело; повертає True, якщо була помилка."""
    try:
        module = importlib.import_module(OPTIONAL_SOURCES[name])
        if not module.is_configured():
            log.info("%s: не налаштовано — пропускаю", name)
            record(status, name, "skipped")
            return False
        df = module.collect(settings)
        rows = storage.save(name, df)
    except Exception as exc:  # noqa: BLE001
        log.exception("%s: збій", name)
        record(status, name, "error", message=str(exc))
        return True
    record(status, name, "ok", rows)
    return False


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """CLI-аргументи."""
    p = argparse.ArgumentParser(description="ual.ua brand interest monitor")
    p.add_argument("--skip", nargs="*", default=[], choices=ALL_SOURCES, help="джерела, які пропустити")
    p.add_argument("--only", nargs="*", default=None, choices=ALL_SOURCES, help="запустити лише ці джерела")
    p.add_argument("--report-only", action="store_true", help="лише перегенерувати docs/index.html")
    p.add_argument("--fast", action="store_true", help="короткі паузи (для локального дебагу)")
    p.add_argument("--log-level", default="INFO")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Запускає збір і генерацію звіту."""
    args = parse_args(argv)
    load_dotenv(ROOT / ".env")
    setup_logging(args.log_level)
    settings = load_settings(fast=args.fast)
    status = storage.load_status()
    failed = False

    if not args.report_only:
        selected = [s for s in (args.only or ALL_SOURCES) if s not in args.skip]
        log.info("Джерела: %s", ", ".join(selected) or "—")
        for name in selected:
            failed |= run_trends(settings, status) if name == "trends" else run_optional(name, settings, status)
        storage.save_status(status)

    try:
        report.build_report(settings, status)
    except Exception:  # noqa: BLE001
        log.exception("Не вдалося згенерувати звіт")
        return 1

    if failed:
        log.warning("Готово з помилками в одному чи кількох джерелах")
        return 2
    log.info("Готово")
    return 0


if __name__ == "__main__":
    sys.exit(main())
