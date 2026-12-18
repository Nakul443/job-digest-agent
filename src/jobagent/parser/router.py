"""Router to dispatch raw emails to their respective site parser."""

from jobagent.parser.base import ParseResult, SiteParser
from jobagent.parser.linkedin import LinkedInParser
from jobagent.parser.wellfound import WellfoundParser

_PARSERS: dict[str, SiteParser] = {
    "linkedin": LinkedInParser(),
    "wellfound": WellfoundParser(),
}


def get_parser_for_source(source: str | None) -> SiteParser | None:
    """Return the parser registered for a source, or None if unknown."""
    if not source:
        return None
    return _PARSERS.get(source.lower().strip())
