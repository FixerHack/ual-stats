"""TikTok: відео за хештегами й ключовими словами (вебверсія в браузері).

Без входу TikTok одразу показує капчу (перевірено 12.12.2026), тому потрібен cookie
окремого акаунта (TIKTOK_COOKIES="sessionid=…"); без нього джерело пропускається. Дані беремо з JSON-відповідей, які сторінка сама
завантажує. Капчу не обходимо: джерело зупиняється з повідомленням у журналі.
"""

from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import quote_plus

import pandas as pd

from collector.mentions.browser import browser_page, captcha_cleared, cookies_for, scroll
from collector.mentions.common import (
    BlockedError, hashtag_queries, iso_from_ts, keyword_queries, mention, pause, to_frame,
)
from config import Settings, env_int

log = logging.getLogger(__name__)

DATASET = "mentions"
TAG_URL = "https://www.tiktok.com/tag/{q}"
SEARCH_URL = "https://www.tiktok.com/search/video?q={q}"
CAPTCHA = "[id^='captcha-verify-container'], .captcha_verify_container, #captcha_slide_button"


def is_configured() -> bool:
    """Є TIKTOK_COOKIES (без входу TikTok одразу показує капчу) або явно TIKTOK_ENABLED=1;
    TIKTOK_ENABLED=0 вимикає завжди. Потрібен Playwright."""
    enabled = os.getenv("TIKTOK_ENABLED", "")
    if enabled == "0" or (enabled != "1" and "sessionid=" not in os.getenv("TIKTOK_COOKIES", "")):
        return False
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return True


def _items(node: Any) -> list[dict[str, Any]]:
    """Рекурсивно знаходить об'єкти відео (id + desc + author)."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if node.get("id") and "desc" in node and isinstance(node.get("author"), (dict, str)):
            found.append(node)
        else:
            for value in node.values():
                if isinstance(value, (dict, list)):
                    found.extend(_items(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_items(value))
    return found


def _rows(items: list[dict[str, Any]], query: str, kind: str) -> list[dict[str, Any]]:
    rows = []
    for it in items:
        author = it["author"].get("uniqueId", "") if isinstance(it["author"], dict) else it["author"]
        stats = it.get("stats") or it.get("statsV2") or {}
        rows.append(mention(
            "tiktok", f"https://www.tiktok.com/@{author}/video/{it['id']}", query, kind,
            author=f"@{author}" if author else "",
            text=it.get("desc"),
            published_at=iso_from_ts(it.get("createTime")),
            likes=stats.get("diggCount"),
            comments=stats.get("commentCount"),
            shares=stats.get("shareCount"),
            views=stats.get("playCount"),
        ))
    return rows


def collect(settings: Settings) -> pd.DataFrame:
    """Відео зі сторінок хештегів і пошуку TikTok."""
    queries = [(f"#{t}", "hashtag", TAG_URL.format(q=quote_plus(t))) for t in hashtag_queries(settings)] + [
        (q, "keyword", SEARCH_URL.format(q=quote_plus(q))) for q in keyword_queries(settings)
    ]
    raw_cookies = os.getenv("TIKTOK_COOKIES", "")
    scrolls = env_int("TIKTOK_SCROLLS", 3)
    rows: list[dict[str, Any]] = []
    ok = 0
    with browser_page(cookies_for(raw_cookies, ".tiktok.com") if raw_cookies else None) as page:
        captured: list[Any] = []

        def on_response(resp: Any) -> None:
            if "/api/" in resp.url and ("item_list" in resp.url or "/search/" in resp.url):
                try:
                    captured.append(resp.json())
                except Exception:  # noqa: BLE001 — не JSON або тіло недоступне
                    pass

        page.on("response", on_response)
        for i, (query, kind, url) in enumerate(queries):
            if i:
                pause()
            captured.clear()
            try:
                page.goto(url, wait_until="domcontentloaded")
                page.wait_for_timeout(5000)
                if not captcha_cleared(page, CAPTCHA):
                    raise BlockedError(
                        "TikTok показав капчу. Задайте TIKTOK_COOKIES або запустіть збір із SCRAPE_HEADLESS=0 "
                        "і розв'яжіть капчу вручну"
                    )
                scroll(page, scrolls)
                items = [it for payload in captured for it in _items(payload)]
                # Перша порція відео часто вбудована в HTML сторінки
                rehydration = page.evaluate(
                    "() => { const s = document.querySelector('#__UNIVERSAL_DATA_FOR_REHYDRATION__');"
                    " return s ? JSON.parse(s.textContent) : null; }"
                )
                items += _items(rehydration)
                found = _rows(items, query, kind)
            except BlockedError as exc:
                log.error("TikTok: %s — зупиняю", exc)
                if not ok:
                    raise
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("TikTok «%s»: %s", query, exc)
                continue
            ok += 1
            rows.extend(found)
            if not found and kind == "keyword" and not raw_cookies:
                log.info("TikTok «%s»: 0 (пошук може вимагати вхід: задайте TIKTOK_COOKIES)", query)
            else:
                log.info("TikTok «%s»: %d відео", query, len(found))
    if not ok:
        raise RuntimeError("TikTok: жоден запит не вдався")
    return to_frame(rows)
