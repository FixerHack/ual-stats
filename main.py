"""CLI: `python main.py serve` запускає сайт, `python main.py collect` збирає дані.

Коди виходу collect: 0 — усе гаразд; 2 — якесь джерело впало.
"""

from __future__ import annotations

import argparse
import logging
import sys

from dotenv import load_dotenv

from config import ROOT, env_int, load_settings
from pipeline import ALL_SOURCES

log = logging.getLogger("ual_stats")


def setup_logging(level: str) -> None:
    """Логування у stderr з часом."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )
    for noisy in ("urllib3", "googleapiclient.discovery_cache", "waitress.queue"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """CLI-аргументи."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--log-level", default="INFO")
    p = argparse.ArgumentParser(description="Моніторинг інтересу до ual.ua")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("collect", parents=[common], help="зібрати дані (за замовчуванням)")
    c.add_argument("--only", nargs="*", choices=ALL_SOURCES, help="запустити лише ці джерела")
    c.add_argument("--skip", nargs="*", default=[], choices=ALL_SOURCES, help="пропустити джерела")
    c.add_argument("--fast", action="store_true", help="короткі паузи (для дебагу, вищий ризик 429)")

    s = sub.add_parser("serve", parents=[common], help="запустити сайт зі статистикою")
    s.add_argument(
        "--host",
        default="0.0.0.0" if env_int("LAN_ACCESS", 1) else "127.0.0.1",
        help="0.0.0.0 — доступ із локальної мережі (LAN_ACCESS=1), 127.0.0.1 — лише цей комп'ютер",
    )
    s.add_argument("--port", type=int, default=env_int("PORT", 8077))
    s.add_argument("--no-scheduler", action="store_true", help="без щоденного автозбору")
    s.add_argument("--no-ngrok", action="store_true", help="без публічного тунелю ngrok")

    sub.add_parser("telegram-login", parents=[common], help="одноразовий вхід у Telegram для пошуку згадок")

    argv = list(sys.argv[1:] if argv is None else argv)
    if not any(a in ("collect", "serve", "telegram-login", "-h", "--help") for a in argv):
        argv.insert(0, "collect")  # сумісність: `python main.py --only trends` = collect
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Точка входу."""
    load_dotenv(ROOT / ".env")
    args = parse_args(argv)
    setup_logging(args.log_level)

    if args.command == "telegram-login":
        from collector.mentions import telegram

        telegram.login()
        return 0

    if args.command == "serve":
        from server import serve

        serve(args.host, args.port, scheduler=not args.no_scheduler, public=not args.no_ngrok)
        return 0

    import pipeline

    sources = [s for s in (args.only or ALL_SOURCES) if s not in args.skip]
    _, failed = pipeline.collect_all(load_settings(fast=args.fast), sources)
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
