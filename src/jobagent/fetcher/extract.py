"""HTML and JSON-LD description extraction and closed-job classification."""

import json
import re
from bs4 import BeautifulSoup

from jobagent.fetcher.config import (
    CLOSED_JOB_PHRASES,
    MAX_DESCRIPTION_LENGTH,
    MIN_DESCRIPTION_LENGTH,
)


def is_job_closed(text: str) -> bool:
    """Check if page text contains any closed-job phrases case-insensitively."""
    lower_text = text.lower()
    for phrase in CLOSED_JOB_PHRASES:
        if phrase in lower_text:
            return True
    return False


def _extract_from_json_ld(soup: BeautifulSoup) -> str | None:
    """Attempt to extract job description from schema.org JobPosting in JSON-LD."""
    scripts = soup.find_all("script", type=lambda t: t and "ld+json" in t.lower())
    for s in scripts:
        if not s.string:
            continue
        try:
            data = json.loads(s.string)
        except Exception:
            continue

        items = data if isinstance(data, list) else [data]
        # Also check @graph
        if (
            isinstance(data, dict)
            and "@graph" in data
            and isinstance(data["@graph"], list)
        ):
            items.extend(data["@graph"])

        for item in items:
            if not isinstance(item, dict):
                continue
            item_type = item.get("@type")
            is_job = False
            if isinstance(item_type, str) and item_type.lower() == "jobposting":
                is_job = True
            elif isinstance(item_type, list) and any(
                isinstance(t, str) and t.lower() == "jobposting" for t in item_type
            ):
                is_job = True

            if is_job:
                raw_desc = item.get("description")
                if raw_desc and isinstance(raw_desc, str) and raw_desc.strip():
                    # Convert HTML description to plain text
                    desc_soup = BeautifulSoup(raw_desc, "html.parser")
                    text = desc_soup.get_text(separator=" ", strip=True)
                    clean = re.sub(r"\s+", " ", text).strip()
                    if len(clean) >= MIN_DESCRIPTION_LENGTH:
                        return clean[:MAX_DESCRIPTION_LENGTH]
    return None


def extract_description_from_html(html: str) -> tuple[str | None, bool, str | None]:
    """Extract job description and check if job is marked closed.

    Returns:
        (description_text, is_closed, extraction_note)
    """
    if not html or not html.strip():
        return None, False, "empty html"

    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")

    # 1. Check for schema.org JobPosting in JSON-LD first
    desc_json_ld = _extract_from_json_ld(soup)
    if desc_json_ld:
        is_closed = is_job_closed(desc_json_ld)
        return desc_json_ld, is_closed, "json_ld"

    # 2. Main readable page text extraction
    # Strip unwanted elements
    for tag in soup(
        ["script", "style", "nav", "header", "footer", "form", "noscript", "svg"]
    ):
        tag.decompose()

    body_text = soup.get_text(separator=" ", strip=True)
    clean_text = re.sub(r"\s+", " ", body_text).strip()

    is_closed = is_job_closed(clean_text)

    if len(clean_text) < MIN_DESCRIPTION_LENGTH:
        return None, is_closed, f"text too short ({len(clean_text)} chars)"

    trimmed = clean_text[:MAX_DESCRIPTION_LENGTH]
    return trimmed, is_closed, "readable_text"
