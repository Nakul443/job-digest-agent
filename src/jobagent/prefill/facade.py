"""Restricted browser facade for Phase 6C/6D/6E.

Guarantees by construction (Section 4.2):
- Never exposes a Playwright Page, Locator, or Browser attribute on the facade instance.
- Exposes ONLY: open_form, read_fields, fill_field, upload_resume, take_screenshot, check_blockers, wait_for_user.
- Refuses any submit element, ordinary <button>, submit-like accessible text, or Enter/Return key.
- Launches visible (headed) Chromium with a fresh non-persistent context (never headless fallback).
"""

import logging
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from jobagent.prefill.adapters.base import PlatformAdapter
from jobagent.prefill.config import FIELD_FILL_DELAY_MS
from jobagent.prefill.fields import BlockerKind, FillResult, FormField

logger = logging.getLogger(__name__)

# Allowed facade tool names (asserted in 6E tests)
ALLOWED_FACADE_METHODS: frozenset[str] = frozenset(
    {
        "open_form",
        "read_fields",
        "fill_field",
        "upload_resume",
        "take_screenshot",
        "check_blockers",
        "wait_for_user",
    }
)

_SUBMIT_TEXT_RE = re.compile(
    r"\b(submit|apply|send\s+application|complete\s+application|submit\s+application)\b",
    re.IGNORECASE,
)

# Module-private storage so BrowserFacade instances NEVER expose raw Playwright objects
_SESSIONS: dict[int, dict[str, Any]] = {}


class NeverSubmitError(RuntimeError):
    """Raised whenever an operation would risk submitting a form."""


class VisibleBrowserUnavailableError(RuntimeError):
    """Raised when a visible (headed) Chromium browser cannot start."""


def validate_element_safe_to_click(
    tag_name: str,
    input_type: str | None = None,
    accessible_text: str | None = None,
    inside_dropdown_widget: bool = False,
) -> None:
    """Enforce Section 4.2 rule 2: refuse submit elements, non-dropdown buttons, and submit-like text."""
    tag = (tag_name or "").strip().lower()
    itype = (input_type or "").strip().lower()
    text = (accessible_text or "").strip()

    if itype == "submit":
        raise NeverSubmitError("Refused to click element with type='submit'.")

    if tag == "button" and not inside_dropdown_widget:
        raise NeverSubmitError("Refused to click <button> outside a dropdown widget.")

    if text and _SUBMIT_TEXT_RE.search(text):
        raise NeverSubmitError(
            f"Refused to click element with submit-like text: '{text}'."
        )


def validate_key_safe(key: str) -> None:
    """Enforce Section 4.2 rule 3: Enter/Return keys are banned entirely."""
    if key in ("\r", "\n") or (key or "").strip().lower() in (
        "enter",
        "return",
        "numpadenter",
    ):
        raise NeverSubmitError(f"Refused to send banned key '{key}'.")


class BrowserFacade:
    """Restricted browser facade wrapping Playwright with a fresh visible Chromium context."""

    def __init__(
        self,
        adapter: PlatformAdapter,
        delay_ms: int = FIELD_FILL_DELAY_MS,
        headless: bool = False,
    ) -> None:
        self._adapter = adapter
        self._delay_ms = delay_ms
        self._headless = headless
        self._current_url = ""

    def _ensure_browser(self) -> dict[str, Any]:
        sid = id(self)
        if sid in _SESSIONS:
            return _SESSIONS[sid]

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise VisibleBrowserUnavailableError(
                "Playwright is not installed. Run: pip install playwright && playwright install chromium"
            ) from exc

        pw = sync_playwright().start()
        try:
            browser = pw.chromium.launch(headless=self._headless)
            context = browser.new_context(accept_downloads=False)
            page = context.new_page()
            page.set_default_timeout(15000)
        except Exception as exc:
            try:
                pw.stop()
            except Exception:
                pass
            raise VisibleBrowserUnavailableError(
                f"Could not launch Chromium browser: {exc}"
            ) from exc

        session_data = {
            "pw": pw,
            "browser": browser,
            "context": context,
            "page": page,
        }
        _SESSIONS[sid] = session_data
        return session_data

    def _get_page(self) -> Any:
        sid = id(self)
        if sid not in _SESSIONS:
            raise RuntimeError("Browser session not open. Call open_form() first.")
        return _SESSIONS[sid]["page"]

    def open_form(self, url: str) -> tuple[BlockerKind, str]:
        """Open form URL (and follow posting->application href if needed, without clicking)."""
        if not self._adapter.matches_url(url) and not url.startswith("file://"):
            raise ValueError(
                f"URL '{url}' does not match platform '{self._adapter.platform_name}'."
            )

        sess = self._ensure_browser()
        page = sess["page"]
        page.goto(url, wait_until="domcontentloaded")
        self._current_url = page.url

        html = page.content()
        blocker, note = self._adapter.detect_blocker(html, page.url)

        # If posting page links to a separate application form, navigate via href (no click)
        if blocker == "unrecognised_form":
            app_href = self._adapter.find_application_form_href(html, page.url)
            if app_href and app_href != page.url:
                page.goto(app_href, wait_until="domcontentloaded")
                self._current_url = page.url
                html = page.content()
                blocker, note = self._adapter.detect_blocker(html, page.url)

        return blocker, note

    def check_blockers(self) -> tuple[BlockerKind, str]:
        """Re-check the current page for blockers (CAPTCHA, login, closed, unrecognised)."""
        page = self._get_page()
        return self._adapter.detect_blocker(page.content(), page.url)

    def read_fields(self) -> list[FormField]:
        """Read all fields on the current page via the adapter and sync live values."""
        page = self._get_page()
        fields = self._adapter.parse_fields(page.content())

        for f in fields:
            if not f.selector or f.field_type in ("file", "unsupported"):
                continue
            try:
                loc = page.locator(f.selector).first
                if loc.count() == 0:
                    continue
                if f.field_type == "checkbox":
                    f.current_value = "true" if loc.is_checked() else ""
                elif f.field_type in ("text", "textarea", "email", "tel", "number", "url", "select", "combobox"):
                    f.current_value = (loc.input_value() or "").strip()
            except Exception:
                pass
        return fields

    def _safe_click_widget(self, selector: str, inside_dropdown_widget: bool = True) -> None:
        """Click an element only after verifying it is not a submit control."""
        page = self._get_page()
        loc = page.locator(selector).first
        tag = loc.evaluate("el => el.tagName.toLowerCase()")
        itype = loc.get_attribute("type")
        text = (loc.inner_text() or loc.get_attribute("aria-label") or "").strip()
        validate_element_safe_to_click(
            tag_name=tag,
            input_type=itype,
            accessible_text=text,
            inside_dropdown_widget=inside_dropdown_widget,
        )
        loc.click()

    def fill_field(self, field: FormField, value: str) -> FillResult:
        """Fill a single field and read the value back to verify it stuck."""
        if field.field_type in ("file", "unsupported"):
            return FillResult(
                field_id=field.field_id,
                success=False,
                error=f"Cannot fill field of type '{field.field_type}'",
            )
        if not field.selector:
            return FillResult(
                field_id=field.field_id,
                success=False,
                error="Field has no selector",
            )

        page = self._get_page()
        loc = page.locator(field.selector).first

        try:
            # Verify element is not a submit input
            itype = loc.get_attribute("type")
            if (itype or "").lower() == "submit":
                raise NeverSubmitError("Refused to fill element with type='submit'.")

            if field.field_type in ("text", "textarea", "email", "tel", "number", "url", "combobox"):
                loc.fill(value)
                time.sleep(self._delay_ms / 1000.0)
                read_back = (loc.input_value() or "").strip()
                ok = read_back == value.strip()
                return FillResult(
                    field_id=field.field_id,
                    success=ok,
                    read_back_value=read_back,
                    error=None if ok else "Read-back value did not match",
                )

            if field.field_type == "select":
                loc.select_option(label=value)
                time.sleep(self._delay_ms / 1000.0)
                read_back = loc.evaluate(
                    "el => el.options[el.selectedIndex] ? el.options[el.selectedIndex].text.trim() : ''"
                )
                ok = read_back.lower() == value.strip().lower()
                return FillResult(
                    field_id=field.field_id,
                    success=ok,
                    read_back_value=read_back,
                    error=None if ok else "Selected option did not match",
                )

            if field.field_type == "checkbox":
                should_check = value.strip().lower() in ("true", "yes", "1", "checked")
                if should_check:
                    loc.check()
                else:
                    loc.uncheck()
                time.sleep(self._delay_ms / 1000.0)
                checked = loc.is_checked()
                ok = checked == should_check
                return FillResult(
                    field_id=field.field_id,
                    success=ok,
                    read_back_value="true" if checked else "false",
                    error=None if ok else "Checkbox state did not match",
                )

            if field.field_type == "radio":
                loc.check()
                time.sleep(self._delay_ms / 1000.0)
                checked = loc.is_checked()
                return FillResult(
                    field_id=field.field_id,
                    success=checked,
                    read_back_value=value if checked else "",
                    error=None if checked else "Radio option did not stick",
                )

            return FillResult(
                field_id=field.field_id,
                success=False,
                error=f"Unsupported fill type '{field.field_type}'",
            )
        except NeverSubmitError:
            raise
        except Exception as exc:
            return FillResult(
                field_id=field.field_id,
                success=False,
                error=str(exc),
            )

    def upload_resume(self, field: FormField, resume_path: str) -> FillResult:
        """Upload the user's resume file to the resume file input only."""
        if field.field_type != "file" or not field.is_resume_input:
            return FillResult(
                field_id=field.field_id,
                success=False,
                error="Field is not a resume file input",
            )
        path = Path(resume_path)
        if not path.exists():
            return FillResult(
                field_id=field.field_id,
                success=False,
                error="Resume file not found on disk",
            )

        page = self._get_page()
        try:
            loc = page.locator(field.selector).first
            loc.set_input_files(str(path))
            time.sleep(self._delay_ms / 1000.0)
            read_back = (loc.input_value() or "").strip()
            ok = path.name in read_back or bool(read_back)
            return FillResult(
                field_id=field.field_id,
                success=ok,
                read_back_value=path.name if ok else "",
                error=None if ok else "Resume upload could not be verified",
            )
        except Exception as exc:
            return FillResult(
                field_id=field.field_id,
                success=False,
                error=str(exc),
            )

    def take_screenshot(self, path: str | Path) -> Path:
        """Take a full-page screenshot and save it to path."""
        page = self._get_page()
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(out), full_page=True)
        return out

    def wait_for_user(
        self,
        message: str = "Review the form in the browser, then press Enter here when done...",
        input_fn: Callable[[str], str] = input,
    ) -> None:
        """Pause and wait for the user in the terminal (CAPTCHA pause or final handover)."""
        input_fn(message)

    def close(self) -> None:
        """Close browser context, browser, and Playwright cleanly."""
        sid = id(self)
        sess = _SESSIONS.pop(sid, None)
        if not sess:
            return
        for key in ("context", "browser"):
            obj = sess.get(key)
            if obj:
                try:
                    obj.close()
                except Exception:
                    pass
        pw = sess.get("pw")
        if pw:
            try:
                pw.stop()
            except Exception:
                pass

    def __enter__(self) -> "BrowserFacade":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
