"""HTTP client for safe, polite, sequential fetching of job detail pages."""

import datetime
import email.utils
import logging
import re
import time
import urllib.parse
from typing import Any, Callable

import httpx

from jobagent.fetcher.browser import fetch_with_playwright
from jobagent.fetcher.config import (
    ALERT_SITES,
    FETCH_DELAY_SECONDS,
    MAX_REDIRECTS,
    MAX_RESPONSE_BYTES,
    MAX_RETRIES,
    NO_RETRY_SITES,
    REQUEST_TIMEOUT_SECONDS,
    RETRY_DELAY_SECONDS,
    USER_AGENT,
)
from jobagent.fetcher.extract import extract_description_from_html
from jobagent.fetcher.platform import detect_platform
from jobagent.fetcher.safety import is_safe_url

logger = logging.getLogger(__name__)

CAPTCHA_PATTERNS = [
    "cf-browser-verification",
    "challenge-running",
    "turnstile",
    "recaptcha",
    "perimeterx",
    "datadome",
    "please verify you are a human",
    "security check to access",
    "attention required! | cloudflare",
]

LOGIN_URL_PATTERNS = [
    "/login",
    "/signin",
    "/sign-in",
    "/authwall",
    "/checkpoint",
    "/uas/login",
    "accounts.google.com",
]


def is_alert_site(hostname: str | None) -> bool:
    """Return True if hostname belongs to one of the 5 alert sites."""
    if not hostname:
        return False
    host = hostname.lower()
    return any(host == site or host.endswith("." + site) for site in ALERT_SITES)


def is_no_retry_site(hostname: str | None) -> bool:
    """Return True if hostname belongs to a no-retry alert site (LinkedIn, Naukri, Indeed)."""
    if not hostname:
        return False
    host = hostname.lower()
    return any(host == site or host.endswith("." + site) for site in NO_RETRY_SITES)


def parse_retry_after(header_val: str | None) -> float | None:
    """Parse Retry-After header into seconds."""
    if not header_val:
        return None
    try:
        return max(0.0, float(header_val))
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(header_val)
            diff = (dt - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
            return max(0.0, diff)
        except Exception:
            return None


class FetchOutcome:
    """Structured outcome of fetching a job link."""

    def __init__(
        self,
        detail_status: str,  # 'fetched', 'unavailable', 'expired', 'skipped_prefilter'
        description_text: str | None = None,
        final_link: str | None = None,
        platform: str = "unknown",
        fetch_method: str | None = None,
        http_status: int | None = None,
        note: str | None = None,
    ):
        self.detail_status = detail_status
        self.description_text = description_text
        self.final_link = final_link
        self.platform = platform
        self.fetch_method = fetch_method
        self.http_status = http_status
        self.note = note


def _is_login_wall(url: str, html: str) -> bool:
    """Check if redirect URL or page body represents a login or captcha wall."""
    parsed = urllib.parse.urlparse(url)
    path_lower = parsed.path.lower()
    for pattern in LOGIN_URL_PATTERNS:
        if pattern in path_lower or pattern in url.lower():
            return True

    lower_html = html.lower()
    for cap in CAPTCHA_PATTERNS:
        if cap in lower_html:
            return True

    return False


def fetch_job_url(
    url: str,
    client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> FetchOutcome:
    """Safely and politely fetch a job URL following redirects hop-by-hop.

    Enforces:
    - Hop-by-hop URL validation (scheme & SSRF checks)
    - Redirect limit (5) and loop detection
    - Non-retry vs retry site logic
    - Rate limits & Retry-After respect
    - Max response size cap
    - Playwright fallback for company/ATS pages only
    - Classification into fetched, unavailable, or expired
    """
    if sleep_fn is None:
        sleep_fn = time.sleep
    initial_safe, reason = is_safe_url(url)
    if not initial_safe:
        return FetchOutcome(
            detail_status="unavailable",
            final_link=url,
            platform=detect_platform(url),
            note=f"Unsafe initial URL: {reason}",
        )

    parsed_initial = urllib.parse.urlparse(url)
    no_retry = is_no_retry_site(parsed_initial.hostname)
    max_attempts = 1 if no_retry else (1 + MAX_RETRIES)

    current_url = url
    visited_urls: set[str] = set()

    # Create local client if not injected
    should_close_client = False
    if client is None:
        client = httpx.Client(
            follow_redirects=False,
            timeout=REQUEST_TIMEOUT_SECONDS,
            headers={"User-Agent": USER_AGENT},
        )
        should_close_client = True

    try:
        last_status: int | None = None
        last_error: str | None = None

        for attempt in range(max_attempts):
            if attempt > 0:
                sleep_fn(RETRY_DELAY_SECONDS)

            try:
                redirect_count = 0
                current_url = url
                visited_urls.clear()

                while redirect_count <= MAX_REDIRECTS:
                    # 1. Safety check for current hop
                    safe, sec_reason = is_safe_url(current_url)
                    if not safe:
                        return FetchOutcome(
                            detail_status="unavailable",
                            final_link=current_url,
                            platform=detect_platform(current_url),
                            note=f"Unsafe redirect URL: {sec_reason}",
                        )

                    if current_url in visited_urls:
                        return FetchOutcome(
                            detail_status="unavailable",
                            final_link=current_url,
                            platform=detect_platform(current_url),
                            note="Redirect loop detected",
                        )
                    visited_urls.add(current_url)

                    # Polite delay before request
                    sleep_fn(FETCH_DELAY_SECONDS)

                    resp = client.get(
                        current_url,
                        headers={"User-Agent": USER_AGENT},
                    )
                    last_status = resp.status_code

                    # Check for redirects (301, 302, 303, 307, 308)
                    if resp.is_redirect:
                        location = resp.headers.get("Location")
                        if not location:
                            return FetchOutcome(
                                detail_status="unavailable",
                                final_link=current_url,
                                platform=detect_platform(current_url),
                                http_status=resp.status_code,
                                note="Redirect missing Location header",
                            )
                        redirect_count += 1
                        if redirect_count > MAX_REDIRECTS:
                            return FetchOutcome(
                                detail_status="unavailable",
                                final_link=current_url,
                                platform=detect_platform(current_url),
                                http_status=resp.status_code,
                                note="Too many redirects",
                            )
                        # Resolve relative redirect
                        current_url = urllib.parse.urljoin(current_url, location)
                        continue

                    # Handled final hop
                    # Check for Retry-After on 429/503
                    retry_after = parse_retry_after(resp.headers.get("Retry-After"))
                    if retry_after is not None and retry_after > 0:
                        sleep_fn(min(retry_after, 60.0))

                    # Check 401, 403, 429
                    if resp.status_code in (401, 403, 429):
                        return FetchOutcome(
                            detail_status="unavailable",
                            final_link=current_url,
                            platform=detect_platform(current_url),
                            http_status=resp.status_code,
                            note=f"HTTP {resp.status_code} block / authwall",
                        )

                    # Check 404 or 410
                    if resp.status_code in (404, 410):
                        curr_parsed = urllib.parse.urlparse(current_url)
                        if is_alert_site(curr_parsed.hostname):
                            # Job site 404/410 might be a block -> keep as unavailable
                            return FetchOutcome(
                                detail_status="unavailable",
                                final_link=current_url,
                                platform=detect_platform(current_url),
                                http_status=resp.status_code,
                                note=f"HTTP {resp.status_code} on job site",
                            )
                        else:
                            # Company or ATS page 404/410 -> expired
                            return FetchOutcome(
                                detail_status="expired",
                                final_link=current_url,
                                platform=detect_platform(current_url),
                                http_status=resp.status_code,
                                note=f"HTTP {resp.status_code} on company/ATS page",
                            )

                    # Check 5xx server error
                    if resp.status_code >= 500:
                        last_error = f"HTTP {resp.status_code}"
                        if attempt < max_attempts - 1:
                            break  # retry outer loop
                        return FetchOutcome(
                            detail_status="unavailable",
                            final_link=current_url,
                            platform=detect_platform(current_url),
                            http_status=resp.status_code,
                            note=f"Server error: {last_error}",
                        )

                    # Check Content-Type
                    content_type = resp.headers.get("Content-Type", "").lower()
                    if (
                        content_type
                        and "text/html" not in content_type
                        and "xhtml" not in content_type
                    ):
                        return FetchOutcome(
                            detail_status="unavailable",
                            final_link=current_url,
                            platform=detect_platform(current_url),
                            http_status=resp.status_code,
                            note=f"Non-HTML Content-Type: {content_type}",
                        )

                    # Check response size cap
                    raw_content = resp.content
                    if len(raw_content) > MAX_RESPONSE_BYTES:
                        return FetchOutcome(
                            detail_status="unavailable",
                            final_link=current_url,
                            platform=detect_platform(current_url),
                            http_status=resp.status_code,
                            note="Response exceeded maximum allowed size",
                        )

                    html_text = resp.text

                    # Check login wall or CAPTCHA in body
                    if _is_login_wall(current_url, html_text):
                        return FetchOutcome(
                            detail_status="unavailable",
                            final_link=current_url,
                            platform=detect_platform(current_url),
                            http_status=resp.status_code,
                            note="Login wall or CAPTCHA detected",
                        )

                    # Attempt extraction
                    desc, is_closed, extract_note = extract_description_from_html(
                        html_text
                    )

                    if is_closed:
                        return FetchOutcome(
                            detail_status="expired",
                            description_text=desc,
                            final_link=current_url,
                            platform=detect_platform(current_url),
                            fetch_method="httpx",
                            http_status=resp.status_code,
                            note="Job closed phrase found on page",
                        )

                    if desc:
                        return FetchOutcome(
                            detail_status="fetched",
                            description_text=desc,
                            final_link=current_url,
                            platform=detect_platform(current_url),
                            fetch_method="httpx",
                            http_status=resp.status_code,
                            note=extract_note,
                        )

                    # Plain fetch succeeded (200), but description not found or too short.
                    # Check if company / ATS page eligible for Playwright fallback
                    curr_parsed = urllib.parse.urlparse(current_url)
                    if not is_alert_site(curr_parsed.hostname):
                        pw_html, pw_status, pw_url, pw_err = fetch_with_playwright(
                            current_url
                        )
                        if pw_html:
                            pw_desc, pw_closed, pw_note = extract_description_from_html(
                                pw_html
                            )
                            target_url = pw_url or current_url
                            if pw_closed:
                                return FetchOutcome(
                                    detail_status="expired",
                                    description_text=pw_desc,
                                    final_link=target_url,
                                    platform=detect_platform(target_url),
                                    fetch_method="playwright",
                                    http_status=pw_status or 200,
                                    note="Job closed phrase found via Playwright",
                                )
                            if pw_desc:
                                return FetchOutcome(
                                    detail_status="fetched",
                                    description_text=pw_desc,
                                    final_link=target_url,
                                    platform=detect_platform(target_url),
                                    fetch_method="playwright",
                                    http_status=pw_status or 200,
                                    note=f"Playwright fallback: {pw_note}",
                                )

                    # No description from plain fetch or Playwright
                    return FetchOutcome(
                        detail_status="unavailable",
                        final_link=current_url,
                        platform=detect_platform(current_url),
                        fetch_method="httpx",
                        http_status=resp.status_code,
                        note=extract_note or "Description text missing or too short",
                    )

            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last_error = str(exc)
                if attempt == max_attempts - 1:
                    return FetchOutcome(
                        detail_status="unavailable",
                        final_link=current_url,
                        platform=detect_platform(current_url),
                        note=f"Network/timeout error after {max_attempts} attempts: {exc}",
                    )
            except Exception as exc:
                return FetchOutcome(
                    detail_status="unavailable",
                    final_link=current_url,
                    platform=detect_platform(current_url),
                    note=f"Unexpected fetch error: {exc}",
                )

        return FetchOutcome(
            detail_status="unavailable",
            final_link=current_url,
            platform=detect_platform(current_url),
            http_status=last_status,
            note=f"Failed after {max_attempts} attempts: {last_error}",
        )

    finally:
        if should_close_client:
            client.close()
