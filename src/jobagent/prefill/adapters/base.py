"""Abstract adapter contract for supported ATS platforms (Phase 6C/6D)."""

from abc import ABC, abstractmethod

from jobagent.prefill.fields import BlockerKind, FormField


class PlatformAdapter(ABC):
    """Platform-specific read-only form understanding contract.

    Adapters never hold or call Playwright objects directly; all browser
    interactions are performed by BrowserFacade.
    """

    platform_name: str = ""

    @abstractmethod
    def matches_url(self, url: str) -> bool:
        """Return True if the URL belongs to this platform."""

    @abstractmethod
    def detect_blocker(self, html: str, url: str) -> tuple[BlockerKind, str]:
        """Inspect rendered HTML and URL for CAPTCHA, login, closed job, or unrecognised form."""

    @abstractmethod
    def find_application_form_href(self, html: str, base_url: str) -> str | None:
        """If the current page is a posting page linking to a separate form, return its href."""

    @abstractmethod
    def parse_fields(self, html: str) -> list[FormField]:
        """Parse rendered HTML into a list of FormField objects."""
