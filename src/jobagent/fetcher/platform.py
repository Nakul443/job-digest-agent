"""Platform detection based on final link hostname."""

import urllib.parse

from jobagent.fetcher.config import ALERT_SITES, PLATFORM_MAPPING


def detect_platform(url: str | None) -> str:
    """Detect platform name from the final URL hostname.

    Mapping:
    - greenhouse.io -> greenhouse
    - lever.co -> lever
    - ashbyhq.com -> ashby
    - myworkdayjobs.com -> workday
    - smartrecruiters.com -> smartrecruiters
    - linkedin.com -> linkedin_only
    - naukri.com -> naukri_only
    - indeed.com -> indeed_only
    - wellfound.com -> wellfound_only
    - instahyre.com -> instahyre_only
    - any other non-alert-site host -> external_other
    - no usable final link -> unknown
    """
    if not url:
        return "unknown"

    try:
        parsed = urllib.parse.urlparse(url)
        hostname = (parsed.hostname or "").lower()
    except Exception:
        return "unknown"

    if not hostname:
        return "unknown"

    # Check mapped platforms first
    for domain, platform in PLATFORM_MAPPING.items():
        if hostname == domain or hostname.endswith("." + domain):
            return platform

    # Check if it matches any alert site
    for alert_site in ALERT_SITES:
        if hostname == alert_site or hostname.endswith("." + alert_site):
            prefix = alert_site.split(".")[0]
            return f"{prefix}_only"

    return "external_other"
