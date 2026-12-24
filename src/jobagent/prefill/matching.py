"""Pure deterministic label and option matching for Phase 6A."""

import re
from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class MatchResult:
    """Result of deterministic answers-bank matching for a field label."""

    status: Literal["matched", "ambiguous", "none"]
    entry: Any | None = None
    matched_pattern: str | None = None
    candidates: list[Any] = field(default_factory=list)


@dataclass
class OptionMatchResult:
    """Result of deterministic option matching for select/radio fields."""

    status: Literal["matched", "ambiguous", "none"]
    option: str | None = None
    candidates: list[str] = field(default_factory=list)


def normalize_label(text: str) -> str:
    """Normalize a label or pattern: lowercase, strip required markers & punctuation, collapse spaces."""
    if not text:
        return ""
    s = text.lower()
    # Strip common required markers like "(required)", "[required]", trailing/leading "*"
    s = re.sub(r"\(\s*required\s*\)", " ", s)
    s = re.sub(r"\[\s*required\s*\]", " ", s)
    s = re.sub(r"\*", " ", s)
    # Remove punctuation (replace non-alphanumeric with space)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    # Strip standalone trailing "required" marker if present
    s = re.sub(r"\s+required\s*$", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _whole_phrase_match(norm_label: str, norm_pattern: str) -> bool:
    """True if norm_label equals norm_pattern or contains it as a whole phrase."""
    if not norm_label or not norm_pattern:
        return False
    if norm_label == norm_pattern:
        return True
    return re.search(rf"(?<!\w){re.escape(norm_pattern)}(?!\w)", norm_label) is not None


def match_answer(label: str, entries: list[Any]) -> MatchResult:
    """Deterministically match a form label against answers-bank entries.

    Each entry must have `.question_patterns` (list[str]) (or be a dict with 'question_patterns').
    Longest matching normalized pattern wins.
    If two different entries tie for the longest pattern length, returns status='ambiguous'.
    """
    norm_label = normalize_label(label)
    if not norm_label:
        return MatchResult(status="none")

    best_len = 0
    best_matches: list[tuple[Any, str]] = []

    for entry in entries:
        patterns = (
            entry.get("question_patterns", [])
            if isinstance(entry, dict)
            else getattr(entry, "question_patterns", [])
        )
        entry_best_len = 0
        entry_best_pat = ""
        for pat in patterns or []:
            norm_pat = normalize_label(pat)
            if not norm_pat:
                continue
            if _whole_phrase_match(norm_label, norm_pat):
                if len(norm_pat) > entry_best_len:
                    entry_best_len = len(norm_pat)
                    entry_best_pat = pat

        if entry_best_len > 0:
            if entry_best_len > best_len:
                best_len = entry_best_len
                best_matches = [(entry, entry_best_pat)]
            elif entry_best_len == best_len:
                best_matches.append((entry, entry_best_pat))

    if not best_matches:
        return MatchResult(status="none")
    if len(best_matches) == 1:
        entry, pat = best_matches[0]
        return MatchResult(status="matched", entry=entry, matched_pattern=pat)
    return MatchResult(
        status="ambiguous",
        candidates=[e for e, _ in best_matches],
    )


def match_option(answer: str, options: list[str]) -> OptionMatchResult:
    """Deterministically match a stored answer to a list of option labels.

    1. Normalized equality first.
    2. Otherwise, single option where norm_answer is contained in norm_option
       or norm_option is contained in norm_answer.
    3. Zero matches -> 'none'; multiple matches -> 'ambiguous'.
    """
    norm_ans = normalize_label(answer)
    if not norm_ans or not options:
        return OptionMatchResult(status="none")

    exact_matches: list[str] = []
    for opt in options:
        norm_opt = normalize_label(opt)
        if norm_opt and norm_opt == norm_ans:
            exact_matches.append(opt)

    if len(exact_matches) == 1:
        return OptionMatchResult(status="matched", option=exact_matches[0])
    if len(exact_matches) > 1:
        return OptionMatchResult(status="ambiguous", candidates=exact_matches)

    containment_matches: list[str] = []
    for opt in options:
        norm_opt = normalize_label(opt)
        if not norm_opt:
            continue
        if norm_ans in norm_opt or norm_opt in norm_ans:
            containment_matches.append(opt)

    if len(containment_matches) == 1:
        return OptionMatchResult(status="matched", option=containment_matches[0])
    if len(containment_matches) > 1:
        return OptionMatchResult(status="ambiguous", candidates=containment_matches)
    return OptionMatchResult(status="none")
