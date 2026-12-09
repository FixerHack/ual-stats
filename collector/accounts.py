"""Власні акаунти УАЛ: щоденний знімок підписників і активності -> data/accounts.csv.

Список акаунтів редагується в адмінці (data/patterns.json). Для кожного фіксується:
підписники, усього публікацій, публікацій за 7 і 30 днів, вподобання/коментарі/перегляди
останніх постів. Приріст рахується на сайті з різниці знімків за різні дати.

- Instagram: сторінка профілю в браузері з cookie IG_SESSIONID (дані з відповідей
  самої сторінки: follower_count, media_count, 12 останніх постів).
- Facebook: сторінка в браузері з cookie FB_COOKIES (кількість читачів із тексту сторінки,
  Facebook показує її заокругленою, напр. «5,6 тис.»; дати останніх постів).
- Telegram: офіційний API (кількість учасників каналу, перегляди й реакції останніх постів).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

import patterns
from collector.mentions.common import BlockedError, iso_from_dt, iso_from_ts, parse_count, pause
from config import KYIV, Settings, now_kyiv, today_kyiv

log = logging.getLogger(__name__)

DATASET = "accounts"
FB_FOLLOWERS_RE = re.compile(
    r"(?:читач\w*|підписник\w*|followers)\s*[:：]?\s*(\d[\d\s.,]*\s*(?:тис\.?|млн|k|m)?)"
    r"|(\d[\d\s.,]*\s*(?:тис\.?|млн|k|m)?)\s*(?:читач\w*|підписник\w*|followers)",
    re.I,
)


def _ig_ready() -> bool:
    return bool(os.getenv("IG_SESSIONID", "").strip())


def _fb_ready() -> bool:
    raw = os.getenv("FB_COOKIES", "")
    return "c_user=" in raw and "xs=" in raw


def _tg_ready() -> bool:
    from collector.mentions import telegram

    return telegram._api_configured() and telegram.SESSION_PATH.with_suffix(".session").exists()


def is_configured() -> bool:
    """Є акаунти й доступ хоча б до однієї їхньої платформи."""
    ready = {"instagram": _ig_ready(), "facebook": _fb_ready(), "telegram": _tg_ready()}
    return any(ready.get(a.platform) for a in patterns.load().accounts)


ACTIVITY_DAYS = 31  # скільки днів постів підвантажувати, щоб точно порахувати пости за 30 днів


def _activity(posts: list[dict[str, Any]], complete: bool = False) -> dict[str, Any]:
    """posts: [{when: datetime|None, likes, comments, views}] -> показники активності.

    covered_days — за скільки днів назад видно всі пости (найстаріший завантажений пост);
    complete=True — завантажено всі пости акаунта. Якщо вікно (7/30 дн.) ширше за covered_days,
    на сайті число позначається «N+» (справжнє може бути більшим).
    """
    now = now_kyiv()
    dated = [p for p in posts if p.get("when")]
    recent = posts[:12]
    oldest = min((p["when"] for p in dated), default=None)
    covered = 9999 if complete else ((now - oldest).days if oldest else 0)

    def total(key: str) -> int | str:
        values = [p[key] for p in recent if isinstance(p.get(key), int)]
        return sum(values) if values else ""

    return {
        "posts_7d": sum(1 for p in dated if p["when"] >= now - timedelta(days=7)),
        "posts_30d": sum(1 for p in dated if p["when"] >= now - timedelta(days=30)),
        "covered_days": covered,
        "recent_posts": len(recent),
        "recent_likes": total("likes"),
        "recent_comments": total("comments"),
        "recent_views": total("views"),
        "last_post_at": max(p["when"] for p in dated).isoformat(timespec="seconds") if dated else "",
    }


# --- Instagram -----------------------------------------------------------------

def _instagram(page: Any, handle: str) -> dict[str, Any]:
    from collector.mentions.instagram_web import _check_blocked, _posts

    captured: list[dict[str, Any]] = []

    def on_response(resp: Any) -> None:
        if "graphql" in resp.url:
            try:
                data = (resp.json() or {}).get("data") or {}
            except Exception:  # noqa: BLE001
                return
            if "user" in data or any("user_timeline" in k for k in data):
                captured.append(data)

    def oldest_ts() -> int | None:
        stamps = [int(m["taken_at"]) for d in captured for k, v in d.items() if "user_timeline" in k
                  for m in _posts(v) if m.get("taken_at")]
        return min(stamps) if stamps else None

    page.on("response", on_response)
    try:
        page.goto(f"https://www.instagram.com/{handle}/", wait_until="domcontentloaded")
        page.wait_for_timeout(7000)
        _check_blocked(page)
        # Профіль спершу віддає 12 постів; гортаємо, доки не побачимо пости старші за місяць.
        limit = (now_kyiv() - timedelta(days=ACTIVITY_DAYS)).timestamp()
        for _ in range(int(os.getenv("ACCOUNT_SCROLLS", "8"))):
            ts = oldest_ts()
            if ts is None or ts < limit:
                break
            before = len(captured)
            page.mouse.wheel(0, 5000)
            page.wait_for_timeout(3000)
            if len(captured) == before:
                page.wait_for_timeout(3000)
                if len(captured) == before:
                    break
    finally:
        page.remove_listener("response", on_response)

    user = next((d["user"] for d in captured if isinstance(d.get("user"), dict)
                 and d["user"].get("follower_count") is not None), None)
    if not user:
        raise RuntimeError("профіль не завантажився (акаунт не існує або Instagram змінив сторінку)")
    posts, seen_codes = [], set()
    for data in captured:
        for key, value in data.items():
            if "user_timeline" in key:
                for m in _posts(value):
                    ts = m.get("taken_at")
                    if m.get("code") in seen_codes:
                        continue
                    seen_codes.add(m.get("code"))
                    posts.append({
                        "when": datetime.fromtimestamp(int(ts), KYIV) if ts else None,
                        "likes": parse_count(m.get("like_count")),
                        "comments": parse_count(m.get("comment_count")),
                        "views": parse_count(m.get("play_count") or m.get("view_count")),
                    })
    posts.sort(key=lambda p: p["when"] or datetime.min.replace(tzinfo=KYIV), reverse=True)
    total = parse_count(user.get("media_count"))
    return {
        "followers": int(user["follower_count"]),
        "following": parse_count(user.get("following_count")),
        "posts_total": total,
        **_activity(posts, complete=isinstance(total, int) and len(posts) >= total),
    }


# --- Facebook ------------------------------------------------------------------

def _facebook(page: Any, handle: str) -> dict[str, Any]:
    from collector.mentions.browser import scroll
    from collector.mentions.facebook_web import EXTRACT_JS, _check_blocked, _date

    page.goto(f"https://www.facebook.com/{handle}", wait_until="domcontentloaded")
    page.wait_for_timeout(6000)
    _check_blocked(page)
    text = page.evaluate("() => document.body.innerText")
    followers: int | str = ""
    for m in FB_FOLLOWERS_RE.finditer(text):
        value = parse_count((m.group(1) or m.group(2) or "").strip())
        if isinstance(value, int) and value > 0:
            followers = value
            break
    if followers == "":
        raise RuntimeError("не знайшов кількість читачів на сторінці (сторінка не існує або змінилася)")
    posts, seen = [], set()
    limit = now_kyiv() - timedelta(days=ACTIVITY_DAYS)
    for _ in range(int(os.getenv("ACCOUNT_SCROLLS", "8"))):
        scroll(page, 2)
        for item in page.evaluate(EXTRACT_JS):
            when = _date(item.get("text") or "")
            key = (when, (item.get("text") or "")[:120])
            if not when or key in seen:
                continue
            seen.add(key)
            posts.append({"when": datetime.fromisoformat(when)})
        if posts and min(p["when"] for p in posts) < limit:
            break
    posts.sort(key=lambda p: p["when"], reverse=True)
    return {"followers": followers, "following": "", "posts_total": "", **_activity(posts)}


# --- Telegram ------------------------------------------------------------------

async def _telegram_all(handles: list[str]) -> dict[str, dict[str, Any] | Exception]:
    from telethon import functions

    from collector.mentions.telegram import _client

    out: dict[str, dict[str, Any] | Exception] = {}
    async with _client() as client:
        if not await client.is_user_authorized():
            raise BlockedError("Telegram: сесію не авторизовано, виконайте `python main.py telegram-login`")
        for handle in handles:
            try:
                entity = await client.get_entity(handle)
                full = await client(functions.channels.GetFullChannelRequest(entity))
                posts = []
                async for msg in client.iter_messages(entity, limit=60):
                    reactions = sum(r.count for r in msg.reactions.results) if msg.reactions else ""
                    posts.append({
                        "when": msg.date.astimezone(KYIV) if msg.date else None,
                        "likes": reactions,
                        "comments": getattr(msg.replies, "replies", "") if msg.replies else "",
                        "views": msg.views if msg.views is not None else "",
                    })
                out[handle] = {"followers": int(full.full_chat.participants_count or 0), "following": "",
                               "posts_total": "", **_activity(posts, complete=len(posts) < 60)}
            except Exception as exc:  # noqa: BLE001
                out[handle] = exc
            await asyncio.sleep(2)
    return out


# --- збір ----------------------------------------------------------------------

def collect(settings: Settings) -> pd.DataFrame:
    """Знімок усіх акаунтів зі списку на сьогодні."""
    accounts = patterns.load().accounts
    rows: list[dict[str, Any]] = []
    errors: list[str] = []

    def add(acc: patterns.Account, data: dict[str, Any]) -> None:
        rows.append({"platform": acc.platform, "handle": acc.handle, "label": acc.label, **data})
        log.info("Акаунт %s %s: %s підписників, %s постів за 30 днів",
                 acc.platform, acc.handle, data["followers"], data["posts_30d"])

    browser_accounts = [a for a in accounts if (a.platform == "instagram" and _ig_ready())
                        or (a.platform == "facebook" and _fb_ready())]
    if browser_accounts:
        from collector.mentions.browser import browser_page, cookies_for
        from collector.mentions.instagram_web import _cookies as ig_cookies

        cookies: list[dict[str, Any]] = []
        if _ig_ready():
            cookies += ig_cookies()
        if _fb_ready():
            cookies += cookies_for(os.environ["FB_COOKIES"], ".facebook.com")
        blocked: set[str] = set()
        with browser_page(cookies) as page:
            for i, acc in enumerate(browser_accounts):
                if acc.platform in blocked:
                    continue
                if i:
                    pause()
                try:
                    add(acc, (_instagram if acc.platform == "instagram" else _facebook)(page, acc.handle))
                except BlockedError as exc:
                    log.error("%s: %s — пропускаю решту акаунтів цієї платформи", acc.platform, exc)
                    blocked.add(acc.platform)
                    errors.append(str(exc))
                except Exception as exc:  # noqa: BLE001
                    log.warning("Акаунт %s %s: %s", acc.platform, acc.handle, exc)
                    errors.append(f"{acc.handle}: {exc}")

    tg_accounts = [a for a in accounts if a.platform == "telegram"]
    if tg_accounts and _tg_ready():
        results = asyncio.run(_telegram_all([a.handle for a in tg_accounts]))
        for acc in tg_accounts:
            res = results.get(acc.handle)
            if isinstance(res, dict):
                add(acc, res)
            else:
                log.warning("Акаунт telegram %s: %s", acc.handle, res)
                errors.append(f"{acc.handle}: {res}")

    skipped = [a for a in accounts if not ({"instagram": _ig_ready(), "facebook": _fb_ready(),
                                             "telegram": _tg_ready()}.get(a.platform))]
    for acc in skipped:
        log.info("Акаунт %s %s: немає доступу до платформи (див. SETUP.md), пропускаю", acc.platform, acc.handle)
    if not rows:
        raise RuntimeError("Акаунти: жодного не зібрано. " + "; ".join(errors)[:300])
    df = pd.DataFrame(rows)
    df.insert(0, "date", today_kyiv().isoformat())
    df["fetched_at"] = now_kyiv().isoformat(timespec="seconds")
    return df
