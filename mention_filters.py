"""Фільтри згадок: позначки «Не про УАЛ» (data/mention_flags.json) і стоп-слова (patterns.json).

Позначені згадки не показуються на сайті, але лишаються в mentions.csv; список позначених
видно в адмінці й у data/mention_flags.json — з нього зручно підбирати нові стоп-слова.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any

import pandas as pd

from config import DATA_DIR, now_kyiv

log = logging.getLogger(__name__)

FLAGS_FILE = DATA_DIR / "mention_flags.json"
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
    """Прибирає позначені «Не про УАЛ» і ті, що містять стоп-слова."""
    if df.empty:
        return df
    flagged = set(load_flags())
    keep = ~df["url"].isin(flagged)
    if stop_words:
        blob = (df.get("title", "").fillna("").astype(str) + " " + df.get("text", "").fillna("").astype(str)
                + " " + df.get("author", "").fillna("").astype(str)).str.casefold()
        for word in stop_words:
            keep &= ~blob.str.contains(word.casefold(), regex=False)
    return df[keep]
