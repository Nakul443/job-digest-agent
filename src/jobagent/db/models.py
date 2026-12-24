"""SQLAlchemy models for Phase 1 foundation."""

import datetime
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base declarative class for all models."""


class User(Base):
    """Users table."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="incomplete")
    needs_reauth: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    run_time: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    settings: Mapped["UserSettings | None"] = relationship(
        "UserSettings",
        back_populates="user",
        cascade="all, delete-orphan",
        uselist=False,
    )
    runs: Mapped[list["Run"]] = relationship(
        "Run", back_populates="user", cascade="all, delete-orphan"
    )
    raw_emails: Mapped[list["RawEmail"]] = relationship(
        "RawEmail", back_populates="user", cascade="all, delete-orphan"
    )
    jobs: Mapped[list["Job"]] = relationship(
        "Job", back_populates="user", cascade="all, delete-orphan"
    )
    connections: Mapped[list["Connection"]] = relationship(
        "Connection", back_populates="user", cascade="all, delete-orphan"
    )
    parsed_jobs: Mapped[list["ParsedJob"]] = relationship(
        "ParsedJob", back_populates="user", cascade="all, delete-orphan"
    )
    job_sources: Mapped[list["JobSource"]] = relationship(
        "JobSource", back_populates="user", cascade="all, delete-orphan"
    )
    profiles: Mapped[list["Profile"]] = relationship(
        "Profile", back_populates="user", cascade="all, delete-orphan"
    )
    scores: Mapped[list["Score"]] = relationship(
        "Score", back_populates="user", cascade="all, delete-orphan"
    )
    filtered_out: Mapped[list["FilteredOut"]] = relationship(
        "FilteredOut", back_populates="user", cascade="all, delete-orphan"
    )
    digests: Mapped[list["Digest"]] = relationship(
        "Digest", back_populates="user", cascade="all, delete-orphan"
    )
    llm_calls: Mapped[list["LLMCall"]] = relationship(
        "LLMCall", back_populates="user", cascade="all, delete-orphan"
    )
    resume_files: Mapped[list["ResumeFile"]] = relationship(
        "ResumeFile", back_populates="user", cascade="all, delete-orphan"
    )
    job_details: Mapped[list["JobDetail"]] = relationship(
        "JobDetail", back_populates="user", cascade="all, delete-orphan"
    )
    answers_bank: Mapped[list["AnswersBank"]] = relationship(
        "AnswersBank", back_populates="user", cascade="all, delete-orphan"
    )
    applications: Mapped[list["Application"]] = relationship(
        "Application", back_populates="user", cascade="all, delete-orphan"
    )


class UserSettings(Base):
    """User settings table (one row per user)."""

    __tablename__ = "user_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    retention_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    send_empty_day_email: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    company_blocklist: Mapped[list[Any]] = mapped_column(
        JSON, nullable=False, default=list
    )
    llm_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    fallback_llm_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    fallback_llm_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    daily_llm_call_cap: Mapped[int] = mapped_column(
        Integer, nullable=False, default=150
    )
    daily_fetch_cap: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    sender: Mapped[str] = mapped_column(Text, nullable=False, default="gmail_smtp")
    first_run_lookback_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=7
    )

    user: Mapped["User"] = relationship("User", back_populates="settings")


class Run(Base):
    """Runs table."""

    __tablename__ = "runs"

    __table_args__ = (
        UniqueConstraint("user_id", "run_date", name="uq_runs_user_id_run_date"),
        Index("ix_runs_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    current_step: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    ended_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    emails_read: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    emails_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    jobs_found: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    jobs_sent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stage_results: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    details_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    details_unavailable: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    details_expired: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    user: Mapped["User"] = relationship("User", back_populates="runs")
    raw_emails: Mapped[list["RawEmail"]] = relationship(
        "RawEmail", back_populates="run"
    )
    digest: Mapped["Digest | None"] = relationship(
        "Digest", back_populates="run", uselist=False
    )
    llm_calls: Mapped[list["LLMCall"]] = relationship("LLMCall", back_populates="run")


class RawEmail(Base):
    """Raw emails table."""

    __tablename__ = "raw_emails"

    __table_args__ = (
        UniqueConstraint(
            "user_id", "gmail_message_id", name="uq_raw_emails_user_id_gmail_message_id"
        ),
        Index("ix_raw_emails_user_id", "user_id"),
        Index("ix_raw_emails_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runs.id"),
        nullable=True,
    )
    gmail_message_id: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(Text, nullable=True)
    sender: Mapped[str | None] = mapped_column(Text, nullable=True)
    subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    html_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="unparsed")
    parser_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="raw_emails")
    run: Mapped["Run | None"] = relationship("Run", back_populates="raw_emails")
    parsed_jobs: Mapped[list["ParsedJob"]] = relationship(
        "ParsedJob", back_populates="raw_email", cascade="all, delete-orphan"
    )


class Job(Base):
    """Jobs table."""

    __tablename__ = "jobs"

    __table_args__ = (
        Index("ix_jobs_user_id", "user_id"),
        Index("ix_jobs_status", "status"),
        Index("ix_jobs_user_id_normalized_key", "user_id", "normalized_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, default="parsed")
    title_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    company_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    location_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    company: Mapped[str | None] = mapped_column(Text, nullable=True)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    work_mode: Mapped[str | None] = mapped_column(Text, nullable=True)
    link_original: Mapped[str | None] = mapped_column(Text, nullable=True)
    link_clean: Mapped[str | None] = mapped_column(Text, nullable=True)
    normalized_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    possible_duplicate_of: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id"),
        nullable=True,
    )
    is_reposted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_sent_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    extras: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    first_seen_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="jobs")
    sources: Mapped[list["JobSource"]] = relationship(
        "JobSource", back_populates="job", cascade="all, delete-orphan"
    )
    scores: Mapped[list["Score"]] = relationship(
        "Score", back_populates="job", cascade="all, delete-orphan"
    )
    filtered_out: Mapped[list["FilteredOut"]] = relationship(
        "FilteredOut", back_populates="job", cascade="all, delete-orphan"
    )
    detail: Mapped["JobDetail | None"] = relationship(
        "JobDetail", back_populates="job", uselist=False, cascade="all, delete-orphan"
    )
    application: Mapped["Application | None"] = relationship(
        "Application", back_populates="job", uselist=False, cascade="all, delete-orphan"
    )


class Connection(Base):
    """Connections table for storing external service credentials."""

    __tablename__ = "connections"

    __table_args__ = (
        UniqueConstraint("user_id", "kind", name="uq_connections_user_id_kind"),
        Index("ix_connections_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    encrypted_payload: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    user: Mapped["User"] = relationship("User", back_populates="connections")


class ParsedJob(Base):
    """Parsed jobs table."""

    __tablename__ = "parsed_jobs"

    __table_args__ = (
        Index("ix_parsed_jobs_user_id", "user_id"),
        Index("ix_parsed_jobs_status", "status"),
        Index("ix_parsed_jobs_raw_email_id", "raw_email_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runs.id"),
        nullable=True,
    )
    raw_email_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("raw_emails.id", ondelete="CASCADE"),
        nullable=False,
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_job_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    title_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    company_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    location_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    link_original: Mapped[str | None] = mapped_column(Text, nullable=True)
    link_clean: Mapped[str | None] = mapped_column(Text, nullable=True)
    extras: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    is_incomplete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    parser_version: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="parsed")
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="parsed_jobs")
    run: Mapped["Run | None"] = relationship("Run")
    raw_email: Mapped["RawEmail"] = relationship(
        "RawEmail", back_populates="parsed_jobs"
    )
    job_sources: Mapped[list["JobSource"]] = relationship(
        "JobSource", back_populates="parsed_job"
    )


class JobSource(Base):
    """Job sources table (one job, many sources)."""

    __tablename__ = "job_sources"

    __table_args__ = (
        UniqueConstraint(
            "job_id", "parsed_job_id", name="uq_job_sources_job_id_parsed_job_id"
        ),
        Index("ix_job_sources_user_id", "user_id"),
        Index("ix_job_sources_job_id", "job_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    parsed_job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("parsed_jobs.id"),
        nullable=False,
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_job_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    link_original: Mapped[str | None] = mapped_column(Text, nullable=True)
    link_clean: Mapped[str | None] = mapped_column(Text, nullable=True)
    seen_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="job_sources")
    job: Mapped["Job"] = relationship("Job", back_populates="sources")
    parsed_job: Mapped["ParsedJob"] = relationship(
        "ParsedJob", back_populates="job_sources"
    )


class ResumeFile(Base):
    """Resume files table."""

    __tablename__ = "resume_files"

    __table_args__ = (
        UniqueConstraint("user_id", "sha256", name="uq_resume_files_user_id_sha256"),
        Index("ix_resume_files_user_id", "user_id"),
        Index(
            "uq_resume_files_user_id_is_current",
            "user_id",
            unique=True,
            postgresql_where=text("is_current = true"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    original_name: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="resume_files")
    profiles: Mapped[list["Profile"]] = relationship(
        "Profile", back_populates="resume_file"
    )


class Profile(Base):
    """Profiles table (one row per version)."""

    __tablename__ = "profiles"

    __table_args__ = (
        UniqueConstraint("user_id", "version", name="uq_profiles_user_id_version"),
        Index("ix_profiles_user_id", "user_id"),
        Index(
            "uq_profiles_user_id_is_current",
            "user_id",
            unique=True,
            postgresql_where=text("is_current = true"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    skills: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    target_title_terms: Mapped[list[Any]] = mapped_column(
        JSON, nullable=False, default=list
    )
    excluded_title_terms: Mapped[list[Any]] = mapped_column(
        JSON, nullable=False, default=list
    )
    experience_min_years: Mapped[int] = mapped_column(Integer, nullable=False)
    experience_max_years: Mapped[int] = mapped_column(Integer, nullable=False)
    home_location_terms: Mapped[list[Any]] = mapped_column(
        JSON, nullable=False, default=list
    )
    needs_sponsorship_abroad: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    experience_entries: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    education: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    projects: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    links: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    source: Mapped[str] = mapped_column(Text, nullable=False, default="manual")
    resume_file_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("resume_files.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="profiles")
    resume_file: Mapped["ResumeFile | None"] = relationship(
        "ResumeFile", back_populates="profiles"
    )


class Score(Base):
    """Scores table."""

    __tablename__ = "scores"

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "job_id",
            "profile_version",
            name="uq_scores_user_job_profile_version",
        ),
        Index("ix_scores_user_id", "user_id"),
        Index("ix_scores_run_id", "run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runs.id"),
        nullable=True,
    )
    profile_version: Mapped[int] = mapped_column(Integer, nullable=False)
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    rule_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    llm_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    missing_skills: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    llm_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_model: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_status: Mapped[str] = mapped_column(Text, nullable=False, default="not_run")
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    matched_skills: Mapped[list[Any]] = mapped_column(
        JSON, nullable=False, default=list
    )
    experience_required: Mapped[str | None] = mapped_column(Text, nullable=True)
    sponsorship: Mapped[str | None] = mapped_column(Text, nullable=True)
    flags: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    confidence: Mapped[str] = mapped_column(Text, nullable=False)
    scored_by: Mapped[str] = mapped_column(Text, nullable=False, default="rules-v1")
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="scores")
    job: Mapped["Job"] = relationship("Job", back_populates="scores")
    run: Mapped["Run | None"] = relationship("Run")


class FilteredOut(Base):
    """Filtered out jobs table."""

    __tablename__ = "filtered_out"

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "job_id",
            "profile_version",
            name="uq_filtered_out_user_job_profile_version",
        ),
        Index("ix_filtered_out_user_id", "user_id"),
        Index("ix_filtered_out_run_id", "run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runs.id"),
        nullable=True,
    )
    profile_version: Mapped[int] = mapped_column(Integer, nullable=False)
    rule: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="filtered_out")
    job: Mapped["Job"] = relationship("Job", back_populates="filtered_out")
    run: Mapped["Run | None"] = relationship("Run")


class Digest(Base):
    """Digests table (daily generated Excel workbook record)."""

    __tablename__ = "digests"

    __table_args__ = (
        UniqueConstraint("run_id", name="uq_digests_run_id"),
        Index("ix_digests_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runs.id"),
        nullable=False,
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    job_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    filtered_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    top_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="built")
    sent_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    delivery_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="digests")
    run: Mapped["Run"] = relationship("Run", back_populates="digest")


class LLMCall(Base):
    """LLM calls table (metadata only, never content)."""

    __tablename__ = "llm_calls"

    __table_args__ = (
        Index("ix_llm_calls_user_id", "user_id"),
        Index("ix_llm_calls_run_id", "run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("runs.id"),
        nullable=True,
    )
    task: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="llm_calls")
    run: Mapped["Run | None"] = relationship("Run", back_populates="llm_calls")


class JobDetail(Base):
    """Job details table (one row per job)."""

    __tablename__ = "job_details"

    __table_args__ = (Index("ix_job_details_user_id", "user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    detail_status: Mapped[str] = mapped_column(Text, nullable=False)
    description_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    source_used: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetch_method: Mapped[str | None] = mapped_column(Text, nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped["User"] = relationship("User", back_populates="job_details")
    job: Mapped["Job"] = relationship("Job", back_populates="detail")


class AnswersBank(Base):
    """User answers bank table for Prefill Agent (Phase 6A)."""

    __tablename__ = "answers_bank"

    __table_args__ = (
        UniqueConstraint("user_id", "key", name="uq_answers_bank_user_id_key"),
        Index("ix_answers_bank_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    key: Mapped[str] = mapped_column(Text, nullable=False)
    question_patterns: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False, default="standard")
    source: Mapped[str] = mapped_column(Text, nullable=False, default="user")
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    user: Mapped["User"] = relationship("User", back_populates="answers_bank")


class Application(Base):
    """Application tracking table (Phase 6A)."""

    __tablename__ = "applications"

    __table_args__ = (
        UniqueConstraint("user_id", "job_id", name="uq_applications_user_id_job_id"),
        Index("ix_applications_user_id", "user_id"),
        Index("ix_applications_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    platform: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    report_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    screenshot_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    user: Mapped["User"] = relationship("User", back_populates="applications")
    job: Mapped["Job"] = relationship("Job", back_populates="application")
