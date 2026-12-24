"""FormField model, blocker kinds, and outcome categories for Phase 6."""

from dataclasses import dataclass, field
from typing import Literal

FieldType = Literal[
    "text",
    "textarea",
    "email",
    "tel",
    "number",
    "url",
    "select",
    "combobox",
    "checkbox",
    "radio",
    "file",
    "unsupported",
]

BlockerKind = Literal[
    "none",
    "captcha",
    "login",
    "closed",
    "unrecognised_form",
]

OutcomeCategory = Literal[
    "bank_exact",
    "llm_mapped",
    "ai_draft",
    "resume_upload",
    "already_filled",
    "blank_sensitive_no_answer",
    "blank_no_answer",
    "blank_low_confidence",
    "blank_ambiguous",
    "blank_unsupported",
    "fill_failed",
]


@dataclass
class FormField:
    """Normalized representation of a single form field."""

    field_id: str
    label: str
    field_type: FieldType
    required: bool = False
    section_heading: str | None = None
    option_labels: list[str] = field(default_factory=list)
    max_length: int | None = None
    current_value: str = ""
    selector: str = ""
    is_resume_input: bool = False


@dataclass
class FillResult:
    """Result of attempting to fill a field or upload a resume, verified by read-back."""

    field_id: str
    success: bool
    read_back_value: str = ""
    error: str | None = None
