"""Configuration and constants for Phase 6: Applying (Prefill Agent)."""

# Sensitive field terms (Section 4.3)
SENSITIVE_TERMS: list[str] = [
    "salary",
    "compensation",
    "ctc",
    "pay expectation",
    "visa",
    "sponsorship",
    "work authorization",
    "work authorisation",
    "authorized to work",
    "authorised to work",
    "right to work",
    "work permit",
    "citizen",
    "disability",
    "disabled",
    "gender",
    "race",
    "ethnicity",
    "hispanic",
    "veteran",
    "military",
    "criminal",
    "convicted",
    "background check",
    "sexual orientation",
    "religion",
    "marital",
    "date of birth",
    "consent",
    "agree",
    "acknowledge",
    "privacy",
    "terms",
    "gdpr",
    "data processing",
]

# Section headings that mark all fields inside as sensitive (Section 4.3)
SENSITIVE_SECTION_TERMS: list[str] = [
    "voluntary self-identification",
    "equal opportunity",
    "eeo",
]

# Checkbox labels that look like consent or agreement (Section 4.3)
CONSENT_CHECKBOX_TERMS: list[str] = [
    "consent",
    "agree",
    "acknowledge",
    "privacy",
    "terms",
    "gdpr",
    "data processing",
    "certify",
    "confirm",
]

# Country-dependent terms that trigger a warning when saving to answers bank (Section 4.4)
COUNTRY_DEPENDENT_TERMS: list[str] = [
    "work authorization",
    "work authorisation",
    "authorized to work",
    "authorised to work",
    "sponsorship",
    "visa",
    "salary",
    "ctc",
]

# Starter set for answers-init (Section 4.4)
# Each tuple: (key, default_question_patterns, category, prompt_label)
STARTER_ANSWERS: list[tuple[str, list[str], str, str]] = [
    # Standard (14)
    ("full_name", ["full name", "name"], "standard", "Full name"),
    ("first_name", ["first name", "given name"], "standard", "First name"),
    ("last_name", ["last name", "surname", "family name"], "standard", "Last name"),
    ("email", ["email", "email address"], "standard", "Email address"),
    ("phone", ["phone", "phone number", "mobile", "telephone"], "standard", "Phone number"),
    (
        "current_location",
        ["current location", "location", "city", "where are you located"],
        "standard",
        "Current location (city, country)",
    ),
    (
        "linkedin_url",
        ["linkedin", "linkedin profile", "linkedin url"],
        "standard",
        "LinkedIn URL",
    ),
    (
        "github_url",
        ["github", "github profile", "github url"],
        "standard",
        "GitHub URL",
    ),
    (
        "portfolio_url",
        ["portfolio", "website", "personal website", "portfolio url"],
        "standard",
        "Portfolio / Website URL",
    ),
    (
        "current_company",
        ["current company", "current employer", "company"],
        "standard",
        "Current company",
    ),
    (
        "current_title",
        ["current title", "current role", "job title"],
        "standard",
        "Current job title",
    ),
    (
        "total_experience_years",
        ["years of experience", "total experience", "experience in years"],
        "standard",
        "Total years of experience",
    ),
    (
        "notice_period",
        ["notice period", "availability", "earliest start date", "when can you start"],
        "standard",
        "Notice period",
    ),
    (
        "willing_to_relocate",
        ["willing to relocate", "relocate", "open to relocation"],
        "standard",
        "Willing to relocate (e.g. Yes / No)",
    ),
    # Sensitive (2)
    (
        "expected_ctc",
        ["expected ctc", "expected salary", "salary expectations", "desired salary"],
        "sensitive",
        "Expected CTC / salary (sensitive)",
    ),
    (
        "current_ctc",
        ["current ctc", "current salary", "current compensation"],
        "sensitive",
        "Current CTC / salary (sensitive)",
    ),
]

# Application status constants (Section 4.7 & 7.1)
VALID_APPLICATION_STATUSES: set[str] = {
    "prefill_started",
    "applied",
    "interview",
    "rejected",
}
USER_MARKABLE_STATUSES: set[str] = {"applied", "interview", "rejected"}

# Prefill runtime constants (Section 6)
FIELD_FILL_DELAY_MS: int = 400
MAX_FILL_ROUNDS: int = 3
MAX_LLM_CALLS_PER_PREFILL: int = 30
DEFAULT_DRAFT_MAX_LENGTH: int = 1500
ARTIFACT_RETENTION_DAYS: int = 30
