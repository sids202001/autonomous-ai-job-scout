"""
Single Source of Truth for Candidate Facts & Startup Consistency Verification.

profile.json is the canonical fact store. Every derived store (ai_answer_engine constants,
closed_world_qa fact ledger, grounded_essay CANDIDATE_FACTS, ResumeParser output, and
configured resume/cover-letter PDFs) is derived from or verified against profile.json
on startup. Any drift fails loudly with ConsistencyError.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_PROFILE_PATH = os.path.join(_REPO_ROOT, "profile.json")


class ConsistencyError(RuntimeError):
    """Raised loudly when any derived fact store drifts from profile.json or active PDFs."""


def load_canonical_profile(profile_path: Optional[str] = None) -> Dict[str, Any]:
    """Load profile.json as the single source of truth."""
    path = profile_path or DEFAULT_PROFILE_PATH
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Canonical profile.json not found: {path}")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ConsistencyError(f"profile.json must be a JSON object: {path}")
    return data


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _month_to_mm(month_name: str) -> str:
    months = {
        "january": "01", "jan": "01",
        "february": "02", "feb": "02",
        "march": "03", "mar": "03",
        "april": "04", "apr": "04",
        "may": "05",
        "june": "06", "jun": "06",
        "july": "07", "jul": "07",
        "august": "08", "aug": "08",
        "september": "09", "sep": "09", "sept": "09",
        "october": "10", "oct": "10",
        "november": "11", "nov": "11",
        "december": "12", "dec": "12",
    }
    return months.get((month_name or "").strip().lower(), "01")


def derive_candidate_constants(profile: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Derive all flat candidate constants deterministically from profile.json.
    Eliminates hand-maintained duplicate constants across modules.
    """
    prof = profile if isinstance(profile, dict) else load_canonical_profile()
    pi = prof.get("personal_info") or {}
    comp = prof.get("compliance_and_eeo") or {}
    eeo = comp.get("eeo") or {}
    salary = prof.get("compensation") or {}
    prefs = prof.get("preferences") or {}
    edu = prof.get("education") or []
    exp = prof.get("experience") or []

    ms = edu[0] if len(edu) > 0 and isinstance(edu[0], dict) else {}
    be = edu[1] if len(edu) > 1 and isinstance(edu[1], dict) else {}
    cur_exp = exp[0] if len(exp) > 0 and isinstance(exp[0], dict) else {}
    prev_exp = exp[1] if len(exp) > 1 and isinstance(exp[1], dict) else {}

    cur_start = f"{_month_to_mm(cur_exp.get('start_month', ''))}/{cur_exp.get('start_year', '')}" if cur_exp.get("start_year") else ""
    cur_end = "Present" if cur_exp.get("is_current", True) else f"{_month_to_mm(cur_exp.get('end_month', ''))}/{cur_exp.get('end_year', '')}"
    prev_start = f"{_month_to_mm(prev_exp.get('start_month', ''))}/{prev_exp.get('start_year', '')}" if prev_exp.get("start_year") else ""
    prev_end = f"{_month_to_mm(prev_exp.get('end_month', ''))}/{prev_exp.get('end_year', '')}" if prev_exp.get("end_year") else ""

    salary_usd = salary.get("salary_usd")
    desired_salary = f"${int(salary_usd):,}" if isinstance(salary_usd, (int, float)) else str(salary.get("annual_salary_expectation") or "$100,000")

    disability_val = str(comp.get("disability_status") or "Prefer not to say").strip()

    return {
        "FULL_NAME": pi.get("full_name", ""),
        "FIRST_NAME": pi.get("first_name", ""),
        "LAST_NAME": pi.get("last_name", ""),
        "PREFERRED_NAME": pi.get("preferred_name") or (pi.get("first_name", "").split()[0] if pi.get("first_name") else "Siddhesh"),
        "EMAIL": pi.get("email", ""),
        "PHONE": pi.get("phone", ""),
        "LINKEDIN_URL": pi.get("linkedin_url") or pi.get("linkedin", ""),
        "GITHUB_URL": pi.get("github_url") or pi.get("github", ""),
        "PORTFOLIO_URL": pi.get("portfolio_url") or pi.get("portfolio", ""),
        "LOCATION": pi.get("location") or pi.get("canonical_location", ""),
        "CITY": pi.get("city", ""),
        "STATE": pi.get("state", ""),
        "COUNTRY": pi.get("country", "United States"),
        "ZIP_CODE": pi.get("postal_code") or pi.get("zip_code", ""),
        "UNIVERSITY": ms.get("school", ""),
        "DEGREE": "Master of Science" if "master" in str(ms.get("degree", "")).lower() else ms.get("degree", ""),
        "MAJOR": ms.get("major") or ms.get("discipline", ""),
        "GPA": str(ms.get("gpa", "")),
        "GRADUATION_DATE": ms.get("end_date", ""),
        "BACHELOR_UNIVERSITY": be.get("school", ""),
        "BACHELOR_DEGREE": "Bachelor of Engineering" if "b.e." in str(be.get("degree", "")).lower() else be.get("degree", ""),
        "BACHELOR_MAJOR": be.get("major") or be.get("discipline", ""),
        "BACHELOR_GPA": str(be.get("gpa", "")),
        "GENDER": comp.get("gender") or eeo.get("gender", "Male"),
        "RACE": comp.get("race_ethnicity") or eeo.get("race_ethnicity", "Asian"),
        "VETERAN_STATUS": comp.get("veteran_status") or eeo.get("veteran_status", "I am not a protected veteran"),
        "DISABILITY_STATUS": disability_val,
        "WORK_AUTHORIZATION": comp.get("authorized_to_work_us", "Yes"),
        "REQUIRES_SPONSORSHIP": comp.get("will_require_sponsorship", "Yes"),
        "CITIZENSHIP": comp.get("citizenship", "India"),
        "IS_US_PERSON": "Yes" if comp.get("is_us_person") is True else "No",
        "US_PERSON_STATUS": comp.get("us_person_status", "No"),
        "SECURITY_CLEARANCE": comp.get("security_clearance", "No"),
        "SECURITY_CLEARANCE_LEVEL": comp.get("security_clearance_level", "N/A"),
        "VISA_STATUS": comp.get("visa_status", "F-1 OPT (STEM Eligible)"),
        "DESIRED_SALARY": desired_salary,
        "CURRENT_COMPANY": prof.get("current_company") or cur_exp.get("company", ""),
        "CURRENT_TITLE": prof.get("current_title") or cur_exp.get("title", ""),
        "CURRENT_LOCATION": pi.get("location") or pi.get("canonical_location", ""),
        "CURRENT_START_DATE": cur_start,
        "CURRENT_END_DATE": cur_end,
        "PREVIOUS_COMPANY": prev_exp.get("company", ""),
        "PREVIOUS_TITLE": prev_exp.get("title", ""),
        "PREVIOUS_LOCATION": prev_exp.get("location", ""),
        "PREVIOUS_START_DATE": prev_start,
        "PREVIOUS_END_DATE": prev_end,
        "NOTICE_PERIOD": prefs.get("notice_period") or prefs.get("start_date", "submit date + 1 month"),
        "HOW_DID_YOU_HEAR": prefs.get("how_did_you_hear", "Company Website"),
        "RESUME_PATH": prof.get("resume_path", ""),
        "COVER_LETTER_PATH": prof.get("cover_letter_path", ""),
        "LICENSES": list(prof.get("licenses") or []),
    }


def verify_startup_consistency(
    profile_path: Optional[str] = None,
    raise_on_mismatch: bool = True,
) -> Dict[str, Any]:
    """
    Compare every derived store against profile.json and active resume/cover-letter PDFs.
    Raises ConsistencyError loudly on any mismatch when raise_on_mismatch=True.
    """
    import config
    import ai_answer_engine
    from app.services.closed_world_qa import build_fact_ledger
    from app.services.grounded_essay import CANDIDATE_FACTS
    from app.services.resume_parser import ResumeParser

    prof = load_canonical_profile(profile_path)
    derived = derive_candidate_constants(prof)
    errors: List[str] = []

    # 1. File existence & path parity + hashes
    try:
        active_resume = config.resolve_resume_path()
    except Exception as e:
        active_resume = ""
        errors.append(f"RESUME_PATH invalid: {e}")

    try:
        active_cover = config.resolve_cover_letter_path()
    except Exception as e:
        active_cover = ""
        errors.append(f"COVER_LETTER_PATH invalid: {e}")

    prof_resume = os.path.expanduser(str(prof.get("resume_path") or "").strip())
    prof_cover = os.path.expanduser(str(prof.get("cover_letter_path") or "").strip())
    if active_resume and prof_resume and os.path.abspath(active_resume) != os.path.abspath(prof_resume):
        errors.append(f"Resume path drift: config={active_resume} vs profile.json={prof_resume}")
    if active_cover and prof_cover and os.path.abspath(active_cover) != os.path.abspath(prof_cover):
        errors.append(f"Cover letter path drift: config={active_cover} vs profile.json={prof_cover}")

    resume_sha = sha256_file(active_resume) if active_resume and os.path.isfile(active_resume) else ""
    cover_sha = sha256_file(active_cover) if active_cover and os.path.isfile(active_cover) else ""

    expected_resume_sha = (prof.get("document_hashes") or {}).get("resume_sha256")
    expected_cover_sha = (prof.get("document_hashes") or {}).get("cover_letter_sha256")
    if expected_resume_sha and resume_sha and resume_sha != expected_resume_sha:
        errors.append(f"Resume SHA-256 mismatch: disk={resume_sha} vs profile.json={expected_resume_sha}")
    if expected_cover_sha and cover_sha and cover_sha != expected_cover_sha:
        errors.append(f"Cover letter SHA-256 mismatch: disk={cover_sha} vs profile.json={expected_cover_sha}")

    # 2. ai_answer_engine constant parity
    for attr in ("CURRENT_COMPANY", "CURRENT_TITLE", "CURRENT_LOCATION", "DESIRED_SALARY", "NOTICE_PERIOD", "DISABILITY_STATUS", "GITHUB_URL"):
        actual = getattr(ai_answer_engine, attr, None)
        expected = derived.get(attr)
        if expected and actual != expected:
            errors.append(f"ai_answer_engine.{attr} drift: actual={actual!r} vs profile.json={expected!r}")

    # 3. closed_world_qa fact ledger parity
    ledger = build_fact_ledger(prof)
    if ledger.get("derived.most_recent_employer") != derived["CURRENT_COMPANY"]:
        errors.append(
            f"closed_world_qa derived.most_recent_employer={ledger.get('derived.most_recent_employer')!r} "
            f"!= profile.current_company={derived['CURRENT_COMPANY']!r}"
        )
    if ledger.get("profile.personal_info.location") != derived["LOCATION"]:
        errors.append(
            f"closed_world_qa location={ledger.get('profile.personal_info.location')!r} != {derived['LOCATION']!r}"
        )

    # 4. CANDIDATE_FACTS parity & stale-marker guard
    facts_blob = "\n".join(str(v.get("text") or "") for v in CANDIDATE_FACTS.values())
    if derived["CURRENT_COMPANY"] and derived["CURRENT_COMPANY"] not in facts_blob:
        errors.append(f"CANDIDATE_FACTS missing current_company {derived['CURRENT_COMPANY']!r}")
    for pat, label in (
        (r"Talviro[^.\n]*Present", "Talviro marked as Present"),
        (r"\b80%", "Stale 80% metric"),
        (r"applies to jobs on my behalf", "Stale auto-apply wording"),
        (r"Redshift and PostgreSQL", "Stale Redshift and PostgreSQL AWS wording"),
    ):
        if re.search(pat, facts_blob, re.IGNORECASE):
            errors.append(f"CANDIDATE_FACTS stale marker detected: {label}")
        if re.search(pat, ai_answer_engine.RESUME_TEXT, re.IGNORECASE):
            errors.append(f"ai_answer_engine.RESUME_TEXT stale marker detected: {label}")

    # 5. ResumeParser employment parity with profile.json
    parsed_current = ""
    if active_resume and os.path.isfile(active_resume):
        parser = ResumeParser()
        parsed = parser.parse_pdf(active_resume)
        if not parsed.get("success"):
            errors.append(f"ResumeParser failed on {active_resume}: {parsed.get('error')}")
        else:
            hist = parser.extract_employment_history(parsed["raw_text"])
            if not hist:
                errors.append("ResumeParser extracted 0 employment history entries")
            else:
                parsed_current = hist[0].get("company", "")
                if parsed_current.lower() != derived["CURRENT_COMPANY"].lower():
                    errors.append(
                        f"ResumeParser top employer={parsed_current!r} != profile.current_company={derived['CURRENT_COMPANY']!r}"
                    )

    report = {
        "ok": len(errors) == 0,
        "errors": errors,
        "resume_path": active_resume,
        "resume_sha256": resume_sha,
        "cover_letter_path": active_cover,
        "cover_letter_sha256": cover_sha,
        "current_company": derived["CURRENT_COMPANY"],
        "parsed_current_company": parsed_current,
        "disability_status": derived["DISABILITY_STATUS"],
    }

    if errors and raise_on_mismatch:
        raise ConsistencyError("Startup consistency check FAILED:\n - " + "\n - ".join(errors))
    return report
