"""Google Новини (RSS) і пошук в інтернеті (Brave Search API) за ключовими словами.

Новини працюють без ключів. Пошукові сторінки Google/Bing/DuckDuckGo показують ботам капчу,
яку ми не обходимо, тому вебпошук іде через офіційний Brave Search API (BRAVE_API_KEY,
безкоштовний план ~2000 запитів на місяць). Без ключа збираються лише новини.
"""

from __future__ import annotations

import logging
import os
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote_plus, urlparse
from xml.etree import ElementTree

import pandas as pd
from bs4 import BeautifulSoup

from collector.mentions.common import (
    BlockedError, http_session, iso_from_dt, keyword_queries, mention, pause, run_queries, search_days,
)
from config import Settings

log = logging.getLogger(__name__)

DATASET = "mentions"
NEWS_RSS = "https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={gl}:{lang}"
# Видання Google Новин (країна:мова): пошук не лише по Україні — діаспора, партнери, англомовні ЗМІ.
DEFAULT_NEWS_EDITIONS = "UA:uk,US:en,GB:en,CA:en,PL:pl,DE:de"


def news_editions() -> list[tuple[str, str]]:
    """NEWS_EDITIONS="UA:uk,US:en,..." -> [("UA", "uk"), ...]."""
    out = []
    for item in os.getenv("NEWS_EDITIONS", DEFAULT_NEWS_EDITIONS).split(","):
        gl, _, lang = item.strip().partition(":")
        if gl and lang:
            out.append((gl.upper(), lang.lower()))
    return out or [("UA", "uk")]
BRAVE_WEB = "https://api.search.brave.com/res/v1/web/search"


# Google Новини швидко відповідають 429: між запитами 15–25 с (NEWS_MIN_SLEEP / NEWS_MAX_SLEEP)
NEWS_PAUSE = ("NEWS", 15, 25)


def _quoted(term: str) -> str:
    return f'"{term}"' if " " in term or "." in term else term


def is_configured() -> bool:
    """Працює без ключів; WEB_SEARCH_ENABLED=0 вимикає."""
    return os.getenv("WEB_SEARCH_ENABLED", "1") != "0"


def fetch_news(query: str, kind: str = "keyword") -> list[dict[str, Any]]:
    """Google Новини за запитом за останні MENTION_DAYS днів (до ~100 статей) в усіх виданнях NEWS_EDITIONS."""
    q = quote_plus(f"{_quoted(query)} when:{search_days()}d")
    rows: list[dict[str, Any]] = []
    for i, (gl, lang) in enumerate(news_editions()):
        if i:
            pause(*NEWS_PAUSE)
        rows += _news_edition(query, kind, q, gl, lang)
    # одна стаття в кількох виданнях — різні посилання Google; лишаємо першу за (джерело, заголовок)
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        unique.setdefault((row["author"], row["title"]), row)
    return list(unique.values())


def _news_edition(query: str, kind: str, q: str, gl: str, lang: str) -> list[dict[str, Any]]:
    hl = "uk" if lang == "uk" else f"{lang}-{gl}"
    resp = http_session().get(NEWS_RSS.format(q=q, hl=hl, gl=gl, lang=lang), timeout=30)
    if resp.status_code == 429:
        raise BlockedError("Google Новини: забагато запитів (429)")
    resp.raise_for_status()
    root = ElementTree.fromstring(resp.content)
    rows = []
    for item in root.iter("item"):
        link = item.findtext("link") or ""
        published = item.findtext("pubDate")
        try:
            pub = iso_from_dt(parsedate_to_datetime(published)) if published else ""
        except (TypeError, ValueError):
            pub = ""
        source = item.find("source")
        rows.append(mention(
            "news", link, query, kind,
            author=source.text if source is not None else "",
            title=item.findtext("title"),
            published_at=pub,
        ))
    return rows


def fetch_web(query: str, kind: str = "keyword") -> list[dict[str, Any]]:
    """Brave Search API: до 20 вебрезультатів з усього світу."""
    resp = http_session({"Accept": "application/json", "X-Subscription-Token": os.environ["BRAVE_API_KEY"]}).get(
        BRAVE_WEB, params={"q": _quoted(query), "country": os.getenv("BRAVE_COUNTRY", "ALL"), "count": 20}, timeout=30
    )
    if resp.status_code == 429:
        raise BlockedError("Brave Search: вичерпано ліміт запитів (429)")
    if resp.status_code in (401, 403):
        raise BlockedError(f"Brave Search: ключ не прийнято ({resp.status_code})")
    resp.raise_for_status()
    rows = []
    for item in resp.json().get("web", {}).get("results", []):
        url = item.get("url", "")
        rows.append(mention(
            "web", url, query, kind,
            author=urlparse(url).netloc.removeprefix("www."),
            title=BeautifulSoup(item.get("title", ""), "html.parser").get_text(" "),
            text=BeautifulSoup(item.get("description", ""), "html.parser").get_text(" "),
            published_at=item.get("page_age", ""),
        ))
    return rows


def collect(settings: Settings) -> pd.DataFrame:
    """Згадки з Google Новин і вебпошуку за всіма основними ключовими словами."""
    queries = [(q, "keyword") for q in keyword_queries(settings)]
    news = run_queries("Google Новини", queries, fetch_news, pause_args=NEWS_PAUSE)
    if not os.getenv("BRAVE_API_KEY"):
        log.info("Вебпошук: BRAVE_API_KEY не задано, збираю лише новини")
        return news
    try:
        web = run_queries("Вебпошук", queries, fetch_web)
    except Exception as exc:  # noqa: BLE001 — новини вже зібрано
        log.error("Вебпошук: %s", exc)
        web = pd.DataFrame()
    return pd.concat([news, web], ignore_index=True) if not web.empty else news
