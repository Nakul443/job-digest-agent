"""Lever ATS platform adapter (Phase 6D)."""

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from jobagent.prefill.adapters.base import PlatformAdapter
from jobagent.prefill.adapters.greenhouse import (
    _CAPTCHA_MARKERS,
    _CLOSED_PHRASES,
    _LOGIN_MARKERS,
    _SUPPORTED_INPUT_TYPES,
    _build_selector,
    _extract_label,
    _find_section_heading,
    _is_resume_file_input,
)
from jobagent.prefill.fields import BlockerKind, FieldType, FormField


class LeverAdapter(PlatformAdapter):
    """Adapter for Lever single-page application forms."""

    platform_name = "lever"

    def matches_url(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host == "lever.co" or host.endswith(".lever.co")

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
            return "unrecognised_form", "No Lever application form found on page"

        return "none", ""

    def find_application_form_href(self, html: str, base_url: str) -> str | None:
        soup = BeautifulSoup(html or "", "lxml")
        for a in soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            text = a.get_text(" ", strip=True).lower()
            if not href or href.startswith("javascript:"):
                continue
            if href.rstrip("/").endswith("/apply") or "apply for this job" in text:
                return urljoin(base_url, href)
        return None

    def _find_application_form(self, soup: BeautifulSoup) -> Tag | None:
        form = soup.find("form", id="application-form")
        if form:
            return form
        for f in soup.find_all("form"):
            inputs = f.find_all(["input", "textarea", "select"])
            visible_inputs = [
                i
                for i in inputs
                if str(i.get("type") or "").lower() not in ("hidden", "submit", "button")
            ]
            if visible_inputs:
                return f
        return None

    def _extract_lever_label(self, el: Tag, soup: BeautifulSoup) -> str:
        # Lever often wraps label + input inside <li class="application-question"> with <div class="application-label">
        question_li = el.find_parent("li", class_=lambda c: c and "application-question" in c)
        if question_li:
            lbl_div = question_li.find("div", class_=lambda c: c and "application-label" in c)
            if lbl_div:
                txt = lbl_div.get_text(" ", strip=True)
                if txt:
                    return txt
        return _extract_label(el, soup)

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
            label = self._extract_lever_label(el, soup)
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
                or "✱" in label
            )

            option_labels: list[str] = []
            if tag == "select":
                for opt in el.find_all("option"):
                    opt_txt = opt.get_text(" ", strip=True)
                    if opt_txt and not (
                        opt.get("value") == ""
                        and opt_txt.lower() in ("select...", "select", "--", "choose...")
                    ):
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

            field_id = str(el.get("id") or el.get("name") or f"lever_field_{idx}")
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
