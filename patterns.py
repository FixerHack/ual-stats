"""Пошукові патерни (ключові слова Trends, якір, хештеги Instagram) у data/patterns.json.

Файл редагується з адмінки сайту. Якщо його ще немає, береться набір за замовчуванням
(або з env TRENDS_KEYWORDS / TRENDS_ANCHOR / TRENDS_NOISY_KEYWORDS / IG_HASHTAGS).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from config import (
    DATA_DIR,
    DEFAULT_ANCHOR,
    DEFAULT_HASHTAGS,
    DEFAULT_KEYWORDS,
    DEFAULT_NOISY,
    env_list,
    now_kyiv,
)

log = logging.getLogger(__name__)

PATTERNS_FILE: Path = DATA_DIR / "patterns.json"
MAX_KEYWORDS = 25
MAX_HASHTAGS = 30  # ліміт Instagram: 30 унікальних хештегів за 7 днів
MAX_TERM_LEN = 100
HASHTAG_RE = re.compile(r"^\w{1,60}$", re.UNICODE)

_lock = threading.RLock()


class PatternError(ValueError):
    """Некоректний патерн (повідомлення показується в адмінці)."""


@dataclass
class Keyword:
    """Ключове слово Google Trends."""

    term: str
    noisy: bool = False


@dataclass
class Patterns:
    """Повний набір патернів."""

    keywords: list[Keyword] = field(default_factory=list)
    anchor: str = DEFAULT_ANCHOR
    hashtags: list[str] = field(default_factory=list)
    updated_at: str | None = None

    @property
    def terms(self) -> list[str]:
        """Усі ключові слова в порядку додавання."""
        return [k.term for k in self.keywords]

    @property
    def noisy_terms(self) -> list[str]:
        """Неоднозначні слова (окремий графік)."""
        return [k.term for k in self.keywords if k.noisy]

    def find(self, term: str) -> Keyword | None:
        """Пошук без урахування регістру."""
        key = term.casefold()
        return next((k for k in self.keywords if k.term.casefold() == key), None)


def _defaults() -> Patterns:
    terms = env_list("TRENDS_KEYWORDS", DEFAULT_KEYWORDS)
    noisy = set(env_list("TRENDS_NOISY_KEYWORDS", DEFAULT_NOISY))
    anchor = os.getenv("TRENDS_ANCHOR", "").strip() or DEFAULT_ANCHOR
    if anchor not in terms:
        terms = [anchor, *terms]
    return Patterns(
        keywords=[Keyword(t, t in noisy) for t in terms],
        anchor=anchor,
        hashtags=[h.lstrip("#").lower() for h in env_list("IG_HASHTAGS", DEFAULT_HASHTAGS)],
    )


def load() -> Patterns:
    """Читає patterns.json або повертає набір за замовчуванням."""
    with _lock:
        if not PATTERNS_FILE.exists():
            return _defaults()
        try:
            raw = json.loads(PATTERNS_FILE.read_text(encoding="utf-8"))
            return Patterns(
                keywords=[Keyword(str(k["term"]), bool(k.get("noisy"))) for k in raw.get("keywords", [])],
                anchor=str(raw.get("anchor") or DEFAULT_ANCHOR),
                hashtags=[str(h) for h in raw.get("hashtags", [])],
                updated_at=raw.get("updated_at"),
            )
        except (json.JSONDecodeError, KeyError, TypeError):
            log.exception("patterns.json пошкоджений, використовую значення за замовчуванням")
            return _defaults()


def save(p: Patterns) -> None:
    """Атомарно записує patterns.json."""
    with _lock:
        p.updated_at = now_kyiv().isoformat(timespec="seconds")
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = PATTERNS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(p), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, PATTERNS_FILE)


def normalize_term(term: str) -> str:
    """Прибирає зайві пробіли й перевіряє ключове слово."""
    term = " ".join((term or "").split())
    if not term:
        raise PatternError("Введіть пошуковий запит.")
    if len(term) > MAX_TERM_LEN:
        raise PatternError(f"Запит задовгий (максимум {MAX_TERM_LEN} символів).")
    if "," in term:
        raise PatternError("Запит не може містити кому. Додавайте запити по одному.")
    return term


def normalize_hashtag(tag: str) -> str:
    """Прибирає # і перевіряє хештег."""
    tag = (tag or "").strip().lstrip("#").lower()
    if not HASHTAG_RE.match(tag):
        raise PatternError("Хештег може містити лише літери, цифри та _, без пробілів (до 60 символів).")
    return tag


def _mutate(fn) -> Patterns:  # type: ignore[no-untyped-def]
    with _lock:
        p = load()
        fn(p)
        save(p)
        return p


def add_keyword(term: str, noisy: bool = False) -> Patterns:
    """Додає ключове слово."""
    term = normalize_term(term)

    def apply(p: Patterns) -> None:
        if p.find(term):
            raise PatternError(f"Запит «{term}» уже є у списку.")
        if len(p.keywords) >= MAX_KEYWORDS:
            raise PatternError(f"Не більше {MAX_KEYWORDS} запитів: кожні 4 нові слова додають ще одну пачку до Google.")
        p.keywords.append(Keyword(term, noisy))

    return _mutate(apply)


def remove_keyword(term: str) -> Patterns:
    """Видаляє ключове слово (історія в CSV лишається)."""

    def apply(p: Patterns) -> None:
        kw = p.find(term)
        if not kw:
            raise PatternError(f"Запиту «{term}» немає у списку.")
        if kw.term == p.anchor:
            raise PatternError("Не можна видалити якірне слово. Спершу оберіть інший якір.")
        p.keywords.remove(kw)

    return _mutate(apply)


def set_noisy(term: str, noisy: bool) -> Patterns:
    """Позначає слово як неоднозначне (окремий графік) або основне."""

    def apply(p: Patterns) -> None:
        kw = p.find(term)
        if not kw:
            raise PatternError(f"Запиту «{term}» немає у списку.")
        kw.noisy = noisy

    return _mutate(apply)


def set_anchor(term: str) -> Patterns:
    """Робить слово якорем для порівняння пачок."""

    def apply(p: Patterns) -> None:
        kw = p.find(term)
        if not kw:
            raise PatternError(f"Запиту «{term}» немає у списку.")
        p.anchor = kw.term

    return _mutate(apply)


def add_hashtag(tag: str) -> Patterns:
    """Додає хештег Instagram."""
    tag = normalize_hashtag(tag)

    def apply(p: Patterns) -> None:
        if tag in p.hashtags:
            raise PatternError(f"Хештег #{tag} уже є у списку.")
        if len(p.hashtags) >= MAX_HASHTAGS:
            raise PatternError(f"Instagram дозволяє не більше {MAX_HASHTAGS} хештегів за 7 днів.")
        p.hashtags.append(tag)

    return _mutate(apply)


def remove_hashtag(tag: str) -> Patterns:
    """Видаляє хештег Instagram."""
    tag = (tag or "").strip().lstrip("#").lower()

    def apply(p: Patterns) -> None:
        if tag not in p.hashtags:
            raise PatternError(f"Хештегу #{tag} немає у списку.")
        p.hashtags.remove(tag)

    return _mutate(apply)
