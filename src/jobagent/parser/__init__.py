"""Email parser package exports."""

from jobagent.parser.base import ParsedJobItem, ParseResult, SiteParser
from jobagent.parser.linkedin import LinkedInParser
from jobagent.parser.router import get_parser_for_source
from jobagent.parser.wellfound import WellfoundParser

__all__ = [
    "ParsedJobItem",
    "ParseResult",
    "SiteParser",
    "LinkedInParser",
    "WellfoundParser",
    "get_parser_for_source",
]
