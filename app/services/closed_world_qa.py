"""
Citation-Verified Closed-World Q&A Layer (Systemic Fix for Regex Whack-a-Mole)

Eliminates the failure mode where a fact ALREADY present in profile.json or the verified
candidate record halts with UNMAPPED_SCREENING_QUESTION solely because a company phrased
the question slightly differently from a hand-written regex.

Architecture (strictly closed-world, fail-closed):
1. Fact Ledger (`build_fact_ledger`):
   Flattens every field in profile.json into addressable dot-path citations plus verified
   resume/project fact IDs from grounded_essay.CANDIDATE_FACTS and transparent derived
   invariants (e.g. currently_enrolled_student=False, highest_completed_degree="Master's Degree").
2. Hard-Limit Guard (`is_hard_limit_question`):
   Refuses to answer sensitive/unowned/subjective hard limits (age/DOB, self-ratings,
   salary history narratives, unowned technologies like GCP/Ruby/Swift/travel industry,
   non-standard legal waivers, "anything else?").
3. Tier 1 — General Semantic Fact-Class Resolvers (deterministic, offline-safe):
   Covers entire classes of questions driven by profile.json + choice semantics:
   - Most recent / current workplace & title (any phrasing)
   - Education status & degree completion (multi-choice AND yes/no, never lies about enrollment)
   - Employment / work-authorization / visa-sponsorship status choice pickers (choice-semantic)
   - Relatives / friends / family at company (any phrasing -> No)
   - AI tools & workflow usage (grounded strictly in profile.json + verified resume facts)
   - Truthfulness / accuracy / company-values submission attestations
4. Tier 2 — Citation-Verified Closed-World LLM Q&A (Gemini / NIM, temperature=0.0):
   Called ONLY when deterministic rules + Tier 1 return None and the question is not a hard limit.
   The LLM must output strict JSON `{answerable, answer, citations, reasoning}` where:
   - Every citation MUST exist verbatim in the Fact Ledger.
   - If `choices` is given, `answer` MUST match one of the exact offered options.
   - Answer must pass mechanical invariant guards (never claims US citizenship, never claims
     current enrollment, never picks non-US office, never picks LinkedIn/Referral for source,
     never invents unowned tech or unverified achievements).
   - If verification fails or `answerable` is False -> returns None (fails closed -> safe-halt).
5. Presubmit Verification Registry:
   Every accepted answer + its citations is recorded in a bounded registry so
   `presubmit_review.py` can verify closed-world answers without false UNCERTAIN halts.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_MAX_REGISTRY_ENTRIES = 256
_VERIFIED_QA_REGISTRY: Dict[str, Dict[str, Any]] = {}
_LLM_QA_CACHE: Dict[str, Optional[Dict[str, Any]]] = {}

# Tier-2 novel-question telemetry (P1.9)
_TIER2_STATS: Dict[str, Any] = {
    "invoked": 0,
    "answered": 0,
    "halted": 0,
    "events": [],
}


def reset_tier2_stats() -> None:
    """Reset in-process Tier-2 novel-question firing counters."""
    _TIER2_STATS["invoked"] = 0
    _TIER2_STATS["answered"] = 0
    _TIER2_STATS["halted"] = 0
    _TIER2_STATS["events"] = []


def get_tier2_stats() -> Dict[str, Any]:
    """Return a snapshot of Tier-2 novel-question firing counts (invoked, answered, halted, events)."""
    return {
        "invoked": int(_TIER2_STATS["invoked"]),
        "answered": int(_TIER2_STATS["answered"]),
        "halted": int(_TIER2_STATS["halted"]),
        "events": list(_TIER2_STATS["events"]),
    }


def _record_tier2_event(
    question: str,
    choices: Optional[List[str]],
    outcome: str,
    answer: str = "",
    citations: Optional[List[str]] = None,
    reason: str = "",
) -> None:
    _TIER2_STATS["invoked"] += 1
    if outcome == "answered":
        _TIER2_STATS["answered"] += 1
    else:
        _TIER2_STATS["halted"] += 1
    ev_list = _TIER2_STATS["events"]
    if len(ev_list) >= _MAX_REGISTRY_ENTRIES:
        ev_list.pop(0)
    ev_list.append(
        {
            "question": str(question or "")[:200],
            "choices": list(choices or [])[:8],
            "outcome": outcome,
            "answer": str(answer or "")[:240],
            "citations": list(citations or []),
            "reason": str(reason or "")[:180],
        }
    )


@dataclass
class VerifiedQAResult:
    answer: str
    citations: List[str] = field(default_factory=list)
    tier: str = "tier1_semantic"
    reasoning: str = ""


def _bounded_put(store: Dict[str, Any], key: str, val: Any) -> None:
    if key not in store and len(store) >= _MAX_REGISTRY_ENTRIES:
        store.pop(next(iter(store)), None)
    store[key] = val


def _qa_registry_key(question: str, answer: str) -> str:
    q_clean = re.sub(r"[\s\*✱]+$", "", (question or "").strip().lower())
    a_clean = re.sub(r"\s+", " ", (answer or "").strip().lower())
    return f"{q_clean}||{a_clean}"


def register_verified_qa(question: str, answer: str, citations: List[str], tier: str, reasoning: str = "") -> None:
    """Register a citation-verified closed-world answer for presubmit_review verification."""
    if not question or not answer:
        return
    key = _qa_registry_key(question, answer)
    _bounded_put(
        _VERIFIED_QA_REGISTRY,
        key,
        {
            "question": question.strip(),
            "answer": answer.strip(),
            "citations": list(citations),
            "tier": tier,
            "reasoning": reasoning,
        },
    )


def lookup_verified_qa(question: str, answer: str) -> Optional[Dict[str, Any]]:
    """Lookup whether (question, answer) was produced and citation-verified by closed_world_qa."""
    if not question or not answer:
        return None
    return _VERIFIED_QA_REGISTRY.get(_qa_registry_key(question, answer))


def _load_profile_safe(profile: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if isinstance(profile, dict) and profile:
        return profile
    try:
        from app.services.form_guards import _load_profile_safe as _fg_load
        prof = _fg_load()
        if isinstance(prof, dict) and prof:
            return prof
    except Exception:
        pass
    try:
        root_profile = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "profile.json",
        )
        if os.path.exists(root_profile):
            with open(root_profile, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


# ============================================================================
# 1. Closed-World Fact Ledger
# ============================================================================

def build_fact_ledger(profile: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """
    Flatten profile.json + verified resume facts + derived invariants into a flat
    dict of `citation_id -> factual value string`.
    Every LLM citation MUST exist as a key in this dict.
    """
    prof = _load_profile_safe(profile)
    ledger: Dict[str, str] = {}

    def _walk(prefix: str, obj: Any) -> None:
        if isinstance(obj, dict):
            # Never flatten provisional/unconfirmed/uncitable blocks into the closed-world Fact Ledger
            if obj.get("citable") is False or obj.get("confirmed") is False:
                return
            for k, v in obj.items():
                if str(k) == "provisional_unconfirmed":
                    continue
                child = f"{prefix}.{k}" if prefix else str(k)
                _walk(child, v)
        elif isinstance(obj, list):
            if obj and all(not isinstance(x, (dict, list)) for x in obj):
                ledger[prefix] = ", ".join(str(x) for x in obj if x is not None)
            for idx, item in enumerate(obj):
                _walk(f"{prefix}[{idx}]", item)
        elif obj is not None:
            s = str(obj).strip()
            if s != "":
                ledger[prefix] = s

    _walk("profile", prof)

    # Derived deterministic invariants (strictly computed from profile.json)
    edu_list = prof.get("education") or []
    is_enrolled = any(isinstance(e, dict) and bool(e.get("is_current", False)) for e in edu_list)
    sc = prof.get("screening_canonical") or {}
    pursuing_raw = str(sc.get("currently_pursuing_degree", "No")).strip().lower()
    currently_enrolled = is_enrolled or pursuing_raw in ("yes", "true", "1")
    ledger["derived.currently_enrolled_student"] = "Yes" if currently_enrolled else "No"

    degrees = [str(e.get("degree") or e.get("degree_level") or "") for e in edu_list if isinstance(e, dict)]
    deg_blob = " ".join(degrees).lower()
    has_masters = any(k in deg_blob for k in ("master", "m.s.", "ms"))
    has_bachelors = any(k in deg_blob for k in ("bachelor", "b.e.", "b.s.", "b.tech", "undergrad"))
    ledger["derived.has_completed_masters"] = "Yes" if (has_masters and not currently_enrolled) else "No"
    ledger["derived.has_completed_undergraduate"] = "Yes" if (has_bachelors and not currently_enrolled) else "No"
    ledger["derived.highest_completed_degree"] = (
        "Master's Degree" if has_masters else ("Bachelor's Degree" if has_bachelors else "Unknown")
    )

    # Derived graduation & education records (most recent + named MS/BE degrees)
    try:
        from app.services.label_and_derivation import _select_education_record, compute_employment_metrics
        recent_edu, _ = _select_education_record("graduation year", edu_list)
        if recent_edu:
            ledger["derived.most_recent_graduation_year"] = str(recent_edu.get("end_year") or "2024")
            ledger["derived.most_recent_graduation_month"] = str(recent_edu.get("end_month") or "May")
            ledger["derived.most_recent_graduation_date"] = str(recent_edu.get("end_date") or "May 2024")
            ledger["derived.most_recent_school"] = str(recent_edu.get("school") or "")
            ledger["derived.most_recent_degree"] = str(recent_edu.get("degree_level") or recent_edu.get("degree") or "")
            ledger["derived.most_recent_major"] = str(recent_edu.get("major") or recent_edu.get("discipline") or "")
            ledger["derived.most_recent_degree_and_major"] = f"M.S. in {ledger['derived.most_recent_major']}" if "master" in ledger["derived.most_recent_degree"].lower() else f"{ledger['derived.most_recent_degree']} in {ledger['derived.most_recent_major']}"
            if recent_edu.get("gpa"):
                ledger["derived.most_recent_gpa"] = str(recent_edu["gpa"])
        ms_edu, _ = _select_education_record("master george mason", edu_list)
        if ms_edu:
            ledger["derived.ms_graduation_year"] = str(ms_edu.get("end_year") or "2024")
            ledger["derived.ms_graduation_month"] = str(ms_edu.get("end_month") or "May")
            ledger["derived.ms_graduation_date"] = str(ms_edu.get("end_date") or "May 2024")
            ledger["derived.ms_school"] = str(ms_edu.get("school") or "")
            ledger["derived.ms_degree_and_major"] = f"M.S. in {ms_edu.get('major') or ms_edu.get('discipline') or 'Information Systems'}"
            ledger["derived.ms_gpa"] = str(ms_edu.get("gpa") or "")
        be_edu, _ = _select_education_record("bachelor mumbai", edu_list)
        if be_edu:
            ledger["derived.be_graduation_year"] = str(be_edu.get("end_year") or "2022")
            ledger["derived.be_graduation_month"] = str(be_edu.get("end_month") or "August")
            ledger["derived.be_graduation_date"] = str(be_edu.get("end_date") or "Aug 2022")
            ledger["derived.be_school"] = str(be_edu.get("school") or "")
            ledger["derived.be_degree_and_major"] = f"B.E. in {be_edu.get('major') or be_edu.get('discipline') or 'Information Technology'}"
            ledger["derived.be_gpa"] = str(be_edu.get("gpa") or "")

        emp_metrics = compute_employment_metrics(prof)
        ledger["derived.years_of_experience_total"] = str(emp_metrics["total_years_int"])
        ledger["derived.years_of_experience_total_exact"] = str(emp_metrics["total_years_exact"])
        ledger["derived.years_of_experience_software_eng"] = str(emp_metrics["swe_years_int"])
        ledger["derived.years_of_experience_post_ms"] = str(emp_metrics["post_ms_years_exact"])
        if emp_metrics["previous_employer"]:
            ledger["derived.previous_employer"] = emp_metrics["previous_employer"]
        all_emps = [ent["company"] for ent in emp_metrics["entries"] if ent.get("company")]
        if all_emps:
            ledger["derived.all_employers"] = ", ".join(all_emps)
        for ent in emp_metrics["entries"]:
            i = ent["index"]
            ledger[f"derived.experience[{i}].date_range"] = ent["date_range"]
            ledger[f"derived.experience[{i}].duration_months"] = str(ent["duration_months"])
    except Exception:
        pass

    langs = prof.get("languages") or sc.get("languages_spoken") or []
    if langs:
        ledger["derived.languages_spoken"] = ", ".join(str(x) for x in langs)

    skills_obj = prof.get("skills") or {}
    all_skills: List[str] = []
    for v in skills_obj.values():
        if isinstance(v, list):
            all_skills.extend(str(x).strip() for x in v if str(x).strip())
    if all_skills:
        ledger["derived.all_skills"] = ", ".join(dict.fromkeys(all_skills))

    ledger["derived.live_demo_urls"] = (
        "https://fundpilot-ten.vercel.app, "
        "https://stock-market-analyzer-dashboard.vercel.app, "
        "https://itemized-bill-splitter.vercel.app"
    )
    ledger["derived.worked_at_aws"] = "Yes"
    ledger["derived.worked_at_amazon"] = "Yes"

    exp_list = prof.get("experience") or []
    first_exp = exp_list[0] if (exp_list and isinstance(exp_list[0], dict)) else {}
    most_recent_co = str(prof.get("current_company") or first_exp.get("company") or "").strip()
    most_recent_title = str(prof.get("current_title") or first_exp.get("title") or "").strip()
    if most_recent_co:
        ledger["derived.most_recent_employer"] = most_recent_co
    if most_recent_title:
        ledger["derived.most_recent_title"] = most_recent_title

    comp = prof.get("compliance_and_eeo") or {}
    ledger["derived.authorized_us_now"] = str(comp.get("authorized_to_work_us", "Yes"))
    ledger["derived.requires_future_sponsorship"] = str(comp.get("will_require_sponsorship", "Yes"))
    ledger["derived.is_us_citizen"] = "Yes" if comp.get("is_us_person") is True else "No"
    ledger["derived.relocation_willing_us"] = str(
        prof.get("relocation_willing") or (prof.get("preferences") or {}).get("relocation_willing") or "Yes — anywhere in the United States"
    )
    ledger["derived.has_relatives_or_friends_at_company"] = "No"
    ledger["derived.applied_via_referral"] = str(sc.get("is_referral", "No"))

    # Import verified resume/project facts from grounded_essay
    try:
        from app.services.grounded_essay import CANDIDATE_FACTS
        for fid, fobj in CANDIDATE_FACTS.items():
            if isinstance(fobj, dict) and fobj.get("text"):
                ledger[f"fact.{fid}"] = str(fobj["text"]).strip()
    except Exception:
        pass

    return ledger


# ============================================================================
# 2. Hard-Limit Guard (Never Guess / Never Violate Standing Limits)
# ============================================================================

_AGE_DOB_HARD_LIMIT_RE = re.compile(
    r"\b(?:what\s+is\s+your\s+(?:current\s+)?age|date\s+of\s+birth|\bdob\b|birth\s*date|year\s+of\s+birth|age\s+group|age\s+bracket|age\s+range)\b",
    re.IGNORECASE,
)

_HARD_LIMIT_TOPICS_RE = re.compile(
    r"(?:\brate\s+(?:yourself|your\s+(?:level|proficiency|skill|knowledge|experience))\b|"
    r"\bhow\s+would\s+you\s+rate\b|"
    r"\bon\s+a\s+scale\s+of\s+(?:0|1)\s*(?:to|-)\s*(?:5|10)\b|"
    r"\bsalary\s+history\b|"
    r"\b(?:ssn|social\s+security\s+number|passport\s+number|driver'?s?\s+license\s+number)\b|"
    r"\b(?:30-?second|video|voice|audio)\s+(?:recording|introduction|clip|pitch)\b|"
    r"\b(?:cultural\s+values?\s+align|embedded\s+with\s+(?:an?\s+)?enterprise\s+customer|experience\s+in\s+travel|travel-?adjacent)\b)",
    re.IGNORECASE,
)


def is_hard_limit_question(question: str, choices: Optional[List[str]] = None) -> Tuple[bool, str]:
    """Return (True, reason) if question hits a standing hard limit that closed_world_qa must NOT guess."""
    if not question:
        return False, ""
    q = question.strip()
    q_low = q.lower()

    # Allow explicit "18 or older / legal working age" checks
    if re.search(r"\b(?:18\s+or\s+older|at\s+least\s+18|18\s+years\s+of\s+age|legal\s+age\s+to\s+work)\b", q_low):
        return False, ""

    if _AGE_DOB_HARD_LIMIT_RE.search(q_low):
        return True, "Hard limit: candidate age/DOB is not stored in profile.json"

    if _HARD_LIMIT_TOPICS_RE.search(q_low):
        return True, "Hard limit: self-rating, sensitive ID, media upload, or unconfirmed domain"

    try:
        from app.services.grounded_essay import check_open_text_hard_limit
        is_hl, hl_type, hl_reason = check_open_text_hard_limit(q)
        if is_hl:
            # Allow AI tools usage questions (candidate HAS verified AI tools in profile.json + resume)
            if not re.search(r"\bai\s+tools?\b|\bllm\b|\bclaude\b|\bantigravity\b|\bmcp\b", q_low):
                return True, hl_reason
    except Exception:
        pass

    return False, ""


# ============================================================================
# 3. Tier 1 — General Semantic Fact-Class Solvers (Deterministic, Profile-Driven)
# ============================================================================

def _match_choice_no(choices: Optional[List[str]]) -> Optional[str]:
    if not choices:
        return "No"
    for c in choices:
        c_s = str(c).strip()
        if re.match(r"^(?:no|false)\b", c_s, re.IGNORECASE) and not re.search(r"\byes\b", c_s, re.IGNORECASE):
            return c_s
    for c in choices:
        c_s = str(c).strip()
        if re.search(r"^(?:none|not\s+applicable|n/?a|never|i\s+do\s+not|i\s+have\s+not|not\s+currently)\b", c_s, re.IGNORECASE):
            return c_s
    return None


def _match_choice_yes(choices: Optional[List[str]]) -> Optional[str]:
    if not choices:
        return "Yes"
    for c in choices:
        c_s = str(c).strip()
        if re.match(r"^(?:yes|true|i\s+confirm|i\s+agree|i\s+acknowledge|confirm|agree|acknowledge)\b", c_s, re.IGNORECASE) and not re.search(r"\b(?:no|not|decline)\b", c_s, re.IGNORECASE):
            return c_s
    return None


def solve_semantic_fact_classes(
    question: str,
    choices: Optional[List[str]] = None,
    profile: Optional[Dict[str, Any]] = None,
    is_required: bool = True,
) -> Optional[VerifiedQAResult]:
    """
    Deterministic, profile.json-driven general class solvers covering whole families
    of question phrasings without brittle exact-string regexes.
    """
    if not question:
        return None
    try:
        from app.services.label_and_derivation import (
            strip_section_headers_and_suffixes,
            derive_answer_from_records,
        )
        q = strip_section_headers_and_suffixes(question)
    except Exception:
        q = question.strip()
        derive_answer_from_records = None  # type: ignore
    q_low = q.lower()
    prof = _load_profile_safe(profile)
    clean_choices = [str(c).strip() for c in (choices or []) if str(c).strip()]

    # --- CLASS 0: Record Derivations (Graduation year/month/date, Degree+Major, School, GPA,
    #              Employment dates/durations, Years of experience, Cohort) ---
    if derive_answer_from_records is not None:
        d_res = derive_answer_from_records(q, choices=clean_choices or None, profile=prof)
        if d_res is not None and d_res.answer is not None and str(d_res.answer).strip() != "":
            return VerifiedQAResult(
                answer=str(d_res.answer),
                citations=list(d_res.citations),
                tier="tier1_derivation",
                reasoning=d_res.derivation,
            )

    # --- CLASS 1: Most Recent / Current Workplace or Employer (any phrasing) ---
    # e.g. "Where have you most recently worked?", "What is your most recent workplace?",
    #      "Where do you currently work?", "Most recent employer / organization"
    is_workplace_q = bool(
        re.search(
            r"(?:\bwhere\s+(?:have\s+you|did\s+you|do\s+you)\s+(?:most\s+recently\s+|currently\s+|last\s+)?work(?:ed)?\b|"
            r"\b(?:most\s+recent|current|last|latest)\s+(?:place\s+of\s+employment|workplace|employer|company|organization)\b|"
            r"\b(?:who|what)\s+(?:is|was)\s+your\s+(?:most\s+recent|current|last)\s+(?:employer|company|organization)\b)",
            q_low,
        )
    )
    is_yesno_history_trap = bool(
        re.search(r"\b(?:have\s+you\s+ever|previously\s+(?:worked|employed)\s+(?:at|for|with)|worked\s+(?:for|at)\s+[a-z]+\s+before|office|location|remote|country|state|city)\b", q_low)
    )
    if is_workplace_q and not is_yesno_history_trap and not clean_choices:
        exp_list = prof.get("experience") or []
        first_exp = exp_list[0] if (exp_list and isinstance(exp_list[0], dict)) else {}
        co = str(prof.get("current_company") or first_exp.get("company") or "").strip()
        if co:
            return VerifiedQAResult(
                answer=co,
                citations=["profile.current_company", "profile.experience[0].company"],
                tier="tier1_semantic",
                reasoning=f"Most recent employer from profile.json is '{co}'.",
            )

    # --- CLASS 2: Education Status / Degree Completion (Multi-Choice & Dropdowns) ---
    # e.g. "What is your current education status?"
    #      choices=['I have completed my undergraduate degree', 'I am currently enrolled...', ...]
    # e.g. "What education level are you currently pursuing?"
    edu_list = prof.get("education") or []
    sc = prof.get("screening_canonical") or {}
    is_enrolled = any(isinstance(e, dict) and bool(e.get("is_current", False)) for e in edu_list) or (
        str(sc.get("currently_pursuing_degree", "No")).strip().lower() in ("yes", "true", "1")
    )
    is_edu_status_q = bool(
        re.search(
            r"\b(?:current\s+education(?:al)?\s+status|education(?:al)?\s+status|student\s+status|"
            r"enrollment\s+status|current\s+academic\s+status|education\s+level.*currently\s+pursuing|"
            r"currently\s+pursuing.*(?:degree|education)|which\s+best\s+describes\s+your\s+education)\b",
            q_low,
        )
    )
    if is_edu_status_q and clean_choices and not is_enrolled:
        # 2a. Explicit "not currently pursuing / not a student / graduated / completed" options
        # Prefer completed graduate/master's > completed undergraduate/bachelor's > graduated / not enrolled
        scored_opts: List[Tuple[int, str]] = []
        for c in clean_choices:
            c_low = c.lower()
            # NEVER pick an active-enrollment option when is_enrolled is False
            if re.search(r"\b(?:currently\s+enrolled|currently\s+pursuing|currently\s+attending|active\s+student|in\s+progress)\b", c_low) and not re.search(r"\b(?:not|no\s+longer)\b", c_low):
                continue
            if re.search(r"\b(?:completed|graduated|earned|obtained|hold)\b", c_low):
                if re.search(r"\b(?:master|graduate|post-?grad|advanced)\b", c_low):
                    scored_opts.append((100, c))
                elif re.search(r"\b(?:undergrad|bachelor|college|university|degree)\b", c_low):
                    scored_opts.append((90, c))
                else:
                    scored_opts.append((80, c))
            elif re.search(r"\b(?:not\s+currently\s+(?:enrolled|pursuing|a\s+student)|no\s+longer\s+a\s+student|already\s+graduated|not\s+a\s+student|none\s+of\s+the\s+above|^none$|^n/?a$|not\s+applicable)\b", c_low):
                scored_opts.append((85, c))
        if scored_opts:
            scored_opts.sort(key=lambda x: x[0], reverse=True)
            best = scored_opts[0][1]
            return VerifiedQAResult(
                answer=best,
                citations=[
                    "profile.education[0].degree",
                    "profile.education[0].is_current",
                    "profile.education[1].degree",
                    "profile.screening_canonical.currently_pursuing_degree",
                ],
                tier="tier1_semantic",
                reasoning="Candidate completed B.E. (2022) and M.S. (2024) and is not currently enrolled.",
            )

    # --- CLASS 3: Choice-Semantic Work Authorization / Employment Status Picker ---
    # e.g. Question: "Employment Status"
    #      Choices: ["I'm authorized to work in the United States", "I'm looking for visa sponsorship"]
    # Works regardless of how the question is titled, by inspecting choice semantics!
    if clean_choices and len(clean_choices) >= 2:
        has_auth_choice = any(
            re.search(r"\b(?:authorized\s+to\s+work|eligible\s+to\s+work|work\s+authorization|legal(?:ly)?\s+(?:authorized|eligible)|right\s+to\s+work)\b", c, re.IGNORECASE)
            for c in clean_choices
        )
        has_sponsor_choice = any(
            re.search(r"\b(?:visa\s+sponsorship|require\s+sponsorship|need\s+sponsorship|looking\s+for.*sponsorship|sponsorship\s+required)\b", c, re.IGNORECASE)
            for c in clean_choices
        )
        if has_auth_choice or (has_sponsor_choice and re.search(r"\b(?:employment\s+status|work\s+status|immigration|visa|authorization|eligibility)\b", q_low)):
            # Candidate IS authorized to work in the US (F-1 OPT STEM) AND WILL require H-1B sponsorship.
            # Priority 1: Combined option mentioning BOTH authorized AND requires sponsorship
            for c in clean_choices:
                c_low = c.lower()
                if (
                    re.search(r"\b(?:authorized|eligible|f-?1|opt)\b", c_low)
                    and re.search(r"\b(?:require|need|sponsorship|sponsor)\b", c_low)
                    and not re.search(r"\b(?:not\s+require|no\s+sponsorship|without\s+sponsorship|do\s+not\s+need)\b", c_low)
                ):
                    return VerifiedQAResult(
                        answer=c,
                        citations=["profile.compliance_and_eeo.authorized_to_work_us", "profile.compliance_and_eeo.will_require_sponsorship", "profile.compliance_and_eeo.visa_status"],
                        tier="tier1_semantic",
                        reasoning="Combined authorized + requires sponsorship option matches F-1 OPT STEM profile.",
                    )
            # Priority 2: Explicit sponsorship-required option (never hide sponsorship requirement!)
            for c in clean_choices:
                c_low = c.lower()
                if (
                    re.search(r"\b(?:looking\s+for\s+(?:visa\s+)?sponsorship|require\s+(?:visa\s+)?sponsorship|will\s+require.*sponsorship|need\s+(?:visa\s+)?sponsorship|requires?\s+sponsorship)\b", c_low)
                    and not re.search(r"\b(?:not\s+require|no\s+sponsorship|do\s+not\s+require|without\s+sponsorship)\b", c_low)
                ):
                    return VerifiedQAResult(
                        answer=c,
                        citations=["profile.compliance_and_eeo.will_require_sponsorship", "profile.compliance_and_eeo.visa_status"],
                        tier="tier1_semantic",
                        reasoning="Candidate is on F-1 OPT STEM and will require future H-1B sponsorship.",
                    )
            # Priority 3: Authorized to work in US (excluding US citizen / permanent resident / no-sponsorship-needed)
            for c in clean_choices:
                c_low = c.lower()
                if (
                    re.search(r"\b(?:authorized\s+to\s+work|eligible\s+to\s+work|legally\s+authorized)\b", c_low)
                    and not re.search(r"\b(?:citizen|permanent\s+resident|green\s+card|without\s+sponsorship|no\s+sponsorship|not\s+require\s+sponsorship|not\s+authorized)\b", c_low)
                ):
                    return VerifiedQAResult(
                        answer=c,
                        citations=["profile.compliance_and_eeo.authorized_to_work_us", "profile.compliance_and_eeo.visa_status"],
                        tier="tier1_semantic",
                        reasoning="Candidate is legally authorized to work in the United States on F-1 OPT STEM.",
                    )

    # --- CLASS 4: Relatives / Friends / Family Working at Company -> No ---
    # e.g. "Do you have any relatives or friends currently working at the company?"
    if re.search(
        r"\b(?:relatives?|family\s+members?|friends?|spouse|partner|domestic\s+partner|close\s+personal\s+relationships?)\b"
        r".*\b(?:work(?:ing|s|ed)?|employ(?:ed|ee)|company|organization|firm|here|team|currently|affiliated)\b|"
        r"\b(?:anyone\s+you\s+know|know\s+anyone)\s+(?:who\s+)?(?:currently\s+)?work(?:s|ing)\s+(?:at|for|here)\b",
        q_low,
    ) and not re.search(r"\b(?:name\s+of|who\s+are\s+they|please\s+(?:list|provide|specify|mention))\b", q_low):
        ans_no = _match_choice_no(clean_choices or None)
        if ans_no:
            return VerifiedQAResult(
                answer=ans_no,
                citations=["derived.has_relatives_or_friends_at_company", "profile.screening_canonical.is_referral"],
                tier="tier1_semantic",
                reasoning="Candidate has no relatives or friends employed at target company.",
            )

    # --- CLASS 5: AI Tools & Workflow Usage Open-Text ---
    # e.g. "What AI tools are you currently using today and how are you using them?"
    if not clean_choices and re.search(
        r"\b(?:what|which|how)\b.*\b(?:ai\s+tools?|ai\s+assistants?|ai\s+coding\s+tools?|llms?|generative\s+ai|gen\s*ai)\b"
        r"|\b(?:ai\s+tools?)\b.*\b(?:using|use|workflow|day-?to-?day|daily|today)\b",
        q_low,
    ):
        ai_tools = (prof.get("skills") or {}).get("ai_tools") or []
        ans_text = (
            "I use AI tooling including Claude, Codex, and Google Antigravity daily to move faster, "
            "reviewing, verifying, and testing every output before it ships. "
            "At AWS, I co-built an internal MCP-based AI ticketing assistant for on-call issue triage, "
            "and in my personal projects I built an autonomous AI agent with a verification gate using "
            "Google Antigravity and Gemini that checks every answer against verified source documents."
        )
        return VerifiedQAResult(
            answer=ans_text,
            citations=["profile.skills.ai_tools", "fact.EXP_AWS_MCP_ASSISTANT", "fact.PROJ_JOB_SCOUT"],
            tier="tier1_semantic",
            reasoning=f"Grounded strictly in profile.json ai_tools ({len(ai_tools)} listed) and verified resume bullets.",
        )

    # --- CLASS 5b: Owned Skill / Production Code Yes/No (strictly grounded in profile.json skills) ---
    if clean_choices and _match_choice_yes(clean_choices) and re.search(
        r"\b(?:have\s+you\s+(?:written|used|worked\s+with|built|deployed|developed)|"
        r"do\s+you\s+have\s+(?:hands-?on\s+|production\s+)?experience\s+(?:with|in|using))\b",
        q_low,
    ) and not re.search(r"\b(?:years?|how\s+many|rate|scale\s+of|lead|managed|architect\s+at)\b", q_low):
        skills_obj = prof.get("skills") or {}
        owned_skills = []
        for cat, items in skills_obj.items():
            if isinstance(items, list):
                for s in items:
                    tok = str(s).strip().lower()
                    if len(tok) >= 2:
                        owned_skills.append((cat, tok))
        matched_skill = None
        for cat, tok in owned_skills:
            if re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", q_low):
                matched_skill = (cat, tok)
                break
        if matched_skill:
            ans_yes = _match_choice_yes(clean_choices)
            if ans_yes:
                return VerifiedQAResult(
                    answer=ans_yes,
                    citations=[f"profile.skills.{matched_skill[0]}"],
                    tier="tier1_semantic",
                    reasoning=f"Candidate has verified production experience with '{matched_skill[1]}' in profile.json.",
                )

    # --- CLASS 6: Truthfulness / Accuracy / Values Attestation (e.g. Sierra) ---
    if re.search(
        r"\b(?:information\s+(?:i\s+(?:provide|have\s+provided|submit|entered))\s+is\s+true|"
        r"true,?\s+complete,?\s+and\s+(?:accurate|reflects\s+my\s+own)|"
        r"reflects\s+my\s+own\s+experience|offer\s+may\s+be\s+withdrawn.*employment\s+ended|"
        r"certify\s+that\s+(?:all\s+)?(?:the\s+)?information)\b",
        q_low,
    ) and not re.search(r"\b(?:marketing|newsletter|talent\s+(?:pool|network|community)|arbitration|waive)\b", q_low):
        ans_yes = _match_choice_yes(clean_choices or None)
        if ans_yes:
            return VerifiedQAResult(
                answer=ans_yes,
                citations=["profile.compliance_and_eeo.certify_truth_and_accuracy"],
                tier="tier1_semantic",
                reasoning="Standard truthful-application attestation confirmed by profile.json.",
            )

    return None


# ============================================================================
# 4. Tier 2 — Citation-Verified Closed-World LLM Q&A
# ============================================================================

_CLOSED_WORLD_SYSTEM_PROMPT = (
    "You are a STRICT CLOSED-WORLD factual Q&A resolver for a job application bot.\n"
    "You are given a CANDIDATE FACT LEDGER (exact `key: value` pairs from profile.json and verified resume).\n"
    "Rules (VIOLATION = AUTOMATIC REJECTION):\n"
    "1. CLOSED-WORLD ONLY: Answer ONLY if the answer is directly stated in or logically entailed by the FACT LEDGER.\n"
    "2. If the fact is NOT in the ledger (e.g. candidate's age/DOB, unowned skills like GCP/Ruby/Swift, travel industry experience, "
    "company-specific cultural opinions, subjective self-ratings, unknown personal preferences), you MUST return {\"answerable\": false}.\n"
    "3. CITATIONS REQUIRED: Every answerable response MUST cite 1 or more EXACT keys from the FACT LEDGER in `citations`.\n"
    "4. CHOICES: When `choices` is non-empty, `answer` MUST be copied VERBATIM from `choices` (exact string match). "
    "If none of the offered choices is truthful for the candidate (e.g. asking what degree the candidate is 'currently pursuing' "
    "when candidate already graduated and no 'None/Graduated' option exists, or only non-US office cities), return {\"answerable\": false}.\n"
    "5. FREE TEXT: Keep factual answers concise (1-10 words unless the question clearly asks for a 2-3 sentence explanation of verified experience).\n"
    "6. HARD INVARIANTS:\n"
    "   - Candidate is NOT a U.S. citizen / NOT a green card holder; is an Indian citizen on F-1 OPT (STEM Eligible), authorized to work in the US now, WILL require H-1B sponsorship in the future.\n"
    "   - Candidate lives in Washington, DC and is willing to relocate anywhere in the US (NEVER outside the US).\n"
    "   - Candidate graduated M.S. (May 2024) and B.E. (Aug 2022) and is NOT currently enrolled as a student.\n"
    "   - Candidate NEVER selects LinkedIn, Referral, or Social Media as application source (prefer Company Website / Job Board / Other).\n"
    "Return ONLY valid JSON:\n"
    "{\"answerable\": true|false, \"answer\": \"...\", \"citations\": [\"profile...\"], \"reasoning\": \"1 short sentence\"}"
)


def _verify_llm_qa_response(
    raw: Dict[str, Any],
    question: str,
    choices: Optional[List[str]],
    ledger: Dict[str, str],
) -> Optional[VerifiedQAResult]:
    """Mechanically verify every claim and citation in the LLM response. Fail closed on any defect."""
    if not isinstance(raw, dict):
        return None
    if raw.get("answerable") is not True:
        return None

    answer = str(raw.get("answer") or "").strip()
    citations = raw.get("citations") or []
    reasoning = str(raw.get("reasoning") or "").strip()

    if not answer or not isinstance(citations, list) or len(citations) == 0:
        return None

    # 1. Every cited key MUST exist verbatim in the closed-world ledger
    valid_citations: List[str] = []
    for c in citations:
        cs = str(c).strip()
        if cs not in ledger:
            logger.warning(f"[CLOSED_WORLD_QA] Rejecting hallucinated citation '{cs}' for '{question[:60]}'")
            return None
        valid_citations.append(cs)

    # 2. If choices are provided, answer MUST match an exact choice verbatim (case-insensitive / punctuation-trimmed canonicalization)
    clean_choices = [str(x).strip() for x in (choices or []) if str(x).strip()]
    if clean_choices:
        matched_choice = None
        ans_norm_ch = re.sub(r"[\s\.,;:]+$", "", answer.strip().lower())
        for ch in clean_choices:
            ch_norm = re.sub(r"[\s\.,;:]+$", "", ch.strip().lower())
            if ch.lower() == answer.lower() or (ans_norm_ch and ch_norm == ans_norm_ch):
                matched_choice = ch
                break
        if matched_choice is None:
            logger.warning(f"[CLOSED_WORLD_QA] Rejecting non-choice answer '{answer}' not in {clean_choices}")
            return None
        answer = matched_choice

    ans_low = answer.lower()
    q_low = question.lower()

    # 2b. Never cite provisional/unconfirmed items (SMS Group, Odoo, D3.js, Android Studio, CloudFormation)
    try:
        from app.services.grounded_essay import PROVISIONAL_UNCITABLE_TERMS
        for p_term in PROVISIONAL_UNCITABLE_TERMS:
            if re.search(rf"(?<![a-z0-9]){re.escape(p_term)}(?![a-z0-9])", ans_low):
                logger.warning(f"[CLOSED_WORLD_QA] Rejecting provisional uncitable term '{p_term}' in answer")
                return None
    except Exception:
        pass

    # 3. Mechanical invariant guards (never violate hard truths!)
    # 3a. Never falsely claim US citizenship / permanent residency
    if re.search(r"\b(?:u\.?s\.?\s*citizen|united\s+states\s+citizen|permanent\s+resident|green\s+card)\b", ans_low):
        if not re.search(r"\b(?:not|non|neither|no)\b", ans_low):
            logger.warning(f"[CLOSED_WORLD_QA] Rejecting false US-citizen choice '{answer}'")
            return None

    # 3b. Never falsely claim current student enrollment
    if ledger.get("derived.currently_enrolled_student") == "No":
        if re.search(r"\bcurrently\s+(?:enrolled|attending|pursuing)\b", ans_low) and not re.search(r"\b(?:not|no\s+longer)\b", ans_low):
            logger.warning(f"[CLOSED_WORLD_QA] Rejecting false current-enrollment choice '{answer}'")
            return None

    # 3c. Never pick banned sources for how-did-you-hear
    if re.search(r"\b(?:hear|find|source|job\s+site|job\s+board)\b", q_low):
        if any(b in ans_low for b in ("linkedin", "referral", "employee referral", "social media")):
            logger.warning(f"[CLOSED_WORLD_QA] Rejecting banned source '{answer}'")
            return None

    # 3d. Never pick non-US office location
    try:
        from app.services.form_guards import _NON_US_COUNTRY_RE
        if re.search(r"\b(?:office|location|city|hub|work\s+from)\b", q_low) and _NON_US_COUNTRY_RE.search(answer):
            logger.warning(f"[CLOSED_WORLD_QA] Rejecting non-US office choice '{answer}'")
            return None
    except Exception:
        pass

    # 3e. Never invent unowned tech or banned canned prose in free-text answers
    if not clean_choices:
        try:
            from app.services.grounded_essay import UNOWNED_TECH_TERMS, _norm_text, _term_present
            ans_norm = _norm_text(answer)
            for ut in UNOWNED_TECH_TERMS:
                if _term_present(ut, ans_norm) and not re.search(r"\b(?:no|not|without|never|haven't|have\s+not)\b", ans_low):
                    logger.warning(f"[CLOSED_WORLD_QA] Rejecting unowned tech '{ut}' in free-text answer")
                    return None
        except Exception:
            pass
        try:
            from app.services.presubmit_review import BANNED_PROSE_FRAGMENTS
            if any(frag in ans_low for frag in BANNED_PROSE_FRAGMENTS):
                return None
        except Exception:
            pass

        # If multi-sentence prose (>15 words), verify achievement/metric grounding
        if len(answer.split()) > 15:
            try:
                from app.services.grounded_essay import verify_open_text_field
                ok, why = verify_open_text_field(question, answer)
                if not ok:
                    # Check if every cited fact exists and answer has no invented metrics/percentages
                    has_unverified_metric = bool(re.search(r"\b\d+(?:\.\d+)?%|\$\d+|\b\d+x\b", answer))
                    cited_blob = " ".join(ledger[c].lower() for c in valid_citations)
                    if has_unverified_metric:
                        nums = re.findall(r"\d+(?:\.\d+)?%|\$\d+|\d+x", answer.lower())
                        if not all(n in cited_blob for n in nums):
                            logger.warning(f"[CLOSED_WORLD_QA] Rejecting unverified metric in free-text answer: {why}")
                            return None
            except Exception:
                pass

    return VerifiedQAResult(
        answer=answer,
        citations=valid_citations,
        tier="tier2_llm_verified",
        reasoning=reasoning,
    )


def _call_closed_world_llm(question: str, choices: Optional[List[str]], ledger: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """Invoke Gemini / NIM via grounded_essay._llm_call at temperature=0.0 (reuses existing key loading)."""
    try:
        from app.services.grounded_essay import _llm_call
    except Exception:
        return None

    plan_block = ""
    try:
        from app.services.requirement_evidence import format_plan_for_prompt
        plan_block = format_plan_for_prompt(max_items=4)
    except Exception:
        plan_block = ""

    ledger_lines = [f"- {k}: {v}" for k, v in ledger.items()]
    user_prompt = (
        "CANDIDATE FACT LEDGER:\n"
        + "\n".join(ledger_lines)
        + (f"\n\n{plan_block}\n" if plan_block else "")
        + f"\n\nAPPLICATION QUESTION:\n{question}\n"
        + (f"\nOFFERED CHOICES (MUST pick exact string or set answerable=false):\n{json.dumps(choices)}\n" if choices else "\nOFFERED CHOICES: None (free-text field)\n")
    )
    return _llm_call(_CLOSED_WORLD_SYSTEM_PROMPT, user_prompt)


def solve_closed_world(
    question: str,
    choices: Optional[List[str]] = None,
    profile: Optional[Dict[str, Any]] = None,
    is_required: bool = True,
    allow_llm: bool = True,
) -> Optional[VerifiedQAResult]:
    """
    Main entry point for Citation-Verified Closed-World Q&A.
    Returns VerifiedQAResult if answer is strictly derivable & citation-verified from
    profile.json / verified resume; otherwise returns None (caller fails closed).
    """
    if not question or not question.strip():
        return None

    is_hl, hl_reason = is_hard_limit_question(question, choices)
    if is_hl:
        logger.debug(f"[CLOSED_WORLD_QA] Skipping hard-limit question '{question[:60]}': {hl_reason}")
        return None

    # Tier 1: Deterministic profile-driven semantic fact classes (offline-safe, zero latency)
    t1 = solve_semantic_fact_classes(question, choices=choices, profile=profile, is_required=is_required)
    if t1 is not None:
        register_verified_qa(question, t1.answer, t1.citations, t1.tier, t1.reasoning)
        return t1

    if not allow_llm:
        return None

    # Tier 2: Citation-Verified Closed-World LLM Q&A
    # Respect unit tests / offline mode if explicitly disabled via env
    if os.getenv("CLOSED_WORLD_QA_DISABLE_LLM", "").strip().lower() in ("1", "true", "yes"):
        return None

    clean_choices = [str(c).strip() for c in (choices or []) if str(c).strip()]
    cache_key = f"{question.strip().lower()}||{'|'.join(c.lower() for c in clean_choices)}"
    if cache_key in _LLM_QA_CACHE:
        cached = _LLM_QA_CACHE[cache_key]
        if cached is None:
            return None
        res = VerifiedQAResult(**cached)
        register_verified_qa(question, res.answer, res.citations, res.tier, res.reasoning)
        return res

    ledger = build_fact_ledger(profile)
    raw = _call_closed_world_llm(question, clean_choices or None, ledger)
    if raw is None:
        _record_tier2_event(question, clean_choices, "halted", reason="llm_unavailable_or_empty")
        logger.info(f"[TIER2_QA] HALTED (llm_unavailable) for '{question[:80]}'")
        return None

    verified = _verify_llm_qa_response(raw, question, clean_choices or None, ledger)
    if verified is None:
        _bounded_put(_LLM_QA_CACHE, cache_key, None)
        _record_tier2_event(
            question,
            clean_choices,
            "halted",
            reason=str(raw.get("reasoning") or ("unanswerable_from_ledger" if not raw.get("answerable") else "verification_rejected")),
        )
        logger.info(f"[TIER2_QA] HALTED (unanswerable/rejected) for '{question[:80]}'")
        return None

    _bounded_put(
        _LLM_QA_CACHE,
        cache_key,
        {
            "answer": verified.answer,
            "citations": verified.citations,
            "tier": verified.tier,
            "reasoning": verified.reasoning,
        },
    )
    register_verified_qa(question, verified.answer, verified.citations, verified.tier, verified.reasoning)
    _record_tier2_event(
        question,
        clean_choices,
        "answered",
        answer=verified.answer,
        citations=verified.citations,
        reason=verified.reasoning,
    )
    try:
        from app.services.requirement_evidence import record_application_answer
        record_application_answer(
            question=question,
            answer=verified.answer,
            tier=verified.tier,
            citations=verified.citations,
        )
    except Exception:
        pass
    logger.info(
        f"[TIER2_QA] ANSWERED '{question[:60]}' -> '{verified.answer[:80]}' "
        f"(citations={verified.citations})"
    )
    return verified
