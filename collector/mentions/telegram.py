"""Telegram: згадки за ключовими словами й хештегами.

Два способи, можна разом:
- **Пошук через офіційний API Telegram** (Telethon): хештеги — по всіх публічних каналах;
  слова — по всіх каналах лише з Telegram Premium, інакше в чатах/каналах, на які підписаний акаунт.
  Потрібні TG_API_ID і TG_API_HASH з https://my.telegram.org та одноразовий вхід:
  `python main.py telegram-login` (сесія зберігається в data/telegram.session).
- **Публічні канали без входу** (TG_CHANNELS=channel1,channel2): пошук на сторінці t.me/s/<канал>.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import timedelta
from typing import Any
from urllib.parse import quote_plus

import pandas as pd
from bs4 import BeautifulSoup

from collector.mentions.common import (
    BlockedError, hashtag_queries, http_session, iso_from_dt, keyword_queries, mention, run_queries, search_days,
    to_frame,
)
from config import DATA_DIR, Settings, env_int, now_kyiv

log = logging.getLogger(__name__)

DATASET = "mentions"
SESSION_PATH = DATA_DIR / "telegram"  # Telethon додає .session


def _api_configured() -> bool:
    return bool(os.getenv("TG_API_ID") and os.getenv("TG_API_HASH"))


def _channels() -> list[str]:
    raw = os.getenv("TG_CHANNELS", "")
    return [c.strip().lstrip("@").removeprefix("https://t.me/") for c in raw.split(",") if c.strip()]


def is_configured() -> bool:
    """Є ключі API (і виконано вхід) або список публічних каналів."""
    return (_api_configured() and SESSION_PATH.with_suffix(".session").exists()) or bool(_channels())


def _queries(settings: Settings) -> list[tuple[str, str]]:
    return [(q, "keyword") for q in keyword_queries(settings)] + [
        (f"#{t}", "hashtag") for t in hashtag_queries(settings)
    ]


def _client() -> Any:
    from telethon import TelegramClient

    return TelegramClient(str(SESSION_PATH), int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"])


def login() -> None:
    """Інтерактивний вхід у терміналі: номер телефону і код з Telegram вводите ви."""
    if not _api_configured():
        raise SystemExit("Задайте TG_API_ID і TG_API_HASH у .env (див. SETUP.md, розділ Telegram)")
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    async def run() -> None:
        client = _client()
        await client.start()  # запитує телефон, код і пароль 2FA у терміналі
        me = await client.get_me()
        log.info("Telegram: вхід виконано як %s", f"@{me.username}" if me.username else me.id)
        await client.disconnect()

    asyncio.run(run())
    SESSION_PATH.with_suffix(".session").chmod(0o600)  # сесія = доступ до акаунта


def _rows_from(result: Any, query: str, kind: str) -> list[dict[str, Any]]:
    """Повідомлення з публічних каналів/груп (з username) -> рядки згадок."""
    chats = {c.id: c for c in result.chats}
    rows = []
    for msg in result.messages:
        peer = getattr(msg.peer_id, "channel_id", None)
        chat = chats.get(peer) if peer else None
        username = getattr(chat, "username", None) if chat else None
        if not username:
            continue  # приватні чати без публічного посилання не зберігаємо
        rows.append(mention(
            "telegram", f"https://t.me/{username}/{msg.id}", query, kind,
            author=f"@{username}",
            title=getattr(chat, "title", ""),
            text=msg.message,
            published_at=iso_from_dt(msg.date),
            views=msg.views or "",
            shares=msg.forwards or "",
            comments=getattr(msg.replies, "replies", "") if msg.replies else "",
        ))
    return rows


async def _global_search(queries: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Хештеги — по всіх публічних каналах (channels.searchPosts, безкоштовно).
    Слова — по всіх публічних каналах, якщо в акаунта є Telegram Premium; інакше лише
    в чатах і каналах, на які підписаний акаунт (messages.searchGlobal)."""
    from telethon import errors, functions, types

    days = env_int("TG_SEARCH_DAYS", search_days())
    limit = min(100, env_int("TG_SEARCH_LIMIT", 100))
    min_date = now_kyiv() - timedelta(days=days)
    premium = True
    rows: list[dict[str, Any]] = []
    async with _client() as client:
        if not await client.is_user_authorized():
            raise BlockedError("Telegram: сесію не авторизовано, виконайте `python main.py telegram-login`")

        async def own_chats(q: str) -> Any:
            return await client(functions.messages.SearchGlobalRequest(
                q=q, filter=types.InputMessagesFilterEmpty(), min_date=min_date, max_date=None,
                offset_rate=0, offset_peer=types.InputPeerEmpty(), offset_id=0, limit=limit,
            ))

        for i, (query, kind) in enumerate(queries):
            if i:
                await asyncio.sleep(3)
            label = query
            try:
                if kind == "hashtag":
                    result = await client(functions.channels.SearchPostsRequest(
                        offset_rate=0, offset_peer=types.InputPeerEmpty(), offset_id=0, limit=limit,
                        hashtag=query.lstrip("#"),
                    ))
                elif premium:
                    try:
                        result = await client(functions.channels.SearchPostsRequest(
                            offset_rate=0, offset_peer=types.InputPeerEmpty(), offset_id=0, limit=limit,
                            query=query,
                        ))
                    except errors.PremiumAccountRequiredError:
                        premium = False
                        log.info("Telegram: пошук слів по всіх каналах потребує Telegram Premium — "
                                 "шукаю слова лише в чатах і каналах, на які підписаний акаунт")
                        result = await own_chats(query)
                        label = f"{query} (підписки)"
                else:
                    result = await own_chats(query)
                    label = f"{query} (підписки)"
            except errors.FloodWaitError as exc:
                if exc.seconds > 120:
                    log.error("Telegram: ліміт запитів, чекати %d с — зупиняю пошук", exc.seconds)
                    break
                await asyncio.sleep(exc.seconds + 1)
                continue
            except errors.RPCError as exc:
                log.warning("Telegram «%s»: %s", query, exc)
                continue
            found = _rows_from(result, query, kind)
            rows.extend(found)
            log.info("Telegram «%s»: %d", label, len(found))
    return rows


def _fetch_channel(channel: str, query: str, kind: str) -> list[dict[str, Any]]:
    """Пошук у публічному каналі через t.me/s/<канал>?q=…"""
    resp = http_session().get(f"https://t.me/s/{channel}?q={quote_plus(query)}", timeout=30)
    if resp.status_code == 429:
        raise BlockedError("t.me: забагато запитів (429)")
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    rows = []
    for msg in soup.select(".tgme_widget_message[data-post]"):
        text_el = msg.select_one(".tgme_widget_message_text")
        time_el = msg.select_one("time[datetime]")
        views_el = msg.select_one(".tgme_widget_message_views")
        rows.append(mention(
            "telegram", f"https://t.me/{msg['data-post']}", query, kind,
            author=f"@{channel}",
            text=text_el.get_text(" ") if text_el else "",
            published_at=time_el["datetime"] if time_el else "",
            views=views_el.get_text(strip=True) if views_el else "",
        ))
    return rows


def collect(settings: Settings) -> pd.DataFrame:
    """Згадки з Telegram (глобальний пошук і/або вибрані публічні канали)."""
    queries = _queries(settings)
    frames = []
    if _api_configured() and SESSION_PATH.with_suffix(".session").exists():
        frames.append(to_frame(asyncio.run(_global_search(queries))))
    for channel in _channels():
        frames.append(run_queries(
            f"t.me/{channel}", queries, lambda q, k, c=channel: _fetch_channel(c, q, k)
        ))
    frames = [f for f in frames if not f.empty]
    return pd.concat(frames, ignore_index=True) if frames else to_frame([])
