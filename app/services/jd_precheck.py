"""
JD Pre-Check Eligibility Gate (Nov 22 Rule R6)

Evaluates a job title and description BEFORE launching a browser session:
1. Sponsorship ineligibility (candidate requires H-1B / F-1 STEM OPT sponsorship)
2. Language requirement not on file (candidate speaks English, Hindi, Marathi)
3. Graduation-year window mismatch (candidate graduated MS May 2024, BE Aug 2022)

If any check bars the candidate, returns (False, "JD_INELIGIBLE", reason).
"""

import re
from typing import Optional, Tuple, Dict, Any, Set

DEFAULT_SPOKEN_LANGUAGES: Set[str] = {"english", "hindi", "marathi"}

SPONSORSHIP_BAR_PATTERNS = [
    r"not\s+eligible\s+for\s+(?:immigration|visa|work)\s+sponsorship",
    r"(?:unable|cannot|will\s+not|do\s+not|does\s+not)\s+(?:to\s+)?(?:provide\s+|offer\s+)?(?:immigration\s+|visa\s+)?sponsorship",
    r"no\s+(?:immigration|visa)\s+sponsorship(?:\s+(?:available|offered|provided))?",
    r"without\s+(?:the\s+need\s+for\s+|requiring\s+)?(?:current\s+or\s+future\s+)?(?:immigration\s+|visa\s+)?sponsorship",
    r"sponsorship\s+is\s+not\s+(?:available|offered|provided)",
    r"must\s+be\s+a\s+u\.?s\.?\s*citizen",
    r"u\.?s\.?\s*citizenship\s+(?:is\s+)?required",
    r"\bu\.?s\.?\s*citizens?\s+only\b|\bonly\s+u\.?s\.?\s*citizens?\b",
    r"\bu\.?s\.?\s*person\s+(?:status\s+)?(?:is\s+)?required\b",
    r"active\s+(?:top\s+secret|secret|ts\s*/\s*sci)\s+(?:security\s+)?clearance(?:\s+(?:is\s+)?required)?",
    r"(?<!no\s)(?<!not\s)(?:top\s+secret|ts\s*/\s*sci|secret|dod|government\s+security)\s+(?:security\s+)?clearance\s+(?:is\s+)?(?:required|mandatory|needed)",
    r"clearance\s*:\s*(?:active\s+|current\s+)?(?:top\s+secret|secret|ts\s*/\s*sci|\bts\b|dod|public\s+trust)",
    r"(?:ability|eligible|eligibility)\s+to\s+obtain\s+(?:an?\s+)?(?:u\.?s\.?\s*)?(?:dod\s+)?(?:top\s+secret|secret|ts\s*/\s*sci|security)\s+clearance",
    r"(?:must\s+(?:hold|have|possess|maintain)|requires?)\s+(?:an?\s+)?(?:active\s+|current\s+)?(?:u\.?s\.?\s*)?(?:dod\s+|government\s+)?(?:top\s+secret|secret|ts\s*/\s*sci|security)\s+clearance",
    r"\bts\s*/\s*sci\b(?!\s*(?:is\s+)?not\s+required)",
    r"\btop[\s-]secret\s+(?:security\s+)?clearance\b(?!\s*(?:is\s+)?not\s+required)",
    r"(?:do|does|will)\s+not\s+sponsor\s+(?:new\s+)?(?:initial\s+)?h-?1b",
    r"\bh-?1b\s+transfer\s+only\b",
    r"only\s+(?:support|sponsor|accept|consider)[^.\n]{0,60}\bh-?1b\s+transfer",
    r"(?:f-?1|opt|stem\s+opt)[^.\n]{0,140}\bnot\s+eligible\b",
]

# Explicit negative-clearance phrases that indicate clearance is NOT required (avoid false positives)
_CLEARANCE_NOT_REQUIRED_RE = re.compile(
    r"\b(?:no\s+(?:security\s+|top\s+secret\s+|secret\s+)?clearance\s+(?:is\s+)?required|"
    r"(?:security\s+)?clearance\s+(?:is\s+)?not\s+required|does\s+not\s+require\s+(?:a\s+)?(?:security\s+)?clearance)\b",
    re.IGNORECASE,
)

OTHER_LANGUAGES = [
    "spanish", "french", "german", "mandarin", "cantonese", "chinese",
    "japanese", "korean", "portuguese", "arabic", "italian", "russian",
    "dutch", "polish", "turkish", "vietnamese", "hebrew", "swedish",
]

GRAD_WINDOW_TITLE_PATTERNS = [
    r"\b202[678]\b.*(?:grad|new\s*grad|campus|university|college|strategist|developer|engineer|analyst|intern)",
    r"(?:grad|new\s*grad|campus|junior|class\s+of)\b.*\b202[678]\b",
    r"\b(?:summer|fall|spring|winter)\s+202[678]\b",
]

GRAD_WINDOW_DESC_PATTERNS = [
    r"graduat(?:ing|e|ion)\s+(?:between|in)\s+(?:[a-z]+\s+)?202[678]",
    r"expected\s+graduation\s+(?:date\s+)?(?:in\s+|of\s+|between\s+)?(?:[a-z]+\s+)?202[678]",
    r"class\s+of\s+202[678]",
    r"currently\s+enrolled\s+in\s+(?:a|an)\s+(?:undergraduate|bachelor|master|phd|degree)",
    r"pursuing\s+(?:a|an)\s+(?:bachelor|master|bs|ba|ms|phd)\s+degree",
]


LICENSE_BAR_TITLE_PATTERNS = [
    r"\bremote\s+pilot(?:ing)?\b",
    r"\b(?:test\s+)?pilot\b(?!\s*(?:program|project|customer|deployment|initiative))",
    r"\bflight\s+(?:instructor|test\s+pilot|operations\s+pilot)\b",
    r"\bregistered\s+nurse\b|\b\bRN\b|\bnurse\s+practitioner\b|\bphysician\b|\bpharmacist\b",
    r"\bcommercial\s+driver\b|\bCDL\b",
    r"\b(?:corporate|patent|trial|litigation)\s+(?:attorney|lawyer|counsel)\b",
]

LICENSE_BAR_DESC_PATTERNS = [
    r"\bfaa\s+(?:part\s+107(?:\s+remote\s+pilot)?|private|commercial|airline\s+transport|flight\s+instructor|remote\s+pilot)\s+(?:pilot\s+)?(?:certificate|license|rating)\b",
    r"\b(?:requires?|must\s+hold|must\s+possess|current|active|valid)\s+(?:an?\s+)?(?:faa\s+)?(?:part\s+107(?:\s+remote\s+pilot)?|private\s+pilot|commercial\s+pilot|atp|cfi|ppl|remote\s+pilot)\s+(?:certificate|license|rating)\b",
    r"\bminimum\s+of\s+\d+\+?\s*(?:total\s+)?flight\s+hours\b",
    r"\b\d+\+?\s*(?:total\s+)?flight\s+hours\s+(?:required|minimum)\b",
    r"\b(?:active|valid|current)\s+(?:cpa|bar\s+admission|pe\s+license|rn\s+license|md\s+license|cdl)\s+(?:is\s+)?required\b",
]


def evaluate_jd_eligibility(
    title: str,
    description: str = "",
    profile: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str, str]:
    """
    Returns (is_eligible, code, reason).
    code is "ELIGIBLE" or "JD_INELIGIBLE".
    """
    t = (title or "").strip()
    d = (description or "").strip()
    combined = f"{t}\n{d}"
    combined_low = combined.lower()
    t_low = t.lower()

    # Determine spoken languages from profile if provided
    spoken = set(DEFAULT_SPOKEN_LANGUAGES)
    if profile:
        sc = profile.get("screening_canonical", {}) or {}
        if isinstance(sc.get("languages_spoken"), list):
            spoken = {str(x).strip().lower() for x in sc["languages_spoken"] if str(x).strip()}

    # 1. Sponsorship / citizenship / security clearance ineligibility
    # Strip explicit "no clearance required" clauses before checking clearance patterns
    sanitized_low = _CLEARANCE_NOT_REQUIRED_RE.sub(" ", combined_low)
    for pat in SPONSORSHIP_BAR_PATTERNS:
        m = re.search(pat, sanitized_low, re.IGNORECASE)
        if m:
            return False, "JD_INELIGIBLE", f"Sponsorship/citizenship/clearance bar detected in JD: '{m.group(0)}'"

    # 2. Language requirement not on file
    for lang in OTHER_LANGUAGES:
        if lang in spoken:
            continue
        # Language explicitly in title (e.g., "Spanish speaking", "Bilingual French")
        if re.search(rf"\b{lang}\b", t_low):
            return False, "JD_INELIGIBLE", f"Required language '{lang.title()}' in role title not on candidate record"
        # Language explicitly required in JD
        req_pats = [
            rf"(?:fluent|fluency|proficient|proficiency|bilingual|native)\s+(?:in\s+)?(?:written\s+and\s+spoken\s+)?{lang}\b",
            rf"\b{lang}\s+(?:speaking|fluency|proficiency|is\s+required|required)\b",
            rf"must\s+(?:speak|be\s+fluent\s+in)\s+{lang}\b",
        ]
        for rp in req_pats:
            m = re.search(rp, combined_low, re.IGNORECASE)
            if m:
                return False, "JD_INELIGIBLE", f"Required language '{lang.title()}' detected in JD: '{m.group(0)}'"

    # 3. Graduation-year window mismatch (candidate graduated MS May 2024, BE Aug 2022)
    for pat in GRAD_WINDOW_TITLE_PATTERNS:
        m = re.search(pat, t_low, re.IGNORECASE)
        if m:
            return False, "JD_INELIGIBLE", f"Graduation-year/campus cohort mismatch in title: '{m.group(0)}' (candidate graduated May 2024)"

    for pat in GRAD_WINDOW_DESC_PATTERNS:
        m = re.search(pat, combined_low, re.IGNORECASE)
        if m:
            return False, "JD_INELIGIBLE", f"Graduation-year window mismatch in JD: '{m.group(0)}' (candidate graduated May 2024)"

    # 4. License / certificate / piloting requirement absent from candidate record
    candidate_licenses = set()
    if profile and isinstance(profile.get("licenses"), list):
        candidate_licenses = {str(x).strip().lower() for x in profile["licenses"] if str(x).strip()}
    if not candidate_licenses:
        for pat in LICENSE_BAR_TITLE_PATTERNS:
            m = re.search(pat, t_low, re.IGNORECASE)
            if m:
                return False, "JD_INELIGIBLE", f"License/certificate role bar in title: '{m.group(0)}' (no pilot/professional license on candidate record)"
        for pat in LICENSE_BAR_DESC_PATTERNS:
            m = re.search(pat, combined_low, re.IGNORECASE)
            if m:
                return False, "JD_INELIGIBLE", f"Required license/certificate detected in JD: '{m.group(0)}' (not on candidate record)"

    return True, "ELIGIBLE", ""


def evaluate_supervised_posting_eligibility(
    title: str,
    description: str = "",
    profile: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str, str]:
    """
    Unified eligibility gate for BOTH daemon and supervised batches (Item 4 + Item 5).
    Enforces:
      1. ExperienceGate (0-3 yrs cap; rejects senior/staff/principal titles regardless of parsed years)
      2. JD Pre-Check (sponsorship, US citizenship, security clearance TS/SCI/Secret, language, grad window, license)
    Returns (is_eligible, code, reason).
    """
    from app.services.experience_gate import ExperienceGate

    exp_ok, exp_reason, _ = ExperienceGate.evaluate(title, description)
    if not exp_ok:
        code = exp_reason.split(":", 1)[0].strip() if ":" in exp_reason else "EXPERIENCE_INELIGIBLE"
        return False, code, exp_reason

    jd_ok, jd_code, jd_reason = evaluate_jd_eligibility(title, description, profile=profile)
    if not jd_ok:
        return False, jd_code, jd_reason

    return True, "ELIGIBLE", exp_reason
