"""Greenhouse ATS platform adapter (Phase 6C)."""

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from jobagent.prefill.adapters.base import PlatformAdapter
from jobagent.prefill.fields import BlockerKind, FieldType, FormField

_CLOSED_PHRASES = (
    "no longer accepting applications",
    "job is no longer available",
    "this job has expired",
    "position has been filled",
    "this position is closed",
    "sorry, this job is closed",
)

_CAPTCHA_MARKERS = (
    "g-recaptcha",
    "h-captcha",
    "cf-turnstile",
    "recaptcha/api",
    "hcaptcha.com",
    "verify you are human",
)

_LOGIN_MARKERS = (
    "sign in to apply",
    "log in to apply",
    "create an account to apply",
)

_SUPPORTED_INPUT_TYPES: dict[str, FieldType] = {
    "text": "text",
    "email": "email",
    "tel": "tel",
    "number": "number",
    "url": "url",
    "checkbox": "checkbox",
    "radio": "radio",
    "file": "file",
}


def _css_escape_attr(val: str) -> str:
    return val.replace("\\", "\\\\").replace('"', '\\"')


def _build_selector(el: Tag, fallback_idx: int) -> str:
    el_id = el.get("id")
    if el_id and isinstance(el_id, str):
        return f'[id="{_css_escape_attr(el_id)}"]'
    el_name = el.get("name")
    if el_name and isinstance(el_name, str):
        tag = el.name
        return f'{tag}[name="{_css_escape_attr(el_name)}"]'
    return f"{el.name}:nth-of-type({fallback_idx})"


def _find_section_heading(el: Tag) -> str | None:
    """Find the nearest enclosing section/fieldset heading for EEO/section detection."""
    parent = el.parent
    while parent and isinstance(parent, Tag):
        if parent.name == "fieldset":
            legend = parent.find("legend")
            if legend:
                txt = legend.get_text(" ", strip=True)
                if txt:
                    return txt
        if parent.name in ("section", "div"):
            # Check direct or first heading inside a section container
            classes = " ".join(parent.get("class") or []).lower()
            if (
                parent.name == "section"
                or "section" in classes
                or "eeo" in classes
                or "demographic" in classes
                or "voluntary" in classes
            ):
                heading = parent.find(["h1", "h2", "h3", "h4", "legend"])
                if heading:
                    txt = heading.get_text(" ", strip=True)
                    if txt:
                        return txt
        parent = parent.parent
    return None


def _extract_label(el: Tag, soup: BeautifulSoup) -> str:
    el_id = el.get("id")
    if el_id and isinstance(el_id, str):
        lbl = soup.find("label", attrs={"for": el_id})
        if lbl:
            return lbl.get_text(" ", strip=True)

    parent_label = el.find_parent("label")
    if parent_label:
        return parent_label.get_text(" ", strip=True)

    aria_label = el.get("aria-label")
    if aria_label and isinstance(aria_label, str):
        return aria_label.strip()

    placeholder = el.get("placeholder")
    if placeholder and isinstance(placeholder, str):
        return placeholder.strip()

    el_name = el.get("name")
    if el_name and isinstance(el_name, str):
        return el_name.strip()

    return ""


def _is_resume_file_input(el: Tag, label: str) -> bool:
    combined = " ".join(
        [
            label or "",
            str(el.get("id") or ""),
            str(el.get("name") or ""),
            str(el.get("aria-label") or ""),
        ]
    ).lower()
    if "cover" in combined:
        return False
    return "resume" in combined or "cv" in combined


class GreenhouseAdapter(PlatformAdapter):
    """Adapter for Greenhouse single-page application forms."""

    platform_name = "greenhouse"

    def matches_url(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host == "greenhouse.io" or host.endswith(".greenhouse.io")

    def detect_blocker(self, html: str, url: str) -> tuple[BlockerKind, str]:
        lower_html = (html or "").lower()
        soup = BeautifulSoup(html or "", "lxml")
        body_text = soup.get_text(" ", strip=True).lower()

        for marker in _CAPTCHA_MARKERS:
            if marker in lower_html or marker in body_text:
                return "captcha", f"CAPTCHA detected ({marker})"

        for phrase in _CLOSED_PHRASES:
            if phrase in body_text:
                return "closed", f"Job closed ({phrase})"

        if soup.find("input", attrs={"type": "password"}):
            return "login", "Login required (password input detected)"
        for phrase in _LOGIN_MARKERS:
            if phrase in body_text:
                return "login", f"Login required ({phrase})"

        form = self._find_application_form(soup)
        if not form:
            return "unrecognised_form", "No Greenhouse application form found on page"

        return "none", ""

    def find_application_form_href(self, html: str, base_url: str) -> str | None:
        soup = BeautifulSoup(html or "", "lxml")
        for a in soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            text = a.get_text(" ", strip=True).lower()
            if not href or href.startswith("javascript:"):
                continue
            if "apply" in text or "#app" in href.lower() or "application" in href.lower():
                return urljoin(base_url, href)
        return None

    def _find_application_form(self, soup: BeautifulSoup) -> Tag | None:
        form = soup.find("form", id="application_form")
        if form:
            return form
        for f in soup.find_all("form"):
            inputs = f.find_all(["input", "textarea", "select"])
            visible_inputs = [
                i for i in inputs if str(i.get("type") or "").lower() not in ("hidden", "submit", "button")
            ]
            if visible_inputs:
                return f
        return None

    def parse_fields(self, html: str) -> list[FormField]:
        soup = BeautifulSoup(html or "", "lxml")
        form = self._find_application_form(soup)
        if not form:
            return []

        fields: list[FormField] = []
        idx = 0
        for el in form.find_all(["input", "textarea", "select"]):
            tag = el.name.lower()
            raw_type = str(el.get("type") or "text").lower() if tag == "input" else tag

            if tag == "input" and raw_type in ("hidden", "submit", "button", "reset", "image"):
                continue

            idx += 1
            label = _extract_label(el, soup)
            section = _find_section_heading(el)
            selector = _build_selector(el, idx)

            if tag == "textarea":
                ftype: FieldType = "textarea"
            elif tag == "select":
                ftype = "select"
            elif el.get("role") == "combobox":
                ftype = "combobox"
            else:
                ftype = _SUPPORTED_INPUT_TYPES.get(raw_type, "unsupported")

            required = (
                el.has_attr("required")
                or str(el.get("aria-required") or "").lower() == "true"
                or "*" in label
            )

            option_labels: list[str] = []
            if tag == "select":
                for opt in el.find_all("option"):
                    opt_txt = opt.get_text(" ", strip=True)
                    if opt_txt and not (opt.get("value") == "" and opt_txt.lower() in ("select...", "select", "--", "choose...")):
                        option_labels.append(opt_txt)

            max_len: int | None = None
            raw_max = el.get("maxlength")
            if raw_max and str(raw_max).isdigit():
                max_len = int(str(raw_max))

            current_val = ""
            if tag == "textarea":
                current_val = el.get_text(strip=True)
            elif tag == "input" and raw_type not in ("file", "checkbox", "radio"):
                current_val = str(el.get("value") or "").strip()

            field_id = str(el.get("id") or el.get("name") or f"gh_field_{idx}")
            is_resume = ftype == "file" and _is_resume_file_input(el, label)

            fields.append(
                FormField(
                    field_id=field_id,
                    label=label,
                    field_type=ftype,
                    required=required,
                    section_heading=section,
                    option_labels=option_labels,
                    max_length=max_len,
                    current_value=current_val,
                    selector=selector,
                    is_resume_input=is_resume,
                )
            )

        return fields
