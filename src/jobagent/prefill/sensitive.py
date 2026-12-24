"""Pure sensitive-field detector and country-dependent pattern checker (Phase 6A)."""

import re

from jobagent.prefill.config import (
    CONSENT_CHECKBOX_TERMS,
    COUNTRY_DEPENDENT_TERMS,
    SENSITIVE_SECTION_TERMS,
    SENSITIVE_TERMS,
)


def _norm(text: str) -> str:
    """Lowercase and collapse whitespace for term matching."""
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _contains_term(normalized_text: str, term: str) -> bool:
    """Whole-word/phrase check for a term inside normalized text."""
    if not normalized_text or not term:
        return False
    pattern = rf"(?<!\w){re.escape(term.lower())}(?!\w)"
    return re.search(pattern, normalized_text) is not None


def is_sensitive_field(
    label: str,
    section_heading: str | None = None,
    field_type: str | None = None,
) -> bool:
    """Return True if a form field is sensitive per Section 4.3.

    Checks:
    1. Label or section heading matches any term in SENSITIVE_TERMS.
    2. Section heading matches any term in SENSITIVE_SECTION_TERMS (e.g. EEO).
    3. Checkbox whose label looks like consent/agreement.
    """
    norm_label = _norm(label)
    norm_section = _norm(section_heading or "")

    for term in SENSITIVE_TERMS:
        if _contains_term(norm_label, term) or _contains_term(norm_section, term):
            return True

    if norm_section:
        for sec_term in SENSITIVE_SECTION_TERMS:
            if _contains_term(norm_section, sec_term):
                return True

    if (field_type or "").lower() == "checkbox":
        for consent_term in CONSENT_CHECKBOX_TERMS:
            if _contains_term(norm_label, consent_term):
                return True

    return False


def find_country_dependent_terms(patterns: list[str]) -> list[str]:
    """Return any country-dependent terms found in the given question patterns."""
    found: list[str] = []
    for pat in patterns:
        norm_pat = _norm(pat)
        for term in COUNTRY_DEPENDENT_TERMS:
            if _contains_term(norm_pat, term) and term not in found:
                found.append(term)
    return found
