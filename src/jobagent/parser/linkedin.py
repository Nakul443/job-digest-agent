"""LinkedIn alert email parser."""

import re
from typing import Any
from urllib.parse import urlparse, urlunparse

from bs4 import BeautifulSoup

from jobagent.parser.base import ParsedJobItem, ParseResult

PARSER_VERSION = "linkedin-v1"


def clean_linkedin_link(raw_url: str | None) -> str | None:
    """Remove tracking parameters from LinkedIn job links."""
    if not raw_url:
        return None
    try:
        parsed = urlparse(raw_url)
        # Retain scheme, hostname, and path, remove tracking query params
        cleaned = urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
        return cleaned
    except Exception:
        return raw_url


class LinkedInParser:
    """Parser for LinkedIn job alert digest emails."""

    def parse(self, html_body: str, subject: str | None = None) -> ParseResult:
        """Parse LinkedIn job alert email HTML."""
        if not html_body or not html_body.strip():
            return ParseResult(verdict="not_a_job_alert", parser_version=PARSER_VERSION)

        soup = BeautifulSoup(html_body, "lxml")

        # Determine if this is a job alert
        # Signals: subject contains "jobs you may be interested in" / "job alert", or links contain /jobs/view/
        is_alert = False
        if subject and ("job" in subject.lower() or "hiring" in subject.lower()):
            is_alert = True
        if soup.find("a", href=re.compile(r"/jobs/view/\d+")):
            is_alert = True

        if not is_alert:
            return ParseResult(
                verdict="not_a_job_alert",
                parser_version=PARSER_VERSION,
            )

        # Stated count in subject: e.g. "... and 36 other jobs you may be interested in"
        stated_count: int | None = None
        if subject:
            count_match = re.search(
                r"and\s+(\d+)\s+other\s+jobs", subject, re.IGNORECASE
            )
            if count_match:
                # 1 headline job + X other jobs
                stated_count = 1 + int(count_match.group(1))

        jobs: list[ParsedJobItem] = []
        seen_job_ids: set[str] = set()

        for a in soup.find_all("a", href=True):
            href: str = a["href"]
            match = re.search(r"/jobs/view/(\d+)", href)
            if not match:
                continue

            source_job_id = match.group(1)
            if source_job_id in seen_job_ids:
                continue

            td = a.find_parent("td")
            if not td:
                continue

            strings = [s.strip() for s in td.stripped_strings if s.strip()]
            # A valid job card block contains the title and a line with "Company · Location"
            if len(strings) >= 2 and any("·" in s for s in strings):
                title = strings[0]
                company_loc = [s for s in strings if "·" in s][0]
                parts = company_loc.split("·")
                company = parts[0].strip() if len(parts) > 0 else None
                location = parts[1].strip() if len(parts) > 1 else None

                extras_list = [s for s in strings if s not in (title, company_loc)]
                extras: dict[str, Any] = {"badges": extras_list} if extras_list else {}

                clean_link = clean_linkedin_link(href)
                is_incomplete = not bool(title and company)

                jobs.append(
                    ParsedJobItem(
                        source="linkedin",
                        source_job_id=source_job_id,
                        title_raw=title,
                        company_raw=company,
                        location_raw=location,
                        link_original=href,
                        link_clean=clean_link,
                        extras=extras,
                        is_incomplete=is_incomplete,
                        parser_version=PARSER_VERSION,
                    )
                )
                seen_job_ids.add(source_job_id)

        return ParseResult(
            verdict="job_alert",
            jobs=jobs,
            stated_count=None,  # Note: LinkedIn alert email displays a subset (e.g. 6 cards) of the total 37 available on web
            parser_version=PARSER_VERSION,
        )
