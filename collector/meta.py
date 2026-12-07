"""Спільний клієнт Meta Graph API (Instagram/Facebook) без витоку токена в логи."""

from __future__ import annotations

import os
from typing import Any

import requests

GRAPH_VERSION = os.getenv("META_GRAPH_VERSION", "v21.0")
BASE_URL = f"https://graph.facebook.com/{GRAPH_VERSION}"


class GraphError(RuntimeError):
    """Помилка Graph API (повідомлення без URL і токена)."""


def graph_get(path: str, token: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """GET до Graph API. Помилки перетворюються на GraphError без токена."""
    query = dict(params or {})
    query["access_token"] = token
    url = path if path.startswith("https://") else f"{BASE_URL}/{path.lstrip('/')}"
    try:
        resp = requests.get(url, params=query, timeout=30)
    except requests.exceptions.RequestException as exc:
        raise GraphError(f"network error: {type(exc).__name__}") from None
    if resp.status_code != 200:
        try:
            err = resp.json().get("error", {})
            msg = f"{err.get('type')} {err.get('code')}: {err.get('message')}"
        except ValueError:
            msg = resp.text[:200]
        raise GraphError(f"HTTP {resp.status_code} on /{path.split('?')[0]}: {msg}")
    return resp.json()


def next_page_url(payload: dict[str, Any]) -> str | None:
    """URL наступної сторінки (вже містить токен — не логувати!)."""
    return (payload.get("paging") or {}).get("next")
