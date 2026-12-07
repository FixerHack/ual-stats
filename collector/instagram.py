"""Instagram Graph API: кількість нових постів за хештегами (тільки офіційне API).

Потрібні: IG_USER_ID (Instagram Business/Creator акаунт) і META_ACCESS_TOKEN
з дозволами instagram_basic + Instagram Public Content Access.
API віддає recent_media лише за останні 24 год і має ліміт 30 унікальних
хештегів на 7 днів, тому рахуємо «пости за добу» на кожен запуск.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

import pandas as pd

from collector.meta import graph_get, next_page_url
from config import Settings, env_list, now_kyiv, today_kyiv

log = logging.getLogger(__name__)

DEFAULT_HASHTAGS = [
    "ual",
    "уал",
    "ualua",
    "юал",
    "українськаакадеміялідерства",
    "ukrainianleadershipacademy",
    "академіялідерства",
]
MAX_PAGES = 10  # 10 × 50 = 500 постів на хештег максимум


def _token() -> str:
    return os.getenv("IG_ACCESS_TOKEN") or os.getenv("META_ACCESS_TOKEN", "")


def is_configured() -> bool:
    """Є IG_USER_ID і токен."""
    return bool(os.getenv("IG_USER_ID") and _token())


def _hashtag_id(user_id: str, token: str, tag: str) -> str | None:
    data = graph_get("ig_hashtag_search", token, {"user_id": user_id, "q": tag}).get("data", [])
    return data[0]["id"] if data else None


def _count_recent(hashtag_id: str, user_id: str, token: str) -> tuple[int, bool]:
    """Кількість постів за 24 год; другий елемент — чи досягли ліміту MAX_PAGES."""
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    payload = graph_get(
        f"{hashtag_id}/recent_media", token, {"user_id": user_id, "fields": "id,timestamp", "limit": 50}
    )
    count, pages = 0, 1
    while True:
        for item in payload.get("data", []):
            ts = item.get("timestamp")
            if ts and datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S%z") >= since:
                count += 1
        url = next_page_url(payload)
        if not url:
            return count, False
        if pages >= MAX_PAGES:
            return count, True
        payload = graph_get(url, token)
        pages += 1


def collect(settings: Settings) -> pd.DataFrame:
    """DataFrame: date, hashtag, hashtag_id, recent_posts_24h, capped, fetched_at."""
    if not is_configured():
        log.info("Instagram: немає IG_USER_ID/META_ACCESS_TOKEN — пропускаю")
        return pd.DataFrame()
    user_id, token = os.environ["IG_USER_ID"], _token()
    rows = []
    for raw in env_list("IG_HASHTAGS", DEFAULT_HASHTAGS):
        tag = raw.lstrip("#").lower()
        try:
            hid = _hashtag_id(user_id, token, tag)
            if not hid:
                log.info("Instagram: хештег #%s не знайдено", tag)
                continue
            count, capped = _count_recent(hid, user_id, token)
        except Exception as exc:  # noqa: BLE001 - один хештег не валить решту
            log.warning("Instagram #%s: %s", tag, exc)
            continue
        rows.append(
            {"hashtag": f"#{tag}", "hashtag_id": hid, "recent_posts_24h": count, "capped": capped}
        )
        log.info("Instagram #%s: %d постів за 24 год", tag, count)
    if not rows:
        raise RuntimeError("Instagram: жодного хештегу не зібрано")
    df = pd.DataFrame(rows)
    df.insert(0, "date", today_kyiv().isoformat())
    df["fetched_at"] = now_kyiv().isoformat(timespec="seconds")
    return df
