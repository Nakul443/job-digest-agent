"""Configuration and constants for the Job Detail Fetcher (Phase 5B)."""

# Alert sites and domain matching
ALERT_SITES: list[str] = [
    "linkedin.com",
    "naukri.com",
    "indeed.com",
    "wellfound.com",
    "instahyre.com",
]

# Site retry classes
NO_RETRY_SITES: set[str] = {
    "linkedin.com",
    "naukri.com",
    "indeed.com",
}

OTHER_ALERT_SITES: set[str] = {
    "wellfound.com",
    "instahyre.com",
}

# Preferred source priority for choosing which link to try first
SOURCE_PRIORITY: dict[str, int] = {
    "wellfound": 0,
    "instahyre": 1,
    "indeed": 2,
    "naukri": 3,
    "linkedin": 4,
}

# Platform detection mapping from hostname suffix
PLATFORM_MAPPING: dict[str, str] = {
    "greenhouse.io": "greenhouse",
    "lever.co": "lever",
    "ashbyhq.com": "ashby",
    "myworkdayjobs.com": "workday",
    "smartrecruiters.com": "smartrecruiters",
    "linkedin.com": "linkedin_only",
    "naukri.com": "naukri_only",
    "indeed.com": "indeed_only",
    "wellfound.com": "wellfound_only",
    "instahyre.com": "instahyre_only",
}

# Closed-job phrase list (matched case-insensitively on successfully fetched pages)
CLOSED_JOB_PHRASES: list[str] = [
    "no longer accepting applications",
    "job is no longer available",
    "position has been filled",
    "this job has expired",
    "this position is closed",
]

# Fetch timing and limits
FETCH_DELAY_SECONDS: float = 3.0
RETRY_DELAY_SECONDS: float = 5.0
MAX_REDIRECTS: int = 5
MAX_RETRIES: int = 2
REQUEST_TIMEOUT_SECONDS: float = 15.0
MAX_RESPONSE_BYTES: int = 2 * 1024 * 1024  # 2 MB cap
MIN_DESCRIPTION_LENGTH: int = 300
MAX_DESCRIPTION_LENGTH: int = 10000
PLAYWRIGHT_TIMEOUT_SECONDS: float = 15.0

# Standard browser user agent
USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)
