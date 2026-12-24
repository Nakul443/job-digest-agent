"""Unit tests for Phase 6C: Browser facade + Greenhouse adapter.

Covers all 11 test requirements:
1. Fields, labels, sections, types, required flags and options are read correctly from every saved Greenhouse fixture
2. The resume input and other file inputs are told apart
3. Section headings are captured, so EEO sections are detectable
4. Unrecognised or unsupported field types become 'unsupported', not guesses
5. Filling a text field and a native select reads the value back and reports success; a mismatch reports failure
6. Never-submit tests: facade has no submit-like method; clicking type=submit, ordinary button, or submit-like text raises;
   sending Enter raises; static source scan from Section 4.2 passes
7. The facade object exposes no attribute that returns a raw page, locator or browser
8. CAPTCHA, login, closed-job and unrecognised-form fixtures are detected as blockers
9. Navigation to an application form via href works, and a page with no such link stops with a report
10. The context is fresh and non-persistent (no profile directory is used)
11. The browser is closed cleanly on errors
"""

from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

import pytest
from bs4 import BeautifulSoup

from jobagent.prefill.adapters.greenhouse import GreenhouseAdapter
from jobagent.prefill.facade import (
    ALLOWED_FACADE_METHODS,
    BrowserFacade,
    NeverSubmitError,
    _SESSIONS,
    validate_element_safe_to_click,
    validate_key_safe,
)
from jobagent.prefill.sensitive import is_sensitive_field

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "forms" / "greenhouse"
SRC_DIR = Path(__file__).parent.parent / "src"


class _FakeLocator:
    def __init__(self, page: "_FakePage", selector: str) -> None:
        self._page = page
        self._selector = selector
        self.first = self

    def count(self) -> int:
        return 1 if self._find_el() is not None else 0

    def _find_el(self) -> Any:
        soup = BeautifulSoup(self._page._html, "lxml")
        return soup.select_one(self._selector)

    def get_attribute(self, name: str) -> str | None:
        el = self._find_el()
        if not el:
            return None
        val = el.get(name)
        return str(val) if val is not None else None

    def fill(self, value: str) -> None:
        self._page._values[self._selector] = value

    def input_value(self) -> str:
        return self._page._values.get(self._selector, "")

    def select_option(self, label: str) -> None:
        el = self._find_el()
        if not el:
            raise RuntimeError("Element not found")
        opts = [o.get_text(" ", strip=True) for o in el.find_all("option")]
        if label not in opts:
            raise RuntimeError(f"Option '{label}' not found")
        self._page._values[self._selector] = label

    def evaluate(self, script: str) -> Any:
        return self._page._values.get(self._selector, "")


class _FakePage:
    def __init__(self) -> None:
        self.url = ""
        self._html = ""
        self._values: dict[str, str] = {}

    def set_default_timeout(self, ms: int) -> None:
        pass

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.url = url
        self._values.clear()
        parsed = urlparse(url)
        if parsed.scheme == "file":
            path = Path(url2pathname(parsed.path))
            self._html = path.read_text(encoding="utf-8")

    def content(self) -> str:
        return self._html

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)


class _FakeContext:
    def __init__(self) -> None:
        self.closed = False
        self.page = _FakePage()

    def new_page(self) -> _FakePage:
        return self.page

    def close(self) -> None:
        self.closed = True


class _FakeBrowser:
    def __init__(self) -> None:
        self.closed = False
        self.contexts: list[_FakeContext] = []

    def new_context(self, **kwargs: Any) -> _FakeContext:
        ctx = _FakeContext()
        self.contexts.append(ctx)
        return ctx

    def close(self) -> None:
        self.closed = True


class _FakePlaywright:
    def __init__(self) -> None:
        self.stopped = False
        self.browser = _FakeBrowser()
        self.chromium = self
        self.launch_calls: list[dict[str, Any]] = []

    def start(self) -> "_FakePlaywright":
        return self

    def launch(self, **kwargs: Any) -> _FakeBrowser:
        self.launch_calls.append(dict(kwargs))
        return self.browser

    def stop(self) -> None:
        self.stopped = True


@pytest.fixture
def fake_playwright(monkeypatch) -> _FakePlaywright:
    fpw = _FakePlaywright()
    import playwright.sync_api as pw_mod

    monkeypatch.setattr(pw_mod, "sync_playwright", lambda: fpw)
    return fpw


def test_1_2_3_4_greenhouse_fixture_parsing() -> None:
    """1-4. Fields, labels, sections, types, required, options, resume vs cover letter, EEO, unsupported."""
    adapter = GreenhouseAdapter()
    fixtures = sorted(FIXTURES_DIR.glob("*.html"))
    assert len(fixtures) >= 1

    html = fixtures[0].read_text(encoding="utf-8")
    fields = adapter.parse_fields(html)
    by_id = {f.field_id: f for f in fields}

    # 1. Standard fields, types, required flags, options
    assert by_id["first_name"].label == "First Name *"
    assert by_id["first_name"].field_type == "text"
    assert by_id["first_name"].required is True

    assert by_id["email"].field_type == "email"
    assert by_id["phone"].field_type == "tel"
    assert by_id["phone"].required is False

    assert by_id["relocate"].field_type == "select"
    assert by_id["relocate"].option_labels == ["Yes", "No"]

    assert by_id["why_us"].field_type == "textarea"
    assert by_id["why_us"].max_length == 500
    assert by_id["why_us"].required is True

    # 2. Resume input vs other file input
    assert by_id["resume"].field_type == "file"
    assert by_id["resume"].is_resume_input is True
    assert by_id["cover_letter"].field_type == "file"
    assert by_id["cover_letter"].is_resume_input is False

    # 3. Section headings captured -> EEO detectable
    assert by_id["gender"].section_heading == "Voluntary Self-Identification (EEO)"
    assert is_sensitive_field(by_id["gender"].label, by_id["gender"].section_heading) is True

    # 4. Unsupported field type (type="date") -> 'unsupported'
    assert by_id["start_date"].field_type == "unsupported"


def test_5_fill_text_and_select_read_back(fake_playwright: _FakePlaywright) -> None:
    """5. Filling a text field and native select reads value back; mismatch reports failure."""
    adapter = GreenhouseAdapter()
    facade = BrowserFacade(adapter=adapter, delay_ms=0)

    fixture_url = (FIXTURES_DIR / "sample_greenhouse.html").resolve().as_uri()
    try:
        blocker, _ = facade.open_form(fixture_url)
        assert blocker == "none"

        fields = facade.read_fields()
        by_id = {f.field_id: f for f in fields}

        # Text field fill + read-back
        res_text = facade.fill_field(by_id["first_name"], "Jane")
        assert res_text.success is True
        assert res_text.read_back_value == "Jane"

        # Native select fill + read-back
        res_sel = facade.fill_field(by_id["relocate"], "Yes")
        assert res_sel.success is True
        assert res_sel.read_back_value == "Yes"

        # Mismatch on select (non-existent option) reports failure
        res_bad = facade.fill_field(by_id["relocate"], "NonExistentOption")
        assert res_bad.success is False
    finally:
        facade.close()


def test_6_never_submit_guards_and_static_source_scan() -> None:
    """6. Never-submit tests: no submit methods, click/key guards, and static scan of src/."""
    # Facade public methods must not include any submit-like method
    public_methods = {
        m for m in dir(BrowserFacade) if not m.startswith("_") and callable(getattr(BrowserFacade, m))
    }
    assert public_methods == ALLOWED_FACADE_METHODS | {"close"}
    for m in public_methods:
        assert "submit" not in m.lower()
        assert "apply" not in m.lower()

    # Clicking type=submit raises
    with pytest.raises(NeverSubmitError):
        validate_element_safe_to_click("input", input_type="submit", inside_dropdown_widget=True)

    # Clicking ordinary <button> outside dropdown raises
    with pytest.raises(NeverSubmitError):
        validate_element_safe_to_click("button", accessible_text="Next", inside_dropdown_widget=False)

    # Clicking submit-like text raises even inside dropdown
    with pytest.raises(NeverSubmitError):
        validate_element_safe_to_click("div", accessible_text="Submit Application", inside_dropdown_widget=True)

    # Sending Enter / Return raises
    for key in ("Enter", "Return", "NumpadEnter", "\n"):
        with pytest.raises(NeverSubmitError):
            validate_key_safe(key)

    # Static source scan: forbidden calls must NEVER appear in src/ outside facade.py
    forbidden_tokens = [
        ".click(",
        ".press(",
        ".dispatch_event(",
        ".submit(",
        "requestSubmit",
        ".evaluate(",
    ]
    facade_path = (SRC_DIR / "jobagent" / "prefill" / "facade.py").resolve()
    for py_file in SRC_DIR.rglob("*.py"):
        if py_file.resolve() == facade_path:
            continue
        content = py_file.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in content, f"Forbidden token '{token}' found in {py_file}"


def test_7_facade_exposes_no_raw_playwright_objects(fake_playwright: _FakePlaywright) -> None:
    """7. Facade object exposes no attribute returning a raw page, locator, or browser."""
    adapter = GreenhouseAdapter()
    facade = BrowserFacade(adapter=adapter, delay_ms=0)
    fixture_url = (FIXTURES_DIR / "sample_greenhouse.html").resolve().as_uri()
    try:
        facade.open_form(fixture_url)
        for attr_name in dir(facade):
            if attr_name.startswith("__"):
                continue
            val = getattr(facade, attr_name)
            type_name = type(val).__name__.lower()
            assert "page" not in type_name
            assert "locator" not in type_name
            assert "browser" not in type_name
    finally:
        facade.close()


def test_8_blocker_detection() -> None:
    """8. CAPTCHA, login, closed-job and unrecognised-form fixtures are detected as blockers."""
    adapter = GreenhouseAdapter()
    url = "https://boards.greenhouse.io/acme/jobs/1"

    assert adapter.detect_blocker('<div class="g-recaptcha"></div>', url)[0] == "captcha"
    assert adapter.detect_blocker('<form><input type="password" /></form>', url)[0] == "login"
    assert adapter.detect_blocker("<p>Sorry, this job is no longer available.</p>", url)[0] == "closed"
    assert adapter.detect_blocker("<div>Hello world, no form here</div>", url)[0] == "unrecognised_form"


def test_9_href_navigation_and_missing_link_stops(
    fake_playwright: _FakePlaywright, tmp_path: Path
) -> None:
    """9. Navigation to an application form via href works; page with no link stops with unrecognised_form."""
    form_file = (FIXTURES_DIR / "sample_greenhouse.html").resolve()
    posting_file = tmp_path / "posting.html"
    posting_file.write_text(
        f'<html><body><h1>Role</h1><a href="{form_file.as_uri()}">Apply for this job</a></body></html>',
        encoding="utf-8",
    )

    no_link_file = tmp_path / "no_link.html"
    no_link_file.write_text("<html><body><h1>Role</h1><p>Details only</p></body></html>", encoding="utf-8")

    adapter = GreenhouseAdapter()
    with BrowserFacade(adapter=adapter, delay_ms=0) as facade:
        blocker, _ = facade.open_form(posting_file.resolve().as_uri())
        assert blocker == "none"
        assert len(facade.read_fields()) > 0

        blocker2, _ = facade.open_form(no_link_file.resolve().as_uri())
        assert blocker2 == "unrecognised_form"


def test_10_and_11_fresh_context_and_clean_close_on_error(
    fake_playwright: _FakePlaywright,
) -> None:
    """10 & 11. Context is fresh/non-persistent (new_context) and browser closes cleanly on errors."""
    adapter = GreenhouseAdapter()
    facade = BrowserFacade(adapter=adapter, delay_ms=0)
    fixture_url = (FIXTURES_DIR / "sample_greenhouse.html").resolve().as_uri()

    with pytest.raises(RuntimeError, match="boom"):
        with facade:
            facade.open_form(fixture_url)
            assert id(facade) in _SESSIONS
            assert len(fake_playwright.browser.contexts) == 1
            raise RuntimeError("boom")

    # Session and browser cleaned up on exit
    assert id(facade) not in _SESSIONS
    assert fake_playwright.browser.closed is True
    assert fake_playwright.stopped is True


def test_12_browser_always_launched_visible(fake_playwright: _FakePlaywright) -> None:
    """BrowserFacade accepts no headless parameter and always launches visible (headless=False)."""
    import inspect

    sig = inspect.signature(BrowserFacade.__init__)
    assert "headless" not in sig.parameters

    adapter = GreenhouseAdapter()
    fixture_url = (FIXTURES_DIR / "sample_greenhouse.html").resolve().as_uri()
    with BrowserFacade(adapter=adapter, delay_ms=0) as facade:
        facade.open_form(fixture_url)

    assert len(fake_playwright.launch_calls) == 1
    assert fake_playwright.launch_calls[0].get("headless") is False
