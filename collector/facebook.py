"""Facebook Graph API: метрики ВЛАСНОЇ сторінки (без скрапінгу).

Потрібні FB_PAGE_ID і FB_PAGE_TOKEN (Page access token). Додаткові
insights-метрики задаються через FB_INSIGHT_METRICS (Meta регулярно
деприкейтить метрики, тому за замовчуванням беремо тільки поля сторінки).
"""

from __future__ import annotations

import logging
import os

import pandas as pd

from collector.meta import graph_get
from config import Settings, env_list, now_kyiv, today_kyiv

log = logging.getLogger(__name__)


def is_configured() -> bool:
    """Є FB_PAGE_ID і FB_PAGE_TOKEN."""
    return bool(os.getenv("FB_PAGE_ID") and os.getenv("FB_PAGE_TOKEN"))


def collect(settings: Settings) -> pd.DataFrame:
    """DataFrame: date, metric, value, fetched_at."""
    if not is_configured():
        log.info("Facebook: немає FB_PAGE_ID/FB_PAGE_TOKEN — пропускаю")
        return pd.DataFrame()
    page_id, token = os.environ["FB_PAGE_ID"], os.environ["FB_PAGE_TOKEN"]

    page = graph_get(page_id, token, {"fields": "name,followers_count,fan_count"})
    rows = [
        {"metric": field, "value": page[field]}
        for field in ("followers_count", "fan_count")
        if page.get(field) is not None
    ]

    for metric in env_list("FB_INSIGHT_METRICS", []):
        try:
            data = graph_get(f"{page_id}/insights", token, {"metric": metric, "period": "day"})
            values = (data.get("data") or [{}])[0].get("values") or []
            if values:
                rows.append({"metric": metric, "value": values[-1].get("value")})
        except Exception as exc:  # noqa: BLE001 - одна метрика не валить решту
            log.warning("Facebook insights '%s': %s", metric, exc)

    df = pd.DataFrame(rows)
    df.insert(0, "date", today_kyiv().isoformat())
    df["fetched_at"] = now_kyiv().isoformat(timespec="seconds")
    log.info("Facebook '%s': %d метрик", page.get("name"), len(df))
    return df
