"""Rule-based scoring and filtering engine (no LLM).

Evaluates jobs against the user's active profile using deterministic rules.
"""

import datetime
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.db.models import FilteredOut, Job, JobSource, Profile, Score, User
from jobagent.profile import get_current_profile
from jobagent.runs import get_or_create_today_run

if TYPE_CHECKING:
    from jobagent.llm.providers.base import BaseLLMProvider

logger = logging.getLogger(__name__)

# --- 9.3 & 10.4 SCORING CONSTANTS (Kept in ONE place as named constants) ---
POINTS_SKILL_OVERLAP: int = 10  # per distinct matched skill
MAX_SKILL_POINTS: int = 40
POINTS_TARGET_TITLE: int = 30
POINTS_EXP_FITS: int = 20
POINTS_EXP_NOT_STATED: int = 10
POINTS_PER_EXTRA_SOURCE: int = 5
MAX_EXTRA_SOURCE_POINTS: int = 10
LIMITED_INFO_MAX_SCORE: int = 60
SCORE_FLOOR: int = 30
SCORED_BY_RULES: str = "rules-v1"
SCORED_BY_BLENDED: str = "rules-v1+llm-v1"
SCORED_BY: str = SCORED_BY_RULES

# Phase 4 weights and limits (Section 10.4 & 10.5)
WEIGHT_RULE: float = 0.4
WEIGHT_LLM: float = 0.6
MAX_CONSECUTIVE_LLM_FAILURES: int = 3
RESCORING_LOOKBACK_DAYS: int = 14

# Explicit phrase lists per Section 9.2 & 9.4
NO_SPONSORSHIP_PHRASES = [
    "no sponsorship",
    "without sponsorship",
    "unable to sponsor",
    "not offer sponsorship",
    "sponsorship is not available",
    "sponsorship not available",
]

YES_SPONSORSHIP_PHRASES = [
    "visa sponsorship",
    "sponsorship available",
    "we sponsor",
    "will sponsor",
    "relocation support",
]


@dataclass
class JobEvaluationResult:
    """Outcome of evaluating a single job against a profile."""

    action: str  # "score" or "filter"
    score: int | None = None
    rule: str | None = None  # Populated if action == "filter"
    reason: str = ""
    matched_skills: list[str] = field(default_factory=list)
    experience_required: str | None = None
    sponsorship: str = "unknown"  # "yes", "no", "unknown"
    flags: list[str] = field(default_factory=list)
    confidence: str = "medium"  # "low" or "medium"
    scored_by: str = SCORED_BY


def _extract_all_text_from_extras(extras: Any) -> list[str]:
    """Recursively extract all string values from extras JSON."""
    results: list[str] = []
    if isinstance(extras, str):
        results.append(extras)
    elif isinstance(extras, dict):
        for val in extras.values():
            results.extend(_extract_all_text_from_extras(val))
    elif isinstance(extras, (list, tuple)):
        for item in extras:
            results.extend(_extract_all_text_from_extras(item))
    return results


def _build_matching_text(job: Job) -> tuple[str, bool]:
    """Build combined text for matching and check if extra text exists.

    Returns:
        (combined_text, has_extras)
    """
    parts = []
    if job.title:
        parts.append(job.title)
    if job.location:
        parts.append(job.location)

    extra_strings = _extract_all_text_from_extras(job.extras) if job.extras else []
    has_extras = bool(extra_strings and any(s.strip() for s in extra_strings))
    parts.extend(extra_strings)

    if (
        job.detail
        and job.detail.description_text
        and job.detail.description_text.strip()
    ):
        parts.append(job.detail.description_text.strip())
        has_extras = True

    return " ".join(parts), has_extras


def _contains_word_or_phrase(pattern: str, text: str) -> bool:
    """Match whole-word or whole-phrase case-insensitively, escaping symbols safely."""
    escaped = re.escape(pattern.strip())
    # Use word boundary where pattern starts/ends with alphanumeric, otherwise allow symbol boundaries
    start_b = r"\b" if re.match(r"^\w", pattern.strip()) else r"(?:^|\s|[,.;:!?/()'\"])"
    end_b = r"\b" if re.search(r"\w$", pattern.strip()) else r"(?:$|\s|[,.;:!?/()'\"])"

    regex = re.compile(rf"{start_b}{escaped}{end_b}", re.IGNORECASE)
    return bool(regex.search(text))


def _detect_experience_years(
    text: str,
) -> tuple[int | None, int | None, str | None, bool]:
    """Detect experience requirements in text.

    Returns:
        (min_years, max_years, raw_match_str, is_ambiguous)
    """
    # Patterns: 2-4 years, 2 to 4 years, 3+ years, 5 years, 3+ yrs
    range_pattern = re.compile(
        r"\b(\d+)\s*(?:-|to)\s*(\d+)\s*(?:\+)?\s*(?:years?|yrs?)\b", re.IGNORECASE
    )
    single_pattern = re.compile(r"\b(\d+)\s*(?:\+)?\s*(?:years?|yrs?)\b", re.IGNORECASE)

    range_matches = range_pattern.findall(text)
    single_matches = single_pattern.findall(text)

    # Check for multiple distinct year numbers that cause ambiguity
    all_numbers = set()
    for m in range_matches:
        all_numbers.add(int(m[0]))
        all_numbers.add(int(m[1]))
    for s in single_matches:
        all_numbers.add(int(s))

    if len(all_numbers) > 2:
        return None, None, None, True  # Ambiguous: multiple different numbers

    range_search = range_pattern.search(text)
    if range_search:
        min_y = int(range_search.group(1))
        max_y = int(range_search.group(2))
        return min_y, max_y, range_search.group(0), False

    single_search = single_pattern.search(text)
    if single_search:
        val = int(single_search.group(1))
        # e.g., "3+ years" means minimum 3, max unbounded
        return val, None, single_search.group(0), False

    return None, None, None, False


def _is_outside_home(job: Job, home_location_terms: list[str]) -> bool:
    """Check if job is outside home region.

    A job is outside home only if location is non-empty, is not purely remote
    with no region stated, and contains none of the home_location_terms.
    """
    if not job.location or not job.location.strip():
        return False

    loc_lower = job.location.lower().strip()
    # Purely remote with no region
    if loc_lower in ("remote", "work from home"):
        return False

    for term in home_location_terms:
        if _contains_word_or_phrase(term, job.location):
            return False

    return True


def evaluate_job(
    job: Job,
    profile: Profile,
    extra_sources_count: int = 0,
    has_incomplete_source: bool = False,
) -> JobEvaluationResult:
    """Evaluate a single job against the profile using deterministic rules."""
    matching_text, has_extras = _build_matching_text(job)
    flags: list[str] = []

    # Basic job state flags
    if job.is_reposted:
        flags.append("reposted")
    if job.possible_duplicate_of:
        flags.append("possible_duplicate")
    if has_incomplete_source:
        flags.append("incomplete_data")

    # Limited info check: false whenever a description exists
    has_desc = bool(
        job.detail
        and job.detail.description_text
        and job.detail.description_text.strip()
    )
    is_limited_info = not (has_extras or has_desc)
    if is_limited_info:
        flags.append("limited_info")

    # 1. Hard Rule 1: Excluded title term
    if job.title and profile.excluded_title_terms:
        for term in profile.excluded_title_terms:
            if _contains_word_or_phrase(term, job.title):
                return JobEvaluationResult(
                    action="filter",
                    rule="excluded_title_term",
                    reason=f"Title '{job.title}' contains excluded term '{term}'",
                    flags=flags,
                )

    # 2. Experience detection
    exp_min, exp_max, exp_raw, exp_ambiguous = _detect_experience_years(matching_text)
    if exp_ambiguous:
        flags.append("experience_unclear")

    # Hard Rule 2: Experience too high
    if exp_min is not None and exp_min > profile.experience_max_years:
        return JobEvaluationResult(
            action="filter",
            rule="experience_too_high",
            reason=f"Required experience minimum ({exp_min} years) exceeds profile maximum ({profile.experience_max_years} years)",
            experience_required=exp_raw,
            flags=flags,
        )

    # Hard Rule 3: Experience too low (when a range is stated)
    if exp_max is not None and exp_max < profile.experience_min_years:
        return JobEvaluationResult(
            action="filter",
            rule="experience_too_low",
            reason=f"Required experience maximum ({exp_max} years) is below profile minimum ({profile.experience_min_years} years)",
            experience_required=exp_raw,
            flags=flags,
        )

    # 3. Sponsorship and Home Region check
    outside_home = _is_outside_home(job, profile.home_location_terms or [])
    if outside_home:
        flags.append("outside_home_location")

    sponsorship = "unknown"
    for phrase in YES_SPONSORSHIP_PHRASES:
        if _contains_word_or_phrase(phrase, matching_text):
            sponsorship = "yes"
            break

    if sponsorship != "yes":
        for phrase in NO_SPONSORSHIP_PHRASES:
            if _contains_word_or_phrase(phrase, matching_text):
                sponsorship = "no"
                break

    # Hard Rule 4: Explicit no-sponsorship outside home
    if outside_home and sponsorship == "no":
        return JobEvaluationResult(
            action="filter",
            rule="no_sponsorship_outside_home",
            reason="Job is outside home region and explicitly states no sponsorship is offered",
            sponsorship="no",
            flags=flags,
        )

    if outside_home and sponsorship == "unknown":
        flags.append("sponsorship_unknown")

    # 4. Skills & Title Term Matching
    matched_skills: list[str] = []
    for skill_obj in profile.skills:
        s_name = (
            skill_obj.get("name")
            if isinstance(skill_obj, dict)
            else getattr(skill_obj, "name", "")
        )
        s_aliases = (
            skill_obj.get("aliases", [])
            if isinstance(skill_obj, dict)
            else getattr(skill_obj, "aliases", [])
        )

        # Check skill name or aliases
        all_terms = [s_name] + list(s_aliases)
        if s_name and any(
            _contains_word_or_phrase(term, matching_text) for term in all_terms if term
        ):
            matched_skills.append(str(s_name))

    title_matched = False
    if job.title and profile.target_title_terms:
        for t_term in profile.target_title_terms:
            if _contains_word_or_phrase(t_term, job.title):
                title_matched = True
                break

    # Hard Rule 5: No overlap at all
    if not matched_skills and not title_matched:
        return JobEvaluationResult(
            action="filter",
            rule="no_overlap",
            reason="No overlap found between job text and profile skills or target title terms",
            flags=flags,
        )

    # --- 9.3 COMPUTE SCORE ---
    score = 0

    # Skill overlap: 10 per skill, max 40
    skill_pts = min(len(matched_skills) * POINTS_SKILL_OVERLAP, MAX_SKILL_POINTS)
    score += skill_pts

    # Title matches target term: +30
    if title_matched:
        score += POINTS_TARGET_TITLE

    # Experience scoring
    if exp_min is not None or exp_max is not None:
        # Experience stated and within acceptable limits (already passed hard rules)
        score += POINTS_EXP_FITS
    else:
        # Experience not stated
        score += POINTS_EXP_NOT_STATED

    # Multi-source bonus: +5 per extra source, max +10
    if extra_sources_count > 0:
        source_pts = min(
            extra_sources_count * POINTS_PER_EXTRA_SOURCE, MAX_EXTRA_SOURCE_POINTS
        )
        score += source_pts

    # Limited info cap: max 60
    if is_limited_info:
        score = min(score, LIMITED_INFO_MAX_SCORE)

    # Score max cap
    score = min(score, 100)

    confidence = "low" if is_limited_info else "medium"

    # Deterministic reason template
    reason_parts = []
    if title_matched:
        reason_parts.append("Title matches target terms")
    if matched_skills:
        reason_parts.append(
            f"Matched {len(matched_skills)} skill(s) ({', '.join(matched_skills[:3])})"
        )
    if exp_raw:
        reason_parts.append(f"Experience required: {exp_raw}")
    else:
        reason_parts.append("Experience not stated")
    if extra_sources_count > 0:
        reason_parts.append(f"Seen on {extra_sources_count + 1} sources")

    reason_str = ". ".join(reason_parts) + "."

    # Check score floor
    if score < SCORE_FLOOR:
        return JobEvaluationResult(
            action="filter",
            score=score,
            rule="below_floor",
            reason=f"Score {score} is below minimum floor of {SCORE_FLOOR}. {reason_str}",
            matched_skills=matched_skills,
            experience_required=exp_raw,
            sponsorship=sponsorship,
            flags=flags,
            confidence=confidence,
        )

    return JobEvaluationResult(
        action="score",
        score=score,
        reason=reason_str,
        matched_skills=matched_skills,
        experience_required=exp_raw,
        sponsorship=sponsorship,
        flags=flags,
        confidence=confidence,
    )


def process_unscored_jobs(
    session: Session,
    user_id: uuid.UUID,
    rescore_days: int | None = None,
    provider_override: Any | None = None,
) -> dict[str, Any]:
    """Score normalized (or rescore unsent) jobs against current active profile with LLM blending."""
    from jobagent.llm import (
        DailyCapReachedError,
        InvalidOutputError,
        ProviderUnreachableError,
        RateLimitError,
        health_check,
        run_task,
    )
    from jobagent.llm.tasks.score_job import ScoreJobInput

    user = session.get(User, user_id)
    if not user:
        raise ValueError(f"User {user_id} not found.")

    profile = get_current_profile(session, user_id)
    if not profile:
        raise ValueError(
            f"No current active profile found for user {user_id}. Refusing to run scorer."
        )

    run = get_or_create_today_run(session, user_id)
    run.status = "running"
    run.current_step = "scorer_started"
    session.commit()

    # Step 1: Health check the LLM provider at the start
    primary_health = health_check(user, session, provider_override=provider_override)
    provider_available = primary_health.healthy
    if (
        not provider_available
        and provider_override is None
        and user.settings
        and user.settings.fallback_llm_provider
    ):
        fallback_health = health_check(user, session, check_fallback=True)
        if fallback_health.healthy:
            provider_available = True

    if not provider_available:
        run.current_step = "scorer_stopped_llm_unreachable"
        run.error_note = f"LLM provider unreachable at start: {primary_health.message}"
        session.commit()
        logger.warning(
            "Scoring step stopped cleanly: LLM provider unreachable (%s). Jobs stay unscored.",
            primary_health.message,
        )
        return {
            "candidate_jobs": 0,
            "scored": 0,
            "below_floor": 0,
            "filtered_by_rule": {},
            "skipped_already_evaluated": 0,
            "llm_scored": 0,
            "llm_failed": 0,
            "stopped_reason": "llm_unreachable",
        }

    # Step 2: Query candidate jobs
    # If rescore_days is provided: re-evaluate unsent jobs created within the last N days
    # If rescore_days is None: unsent jobs first seen within the last 14 days (RESCORING_LOOKBACK_DAYS)
    # Jobs older than 14 days or already sent are never rescored.
    if rescore_days is not None:
        cutoff = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
            days=rescore_days
        )
        candidate_jobs = session.scalars(
            select(Job)
            .where(
                Job.user_id == user_id,
                Job.status.in_(["detailed", "scored", "filtered"]),
                Job.created_at >= cutoff,
            )
            .order_by(Job.created_at.asc())
        ).all()
        # For explicit rescoring, remove existing scores/filters for the current profile version
        cand_ids = [j.id for j in candidate_jobs]
        if cand_ids:
            for s_row in session.scalars(
                select(Score).where(
                    Score.user_id == user_id,
                    Score.job_id.in_(cand_ids),
                    Score.profile_version == profile.version,
                )
            ).all():
                session.delete(s_row)
            for f_row in session.scalars(
                select(FilteredOut).where(
                    FilteredOut.user_id == user_id,
                    FilteredOut.job_id.in_(cand_ids),
                    FilteredOut.profile_version == profile.version,
                )
            ).all():
                session.delete(f_row)
            session.commit()
        evaluated_job_ids = set()
    else:
        cutoff = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
            days=RESCORING_LOOKBACK_DAYS
        )
        candidate_jobs = session.scalars(
            select(Job)
            .where(
                Job.user_id == user_id,
                Job.status.in_(["detailed", "scored", "filtered"]),
                Job.created_at >= cutoff,
            )
            .order_by(Job.created_at.asc())
        ).all()

        evaluated_job_ids = set(
            session.scalars(
                select(Score.job_id).where(
                    Score.user_id == user_id,
                    Score.profile_version == profile.version,
                )
            ).all()
        )
        evaluated_job_ids.update(
            session.scalars(
                select(FilteredOut.job_id).where(
                    FilteredOut.user_id == user_id,
                    FilteredOut.profile_version == profile.version,
                )
            ).all()
        )

    counts: dict[str, Any] = {
        "candidate_jobs": len(candidate_jobs),
        "scored": 0,
        "below_floor": 0,
        "filtered_by_rule": {},
        "skipped_already_evaluated": 0,
        "llm_scored": 0,
        "llm_failed": 0,
        "stopped_reason": None,
    }

    # Step 3: [Rule Stage] - Hard rules and rule scores
    passing_candidates: list[dict[str, Any]] = []

    for job in candidate_jobs:
        if job.id in evaluated_job_ids:
            counts["skipped_already_evaluated"] += 1
            continue

        sources = session.scalars(
            select(JobSource).where(JobSource.job_id == job.id)
        ).all()
        extra_sources_count = max(0, len(sources) - 1)
        has_incomplete = any(
            getattr(s.parsed_job, "is_incomplete", False)
            for s in sources
            if s.parsed_job
        )

        res = evaluate_job(
            job=job,
            profile=profile,
            extra_sources_count=extra_sources_count,
            has_incomplete_source=has_incomplete,
        )

        # Clear fail on hard rules (excluding below_floor, which is a score threshold)
        if res.action == "filter" and res.rule != "below_floor":
            rule_name = res.rule or "unknown"
            counts["filtered_by_rule"][rule_name] = (
                counts["filtered_by_rule"].get(rule_name, 0) + 1
            )
            filtered_row = FilteredOut(
                id=uuid.uuid4(),
                user_id=user_id,
                job_id=job.id,
                run_id=run.id,
                profile_version=profile.version,
                rule=rule_name,
                reason=res.reason,
            )
            session.add(filtered_row)
            job.status = "filtered"
            evaluated_job_ids.add(job.id)
            session.commit()
        else:
            # Passed hard rules!
            rule_score = res.score or 0
            passing_candidates.append(
                {
                    "job": job,
                    "rule_result": res,
                    "rule_score": rule_score,
                    "extra_sources_count": extra_sources_count,
                    "has_incomplete": has_incomplete,
                }
            )

    # Step 4: Sort passing candidates by rule score descending (highest rule scores first)
    passing_candidates.sort(key=lambda item: item["rule_score"], reverse=True)

    # Step 5: [LLM Stage]
    consecutive_failures = 0
    profile_summary = {
        "skills": profile.skills,
        "target_title_terms": profile.target_title_terms,
        "excluded_title_terms": profile.excluded_title_terms,
        "experience_min_years": profile.experience_min_years,
        "experience_max_years": profile.experience_max_years,
        "home_location_terms": profile.home_location_terms,
        "needs_sponsorship_abroad": profile.needs_sponsorship_abroad,
    }

    for item in passing_candidates:
        job = item["job"]
        res = item["rule_result"]
        rule_score = item["rule_score"]

        # Check consecutive failure cutoff
        if consecutive_failures >= MAX_CONSECUTIVE_LLM_FAILURES:
            logger.warning(
                "Stopping LLM stage after %d consecutive failures. Remaining jobs stay unscored.",
                consecutive_failures,
            )
            counts["stopped_reason"] = "consecutive_failures"
            break

        matching_text, _ = _build_matching_text(job)
        score_input = ScoreJobInput(
            job_title=job.title or "",
            company=job.company,
            location=job.location,
            job_text=matching_text,
            profile_summary=profile_summary,
        )

        llm_success = False
        llm_res = None

        try:
            llm_res = run_task(
                task="score_job",
                input_data=score_input,
                user=user,
                session=session,
                run=run,
                provider_override=provider_override,
            )
            llm_success = True
            consecutive_failures = 0
            counts["llm_scored"] += 1
        except DailyCapReachedError as err:
            logger.info(
                "Daily LLM call cap reached: %s. Remaining jobs wait for next run.", err
            )
            counts["stopped_reason"] = "daily_cap_reached"
            break
        except RateLimitError as err:
            logger.warning(
                "LLM rate limited: %s. Remaining jobs wait for next run.", err
            )
            counts["stopped_reason"] = "rate_limited"
            break
        except ProviderUnreachableError as err:
            logger.error(
                "LLM provider unreachable mid-run: %s. Remaining jobs wait.", err
            )
            counts["stopped_reason"] = "provider_unreachable"
            break
        except (InvalidOutputError, Exception) as err:
            # Bad output after 1 retry: fall back to rule-only score
            logger.warning(
                "LLM output failed validation for job %s: %s. Using rule-only score.",
                job.id,
                err,
            )
            consecutive_failures += 1
            counts["llm_failed"] += 1
            llm_success = False

        is_limited_info = "limited_info" in res.flags

        if llm_success and llm_res is not None:
            llm_data = llm_res.data
            llm_fit = llm_data.fit_score
            blended_score = round(WEIGHT_RULE * rule_score + WEIGHT_LLM * llm_fit)
            if is_limited_info:
                blended_score = min(blended_score, LIMITED_INFO_MAX_SCORE)
            blended_score = min(blended_score, 100)

            # Flags
            flags = list(res.flags)
            if (
                _is_outside_home(job, profile.home_location_terms)
                and llm_data.sponsorship == "unknown"
            ):
                if "sponsorship_unknown" not in flags:
                    flags.append("sponsorship_unknown")

            confidence = "low" if is_limited_info else llm_data.confidence
            final_reason = llm_data.reason

            if blended_score < SCORE_FLOOR:
                counts["below_floor"] += 1
                filtered_row = FilteredOut(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    job_id=job.id,
                    run_id=run.id,
                    profile_version=profile.version,
                    rule="below_floor",
                    reason=f"Score {blended_score} is below minimum floor of {SCORE_FLOOR}. {final_reason}",
                )
                session.add(filtered_row)
                job.status = "filtered"
            else:
                counts["scored"] += 1
                score_row = Score(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    job_id=job.id,
                    run_id=run.id,
                    profile_version=profile.version,
                    score=blended_score,
                    rule_score=rule_score,
                    llm_score=llm_fit,
                    missing_skills=llm_data.missing_skills,
                    llm_provider=llm_res.provider,
                    llm_model=llm_res.model,
                    llm_status="ok",
                    scored_by=SCORED_BY_BLENDED,
                    reason=final_reason,
                    matched_skills=llm_data.matched_skills,
                    experience_required=llm_data.experience_required
                    or res.experience_required,
                    sponsorship=llm_data.sponsorship,
                    flags=flags,
                    confidence=confidence,
                )
                session.add(score_row)
                job.status = "scored"
        else:
            # LLM failed: Rule-only fallback
            flags = list(res.flags)
            if "llm_failed" not in flags:
                flags.append("llm_failed")

            fallback_score = rule_score
            if is_limited_info:
                fallback_score = min(fallback_score, LIMITED_INFO_MAX_SCORE)
            fallback_score = min(fallback_score, 100)

            if fallback_score < SCORE_FLOOR:
                counts["below_floor"] += 1
                filtered_row = FilteredOut(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    job_id=job.id,
                    run_id=run.id,
                    profile_version=profile.version,
                    rule="below_floor",
                    reason=f"Score {fallback_score} is below minimum floor of {SCORE_FLOOR}. {res.reason}",
                )
                session.add(filtered_row)
                job.status = "filtered"
            else:
                counts["scored"] += 1
                score_row = Score(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    job_id=job.id,
                    run_id=run.id,
                    profile_version=profile.version,
                    score=fallback_score,
                    rule_score=rule_score,
                    llm_score=None,
                    missing_skills=None,
                    llm_provider=None,
                    llm_model=None,
                    llm_status="failed",
                    scored_by=SCORED_BY_RULES,
                    reason=res.reason,
                    matched_skills=res.matched_skills,
                    experience_required=res.experience_required,
                    sponsorship=res.sponsorship,
                    flags=flags,
                    confidence=res.confidence,
                )
                session.add(score_row)
                job.status = "scored"

        evaluated_job_ids.add(job.id)
        session.commit()

    run.current_step = "scorer_finished"
    session.commit()

    logger.info(
        "Scoring finished for user %s: scored=%d, below_floor=%d, filtered_rules=%s",
        user_id,
        counts["scored"],
        counts["below_floor"],
        counts["filtered_by_rule"],
    )
    return counts
