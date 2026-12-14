"""Facebook: публічні пости за ключовими словами й хештегами (вебверсія з cookie сесії).

Потрібні cookie **окремого** акаунта (FB_COOKIES="c_user=…; xs=…" у .env). Facebook може
обмежити акаунт за автоматичні запити. Перевірки («checkpoint») і капчу не обходимо:
джерело зупиняється з повідомленням у журналі.

Сторінки пошуку Facebook часто змінюються, тому витягуємо посилання на пости й текст
довкола них: автор і дата можуть бути неповними.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from typing import Any
from urllib.parse import quote_plus, urlparse

import pandas as pd

from collector.mentions.browser import browser_page, captcha_cleared, cookies_for, scroll
from collector.mentions.common import (
    BlockedError, hashtag_queries, keyword_queries, mention, pause, to_frame,
)
from config import KYIV, Settings, env_int

log = logging.getLogger(__name__)

DATASET = "mentions"
SEARCH_URL = "https://www.facebook.com/search/posts/?q={q}"
HASHTAG_URL = "https://www.facebook.com/hashtag/{q}"

EXTRACT_JS = r"""
() => {
  const out = [], seen = new Set();
  const postRe = /facebook\.com\/([^/?#]+\/posts\/[^/?#]+|[^/?#]+\/videos\/(.+\/)?\d+|reel\/\d+|watch\/?\?v=\d+|permalink\.php\?.*story_fbid=|story\.php\?.*story_fbid=|photo\/?\?.*fbid=|groups\/[^/]+\/(posts|permalink)\/\d+)/;
  for (const a of document.querySelectorAll('a[href]')) {
    let href = a.href;
    if (!postRe.test(href)) continue;
    const keepQuery = /story\.php|permalink\.php|photo/.test(href);
    try {
      const u = new URL(href);
      if (keepQuery) {
        const keep = new URLSearchParams();
        for (const k of ['story_fbid', 'fbid', 'id', 'v']) if (u.searchParams.get(k)) keep.set(k, u.searchParams.get(k));
        u.search = keep.toString();
      } else { u.search = ''; }
      u.hash = '';
      href = u.toString();
    } catch (e) { continue; }
    if (seen.has(href)) continue;
    seen.add(href);
    let box = a.closest('[role="article"]');
    if (!box) {
      box = a;
      for (let i = 0; i < 18 && box.parentElement; i++) {
        box = box.parentElement;
        if ((box.innerText || '').length > 150) break;
      }
    }
    out.push({url: href, text: (box.innerText || '').slice(0, 2000)});
  }
  return out;
}
"""


def is_configured() -> bool:
    """Є FB_COOKIES з c_user і xs."""
    raw = os.getenv("FB_COOKIES", "")
    return "c_user=" in raw and "xs=" in raw


def _check_blocked(page: Any) -> None:
    url = page.url
    if "/login" in url or "/checkpoint" in url or "two_step_verification" in url:
        raise BlockedError("Facebook вимагає вхід або перевірку: оновіть FB_COOKIES і пройдіть перевірку вручну")
    if not captcha_cleared(page, "iframe[src*='captcha'], #captcha"):
        raise BlockedError("Facebook показав капчу. Запустіть збір із SCRAPE_HEADLESS=0 і розв'яжіть її вручну")
    if page.locator("input[name='pass']").count() and page.locator("input[name='email']").count():
        raise BlockedError("Facebook: cookie сесії недійсний або прострочений, оновіть FB_COOKIES")


# Написи інтерфейсу, які трапляються в тексті картки поста
UI_LINES = {
    "індикатор статусу в мережі", "у мережі", "стежити", "·", "ші-контент", "подобається", "коментувати",
    "поділитися", "надіслати", "відповісти", "усі реакції:", "переглянути більше", "ще", "реклама",
    "кількість непрочитаних сповіщень", "результати пошуку", "фільтри", "follow", "like", "comment", "share",
}
MONTHS = {
    "січ": 1, "лют": 2, "берез": 3, "квіт": 4, "трав": 5, "черв": 6,
    "лип": 7, "серп": 8, "верес": 9, "жовт": 10, "листопад": 11, "груд": 12,
}
DATE_RE = re.compile(r"(\d{1,2})\s+([а-яіїєґ]+)\s+(\d{4})\s*р\.?(?:\s*о\s*(\d{1,2}):(\d{2}))?", re.I)

# «· 2 дн., 2 дні тому неділя, » перед датою
LEAD_RE = re.compile(r"^[\s·]*(\d+\s*(дн|год|хв)\.?,?\s*\d*\s*\S*\s*тому\s*)?([а-яіїєґ']+,\s*)?[\s·]*", re.I)


def _date(text: str) -> str:
    """«6 грудня 2026 р. о 13:07» -> ISO (Київ)."""
    m = DATE_RE.search(text)
    if not m:
        return ""
    word = m.group(2).lower()
    month = next((n for prefix, n in MONTHS.items() if word.startswith(prefix)), None)
    if not month:
        return ""
    try:
        dt = datetime(int(m.group(3)), month, int(m.group(1)), int(m.group(4) or 0), int(m.group(5) or 0), tzinfo=KYIV)
    except ValueError:
        return ""
    return dt.isoformat(timespec="seconds")


def _author(lines: list[str], url: str) -> str:
    for line in lines[:6]:
        clean = line.strip(" ·")
        if clean and clean.lower() not in UI_LINES and len(clean) <= 80 and not DATE_RE.search(clean):
            return clean
    slug = urlparse(url).path.strip("/").split("/")[0]
    return slug if slug not in ("reel", "watch", "permalink.php", "story.php", "photo", "groups") else ""


def _rows(items: list[dict[str, str]], query: str, kind: str) -> list[dict[str, Any]]:
    rows, texts = [], set()
    for item in items:
        text = (item.get("text") or "").strip()
        key = text[:200]
        if not text or key in texts:
            continue  # кілька посилань одного поста
        texts.add(key)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        author = _author(lines, item["url"])
        body = [ln for ln in lines if ln.strip(" ·").lower() not in UI_LINES and ln != author
                and not DATE_RE.fullmatch(ln.strip())]
        joined = DATE_RE.sub("", " ".join(body), count=1)
        joined = LEAD_RE.sub("", joined)
        rows.append(mention(
            "facebook", item["url"], query, kind,
            author=author,
            text=joined,
            published_at=_date(text),
        ))
    return rows


def collect(settings: Settings) -> pd.DataFrame:
    """Пошук постів за ключовими словами та сторінки хештегів."""
    queries = [(q, "keyword", SEARCH_URL.format(q=quote_plus(q))) for q in keyword_queries(settings)] + [
        (f"#{t}", "hashtag", HASHTAG_URL.format(q=quote_plus(t))) for t in hashtag_queries(settings)
    ]
    scrolls = env_int("FB_SCROLLS", 4)
    rows: list[dict[str, Any]] = []
    ok = 0
    with browser_page(cookies_for(os.environ["FB_COOKIES"], ".facebook.com")) as page:
        for i, (query, kind, url) in enumerate(queries):
            if i:
                pause()
            try:
                page.goto(url, wait_until="domcontentloaded")
                page.wait_for_timeout(4000)
                _check_blocked(page)
                scroll(page, scrolls)
                found = _rows(page.evaluate(EXTRACT_JS), query, kind)
            except BlockedError as exc:
                log.error("Facebook: %s — зупиняю", exc)
                if not ok:
                    raise
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Facebook «%s»: %s", query, exc)
                continue
            ok += 1
            rows.extend(found)
            log.info("Facebook «%s»: %d постів", query, len(found))
    if not ok:
        raise RuntimeError("Facebook: жоден запит не вдався")
    return to_frame(rows)
