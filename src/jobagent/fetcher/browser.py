"""Playwright browser fallback for JavaScript-rendered company/ATS pages."""

import logging
from typing import Any

from jobagent.fetcher.config import PLAYWRIGHT_TIMEOUT_SECONDS, USER_AGENT

logger = logging.getLogger(__name__)

_warned_missing_chromium = False


def fetch_with_playwright(
    url: str,
) -> tuple[str | None, int | None, str | None, str | None]:
    """Fetch page content using headless Chromium via Playwright.

    Returns:
        (html_content, http_status, final_url, error_note)
    """
    global _warned_missing_chromium

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        if not _warned_missing_chromium:
            logger.warning(
                "Playwright package not installed. Skipping browser fallback. Run 'pip install playwright'."
            )
            _warned_missing_chromium = True
        return None, None, None, "Playwright not installed"

    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception as exc:
                if not _warned_missing_chromium:
                    logger.warning(
                        "Chromium is not installed for Playwright (%s). Skipping browser fallback. Run 'playwright install chromium' to enable.",
                        exc,
                    )
                    _warned_missing_chromium = True
                return None, None, None, f"Chromium not available: {exc}"

            try:
                context = browser.new_context(
                    user_agent=USER_AGENT,
                    accept_downloads=False,
                )
                page = context.new_page()
                page.set_default_timeout(PLAYWRIGHT_TIMEOUT_SECONDS * 1000)

                # Block images, fonts, media to be fast and safe
                def _handle_route(route: Any) -> None:
                    if route.request.resource_type in [
                        "image",
                        "media",
                        "font",
                        "stylesheet",
                    ]:
                        route.abort()
                    else:
                        route.continue_()

                page.route("**/*", _handle_route)

                resp = page.goto(url, wait_until="domcontentloaded")
                status = resp.status if resp else 200
                final_url = page.url
                html = page.content()
                return html, status, final_url, None
            finally:
                browser.close()
    except Exception as exc:
        logger.warning("Playwright fetch failed for %s: %s", url, exc)
        return None, None, None, str(exc)
