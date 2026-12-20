"""Unit and integration tests for Sub-phase 4D: Resume Parsing in Onboarding."""

import datetime
import io
import json
import os
import tempfile
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pypdf
import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from jobagent.cli import handle_confirm_profile, handle_onboard
from jobagent.db.models import Connection, Profile, ResumeFile, User, UserSettings
from jobagent.llm.exceptions import InvalidOutputError
from jobagent.llm.interface import LLMResult
from jobagent.llm.providers.base import BaseLLMProvider, ProviderHealth
from jobagent.llm.tasks.parse_resume import (
    EducationEntry,
    ExperienceEntry,
    LinkEntry,
    ParseResumeInput,
    ParseResumeOutput,
    ParseResumeResult,
    ParsedSkill,
    ProjectEntry,
    build_parse_resume_prompt,
    check_parse_resume_content,
)
from jobagent.profile import (
    get_current_profile,
    load_profile_from_file,
    save_user_profile,
)
from jobagent.resume import (
    check_onboarding_readiness,
    confirm_profile_from_draft,
    extract_text_from_pdf,
    save_resume_file,
    write_profile_draft,
)


def make_clean_pdf(lines: list[str]) -> bytes:
    """Helper to create a valid minimal PDF in-memory with exact xref offsets."""
    text_commands = ["BT", "/F1 12 Tf", "50 750 Td"]
    for line in lines:
        safe_line = line.replace("(", r"\(").replace(")", r"\)")
        text_commands.append(f"({safe_line}) '")
    text_commands.append("ET")
    stream_data = "\n".join(text_commands).encode("latin1")

    parts: list[bytes] = []
    offsets: list[int] = []

    def add_obj(obj_str: str) -> None:
        offsets.append(sum(len(p) for p in parts))
        parts.append(obj_str.encode("latin1"))

    parts.append(b"%PDF-1.4\n")
    add_obj("1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    add_obj("2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n")
    add_obj(
        f"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n"
    )

    stream_header = f"4 0 obj\n<< /Length {len(stream_data)} >>\nstream\n".encode(
        "latin1"
    )
    stream_footer = b"\nendstream\nendobj\n"
    offsets.append(sum(len(p) for p in parts))
    parts.append(stream_header + stream_data + stream_footer)

    add_obj("5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")

    xref_offset = sum(len(p) for p in parts)
    xref_str = f"xref\n0 {len(offsets) + 1}\n0000000000 65535 f \n"
    for off in offsets:
        xref_str += f"{off:010d} 00000 n \n"
    trailer_str = f"trailer\n<< /Size {len(offsets) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
    parts.append(xref_str.encode("latin1") + trailer_str.encode("latin1"))
    return b"".join(parts)


def make_blank_pdf() -> bytes:
    """Helper to create a blank PDF representing a scanned image with no extractable text."""
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class FakeResumeProvider(BaseLLMProvider):
    """Fake LLM provider for deterministic offline resume tests."""

    provider_name: str = "fake"
    pacing_seconds: float = 0.0

    def __init__(self, canned_result: Any = None) -> None:
        self.canned_result = canned_result
        self.call_count: int = 0

    def generate_structured(
        self, prompt: str, output_schema: type[Any], model: str, **kwargs: Any
    ) -> Any:
        self.call_count += 1
        if self.canned_result:
            return self.canned_result
        return output_schema(
            skills=[ParsedSkill(name="Python", aliases=[])],
            experience_entries=[],
            education=[],
            projects=[],
            links=[],
        )

    def health_check(self, model: str, timeout: float = 10.0) -> ProviderHealth:
        return ProviderHealth(
            healthy=True, status="ok", message="Fake provider healthy", latency_ms=5
        )


@pytest.fixture
def db_session_4d(test_engine: Engine) -> Generator[Session, None, None]:
    """Provide an isolated database session rolled back after each test."""
    connection = test_engine.connect()
    transaction = connection.begin()
    session_factory = sessionmaker(bind=connection, autoflush=False, autocommit=False)
    session = session_factory()

    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()


@pytest.fixture
def resume_user(db_session_4d: Session) -> User:
    """Create a sample user configured for onboarding tests."""
    user = User(id=uuid.uuid4(), email=f"resume_{uuid.uuid4().hex[:6]}@example.com")
    settings = UserSettings(
        user_id=user.id,
        llm_provider="ollama",
        llm_model="qwen2.5:7b",
        daily_llm_call_cap=150,
    )
    db_session_4d.add_all([user, settings])
    db_session_4d.commit()
    return user


# --- 1. Text is extracted from a text-based PDF ---
def test_4d_1_extract_text_from_pdf() -> None:
    lines = [
        "Software Engineer with 4 years experience",
        "Skills: Python, FastAPI, Docker",
        "Company: Apex Technologies",
    ]
    pdf_bytes = make_clean_pdf(lines)
    extracted = extract_text_from_pdf(pdf_bytes)

    assert "Software Engineer with 4 years experience" in extracted
    assert "Python, FastAPI, Docker" in extracted
    assert "Apex Technologies" in extracted


# --- 2. A PDF with no text produces the clear message and no parse call ---
def test_4d_2_blank_pdf_produces_clear_message_and_no_parse(
    db_session_4d: Session, resume_user: User, capsys: pytest.CaptureFixture[str]
) -> None:
    blank_bytes = make_blank_pdf()

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        f.write(blank_bytes)
        blank_pdf_path = f.name

    try:
        args = MagicMock()
        args.user_id = str(resume_user.id)
        args.resume_file = blank_pdf_path
        args.confirm_hosted = False
        args.readiness_only = False

        fake_provider = FakeResumeProvider()

        with patch("jobagent.cli.get_db_session") as mock_sess:
            mock_sess.return_value.__enter__.return_value = db_session_4d
            mock_sess.return_value.__exit__.return_value = False

            handle_onboard(args, provider_override=fake_provider)

            # Assert fake_provider was NEVER called to generate_structured
            assert fake_provider.call_count == 0

        captured = capsys.readouterr()
        assert "scanned image" in captured.out
        assert "manual profile method" in captured.out
    finally:
        if os.path.exists(blank_pdf_path):
            os.remove(blank_pdf_path)


# --- 3. A hosted provider triggers the warning and requires confirmation; Ollama does not ---
def test_4d_3_hosted_provider_warning_and_confirmation(
    db_session_4d: Session, resume_user: User, capsys: pytest.CaptureFixture[str]
) -> None:
    pdf_bytes = make_clean_pdf(["Experienced Python Engineer", "Skills: Python, AWS"])
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        f.write(pdf_bytes)
        pdf_path = f.name

    try:
        # Case A: Gemini (hosted) without --confirm-hosted and user types 'n' -> aborts cleanly
        resume_user.settings.llm_provider = "gemini"
        resume_user.settings.llm_model = "gemini-2.0-flash"
        from jobagent.llm.keys import save_gemini_api_key

        save_gemini_api_key(db_session_4d, resume_user.id, "fake-gemini-key")
        db_session_4d.commit()

        args = MagicMock()
        args.user_id = str(resume_user.id)
        args.resume_file = pdf_path
        args.confirm_hosted = False
        args.readiness_only = False

        fake_provider_gemini = FakeResumeProvider()

        with (
            patch("jobagent.cli.get_db_session") as mock_sess,
            patch("builtins.input", return_value="n"),
        ):
            mock_sess.return_value.__enter__.return_value = db_session_4d
            mock_sess.return_value.__exit__.return_value = False

            handle_onboard(args, provider_override=fake_provider_gemini)
            assert fake_provider_gemini.call_count == 0

        captured = capsys.readouterr()
        assert "WARNING: You are using hosted provider 'gemini'" in captured.out
        assert "Aborted by user" in captured.out

        # Case B: Ollama (local) does NOT require confirmation
        resume_user.settings.llm_provider = "ollama"
        resume_user.settings.llm_model = "qwen2.5:7b"
        db_session_4d.commit()

        args.draft_file = "test_draft_4d_3.json"
        fake_provider_ollama = FakeResumeProvider()

        with patch("jobagent.cli.get_db_session") as mock_sess:
            mock_sess.return_value.__enter__.return_value = db_session_4d
            mock_sess.return_value.__exit__.return_value = False

            handle_onboard(args, provider_override=fake_provider_ollama)
            assert fake_provider_ollama.call_count == 1

        captured_ollama = capsys.readouterr()
        assert "WARNING: You are using hosted provider" not in captured_ollama.out
    finally:
        if os.path.exists(pdf_path):
            os.remove(pdf_path)
        if os.path.exists("test_draft_4d_3.json"):
            os.remove("test_draft_4d_3.json")


# --- 4. Skills not found in the resume text are dropped and listed ---
def test_4d_4_unverified_skills_dropped_and_listed() -> None:
    resume_text = "Experienced Backend Engineer with Python, FastAPI, and Postgres."
    raw_output = ParseResumeOutput(
        skills=[
            ParsedSkill(name="Python", aliases=[]),
            ParsedSkill(name="Postgres", aliases=["PostgreSQL"]),
            ParsedSkill(name="Kubernetes", aliases=[]),  # NOT in text!
            ParsedSkill(name="Rust", aliases=[]),  # NOT in text!
        ],
        experience_entries=[],
        education=[],
        projects=[],
        links=[],
    )

    result = check_parse_resume_content(
        raw_output, ParseResumeInput(resume_text=resume_text)
    )
    kept_skill_names = [s.name for s in result.output.skills]
    assert kept_skill_names == ["Python", "Postgres"]

    dropped_skills = [d for d in result.dropped_by_verification if d["type"] == "skill"]
    dropped_values = [d["value"] for d in dropped_skills]
    assert "Kubernetes" in dropped_values
    assert "Rust" in dropped_values


# --- 5. Invented company names, project names and links are dropped and listed ---
def test_4d_5_invented_companies_projects_links_dropped() -> None:
    resume_text = (
        "Worked at Apex Tech building payment gateways.\n"
        "Created TaskFlow for automated workflow scheduling.\n"
        "Portfolio: https://github.com/candidate/portfolio"
    )
    raw_output = ParseResumeOutput(
        skills=[],
        experience_entries=[
            ExperienceEntry(
                company="Apex Tech",
                role="Dev",
                start="2020",
                end="2022",
                summary="Payments",
            ),
            ExperienceEntry(
                company="Invented Corp",
                role="Dev",
                start="2018",
                end="2020",
                summary="Fake",
            ),
        ],
        education=[
            EducationEntry(institution="Uni", degree="BS", start="2014", end="2018")
        ],
        projects=[
            ProjectEntry(name="TaskFlow", summary="Scheduler", tech=[]),
            ProjectEntry(name="ImaginaryProject", summary="None", tech=[]),
        ],
        links=[
            LinkEntry(label="GitHub", url="https://github.com/candidate/portfolio"),
            LinkEntry(label="FakeSite", url="https://fake-link-never-existed.org"),
        ],
    )

    result = check_parse_resume_content(
        raw_output, ParseResumeInput(resume_text=resume_text)
    )

    assert len(result.output.experience_entries) == 1
    assert result.output.experience_entries[0].company == "Apex Tech"

    assert len(result.output.projects) == 1
    assert result.output.projects[0].name == "TaskFlow"

    assert len(result.output.links) == 1
    assert result.output.links[0].url == "https://github.com/candidate/portfolio"

    dropped_types = [d["type"] for d in result.dropped_by_verification]
    assert "experience_company" in dropped_types
    assert "project_name" in dropped_types
    assert "link_url" in dropped_types


# --- 6. Preferences in the draft come from the current profile, never from the LLM ---
def test_4d_6_preferences_in_draft_come_from_current_profile(
    db_session_4d: Session, resume_user: User
) -> None:
    # Create current profile with custom preferences
    initial_prof_data = {
        "skills": [{"name": "Python", "aliases": []}],
        "target_title_terms": ["Staff Software Engineer", "Tech Lead"],
        "excluded_title_terms": ["Intern", "Junior"],
        "experience_min_years": 5,
        "experience_max_years": 10,
        "home_location_terms": ["London", "Remote UK"],
        "needs_sponsorship_abroad": False,
    }
    save_user_profile(db_session_4d, resume_user.id, initial_prof_data)

    resume_rec, _ = save_resume_file(
        db_session_4d, resume_user.id, b"%PDF-dummy", "resume.pdf"
    )

    parsed_result = ParseResumeResult(
        output=ParseResumeOutput(
            skills=[ParsedSkill(name="Python", aliases=[])],
            experience_entries=[],
            education=[],
            projects=[],
            links=[],
        ),
        dropped_by_verification=[],
    )

    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
        draft_file = f.name

    try:
        draft = write_profile_draft(
            session=db_session_4d,
            user_id=resume_user.id,
            resume_file=resume_rec,
            parsed_result=parsed_result,
            draft_path=draft_file,
        )

        assert draft["target_title_terms"] == ["Staff Software Engineer", "Tech Lead"]
        assert draft["excluded_title_terms"] == ["Intern", "Junior"]
        assert draft["experience_min_years"] == 5
        assert draft["experience_max_years"] == 10
        assert draft["home_location_terms"] == ["London", "Remote UK"]
        assert draft["needs_sponsorship_abroad"] is False
    finally:
        if os.path.exists(draft_file):
            os.remove(draft_file)


# --- 7. confirm-profile validates with Phase 3 rules and rejects bad drafts clearly ---
def test_4d_7_confirm_profile_validates_and_rejects_bad_drafts(
    db_session_4d: Session, resume_user: User
) -> None:
    # Bad draft: empty skills and min_years > max_years
    bad_draft = {
        "skills": [],  # Invalid
        "target_title_terms": ["Engineer"],
        "experience_min_years": 8,
        "experience_max_years": 4,  # Invalid: min > max
    }
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(bad_draft, f)
        bad_draft_path = f.name

    try:
        with pytest.raises(Exception) as exc_info:
            confirm_profile_from_draft(
                db_session_4d, resume_user.id, draft_path=bad_draft_path
            )
        assert (
            "Skills list must not be empty" in str(exc_info.value)
            or "validation error" in str(exc_info.value).lower()
        )
    finally:
        if os.path.exists(bad_draft_path):
            os.remove(bad_draft_path)


# --- 8. Confirming creates a new version with source = 'resume_llm'; identical creates none ---
def test_4d_8_confirming_creates_new_version_with_source_resume_llm(
    db_session_4d: Session, resume_user: User
) -> None:
    resume_rec, _ = save_resume_file(
        db_session_4d, resume_user.id, b"%PDF-test8", "my_resume.pdf"
    )

    draft_content = {
        "resume_file_id": str(resume_rec.id),
        "source": "resume_llm",
        "skills": [{"name": "Python", "aliases": ["Py"]}],
        "target_title_terms": ["Python Engineer"],
        "excluded_title_terms": [],
        "experience_min_years": 2,
        "experience_max_years": 5,
        "home_location_terms": ["Remote"],
        "needs_sponsorship_abroad": True,
        "experience_entries": [
            {
                "company": "Tech Corp",
                "role": "Dev",
                "start": "2020",
                "end": "2023",
                "summary": "Built APIs",
            }
        ],
        "education": [],
        "projects": [],
        "links": [],
    }

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(draft_content, f)
        draft_path = f.name

    try:
        prof_v1, is_new1, _ = confirm_profile_from_draft(
            db_session_4d, resume_user.id, draft_path=draft_path
        )
        assert is_new1 is True
        assert prof_v1.version == 1
        assert prof_v1.source == "resume_llm"
        assert prof_v1.resume_file_id == resume_rec.id
        assert prof_v1.is_current is True

        # Confirming identical draft creates NO new version!
        prof_v2, is_new2, _ = confirm_profile_from_draft(
            db_session_4d, resume_user.id, draft_path=draft_path
        )
        assert is_new2 is False
        assert prof_v2.version == 1
    finally:
        if os.path.exists(draft_path):
            os.remove(draft_path)


# --- 9. Manual profile.json load carries over history fields when absent ---
def test_4d_9_manual_profile_load_carries_over_history(
    db_session_4d: Session, resume_user: User
) -> None:
    # 1. Establish current profile with history
    resume_rec, _ = save_resume_file(
        db_session_4d, resume_user.id, b"%PDF-test9", "cv.pdf"
    )
    first_profile_data = {
        "skills": [{"name": "Python", "aliases": []}],
        "target_title_terms": ["Backend Engineer"],
        "excluded_title_terms": [],
        "experience_min_years": 2,
        "experience_max_years": 5,
        "home_location_terms": ["London"],
        "needs_sponsorship_abroad": True,
        "experience_entries": [
            {
                "company": "Legacy Corp",
                "role": "Dev",
                "start": "2019",
                "end": "2021",
                "summary": "DB",
            }
        ],
        "education": [
            {"institution": "Oxford", "degree": "BSc", "start": "2015", "end": "2019"}
        ],
        "projects": [
            {"name": "CacheProxy", "summary": "Redis caching", "tech": ["Python"]}
        ],
        "links": [{"label": "Portfolio", "url": "https://example.com"}],
        "source": "resume_llm",
        "resume_file_id": str(resume_rec.id),
    }
    prof_v1, _ = save_user_profile(
        db_session_4d, resume_user.id, first_profile_data, source="resume_llm"
    )
    assert prof_v1.experience_entries is not None

    # 2. Now user updates profile via plain Phase 3 profile.json (no history fields present)
    manual_profile_data = {
        "skills": [{"name": "Python", "aliases": []}, {"name": "Go", "aliases": []}],
        "target_title_terms": ["Backend Engineer", "Senior Backend Engineer"],
        "experience_min_years": 3,
        "experience_max_years": 6,
        "home_location_terms": ["London"],
        "needs_sponsorship_abroad": True,
    }
    prof_v2, is_new = save_user_profile(
        db_session_4d, resume_user.id, manual_profile_data, source="manual"
    )
    assert is_new is True
    assert prof_v2.version == 2
    assert prof_v2.source == "manual"
    # History fields must be carried over, NOT erased!
    assert prof_v2.experience_entries == prof_v1.experience_entries
    assert prof_v2.education == prof_v1.education
    assert prof_v2.projects == prof_v1.projects
    assert prof_v2.links == prof_v1.links
    assert prof_v2.resume_file_id == resume_rec.id


# --- 10. Same resume file twice creates one resume_files row ---
def test_4d_10_duplicate_resume_upload_prevents_duplicate_row(
    db_session_4d: Session, resume_user: User
) -> None:
    content = b"%PDF-1.4 Unique Resume Content for Duplicate Detection"
    r1, is_new1 = save_resume_file(
        db_session_4d, resume_user.id, content, "my_resume.pdf"
    )
    r2, is_new2 = save_resume_file(
        db_session_4d, resume_user.id, content, "my_resume.pdf"
    )

    assert is_new1 is True
    assert is_new2 is False
    assert r1.id == r2.id

    rows_count = db_session_4d.scalar(
        select(func.count(ResumeFile.id)).where(ResumeFile.user_id == resume_user.id)
    )
    assert rows_count == 1


# --- 11. Only one current resume and one current profile per user ---
def test_4d_11_only_one_current_resume_and_profile_per_user(
    db_session_4d: Session, resume_user: User
) -> None:
    r1, _ = save_resume_file(db_session_4d, resume_user.id, b"%PDF-1", "cv1.pdf")
    r2, _ = save_resume_file(db_session_4d, resume_user.id, b"%PDF-2", "cv2.pdf")

    # Draft 1
    draft_1 = {
        "resume_file_id": str(r1.id),
        "source": "resume_llm",
        "skills": [{"name": "Python", "aliases": []}],
        "target_title_terms": ["Engineer"],
        "experience_min_years": 1,
        "experience_max_years": 3,
    }
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(draft_1, f)
        d1_path = f.name

    # Draft 2
    draft_2 = {
        "resume_file_id": str(r2.id),
        "source": "resume_llm",
        "skills": [
            {"name": "Python", "aliases": []},
            {"name": "Docker", "aliases": []},
        ],
        "target_title_terms": ["Senior Engineer"],
        "experience_min_years": 3,
        "experience_max_years": 6,
    }
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(draft_2, f)
        d2_path = f.name

    try:
        confirm_profile_from_draft(db_session_4d, resume_user.id, draft_path=d1_path)
        confirm_profile_from_draft(db_session_4d, resume_user.id, draft_path=d2_path)

        # Assert only ONE current profile
        current_profiles = db_session_4d.scalars(
            select(Profile).where(
                Profile.user_id == resume_user.id, Profile.is_current.is_(True)
            )
        ).all()
        assert len(current_profiles) == 1
        assert current_profiles[0].version == 2

        # Assert only ONE current resume
        current_resumes = db_session_4d.scalars(
            select(ResumeFile).where(
                ResumeFile.user_id == resume_user.id, ResumeFile.is_current.is_(True)
            )
        ).all()
        assert len(current_resumes) == 1
        assert current_resumes[0].id == r2.id
    finally:
        if os.path.exists(d1_path):
            os.remove(d1_path)
        if os.path.exists(d2_path):
            os.remove(d2_path)


# --- 12. Prompt sent to provider contains no name, email or phone ---
def test_4d_12_prompt_sanitization_removes_contact_details() -> None:
    raw_resume = (
        "Candidate Name: Alice Montgomery\n"
        "Email: alice.montgomery.dev@example.com\n"
        "Phone: +1 (555) 987-6543\n"
        "Mobile: 555-456-7890\n"
        "Summary: Software Engineer with 5 years building scalable web services in Python and Go."
    )
    inp = ParseResumeInput(resume_text=raw_resume, candidate_name="Alice Montgomery")
    prompt = build_parse_resume_prompt(inp)

    assert "alice.montgomery.dev@example.com" not in prompt
    assert "+1 (555) 987-6543" not in prompt
    assert "555-456-7890" not in prompt
    assert "Alice Montgomery" not in prompt
    # Professional qualifications remain
    assert "Software Engineer with 5 years" in prompt
    assert "Python and Go" in prompt


# --- 13. Rerunning onboard after an interruption resumes cleanly ---
def test_4d_13_rerunning_onboard_resumes_cleanly(
    db_session_4d: Session, resume_user: User, capsys: pytest.CaptureFixture[str]
) -> None:
    pdf_bytes = make_clean_pdf(
        ["Experienced Python Developer", "Skills: Python, FastAPI"]
    )
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        f.write(pdf_bytes)
        pdf_path = f.name

    try:
        # Step 1: Pre-upload resume file (simulating prior run where file was uploaded)
        r_rec, _ = save_resume_file(
            db_session_4d, resume_user.id, pdf_bytes, Path(pdf_path).name
        )

        args = MagicMock()
        args.user_id = str(resume_user.id)
        args.resume_file = pdf_path
        args.confirm_hosted = False
        args.readiness_only = False
        args.draft_file = "test_profile_draft.json"

        fake_provider = FakeResumeProvider()

        with patch("jobagent.cli.get_db_session") as mock_sess:
            mock_sess.return_value.__enter__.return_value = db_session_4d
            mock_sess.return_value.__exit__.return_value = False

            handle_onboard(args, provider_override=fake_provider)

        captured = capsys.readouterr()
        # Recognized hash and skipped duplicate upload
        assert "skipping re-upload" in captured.out
        assert (
            "Profile draft written successfully to test_profile_draft.json"
            in captured.out
        )
    finally:
        if os.path.exists(pdf_path):
            os.remove(pdf_path)
        if os.path.exists("test_profile_draft.json"):
            os.remove("test_profile_draft.json")


# --- 14. Deleting the user deletes their resume records, and stored files are removed from disk ---
def test_4d_14_delete_user_cleans_up_records_and_files(db_session_4d: Session) -> None:
    user = User(id=uuid.uuid4(), email=f"cleanup_{uuid.uuid4().hex[:6]}@example.com")
    db_session_4d.add(user)
    db_session_4d.commit()

    sample_content = b"%PDF-1.4 File deletion test payload"
    resume_rec, _ = save_resume_file(
        db_session_4d, user.id, sample_content, "to_delete.pdf"
    )

    assert os.path.exists(resume_rec.file_path)
    stored_path = resume_rec.file_path

    # Delete the user
    db_session_4d.delete(user)
    db_session_4d.commit()

    # Verify resume record deleted from DB
    remaining_rows = db_session_4d.scalar(
        select(func.count(ResumeFile.id)).where(ResumeFile.user_id == user.id)
    )
    assert remaining_rows == 0

    # Verify stored file is removed from disk
    assert not os.path.exists(stored_path)
