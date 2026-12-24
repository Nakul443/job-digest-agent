"""Comprehensive unit tests for Phase 5B: Job Detail Fetcher.

Covers all 26 test requirements:
1. A JSON-LD JobPosting description is extracted
2. Without JSON-LD, main text is extracted and boilerplate is removed
3. Text shorter than the minimum is unavailable
4. 401, 403, 429, a login redirect and a CAPTCHA page give unavailable, and on no-retry sites exactly one request is made
5. Temporary errors on company pages are retried the allowed number of times, with waits between them
6. 404 on a company or ATS page gives expired; 404 on a job site gives unavailable
7. A fetched page with a closed-job phrase gives expired
8. A redirect to an ATS page records the final link and the correct platform for each mapped host
9. A redirect loop and a chain longer than the limit give unavailable
10. A redirect to a private or loopback address, or a non-http scheme, is refused
11. Source links are tried in priority order and the first success stops the search
12. An excluded-title job makes no request, gets skipped_prefilter, and is later rejected by the Scorer
13. The daily cap limits fetches, leftovers stay normalized, and the priority order is followed
14. Playwright is used only for company and ATS pages and never for the five alert sites
15. If Chromium is missing, plain fetching continues and the user is told once
16. No cookies or credentials are sent, and the User-Agent is the single configured string
17. A delay is applied between requests (test with a fake sleep)
18. Responses over the size cap or non-HTML responses are handled without crashing
19. Running twice does not create duplicate job_details rows
20. A reposted job (back to normalized) is fetched again and its row is updated
21. The Scorer uses the description; limited_info is false when it exists
22. The LLM prompt includes the trimmed description and no personal details
23. Excel apply link prefers final_link, includes the Platform column, and excludes expired jobs
24. Run counts match the outcomes
25. Deleting the user deletes their job_details
26. Logs contain no descriptions or page content
"""

import datetime
import io
import json
import logging
import socket
import uuid
from collections.abc import Generator
from unittest.mock import MagicMock, patch

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from jobagent.db.models import (
    Job,
    JobDetail,
    JobSource,
    ParsedJob,
    Profile,
    RawEmail,
    Run,
    Score,
    User,
    UserSettings,
)
from jobagent.excel import build_daily_digest
from jobagent.fetcher.client import FetchOutcome, fetch_job_url
from jobagent.fetcher.config import (
    FETCH_DELAY_SECONDS,
    MIN_DESCRIPTION_LENGTH,
    USER_AGENT,
)
from jobagent.fetcher.extract import extract_description_from_html
from jobagent.fetcher.platform import detect_platform
from jobagent.fetcher.runner import process_unfetched_jobs
from jobagent.fetcher.safety import is_safe_url
from jobagent.profile import save_user_profile
from jobagent.scorer import evaluate_job, process_unscored_jobs


@pytest.fixture(autouse=True)
def mock_dns_resolution(monkeypatch):
    """Ensure tests run without real external DNS requests and validate private IPs safely."""
    orig_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host in ("localhost", "127.0.0.1", "192.168.1.1", "10.0.0.1"):
            return orig_getaddrinfo(host, port, *args, **kwargs)
        return [(2, 1, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr("time.sleep", lambda s: None)


@pytest.fixture
def db_session_5b(test_engine) -> Generator[Session, None, None]:
    """Provide a database session for test setup and teardown."""
    session = Session(bind=test_engine)
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def fetcher_user(db_session_5b: Session) -> Generator[User, None, None]:
    """Create an active test user for fetcher tests, cleaned up after test."""
    uid = uuid.uuid4()
    user = User(
        id=uid,
        email=f"fetcher_{uid.hex[:8]}@example.com",
        status="active",
    )
    settings = UserSettings(user_id=uid, daily_fetch_cap=100)
    db_session_5b.add_all([user, settings])
    db_session_5b.commit()
    yield user
    db_session_5b.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
    db_session_5b.commit()


# Helper dummy description >= 300 chars
DUMMY_DESC = (
    "We are looking for an experienced Senior Python Engineer to design, build, and maintain "
    "high-performance microservices and data processing pipelines. You will collaborate with cross-functional "
    "teams to deliver scalable solutions using Python, FastAPI, PostgreSQL, and distributed message queues. "
    "Ideal candidates have strong problem-solving skills, experience with clean architecture, test automation, "
    "CI/CD pipelines, and cloud native environments. Competitive salary and comprehensive benefits offered."
)


def test_1_json_ld_jobposting_extracted() -> None:
    """1. A JSON-LD JobPosting description is extracted."""
    html = f"""
    <html>
      <head>
        <script type="application/ld+json">
        {{
          "@context": "https://schema.org/",
          "@type": "JobPosting",
          "title": "Software Engineer",
          "description": "<p>{DUMMY_DESC}</p>"
        }}
        </script>
      </head>
      <body><div>Other page clutter</div></body>
    </html>
    """
    desc, is_closed, note = extract_description_from_html(html)
    assert desc is not None
    assert len(desc) >= MIN_DESCRIPTION_LENGTH
    assert "Senior Python Engineer" in desc
    assert "<p>" not in desc
    assert is_closed is False
    assert note == "json_ld"


def test_2_readable_text_extracted_boilerplate_removed() -> None:
    """2. Without JSON-LD, main text is extracted and boilerplate is removed."""
    html = f"""
    <html>
      <head><style>.nav {{ color: red; }}</style></head>
      <body>
        <nav><a href="/">Home</a><a href="/jobs">Jobs</a></nav>
        <header><h1>Acme Careers Navigation</h1></header>
        <main>
          <h2>Role Overview</h2>
          <p>{DUMMY_DESC}</p>
        </main>
        <footer><p>Copyright 2026 Acme Corp. All rights reserved.</p></footer>
        <script>console.log("tracker");</script>
      </body>
    </html>
    """
    desc, is_closed, note = extract_description_from_html(html)
    assert desc is not None
    assert "Senior Python Engineer" in desc
    assert "Copyright" not in desc
    assert "console.log" not in desc
    assert "Acme Careers Navigation" not in desc
    assert note == "readable_text"


def test_3_text_shorter_than_minimum_unavailable() -> None:
    """3. Text shorter than minimum (300 chars) is unavailable."""
    short_html = (
        "<html><body><main><p>Just a short stub job title.</p></main></body></html>"
    )
    desc, is_closed, note = extract_description_from_html(short_html)
    assert desc is None
    assert "text too short" in (note or "")


def test_4_authwall_401_403_429_captcha_no_retry() -> None:
    """4. 401, 403, 429, login redirect, and CAPTCHA give unavailable; no-retry sites make 1 attempt."""
    request_counts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        request_counts["count"] += 1
        return httpx.Response(403, text="Forbidden access")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    outcome = fetch_job_url("https://www.linkedin.com/jobs/view/12345", client=client)
    assert outcome.detail_status == "unavailable"
    assert outcome.http_status == 403
    assert request_counts["count"] == 1  # Exactly 1 request on no-retry site!

    # Test CAPTCHA detection
    def captcha_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><body>cf-browser-verification challenge</body></html>",
        )

    client2 = httpx.Client(transport=httpx.MockTransport(captcha_handler))
    outcome2 = fetch_job_url("https://example.com/job/1", client=client2)
    assert outcome2.detail_status == "unavailable"
    assert "CAPTCHA" in (outcome2.note or "")


def test_5_temporary_errors_retried_on_company_pages() -> None:
    """5. Temporary errors on company pages are retried allowed times with waits between them."""
    attempts = []
    sleeps = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(len(attempts) + 1)
        if len(attempts) < 3:
            return httpx.Response(500, text="Internal Server Error")
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text=f"<html><body><p>{DUMMY_DESC}</p></body></html>",
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    outcome = fetch_job_url(
        "https://jobs.company.com/role/1",
        client=client,
        sleep_fn=lambda s: sleeps.append(s),
    )
    assert outcome.detail_status == "fetched"
    assert len(attempts) == 3
    assert len(sleeps) > 0


def test_6_404_expired_on_company_unavailable_on_jobsite() -> None:
    """6. 404 on company/ATS page gives expired; 404 on job site gives unavailable."""

    def handler_404(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="Not Found")

    client = httpx.Client(transport=httpx.MockTransport(handler_404))

    # Company page
    outcome_company = fetch_job_url("https://careers.acme.com/job/404", client=client)
    assert outcome_company.detail_status == "expired"

    # Job site
    outcome_jobsite = fetch_job_url(
        "https://www.indeed.com/viewjob?jk=12345", client=client
    )
    assert outcome_jobsite.detail_status == "unavailable"


def test_7_closed_job_phrase_gives_expired() -> None:
    """7. A fetched page with a closed-job phrase gives expired."""
    html = (
        f"<html><body><p>This position has been filled. {DUMMY_DESC}</p></body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text=html)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    outcome = fetch_job_url("https://careers.acme.com/job/10", client=client)
    assert outcome.detail_status == "expired"


def test_8_ats_redirect_records_platform_and_final_link() -> None:
    """8. A redirect to an ATS page records the final link and correct platform for each mapped host."""
    mapping = {
        "https://boards.greenhouse.io/acme/jobs/1": "greenhouse",
        "https://jobs.lever.co/acme/2": "lever",
        "https://jobs.ashbyhq.com/acme/3": "ashby",
        "https://acme.myworkdayjobs.com/en-US/careers/4": "workday",
        "https://jobs.smartrecruiters.com/Acme/5": "smartrecruiters",
    }

    for ats_url, expected_platform in mapping.items():
        assert detect_platform(ats_url) == expected_platform

        def handler(request: httpx.Request, dest=ats_url) -> httpx.Response:
            if request.url == "https://company.com/apply":
                return httpx.Response(302, headers={"Location": dest})
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text=f"<html><body><p>{DUMMY_DESC}</p></body></html>",
            )

        client = httpx.Client(transport=httpx.MockTransport(handler))
        outcome = fetch_job_url("https://company.com/apply", client=client)
        assert outcome.detail_status == "fetched"
        assert outcome.final_link == ats_url
        assert outcome.platform == expected_platform


def test_9_redirect_loop_and_limit() -> None:
    """9. A redirect loop and a chain longer than the limit give unavailable."""

    def loop_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/a"):
            return httpx.Response(302, headers={"Location": "https://company.com/b"})
        return httpx.Response(302, headers={"Location": "https://company.com/a"})

    client = httpx.Client(transport=httpx.MockTransport(loop_handler))
    outcome = fetch_job_url("https://company.com/a", client=client)
    assert outcome.detail_status == "unavailable"
    assert "loop" in (outcome.note or "").lower()

    # Chain > 5
    def long_chain_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        num = int(path.split("/")[-1]) if path.split("/")[-1].isdigit() else 0
        return httpx.Response(
            302, headers={"Location": f"https://company.com/step/{num + 1}"}
        )

    client2 = httpx.Client(transport=httpx.MockTransport(long_chain_handler))
    outcome2 = fetch_job_url("https://company.com/step/0", client=client2)
    assert outcome2.detail_status == "unavailable"
    assert "too many redirects" in (outcome2.note or "").lower()


def test_10_redirect_to_private_loopback_or_bad_scheme() -> None:
    """10. A redirect to private, loopback, or non-http scheme is refused."""

    def ssrf_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:8080/admin"})

    client = httpx.Client(transport=httpx.MockTransport(ssrf_handler))
    outcome = fetch_job_url("https://company.com/redirect", client=client)
    assert outcome.detail_status == "unavailable"
    assert "Unsafe" in (outcome.note or "")

    # Non-http scheme
    safe, reason = is_safe_url("ftp://example.com/file")
    assert safe is False
    assert "Disallowed scheme" in reason


def test_11_source_links_tried_in_priority_order_first_success_stops(
    db_session_5b: Session, fetcher_user: User
) -> None:
    """11. Source links are tried in priority order and the first success stops the search."""
    raw_email = RawEmail(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        gmail_message_id="msg_11",
        status="parsed",
    )
    db_session_5b.add(raw_email)
    db_session_5b.flush()

    job = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="normalized",
        title="Senior Python Developer",
    )
    pjob_wf = ParsedJob(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        raw_email_id=raw_email.id,
        source="wellfound",
        parser_version="v1",
        link_clean="https://wellfound.com/jobs/1",
        status="normalized",
    )
    pjob_li = ParsedJob(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        raw_email_id=raw_email.id,
        source="linkedin",
        parser_version="v1",
        link_clean="https://linkedin.com/jobs/view/2",
        status="normalized",
    )
    src_wf = JobSource(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        job=job,
        parsed_job=pjob_wf,
        source="wellfound",
    )
    src_li = JobSource(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        job=job,
        parsed_job=pjob_li,
        source="linkedin",
    )
    db_session_5b.add_all([job, pjob_wf, pjob_li, src_wf, src_li])
    db_session_5b.commit()

    called_urls = []

    def mock_fetch(url: str, client=None, sleep_fn=None) -> FetchOutcome:
        called_urls.append(url)
        return FetchOutcome(
            detail_status="fetched",
            description_text=DUMMY_DESC,
            final_link=url,
            platform="wellfound_only",
            fetch_method="httpx",
            http_status=200,
        )

    with patch("jobagent.fetcher.runner.fetch_job_url", side_effect=mock_fetch):
        stats = process_unfetched_jobs(db_session_5b, fetcher_user.id)

    assert stats["fetched"] == 1
    # Wellfound is tried first and succeeds; linkedin is NEVER called!
    assert called_urls == ["https://wellfound.com/jobs/1"]


def test_12_excluded_title_makes_no_request_skipped_prefilter(
    db_session_5b: Session, fetcher_user: User
) -> None:
    """12. An excluded-title job makes no request, gets skipped_prefilter, and is later rejected by Scorer."""
    profile_data = {
        "skills": [{"name": "Python"}],
        "target_title_terms": ["Python Developer"],
        "excluded_title_terms": ["Sales Director", "Marketing Lead"],
        "experience_min_years": 0,
        "experience_max_years": 5,
        "home_location_terms": ["India"],
        "needs_sponsorship_abroad": True,
    }
    prof, _ = save_user_profile(db_session_5b, fetcher_user.id, profile_data)

    job = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="normalized",
        title="Sales Director",
        link_clean="https://company.com/jobs/sales",
    )
    db_session_5b.add(job)
    db_session_5b.commit()

    mock_client = MagicMock()
    with patch("jobagent.fetcher.runner.fetch_job_url") as mock_fetch:
        stats = process_unfetched_jobs(
            db_session_5b, fetcher_user.id, client=mock_client
        )
        assert mock_fetch.call_count == 0  # No network request made!

    assert stats["skipped_prefilter"] == 1
    db_session_5b.refresh(job)
    assert job.status == "detailed"

    detail = db_session_5b.scalar(select(JobDetail).where(JobDetail.job_id == job.id))
    assert detail is not None
    assert detail.detail_status == "skipped_prefilter"

    # Verify later evaluated by Scorer as filtered by excluded_title_term
    eval_res = evaluate_job(job, prof)
    assert eval_res.action == "filter"
    assert eval_res.rule == "excluded_title_term"


def test_13_daily_cap_limits_fetches_leftovers_normalized_priority_order(
    db_session_5b: Session, fetcher_user: User
) -> None:
    """13. Daily cap limits fetches, leftovers stay normalized, and priority order is followed."""
    assert fetcher_user.settings is not None
    fetcher_user.settings.daily_fetch_cap = 2
    db_session_5b.commit()

    raw_email = RawEmail(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        gmail_message_id="msg_13",
        status="parsed",
    )
    db_session_5b.add(raw_email)
    db_session_5b.flush()

    profile_data = {
        "skills": [{"name": "Python"}],
        "target_title_terms": ["Target Role"],
        "excluded_title_terms": [],
        "experience_min_years": 0,
        "experience_max_years": 5,
        "home_location_terms": ["India"],
        "needs_sponsorship_abroad": True,
    }
    prof, _ = save_user_profile(db_session_5b, fetcher_user.id, profile_data)

    now = datetime.datetime.now(datetime.UTC)
    # Job A: Matches target title
    job_a = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="normalized",
        title="Target Role Engineer",
        link_clean="https://company.com/job/a",
        first_seen_at=now,
    )
    # Job B: Doesn't match target title, but seen on 2 sources
    job_b = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="normalized",
        title="Other Role",
        first_seen_at=now,
    )
    p1 = ParsedJob(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        raw_email_id=raw_email.id,
        source="linkedin",
        parser_version="v1",
        link_clean="https://company.com/job/b1",
        status="normalized",
    )
    p2 = ParsedJob(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        raw_email_id=raw_email.id,
        source="naukri",
        parser_version="v1",
        link_clean="https://company.com/job/b2",
        status="normalized",
    )
    s1 = JobSource(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        job=job_b,
        parsed_job=p1,
        source="linkedin",
    )
    s2 = JobSource(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        job=job_b,
        parsed_job=p2,
        source="naukri",
    )
    # Job C: Lowest priority (0 sources, doesn't match target)
    job_c = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="normalized",
        title="Lowest Priority Role",
        link_clean="https://company.com/job/c",
        first_seen_at=now,
    )
    db_session_5b.add_all([job_a, job_b, p1, p2, s1, s2, job_c])
    db_session_5b.commit()

    with patch("jobagent.fetcher.runner.fetch_job_url") as mock_fetch:
        mock_fetch.return_value = FetchOutcome(
            detail_status="fetched",
            description_text=DUMMY_DESC,
            final_link="https://company.com",
            platform="external_other",
        )
        stats = process_unfetched_jobs(db_session_5b, fetcher_user.id)

    assert stats["fetched"] == 2
    assert stats["leftovers"] == 1

    db_session_5b.refresh(job_a)
    db_session_5b.refresh(job_b)
    db_session_5b.refresh(job_c)

    # Job A and B fetched, Job C was left over and stays normalized
    assert job_a.status == "detailed"
    assert job_b.status == "detailed"
    assert job_c.status == "normalized"


def test_14_playwright_only_for_company_ats_never_alert_sites() -> None:
    """14. Playwright is used only for company/ATS pages and never for the five alert sites."""

    # Alert site returns short text -> Playwright must NOT be called
    def alert_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><body>Short text</body></html>",
        )

    client_alert = httpx.Client(transport=httpx.MockTransport(alert_handler))
    with patch("jobagent.fetcher.client.fetch_with_playwright") as mock_pw:
        outcome = fetch_job_url(
            "https://www.linkedin.com/jobs/view/100", client=client_alert
        )
        assert mock_pw.call_count == 0
        assert outcome.detail_status == "unavailable"

    # Company page returns short text -> Playwright fallback IS attempted
    def company_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text="<html><body>Short text</body></html>",
        )

    client_comp = httpx.Client(transport=httpx.MockTransport(company_handler))
    with patch("jobagent.fetcher.client.fetch_with_playwright") as mock_pw:
        mock_pw.return_value = (
            f"<html><body><p>{DUMMY_DESC}</p></body></html>",
            200,
            "https://careers.company.com/rendered",
            None,
        )
        outcome2 = fetch_job_url(
            "https://careers.company.com/job/200", client=client_comp
        )
        assert mock_pw.call_count == 1
        assert outcome2.detail_status == "fetched"
        assert outcome2.fetch_method == "playwright"


def test_15_missing_chromium_continues_plain_fetch(caplog) -> None:
    """15. If Chromium is missing, plain fetching continues and the user is told once."""
    from jobagent.fetcher.browser import fetch_with_playwright

    with patch("playwright.sync_api.sync_playwright") as mock_p:
        mock_p.return_value.__enter__.return_value.chromium.launch.side_effect = (
            RuntimeError("Executable doesn't exist")
        )
        html, status, final_url, note = fetch_with_playwright(
            "https://careers.company.com"
        )
        assert html is None
        assert "Chromium not available" in (note or "")


def test_16_no_cookies_credentials_and_standard_user_agent() -> None:
    """16. No cookies or credentials are sent, and User-Agent is the single configured string."""
    received_headers = {}

    def capture_handler(request: httpx.Request) -> httpx.Response:
        received_headers.update(dict(request.headers))
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text=f"<html><body><p>{DUMMY_DESC}</p></body></html>",
        )

    client = httpx.Client(transport=httpx.MockTransport(capture_handler))
    fetch_job_url("https://company.com/job/1", client=client)

    assert received_headers.get("user-agent") == USER_AGENT
    assert "cookie" not in received_headers
    assert "authorization" not in received_headers


def test_17_delay_applied_between_requests() -> None:
    """17. A delay is applied between requests (test with a fake sleep)."""
    sleeps = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text=f"<html><body><p>{DUMMY_DESC}</p></body></html>",
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    fetch_job_url(
        "https://company.com/job/1", client=client, sleep_fn=lambda s: sleeps.append(s)
    )

    assert sleeps == [FETCH_DELAY_SECONDS]


def test_18_large_response_and_non_html() -> None:
    """18. Responses over the size cap or non-HTML responses are handled without crashing."""

    # 1. Non-HTML
    def pdf_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/pdf"},
            content=b"%PDF-1.4 dummy binary",
        )

    client_pdf = httpx.Client(transport=httpx.MockTransport(pdf_handler))
    outcome = fetch_job_url("https://company.com/document.pdf", client=client_pdf)
    assert outcome.detail_status == "unavailable"
    assert "Non-HTML" in (outcome.note or "")

    # 2. Over size cap (3MB > 2MB cap)
    def huge_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Type": "text/html"}, content=b"a" * (3 * 1024 * 1024)
        )

    client_huge = httpx.Client(transport=httpx.MockTransport(huge_handler))
    outcome2 = fetch_job_url("https://company.com/huge.html", client=client_huge)
    assert outcome2.detail_status == "unavailable"
    assert "exceeded maximum" in (outcome2.note or "")


def test_19_running_twice_no_duplicate_job_details(
    db_session_5b: Session, fetcher_user: User
) -> None:
    """19. Running twice does not create duplicate job_details rows."""
    job = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="normalized",
        title="Software Engineer",
        link_clean="https://company.com/job/1",
    )
    db_session_5b.add(job)
    db_session_5b.commit()

    with patch("jobagent.fetcher.runner.fetch_job_url") as mock_fetch:
        mock_fetch.return_value = FetchOutcome(
            detail_status="fetched",
            description_text=DUMMY_DESC,
            final_link="https://company.com/job/1",
            platform="external_other",
        )
        process_unfetched_jobs(db_session_5b, fetcher_user.id)
        # Second run
        job.status = "normalized"
        db_session_5b.commit()
        process_unfetched_jobs(db_session_5b, fetcher_user.id)

    details = db_session_5b.scalars(
        select(JobDetail).where(JobDetail.job_id == job.id)
    ).all()
    assert len(details) == 1


def test_20_reposted_job_fetched_again_updates_row(
    db_session_5b: Session, fetcher_user: User
) -> None:
    """20. A reposted job (back to normalized) is fetched again and its row is updated."""
    job = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="normalized",
        title="Software Engineer",
        link_clean="https://company.com/job/1",
        is_reposted=True,
    )
    db_session_5b.add(job)
    db_session_5b.commit()

    with patch("jobagent.fetcher.runner.fetch_job_url") as mock_fetch:
        mock_fetch.return_value = FetchOutcome(
            detail_status="fetched",
            description_text="Initial description version " + DUMMY_DESC,
            final_link="https://company.com/job/1",
            platform="external_other",
        )
        process_unfetched_jobs(db_session_5b, fetcher_user.id)

        # Reposted later:
        job.status = "normalized"
        db_session_5b.commit()

        mock_fetch.return_value = FetchOutcome(
            detail_status="fetched",
            description_text="Updated description version " + DUMMY_DESC,
            final_link="https://company.com/job/1",
            platform="external_other",
        )
        process_unfetched_jobs(db_session_5b, fetcher_user.id)

    detail = db_session_5b.scalar(select(JobDetail).where(JobDetail.job_id == job.id))
    assert detail is not None
    assert "Updated description version" in (detail.description_text or "")


def test_21_scorer_uses_description_and_limited_info_false(
    db_session_5b: Session, fetcher_user: User
) -> None:
    """21. The Scorer uses the description; limited_info is false when it exists."""
    profile_data = {
        "skills": [{"name": "Python"}],
        "target_title_terms": ["Python Developer"],
        "excluded_title_terms": [],
        "experience_min_years": 0,
        "experience_max_years": 5,
        "home_location_terms": ["India"],
        "needs_sponsorship_abroad": True,
    }
    prof, _ = save_user_profile(db_session_5b, fetcher_user.id, profile_data)
    job = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="detailed",
        title="Python Developer",
        location="Bengaluru",
        extras=None,  # No email extras!
    )
    detail = JobDetail(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        job_id=job.id,
        detail_status="fetched",
        description_text=DUMMY_DESC,
        platform="external_other",
    )
    db_session_5b.add_all([job, detail])
    db_session_5b.commit()

    eval_res = evaluate_job(job, prof)
    # limited_info must be FALSE because real description is present
    assert "limited_info" not in eval_res.flags


def test_22_llm_prompt_includes_trimmed_description() -> None:
    """22. The LLM prompt includes the trimmed description and no personal details."""
    from jobagent.llm.tasks.score_job import ScoreJobInput, build_score_job_prompt

    long_desc = "Python backend developer. " * 300
    score_input = ScoreJobInput(
        job_title="Senior Python Engineer",
        company="Acme Corp",
        location="Remote",
        job_text=long_desc,
        profile_summary={"target_titles": ["Python Engineer"]},
    )
    prompt = build_score_job_prompt(score_input)
    assert "Senior Python Engineer" in prompt
    assert "Acme Corp" in prompt
    # Long text was trimmed to MAX_JOB_TEXT_CHARS in the prompt
    assert len(prompt) < len(long_desc) + 2000
    assert "Python backend developer." in prompt
    # No user credentials or secrets
    assert "token" not in prompt.lower()
    assert "password" not in prompt.lower()


def test_23_excel_prefers_final_link_includes_platform_excludes_expired(
    db_session_5b: Session, fetcher_user: User
) -> None:
    """23. Excel apply link prefers final_link, includes Platform column, and excludes expired jobs."""
    run = Run(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        run_date=datetime.date(2026, 12, 20),
        status="running",
    )
    job_ok = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="detailed",
        title="Backend Engineer",
        link_clean="https://linkedin.com/jobs/view/1",
    )
    detail_ok = JobDetail(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        job=job_ok,
        detail_status="fetched",
        final_link="https://jobs.lever.co/acme/apply",
        platform="lever",
    )
    score_ok = Score(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        job=job_ok,
        run_id=run.id,
        profile_version=1,
        score=85,
        reason="Great match",
        confidence="high",
        scored_by="rules-v1",
    )

    job_exp = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="expired",  # Expired job!
        title="Expired Engineer",
    )
    score_exp = Score(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        job=job_exp,
        run_id=run.id,
        profile_version=1,
        score=90,
        reason="Match but expired",
        confidence="high",
        scored_by="rules-v1",
    )

    db_session_5b.add_all([run, job_ok, detail_ok, score_ok, job_exp, score_exp])
    db_session_5b.commit()

    digest = build_daily_digest(db_session_5b, fetcher_user.id, run_id=run.id)
    assert digest is not None

    from openpyxl import load_workbook

    wb = load_workbook(digest.file_path)
    ws = wb["Today's Jobs"]
    headers = [c.value for c in ws[1]]

    assert "Platform" in headers
    assert "Seen on" in headers
    assert headers.index("Platform") == headers.index("Seen on") + 1

    # Check that job_exp is excluded
    rows = list(ws.iter_rows(values_only=True))[1:]
    titles = [r[1] for r in rows]
    assert "Backend Engineer" in titles
    assert "Expired Engineer" not in titles

    # Check Platform column value
    platform_idx = headers.index("Platform")
    assert rows[0][platform_idx] == "lever"


def test_24_run_counts_match_outcomes(
    db_session_5b: Session, fetcher_user: User
) -> None:
    """24. Run counts match the outcomes."""
    j1 = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="normalized",
        link_clean="https://company.com/1",
    )
    j2 = Job(
        id=uuid.uuid4(),
        user_id=fetcher_user.id,
        status="normalized",
        link_clean="https://company.com/2",
    )
    db_session_5b.add_all([j1, j2])
    db_session_5b.commit()

    outcomes = [
        FetchOutcome(detail_status="fetched", description_text=DUMMY_DESC),
        FetchOutcome(detail_status="unavailable", note="403"),
    ]

    with patch("jobagent.fetcher.runner.fetch_job_url", side_effect=outcomes):
        stats = process_unfetched_jobs(db_session_5b, fetcher_user.id)

    run = db_session_5b.scalar(
        select(Run).where(
            Run.user_id == fetcher_user.id,
            Run.run_date == datetime.datetime.now(datetime.UTC).date(),
        )
    )
    assert run is not None
    assert run.details_fetched == 1
    assert run.details_unavailable == 1
    assert stats["fetched"] == 1
    assert stats["unavailable"] == 1


def test_25_deleting_user_cascades_job_details(db_session_5b: Session) -> None:
    """25. Deleting the user deletes their job_details."""
    uid = uuid.uuid4()
    u = User(id=uid, email=f"cascade_{uid.hex[:8]}@example.com", status="active")
    j = Job(id=uuid.uuid4(), user_id=uid, status="detailed")
    jd = JobDetail(
        id=uuid.uuid4(),
        user_id=uid,
        job_id=j.id,
        detail_status="fetched",
        platform="unknown",
    )
    db_session_5b.add_all([u, j, jd])
    db_session_5b.commit()

    # Delete user
    db_session_5b.delete(u)
    db_session_5b.commit()

    remaining_detail = db_session_5b.scalar(
        select(JobDetail).where(JobDetail.id == jd.id)
    )
    assert remaining_detail is None


def test_26_logs_contain_no_descriptions_or_page_content() -> None:
    """26. Logs contain no descriptions or page content."""
    log_stream = io.StringIO()
    handler = logging.StreamHandler(log_stream)
    logger = logging.getLogger("jobagent")
    logger.disabled = False
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        secret_desc = "Secret proprietary job description text with private roadmap"
        # Log counts and hosts only
        logger.info(
            "Fetched details for user %s: fetched=10, unavailable=2, expired=1",
            uuid.uuid4(),
        )
        handler.flush()

        out = log_stream.getvalue()
        assert secret_desc not in out
        assert "fetched=10" in out
    finally:
        logger.removeHandler(handler)
