"""LLM tasks package."""

from jobagent.llm.tasks.parse_resume import (
    MAX_RESUME_TEXT_CHARS,
    ParseResumeInput,
    ParseResumeOutput,
    ParseResumeResult,
    build_parse_resume_prompt,
    check_parse_resume_content,
)
from jobagent.llm.tasks.score_job import (
    MAX_JOB_TEXT_CHARS,
    MAX_MISSING_SKILLS,
    MAX_REASON_CHARS,
    ScoreJobInput,
    ScoreJobOutput,
    build_score_job_prompt,
    check_score_job_content,
)

__all__ = [
    "MAX_JOB_TEXT_CHARS",
    "MAX_REASON_CHARS",
    "MAX_MISSING_SKILLS",
    "MAX_RESUME_TEXT_CHARS",
    "ScoreJobInput",
    "ScoreJobOutput",
    "build_score_job_prompt",
    "check_score_job_content",
    "ParseResumeInput",
    "ParseResumeOutput",
    "ParseResumeResult",
    "build_parse_resume_prompt",
    "check_parse_resume_content",
]
