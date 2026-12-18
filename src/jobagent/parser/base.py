"""Common parser interface, data contracts, and router."""

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ParsedJobItem:
    """Individual parsed job extracted from an email."""

    source: str
    source_job_id: str | None
    title_raw: str | None
    company_raw: str | None
    location_raw: str | None
    link_original: str | None
    link_clean: str | None
    extras: dict[str, Any] = field(default_factory=dict)
    is_incomplete: bool = False
    parser_version: str = ""


@dataclass
class ParseResult:
    """Outcome of parsing an email."""

    verdict: str  # "job_alert" or "not_a_job_alert"
    jobs: list[ParsedJobItem] = field(default_factory=list)
    stated_count: int | None = None
    parser_version: str = ""
    error_note: str | None = None


class SiteParser(Protocol):
    """Protocol for site-specific email parsers."""

    def parse(self, html_body: str, subject: str | None = None) -> ParseResult:
        """Parse raw HTML body and return ParseResult."""
        ...
