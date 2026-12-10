"""Google Trends через pytrends: пачки по 5 слів, якірне слово, retry при 429."""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Callable, TypeVar

import pandas as pd
import requests
from pytrends.request import TrendReq

try:
    from pytrends.exceptions import TooManyRequestsError
except ImportError:  # pragma: no cover - старі версії pytrends

    class TooManyRequestsError(Exception):  # type: ignore[no-redef]
        """Заглушка для версій pytrends без цього винятку."""


from config import Settings, now_kyiv, today_kyiv

log = logging.getLogger(__name__)
T = TypeVar("T")

TIMEFRAME_12M = "today 12-m"
TIMEFRAME_7D = "now 7-d"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


class TrendsUnavailable(RuntimeError):
    """Google Trends не відповів після всіх спроб (зазвичай 429)."""


def is_configured() -> bool:
    """Trends не потребує ключів."""
    return True


def make_batches(keywords: list[str], anchor: str, size: int = 5) -> list[list[str]]:
    """Ділить слова на пачки ≤ size, у кожній пачці першим іде якірне слово."""
    if size < 2:
        raise ValueError("batch size must be >= 2 (anchor + keyword)")
    others = [k for k in dict.fromkeys(keywords) if k != anchor]
    if not others:
        return [[anchor]]
    step = size - 1
    return [[anchor, *others[i : i + step]] for i in range(0, len(others), step)]


def _is_retryable(exc: Exception) -> bool:
    """429 або мережева помилка — можна повторити."""
    if isinstance(exc, (TooManyRequestsError, requests.exceptions.RequestException)):
        return True
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", None) == 429:
        return True
    return "429" in str(exc)


def normalize_batches(
    frames: list[tuple[int, pd.DataFrame]], anchor: str, index_name: str
) -> pd.DataFrame:
    """Зводить пачки до шкали першої через якірне слово; повертає long-формат.

    factor = mean(anchor у першій пачці) / mean(anchor у поточній пачці).
    Якщо якір нульовий — значення лишаються сирими, normalized=False.
    """
    parts: list[pd.DataFrame] = []
    ref_mean: float | None = None
    for batch_idx, wide in frames:
        if wide is None or wide.empty:
            continue
        wide = wide.drop(columns=["isPartial"], errors="ignore").copy()
        anchor_mean = float(wide[anchor].mean()) if anchor in wide.columns else 0.0
        is_reference = ref_mean is None
        if is_reference:
            ref_mean, factor, normalized = anchor_mean, 1.0, True
        elif ref_mean and anchor_mean > 0:
            factor, normalized = ref_mean / anchor_mean, True
        else:
            factor, normalized = 1.0, False
            log.warning("Пачка %d: якір '%s' = 0, нормалізація неможлива", batch_idx, anchor)

        wide.index.name = index_name
        wide.columns.name = None
        long = wide.reset_index().melt(id_vars=[index_name], var_name="keyword", value_name="value_raw")
        if not is_reference:
            long = long[long["keyword"] != anchor]
        long["value"] = (long["value_raw"].astype(float) * factor).round(2)
        long["batch"] = batch_idx
        long["factor"] = round(factor, 4)
        long["normalized"] = normalized
        parts.append(long)
    if not parts:
        return pd.DataFrame()
    return pd.concat(parts, ignore_index=True)


class TrendsCollector:
    """Збирає interest_over_time (12 міс., 7 днів), регіони та related queries."""

    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self._client: TrendReq | None = None
        self._payload_key: tuple[tuple[str, ...], str] | None = None
        self._requests_made = 0
        self.errors: list[str] = []

    # --- низькорівневе ---------------------------------------------------

    def _new_client(self) -> TrendReq:
        self._payload_key = None
        return TrendReq(
            hl=self.s.hl,
            tz=self.s.tz_offset,
            timeout=(10, 30),
            requests_args={"headers": {"User-Agent": USER_AGENT}},
        )

    def _pause(self) -> None:
        """Випадкова пауза між запитами (крім першого)."""
        if self._requests_made:
            delay = random.uniform(self.s.min_sleep, self.s.max_sleep)
            log.debug("Пауза %.1f с", delay)
            time.sleep(delay)
        self._requests_made += 1

    def _call(self, desc: str, fn: Callable[[TrendReq], T]) -> T:
        """Виконує fn з exponential backoff при 429/мережевих помилках."""
        for attempt in range(1, self.s.max_retries + 1):
            self._pause()
            try:
                if self._client is None:
                    self._client = self._new_client()
                return fn(self._client)
            except Exception as exc:  # noqa: BLE001 - класифікуємо нижче
                if not _is_retryable(exc):
                    raise
                if attempt == self.s.max_retries:
                    raise TrendsUnavailable(f"{desc}: {exc}") from exc
                wait = min(
                    self.s.backoff_max,
                    self.s.backoff_base * 2 ** (attempt - 1) + random.uniform(0, self.s.backoff_base),
                )
                log.warning(
                    "%s: %s (спроба %d/%d), чекаю %.0f с",
                    desc, type(exc).__name__, attempt, self.s.max_retries, wait,
                )
                time.sleep(wait)
                self._client = None  # нові cookies
        raise TrendsUnavailable(desc)  # pragma: no cover

    def _job(self, batch: list[str], timeframe: str, method: str, geo: str) -> Callable[[TrendReq], Any]:
        """Повертає функцію, що (за потреби) будує payload і викликає метод pytrends."""

        def run(client: TrendReq) -> Any:
            key = (tuple(batch), timeframe, geo)
            if self._payload_key != key:
                # pytrends робить `self.geo = geo or self.geo`: порожнє geo (увесь світ) не скидає
                # попередню країну, тож скидаємо її самі.
                client.geo = geo
                client.build_payload(
                    batch, cat=self.s.category, timeframe=timeframe, geo=geo, gprop=""
                )
                self._payload_key = key
            if method == "interest_over_time":
                return client.interest_over_time()
            if method == "interest_by_region":
                return client.interest_by_region(resolution="REGION", inc_low_vol=True)
            if method == "interest_by_country":
                return client.interest_by_region(resolution="COUNTRY", inc_low_vol=True)
            if method == "related_queries":
                try:
                    return client.related_queries()
                except (IndexError, KeyError):  # відомий баг pytrends: немає даних
                    return {}
            raise ValueError(method)

        return run

    # --- публічне --------------------------------------------------------

    def collect(self) -> dict[str, pd.DataFrame]:
        """Повертає {'trends_12m', 'trends_7d', 'regions', 'countries', 'related'} -> DataFrame."""
        batches = make_batches(self.s.keywords, self.s.anchor, self.s.batch_size)
        log.info("Trends: %d пачок, якір '%s': %s", len(batches), self.s.anchor, batches)

        frames: dict[str, list[tuple[int, pd.DataFrame]]] = {
            "trends_12m": [], "trends_7d": [], "regions": [], "countries": [],
        }
        related_rows: list[dict[str, Any]] = []
        geo, region_geo = self.s.geo, self.s.region_geo or self.s.geo
        jobs = [
            ("trends_12m", TIMEFRAME_12M, "interest_over_time", geo),
            ("related", TIMEFRAME_12M, "related_queries", geo),
            ("trends_7d", TIMEFRAME_7D, "interest_over_time", geo),
        ]
        if not geo:  # увесь світ: розбивка за країнами
            jobs.insert(1, ("countries", TIMEFRAME_12M, "interest_by_country", ""))
        jobs.append(("regions", TIMEFRAME_12M, "interest_by_region", region_geo))
        aborted = False
        for i, batch in enumerate(batches):
            for name, timeframe, method, job_geo in jobs:
                if aborted:
                    self.errors.append(f"{name} batch {i}: skipped after rate limit")
                    continue
                desc = f"{name} [{i + 1}/{len(batches)}] {batch}"
                try:
                    result = self._call(desc, self._job(batch, timeframe, method, job_geo))
                except TrendsUnavailable as exc:
                    log.error("Google Trends недоступний, зупиняю збір: %s", exc)
                    self.errors.append(str(exc))
                    aborted = True
                    continue
                except Exception as exc:  # noqa: BLE001
                    log.exception("Помилка %s", desc)
                    self.errors.append(f"{desc}: {exc}")
                    continue
                log.info("OK: %s", desc)
                if name == "related":
                    related_rows.extend(self._related_rows(result, i))
                else:
                    frames[name].append((i, result))

        return self._assemble(frames, related_rows)

    def _related_rows(self, result: dict[str, Any] | None, batch_idx: int) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for keyword, kinds in (result or {}).items():
            if batch_idx > 0 and keyword == self.s.anchor:
                continue
            for kind in ("top", "rising"):
                df = (kinds or {}).get(kind)
                if df is None or df.empty:
                    continue
                for rec in df.itertuples(index=False):
                    rows.append(
                        {"keyword": keyword, "kind": kind, "query": rec.query, "value": int(rec.value)}
                    )
        return rows

    def _assemble(
        self, frames: dict[str, list[tuple[int, pd.DataFrame]]], related_rows: list[dict[str, Any]]
    ) -> dict[str, pd.DataFrame]:
        fetched_at = now_kyiv().isoformat(timespec="seconds")
        today = today_kyiv().isoformat()
        out: dict[str, pd.DataFrame] = {}

        for name, fmt in (("trends_12m", "%Y-%m-%d"), ("trends_7d", "%Y-%m-%d %H:%M")):
            df = normalize_batches(frames[name], self.s.anchor, "date")
            if not df.empty:
                df["date"] = pd.to_datetime(df["date"]).dt.strftime(fmt)
                out[name] = df

        for name in ("regions", "countries"):
            df = normalize_batches(frames[name], self.s.anchor, "region")
            if not df.empty:
                df.insert(0, "date", today)
                out[name] = df

        if related_rows:
            related = pd.DataFrame(related_rows)
            related.insert(0, "date", today)
            out["related"] = related

        for df in out.values():
            df["fetched_at"] = fetched_at
        return out


def collect(settings: Settings) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Зручна обгортка: повертає (датафрейми, список помилок)."""
    collector = TrendsCollector(settings)
    data = collector.collect()
    return data, collector.errors
