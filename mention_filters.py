"""Фільтри згадок: позначки «Не про УАЛ» (data/mention_flags.json) і стоп-слова (patterns.json).

Позначені згадки не показуються на сайті, але лишаються в mentions.csv; список позначених
видно в адмінці й у data/mention_flags.json — з нього зручно підбирати нові стоп-слова.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from typing import Any

import pandas as pd

from config import DATA_DIR, now_kyiv

log = logging.getLogger(__name__)

FLAGS_FILE = DATA_DIR / "mention_flags.json"

# Згадка рахується, лише якщо в ній є всі три слова разом: «Українська академія лідерства»
# (у будь-якому відмінку й регістрі, зокрема як хештег без пробілів) або англійською чи російською.
_GAP = r"[\s_\-–—«»\"'.]*"
PHRASE_RE = re.compile(
    rf"українськ\w*{_GAP}академі\w*{_GAP}лідерств\w*"
    rf"|ukrainian{_GAP}leadership{_GAP}academy"
    rf"|украинск\w*{_GAP}академи\w*{_GAP}лидерств\w*",
    re.IGNORECASE,
)


def require_phrase() -> bool:
    """MENTION_REQUIRE_PHRASE=0 вимикає перевірку на повну назву."""
    return os.getenv("MENTION_REQUIRE_PHRASE", "1") != "0"


def has_phrase(text: str) -> bool:
    """Чи є в тексті повна назва академії (всі три слова разом)."""
    return bool(PHRASE_RE.search(text or ""))
_lock = threading.RLock()


def load_flags() -> dict[str, dict[str, Any]]:
    """url -> {platform, author, query, text, flagged_at}."""
    with _lock:
        if not FLAGS_FILE.exists():
            return {}
        try:
            return json.loads(FLAGS_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log.exception("mention_flags.json пошкоджений")
            return {}


def _save(flags: dict[str, dict[str, Any]]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = FLAGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(flags, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, FLAGS_FILE)


def flag(url: str, info: dict[str, Any]) -> None:
    """Позначає згадку як «Не про УАЛ» (зберігає текст для аналізу)."""
    if not url:
        raise ValueError("Немає посилання на згадку.")
    with _lock:
        flags = load_flags()
        flags[url] = {**{k: str(v)[:600] for k, v in info.items()},
                      "flagged_at": now_kyiv().isoformat(timespec="seconds")}
        _save(flags)


def unflag(url: str) -> None:
    """Повертає згадку на сайт."""
    with _lock:
        flags = load_flags()
        if flags.pop(url, None) is not None:
            _save(flags)


def stop_word_hits(text: str, stop_words: list[str]) -> list[str]:
    """Які стоп-слова трапляються в тексті (без урахування регістру)."""
    low = text.casefold()
    return [w for w in stop_words if w.casefold() in low]


def apply(df: pd.DataFrame, stop_words: list[str]) -> pd.DataFrame:
    """Прибирає позначені «Не про УАЛ», ті, що містять стоп-слова, і ті, де немає повної назви."""
    if df.empty:
        return df
    flagged = set(load_flags())
    keep = ~df["url"].isin(flagged)
    content = df["title"].fillna("").astype(str) + " " + df["text"].fillna("").astype(str)
    if require_phrase():
        keep &= content.str.contains(PHRASE_RE)
    if stop_words:
        blob = (content + " " + df["author"].fillna("").astype(str)).str.casefold()
        for word in stop_words:
            keep &= ~blob.str.contains(word.casefold(), regex=False)
    return df[keep]
