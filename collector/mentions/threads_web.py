"""Threads: дописи з пошуку Threads за хештегами й ключовими словами (вебверсія в браузері).

Без входу Threads пошук не показує («Увійдіть або зареєструйтеся»), а cookie від Instagram
на threads.com не діє, тому потрібні cookie **окремого** акаунта, з яким увійшли на
https://www.threads.com (THREADS_COOKIES у .env, щонайменше `sessionid=…`). Капчу й перевірки
не обходимо: джерело зупиняється з повідомленням у журналі.

Дописи беруться з JSON-відповідей і вбудованих у сторінку даних (об'єкти з code, taken_at, user).
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any
from urllib.parse import quote

import pandas as pd

from collector.mentions.browser import browser_page, captcha_cleared, cookies_for, scroll
from collector.mentions.common import (
    BlockedError, hashtag_queries, iso_from_ts, keyword_queries, mention, pause, to_frame,
)
from collector.mentions.instagram_web import _posts
from config import Settings, env_int

log = logging.getLogger(__name__)

DATASET = "mentions"
SEARCH_URL = "https://www.threads.com/search?q={q}&serp_type=default"
POST_URL = "https://www.threads.com/@{user}/post/{code}"
LOGIN_WALL = ("Увійдіть або зареєструйтеся", "Log in or sign up")
EMBEDDED_JS = (
    "() => [...document.querySelectorAll('script[type=\"application/json\"]')]"
    ".map(s => s.textContent).filter(t => t.includes('taken_at') || t.includes('follower_count'))"
)


def cookies() -> list[dict[str, Any]]:
    """THREADS_COOKIES («sessionid=…; ds_user_id=…») у форматі Playwright; порожньо, якщо не задано."""
    raw = os.getenv("THREADS_COOKIES", "").strip()
    if raw and "=" not in raw:
        raw = f"sessionid={raw}"
    return cookies_for(raw, ".threads.com") if raw else []


def is_configured() -> bool:
    """Є THREADS_COOKIES із sessionid."""
    return any(c["name"] == "sessionid" for c in cookies())


def embedded(page: Any) -> list[Any]:
    """JSON, вбудований у сторінку (перша порція дописів і дані профілю)."""
    out = []
    for text in page.evaluate(EMBEDDED_JS):
        try:
            out.append(json.loads(text))
        except ValueError:
            continue
    return out


def _rows(posts: list[dict[str, Any]], query: str, kind: str) -> list[dict[str, Any]]:
    rows, seen = [], set()
    for p in posts:
        user = (p.get("user") or {}).get("username") or ""
        if not user or p["code"] in seen:
            continue
        seen.add(p["code"])
        caption = p.get("caption") or {}
        info = p.get("text_post_app_info") or {}
        rows.append(mention(
            "threads", POST_URL.format(user=user, code=p["code"]), query, kind,
            author=f"@{user}",
            text=caption.get("text") if isinstance(caption, dict) else "",
            published_at=iso_from_ts(p.get("taken_at")),
            likes=p.get("like_count"),
            comments=info.get("direct_reply_count"),
            shares=info.get("repost_count"),
        ))
    return rows


def _check_blocked(page: Any) -> None:
    url = page.url
    if "/login" in url or "/accounts/" in url:
        raise BlockedError("Threads: cookie сесії недійсний або прострочений, оновіть THREADS_COOKIES")
    if "/challenge" in url or "/checkpoint" in url:
        raise BlockedError("Threads вимагає перевірку акаунта: пройдіть її вручну")
    if not captcha_cleared(page, "iframe[src*='captcha'], #captcha"):
        raise BlockedError("Threads показав капчу")


def collect(settings: Settings) -> pd.DataFrame:
    """Дописи з пошуку Threads."""
    queries = [(f"#{t}", "hashtag") for t in hashtag_queries(settings)] + [
        (q, "keyword") for q in keyword_queries(settings)
    ]
    scrolls = env_int("THREADS_SCROLLS", 3)
    rows: list[dict[str, Any]] = []
    ok = 0
    with browser_page(cookies()) as page:
        captured: list[Any] = []

        def on_response(resp: Any) -> None:
            if "graphql" in resp.url:
                try:
                    captured.append(resp.json())
                except Exception:  # noqa: BLE001 — не JSON
                    pass

        page.on("response", on_response)
        for i, (query, kind) in enumerate(queries):
            if i:
                pause()
            captured.clear()
            try:
                page.goto(SEARCH_URL.format(q=quote(query)), wait_until="domcontentloaded")
                page.wait_for_timeout(6000)
                _check_blocked(page)
                scroll(page, scrolls)
                posts = [p for payload in captured + embedded(page) for p in _posts(payload)]
                found = _rows(posts, query, kind)
                if not found and any(w in page.evaluate("() => document.body.innerText") for w in LOGIN_WALL):
                    raise BlockedError("Threads не показує пошук без входу: оновіть THREADS_COOKIES")
            except BlockedError as exc:
                log.error("Threads: %s — зупиняю", exc)
                if not ok:
                    raise
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Threads «%s»: %s", query, exc)
                continue
            ok += 1
            rows.extend(found)
            log.info("Threads «%s»: %d дописів", query, len(found))
    if not ok:
        raise RuntimeError("Threads: жоден запит не вдався")
    return to_frame(rows)
