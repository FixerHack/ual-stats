"""Google Search Console API: запити, покази, кліки, позиції для ual.ua.

Авторизація сервісним акаунтом: GSC_CREDENTIALS_JSON (вміст JSON, зручно
для GitHub Secrets) або GOOGLE_APPLICATION_CREDENTIALS (шлях до файлу).
Сервісний акаунт треба додати користувачем ресурсу в Search Console.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import timedelta

import pandas as pd

from config import Settings, env_int, now_kyiv, today_kyiv

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]
ROW_LIMIT = 25000


def is_configured() -> bool:
    """Є облікові дані сервісного акаунта."""
    path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "")
    return bool(os.getenv("GSC_CREDENTIALS_JSON") or (path and os.path.exists(path)))


def _credentials():  # type: ignore[no-untyped-def]
    from google.oauth2 import service_account

    raw = os.getenv("GSC_CREDENTIALS_JSON")
    if raw:
        return service_account.Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
    return service_account.Credentials.from_service_account_file(
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"], scopes=SCOPES
    )


def collect(settings: Settings) -> pd.DataFrame:
    """DataFrame: date, query, clicks, impressions, ctr, position, is_brand, fetched_at."""
    if not is_configured():
        log.info("GSC: немає облікових даних — пропускаю")
        return pd.DataFrame()

    from googleapiclient.discovery import build

    site = os.getenv("GSC_SITE_URL", "sc-domain:ual.ua")
    days = env_int("GSC_DAYS", 28)
    end = today_kyiv() - timedelta(days=1)
    start = end - timedelta(days=days - 1)

    service = build("searchconsole", "v1", credentials=_credentials(), cache_discovery=False)
    rows: list[dict] = []
    start_row = 0
    while True:
        body = {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "dimensions": ["date", "query"],
            "rowLimit": ROW_LIMIT,
            "startRow": start_row,
            "dataState": "all",
        }
        resp = service.searchanalytics().query(siteUrl=site, body=body).execute()
        batch = resp.get("rows", [])
        for r in batch:
            rows.append(
                {
                    "date": r["keys"][0],
                    "query": r["keys"][1],
                    "clicks": r.get("clicks", 0),
                    "impressions": r.get("impressions", 0),
                    "ctr": round(r.get("ctr", 0.0), 4),
                    "position": round(r.get("position", 0.0), 2),
                }
            )
        if len(batch) < ROW_LIMIT:
            break
        start_row += ROW_LIMIT

    df = pd.DataFrame(rows, columns=["date", "query", "clicks", "impressions", "ctr", "position"])
    pattern = re.compile("|".join(re.escape(k.lower()) for k in settings.keywords))
    df["is_brand"] = df["query"].str.lower().str.contains(pattern)
    df["fetched_at"] = now_kyiv().isoformat(timespec="seconds")
    log.info("GSC %s: %d рядків за %s…%s", site, len(df), start, end)
    return df
