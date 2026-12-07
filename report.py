"""Генерація docs/index.html (Jinja2 + Plotly через CDN)."""

from __future__ import annotations

import logging
import shutil
from typing import Any

import pandas as pd
import plotly.graph_objects as go
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

import storage
from config import BRAND_NAME_EN, BRAND_NAME_UK, DATA_DIR, DOCS_DIR, TEMPLATES_DIR, Settings, now_kyiv

log = logging.getLogger(__name__)

PALETTE = ["#0b3d91", "#d97706", "#0f766e", "#7c3aed", "#be123c", "#4b5563", "#0284c7", "#65a30d"]
PLOTLY_CONFIG = {
    "responsive": True,
    "displaylogo": False,
    "modeBarButtonsToRemove": ["lasso2d", "select2d", "autoScale2d"],
}
STATUS_LABELS = {"ok": "працює", "partial": "частково", "error": "помилка", "skipped": "не налаштовано"}


# --- графіки -------------------------------------------------------------


def _style(fig: go.Figure, height: int = 420) -> go.Figure:
    """Світла стримана тема для графіка."""
    axis = dict(gridcolor="#eef1f5", zerolinecolor="#d5dbe4", linecolor="#c9d1dd")
    fig.update_layout(
        template="plotly_white",
        height=height,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#ffffff",
        colorway=PALETTE,
        font=dict(family="Inter, system-ui, -apple-system, Segoe UI, Roboto, Arial, sans-serif",
                  color="#1c2533", size=12),
        margin=dict(l=48, r=12, t=16, b=40),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, bgcolor="rgba(0,0,0,0)"),
        hoverlabel=dict(bgcolor="#ffffff", bordercolor="#c9d1dd", font_color="#1c2533"),
        xaxis=axis,
        yaxis=axis,
    )
    return fig


def _html(fig: go.Figure) -> Markup:
    return Markup(fig.to_html(full_html=False, include_plotlyjs=False, config=PLOTLY_CONFIG))


def _lines(df: pd.DataFrame, keywords: list[str], x_col: str = "date", y_col: str = "value",
           group_col: str = "keyword", dashed: bool = False) -> Markup | None:
    """Лінійний графік: одна лінія на значення group_col."""
    if df.empty:
        return None
    df = df.assign(**{x_col: pd.to_datetime(df[x_col])})
    fig = go.Figure()
    for kw in keywords:
        sub = df[df[group_col] == kw].sort_values(x_col)
        if sub.empty:
            continue
        fig.add_trace(
            go.Scatter(
                x=sub[x_col], y=sub[y_col], name=kw, mode="lines",
                line=dict(width=2.2, dash="dot" if dashed else "solid"),
                hovertemplate="%{y:.1f}",
            )
        )
    if not fig.data:
        return None
    _style(fig).update_layout(hovermode="x unified")
    return _html(fig)


def _regions_chart(regions: pd.DataFrame, keywords: list[str]) -> Markup | None:
    """Stacked horizontal bar по областях за останню дату збору."""
    if regions.empty:
        return None
    latest = regions[regions["date"] == regions["date"].max()]
    latest = latest[latest["keyword"].isin(keywords)]
    pivot = latest.pivot_table(index="region", columns="keyword", values="value", aggfunc="sum", fill_value=0)
    pivot = pivot.loc[pivot.sum(axis=1) > 0]
    if pivot.empty:
        return None
    pivot = pivot.loc[pivot.sum(axis=1).sort_values().index]
    fig = go.Figure()
    for kw in [k for k in keywords if k in pivot.columns]:
        fig.add_trace(go.Bar(y=pivot.index, x=pivot[kw], name=kw, orientation="h",
                             hovertemplate="%{y}: %{x:.1f}<extra>" + kw + "</extra>"))
    _style(fig, height=max(380, 24 * len(pivot) + 110)).update_layout(barmode="stack", bargap=0.25)
    fig.update_yaxes(automargin=True)
    return _html(fig)


def _gsc_chart(gsc: pd.DataFrame) -> Markup | None:
    """Кліки та покази по днях (дві осі)."""
    if gsc.empty:
        return None
    daily = gsc.groupby("date", as_index=False)[["clicks", "impressions"]].sum()
    daily["date"] = pd.to_datetime(daily["date"])
    fig = go.Figure()
    fig.add_trace(go.Bar(x=daily["date"], y=daily["impressions"], name="Покази",
                         marker_color="rgba(11,61,145,0.18)"))
    fig.add_trace(go.Scatter(x=daily["date"], y=daily["clicks"], name="Кліки", yaxis="y2",
                             mode="lines+markers", line=dict(color="#d97706", width=2.4)))
    _style(fig).update_layout(
        hovermode="x unified",
        yaxis2=dict(overlaying="y", side="right", showgrid=False, color="#d97706"),
    )
    return _html(fig)


# --- таблиці / KPI -------------------------------------------------------


def _kpis(trends: pd.DataFrame, keywords: list[str]) -> list[dict[str, Any]]:
    """Середнє за останні 4 тижні та зміна відносно попередніх 4."""
    cards: list[dict[str, Any]] = []
    if trends.empty:
        return cards
    for kw in keywords:
        series = trends[trends["keyword"] == kw].sort_values("date")["value"].astype(float)
        if len(series) < 2:
            continue
        cur, prev = series.tail(4).mean(), series.iloc[-8:-4].mean() if len(series) >= 8 else float("nan")
        delta = None if pd.isna(prev) or prev == 0 else round((cur - prev) / prev * 100, 1)
        cards.append({"keyword": kw, "value": round(cur, 1), "delta": delta})
    return cards


def _related_table(related: pd.DataFrame, keywords: list[str], top_n: int = 10) -> list[dict[str, Any]]:
    """Related queries за останню дату: [{keyword, top: [...], rising: [...]}]."""
    if related.empty:
        return []
    latest = related[related["date"] == related["date"].max()]
    blocks = []
    for kw in keywords:
        sub = latest[latest["keyword"] == kw]
        if sub.empty:
            continue
        block = {"keyword": kw}
        for kind in ("top", "rising"):
            rows = sub[sub["kind"] == kind].sort_values("value", ascending=False).head(top_n)
            block[kind] = rows[["query", "value"]].to_dict("records")
        blocks.append(block)
    return blocks


def _gsc_table(gsc: pd.DataFrame, top_n: int = 25) -> list[dict[str, Any]]:
    """Топ запитів GSC за період (позиція — середня, зважена на покази)."""
    if gsc.empty:
        return []
    g = gsc.assign(pos_w=gsc["position"].astype(float) * gsc["impressions"].astype(float))
    agg = g.groupby("query", as_index=False).agg(
        clicks=("clicks", "sum"), impressions=("impressions", "sum"),
        pos_w=("pos_w", "sum"), is_brand=("is_brand", "max"),
    )
    agg["position"] = (agg["pos_w"] / agg["impressions"].where(agg["impressions"] > 0)).round(1)
    agg["ctr"] = (agg["clicks"] / agg["impressions"].where(agg["impressions"] > 0) * 100).round(2)
    agg = agg.sort_values(["clicks", "impressions"], ascending=False).head(top_n)
    return agg[["query", "clicks", "impressions", "ctr", "position", "is_brand"]].to_dict("records")


def _status_rows(status: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for name in ("trends", "gsc", "instagram", "facebook"):
        st = status.get(name)
        if st:
            rows.append({"name": name, "label": STATUS_LABELS.get(st.get("state"), "?"), **st})
    return rows


def _publish_csv() -> list[dict[str, str]]:
    """Копіює data/*.csv у docs/data/ для завантаження зі сторінки."""
    target = DOCS_DIR / "data"
    target.mkdir(parents=True, exist_ok=True)
    files = []
    for name in storage.KEYS:
        src = storage.csv_path(name)
        if src.exists():
            shutil.copy2(src, target / src.name)
            size_kb = max(1, src.stat().st_size // 1024)
            files.append({"name": name, "href": f"data/{src.name}", "size": f"{size_kb} KB"})
    return files


# --- рендер --------------------------------------------------------------


def build_report(settings: Settings, status: dict[str, Any]) -> str:
    """Рендерить docs/index.html; повертає шлях."""
    data = {name: storage.load(name) for name in storage.KEYS}
    t12, t7 = data["trends_12m"], data["trends_7d"]
    noisy = [k for k in settings.noisy_keywords if k in settings.keywords]
    main_kw = settings.main_keywords

    for df, cols in ((t12, ["value"]), (t7, ["value"]), (data["regions"], ["value"]),
                     (data["related"], ["value"]), (data["gsc"], ["clicks", "impressions", "position"]),
                     (data["instagram"], ["recent_posts_24h"]), (data["facebook"], ["value"])):
        for c in cols:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
    if "is_brand" in data["gsc"].columns:
        data["gsc"]["is_brand"] = data["gsc"]["is_brand"].astype(str).str.lower() == "true"

    ig, fb = data["instagram"], data["facebook"]
    context = {
        "brand_uk": BRAND_NAME_UK,
        "brand_en": BRAND_NAME_EN,
        "updated_at": now_kyiv().strftime("%d.%m.%Y %H:%M"),
        "tz": "Europe/Kyiv",
        "keywords": settings.keywords,
        "main_keywords": main_kw,
        "noisy": noisy,
        "anchor": settings.anchor,
        "kpis": _kpis(t12, main_kw),
        "chart_12m": _lines(t12, main_kw),
        "chart_12m_noisy": _lines(t12, noisy, dashed=True) if noisy else None,
        "chart_7d": _lines(t7, main_kw),
        "chart_regions": _regions_chart(data["regions"], main_kw),
        "related": _related_table(data["related"], settings.keywords),
        "related_date": data["related"]["date"].max() if not data["related"].empty else None,
        "chart_gsc": _gsc_chart(data["gsc"]),
        "gsc_table": _gsc_table(data["gsc"]),
        "chart_ig": _lines(ig, sorted(ig["hashtag"].unique()), y_col="recent_posts_24h",
                           group_col="hashtag") if not ig.empty else None,
        "chart_fb": _lines(fb, sorted(fb["metric"].unique()), group_col="metric") if not fb.empty else None,
        "status": _status_rows(status),
        "csv_files": _publish_csv(),
    }

    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR), autoescape=select_autoescape(["html", "j2"]))
    html = env.get_template("index.html.j2").render(**context)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    out = DOCS_DIR / "index.html"
    out.write_text(html, encoding="utf-8")
    (DOCS_DIR / ".nojekyll").touch()
    log.info("Звіт згенеровано: %s (%d KB)", out.relative_to(DATA_DIR.parent), len(html) // 1024)
    return str(out)
