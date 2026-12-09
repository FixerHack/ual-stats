"""Зберігання історії в data/*.csv з дедуплікацією за ключем (дата + ключове слово …)."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import pandas as pd

from config import DATA_DIR

log = logging.getLogger(__name__)

# Ключ дедуплікації для кожного датасету. Нові дані перезаписують старі
# (Google Trends перераховує шкалу при кожному запиті).
KEYS: dict[str, list[str]] = {
    "trends_12m": ["date", "keyword"],
    "trends_7d": ["date", "keyword"],
    "regions": ["date", "keyword", "region"],
    "countries": ["date", "keyword", "region"],
    "related": ["date", "keyword", "kind", "query"],
    "gsc": ["date", "query"],
    "instagram": ["date", "hashtag"],
    "facebook": ["date", "metric"],
    "mentions": ["platform", "url"],
    "ig_tags": ["date", "hashtag"],
    "accounts": ["date", "platform", "handle"],
}
# Колонки, у яких зберігається перше значення (коли згадку знайшли вперше)
PRESERVE_FIRST: dict[str, list[str]] = {"mentions": ["first_seen"]}
STATUS_FILE = DATA_DIR / "status.json"


def csv_path(name: str) -> Path:
    """Шлях до CSV датасету."""
    return DATA_DIR / f"{name}.csv"


def load(name: str) -> pd.DataFrame:
    """Читає датасет; якщо файлу немає — порожній DataFrame."""
    path = csv_path(name)
    if not path.exists() or path.stat().st_size == 0:
        return pd.DataFrame()
    keys = KEYS.get(name, [])
    return pd.read_csv(path, dtype={k: str for k in keys}, keep_default_na=False, na_values=[""])


def save(name: str, df: pd.DataFrame) -> int:
    """Дописує df у data/<name>.csv з дедуплікацією; повертає кількість рядків у файлі."""
    if df is None or df.empty:
        return 0
    keys = KEYS[name]
    missing = [k for k in keys if k not in df.columns]
    if missing:
        raise ValueError(f"{name}: немає ключових колонок {missing}")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    new = df.copy()
    for k in keys:
        new[k] = new[k].astype(str)
    old = load(name)
    merged = pd.concat([old, new], ignore_index=True) if not old.empty else new
    for col in PRESERVE_FIRST.get(name, []):
        if col in merged.columns:
            merged[col] = merged.groupby(keys, sort=False)[col].transform("first")
    merged = merged.drop_duplicates(subset=keys, keep="last").sort_values(keys, kind="stable")
    tmp = csv_path(name).with_suffix(".tmp")
    merged.to_csv(tmp, index=False)
    os.replace(tmp, csv_path(name))  # атомарно: сайт не прочитає напівзаписаний файл
    log.info("%s: +%d рядків, всього %d", name, len(new), len(merged))
    return len(merged)


def load_status() -> dict[str, Any]:
    """Статус джерел з попереднього запуску."""
    if STATUS_FILE.exists():
        try:
            return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log.warning("status.json пошкоджений, починаю заново")
    return {}


def save_status(status: dict[str, Any]) -> None:
    """Записує статус джерел."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATUS_FILE)
