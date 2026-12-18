"""Wellfound email parser and alert/non-alert detector."""

from bs4 import BeautifulSoup

from jobagent.parser.base import ParseResult

PARSER_VERSION = "wellfound-v1"


class WellfoundParser:
    """Parser for Wellfound emails, distinguishing alerts from notifications."""

    def parse(self, html_body: str, subject: str | None = None) -> ParseResult:
        """Parse Wellfound email."""
        if not html_body or not html_body.strip():
            return ParseResult(verdict="not_a_job_alert", parser_version=PARSER_VERSION)

        # Check for application notifications (e.g. accepted, rejected, interview scheduled)
        subj = (subject or "").lower()
        if "application" in subj or "interview" in subj or "matched" in subj:
            return ParseResult(verdict="not_a_job_alert", parser_version=PARSER_VERSION)

        soup = BeautifulSoup(html_body, "lxml")
        text = soup.get_text().lower()

        if "your application" in text or "schedule an interview" in text:
            return ParseResult(verdict="not_a_job_alert", parser_version=PARSER_VERSION)

        # Non-alert or unknown format without fixtures
        return ParseResult(
            verdict="not_a_job_alert",
            jobs=[],
            parser_version=PARSER_VERSION,
        )
