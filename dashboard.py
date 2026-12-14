"""Дані та графіки для сторінки статистики (рендериться Flask на кожен запит, з кешем)."""

from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timedelta
from typing import Any

import pandas as pd
import plotly.graph_objects as go
from markupsafe import Markup

import mention_filters
import patterns
import storage
from config import BRAND_NAME_EN, BRAND_NAME_UK, BRANCHES, DATA_DIR, KYIV, Settings, load_settings
from pipeline import ALL_SOURCES, SOURCE_TITLES

log = logging.getLogger(__name__)

# Категоріальна палітра у фіксованому порядку (перевірена на розрізнення при дальтонізмі).
# Колір закріплений за словом за його порядком у списку, а не за рейтингом.
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
OTHER = "#9aa3ad"  # 9-те й далі слова
SEQ = "#2370cd"  # один відтінок для величини (регіони, GSC)
TEXT, MUTED, GRID, AXIS = "#1b2430", "#5f6b7a", "#edf0f4", "#d5dbe3"
FONT = "Inter, system-ui, -apple-system, Segoe UI, Roboto, Arial, sans-serif"

PLOTLY_CONFIG = {
    "responsive": True,
    "displaylogo": False,
    "modeBarButtonsToRemove": ["lasso2d", "select2d", "autoScale2d", "zoomIn2d", "zoomOut2d"],
    "locale": "uk",
}
STATUS_META = {
    "ok": ("✓", "Працює", "good"),
    "partial": ("!", "Частково", "warning"),
    "error": ("✕", "Помилка", "critical"),
    "skipped": ("–", "Не налаштовано", "neutral"),
}
BREAKOUT = 5000  # pytrends віддає «Breakout» як значення ≥ 5000


# --- допоміжне -------------------------------------------------------------


def series_colors(settings: Settings) -> dict[str, str]:
    """Колір для кожного слова: основні слова першими, далі неоднозначні."""
    order = settings.main_keywords + [k for k in settings.noisy_keywords if k in settings.keywords]
    return {kw: SERIES[i] if i < len(SERIES) else OTHER for i, kw in enumerate(order)}


def _style(fig: go.Figure, height: int = 360, legend: bool = True) -> go.Figure:
    fig.update_layout(
        height=height,
        template="plotly_white",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family=FONT, color=TEXT, size=12),
        margin=dict(l=8, r=8, t=8 if not legend else 36, b=8),
        showlegend=legend,
        legend=dict(orientation="h", yanchor="bottom", y=1.0, x=0, font=dict(color=TEXT, size=12),
                    bgcolor="rgba(0,0,0,0)", itemclick="toggle", itemdoubleclick="toggleothers"),
        hoverlabel=dict(bgcolor="#ffffff", bordercolor=AXIS, font=dict(color=TEXT, family=FONT)),
    )
    fig.update_xaxes(showgrid=False, linecolor=AXIS, tickfont=dict(color=MUTED), automargin=True, ticks="")
    fig.update_yaxes(gridcolor=GRID, zeroline=False, linecolor=AXIS, tickfont=dict(color=MUTED),
                     automargin=True, rangemode="tozero")
    return fig


def _html(fig: go.Figure) -> Markup:
    return Markup(fig.to_html(full_html=False, include_plotlyjs=False, config=PLOTLY_CONFIG))


def _num(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def _fmt_dt(iso: str | None) -> str | None:
    if not iso:
        return None
    return datetime.fromisoformat(iso).astimezone(KYIV).strftime("%d.%m.%Y, %H:%M")


def sparkline(values: list[float], color: str, width: int = 120, height: int = 32) -> Markup:
    """Маленький SVG-графік для картки."""
    vals = [float(v) for v in values if pd.notna(v)]
    if len(vals) < 2:
        return Markup("")
    top = max(vals) or 1.0
    step = width / (len(vals) - 1)
    pts = " ".join(f"{i * step:.1f},{height - 2 - (v / top) * (height - 4):.1f}" for i, v in enumerate(vals))
    return Markup(
        f'<svg class="spark" viewBox="0 0 {width} {height}" preserveAspectRatio="none" aria-hidden="true">'
        f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2" '
        f'stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/></svg>'
    )


# --- графіки ---------------------------------------------------------------


def line_chart(df: pd.DataFrame, keys: list[str], colors: dict[str, str], group: str = "keyword",
               y: str = "value", height: int = 360, hover_fmt: str = "%{y:.1f}") -> Markup | None:
    """Лінії по групах; легенда лише для ≥ 2 серій."""
    if df.empty:
        return None
    df = df.assign(date=pd.to_datetime(df["date"]))
    fig = go.Figure()
    for key in keys:
        sub = df[df[group] == key].sort_values("date")
        if sub.empty:
            continue
        fig.add_trace(go.Scatter(
            x=sub["date"], y=sub[y], name=key, mode="lines",
            line=dict(width=2, color=colors.get(key, OTHER)),
            hovertemplate=hover_fmt,
        ))
    if not fig.data:
        return None
    _style(fig, height, legend=len(fig.data) > 1).update_layout(hovermode="x unified")
    return _html(fig)


def single_series(x: pd.Series, y: pd.Series, name: str, height: int = 240, bars: bool = False,
                  hover_fmt: str = "%{y:,.0f}") -> Markup:
    """Один показник: лінія або стовпці, одним кольором, без легенди."""
    trace = (go.Bar(x=x, y=y, name=name, marker=dict(color=SEQ, cornerradius=4), hovertemplate=hover_fmt + "<extra></extra>")
             if bars else
             go.Scatter(x=x, y=y, name=name, mode="lines", line=dict(width=2, color=SEQ),
                        fill="tozeroy", fillcolor="rgba(35,112,205,0.08)", hovertemplate=hover_fmt + "<extra></extra>"))
    fig = go.Figure(trace)
    _style(fig, height, legend=False).update_layout(hovermode="x unified" if not bars else "closest", bargap=0.35)
    return _html(fig)


def regions_chart(regions: pd.DataFrame, keywords: list[str]) -> tuple[Markup | None, list[dict[str, Any]]]:
    """Сумарний інтерес по областях (один відтінок) + підказка з розбивкою по словах."""
    if regions.empty:
        return None, []
    latest = regions[regions["date"] == regions["date"].max()]
    if "fetched_at" in latest.columns:  # кілька зборів за день: лише останній (старі рядки не перезаписуються)
        latest = latest[latest["fetched_at"] == latest["fetched_at"].max()]
    latest = latest[latest["keyword"].isin(keywords)]
    pivot = latest.pivot_table(index="region", columns="keyword", values="value", aggfunc="sum", fill_value=0)
    if pivot.empty:
        return None, []
    total = pivot.sum(axis=1)
    pivot = pivot.loc[total > 0]
    total = total.loc[total > 0].sort_values(ascending=False)
    if total.empty:
        return None, []
    breakdown = [
        "<br>".join(f"{kw}: {pivot.at[r, kw]:.0f}" for kw in keywords if kw in pivot.columns and pivot.at[r, kw] > 0)
        for r in total.index
    ]
    fig = go.Figure(go.Bar(
        x=total.values, y=total.index, orientation="h",
        marker=dict(color=SEQ, cornerradius=4),
        customdata=breakdown,
        text=[f"{v:.0f}" for v in total.values], textposition="outside", cliponaxis=False,
        textfont=dict(color=TEXT),
        hovertemplate="<b>%{y}</b><br>%{customdata}<extra></extra>",
    ))
    _style(fig, height=max(260, 30 * len(total) + 40), legend=False).update_layout(bargap=0.3)
    fig.update_yaxes(autorange="reversed", gridcolor="rgba(0,0,0,0)", tickfont=dict(color=TEXT))
    fig.update_xaxes(showgrid=True, gridcolor=GRID, showticklabels=False)
    top = [{"region": r, "value": round(float(v), 1)} for r, v in total.head(3).items()]
    return _html(fig), top


# --- блоки -----------------------------------------------------------------


def keyword_cards(t12: pd.DataFrame, keywords: list[str], colors: dict[str, str]) -> list[dict[str, Any]]:
    """Картки: середнє за 4 тижні, зміна до попередніх 4, спарклайн за рік."""
    cards = []
    for kw in keywords:
        s = t12[t12["keyword"] == kw].sort_values("date")["value"].astype(float) if not t12.empty else pd.Series(dtype=float)
        cur = float(s.tail(4).mean()) if len(s) else None
        prev = float(s.iloc[-8:-4].mean()) if len(s) >= 8 else None
        delta = None
        if cur is not None and prev:
            delta = round((cur - prev) / prev * 100)
        was_zero = prev == 0 and bool(cur)
        cards.append({
            "keyword": kw,
            "color": colors.get(kw, OTHER),
            "value": None if cur is None else round(cur, 1),
            "delta": delta,
            "was_zero": was_zero,
            "low": bool(len(s)) and float(s.max()) == 0,
            "spark": sparkline(s.tolist(), colors.get(kw, OTHER)),
        })
    return cards


def related_blocks(related: pd.DataFrame, keywords: list[str], top_n: int = 10) -> list[dict[str, Any]]:
    """Пов'язані запити: топ (зі шкалою) і ті, що зростають."""
    if related.empty:
        return []
    latest = related[related["date"] == related["date"].max()]
    blocks = []
    for kw in keywords:
        sub = latest[latest["keyword"] == kw]
        if sub.empty:
            continue
        top = sub[sub["kind"] == "top"].sort_values("value", ascending=False).head(top_n)
        rising = sub[sub["kind"] == "rising"].sort_values("value", ascending=False).head(top_n)
        blocks.append({
            "keyword": kw,
            "top": [{"query": r.query, "value": int(r.value)} for r in top.itertuples()],
            "rising": [{"query": r.query,
                        "label": "різке зростання" if r.value >= BREAKOUT else f"+{int(r.value)}%"}
                       for r in rising.itertuples()],
        })
    return blocks


def gsc_block(gsc: pd.DataFrame) -> dict[str, Any] | None:
    """Підсумки Search Console за останні 28 днів + графіки + топ запитів."""
    if gsc.empty:
        return None
    gsc = gsc.assign(date=pd.to_datetime(gsc["date"]))
    end = gsc["date"].max()
    cur = gsc[gsc["date"] > end - timedelta(days=28)]
    prev = gsc[(gsc["date"] <= end - timedelta(days=28)) & (gsc["date"] > end - timedelta(days=56))]

    def totals(df: pd.DataFrame) -> dict[str, float]:
        clicks, impr = float(df["clicks"].sum()), float(df["impressions"].sum())
        pos = float((df["position"] * df["impressions"]).sum() / impr) if impr else 0.0
        return {"clicks": clicks, "impressions": impr, "ctr": clicks / impr * 100 if impr else 0.0, "position": pos}

    c, p = totals(cur), (totals(prev) if not prev.empty else None)

    def delta(key: str) -> float | None:
        if not p or not p[key]:
            return None
        return round((c[key] - p[key]) / p[key] * 100)

    daily = cur.groupby("date", as_index=False)[["clicks", "impressions"]].sum()
    g = cur.assign(pos_w=cur["position"] * cur["impressions"])
    agg = g.groupby("query", as_index=False).agg(
        clicks=("clicks", "sum"), impressions=("impressions", "sum"), pos_w=("pos_w", "sum"), is_brand=("is_brand", "max"))
    agg["position"] = (agg["pos_w"] / agg["impressions"].where(agg["impressions"] > 0)).round(1)
    agg["ctr"] = (agg["clicks"] / agg["impressions"].where(agg["impressions"] > 0) * 100).round(1)
    agg = agg.sort_values(["clicks", "impressions"], ascending=False).head(20)
    return {
        "period": f"{(end - timedelta(days=27)).strftime('%d.%m')}–{end.strftime('%d.%m.%Y')}",
        "kpis": [
            {"label": "Кліки", "value": f"{c['clicks']:,.0f}".replace(",", " "), "delta": delta("clicks"), "good_up": True},
            {"label": "Покази", "value": f"{c['impressions']:,.0f}".replace(",", " "), "delta": delta("impressions"), "good_up": True},
            {"label": "CTR", "value": f"{c['ctr']:.1f}%", "delta": delta("ctr"), "good_up": True},
            {"label": "Середня позиція", "value": f"{c['position']:.1f}", "delta": delta("position"), "good_up": False},
        ],
        "chart_clicks": single_series(daily["date"], daily["clicks"], "Кліки"),
        "chart_impr": single_series(daily["date"], daily["impressions"], "Покази"),
        "table": agg[["query", "clicks", "impressions", "ctr", "position", "is_brand"]].to_dict("records"),
    }


def status_rows(status: dict[str, Any]) -> list[dict[str, Any]]:
    """Стан джерел з іконкою та підписом."""
    rows = []
    for name in ALL_SOURCES:
        st = status.get(name) or {"state": "skipped"}
        icon, label, tone = STATUS_META.get(st.get("state"), ("?", "Невідомо", "neutral"))
        rows.append({
            "name": SOURCE_TITLES[name], "icon": icon, "label": label, "tone": tone,
            "last_ok": _fmt_dt(st.get("last_ok")), "checked_at": _fmt_dt(st.get("checked_at")),
            "message": (st.get("message") or "")[:220],
        })
    return rows


# --- згадки -----------------------------------------------------------------

# Фіксований порядок платформ = фіксовані кольори (не залежать від того, які є в даних)
PLATFORMS: dict[str, str] = {
    "news": "Новини", "web": "Вебсайти", "telegram": "Telegram",
    "instagram": "Instagram", "facebook": "Facebook", "tiktok": "TikTok",
    "threads": "Threads",
}
# Кольори платформ закріплені за платформою (не залежать від порядку чи наявності даних)
PLATFORM_COLORS: dict[str, str] = {
    "news": "#008a17",       # зелений
    "web": "#f2a600",        # жовтий
    "telegram": "#257de0",   # синій
    "instagram": "#d63f8c",  # рожевий
    "facebook": "#f47230",   # помаранчевий
    "tiktok": "#0aa5a0",     # бірюзовий
    "threads": "#6a4ce2",    # фіолетовий
}
WINDOWS = (("d1", 1), ("d7", 7), ("d30", 30), ("d182", 182))
WINDOW_TITLES = {"d1": "за день", "d7": "за тиждень", "d30": "за місяць", "d182": "за пів року"}
METRICS = (("likes", "вподобань"), ("comments", "коментарів"), ("shares", "поширень"), ("views", "переглядів"))


def _fmt_int(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ")


def mentions_block(df: pd.DataFrame, ig_tags: pd.DataFrame, noisy: list[str] | None = None,
                   per_tab: int = 60) -> dict[str, Any] | None:
    """Картки по платформах, графік нових згадок за тижнями, стрічка останніх згадок.

    Згадки, знайдені лише за неоднозначними запитами, не показуються.
    """
    if df.empty:
        return None
    if noisy:
        skip = {n.lower().replace(" ", "") for n in noisy}

        def relevant(q: str) -> bool:
            parts = [p.strip().lstrip("#").lower().replace(" ", "") for p in str(q).split(",") if p.strip()]
            return any(p not in skip for p in parts)

        keep = df["query"].fillna("").map(relevant)
        df = df[keep]
        if df.empty:
            return None
    df = df.copy()
    _num(df, [m for m, _ in METRICS])
    published = pd.to_datetime(df["published_at"], errors="coerce", utc=True, format="mixed")
    seen = pd.to_datetime(df["first_seen"], errors="coerce").dt.tz_localize(KYIV)
    df["when"] = published.dt.tz_convert(KYIV).fillna(seen)
    df["is_new"] = seen >= pd.Timestamp(datetime.now(KYIV).date(), tz=KYIV) - pd.Timedelta(days=7)
    platforms = [p for p in PLATFORMS if p in set(df["platform"])]

    # Зведення: усього зараз і нові за день / тиждень / місяць / пів року (за датою публікації)
    now = pd.Timestamp(datetime.now(KYIV))

    def counts(sub: pd.DataFrame) -> dict[str, Any]:
        row = {"total": _fmt_int(len(sub))}
        for key, days in WINDOWS:
            row[key] = int((sub["when"] >= now - pd.Timedelta(days=days)).sum())
        return row

    summary = [{"label": PLATFORMS[p], "color": PLATFORM_COLORS[p], **counts(df[df["platform"] == p])}
               for p in platforms]
    summary_total = {"label": "Усього", **counts(df)}
    cards = []
    for p in platforms:
        sub = df[df["platform"] == p]
        cards.append({"key": p, "label": PLATFORMS[p], "color": PLATFORM_COLORS[p],
                      "total": _fmt_int(len(sub)), "new": int(sub["is_new"].sum())})

    # Нові згадки за тижнями (за датою публікації, інакше — коли знайдено), 26 тижнів
    dated = df.dropna(subset=["when"])
    chart = None
    if not dated.empty:
        dated = dated.assign(week=dated["when"].dt.tz_localize(None).dt.to_period("W-SUN").dt.start_time)
        since = pd.Timestamp(datetime.now(KYIV).date()) - pd.Timedelta(weeks=26)
        weekly = dated[dated["week"] >= since].groupby(["week", "platform"]).size().unstack(fill_value=0)
        if not weekly.empty:
            fig = go.Figure()
            for p in platforms:
                if p in weekly.columns:
                    fig.add_bar(x=weekly.index, y=weekly[p], name=PLATFORMS[p],
                                marker={"color": PLATFORM_COLORS[p], "line": {"color": "#fff", "width": 1}},
                                hovertemplate="%{y} згадок<extra>" + PLATFORMS[p] + "</extra>")
            fig.update_layout(barmode="stack", bargap=0.25, hovermode="x unified")
            fig.update_xaxes(tickformat="%d.%m", hoverformat="тиждень з %d.%m.%Y")
            chart = _html(_style(fig, height=300))

    def item(r: pd.Series) -> dict[str, Any]:
        metrics = [f"{_fmt_int(r[m])} {label}" for m, label in METRICS if pd.notna(r.get(m)) and r.get(m)]
        def txt(key: str) -> str:
            value = r.get(key)
            return "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)

        title, text = txt("title"), txt("text")
        return {
            "platform": PLATFORMS.get(r["platform"], r["platform"]),
            "color": PLATFORM_COLORS.get(r["platform"], OTHER),
            "date": r["when"].strftime("%d.%m.%Y") if pd.notna(r["when"]) else "",
            "author": txt("author"),
            "title": title,
            "text": text if len(text) <= 280 else text[:279] + "…",
            "url": r["url"],
            "key": r["platform"],
            "query": txt("query"),
            "metrics": " · ".join(metrics),
            "new": bool(r["is_new"]),
        }

    ordered = df.sort_values("when", ascending=False, na_position="last")
    tabs = [{"key": "all", "label": "Усі", "count": len(df),
             "items": [item(r) for _, r in ordered.head(per_tab).iterrows()]}]
    for p in platforms:
        sub = ordered[ordered["platform"] == p]
        tabs.append({"key": p, "label": PLATFORMS[p], "count": len(sub),
                     "items": [item(r) for _, r in sub.head(per_tab).iterrows()]})

    tags = []
    if not ig_tags.empty:
        _num(ig_tags, ["media_count"])
        for tag, g in ig_tags.sort_values("date").groupby("hashtag"):
            last = g.iloc[-1]
            prev = g.iloc[-2]["media_count"] if len(g) > 1 else None
            tags.append({"tag": tag, "count": _fmt_int(last["media_count"]),
                         "delta": int(last["media_count"] - prev) if prev is not None else None,
                         "date": last["date"]})
        tags.sort(key=lambda t: -int(t["count"].replace(" ", "")))

    return {"summary": summary, "summary_total": summary_total, "cards": cards, "chart": chart, "tabs": tabs, "ig_tags": tags, "total": _fmt_int(len(df)),
            "new": int(df["is_new"].sum())}


# --- акаунти УАЛ ----------------------------------------------------------------

ACCOUNT_PLATFORMS = {"instagram": "Instagram", "facebook": "Facebook", "threads": "Threads", "telegram": "Telegram"}


def _capped(value: Any, seen: Any, covered: Any = None, days: int = 0) -> str | None:
    """«N+», якщо завантажені пости не покривають усе вікно (справжнє число може бути більшим)."""
    if value is None or pd.isna(value):
        return None
    value = int(value)
    if covered is not None and pd.notna(covered):
        return f"{value}+" if int(covered) < days else str(value)
    return f"{value}+" if seen and pd.notna(seen) and value >= int(seen) > 0 else str(value)


def accounts_block(df: pd.DataFrame, accounts: list[Any]) -> dict[str, Any] | None:
    """Підписники зараз і приріст за день/тиждень/місяць/пів року (з різниці знімків) + активність."""
    if df.empty or not accounts:
        return None
    df = df.copy()
    if "covered_days" not in df.columns:
        df["covered_days"] = None
    _num(df, ["followers", "posts_total", "posts_7d", "posts_30d", "covered_days", "recent_posts", "recent_likes",
              "recent_comments", "recent_views"])
    df["date"] = pd.to_datetime(df["date"])
    rows = []
    first_date = df["date"].min()
    totals: dict[str, Any] = {"followers": 0, "growth": {k: None for k, _ in WINDOWS}, "posts_30d": 0,
                              "posts_capped": False, "count": 0, "rounded": False}
    for acc in accounts:
        hist = df[(df["platform"] == acc.platform) & (df["handle"] == acc.handle)].dropna(subset=["followers"])
        hist = hist.sort_values("date")
        if hist.empty:
            rows.append({"label": acc.label, "platform": ACCOUNT_PLATFORMS.get(acc.platform, acc.platform),
                         "handle": acc.handle, "url": acc.url, "missing": True})
            continue
        last = hist.iloc[-1]
        growth: dict[str, int | None] = {}
        for key, days in WINDOWS:
            older = hist[hist["date"] <= last["date"] - pd.Timedelta(days=days)]
            growth[key] = int(last["followers"] - older.iloc[-1]["followers"]) if not older.empty else None
        totals["count"] += 1
        totals["followers"] += int(last["followers"])
        totals["rounded"] |= acc.platform == "facebook"
        for key, value in growth.items():
            if value is not None:
                totals["growth"][key] = (totals["growth"][key] or 0) + value
        p30 = last.get("posts_30d")
        if p30 is not None and pd.notna(p30):
            totals["posts_30d"] += int(p30)
            totals["posts_capped"] |= str(_capped(p30, last.get("recent_posts"), last.get("covered_days"), 30)).endswith("+")
        n = last.get("recent_posts")
        likes, comments = last.get("recent_likes"), last.get("recent_comments")
        avg_likes = likes / n if n and pd.notna(likes) else None
        avg_comments = comments / n if n and pd.notna(comments) else None
        er = ((avg_likes or 0) + (avg_comments or 0)) / last["followers"] * 100 \
            if last["followers"] and avg_likes is not None else None
        rows.append({
            "label": acc.label, "platform": ACCOUNT_PLATFORMS.get(acc.platform, acc.platform),
            "handle": acc.handle, "url": acc.url, "missing": False,
            "followers": _fmt_int(last["followers"]), "growth": growth,
            # видно лише n останніх постів: якщо всі вони у вікні, справжнє число може бути більшим
            "posts_7d": _capped(last.get("posts_7d"), n, last.get("covered_days"), 7),
            "posts_30d": _capped(last.get("posts_30d"), n, last.get("covered_days"), 30),
            "avg_likes": _fmt_int(avg_likes) if avg_likes is not None else None,
            "avg_comments": _fmt_int(avg_comments) if avg_comments is not None else None,
            "er": f"{er:.1f}".replace(".", ",") if er is not None else None,
            "rounded": acc.platform == "facebook",
            "date": last["date"].strftime("%d.%m.%Y"),
            "spark": sparkline(hist["followers"].tolist()[-60:], SEQ) if len(hist) > 1 else None,
        })
    totals["followers_fmt"] = _fmt_int(totals["followers"])
    return {"rows": rows, "since": first_date.strftime("%d.%m.%Y"), "windows": WINDOW_TITLES, "totals": totals}


# --- контекст ----------------------------------------------------------------

_cache: dict[str, Any] = {}
_cache_lock = threading.Lock()


def _cache_key() -> tuple:
    files = sorted(DATA_DIR.glob("*.csv")) + [
        DATA_DIR / "status.json", DATA_DIR / "patterns.json", DATA_DIR / "mention_flags.json",
    ]
    return tuple((f.name, f.stat().st_mtime_ns) for f in files if f.exists())


def build_context(branch: str = "") -> dict[str, Any]:
    """Контекст для шаблону dashboard.html.j2 (перераховується, лише коли змінились дані).

    branch — ключ філії з config.BRANCHES («» — уся УАЛ): акаунти й згадки лише цієї філії.
    """
    branch = branch if branch in BRANCHES else ""
    key = _cache_key()
    with _cache_lock:
        if _cache.get("key") != key:
            _cache.clear()
            _cache["key"] = key
        if branch not in _cache:
            _cache[branch] = _build(load_settings(), branch)
        return _cache[branch]


def _branch_pattern(branch: str) -> re.Pattern[str] | None:
    return re.compile(BRANCHES[branch][1], re.I) if branch else None


def branch_accounts(accounts: list[Any], branch: str) -> list[Any]:
    """Акаунти філії: місто в назві акаунта (як у адмінці) або в імені акаунта."""
    pattern = _branch_pattern(branch)
    if not pattern:
        return accounts
    stems = {"lviv": "lviv", "uzhhorod": "uzhhorod", "kyiv": "kyiv"}
    return [a for a in accounts if pattern.search(a.label or "") or stems[branch] in a.handle.lower()]


def branch_mentions(df: pd.DataFrame, branch: str, accounts: list[Any]) -> pd.DataFrame:
    """Згадки, де є місто філії (у заголовку, тексті чи авторі) або автор — акаунт філії."""
    pattern = _branch_pattern(branch)
    if not pattern or df.empty:
        return df
    content = (df["title"].fillna("").astype(str) + " " + df["text"].fillna("").astype(str) + " "
               + df["author"].fillna("").astype(str))
    own = {f"@{a.handle}".lower() for a in accounts}
    return df[content.str.contains(pattern) | df["author"].fillna("").str.lower().isin(own)]


def _build(settings: Settings, branch: str = "") -> dict[str, Any]:
    data = {name: storage.load(name) for name in storage.KEYS}
    _num(data["trends_12m"], ["value"]); _num(data["trends_7d"], ["value"]); _num(data["regions"], ["value"]); _num(data["countries"], ["value"])
    _num(data["related"], ["value"]); _num(data["gsc"], ["clicks", "impressions", "position"])
    _num(data["instagram"], ["recent_posts_24h"]); _num(data["facebook"], ["value"])
    if "is_brand" in data["gsc"].columns:
        data["gsc"]["is_brand"] = data["gsc"]["is_brand"].astype(str).str.lower() == "true"

    status = storage.load_status()
    pats = patterns.load()
    accounts = branch_accounts(pats.accounts, branch)
    colors = series_colors(settings)
    main_kw = settings.main_keywords
    noisy = [k for k in settings.noisy_keywords if k in settings.keywords]
    t12, t7 = data["trends_12m"], data["trends_7d"]
    regions_html, top_regions = regions_chart(data["regions"], main_kw)

    ig, fb = data["instagram"], data["facebook"]
    ig_tags = [f"#{h}" for h in settings.hashtags]
    ig_colors = {t: SERIES[i] if i < len(SERIES) else OTHER for i, t in enumerate(ig_tags)}
    fb_cards = []
    if not fb.empty:
        for metric, title in (("followers_count", "Підписники"), ("fan_count", "Вподобання сторінки")):
            s = fb[fb["metric"] == metric].sort_values("date")["value"]
            if len(s):
                fb_cards.append({"label": title, "value": f"{s.iloc[-1]:,.0f}".replace(",", " "),
                                 "delta": int(s.iloc[-1] - s.iloc[-8]) if len(s) >= 8 else None})
    fb_followers = fb[fb["metric"] == "followers_count"] if not fb.empty else fb

    last_ok = [st.get("last_ok") for st in status.values() if st.get("last_ok")]
    trends_ok = (status.get("trends") or {}).get("last_ok")
    stale = bool(trends_ok) and datetime.fromisoformat(trends_ok) < datetime.now(KYIV) - timedelta(days=2)

    return {
        "brand_uk": BRAND_NAME_UK,
        "brand_en": BRAND_NAME_EN,
        "updated_at": _fmt_dt(max(last_ok)) if last_ok else None,
        "stale": stale,
        "anchor": settings.anchor,
        "keywords": settings.keywords,
        "main_keywords": main_kw,
        "noisy": noisy,
        "colors": colors,
        "cards": keyword_cards(t12, main_kw, colors),
        "chart_12m": line_chart(t12, main_kw, colors),
        "chart_7d": line_chart(t7, main_kw, colors),
        # окремий графік: власна палітра з початку (ці слова не з'являються на основному)
        "chart_noisy": line_chart(t12, noisy, {k: SERIES[i % len(SERIES)] for i, k in enumerate(noisy)},
                                  height=260) if noisy else None,
        "chart_regions": regions_html,
        "top_regions": top_regions,
        "related": related_blocks(data["related"], settings.keywords),
        "related_date": data["related"]["date"].max() if not data["related"].empty else None,
        "gsc": gsc_block(data["gsc"]),
        "chart_ig": line_chart(ig, ig_tags, ig_colors, group="hashtag", y="recent_posts_24h",
                               height=300, hover_fmt="%{y:.0f}") if not ig.empty else None,
        "fb_cards": fb_cards,
        "chart_fb": single_series(pd.to_datetime(fb_followers["date"]), fb_followers["value"], "Підписники")
        if not fb_followers.empty and len(fb_followers) > 1 else None,
        "accounts": accounts_block(data["accounts"], accounts),
        "mentions": mentions_block(branch_mentions(mention_filters.apply(data["mentions"], pats.stop_words),
                                                   branch, accounts), data["ig_tags"], settings.noisy_keywords),
        "branch": branch,
        "branch_title": BRANCHES[branch][0] if branch else "Уся УАЛ",
        "branches": [("", "Уся УАЛ")] + [(k, v[0]) for k, v in BRANCHES.items()],
        "status": status_rows(status),
        "csv_files": [
            {"name": n, "size": f"{max(1, storage.csv_path(n).stat().st_size // 1024)} KB"}
            for n in storage.KEYS if storage.csv_path(n).exists()
        ],
    }
