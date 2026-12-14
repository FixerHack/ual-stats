"""Спільне для пошуку згадок: формат рядка, запити, ввічливі паузи, HTTP-сесія."""

from __future__ import annotations

import logging
import os
import random
import re
import time
from datetime import datetime, timezone
from typing import Any, Iterable

import pandas as pd
import requests

from config import KYIV, Settings, env_int, now_kyiv
from mention_filters import PHRASE_RE, require_phrase

log = logging.getLogger(__name__)

DATASET = "mentions"
MENTION_COLUMNS = [
    "platform", "url", "query", "kind", "author", "title", "text", "published_at",
    "likes", "comments", "shares", "views", "first_seen", "fetched_at",
]
TEXT_LIMIT = 600
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class BlockedError(RuntimeError):
    """Платформа вимагає вхід, капчу чи перевірку. Обходити не намагаємося: зупиняємо джерело."""


def keyword_queries(settings: Settings) -> list[str]:
    """Ключові слова без неоднозначних (наприклад, ual = United Airlines)."""
    return list(dict.fromkeys(settings.main_keywords))


def hashtag_queries(settings: Settings) -> list[str]:
    """Хештеги без «#», у нижньому регістрі; без однойменних з неоднозначними словами (#ual)."""
    noisy = {k.lower().replace(" ", "") for k in settings.noisy_keywords}
    tags = (t.lstrip("#").lower() for t in settings.hashtags if t.strip("#"))
    return list(dict.fromkeys(t for t in tags if t not in noisy))


def pause(kind: str = "SCRAPE", lo_default: float = 4, hi_default: float = 10) -> None:
    """Випадкова пауза між запитами ({kind}_MIN_SLEEP..{kind}_MAX_SLEEP, с)."""
    lo = float(os.getenv(f"{kind}_MIN_SLEEP", str(lo_default)))
    hi = float(os.getenv(f"{kind}_MAX_SLEEP", str(hi_default)))
    time.sleep(random.uniform(lo, max(lo, hi)))


def http_session(extra_headers: dict[str, str] | None = None) -> requests.Session:
    """requests.Session зі звичайними заголовками браузера."""
    s = requests.Session()
    s.headers.update({
        "User-Agent": USER_AGENT,
        "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.7",
    })
    if extra_headers:
        s.headers.update(extra_headers)
    return s


def parse_cookies(raw: str) -> dict[str, str]:
    """«a=1; b=2» -> {"a": "1", "b": "2"}."""
    out: dict[str, str] = {}
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def clean_text(value: Any, limit: int = TEXT_LIMIT) -> str:
    """Один рядок без зайвих пробілів, обрізаний до limit символів."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= limit:
        return text
    # Довгий текст: беремо уривок навколо назви академії, щоб вона лишилася у збереженому тексті.
    match = PHRASE_RE.search(text)
    start = 0 if not match or match.end() < limit - 1 else max(0, match.start() - limit // 3)
    piece = text[start: start + limit - 2]
    return ("…" if start else "") + piece + ("…" if start + len(piece) < len(text) else "")


def iso_from_ts(ts: Any) -> str:
    """Unix-час -> ISO у Києві; порожньо, якщо не вдалося."""
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(KYIV).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return ""


def iso_from_dt(dt: datetime | None) -> str:
    """datetime -> ISO у Києві."""
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KYIV).isoformat(timespec="seconds")


def parse_count(value: Any) -> int | str:
    """«1.2K» / «3,4 тис.» / «15M» / 42 -> int; порожньо, якщо не число."""
    if value is None or value == "":
        return ""
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().lower().replace(" ", "").replace(",", ".")
    mult = 1
    for suffix, m in (("тис.", 1_000), ("млн", 1_000_000), ("k", 1_000), ("m", 1_000_000), ("b", 1_000_000_000)):
        if text.endswith(suffix):
            text, mult = text[: -len(suffix)], m
            break
    try:
        return int(float(text) * mult)
    except ValueError:
        return ""


def mention(platform: str, url: str, query: str, kind: str, **fields: Any) -> dict[str, Any]:
    """Рядок згадки з усіма колонками MENTION_COLUMNS."""
    row: dict[str, Any] = {c: "" for c in MENTION_COLUMNS}
    row.update(platform=platform, url=url, query=query, kind=kind)
    for key, value in fields.items():
        if key in ("text", "title"):
            value = clean_text(value)
        elif key in ("likes", "comments", "shares", "views"):
            value = parse_count(value)
        row[key] = "" if value is None else value
    return row


def search_days() -> int:
    """За скільки останніх днів зберігати згадки (MENTION_DAYS, типово 30)."""
    return env_int("MENTION_DAYS", 30)


def _relevant(row: dict[str, Any], since: pd.Timestamp) -> bool:
    """Є повна назва академії і згадка не старша за MENTION_DAYS (дата невідома — лишаємо)."""
    if require_phrase() and not PHRASE_RE.search(f"{row.get('title', '')} {row.get('text', '')}"):
        return False
    when = pd.to_datetime(row.get("published_at") or None, utc=True, errors="coerce")
    return pd.isna(when) or when >= since


def to_frame(rows: Iterable[dict[str, Any]]) -> pd.DataFrame:
    """Рядки -> DataFrame; одна URL, знайдена кількома запитами, зливається в один рядок.

    Лишаються тільки згадки з повною назвою академії за останні MENTION_DAYS днів.
    """
    rows = [r for r in rows if r.get("url")]
    found = len(rows)
    since = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=search_days())
    rows = [r for r in rows if _relevant(r, since)]
    if found != len(rows):
        log.info("Згадки: %d з %d знайдених містять повну назву і свіжіші за %d дн.",
                 len(rows), found, search_days())
    if not rows:
        return pd.DataFrame(columns=MENTION_COLUMNS)
    df = pd.DataFrame(rows, columns=MENTION_COLUMNS)
    queries = df.groupby(["platform", "url"])["query"].agg(lambda q: ", ".join(dict.fromkeys(q)))
    df = df.drop_duplicates(["platform", "url"], keep="first").set_index(["platform", "url"])
    df["query"] = queries
    df = df.reset_index()[MENTION_COLUMNS]
    now = now_kyiv()
    df["first_seen"] = now.date().isoformat()
    df["fetched_at"] = now.isoformat(timespec="seconds")
    return df


def run_queries(
    name: str,
    queries: list[tuple[str, str]],
    fetch: Any,
    pause_between: bool = True,
    pause_args: tuple[str, float, float] = ("SCRAPE", 4, 10),
) -> pd.DataFrame:
    """Виконує fetch(query, kind) -> list[rows] для кожного запиту.

    Помилка одного запиту не зупиняє інші; BlockedError зупиняє джерело
    (зібране до того зберігається). Якщо не вдалося жодного запиту — виняток.
    """
    rows: list[dict[str, Any]] = []
    ok = errors = 0
    for i, (query, kind) in enumerate(queries):
        if i and pause_between:
            pause(*pause_args)
        try:
            found = fetch(query, kind)
        except BlockedError as exc:
            log.error("%s: %s — зупиняю джерело", name, exc)
            if not ok:
                raise
            break
        except Exception as exc:  # noqa: BLE001 — один запит не валить решту
            errors += 1
            log.warning("%s «%s»: %s", name, query, exc)
            continue
        ok += 1
        rows.extend(found)
        log.info("%s «%s»: %d", name, query, len(found))
    if not ok and errors:
        raise RuntimeError(f"{name}: жоден запит не вдався")
    return to_frame(rows)
