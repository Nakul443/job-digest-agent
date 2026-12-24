"""Unit tests for Phase 6D: Lever adapter.

Covers all 4 test groups:
1. Read, fill, read-back, resume and blocker tests using Lever fixtures
2. Never-submit tests run against the Lever adapter too
3. A posting page leading to a separate application form is handled by href navigation without any click
4. A Greenhouse URL given to the Lever adapter (and the reverse) is refused with a clear message
"""

from pathlib import Path

import pytest

from jobagent.prefill.adapters.greenhouse import GreenhouseAdapter
from jobagent.prefill.adapters.lever import LeverAdapter
from jobagent.prefill.facade import BrowserFacade, NeverSubmitError
from jobagent.prefill.sensitive import is_sensitive_field
from test_prefill_6c import _FakePlaywright, fake_playwright  # noqa: F401

LEVER_FIXTURES_DIR = Path(__file__).parent / "fixtures" / "forms" / "lever"


def test_1_lever_fixture_read_fill_read_back_resume_and_blockers(
    fake_playwright: _FakePlaywright,  # noqa: F811
) -> None:
    """1. Read, fill, read-back, resume detection, EEO section, and blockers on Lever fixtures."""
    adapter = LeverAdapter()
    fixture_path = (LEVER_FIXTURES_DIR / "sample_lever.html").resolve()
    html = fixture_path.read_text(encoding="utf-8")

    fields = adapter.parse_fields(html)
    by_id = {f.field_id: f for f in fields}

    assert by_id["resume-upload-input"].field_type == "file"
    assert by_id["resume-upload-input"].is_resume_input is True
    assert by_id["full-name"].required is True
    assert by_id["loc-select"].option_labels == ["Remote", "Hybrid"]
    assert by_id["veteran"].section_heading == "Equal Opportunity / Voluntary Self-Identification"
    assert is_sensitive_field(by_id["veteran"].label, by_id["veteran"].section_heading) is True

    # Fill and read-back via BrowserFacade
    with BrowserFacade(adapter=adapter, delay_ms=0, headless=False) as facade:
        blocker, _ = facade.open_form(fixture_path.as_uri())
        assert blocker == "none"

        live_fields = {f.field_id: f for f in facade.read_fields()}
        res_name = facade.fill_field(live_fields["full-name"], "Jane Doe")
        assert res_name.success is True
        assert res_name.read_back_value == "Jane Doe"

        res_loc = facade.fill_field(live_fields["loc-select"], "Remote")
        assert res_loc.success is True
        assert res_loc.read_back_value == "Remote"

    # Blockers
    url = "https://jobs.lever.co/leverco/123/apply"
    assert adapter.detect_blocker('<div class="h-captcha"></div>', url)[0] == "captcha"
    assert adapter.detect_blocker("<p>This job is no longer available</p>", url)[0] == "closed"
    assert adapter.detect_blocker('<form><input type="password"/></form>', url)[0] == "login"
    assert adapter.detect_blocker("<div>No form here</div>", url)[0] == "unrecognised_form"


def test_2_lever_never_submit_guard(
    fake_playwright: _FakePlaywright,  # noqa: F811
) -> None:
    """2. Never-submit tests run against the Lever adapter too."""
    adapter = LeverAdapter()
    fixture_url = (LEVER_FIXTURES_DIR / "sample_lever.html").resolve().as_uri()

    with BrowserFacade(adapter=adapter, delay_ms=0, headless=False) as facade:
        facade.open_form(fixture_url)
        # Attempting to fill the submit button raises NeverSubmitError
        from jobagent.prefill.fields import FormField

        fake_submit = FormField(
            field_id="btn-submit",
            label="Submit application",
            field_type="text",
            selector='[id="btn-submit"]',
        )
        with pytest.raises(NeverSubmitError):
            facade.fill_field(fake_submit, "x")


def test_3_lever_posting_page_href_navigation_without_click(
    fake_playwright: _FakePlaywright,  # noqa: F811
    tmp_path: Path,
) -> None:
    """3. Posting page leading to a separate application form is handled by href navigation without click."""
    apply_file = (LEVER_FIXTURES_DIR / "sample_lever.html").resolve()
    posting_file = tmp_path / "lever_posting.html"
    posting_file.write_text(
        f'<html><body><h1>Staff Engineer</h1><a href="{apply_file.as_uri()}">Apply for this job</a></body></html>',
        encoding="utf-8",
    )

    adapter = LeverAdapter()
    with BrowserFacade(adapter=adapter, delay_ms=0, headless=False) as facade:
        blocker, _ = facade.open_form(posting_file.resolve().as_uri())
        assert blocker == "none"
        fields = facade.read_fields()
        assert any(f.field_id == "full-name" for f in fields)


def test_4_cross_platform_url_refused() -> None:
    """4. A Greenhouse URL given to the Lever adapter (and the reverse) is refused with a clear message."""
    gh_adapter = GreenhouseAdapter()
    lever_adapter = LeverAdapter()

    gh_url = "https://boards.greenhouse.io/acme/jobs/123"
    lever_url = "https://jobs.lever.co/leverco/abc-123/apply"

    with BrowserFacade(adapter=lever_adapter, delay_ms=0, headless=False) as lever_facade:
        with pytest.raises(ValueError, match="does not match platform 'lever'"):
            lever_facade.open_form(gh_url)

    with BrowserFacade(adapter=gh_adapter, delay_ms=0, headless=False) as gh_facade:
        with pytest.raises(ValueError, match="does not match platform 'greenhouse'"):
            gh_facade.open_form(lever_url)
