"""Центральна конфігурація: шляхи, часовий пояс, налаштування збору."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
TEMPLATES_DIR = ROOT / "templates"
STATIC_DIR = ROOT / "static"

KYIV = ZoneInfo("Europe/Kyiv")

BRAND_NAME_UK = "Українська Академія Лідерства"
BRAND_NAME_EN = "Ukrainian Leadership Academy"

DEFAULT_KEYWORDS: list[str] = [
    "ual.ua",
    "уал",
    "ual",
    "ula",
    "юал",
    "ual ua",
    BRAND_NAME_UK,
    BRAND_NAME_EN,
    "академія лідерства",
]
# Якір має бути з найстабільнішим ненульовим обсягом в Україні.
# Перший реальний збір: «уал» ненульовий у 10 з 52 тижнів, «ual» лише у 3.
DEFAULT_ANCHOR = "уал"
DEFAULT_NOISY: list[str] = ["ual"]
DEFAULT_HASHTAGS: list[str] = [
    "ual",
    "уал",
    "ualua",
    "юал",
    "українськаакадеміялідерства",
    "ukrainianleadershipacademy",
    "академіялідерства",
]


# Філії для фільтра на сайті: ключ -> (назва, шаблон міста в тексті згадки, назві акаунта чи автора).
# Акаунт належить філії, якщо його назва в адмінці містить місто (напр., «Львів»).
BRANCHES: dict[str, tuple[str, str]] = {
    "lviv": ("Львів", r"львів|львов|lviv|lwów|lwow"),
    "uzhhorod": ("Ужгород", r"ужгород|uzhhorod|uzhgorod|закарпат"),
    "kyiv": ("Київ", r"київ|києв|киев|kyiv|kiev"),
}


# Власні акаунти УАЛ для стеження за підписниками й активністю: (платформа, акаунт, назва)
DEFAULT_ACCOUNTS: list[tuple[str, str, str]] = [
    ("instagram", "ual.ua", "Основний"),
    ("instagram", "ual.kyiv", "Київ"),
    ("instagram", "ual.lviv", "Львів"),
    ("instagram", "ual.uzhhorod", "Ужгород"),
    ("instagram", "ual.boarding.school", "Бординг"),
    ("facebook", "ualeadershipacademy", "Основний"),
    ("facebook", "ulalviv", "Львів"),
    ("threads", "ual.ua", "Основний"),
]


def now_kyiv() -> datetime:
    """Поточний час у Europe/Kyiv."""
    return datetime.now(KYIV)


def today_kyiv() -> date:
    """Поточна дата у Europe/Kyiv."""
    return now_kyiv().date()


def env_list(name: str, default: list[str]) -> list[str]:
    """Список з env-змінної через кому; порожні елементи відкидаються."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def env_float(name: str, default: float) -> float:
    """Float з env або значення за замовчуванням."""
    raw = os.getenv(name, "").strip()
    return float(raw) if raw else default


def env_int(name: str, default: int) -> int:
    """Int з env або значення за замовчуванням."""
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


def kyiv_tz_offset_minutes() -> int:
    """Зсув для pytrends (tz=360 означає UTC-6, тож для UTC+2 це -120)."""
    offset = now_kyiv().utcoffset()
    return -int(offset.total_seconds() // 60) if offset else 0


@dataclass(frozen=True)
class Settings:
    """Налаштування збору даних."""

    keywords: list[str]
    anchor: str
    noisy_keywords: list[str]
    hashtags: list[str]
    geo: str
    region_geo: str
    hl: str
    tz_offset: int
    category: int
    batch_size: int
    min_sleep: float
    max_sleep: float
    max_retries: int
    backoff_base: float
    backoff_max: float

    @property
    def main_keywords(self) -> list[str]:
        """Ключові слова без «шумних» (наприклад, ual = United Airlines)."""
        return [k for k in self.keywords if k not in self.noisy_keywords]


def load_settings(fast: bool = False) -> Settings:
    """Збирає Settings: патерни з data/patterns.json, решта з env.

    fast=True скорочує паузи (для локального дебагу).
    """
    import patterns  # локальний імпорт: patterns імпортує config

    p = patterns.load()
    keywords = p.terms
    if p.anchor not in keywords:
        keywords = [p.anchor, *keywords]
    return Settings(
        keywords=keywords,
        anchor=p.anchor,
        noisy_keywords=p.noisy_terms,
        hashtags=list(p.hashtags),
        # Google Trends — лише Україна (TRENDS_GEO="" — увесь світ із розбивкою за країнами).
        geo=os.getenv("TRENDS_GEO", "UA"),
        region_geo=os.getenv("TRENDS_REGION_GEO", "UA"),
        hl=os.getenv("TRENDS_HL", "uk-UA"),
        tz_offset=kyiv_tz_offset_minutes(),
        category=env_int("TRENDS_CATEGORY", 0),
        batch_size=min(5, env_int("TRENDS_BATCH_SIZE", 5)),
        min_sleep=2.0 if fast else env_float("TRENDS_MIN_SLEEP", 20.0),
        max_sleep=5.0 if fast else env_float("TRENDS_MAX_SLEEP", 60.0),
        max_retries=env_int("TRENDS_MAX_RETRIES", 5),
        backoff_base=10.0 if fast else env_float("TRENDS_BACKOFF_BASE", 60.0),
        backoff_max=env_float("TRENDS_BACKOFF_MAX", 600.0),
    )
