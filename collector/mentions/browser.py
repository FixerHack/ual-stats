"""Спільний браузер (Playwright + Chromium) для платформ, де пошук рендериться JavaScript.

Встановлення браузера один раз: `.venv/bin/python -m playwright install chromium`
(start.sh робить це сам). SCRAPE_HEADLESS=0 показує вікно браузера — зручно для перевірки.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator

from collector.mentions.common import USER_AGENT, parse_cookies


def cookies_for(raw: str, domain: str) -> list[dict[str, Any]]:
    """Рядок cookie «a=1; b=2» -> формат Playwright для домену."""
    return [
        {"name": k, "value": v, "domain": domain, "path": "/", "secure": True, "sameSite": "None"}
        for k, v in parse_cookies(raw).items()
    ]


@contextmanager
def browser_page(cookies: list[dict[str, Any]] | None = None) -> Iterator[Any]:
    """Сторінка Chromium з українською локаллю і (опційно) cookie сесії."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=os.getenv("SCRAPE_HEADLESS", "1") != "0")
        context = browser.new_context(
            locale="uk-UA",
            timezone_id="Europe/Kyiv",
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 900},
        )
        if cookies:
            context.add_cookies(cookies)
        page = context.new_page()
        page.set_default_timeout(45_000)
        try:
            yield page
        finally:
            context.close()
            browser.close()


def captcha_cleared(page: Any, selector: str, wait_s: int = 120) -> bool:
    """True, якщо капчі немає. Якщо вікно браузера видно (SCRAPE_HEADLESS=0), чекає,
    поки людина розв'яже капчу вручну; автоматично капчу не розв'язуємо."""
    def visible() -> bool:
        loc = page.locator(selector)
        return any(loc.nth(i).is_visible() for i in range(loc.count()))

    if not visible():
        return True
    if os.getenv("SCRAPE_HEADLESS", "1") != "0":
        return False
    import logging

    logging.getLogger(__name__).warning("Капча: розв'яжіть її у вікні браузера (чекаю до %d с)", wait_s)
    for _ in range(wait_s):
        page.wait_for_timeout(1000)
        if not visible():
            return True
    return False


def scroll(page: Any, times: int, wait_ms: int = 2500) -> None:
    """Прокручує сторінку, щоб підвантажити більше результатів."""
    for _ in range(times):
        page.mouse.wheel(0, 4000)
        page.wait_for_timeout(wait_ms)
