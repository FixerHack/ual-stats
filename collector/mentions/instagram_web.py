"""Instagram: пости за хештегами й ключовими словами через вебверсію з cookie сесії.

Без входу Instagram майже нічого не віддає, тому потрібен cookie `sessionid` **окремого**
акаунта (IG_SESSIONID у .env). Instagram може обмежити або заблокувати акаунт за автоматичні
запити, тому не використовуйте основний акаунт академії. Капчу й перевірки («checkpoint»)
не обходимо: джерело зупиняється з повідомленням у журналі.

Крім постів, для кожного хештегу зберігається загальна кількість публікацій (data/ig_tags.csv).
"""

from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import quote_plus

import pandas as pd
import requests

from collector.mentions.common import (
    BlockedError, hashtag_queries, http_session, iso_from_ts, keyword_queries, mention, pause,
    to_frame,
)
from config import Settings, now_kyiv, today_kyiv

log = logging.getLogger(__name__)

DATASET = "mentions"
WEB_APP_ID = "936619743392459"  # ідентифікатор вебзастосунку instagram.com
TAG_INFO = "https://www.instagram.com/api/v1/tags/web_info/?tag_name={q}"
TOP_SEARCH = "https://www.instagram.com/api/v1/fbsearch/web/top_serp/?query={q}"


def is_configured() -> bool:
    """Є IG_SESSIONID."""
    return bool(os.getenv("IG_SESSIONID", "").strip())


def _session() -> requests.Session:
    s = http_session({
        "X-IG-App-ID": WEB_APP_ID,
        "X-Requested-With": "XMLHttpRequest",
        "Referer": "https://www.instagram.com/",
        "Accept": "*/*",
    })
    s.cookies.set("sessionid", os.environ["IG_SESSIONID"].strip(), domain=".instagram.com")
    return s


def _get(s: requests.Session, url: str) -> dict[str, Any]:
    resp = s.get(url, timeout=30, allow_redirects=False)
    if resp.status_code in (301, 302) or resp.status_code == 401:
        raise BlockedError("Instagram: cookie сесії недійсний або прострочений, оновіть IG_SESSIONID")
    if resp.status_code == 429:
        raise BlockedError("Instagram: забагато запитів (429), спробуйте пізніше")
    try:
        data = resp.json()
    except ValueError:
        raise BlockedError(f"Instagram повернув не JSON ({resp.status_code}): можливо, потрібен вхід") from None
    message = str(data.get("message", ""))
    if "checkpoint" in message or data.get("checkpoint_url") or message == "login_required":
        raise BlockedError(f"Instagram вимагає перевірку акаунта ({message}). Пройдіть її в застосунку вручну")
    if resp.status_code >= 400:
        raise RuntimeError(f"Instagram {resp.status_code}: {message or resp.text[:200]}")
    return data


def _medias(node: Any) -> list[dict[str, Any]]:
    """Рекурсивно знаходить усі об'єкти media (у секціях змінюється вкладеність)."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        media = node.get("media")
        if isinstance(media, dict) and media.get("code"):
            found.append(media)
        for value in node.values():
            if isinstance(value, (dict, list)):
                found.extend(_medias(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_medias(value))
    return found


def _rows(medias: list[dict[str, Any]], query: str, kind: str) -> list[dict[str, Any]]:
    rows = []
    for m in medias:
        caption = m.get("caption") or {}
        user = m.get("user") or m.get("owner") or {}
        kind_path = "reel" if m.get("product_type") == "clips" else "p"
        rows.append(mention(
            "instagram", f"https://www.instagram.com/{kind_path}/{m['code']}/", query, kind,
            author=f"@{user['username']}" if user.get("username") else "",
            text=caption.get("text") if isinstance(caption, dict) else "",
            published_at=iso_from_ts(m.get("taken_at")),
            likes=m.get("like_count"),
            comments=m.get("comment_count"),
            views=m.get("play_count") or m.get("view_count"),
        ))
    return rows


def collect(settings: Settings) -> dict[str, pd.DataFrame]:
    """Пости за хештегами (топ і нові) та за ключовими словами + кількість постів на хештег."""
    s = _session()
    rows: list[dict[str, Any]] = []
    tag_stats: list[dict[str, Any]] = []
    queries = [(t, "hashtag") for t in hashtag_queries(settings)] + [
        (q, "keyword") for q in keyword_queries(settings)
    ]
    ok = 0
    for i, (query, kind) in enumerate(queries):
        if i:
            pause()
        try:
            if kind == "hashtag":
                data = _get(s, TAG_INFO.format(q=quote_plus(query))).get("data", {})
                if data.get("media_count") is not None:
                    tag_stats.append({"hashtag": f"#{query}", "media_count": int(data["media_count"])})
                found = _rows(_medias(data), f"#{query}", kind)
            else:
                found = _rows(_medias(_get(s, TOP_SEARCH.format(q=quote_plus(query)))), query, kind)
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
    tags = pd.DataFrame(tag_stats)
    if not tags.empty:
        tags.insert(0, "date", today_kyiv().isoformat())
        tags["fetched_at"] = now_kyiv().isoformat(timespec="seconds")
    return {"mentions": to_frame(rows), "ig_tags": tags}
