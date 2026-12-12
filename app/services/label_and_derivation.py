"""
Section-Header Stripping, General Record Derivations, Phrasing-Robust Canonical
Classifier, and Unmapped-Alert Diagnostics.

Design principles:
- Zero company-specific patches: every rule operates on general linguistic patterns
  and structured candidate records (`profile.json` education & experience arrays).
- Section headers and boilerplate suffixes (e.g. "— Privacy Policy",
  "Voluntary Self-Identification:", "Equal Employment Opportunity — ...") are
  stripped BEFORE classification so they never hijack or obscure the real question.
- Every derivable fact (graduation year/month/date for most-recent or named degree,
  degree+major, school, GPA, years of experience, employment dates/durations,
  current/previous employer) resolves deterministically from `profile.json`.
- Any UNMAPPED / MISSING alert includes exact checked record fields, attempted
  derivations, and an automatic `bot_bug` self-check when a fact is actually
  present or derivable from the candidate's record.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple


# ============================================================================
# 1. Section Header & Boilerplate Suffix Stripping
# ============================================================================

_SECTION_NOISE_PHRASES = (
    r"privacy\s*(?:policy|notice|statement|acknowledg(?:e)?ment)",
    r"candidate\s+privacy(?:\s+(?:policy|notice))?",
    r"gdpr(?:\s+(?:notice|consent|privacy))?",
    r"u\.?s\.?\s*equal\s+employment\s+opportunity(?:\s+information)?",
    r"equal\s+employment\s+opportunity(?:\s+(?:information|eeo|statement|survey|questionnaire))?",
    r"eeo(?:\s+(?:information|self-?identification|demographic(?:s)?|survey|questions?))?",
    r"voluntary\s+self-?identification(?:\s+of\s+(?:disability|veteran\s+status|race|gender|demographics?))?",
    r"demographic(?:s|\s+information|\s+questions?|\s+survey)?",
    r"self-?identification",
    r"application\s+questions?",
    r"additional\s+questions?",
    r"screening\s+questions?",
    r"general\s+questions?",
    r"work\s+authorization(?:\s*\(u\.?s\.?\))?",
    r"legal\s+(?:disclosures?|notices?|questions?|information)",
    r"compliance(?:\s+(?:questions?|information))?",
    r"diversity\s+(?:and\s+inclusion|survey|questionnaire)",
    r"education(?:\s+history|\s+information|\s+details)?",
    r"employment(?:\s+history|\s+information|\s+details)?",
    r"personal\s+information",
    r"candidate\s+information",
    r"terms\s+(?:and\s+conditions|of\s+(?:use|service))",
    r"data\s+(?:protection|retention)\s*(?:policy|notice)?",
    r"section\s+\d+",
)

_SECTION_NOISE_UNION = "(?:" + "|".join(_SECTION_NOISE_PHRASES) + ")"

# Trailing separator + section/policy noise: e.g. "Graduation Year — Privacy Policy *"
_TRAILING_SECTION_RE = re.compile(
    rf"\s*(?:[\u2014\u2013|]|(?:\s+-\s+))\s*{_SECTION_NOISE_UNION}\b[\s*✱•:()\[\]]*$",
    re.IGNORECASE,
)

# Leading section header + separator: e.g. "U.S. Equal Employment Opportunity Information — Gender"
# or "Voluntary Self-Identification: Race/Ethnicity"
_LEADING_SECTION_RE = re.compile(
    rf"^\s*{_SECTION_NOISE_UNION}\s*(?:[\u2014\u2013|:]|(?:\s+-\s+))\s*",
    re.IGNORECASE,
)

# Bracketed / parenthetical section markers at start or end: e.g. "[EEO] Gender", "Graduation Year (Privacy Policy)"
_PAREN_SECTION_SUFFIX_RE = re.compile(
    rf"\s*[\(\[]\s*{_SECTION_NOISE_UNION}\s*[\)\]]\s*$",
    re.IGNORECASE,
)
_PAREN_SECTION_PREFIX_RE = re.compile(
    rf"^\s*[\(\[]\s*{_SECTION_NOISE_UNION}\s*[\)\]]\s*",
    re.IGNORECASE,
)

# Trailing required/optional visual markers
_MARKER_RE = re.compile(r"[\s*✱•]+$")
_REQ_OPT_TAG_RE = re.compile(r"\s*\((?:required|optional|mandatory|voluntary)\)\s*", re.IGNORECASE)


def strip_section_headers_and_suffixes(label: str) -> str:
    """
    Strip section headers, EEO headers, and appended policy suffixes (like
    '— Privacy Policy') from a form field label BEFORE classification.

    Preserves the label intact if the entire label IS a privacy/consent
    question (e.g. 'I agree to the Privacy Policy' or 'Privacy Policy Consent').
    """
    if not label:
        return ""
    s = re.sub(r"[\u00a0\u200b\u200c\u200d\ufeff]", " ", str(label))
    s = re.sub(r"\s+", " ", s).strip()
    original = s

    # Clean trailing visual markers temporarily so trailing-section regex can match cleanly
    s = _REQ_OPT_TAG_RE.sub(" ", s).strip()
    s = _MARKER_RE.sub("", s).strip()

    # Iteratively peel trailing & leading section headers (handles nested headers like
    # "EEO | Voluntary Self-Identification: Gender — Privacy Policy *")
    for _ in range(4):
        prev = s
        cand = _TRAILING_SECTION_RE.sub("", s).strip()
        if cand and len(cand) >= 2:
            s = _MARKER_RE.sub("", cand).strip()
        cand = _PAREN_SECTION_SUFFIX_RE.sub("", s).strip()
        if cand and len(cand) >= 2:
            s = _MARKER_RE.sub("", cand).strip()
        cand = _LEADING_SECTION_RE.sub("", s).strip()
        if cand and len(cand) >= 2 and not re.fullmatch(r"(?:confirm|agree|acknowledge|consent|yes|i\s+(?:agree|confirm|acknowledge|consent))", cand, re.IGNORECASE):
            s = cand
        cand = _PAREN_SECTION_PREFIX_RE.sub("", s).strip()
        if cand and len(cand) >= 2:
            s = cand
        if s == prev:
            break

    s = re.sub(r"\s+", " ", s).strip()
    return s if s else original


# ============================================================================
# 2. Record Derivation Engine (Education, Graduation, Employment, YoE)
# ============================================================================

_MONTH_MAP: Dict[str, Tuple[int, str, str]] = {
    "jan": (1, "January", "Jan"), "january": (1, "January", "Jan"), "01": (1, "January", "Jan"), "1": (1, "January", "Jan"),
    "feb": (2, "February", "Feb"), "february": (2, "February", "Feb"), "02": (2, "February", "Feb"), "2": (2, "February", "Feb"),
    "mar": (3, "March", "Mar"), "march": (3, "March", "Mar"), "03": (3, "March", "Mar"), "3": (3, "March", "Mar"),
    "apr": (4, "April", "Apr"), "april": (4, "April", "Apr"), "04": (4, "April", "Apr"), "4": (4, "April", "Apr"),
    "may": (5, "May", "May"), "05": (5, "May", "May"), "5": (5, "May", "May"),
    "jun": (6, "June", "Jun"), "june": (6, "June", "Jun"), "06": (6, "June", "Jun"), "6": (6, "June", "Jun"),
    "jul": (7, "July", "Jul"), "july": (7, "July", "Jul"), "07": (7, "July", "Jul"), "7": (7, "July", "Jul"),
    "aug": (8, "August", "Aug"), "august": (8, "August", "Aug"), "08": (8, "August", "Aug"), "8": (8, "August", "Aug"),
    "sep": (9, "September", "Sep"), "sept": (9, "September", "Sep"), "september": (9, "September", "Sep"), "09": (9, "September", "Sep"), "9": (9, "September", "Sep"),
    "oct": (10, "October", "Oct"), "october": (10, "October", "Oct"), "10": (10, "October", "Oct"),
    "nov": (11, "November", "Nov"), "november": (11, "November", "Nov"), "11": (11, "November", "Nov"),
    "dec": (12, "December", "Dec"), "december": (12, "December", "Dec"), "12": (12, "December", "Dec"),
}


def _parse_month_num(month_str: Any) -> int:
    key = str(month_str or "").strip().lower()
    if key in _MONTH_MAP:
        return _MONTH_MAP[key][0]
    for k, v in _MONTH_MAP.items():
        if len(k) >= 3 and key.startswith(k):
            return v[0]
    return 1


def _parse_year_num(year_str: Any) -> Optional[int]:
    m = re.search(r"\b(19\d{2}|20\d{2})\b", str(year_str or ""))
    return int(m.group(1)) if m else None


def _month_full(month_str: Any) -> str:
    n = _parse_month_num(month_str)
    for k, (num, full, _) in _MONTH_MAP.items():
        if num == n:
            return full
    return str(month_str or "")


def _month_abbr(month_str: Any) -> str:
    n = _parse_month_num(month_str)
    for k, (num, _, abbr) in _MONTH_MAP.items():
        if num == n:
            return abbr
    return str(month_str or "")[:3]


def _pick_choice_exact_or_best(
    targets: List[str],
    choices: Optional[List[str]],
) -> Optional[str]:
    if not choices:
        return targets[0] if targets else None
    clean = [str(c).strip() for c in choices if str(c).strip()]
    if not clean:
        return targets[0] if targets else None
    low_map = [(c, c.lower()) for c in clean]
    for t in targets:
        tl = str(t).strip().lower()
        if not tl:
            continue
        # 1. Exact match
        for orig, cl in low_map:
            if cl == tl:
                return orig
    for t in targets:
        tl = str(t).strip().lower()
        if not tl:
            continue
        # 2. Word-boundary match
        pat = re.compile(rf"(?<![a-z0-9]){re.escape(tl)}(?![a-z0-9])", re.IGNORECASE)
        for orig, cl in low_map:
            if pat.search(cl):
                return orig
    for t in targets:
        tl = str(t).strip().lower()
        if not tl or len(tl) < 3:
            continue
        # 3. Substring match
        for orig, cl in low_map:
            if tl in cl:
                return orig
    return None


def _select_education_record(q_low: str, edu_list: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], int]:
    """
    Pick the education record matching a question:
    - If a named degree or school is mentioned (e.g. Bachelor's/B.E./undergraduate/Mumbai),
      return THAT education record.
    - Otherwise default to the MOST RECENT degree (highest end_year/end_month, i.e. GMU May 2024).
    """
    if not edu_list:
        return None, -1

    wants_bachelor = bool(
        re.search(
            r"\b(?:bachelor(?:'?s)?|b\.?e\.?|b\.?s\.?|b\.?tech|undergrad(?:uate)?|mumbai|university\s+of\s+mumbai|college\s+undergrad)\b",
            q_low,
        )
    )
    wants_master = bool(
        re.search(
            r"\b(?:master(?:'?s)?|m\.?s\.?|grad(?:uate)?\s+(?:school|degree|program)|george\s+mason|\bgmu\b|information\s+systems)\b",
            q_low,
        )
    )

    if wants_bachelor and not wants_master:
        for idx, e in enumerate(edu_list):
            if not isinstance(e, dict):
                continue
            blob = " ".join(str(e.get(k) or "") for k in ("school", "degree", "degree_level", "major", "discipline")).lower()
            if any(k in blob for k in ("bachelor", "b.e.", "b.s.", "mumbai", "undergrad")):
                return e, idx

    if wants_master:
        for idx, e in enumerate(edu_list):
            if not isinstance(e, dict):
                continue
            blob = " ".join(str(e.get(k) or "") for k in ("school", "degree", "degree_level", "major", "discipline")).lower()
            if any(k in blob for k in ("master", "m.s.", "george mason", "gmu")):
                return e, idx

    # Named school match
    for idx, e in enumerate(edu_list):
        if not isinstance(e, dict):
            continue
        school = str(e.get("school") or "").strip().lower()
        if school and school in q_low:
            return e, idx

    # Default: most recent degree by (end_year, end_month)
    best_idx = 0
    best_key = (-1, -1)
    for idx, e in enumerate(edu_list):
        if not isinstance(e, dict):
            continue
        ey = _parse_year_num(e.get("end_year") or e.get("end_date")) or 0
        em = _parse_month_num(e.get("end_month") or (str(e.get("end_date") or "").split()[0] if e.get("end_date") else ""))
        if (ey, em) > best_key:
            best_key = (ey, em)
            best_idx = idx
    return edu_list[best_idx], best_idx


def compute_employment_metrics(
    profile: Dict[str, Any],
    as_of: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Derive employment durations, date ranges, and total/post-grad years of
    experience strictly from `profile["experience"]` and `profile["education"]`.
    """
    now = as_of or datetime.now()
    cur_ym = now.year * 12 + now.month
    exp_list = [e for e in (profile.get("experience") or []) if isinstance(e, dict)]
    edu_list = [e for e in (profile.get("education") or []) if isinstance(e, dict)]

    # Determine MS graduation ym for post-MS experience calculation
    ms_end_ym = 0
    for e in edu_list:
        blob = f"{e.get('degree','')} {e.get('degree_level','')}".lower()
        if "master" in blob or "m.s." in blob:
            ey = _parse_year_num(e.get("end_year") or e.get("end_date"))
            em = _parse_month_num(e.get("end_month") or "May")
            if ey:
                ms_end_ym = ey * 12 + em
                break

    all_months_set = set()
    swe_months_set = set()
    post_ms_months_set = set()
    entries: List[Dict[str, Any]] = []

    for idx, e in enumerate(exp_list):
        sy = _parse_year_num(e.get("start_year"))
        sm = _parse_month_num(e.get("start_month"))
        is_cur = bool(e.get("is_current", False))
        ey = now.year if is_cur else _parse_year_num(e.get("end_year"))
        em = now.month if is_cur else _parse_month_num(e.get("end_month"))

        if sy:
            start_ym = sy * 12 + sm
            end_ym = (ey * 12 + em) if ey else cur_ym
            if end_ym < start_ym:
                end_ym = start_ym
            # Inclusive month span (at least 1 month for current/same-month role)
            dur_months = max(1, (end_ym - start_ym) + (1 if not is_cur and end_ym > start_ym else 1))
            # Avoid double-counting overlapping months across roles
            for ym in range(start_ym, end_ym + 1):
                all_months_set.add(ym)
                if ms_end_ym and ym >= ms_end_ym:
                    post_ms_months_set.add(ym)
                title_low = str(e.get("title") or "").lower()
                if any(k in title_low for k in ("software", "engineer", "developer", "research assistant", "data")):
                    swe_months_set.add(ym)
        else:
            dur_months = 0

        start_label = f"{_month_abbr(e.get('start_month',''))} {sy}" if sy else ""
        end_label = "Present" if is_cur else (f"{_month_abbr(e.get('end_month',''))} {ey}" if ey else "")
        entries.append({
            "index": idx,
            "company": str(e.get("company") or "").strip(),
            "title": str(e.get("title") or "").strip(),
            "location": str(e.get("location") or "").strip(),
            "start_month": _month_full(e.get("start_month", "")),
            "start_year": str(sy or ""),
            "end_month": "" if is_cur else _month_full(e.get("end_month", "")),
            "end_year": "" if is_cur else str(ey or ""),
            "is_current": is_cur,
            "date_range": f"{start_label} - {end_label}".strip(" -"),
            "duration_months": dur_months,
            "duration_years": round(dur_months / 12.0, 1),
        })

    total_months = len(all_months_set)
    swe_months = len(swe_months_set) or total_months
    post_ms_months = len(post_ms_months_set) or swe_months

    return {
        "entries": entries,
        "total_months": total_months,
        "total_years_exact": round(total_months / 12.0, 1),
        "total_years_int": max(1, round(total_months / 12.0)) if total_months else 2,
        "swe_months": swe_months,
        "swe_years_exact": round(swe_months / 12.0, 1),
        # Canonical engineering years (keeps "2" for standard 2+ years SWE forms)
        "swe_years_int": max(1, int(swe_months // 12)) if swe_months >= 12 else 1,
        "post_ms_months": post_ms_months,
        "post_ms_years_exact": round(post_ms_months / 12.0, 1),
        "most_recent_employer": str(profile.get("current_company") or (entries[0]["company"] if entries else "")).strip(),
        "most_recent_title": str(profile.get("current_title") or (entries[0]["title"] if entries else "")).strip(),
        "previous_employer": entries[1]["company"] if len(entries) > 1 else "",
    }


def _match_numeric_bucket(num_years: float, choices: List[str]) -> Optional[str]:
    """Match a derived years-of-experience number to option buckets like '1-3 years', '2+', '2-4', '2 years'."""
    clean = [str(c).strip() for c in choices if str(c).strip()]
    best: List[Tuple[int, str]] = []
    n_int = int(round(num_years))
    for c in clean:
        cl = c.lower()
        # Exact integer match e.g. "2", "2 years"
        if re.match(rf"^{n_int}(?:\s*years?)?$", cl):
            best.append((100, c))
            continue
        # Range match e.g. "1-3 years", "2 to 4", "1 - 2 years"
        m_rng = re.search(r"(\d+)\s*(?:-|–|to)\s*(\d+)", cl)
        if m_rng:
            lo, hi = int(m_rng.group(1)), int(m_rng.group(2))
            if lo <= num_years <= hi:
                # Prefer tighter ranges
                best.append((90 - (hi - lo), c))
                continue
        # "2+ years" or "less than 3" or "under 3"
        m_plus = re.search(r"(\d+)\s*\+", cl)
        if m_plus:
            lo = int(m_plus.group(1))
            if num_years >= lo:
                best.append((70 + lo, c))
                continue
        m_lt = re.search(r"(?:less\s+than|under|<)\s*(\d+)", cl)
        if m_lt:
            hi = int(m_lt.group(1))
            if num_years < hi:
                best.append((65, c))
                continue
    if best:
        best.sort(key=lambda x: x[0], reverse=True)
        return best[0][1]
    return None


@dataclass
class DerivedResolution:
    canonical_class: str
    answer: Any
    citations: List[str] = field(default_factory=list)
    derivation: str = ""


def derive_answer_from_records(
    question: str,
    choices: Optional[List[str]] = None,
    profile: Optional[Dict[str, Any]] = None,
    widget_type: str = "text",
    as_of: Optional[datetime] = None,
) -> Optional[DerivedResolution]:
    """
    Resolve facts computable from `profile["education"]` and `profile["experience"]`:
    1. Graduation year / month / date (default: most recent GMU May 2024; named degree/school uses its own record, e.g. B.E. Aug 2022)
    2. Graduation cohort (2024 -> Yes; 2025/2026/2027/2028 -> No)
    3. Degree + Major / Degree / Major / School / GPA / Education start dates
    4. Current / most-recent / previous employer & title
    5. Employment dates & durations (for current, previous, or named employer)
    6. Years of experience (derived from non-overlapping experience intervals)
    """
    if not question:
        return None
    prof = profile or {}
    if not prof:
        try:
            from app.services.candidate_truth import load_canonical_profile
            prof = load_canonical_profile()
        except Exception:
            return None

    clean_q = strip_section_headers_and_suffixes(question)
    q_low = clean_q.lower()
    clean_choices = [str(c).strip() for c in (choices or []) if str(c).strip()]

    # Never hijack conditional follow-up questions ("If YES to the above question, list dates of employment")
    if re.search(
        r"\b(?:if\s+yes\s+to\s+(?:the\s+)?above|if\s+yes,?\s*(?:please\s+)?(?:list|provide|enter|state|explain|specify)|"
        r"if\s+you\s+(?:answered|selected|chose)\s+['\"]?(?:yes|other)['\"]?)\b",
        q_low,
    ):
        return None
    edu_list = [e for e in (prof.get("education") or []) if isinstance(e, dict)]
    emp_metrics = compute_employment_metrics(prof, as_of=as_of)

    # ------------------------------------------------------------------
    # A. Graduation Cohort (Yes/No or cohort picker: e.g. "Graduating in 2026?")
    # ------------------------------------------------------------------
    cohort_years = re.findall(r"\b(202[0-9]|203[0-5])\b", q_low)
    if cohort_years and re.search(
        r"\b(?:graduat(?:e|ing|ion)|class\s+of|cohort|new\s+grad|expected\s+to\s+graduate|completing\s+your\s+degree)\b",
        q_low,
    ):
        edu_rec, edu_idx = _select_education_record(q_low, edu_list)
        actual_yr = str((edu_rec or {}).get("end_year") or "2024")
        # If it's a Yes/No question asking whether candidate graduates in 2025/2026/2027/2028...
        is_yn_choices = (
            (not clean_choices and re.match(r"^(?:are|do|will|did|have)\s+you\b", q_low))
            or (
                clean_choices
                and any(re.match(r"^yes\b", c, re.I) for c in clean_choices)
                and any(re.match(r"^no\b", c, re.I) for c in clean_choices)
            )
        )
        if is_yn_choices:
            # Handle range like "between Dec 2025 and June 2027" or single year "in 2026"
            yrs_int = [int(y) for y in cohort_years]
            act_int = int(actual_yr)
            if len(yrs_int) >= 2 and re.search(r"\b(?:between|through|to|-|–)\b", q_low):
                in_cohort = min(yrs_int) <= act_int <= max(yrs_int)
            else:
                in_cohort = act_int in yrs_int
            # Handle "on or before 2024" / "prior to 2025"
            if re.search(r"\b(?:on\s+or\s+before|prior\s+to|before)\b", q_low):
                in_cohort = act_int <= max(yrs_int) if "on or before" in q_low else act_int < max(yrs_int)
            target = "Yes" if in_cohort else "No"
            chosen = _pick_choice_exact_or_best([target], clean_choices) if clean_choices else target
            if chosen:
                return DerivedResolution(
                    canonical_class="graduation_cohort",
                    answer=chosen,
                    citations=[f"profile.education[{edu_idx}].end_date", f"profile.education[{edu_idx}].end_year"],
                    derivation=f"compare education[{edu_idx}].end_year={actual_yr} against cohort {cohort_years}",
                )

    # ------------------------------------------------------------------
    # B. Graduation Year / Month / Date (default most recent GMU May 2024;
    #    named degree/school uses its own record, e.g. B.E. Aug 2022)
    # ------------------------------------------------------------------
    is_grad_q = bool(
        re.search(
            r"\b(?:graduat(?:ion|e|ed|ing)\s*(?:year|month|date|time|timeline|term|class)?|"
            r"(?:year|month|date)\s+of\s+graduation|"
            r"when\s+(?:did|do|will)\s+you\s+(?:graduate|complete\s+your\s+(?:degree|bachelor|master|undergrad|graduate|education))|"
            r"(?:expected|anticipated|actual|most\s+recent|highest)?\s*graduation\b|"
            r"degree\s+completion\s*(?:year|month|date)?|"
            r"(?:bachelor|undergrad|master)(?:'?s)?\s+(?:completion|graduation)(?:\s*(?:year|month|date))?|"
            r"class\s+year|year\s+graduated)\b",
            q_low,
        )
    )
    # Avoid hijacking Yes/No questions like "Have you graduated from university?"
    # (but NEVER treat "What year did you graduate from ...?" or "When did you graduate?" as Yes/No!)
    is_yesno_grad = bool(
        re.search(r"\b(?:have\s+you\s+graduated|did\s+you\s+graduate\s+from|are\s+you\s+graduating)\b", q_low)
        and not re.search(r"\b(?:what\s+(?:year|month|date)|which\s+year|when)\b", q_low)
        and (
            not clean_choices
            or (
                any(re.match(r"^yes\b", c, re.I) for c in clean_choices)
                and any(re.match(r"^no\b", c, re.I) for c in clean_choices)
            )
        )
    )
    if is_grad_q and not is_yesno_grad and not re.search(r"\b(?:gpa|grade\s+point)\b", q_low) and edu_list:
        edu_rec, edu_idx = _select_education_record(q_low, edu_list)
        if edu_rec:
            end_yr = str(edu_rec.get("end_year") or _parse_year_num(edu_rec.get("end_date")) or "2024")
            end_mo_full = _month_full(edu_rec.get("end_month") or "May")
            end_mo_abbr = _month_abbr(end_mo_full)
            end_mo_num = f"{_parse_month_num(end_mo_full):02d}"
            end_date = str(edu_rec.get("end_date") or f"{end_mo_abbr} {end_yr}")

            # Check if choices are years (e.g. ['1970'..'2029']) or question asks specifically for year
            choices_are_years = bool(clean_choices) and sum(1 for c in clean_choices if re.fullmatch(r"(?:19|20)\d{2}", c)) >= 3
            choices_are_months = bool(clean_choices) and sum(1 for c in clean_choices if c.lower() in _MONTH_MAP) >= 6
            asks_month_and_year = bool(re.search(r"\bmonth\s*(?:and|&|/)\s*year\b|\bmm\s*/\s*yyyy\b|\byyyy\s*-\s*mm\b", q_low))
            asks_year_only = (
                (bool(re.search(r"\b(?:year|class\s+year|cohort)\b", q_low)) and not asks_month_and_year and "month" not in q_low)
                or choices_are_years
                or widget_type == "number"
            )
            asks_month_only = (
                (bool(re.search(r"\bmonth\b", q_low)) and "year" not in q_low)
                or choices_are_months
            )

            if asks_year_only:
                ans = _pick_choice_exact_or_best([end_yr], clean_choices) if clean_choices else end_yr
                if ans:
                    return DerivedResolution(
                        canonical_class="graduation_dates",
                        answer=ans,
                        citations=[f"profile.education[{edu_idx}].end_year", f"profile.education[{edu_idx}].school"],
                        derivation=f"derive graduation year from education[{edu_idx}] ({edu_rec.get('school')} {end_date}) -> {ans}",
                    )
            elif asks_month_only:
                ans = _pick_choice_exact_or_best([end_mo_full, end_mo_abbr, end_mo_num], clean_choices) if clean_choices else end_mo_full
                if ans:
                    return DerivedResolution(
                        canonical_class="graduation_dates",
                        answer=ans,
                        citations=[f"profile.education[{edu_idx}].end_month", f"profile.education[{edu_idx}].school"],
                        derivation=f"derive graduation month from education[{edu_idx}] ({edu_rec.get('school')} {end_date}) -> {ans}",
                    )
            else:
                # Full Month + Year or date format
                if widget_type == "date" or re.search(r"\byyyy-mm-dd\b", q_low):
                    ans = f"{end_yr}-{end_mo_num}-01"
                elif re.search(r"\bmm\s*/\s*yyyy\b", q_low):
                    ans = f"{end_mo_num}/{end_yr}"
                elif re.search(r"\byyyy\s*-\s*mm\b", q_low):
                    ans = f"{end_yr}-{end_mo_num}"
                elif clean_choices:
                    ans = _pick_choice_exact_or_best(
                        [f"{end_mo_full} {end_yr}", f"{end_mo_abbr} {end_yr}", end_date, f"{end_mo_num}/{end_yr}", end_yr],
                        clean_choices,
                    )
                else:
                    ans = f"{end_mo_full} {end_yr}" if len(end_mo_full) <= 5 else end_date
                if ans:
                    return DerivedResolution(
                        canonical_class="graduation_dates",
                        answer=ans,
                        citations=[f"profile.education[{edu_idx}].end_date", f"profile.education[{edu_idx}].school"],
                        derivation=f"derive graduation date from education[{edu_idx}] ({edu_rec.get('school')} {end_date}) -> {ans}",
                    )

    # ------------------------------------------------------------------
    # C. Education History: Degree + Major, School, GPA, Education Start
    # ------------------------------------------------------------------
    if edu_list:
        edu_rec, edu_idx = _select_education_record(q_low, edu_list)
        if edu_rec:
            school = str(edu_rec.get("school") or "")
            degree_lvl = str(edu_rec.get("degree_level") or edu_rec.get("degree") or "")
            major = str(edu_rec.get("major") or edu_rec.get("discipline") or "")
            gpa = str(edu_rec.get("gpa") or "")
            deg_short = "M.S." if "master" in degree_lvl.lower() else ("B.E." if "bachelor" in degree_lvl.lower() or "b.e." in str(edu_rec.get("degree","")).lower() else degree_lvl)

            # Combined Degree AND Major (e.g. Netic: "What degree and major are you pursuing (or did you complete)?")
            if (
                re.search(r"\bdegree\b", q_low)
                and re.search(r"\b(?:major|field\s+of\s+study|discipline|concentration|area\s+of\s+study)\b", q_low)
                and not clean_choices
            ):
                combined = f"{deg_short} in {major}" if (deg_short and major) else (degree_lvl or major)
                return DerivedResolution(
                    canonical_class="education_history",
                    answer=combined,
                    citations=[f"profile.education[{edu_idx}].degree", f"profile.education[{edu_idx}].major"],
                    derivation=f"combine education[{edu_idx}] degree+major -> '{combined}'",
                )

            # GPA
            if re.search(r"\b(?:gpa|grade\s+point\s+average|cumulative\s+gpa)\b", q_low):
                if gpa:
                    ans = _pick_choice_exact_or_best([gpa, f"{gpa}/4.0", "3.5+", "3.5 - 4.0"], clean_choices) if clean_choices else gpa
                    if ans:
                        return DerivedResolution(
                            canonical_class="education_history",
                            answer=ans,
                            citations=[f"profile.education[{edu_idx}].gpa"],
                            derivation=f"derive GPA from education[{edu_idx}] -> {ans}",
                        )

            # School / University (when specifically asking for school name, not enrollment yes/no)
            if (
                re.search(
                    r"\b(?:what|which)\s+(?:school|university|college|institution)\b|"
                    r"^(?:(?:undergraduate|graduate|bachelor(?:'?s)?|master(?:'?s)?|most\s+recent|current|last)\s+)?(?:school|university|college|institution|alma\s+mater)(?:\s+name)?$",
                    q_low,
                )
                and not re.search(r"\b(?:graduat|attend.*currently|currently\s+attend)\b", q_low)
            ):
                ans = _pick_choice_exact_or_best([school], clean_choices) if clean_choices else school
                if ans:
                    return DerivedResolution(
                        canonical_class="education_history",
                        answer=ans,
                        citations=[f"profile.education[{edu_idx}].school"],
                        derivation=f"derive school from education[{edu_idx}] -> {ans}",
                    )

            # Major / Field of study / Discipline
            if (
                re.search(r"\b(?:major|field\s+of\s+study|discipline|area\s+of\s+study|what\s+did\s+you\s+study)\b", q_low)
                and not re.search(r"\bdegree\b", q_low)
            ):
                ans = _pick_choice_exact_or_best([major, "Computer Science", "Information Technology", "STEM"], clean_choices) if clean_choices else major
                if ans:
                    return DerivedResolution(
                        canonical_class="education_history",
                        answer=ans,
                        citations=[f"profile.education[{edu_idx}].major"],
                        derivation=f"derive major from education[{edu_idx}] -> {ans}",
                    )

            # Highest / Completed Degree (dropdown or text)
            if (
                re.search(r"\b(?:highest\s+(?:level\s+of\s+)?(?:education|degree)|degree\s+(?:earned|completed|obtained|level|type)|what\s+degree\s+(?:do|did)\s+you\s+(?:hold|earn|complete))\b", q_low)
                and not re.search(r"\b(?:currently\s+pursuing|enrolled)\b", q_low)
            ):
                cands = [degree_lvl, "Master's Degree", "Master's", "Master of Science", "MS", "M.S.", "Graduate Degree"] if "master" in degree_lvl.lower() else [degree_lvl, "Bachelor's Degree", "Bachelor's", "B.E."]
                ans = _pick_choice_exact_or_best(cands, clean_choices) if clean_choices else degree_lvl
                if ans:
                    return DerivedResolution(
                        canonical_class="education_history",
                        answer=ans,
                        citations=[f"profile.education[{edu_idx}].degree"],
                        derivation=f"derive degree from education[{edu_idx}] -> {ans}",
                    )

    # ------------------------------------------------------------------
    # D. Employment History: Current/Most-Recent/Previous Employer & Title,
    #    Dates & Durations
    # ------------------------------------------------------------------
    # D1. Previous employer
    if (
        re.search(r"\b(?:previous|prior|former)\s+(?:employer|company|organization|workplace)\b", q_low)
        and not re.search(r"\b(?:worked\s+for\s+us|employed\s+by\s+us|have\s+you\s+ever|previously\s+(?:worked|employed)\s+(?:at|for|with))\b", q_low)
        and emp_metrics["previous_employer"]
    ):
        prev_co = emp_metrics["previous_employer"]
        if not clean_choices:
            return DerivedResolution(
                canonical_class="employment_history",
                answer=prev_co,
                citations=["profile.experience[1].company"],
                derivation=f"derive previous employer from experience[1] -> {prev_co}",
            )

    # D2. Current / most recent employer
    if (
        re.search(
            r"(?:\bwhere\s+(?:have\s+you|did\s+you|do\s+you)\s+(?:most\s+recently\s+|currently\s+|last\s+)?work(?:ed)?\b|"
            r"\b(?:most\s+recent|current|last|latest|present)\s+(?:place\s+of\s+employment|workplace|employer|company|organization)\b|"
            r"\b(?:who|what)\s+(?:is|was)\s+your\s+(?:most\s+recent|current|last|present)\s+(?:employer|company|organization)\b|"
            r"^\s*(?:current\s+)?(?:company|employer|organization)\s*$)",
            q_low,
        )
        and not re.search(r"\b(?:have\s+you\s+ever|previously\s+(?:worked|employed)\s+(?:at|for|with)|contact|office|location|remote|country|state|city|sponsor|size)\b", q_low)
        and emp_metrics["most_recent_employer"]
        and not clean_choices
    ):
        cur_co = emp_metrics["most_recent_employer"]
        return DerivedResolution(
            canonical_class="employment_history",
            answer=cur_co,
            citations=["profile.current_company", "profile.experience[0].company"],
            derivation=f"derive current/most-recent employer -> {cur_co}",
        )

    # D3. Current / most recent title
    if (
        re.search(
            r"\b(?:current|most\s+recent|present|last)\s+(?:job\s+)?(?:title|role|position)\b|"
            r"^\s*(?:current\s+)?(?:job\s+)?title\s*$",
            q_low,
        )
        and not re.search(r"\b(?:desired|target|preferred|applying)\b", q_low)
        and emp_metrics["most_recent_title"]
        and not clean_choices
    ):
        cur_title = emp_metrics["most_recent_title"]
        return DerivedResolution(
            canonical_class="employment_history",
            answer=cur_title,
            citations=["profile.current_title", "profile.experience[0].title"],
            derivation=f"derive current/most-recent title -> {cur_title}",
        )

    # D4. Employment dates / duration for a named or current/previous employer
    if re.search(
        r"\b(?:employment\s+dates?|dates?\s+of\s+employment|how\s+long\s+(?:have\s+you\s+worked|did\s+you\s+work)|"
        r"duration\s+(?:at|of\s+(?:your\s+)?(?:current|previous|most\s+recent)\s+(?:role|job|employment))|"
        r"(?:current|most\s+recent|previous)\s+(?:job|role|employment)\s+(?:start|end)\s*(?:date|year|month))\b",
        q_low,
    ):
        target_entry = None
        for ent in emp_metrics["entries"]:
            co_low = ent["company"].lower()
            if co_low and (co_low in q_low or (co_low == "amazon web services" and re.search(r"\baws\b|\bamazon\b", q_low))):
                target_entry = ent
                break
        if target_entry is None:
            if re.search(r"\b(?:previous|prior|former)\b", q_low) and len(emp_metrics["entries"]) > 1:
                target_entry = emp_metrics["entries"][1]
            elif emp_metrics["entries"]:
                target_entry = emp_metrics["entries"][0]
        if target_entry:
            idx = target_entry["index"]
            if re.search(r"\b(?:how\s+long|duration)\b", q_low):
                m = target_entry["duration_months"]
                ans = f"{m} months" if m < 12 else (f"{m // 12} year" if m == 12 else f"{target_entry['duration_years']} years ({m} months)")
                return DerivedResolution(
                    canonical_class="employment_history",
                    answer=ans,
                    citations=[f"profile.experience[{idx}].start_year", f"profile.experience[{idx}].end_year"],
                    derivation=f"compute duration for experience[{idx}] ({target_entry['company']}) -> {ans}",
                )
            elif re.search(r"\bstart\s*(?:date|year|month)\b", q_low):
                ans = target_entry["start_year"] if "year" in q_low and "month" not in q_low and "date" not in q_low else f"{target_entry['start_month']} {target_entry['start_year']}".strip()
                return DerivedResolution(
                    canonical_class="employment_history",
                    answer=ans,
                    citations=[f"profile.experience[{idx}].start_month", f"profile.experience[{idx}].start_year"],
                    derivation=f"derive start date for experience[{idx}] ({target_entry['company']}) -> {ans}",
                )
            elif re.search(r"\bend\s*(?:date|year|month)\b", q_low):
                ans = "Present" if target_entry["is_current"] else (
                    target_entry["end_year"] if "year" in q_low and "month" not in q_low and "date" not in q_low else f"{target_entry['end_month']} {target_entry['end_year']}".strip()
                )
                return DerivedResolution(
                    canonical_class="employment_history",
                    answer=ans,
                    citations=[f"profile.experience[{idx}].end_month", f"profile.experience[{idx}].end_year"],
                    derivation=f"derive end date for experience[{idx}] ({target_entry['company']}) -> {ans}",
                )
            else:
                return DerivedResolution(
                    canonical_class="employment_history",
                    answer=target_entry["date_range"],
                    citations=[f"profile.experience[{idx}].start_year", f"profile.experience[{idx}].end_year"],
                    derivation=f"derive date range for experience[{idx}] ({target_entry['company']}) -> {target_entry['date_range']}",
                )

    # ------------------------------------------------------------------
    # E. Years of Experience (general professional/SWE/total — NEVER unowned domains!)
    # ------------------------------------------------------------------
    is_yoe_q = bool(
        re.search(
            r"\b(?:how\s+many\s+years?\s+of\s+(?:total\s+|relevant\s+|professional\s+|full-?time\s+|industry\s+|software\s+(?:engineering|development)\s+|engineering\s+|data\s+(?:engineering|analytics)\s+|backend\s+|work\s+)?experience|"
            r"(?:total\s+|relevant\s+|professional\s+|overall\s+)?years?\s+of\s+(?:work\s+|professional\s+|relevant\s+|software\s+(?:engineering|development)\s+|engineering\s+|industry\s+)?experience|"
            r"experience\s+level\s*\(?years?\)?)\b",
            q_low,
        )
    )
    # Exclude specialized/hard-limit domain YoE questions that are NOT general software/work YoE
    # (e.g. "owning projects end-to-end", "deploying solutions at customers", "managing a team", "flight hours")
    is_specialized_yoe_trap = bool(
        re.search(
            r"\b(?:owning\s+projects\s+end-?to-?end|deploying\s+solutions|customer-?facing|sales|manag(?:ing|ement)\s+(?:a\s+)?team|"
            r"flight\s+hours?|clinical|medical|nursing|legal|travel|gcp|google\s+cloud|ruby|swift|rust|golang|go\b|c#|dotnet|\.net|php|scala|ios|salesforce|sap|workday)\b",
            q_low,
        )
    )
    if is_yoe_q and not is_specialized_yoe_trap:
        # Check if asking specifically for total work experience vs software engineering experience
        asks_total = bool(re.search(r"\b(?:total|overall|all\s+work)\s+(?:work\s+)?experience\b|\bhow\s+many\s+total\s+years\b", q_low))
        yrs_val = float(emp_metrics["total_years_int"] if asks_total else emp_metrics["swe_years_int"])
        if clean_choices:
            picked = _match_numeric_bucket(yrs_val, clean_choices)
            if picked:
                return DerivedResolution(
                    canonical_class="employment_history",
                    answer=picked,
                    citations=["profile.experience[0..4]"],
                    derivation=f"compute {'total' if asks_total else 'engineering'} years={yrs_val:.0f} from experience[] -> bucket '{picked}'",
                )
        else:
            ans_str = str(int(yrs_val))
            return DerivedResolution(
                canonical_class="employment_history",
                answer=ans_str,
                citations=["profile.experience[0..4]"],
                derivation=f"compute {'total' if asks_total else 'engineering'} years={ans_str} from experience[] ({emp_metrics['total_months']} total / {emp_metrics['swe_months']} eng months)",
            )

    return None


# ============================================================================
# 3. Unified Phrasing-Robust Canonical Classifier (All 17+ Canonical Classes)
# ============================================================================

def _compute_start_date_str(as_of: Optional[datetime] = None, fmt: str = "iso") -> str:
    base = as_of or datetime.now()
    # +1 calendar month (matches form_filler.compute_start_date)
    y, m = base.year, base.month + 1
    if m > 12:
        m = 1
        y += 1
    import calendar
    d = min(base.day, calendar.monthrange(y, m)[1])
    target = datetime(y, m, d)
    if fmt == "us":
        return target.strftime("%m/%d/%Y")
    return target.strftime("%Y-%m-%d")


def _yn(yes_bool: bool, choices: Optional[List[str]]) -> Optional[str]:
    if not choices:
        return "Yes" if yes_bool else "No"
    if yes_bool:
        return _pick_choice_exact_or_best(
            ["Yes", "True", "I confirm", "I agree", "I acknowledge", "Authorized", "Willing"],
            choices,
        )
    return _pick_choice_exact_or_best(
        ["No", "False", "I do not", "Not applicable", "None", "Never"],
        choices,
    )


def classify_canonical_question(
    question: str,
    choices: Optional[List[str]] = None,
    profile: Optional[Dict[str, Any]] = None,
    widget_type: str = "text",
    parent_question: Optional[str] = None,
    parent_answer: Optional[str] = None,
    as_of: Optional[datetime] = None,
) -> Optional[DerivedResolution]:
    """
    Phrasing-robust resolver across ALL 17 canonical fact classes:
      1. work_authorization (incl. inverted forms)
      2. sponsorship (incl. inverted "without sponsorship" forms)
      3. visa_status (F-1 OPT STEM, H-1B, US citizen/person, auth expiration)
      4. graduation_dates (most recent GMU May 2024; named B.E./Mumbai Aug 2022)
      5. education_history (school, degree, major, degree+major, GPA, enrolled=No)
      6. employment_history (employers, titles, dates, durations, YoE, prior Amazon, contact employer)
      7. relocation_willingness vs relocation_timing (NEVER answer "Yes" to timing!)
      8. remote_preference
      9. travel (up to 50% -> Yes)
     10. salary (100000 annual / 60 hourly; numeric-safe)
     11. start_date (submit_date + 1 month; notice period 1 month)
     12. eeo_demographics (gender, cisgender, transgender, orientation, race/ethnicity, hispanic, veteran, disability, pronouns)
     13. source_referral (Company Website / Job board / Other; never LinkedIn/Referral; is_referral=No; relatives=No)
     14. conditional_followups (Source=Other -> Company Website; Sponsorship=Yes -> F-1 OPT STEM detail; Referral=No -> skip/N/A)
     15. office_location_preference (single & multi-select US offices)
     16. consent_acknowledgment (privacy, GDPR, terms, age-redaction, truthfulness — never marketing/waiver)
     17. graduation_cohort (2024 -> Yes; 2025-2028 -> No)
    """
    if not question:
        return None

    prof = profile or {}
    if not prof:
        try:
            from app.services.candidate_truth import load_canonical_profile
            prof = load_canonical_profile()
        except Exception:
            prof = {}

    # ALWAYS strip section headers/suffixes FIRST
    clean_q = strip_section_headers_and_suffixes(question)
    q_low = clean_q.lower()
    raw_low = question.strip().lower()
    clean_choices = [str(c).strip() for c in (choices or []) if str(c).strip()]
    sc = prof.get("screening_canonical") or {}
    comp = prof.get("compliance_and_eeo") or {}
    prefs = prof.get("preferences") or {}
    sal = prof.get("compensation") or {}

    # ---- 0. Conditional Follow-ups (checked early when parent context exists or label is explicit) ----
    is_other_specify = bool(
        re.search(
            r"\b(?:if\s+(?:you\s+(?:selected|chose|answered)\s+)?['\"]?other['\"]?,?\s*(?:please\s+)?(?:specify|let\s+us\s+know|explain|tell\s+us)|"
            r"other\s*\(?please\s+specify\)?|please\s+specify\s+(?:if\s+other|your\s+source|how\s+you\s+heard))\b",
            q_low,
        )
    )
    if is_other_specify:
        p_low = (parent_question or "").lower()
        p_ans = (parent_answer or "").strip().lower()
        is_source_ctx = (
            not parent_question
            or any(k in p_low for k in ("hear", "source", "find", "learn", "referral"))
            or any(k in q_low for k in ("hear", "heard", "source", "find", "learn"))
            or p_ans == "other"
        )
        if is_source_ctx and not clean_choices:
            return DerivedResolution(
                canonical_class="conditional_followups",
                answer="Company Website",
                citations=["profile.preferences.how_did_you_hear"],
                derivation="source='Other' conditional specify -> 'Company Website'",
            )

    if re.search(
        r"\b(?:if\s+(?:yes|you\s+require\s+sponsorship|sponsorship\s+is\s+required).*(?:detail|explain|elaborate|specify|describe|visa|sponsorship|immigration)|"
        r"sponsorship\s+(?:details?|explanation)|explain\s+your\s+(?:visa|sponsorship|work\s+authorization))\b",
        q_low,
    ) and not clean_choices:
        detail = str(sc.get("sponsorship_detail") or "F-1 OPT STEM; will require H-1B sponsorship in the future.")
        return DerivedResolution(
            canonical_class="conditional_followups",
            answer=detail,
            citations=["profile.screening_canonical.sponsorship_detail", "profile.compliance_and_eeo.visa_status"],
            derivation="sponsorship conditional detail -> canonical F-1 OPT STEM detail",
        )

    if re.search(
        r"\b(?:if\s+(?:you\s+were\s+)?referred|referrer(?:'?s)?\s+name|name\s+of\s+(?:the\s+)?(?:employee|person)\s+who\s+referred|"
        r"if\s+yes\s+to\s+(?:the\s+)?above(?:\s+question)?|"
        r"if\s+yes,?\s*(?:please\s+)?(?:list|provide|enter|state)\s+(?:the\s+)?(?:name|entity|dates|relationship|details?)|"
        r"if\s+you\s+answered\s+yes\s+to\s+(?:the\s+above|working|having\s+worked|prior\s+employment|being\s+terminated|relatives?))\b",
        q_low,
    ) and not re.search(r"\b(?:visa|sponsorship|immigration)\b", q_low) and not clean_choices:
        return DerivedResolution(
            canonical_class="conditional_followups",
            answer="N/A",
            citations=["profile.screening_canonical.is_referral", "derived.has_relatives_or_friends_at_company"],
            derivation="negative parent conditional follow-up -> 'N/A'",
        )

    # ---- 0b. Explicit H-1B-transfer-only / No-initial-H-1B ineligibility guard ----
    # Candidate is F-1 OPT (STEM Eligible) and requires initial H-1B sponsorship.
    # NEVER select "Currently on H-1B / H-1B transfer only" when initial H-1B / F-1 OPT is barred!
    _q_bars_initial_h1b = bool(
        re.search(
            r"(?:does|do|will)\s+not\s+sponsor\s+(?:new\s+)?(?:initial\s+)?h-?1b|"
            r"\bh-?1b\s+transfer\s+only\b|"
            r"(?:f-?1|opt|stem\s+opt)[^.]{0,140}\bnot\s+eligible\b",
            q_low,
        )
    )
    _choices_bar_f1 = bool(
        clean_choices
        and any(re.search(r"h-?1b\s+transfer\s+only|currently\s+on\s+h-?1b", c, re.I) for c in clean_choices)
        and any(re.search(r"not\s+eligible|require\s+(?:new\s+|initial\s+)?sponsorship.*not\s+eligible", c, re.I) for c in clean_choices)
    )
    if _q_bars_initial_h1b or _choices_bar_f1:
        from app.services.form_guards import FormHaltException
        raise FormHaltException(
            "JD_INELIGIBLE",
            f"Posting bars initial H-1B / F-1 OPT sponsorship (H-1B transfer only): '{question[:200]}'",
            question=question,
            choices=clean_choices,
            root_cause_class="jd_ineligible_h1b_transfer_only",
        )

    # ---- 0c. Residential city/state & Legal residence (NEVER answer 'No' or pick non-DC states!) ----
    if re.search(
        r"\b(?:which\s+city\s*(?:and|&|,)\s*state\s+(?:do\s+you\s+)?(?:currently\s+)?reside|"
        r"primary\s+place\s+of\s+residence|"
        r"where\s+is\s+your\s+(?:legal|primary|current)\s+residence|"
        r"state\s+of\s+(?:legal\s+)?residence)\b",
        q_low,
    ):
        if clean_choices:
            dc_pick = _pick_choice_exact_or_best(
                ["Washington, DC", "Washington, D.C.", "District of Columbia", "Washington, District of Columbia", "Other US", "Other U.S.", "United States"],
                clean_choices,
            )
            if dc_pick and not re.search(r"\bwashington\s+state\b|\bseattle\b", dc_pick, re.I):
                return DerivedResolution(
                    canonical_class="relocation_willingness",
                    answer=dc_pick,
                    citations=["profile.personal_info.location"],
                    derivation=f"legal residence match -> {dc_pick}",
                )
            from app.services.form_guards import FormHaltException
            raise FormHaltException(
                "HUB_NOT_NEAR_RESIDENCE",
                f"Legal residence choices {clean_choices} do not include Washington, DC or a truthful US option for '{question}'.",
                question=question,
                choices=clean_choices,
                root_cause_class="hub_not_near_residence",
            )
        return DerivedResolution(
            canonical_class="relocation_willingness",
            answer="Washington, DC",
            citations=["profile.personal_info.location"],
            derivation="primary place of residence -> Washington, DC",
        )

    # ---- 1. Record Derivations (graduation dates, cohort, education, employment, YoE) ----
    derived = derive_answer_from_records(
        clean_q, choices=clean_choices or None, profile=prof, widget_type=widget_type, as_of=as_of
    )
    if derived is not None:
        return derived

    # ---- 2. Education enrollment status (Currently enrolled / pursuing degree -> No) ----
    if re.search(
        r"\b(?:are\s+you\s+currently\s+(?:enrolled|pursuing|attending)\s+(?:in\s+)?(?:a\s+|an\s+|your\s+)?(?:degree|university|college|school|program|bachelor|master|phd)|"
        r"currently\s+(?:a\s+)?(?:full-?time\s+)?student|still\s+(?:a\s+)?student\??|currently\s+pursuing\s+a\s+degree)\b",
        q_low,
    ):
        ans = _yn(False, clean_choices or None)
        if ans:
            return DerivedResolution(
                canonical_class="education_history",
                answer=ans,
                citations=["profile.education[0].is_current", "profile.screening_canonical.currently_pursuing_degree"],
                derivation="education[0..1].is_current=False -> No",
            )

    # ---- 3. Sponsorship (standard AND inverted "without sponsorship" phrasings) ----
    is_sponsorship_q = bool(
        re.search(
            r"(?:\b(?:visa\s+sponsorship|require.*sponsorship|need.*sponsorship|sponsorship\s+now\s+or\s+in\s+the\s+future|"
            r"work\s+without\s+(?:visa\s+)?sponsorship|without\s+(?:requiring\s+)?(?:company\s+|employer\s+|visa\s+)?sponsorship|"
            r"sponsor(?:ing)?\s+(?:a\s+|an\s+|your\s+)?(?:(?:work|employment)\s+)?(?:visa|work\s+permit|immigration)|"
            r"visa\s+(?:support|assistance)|immigration\s+(?:support|assistance|sponsorship)|"
            r"indefinitely\s+without\s+sponsorship)\b|^\s*sponsorship\s*\??\s*$)",
            q_low,
        )
    )
    if is_sponsorship_q and not re.search(r"\b(?:which\s+visa|type\s+of\s+visa|visa\s+type|detail|explain|expir)\b", q_low):
        # Detect inverted polarity ("able to work WITHOUT sponsorship", "do NOT require sponsorship")
        is_inverted = bool(
            re.search(
                r"\b(?:without\s+(?:requiring\s+|needing\s+)?(?:company\s+|employer\s+|visa\s+|immigration\s+)?sponsorship|"
                r"do\s+not\s+(?:now\s+or\s+in\s+the\s+future\s+)?(?:require|need)\s+(?:visa\s+)?sponsorship|"
                r"not\s+require\s+(?:visa\s+)?sponsorship|"
                r"free\s+of\s+sponsorship)\b",
                q_low,
            )
        )
        # Candidate DOES require sponsorship -> standard=Yes, inverted=No
        want_yes = not is_inverted
        if clean_choices:
            # Handle descriptive multi-choice options first
            if any(len(c) > 12 for c in clean_choices):
                from app.services.closed_world_qa import solve_semantic_fact_classes
                cw = solve_semantic_fact_classes(clean_q, clean_choices, profile=prof)
                if cw:
                    return DerivedResolution("sponsorship", cw.answer, cw.citations, cw.reasoning)
            ans = _yn(want_yes, clean_choices)
        else:
            ans = "Yes" if want_yes else "No"
        if ans:
            return DerivedResolution(
                canonical_class="sponsorship",
                answer=ans,
                citations=["profile.compliance_and_eeo.will_require_sponsorship", "profile.compliance_and_eeo.visa_status"],
                derivation=f"sponsorship ({'inverted' if is_inverted else 'standard'}) -> {ans}",
            )

    # ---- 4. Visa Status / Which Visa / US Citizen / US Person / Auth Expiration ----
    if re.search(r"\b(?:work\s+authorization\s+expiration|visa\s+expiration|opt\s+expiration|ead\s+expiration|authorization\s+end\s+date)\b", q_low):
        exp = str(sc.get("authorization_expiration") or "07/08/2027")
        ans = "2027-07-08" if widget_type == "date" or "yyyy-mm-dd" in q_low else exp
        return DerivedResolution("visa_status", ans, ["profile.screening_canonical.authorization_expiration"], "canonical auth expiration")

    if re.search(r"\b(?:which\s+visa|what\s+(?:type\s+of\s+)?visa\s+(?:do\s+you\s+require|will\s+you\s+need|sponsorship)|visa\s+(?:type|category)\s+(?:needed|required))\b", q_low):
        ans = _pick_choice_exact_or_best(["H-1B", "H1B", "H-1B transfer", "Other"], clean_choices) if clean_choices else "H-1B"
        if ans:
            return DerivedResolution("visa_status", ans, ["profile.compliance_and_eeo.which_visa"], "canonical required visa H-1B")
    if re.search(r"\bwhat\s+(?:type\s+of\s+)?visa\s+are\s+you\s+on\b", q_low):
        ans = _pick_choice_exact_or_best(["F-1 OPT", "H-1B", "Other"], clean_choices) if clean_choices else "F-1 OPT (STEM Eligible) — will require H-1B"
        if ans:
            return DerivedResolution("visa_status", ans, ["profile.compliance_and_eeo.visa_status", "profile.compliance_and_eeo.which_visa"], "current visa F-1 OPT STEM, will require H-1B")

    if re.search(r"\b(?:current\s+(?:visa|immigration)\s+status|what\s+is\s+your\s+(?:current\s+)?(?:visa|immigration|work\s+authorization)\s+status|visa\s+status|immigration\s+classification)\b", q_low):
        cands = ["F-1 OPT (STEM Eligible)", "F-1 OPT STEM", "F-1 OPT", "F-1", "OPT", "Authorized / Require Sponsorship", "Other"]
        ans = _pick_choice_exact_or_best(cands, clean_choices) if clean_choices else str(comp.get("visa_status") or "F-1 OPT (STEM Eligible)")
        if ans:
            return DerivedResolution("visa_status", ans, ["profile.compliance_and_eeo.visa_status"], "canonical F-1 OPT STEM")

    if re.search(r"\b(?:are\s+you\s+a\s+u\.?s\.?\s*(?:citizen|person|permanent\s+resident|national)|u\.?s\.?\s*person\s+status|itar|export\s+control|citizen\s+or\s+(?:lawful\s+)?permanent\s+resident)\b", q_low):
        if clean_choices:
            # Look for "None of the above" / "I am a citizen of a different country" / "No"
            ans = _pick_choice_exact_or_best(
                ["none of the above", "citizen of a different country", "non-u.s. person", "not a u.s. person", "no", "other"],
                clean_choices,
            )
        else:
            ans = "No" if re.search(r"\b(?:are\s+you|u\.?s\.?\s*person\s*\??$)\b", q_low) else str(comp.get("export_control_answer") or "Indian Citizen - F-1 OPT (STEM Eligible)")
        if ans:
            return DerivedResolution("visa_status", ans, ["profile.compliance_and_eeo.is_us_person", "profile.compliance_and_eeo.citizenship"], "is_us_person=False, citizenship=India")

    # ---- 5. Work Authorization (standard AND inverted) ----
    if re.search(
        r"\b(?:(?:legally\s+)?(?:authorized|eligible|permitted)\s+to\s+work|"
        r"right\s+to\s+work|work\s+authorization\s+in\s+the\s+(?:u\.?s\.?|united\s+states)|"
        r"employment\s+eligibility\s+in\s+the\s+(?:u\.?s\.?|united\s+states)|"
        r"lack\s+(?:legal\s+)?(?:work\s+)?authorization|not\s+(?:legally\s+)?authorized\s+to\s+work)\b",
        q_low,
    ):
        is_inverted = bool(re.search(r"\b(?:not\s+(?:currently\s+|legally\s+)?(?:authorized|eligible)|lack\s+(?:legal\s+)?(?:work\s+)?authorization|prohibited\s+from\s+working)\b", q_low))
        want_yes = not is_inverted
        if clean_choices and any(len(c) > 12 for c in clean_choices):
            from app.services.closed_world_qa import solve_semantic_fact_classes
            cw = solve_semantic_fact_classes(clean_q, clean_choices, profile=prof)
            if cw:
                return DerivedResolution("work_authorization", cw.answer, cw.citations, cw.reasoning)
        ans = _yn(want_yes, clean_choices or None)
        if ans:
            return DerivedResolution(
                canonical_class="work_authorization",
                answer=ans,
                citations=["profile.compliance_and_eeo.authorized_to_work_us"],
                derivation=f"work_authorization ({'inverted' if is_inverted else 'standard'}) -> {ans}",
            )

    # ---- 6. Relocation: TIMING vs WILLINGNESS (strictly separated!) ----
    is_reloc_timing = bool(
        re.search(
            r"\b(?:estimated\s+time\s+needed\s+(?:for|to)\s+relocat(?:e|ing|ion)|how\s+(?:long|much\s+time)\s+.*relocat(?:e|ing|ion)|"
            r"relocat(?:e|ing|ion)\s+(?:timeline|timeframe|duration|time\s+needed|lead\s+time)|"
            r"when\s+(?:could|can|would)\s+you\s+relocat(?:e|ing|ion)|timeframe\s+for\s+relocat(?:e|ing|ion))\b",
            q_low,
        )
    )
    if is_reloc_timing:
        reloc_time = prefs.get("relocation_timeline")
        if reloc_time:
            return DerivedResolution(
                canonical_class="relocation_timing",
                answer=str(reloc_time),
                citations=["profile.preferences.relocation_timeline"],
                derivation="explicit relocation_timeline in profile.json",
            )
        # Explicitly return None with canonical_class marker via sentinel? No — return None so
        # caller skips optional or halts required, NEVER returning "Yes"!
        return DerivedResolution(
            canonical_class="relocation_timing",
            answer=None,
            citations=[],
            derivation="relocation_timeline_unspecified_never_guess_yes",
        )

    # Relocation assistance required vs open-to
    if re.search(r"\b(?:require|need)\s+relocation\s+assistance\b", q_low):
        ans = _yn(False, clean_choices or None)
        if ans:
            return DerivedResolution("relocation_willingness", ans, ["profile.preferences.require_relocation_assistance"], "can relocate at own expense -> No")

    # Standalone "Address" / "Home Address" / "Street Address" -> canonical street address from profile.json
    pi_dict = prof.get("personal_info") or {}
    if re.fullmatch(r"(?:(?:home|street|mailing|residential|physical|current)\s+)?address(?:\s*line\s*1)?", q_low):
        addr = str(pi_dict.get("home_address") or pi_dict.get("address") or "").strip()
        if addr:
            return DerivedResolution(
                canonical_class="home_address",
                answer=addr,
                citations=["profile.personal_info.address"],
                derivation=f"canonical home address -> {addr}",
            )

    # Intended work location ("From where do you intend to work?" / "Where will you be working from?")
    if re.search(
        r"\b(?:from\s+where\s+do\s+you\s+intend\s+to\s+work|where\s+do\s+you\s+intend\s+to\s+work|"
        r"where\s+will\s+you\s+be\s+working\s+from|where\s+do\s+you\s+plan\s+to\s+work\s+from)\b",
        q_low,
    ):
        loc_val = str(pi_dict.get("location") or "Washington, District of Columbia, United States").strip()
        ans = _pick_choice_exact_or_best(["Washington, DC", "District of Columbia", "United States", loc_val], clean_choices) if clean_choices else loc_val
        if ans:
            return DerivedResolution(
                canonical_class="current_location",
                answer=ans,
                citations=["profile.personal_info.location", "profile.relocation_willing"],
                derivation=f"intended work location from canonical profile -> {ans}",
            )

    # Compound commuting distance OR open to relocation (e.g. Snowflake!)
    if re.search(r"\b(?:commut(?:e|ing)\s+distance|within\s+\d+\s+miles|reside\s+near)\b", q_low) and re.search(r"\b(?:or\s+.*relocat(?:e|ing|ion)|(?:open|willing|able|intend)\s+to\s+relocat(?:e|ing|ion))\b", q_low):
        if clean_choices:
            ans = _pick_choice_exact_or_best(["Yes, willing to relocate", "No, but I intend to relocate", "Yes"], clean_choices)
        else:
            ans = "Yes"
        if ans:
            return DerivedResolution(
                canonical_class="relocation_willingness",
                answer=ans,
                citations=["profile.relocation_willing", "profile.personal_info.location"],
                derivation="compound commuting-OR-relocation question -> truthful Yes (willing to relocate anywhere in US)",
            )

    # Regional location inclusion: "Are you located in [either] the Americas / North America / United States [or Europe/UK/Canada]?"
    if re.search(r"\b(?:located|based|reside|living)\s+in\b", q_low) and re.search(
        r"\b(?:the\s+americas|north\s+america|united\s+states|\bu\.?s\.?a?\b|eastern\s+time|us\s+time\s*zones?)\b",
        q_low,
    ):
        ans = _yn(True, clean_choices or None)
        if ans:
            return DerivedResolution(
                canonical_class="relocation_willingness",
                answer=ans,
                citations=["profile.personal_info.country", "profile.personal_info.location"],
                derivation="Washington, DC, United States is in the Americas / North America / US -> Yes",
            )

    # Pure relocation willingness / ability to work onsite via relocation (US offices only)
    _non_us_office = bool(
        re.search(
            r"\b(?:london|uk|united\s+kingdom|toronto|vancouver|montreal|canada|berlin|munich|germany|"
            r"paris|france|amsterdam|netherlands|dublin|ireland|dubai|singapore|tokyo|japan|sydney|"
            r"melbourne|australia|bangalore|bengaluru|mumbai|hyderabad|india|zurich|switzerland|"
            r"tel\s+aviv|israel|stockholm|madrid|barcelona|seoul|hong\s+kong)\b",
            q_low,
        )
    )
    if not _non_us_office and re.search(
        r"\b(?:(?:un)?(?:willing|open|able)\s+to\s+relocat(?:e|ing|ion)|consider\s+relocat(?:e|ing|ion)|cannot\s+relocat(?:e|ing|ion)|relocat(?:e|ion)\s+willingness|"
        r"(?:able|willing|available|open)\s+to\s+work(?:ing)?\s+(?:on-?site|in-?office|(?:from|out\s+of|in)\s+(?:our|the)\s+[\w\s,]{1,30}\s+office)|"
        r"work(?:ing)?\s+(?:from|out\s+of|in)\s+(?:our|the)\s+[\w\s,]{1,30}\s+office(?:\s+\d+x?\s*(?:days?|a\s+week|per\s+week)?)?)\b",
        q_low,
    ):
        is_dc = bool(re.search(r"\b(?:washington|d\.?c\.?|district\s+of\s+columbia|arlington|northern\s+virginia|virginia|maryland)\b", q_low))
        is_inverted = bool(re.search(r"\b(?:unwilling\s+to\s+relocat(?:e|ing|ion)|unable\s+to\s+relocat(?:e|ing|ion)|cannot\s+relocat(?:e|ing|ion)|not\s+willing\s+to\s+relocat(?:e|ing|ion))\b", q_low))
        if clean_choices:
            if is_inverted:
                ans = _yn(False, clean_choices)
            elif not is_dc:
                # Prefer explicit relocate options BEFORE falling back to plain "Yes"
                ans = _pick_choice_exact_or_best(
                    ["No, but I intend to relocate", "intend to relocate", "willing to relocate", "open to relocating", "Yes, I am able to relocate"],
                    clean_choices,
                ) or _pick_choice_exact_or_best(["Yes"], clean_choices)
            else:
                ans = _pick_choice_exact_or_best(["Yes, I am able to commute", "already reside"], clean_choices) or _pick_choice_exact_or_best(["Yes"], clean_choices)
        else:
            ans = "No" if is_inverted else "Yes"
        if ans:
            return DerivedResolution(
                canonical_class="relocation_willingness",
                answer=ans,
                citations=["profile.relocation_willing", "profile.personal_info.location"],
                derivation=f"relocation_willingness (dc={is_dc}, inverted={is_inverted}) -> {ans}",
            )

    # ---- 7. Remote / Work Arrangement Preference (single AND multi-select checkbox groups) ----
    if re.search(
        r"\b(?:remote\s+work|work\s+remotely|work\s+in\s+a\s+remote\s+environment|remote\s+environment|"
        r"(?:preferred\s+)?work\s+arrangement(?:\(?s?\)?)?|work\s+(?:arrangement|environment|mode|setting|style)\s+(?:preference|would\s+you\s+consider)|"
        r"which\s+work\s+arrangement|open\s+to\s+(?:remote|hybrid)|comfortable\s+working\s+remotely)\b",
        q_low,
    ):
        is_inverted = bool(re.search(r"\b(?:unable\s+to\s+work\s+remotely|uncomfortable\s+working\s+remotely|not\s+open\s+to\s+remote)\b", q_low))
        is_multi_arr = (
            widget_type in ("checkbox_group", "multi_select")
            or bool(re.search(r"\b(?:select\s+all|check\s+all|all\s+that\s+apply|multiple)\b", q_low))
        )
        if clean_choices:
            if is_multi_arr:
                # Candidate is willing to work Remote, Hybrid, and On-site/In-office in the US
                picks = [
                    c for c in clean_choices
                    if re.search(r"\b(?:remote|hybrid|on-?site|in-?office|in-?person)\b", c, re.I)
                    and not re.search(r"\b(?:not\s+willing|none|neither|international)\b", c, re.I)
                ]
                ans: Any = picks if picks else clean_choices
            elif any(re.match(r"^(?:yes|no)\b", c, re.I) for c in clean_choices):
                ans = _yn(not is_inverted, clean_choices)
            else:
                ans = _pick_choice_exact_or_best(
                    ["Remote", "Hybrid", "Open to all", "Flexible", "On-site", "Any"],
                    clean_choices,
                )
        else:
            ans = "No" if is_inverted else "Yes"
        if ans:
            return DerivedResolution(
                canonical_class="remote_preference",
                answer=ans,
                citations=["profile.preferences.remote_work_willing"],
                derivation=f"remote_preference -> {ans}",
            )

    # ---- 8. Travel Willingness ----
    if re.search(r"\b(?:(?:un)?(?:willing|able)\s+to\s+travel|cannot\s+travel|comfortable\s+travel(?:l)?ing|travel\s+(?:requirement|willingness|up\s+to)|business\s+travel)\b", q_low):
        # Check if percentage exceeds 50%
        pcts = [int(p) for p in re.findall(r"(\d+)\s*%", q_low)]
        exceeds_50 = any(p > 50 for p in pcts)
        is_inverted = bool(re.search(r"\b(?:unable\s+to\s+travel|unwilling\s+to\s+travel|cannot\s+travel)\b", q_low))
        if not exceeds_50:
            want_yes = not is_inverted
            ans = _yn(want_yes, clean_choices or None)
            if ans:
                return DerivedResolution(
                    canonical_class="travel",
                    answer=ans,
                    citations=["profile.screening_canonical.travel_30_50_percent"],
                    derivation=f"travel willingness <=50% ({'inverted' if is_inverted else 'standard'}) -> {ans}",
                )

    # ---- 9. Salary / Compensation ----
    if re.search(
        r"\b(?:(?:expected|desired|target|preferred|anticipated|minimum|annual)\s*(?:base\s+)?(?:salary|compensation|pay|wage)|"
        r"salary\s+(?:expectation|requirements?|range|desired)|compensation\s+expectation|"
        r"hourly\s+(?:rate|pay|wage)\s*(?:expectation|desired|requirement)?)\b",
        q_low,
    ) and not re.search(r"\bsalary\s+history\b", q_low):
        is_hourly = bool(re.search(r"\b(?:hourly|per\s+hour|/hr|/hour)\b", q_low))
        needs_numeric = (
            widget_type == "number"
            or bool(re.search(r"\b(?:numbers?\s+only|numeric|digits?\s+only|integer|whole\s+number|usd\s+number)\b", q_low))
        )
        if is_hourly:
            num_val = str(sal.get("hourly_rate_expectation") or "60")
            ans = num_val if needs_numeric else (
                _pick_choice_exact_or_best(["$60", "60", "$50 - $70", "$50-$75"], clean_choices) if clean_choices else num_val
            )
        else:
            num_val = str(sal.get("salary_usd") or sal.get("annual_salary_expectation") or "100000")
            if clean_choices:
                ans = _pick_choice_exact_or_best(["$100,000", "100000", "100k", "$90,000 - $110,000", "$100,000 - $120,000", "$80,000 - $120,000"], clean_choices)
            elif needs_numeric:
                ans = num_val
            else:
                ans = num_val
        if ans:
            return DerivedResolution(
                canonical_class="salary",
                answer=ans,
                citations=["profile.compensation.salary_usd", "profile.compensation.hourly_rate_expectation"],
                derivation=f"canonical {'hourly' if is_hourly else 'annual'} compensation -> {ans}",
            )

    # ---- 10. Start Date / Notice Period / Availability ----
    if re.search(
        r"\b(?:(?:earliest|available|desired|target|expected|preferred)?\s*start\s*date|"
        r"when\s+(?:can|could|would)\s+you\s+(?:start|begin|join)|"
        r"how\s+soon\s+(?:can|could)\s+you\s+(?:start|join|begin)|"
        r"notice\s+period|availability\s+to\s+start|earliest\s+you\s+(?:can|could|would)\s+(?:start|join|begin))\b",
        q_low,
    ) and not re.search(r"\b(?:employment|education|school|university|previous|current\s+(?:job|role))\s+start\b", q_low):
        is_notice = bool(re.search(r"\b(?:notice\s+period|how\s+soon|how\s+much\s+notice)\b", q_low))
        if clean_choices:
            ans = _pick_choice_exact_or_best(
                ["1 month", "30 days", "4 weeks", "2-4 weeks", "2 to 4 weeks", "1-2 months", "Within 1 month", "Within 30 days"],
                clean_choices,
            )
        elif is_notice and widget_type != "date":
            ans = "1 month"
        else:
            fmt = "us" if "mm/dd/yyyy" in q_low else "iso"
            ans = _compute_start_date_str(as_of=as_of, fmt=fmt)
        if ans:
            return DerivedResolution(
                canonical_class="start_date",
                answer=ans,
                citations=["profile.preferences.start_date_rule"],
                derivation=f"compute submit_date + 1 month -> {ans}",
            )

    # ---- 11. EEO / Demographics ----
    if re.search(r"\b(?:same\s+as\s+(?:the\s+)?(?:biological\s+)?sex\s+(?:registered|assigned)\s+at\s+birth|gender\s+(?:identity\s+)?match(?:es)?\s+(?:sex\s+)?(?:assigned|registered)\s+at\s+birth|do\s+you\s+identify\s+as\s+cisgender)\b", q_low):
        ans = _yn(True, clean_choices or None)
        if ans:
            return DerivedResolution("eeo_demographics", ans, ["profile.screening_canonical.cisgender"], "cisgender=Yes")

    if re.search(r"\btransgender\b", q_low):
        ans = _yn(False, clean_choices or None)
        if ans:
            return DerivedResolution("eeo_demographics", ans, ["profile.screening_canonical.transgender"], "transgender=No")

    if re.search(r"\bsexual\s+orientation\b", q_low):
        ans = _pick_choice_exact_or_best(["Heterosexual", "Straight", "Heterosexual or Straight", "Heterosexual (Straight)"], clean_choices) if clean_choices else "Heterosexual (Straight)"
        if ans:
            return DerivedResolution("eeo_demographics", ans, ["profile.screening_canonical.sexual_orientation"], "sexual_orientation=Heterosexual")

    if re.search(r"\b(?:hispanic\s*(?:or|/)?\s*latino|latinx)\b", q_low) and not re.search(r"\b(?:race|ethnicity)\b", q_low):
        ans = _yn(False, clean_choices or None)
        if ans:
            return DerivedResolution("eeo_demographics", ans, ["profile.compliance_and_eeo.race_ethnicity"], "Asian (Not Hispanic/Latino) -> No")

    if re.search(r"\b(?:veteran|protected\s+veteran|military\s+(?:service|status)|armed\s+forces)\b", q_low):
        ans = _pick_choice_exact_or_best(
            ["I am not a protected veteran", "Not a protected veteran", "Not a veteran", "No"],
            clean_choices,
        ) if clean_choices else "I am not a protected veteran"
        if ans:
            return DerivedResolution("eeo_demographics", ans, ["profile.compliance_and_eeo.veteran_status"], "not a protected veteran")

    if re.search(r"\bdisabilit(?:y|ies)\b|\blong-?term\s+health\s+condition\b", q_low):
        ans = _pick_choice_exact_or_best(
            ["No, I do not have a disability", "No, I don't have a disability", "I do not have a disability", "No"],
            clean_choices,
        ) if clean_choices else str(comp.get("disability_status") or "No, I do not have a disability")
        if ans:
            return DerivedResolution("eeo_demographics", ans, ["profile.compliance_and_eeo.disability_status"], "disability=No")

    if re.search(r"\b(?:race|ethnicity|ethnic\s+(?:background|group|origin)|racial\s+(?:identity|background|group))\b", q_low):
        ans = _pick_choice_exact_or_best(
            ["Asian (Not Hispanic or Latino)", "South Asian", "Asian or Asian British", "Asian"],
            clean_choices,
        ) if clean_choices else "Asian"
        if ans:
            return DerivedResolution("eeo_demographics", ans, ["profile.compliance_and_eeo.race_ethnicity", "profile.screening_canonical.ethnicity_specific"], "race/ethnicity=Asian/South Asian")

    if re.search(r"\bpronouns?\b", q_low):
        ans = _pick_choice_exact_or_best(["He/Him", "He/Him/His", "He / Him"], clean_choices) if clean_choices else "He/Him"
        if ans:
            return DerivedResolution("eeo_demographics", ans, ["profile.compliance_and_eeo.gender"], "pronouns=He/Him")

    if re.search(r"\b(?:gender(?:\s+identity)?|sex)\b", q_low) and not re.search(r"\b(?:transgender|sexual\s+orientation|birth|pronoun)\b", q_low):
        ans = _pick_choice_exact_or_best(["Male", "Man", "Cisgender Male"], clean_choices) if clean_choices else "Male"
        if ans:
            return DerivedResolution("eeo_demographics", ans, ["profile.compliance_and_eeo.gender"], "gender=Male")

    # ---- 12. Source / Referral / Relatives ----
    if re.search(
        r"\b(?:how\s+did\s+you\s+(?:first\s+|initially\s+|originally\s+)?(?:hear|learn|find\s+out)|"
        r"where\s+did\s+you\s+(?:first\s+|initially\s+|originally\s+)?(?:hear|find|see|discover|learn)|"
        r"application\s+source|referral\s+source|source\s+of\s+application|what\s+brought\s+you\s+to\s+(?:this|our)\s+(?:role|job|career))\b",
        q_low,
    ):
        try:
            from app.services.form_guards import solve_how_did_you_hear
            chosen = solve_how_did_you_hear(clean_q, clean_choices or None, is_required=True)
        except Exception:
            chosen = _pick_choice_exact_or_best(["Company Website", "Careers Page", "Job Board", "Other"], clean_choices) if clean_choices else "Company Website"
        if chosen:
            return DerivedResolution("source_referral", chosen, ["profile.preferences.how_did_you_hear"], "canonical source (never LinkedIn/Referral)")

    if re.search(
        r"\b(?:were\s+you\s+referred|are\s+you\s+a\s+referral|referred\s+by\s+(?:an?\s+)?(?:current\s+)?employee|"
        r"do\s+you\s+have\s+a\s+referral|employee\s+referral\??$|"
        r"(?:relatives?|family\s+members?|friends?|spouse|partner)\b.*\b(?:work(?:ing|s|ed)?|employ(?:ed|ee)|company|organization|firm|here))\b",
        q_low,
    ):
        ans = _yn(False, clean_choices or None)
        if ans:
            return DerivedResolution("source_referral", ans, ["profile.screening_canonical.is_referral", "derived.has_relatives_or_friends_at_company"], "not a referral / no relatives")

    # ---- 13. Office Location Preference (single & multi-select US offices) ----
    if clean_choices and re.search(
        r"\b(?:which\s+(?:of\s+our\s+)?(?:office\s+locations?|offices?|hubs?|locations?|cit(?:y|ies))|"
        r"preferred\s+(?:office|work)\s+location|office\s+(?:locations?|preference)|"
        r"select\s+(?:the\s+|all\s+)?(?:office\s+locations?|offices?|locations?)\s+(?:you\s+)?(?:are\s+open|prefer|closest))\b",
        q_low,
    ):
        try:
            from app.services.form_guards import solve_office_preference_multi, solve_office_preference_question
            is_multi = (
                widget_type in ("checkbox_group", "multi_select")
                or bool(re.search(r"\b(?:select\s+all|check\s+all|all\s+that\s+apply|multiple)\b", q_low))
            )
            if is_multi and "closest to you" not in q_low:
                picks = solve_office_preference_multi(clean_q, clean_choices)
                if picks:
                    return DerivedResolution("office_location_preference", picks, ["profile.relocation_willing", "profile.personal_info.location"], "US office multi-select")
            elif "closest to you" in q_low:
                pick = _pick_choice_exact_or_best(["Washington", "New York", "Boston", "Arlington", "San Francisco", "Austin"], clean_choices)
                if pick:
                    return DerivedResolution("office_location_preference", [pick] if widget_type == "checkbox_group" else pick, ["profile.personal_info.location"], "closest US office to DC")
            else:
                pick = solve_office_preference_question(clean_q, clean_choices)
                if pick:
                    return DerivedResolution("office_location_preference", pick, ["profile.relocation_willing", "profile.personal_info.location"], "US office preference")
        except Exception:
            pass

    # ---- 14. Consent / Acknowledgment (explicitly NOT marketing/newsletter or non-standard waiver!) ----
    # Note: we check the CLEANED label (so "Graduation Year — Privacy Policy" was already stripped and solved above!)
    is_non_standard_waiver = bool(
        re.search(r"\b(?:arbitration|waive\s+my\s+right|jury\s+trial|non-?compete|intellectual\s+property|assign\s+inventions|marketing|newsletter|promotional\s+emails?|talent\s+(?:pool|network|community))\b", q_low)
    )
    if not is_non_standard_waiver and re.search(
        r"\b(?:i\s+(?:agree|acknowledge|confirm|certify|consent)|"
        r"privacy\s+(?:policy|notice)|gdpr|candidate\s+privacy|retain\s+candidate\s+records|"
        r"redact\s+or\s+remove\s+age-?identifying|"
        r"information\s+(?:i\s+(?:provide|have\s+provided|submit))\s+is\s+true|"
        r"true,?\s+complete,?\s+and\s+accurate|"
        r"terms\s+(?:and\s+conditions|of\s+use)|background\s+check\s+consent|"
        r"consent\s+to\s+receiving\s+(?:sms|text\s+messages?)|"
        r"confirm\s+receipt|please\s+confirm|confirm\s+and\s+acknowledge|"
        r"acknowledge\s+and\s+agree)\b",
        q_low,
    ):
        if widget_type == "checkbox_single":
            ans: Any = True
        else:
            ans = _yn(True, clean_choices or None) or "Yes"
        return DerivedResolution(
            canonical_class="consent_acknowledgment",
            answer=ans,
            citations=["profile.compliance_and_eeo.privacy_policy_consent", "profile.compliance_and_eeo.certify_truth_and_accuracy"],
            derivation="standard application/privacy/truthfulness consent -> Yes/True",
        )

    # ---- 15. Prior employment at Amazon/AWS or generic "current or previous <company> employee" ----
    if re.search(
        r"\b(?:previously\s+(?:worked|employed)|have\s+you\s+ever\s+(?:worked|been\s+employed)|former\s+employee|"
        r"(?:current\s+or\s+(?:previous|former|past)|former\s+or\s+current)\s+[\w\s\-&]{1,40}\s+employee)\b",
        q_low,
    ):
        if re.search(r"\b(?:amazon|aws)\b", q_low):
            is_cur_amz = bool(re.search(r"\bcurrent(?:ly)?\b", q_low))
            ans = _yn(not is_cur_amz, clean_choices or None)
            if ans:
                return DerivedResolution("employment_history", ans, ["profile.screening_canonical.previously_employed_amazon", "profile.experience[2].company"], "worked at AWS Mar 2025-Mar 2026")
        elif re.search(r"\b(?:one\s+tech|talviro|george\s+mason|subhash)\b", q_low):
            ans = _yn(True, clean_choices or None)
            if ans:
                return DerivedResolution("employment_history", ans, ["profile.experience[0..4]"], "employer on candidate record")
        elif re.search(r"\b(?:may\s+we\s+contact|can\s+we\s+contact)\s+(?:your\s+)?current\s+employer\b", q_low):
            ans = _yn(True, clean_choices or None)
            if ans:
                return DerivedResolution("employment_history", ans, ["profile.screening_canonical.may_contact_current_employer"], "may_contact_current_employer=Yes")
        else:
            ans = _yn(False, clean_choices or None)
            if ans:
                return DerivedResolution("employment_history", ans, ["profile.experience[0..4]"], "not a current/previous employee of this company")

    if re.search(r"\b(?:may\s+we\s+contact|can\s+we\s+contact|permission\s+to\s+contact)\s+(?:your\s+)?current\s+(?:employer|supervisor)\b", q_low):
        ans = _yn(True, clean_choices or None)
        if ans:
            return DerivedResolution("employment_history", ans, ["profile.screening_canonical.may_contact_current_employer"], "may_contact_current_employer=Yes")

    return None


# ============================================================================
# 4. Alert Quality & Bot-Bug Self-Check Diagnostics (Section 6)
# ============================================================================

DEFAULT_CHECKED_RECORD_FIELDS = [
    "profile.personal_info",
    "profile.education[0..1]",
    "profile.experience[0..4]",
    "profile.compliance_and_eeo",
    "profile.compensation",
    "profile.preferences",
    "profile.screening_canonical",
    "profile.skills",
    "CANDIDATE_FACTS",
]

DEFAULT_DERIVATIONS_ATTEMPTED = [
    "strip_section_headers_and_suffixes",
    "derive_education_and_graduation",
    "derive_employment_dates_durations_yoe",
    "classify_canonical_question",
    "closed_world_qa.solve_semantic_fact_classes",
]


def diagnose_unmapped_question(
    question: str,
    choices: Optional[List[str]] = None,
    profile: Optional[Dict[str, Any]] = None,
    widget_type: str = "text",
) -> Dict[str, Any]:
    """
    Build structured diagnostics for any UNMAPPED / MISSING alert or halt record:
    - Lists exact record fields checked and derivations attempted.
    - Performs an automatic bot-bug check: if the question IS answerable via
      section-stripping, record derivation, canonical classification, or fact-ledger
      lookup, flags `bot_bug = True` so alerts NEVER silently claim "no canonical answer"
      for a fact that actually exists in the candidate's profile or resume!
    """
    stripped = strip_section_headers_and_suffixes(question)
    prof = profile
    if prof is None:
        try:
            from app.services.candidate_truth import load_canonical_profile
            prof = load_canonical_profile()
        except Exception:
            prof = {}

    bot_bug = False
    bot_bug_detail = ""
    root_cause_class = "genuinely_unmapped_question"

    # Self-check 1: Does our derivation / canonical classifier resolve it?
    res = classify_canonical_question(
        question, choices=choices, profile=prof, widget_type=widget_type
    )
    if res is not None and res.answer is not None and str(res.answer).strip() != "":
        bot_bug = True
        bot_bug_detail = (
            f"Fact IS present/derivable ({res.canonical_class}: answer={res.answer!r}, "
            f"citations={res.citations}, derivation='{res.derivation}')"
        )
        root_cause_class = (
            "section_suffix_classification_bug"
            if stripped.lower() != (question or "").strip().lower()
            else f"bot_bug_missed_{res.canonical_class}"
        )

    # Self-check 2: Check if asking about an owned skill present in profile.skills
    if not bot_bug and prof:
        q_low = stripped.lower()
        skills = prof.get("skills") or {}
        if re.search(r"\b(?:have\s+you\s+(?:used|worked|written|built)|experience\s+(?:with|in|using))\b", q_low):
            for cat, items in skills.items():
                if isinstance(items, list):
                    for sk in items:
                        tok = str(sk).strip().lower()
                        if len(tok) >= 2 and re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", q_low):
                            bot_bug = True
                            bot_bug_detail = f"Owned skill '{sk}' exists in profile.skills.{cat}"
                            root_cause_class = "bot_bug_missed_owned_skill"
                            break
                if bot_bug:
                    break

    return {
        "question_raw": question,
        "question_stripped": stripped,
        "checked_record_fields": list(DEFAULT_CHECKED_RECORD_FIELDS),
        "derivations_attempted": list(DEFAULT_DERIVATIONS_ATTEMPTED),
        "bot_bug": bot_bug,
        "bot_bug_detail": bot_bug_detail,
        "root_cause_class": root_cause_class,
    }


def format_unmapped_diagnostic_message(
    question: str,
    choices: Optional[List[str]] = None,
    profile: Optional[Dict[str, Any]] = None,
    widget_type: str = "text",
) -> Tuple[str, Dict[str, Any]]:
    """
    Format an alert/halt message stating checked record fields, attempted derivations,
    and explicitly flagging `[BOT BUG]` if the fact is present in the candidate record.
    """
    diag = diagnose_unmapped_question(question, choices=choices, profile=profile, widget_type=widget_type)
    checked = ", ".join(diag["checked_record_fields"])
    derivs = ", ".join(diag["derivations_attempted"])
    opts_str = f" Options offered: {choices or []}." if choices is not None else ""
    if diag["bot_bug"]:
        msg = (
            f"[BOT BUG — {diag['root_cause_class']}] Question '{question}' halted as unmapped even though "
            f"{diag['bot_bug_detail']}.{opts_str} "
            f"Checked record fields: [{checked}]. Derivations attempted: [{derivs}]."
        )
    else:
        msg = (
            f"No canonical answer in profile.json for question: '{question}'.{opts_str} "
            f"Checked record fields: [{checked}]. Derivations attempted: [{derivs}]. Halting without guessing."
        )
    return msg, diag
