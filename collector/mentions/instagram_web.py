"""Instagram: пости за хештегами й ключовими словами через вебверсію з cookie сесії.

Без входу Instagram майже нічого не віддає, тому потрібен cookie `sessionid` **окремого**
акаунта (IG_SESSIONID у .env). Instagram може обмежити або заблокувати акаунт за автоматичні
запити, тому не використовуйте основний акаунт академії. Капчу й перевірки («checkpoint»)
не обходимо: джерело зупиняється з повідомленням у журналі.

Сторінка пошуку відкривається в браузері (Playwright), а пости беруться з відповідей
`xdt_fbsearch__top_serp_graphql`, які сторінка завантажує сама (стрічка акаунта ігнорується).
Для хештегів також зберігається загальна кількість публікацій (data/ig_tags.csv).
"""

from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import quote, unquote

import pandas as pd

from collector.mentions.browser import browser_page, captcha_cleared, cookies_for, scroll
from collector.mentions.common import (
    BlockedError, hashtag_queries, iso_from_ts, keyword_queries, mention, pause, to_frame,
)
from config import Settings, env_int, now_kyiv, today_kyiv

log = logging.getLogger(__name__)

DATASET = "mentions"
SEARCH_URL = "https://www.instagram.com/explore/search/keyword/?q={q}"
SEARCH_KEY = "xdt_fbsearch"  # відповіді з результатами пошуку
TAG_INFO_KEY = "fetch__XDTTagInfo"


def is_configured() -> bool:
    """Є IG_SESSIONID."""
    return bool(os.getenv("IG_SESSIONID", "").strip())


def _cookies() -> list[dict[str, Any]]:
    sid = os.environ["IG_SESSIONID"].strip().removeprefix("sessionid=")
    user_id = unquote(sid).split(":")[0]
    return cookies_for(f"sessionid={sid}; ds_user_id={user_id}", ".instagram.com")


def _posts(node: Any) -> list[dict[str, Any]]:
    """Рекурсивно знаходить пости: об'єкти з code, taken_at і user."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if isinstance(node.get("code"), str) and node.get("taken_at") and isinstance(node.get("user"), dict):
            found.append(node)
        else:
            for value in node.values():
                if isinstance(value, (dict, list)):
                    found.extend(_posts(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_posts(value))
    return found


def _rows(posts: list[dict[str, Any]], query: str, kind: str) -> list[dict[str, Any]]:
    rows = []
    for m in posts:
        caption = m.get("caption") or {}
        user = m.get("user") or {}
        path = "reel" if m.get("product_type") == "clips" or m.get("media_type") == 2 else "p"
        rows.append(mention(
            "instagram", f"https://www.instagram.com/{path}/{m['code']}/", query, kind,
            author=f"@{user['username']}" if user.get("username") else "",
            text=caption.get("text") if isinstance(caption, dict) else "",
            published_at=iso_from_ts(m.get("taken_at")),
            likes=m.get("like_count"),
            comments=m.get("comment_count"),
            views=m.get("play_count") or m.get("view_count"),
        ))
    return rows


def _check_blocked(page: Any) -> None:
    url = page.url
    if "/accounts/login" in url:
        raise BlockedError("Instagram: cookie сесії недійсний або прострочений, оновіть IG_SESSIONID")
    if "/challenge" in url or "/checkpoint" in url or "/accounts/suspended" in url:
        raise BlockedError("Instagram вимагає перевірку акаунта: пройдіть її в застосунку вручну")
    if not captcha_cleared(page, "iframe[src*='captcha'], #captcha"):
        raise BlockedError("Instagram показав капчу")
    # Недійсний cookie часто веде не на /accounts/login, а на головну з формою входу
    if page.locator("input[name='password']").count():
        raise BlockedError("Instagram: cookie сесії недійсний або прострочений, оновіть IG_SESSIONID")


def collect(settings: Settings) -> dict[str, pd.DataFrame]:
    """Пости з пошуку Instagram за хештегами й ключовими словами + кількість постів на хештег."""
    queries = [(f"#{t}", "hashtag") for t in hashtag_queries(settings)] + [
        (q, "keyword") for q in keyword_queries(settings)
    ]
    scrolls = env_int("IG_SCROLLS", 3)
    rows: list[dict[str, Any]] = []
    tag_stats: list[dict[str, Any]] = []
    ok = 0
    with browser_page(_cookies()) as page:
        captured: list[dict[str, Any]] = []

        def on_response(resp: Any) -> None:
            if "graphql" not in resp.url:
                return
            try:
                data = (resp.json() or {}).get("data") or {}
            except Exception:  # noqa: BLE001 — не JSON
                return
            if any(k.startswith(SEARCH_KEY) or k == TAG_INFO_KEY for k in data):
                captured.append(data)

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
                posts = [p for data in captured for k, v in data.items() if k.startswith(SEARCH_KEY)
                         for p in _posts(v)]
                found = _rows(posts, query, kind)
                for data in captured:
                    info = data.get(TAG_INFO_KEY) or {}
                    if kind == "hashtag" and info.get("media_count") is not None:
                        tag_stats.append({"hashtag": query, "media_count": int(info["media_count"])})
                        break
            except BlockedError as exc:
                log.error("Instagram: %s — зупиняю", exc)
                if not ok:
                    raise
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Instagram «%s»: %s", query, exc)
                continue
            ok += 1
            rows.extend(found)
            log.info("Instagram «%s»: %d постів", query, len(found))
    if not ok:
        raise RuntimeError("Instagram: жоден запит не вдався")
    tags = pd.DataFrame(tag_stats).drop_duplicates("hashtag") if tag_stats else pd.DataFrame()
    if not tags.empty:
        tags.insert(0, "date", today_kyiv().isoformat())
        tags["fetched_at"] = now_kyiv().isoformat(timespec="seconds")
    return {"mentions": to_frame(rows), "ig_tags": tags}
