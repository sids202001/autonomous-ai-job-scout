"""
Requirement -> Evidence Answer Planning & Application Audit Trail (Milestone v2.1 P1.8).

Maps each specific JD requirement to verified candidate record evidence (projects,
experience bullets, confirmed skills, metrics) — strictly excluding provisional/unconfirmed
items and stale markers — and persists the per-application mapping + answers audit to
`data/application_answer_plans.jsonl` so every answer can be audited back to JD + record.

Resume and cover letter are NEVER modified or tailored; this module powers answers only.
"""
from __future__ import annotations

import html as _html
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEFAULT_PLANS_LOG_PATH = os.path.join(_REPO_ROOT, "data", "application_answer_plans.jsonl")
_ATS_JD_CACHE: Dict[str, Tuple[str, str]] = {}


def _clean_html_preserving_lines(text: str) -> str:
    """Strip HTML tags while preserving line breaks on block/list elements so bullets stay intact."""
    if not text:
        return ""
    s = _html.unescape(text)
    s = re.sub(r"(?i)</?(?:li|p|div|br|h[1-6]|tr|ul|ol)\b[^>]*>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    lines = []
    for raw in s.splitlines():
        ln = re.sub(r"[\s\xa0]+", " ", raw).strip()
        if ln:
            lines.append(ln)
    return "\n".join(lines)


def fetch_ats_jd_from_url(url: str, timeout: float = 6.0) -> Tuple[str, str]:
    """
    Fetch (title, clean_jd_text) directly from public Greenhouse / Ashby / Lever ATS APIs
    so Answer Planning and Eligibility Gates ALWAYS have the real JD even when the form
    page itself (e.g. Ashby /application or Lever /apply) hides the description tab.
    Cached per normalized URL; fails gracefully (returns ('', '')) offline or on non-ATS URLs.
    """
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return "", ""
    cache_key = re.sub(r"[?#].*$", "", u).rstrip("/").lower()
    if cache_key in _ATS_JD_CACHE:
        return _ATS_JD_CACHE[cache_key]

    title, jd_text = "", ""
    try:
        import httpx

        # 1. Greenhouse: boards.greenhouse.io / job-boards.greenhouse.io
        m_gh = re.search(r"(?:boards|job-boards)\.greenhouse\.io/([^/?#]+)/jobs/(\d+)", u, re.IGNORECASE)
        if m_gh:
            slug, jid = m_gh.group(1), m_gh.group(2)
            r = httpx.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{jid}", timeout=timeout)
            if r.status_code == 200:
                d = r.json()
                title = (d.get("title") or "").strip()
                jd_text = _clean_html_preserving_lines(d.get("content") or "")

        # 2. Ashby: jobs.ashbyhq.com/{slug}/{uuid}
        if not jd_text:
            m_as = re.search(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", u, re.IGNORECASE)
            if m_as:
                slug, jid = m_as.group(1), m_as.group(2).lower()
                r = httpx.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=timeout)
                if r.status_code == 200:
                    for j in r.json().get("jobs", []):
                        j_blob = f"{j.get('id','')} {j.get('jobUrl','')} {j.get('applyUrl','')}".lower()
                        if jid in j_blob:
                            title = (j.get("title") or "").strip()
                            raw = j.get("descriptionPlain") or j.get("descriptionHtml") or ""
                            jd_text = _clean_html_preserving_lines(raw)
                            break

        # 3. Lever: jobs.lever.co/{slug}/{uuid}
        if not jd_text:
            m_lv = re.search(r"jobs\.lever\.co/([^/?#]+)/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", u, re.IGNORECASE)
            if m_lv:
                slug, jid = m_lv.group(1), m_lv.group(2)
                r = httpx.get(f"https://api.lever.co/v0/postings/{slug}/{jid}", timeout=timeout)
                if r.status_code == 200:
                    d = r.json()
                    title = (d.get("text") or "").strip()
                    parts = [d.get("descriptionPlain") or ""]
                    for lst in d.get("lists") or []:
                        parts.append(f"{lst.get('text','')}\n{_clean_html_preserving_lines(lst.get('content',''))}")
                    if d.get("additionalPlain"):
                        parts.append(d.get("additionalPlain"))
                    jd_text = _clean_html_preserving_lines("\n".join(parts))
    except Exception as e:
        logger.debug(f"fetch_ats_jd_from_url({u[:80]}) notice: {e}")

    if len(_ATS_JD_CACHE) >= 256:
        _ATS_JD_CACHE.pop(next(iter(_ATS_JD_CACHE)), None)
    _ATS_JD_CACHE[cache_key] = (title, jd_text)
    return title, jd_text

# Requirement extraction clusters (ordered by engineering signal)
_REQUIREMENT_CLUSTERS: List[Tuple[str, str, List[str]]] = [
    (
        "ai_llm_agents",
        "AI / LLM systems, agentic workflows, verification, or NLP",
        [
            "llm", "ai", "agent", "agentic", "rag", "mcp", "prompt", "nlp", "gemini", "claude",
            "openai", "evaluation", "hallucination", "guardrail", "generative ai", "genai",
            "hugging face", "spacy", "nltk", "tool use", "copilot", "ai solutions", "ai-enabled",
        ],
    ),
    (
        "ml_modeling_research",
        "Machine learning, statistical modeling, experimentation, and forecasting",
        [
            "machine learning", "ml", "scikit-learn", "xgboost", "random forest", "gradient boosting",
            "model", "modeling", "inference", "training", "experimentation", "a/b test", "a/b testing",
            "metrics", "causal", "statistical", "statistics", "forecasting", "classification",
            "regression", "feature engineering", "data science", "data scientist",
        ],
    ),
    (
        "backend_apis",
        "Backend services, RESTful APIs, distributed systems, or microservices",
        [
            "backend", "back-end", "api", "apis", "rest", "restful", "microservice", "microservices",
            "distributed", "fastapi", "flask", "node", "node.js", "express", "express.js",
            "python", "java", "typescript", "c++", "server", "service", "services", "integration",
            "integrations", "webhook", "sdk", "software engineer", "software developer",
        ],
    ),
    (
        "cloud_infra_devops",
        "Cloud infrastructure (AWS), containers, Kubernetes, CI/CD, and observability",
        [
            "aws", "s3", "ec2", "lambda", "step functions", "batch", "api gateway", "cloudwatch",
            "iam", "ecs", "ebs", "sns", "sqs", "docker", "kubernetes", "k8s", "ci/cd",
            "deployment", "monitoring", "alerting", "observability", "reliability", "infrastructure",
            "devops", "linux", "cloud", "container", "containers", "on-call", "incident",
        ],
    ),
    (
        "data_etl_sql",
        "Data engineering, ETL pipelines, SQL optimization, warehouses, or schema design",
        [
            "data", "etl", "elt", "pipeline", "pipelines", "sql", "postgresql", "postgres",
            "mongodb", "redshift", "snowflake", "sqlite", "dynamodb", "database", "databases",
            "schema", "query", "queries", "warehouse", "data modeling", "ingestion", "validation",
            "pandas", "numpy", "scipy",
        ],
    ),
    (
        "analytics_finance_bi",
        "Business / financial analytics, reporting, KPI dashboards, and reconciliation",
        [
            "analytics", "analyst", "power bi", "tableau", "excel", "dashboard", "dashboards",
            "reporting", "kpi", "kpis", "dcf", "financial", "finance", "sec edgar", "quant",
            "reconciliation", "surveillance", "revenue", "strategy", "forecast", "fp&a",
            "data entry", "audit", "accuracy", "spreadsheet", "operations",
        ],
    ),
    (
        "fullstack_frontend",
        "Full-stack / frontend web development (React, Next.js, TypeScript, UI/PWA)",
        [
            "full-stack", "fullstack", "full stack", "frontend", "front-end", "react",
            "react.js", "next.js", "nextjs", "typescript", "javascript", "tailwind",
            "pwa", "indexeddb", "webcrypto", "recharts", "three.js", "ui", "ux", "web app",
            "browser", "html", "css",
        ],
    ),
    (
        "testing_automation_qa",
        "Automated testing, browser automation, validation gates, and debugging",
        [
            "test", "testing", "pytest", "automated", "automation", "playwright", "validation",
            "debugging", "debug", "root-cause", "root cause", "quality", "verification",
            "integration test", "unit test", "qa", "regression", "reproducibility",
        ],
    ),
    (
        "security_trust_compliance",
        "Security, access control (IAM), encryption, trust & safety, and auditability",
        [
            "security", "iam", "authentication", "authorization", "encryption", "aes-gcm",
            "trust", "safety", "abuse", "fraud", "compliance", "audit", "privacy", "access control",
            "secure", "guardrails", "policy",
        ],
    ),
    (
        "systems_performance_scale",
        "Performance optimization, latency, concurrency, and high-throughput systems",
        [
            "scalable", "scale", "high-throughput", "throughput", "concurrency", "latency",
            "performance", "bottleneck", "bottlenecks", "optimization", "optimize", "race condition",
            "low-latency", "real-time", "realtime", "availability", "fault-tolerant",
        ],
    ),
    (
        "customer_fde_ownership",
        "End-to-end delivery, cross-functional collaboration, or forward-deployed engineering",
        [
            "forward deployed", "fde", "end-to-end", "ownership", "production", "ship",
            "customer", "customers", "client", "clients", "stakeholder", "stakeholders",
            "cross-functional", "collaborate", "collaboration", "consulting", "solutions",
            "support", "workflow", "workflows", "orchestration", "partner", "partners",
        ],
    ),
]

_BOILERPLATE_LINE_RE = re.compile(
    r"\b(401k|401\(k\)|dental|vision|parental\s+leave|equal\s+opportunity|pay\s+range|salary\s+range|"
    r"base\s+salary|within\s+each\s+range|individual\s+pay\s+is\s+based|pay\s+equity|benefits\s+package|"
    r"unlimited\s+pto|affirmative\s+action|protected\s+veteran|sexual\s+orientation|drug-free|e-verify|"
    r"reasonable\s+accommodation|privacy\s+policy|cookie\s+policy)\b",
    re.IGNORECASE,
)

# Active per-application plan state (in-process, updated on every set_application_context)
_ACTIVE_PLAN: Dict[str, Any] = {}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _token_hit(term: str, blob: str) -> bool:
    t = term.lower().strip()
    if not t:
        return False
    if len(t) <= 3 or re.search(r"[^a-z0-9]", t):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", blob))
    return t in blob


def extract_jd_requirements(
    title: str,
    jd_text: str = "",
    about_text: str = "",
    max_requirements: int = 10,
) -> List[Dict[str, Any]]:
    """
    Parse a specific JD + role title into concrete, non-boilerplate requirements
    with matched keywords and verbatim JD excerpts.
    Cleans HTML tags while preserving line breaks so Greenhouse/Lever HTML JDs
    produce granular, verbatim requirement lines.
    """
    clean_jd = _clean_html_preserving_lines(jd_text or "")
    clean_about = _clean_html_preserving_lines(about_text or "")
    combined = f"{title or ''}\n{clean_jd}\n{clean_about}"
    combined_low = _norm(combined)

    # Extract clean non-boilerplate JD lines/bullets for verbatim requirement excerpts
    clean_lines: List[str] = []
    for raw_ln in clean_jd.splitlines():
        ln = re.sub(r"^[\s•\-\*–—\d\.\)]+", "", raw_ln).strip()
        if 20 <= len(ln) <= 320 and not _BOILERPLATE_LINE_RE.search(ln):
            clean_lines.append(ln)
        elif len(ln) > 320 and not _BOILERPLATE_LINE_RE.search(ln):
            # Split long paragraphs into sentences so excerpts stay crisp
            for sent in re.split(r"(?<=[.!?])\s+", ln):
                s = sent.strip()
                if 20 <= len(s) <= 280 and not _BOILERPLATE_LINE_RE.search(s):
                    clean_lines.append(s)

    requirements: List[Dict[str, Any]] = []
    for cat_id, cat_label, kws in _REQUIREMENT_CLUSTERS:
        hits = [kw for kw in kws if _token_hit(kw, combined_low)]
        if not hits:
            continue
        # Find best matching verbatim JD line for this category
        best_line = ""
        best_score = 0
        for ln in clean_lines:
            ln_low = ln.lower()
            sc = sum(1 for kw in hits if _token_hit(kw, ln_low))
            if sc > best_score:
                best_score = sc
                best_line = ln
        # Score importance (title matches count extra)
        title_low = (title or "").lower()
        title_hits = sum(1 for kw in hits if _token_hit(kw, title_low))
        requirements.append(
            {
                "req_id": f"REQ_{cat_id.upper()}",
                "category": cat_id,
                "label": cat_label,
                "keywords": hits[:10],
                "jd_excerpt": best_line or f"{title} ({', '.join(hits[:5])})",
                "score": len(hits) + title_hits * 3,
            }
        )

    requirements.sort(key=lambda x: x["score"], reverse=True)
    if not requirements and (title or jd_text):
        requirements.append(
            {
                "req_id": "REQ_GENERAL_SWE",
                "category": "backend_apis",
                "label": f"Software engineering for {title or 'role'}",
                "keywords": ["python", "sql", "api", "aws"],
                "jd_excerpt": (title or "Software Engineering role").strip(),
                "score": 1,
            }
        )
    return requirements[:max_requirements]


def map_requirements_to_evidence(
    requirements: List[Dict[str, Any]],
    profile: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Map each extracted JD requirement to the exact verified candidate evidence
    (fact_ids from CANDIDATE_FACTS, verified skills, metrics, and concise evidence text).
    Strictly excludes PROVISIONAL_UNCONFIRMED items.
    """
    from app.services.grounded_essay import CANDIDATE_FACTS, PROVISIONAL_UNCITABLE_TERMS

    # Collect confirmed skills from profile.json (never provisional_unconfirmed)
    confirmed_skills: List[str] = []
    if profile and isinstance(profile.get("skills"), dict):
        for vals in profile["skills"].values():
            if isinstance(vals, list):
                for s in vals:
                    ss = str(s).strip()
                    if ss and not any(p in ss.lower() for p in PROVISIONAL_UNCITABLE_TERMS):
                        confirmed_skills.append(ss)

    mapped: List[Dict[str, Any]] = []
    for req in requirements:
        req_kws = [k.lower() for k in (req.get("keywords") or [])]
        req_blob = _norm(f"{req.get('label','')} {req.get('jd_excerpt','')} {' '.join(req_kws)}")

        scored_facts: List[Tuple[int, str, Dict[str, Any], List[str]]] = []
        for fid, fobj in CANDIDATE_FACTS.items():
            if fid in ("EDU", "SKILLS_STACK"):
                continue
            tags = [t.lower() for t in fobj.get("tags", [])]
            txt_low = fobj.get("text", "").lower()
            # Double-guard: skip if any provisional term were ever present
            if any(p in txt_low for p in PROVISIONAL_UNCITABLE_TERMS):
                continue
            matched_terms: List[str] = []
            sc = 0
            for kw in req_kws:
                if kw in tags:
                    sc += 3
                    matched_terms.append(kw)
                elif _token_hit(kw, txt_low):
                    sc += 2
                    matched_terms.append(kw)
            # Category alignment bonus
            cat = req.get("category", "")
            kinds = [k.lower() for k in fobj.get("kinds", [])]
            if cat == "ai_llm_agents" and ("ai" in kinds or "llm" in kinds or "nlp" in kinds):
                sc += 3
            elif cat == "ml_modeling_research" and ("ml" in kinds or "ai" in kinds or "research" in kinds):
                sc += 3
            elif cat == "backend_apis" and ("backend" in kinds or "api" in kinds):
                sc += 2
            elif cat == "cloud_infra_devops" and ("aws" in kinds or "devops" in kinds or "monitoring" in kinds or "kubernetes" in kinds):
                sc += 3
            elif cat == "data_etl_sql" and ("data" in kinds or "sql" in kinds or "etl" in kinds):
                sc += 2
            elif cat == "analytics_finance_bi" and ("finance" in kinds or "bi" in kinds or "analytics" in kinds or "data" in kinds):
                sc += 3
            elif cat == "fullstack_frontend" and ("frontend" in kinds or "typescript" in kinds or "fullstack" in kinds or "javascript" in kinds):
                sc += 3
            elif cat == "testing_automation_qa" and ("testing" in kinds or "automation" in kinds or "bug" in kinds or "challenge" in kinds):
                sc += 3
            elif cat == "security_trust_compliance" and ("security" in kinds or "backend" in kinds or "automation" in kinds):
                sc += 3
            elif cat == "systems_performance_scale" and ("bug" in kinds or "challenge" in kinds or "sql" in kinds or "backend" in kinds):
                sc += 2
            elif cat == "customer_fde_ownership" and ("fit" in kinds or "experience" in kinds or "automation" in kinds):
                sc += 2
            if sc > 0:
                scored_facts.append((sc, fid, fobj, sorted(set(matched_terms))))

        scored_facts.sort(key=lambda x: x[0], reverse=True)
        top_facts = scored_facts[:3]
        matched_skills = [
            s for s in confirmed_skills
            if _token_hit(s.lower(), req_blob) or any(_token_hit(s.lower(), f[2]["text"].lower()) and s.lower() in req_kws for f in top_facts)
        ]

        evidence_items = [
            {
                "fact_id": fid,
                "source": fobj.get("source", "resume"),
                "matched_terms": mterms,
                "metrics": list(fobj.get("metrics") or []),
                "evidence_text": fobj["text"],
            }
            for _, fid, fobj, mterms in top_facts
        ]

        mapped.append(
            {
                "req_id": req["req_id"],
                "category": req["category"],
                "requirement": req["label"],
                "jd_excerpt": req["jd_excerpt"],
                "jd_keywords": req["keywords"],
                "evidence": evidence_items,
                "fact_ids": [e["fact_id"] for e in evidence_items],
                "verified_skills": matched_skills[:10],
                "has_verified_evidence": bool(evidence_items),
            }
        )
    return mapped


def build_requirement_evidence_plan(
    company: str,
    title: str,
    url: str = "",
    jd_text: str = "",
    about_text: str = "",
    profile: Optional[Dict[str, Any]] = None,
    set_active: bool = True,
) -> Dict[str, Any]:
    """
    Build the complete JD Requirement -> Verified Candidate Evidence plan for an application.
    Automatically hydrates JD text + title from public ATS APIs when `jd_text` is short/empty
    and `url` is a live Greenhouse/Ashby/Lever posting URL.
    """
    if profile is None:
        try:
            from app.services.candidate_truth import load_canonical_profile
            profile = load_canonical_profile()
        except Exception:
            profile = {}

    eff_title = (title or "").strip()
    eff_jd = (jd_text or "").strip()
    if len(eff_jd) < 200 and (url or "").startswith(("http://", "https://")):
        fetched_title, fetched_jd = fetch_ats_jd_from_url(url)
        if fetched_jd and len(fetched_jd) > len(eff_jd):
            eff_jd = fetched_jd
        if fetched_title and not eff_title:
            eff_title = fetched_title

    reqs = extract_jd_requirements(title=eff_title, jd_text=eff_jd, about_text=about_text)
    mapping = map_requirements_to_evidence(reqs, profile=profile)
    plan: Dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "company": (company or "").strip(),
        "title": eff_title,
        "url": (url or "").strip(),
        "jd_chars": len(eff_jd),
        "about_chars": len(about_text or ""),
        "requirements_count": len(reqs),
        "requirement_evidence_map": mapping,
        "answers_audit": [],
    }
    if set_active:
        _ACTIVE_PLAN.clear()
        _ACTIVE_PLAN.update(plan)
    return plan


def get_active_requirement_evidence_plan() -> Dict[str, Any]:
    return dict(_ACTIVE_PLAN)


def format_plan_for_prompt(plan: Optional[Dict[str, Any]] = None, max_items: int = 5) -> str:
    """Format the Requirement -> Evidence mapping concisely for LLM essay / Tier-2 prompts."""
    p = plan or _ACTIVE_PLAN
    mapping = p.get("requirement_evidence_map") or []
    if not mapping:
        return ""
    lines = [
        f"JD REQUIREMENT -> VERIFIED CANDIDATE EVIDENCE MAP ({p.get('company','')} — {p.get('title','')}):"
    ]
    for item in mapping[:max_items]:
        ev_list = item.get("evidence") or []
        if not ev_list:
            continue
        ev_str = " | ".join(f"[{e['fact_id']}] {e['evidence_text']}" for e in ev_list[:2])
        lines.append(
            f"- {item['req_id']} ({item['requirement']}; JD: \"{item['jd_excerpt'][:140]}\") "
            f"=> {ev_str}"
        )
    return "\n".join(lines) if len(lines) > 1 else ""


def record_application_answer(
    question: str,
    answer: str,
    tier: str,
    citations: Optional[List[str]] = None,
    requirements_covered: Optional[List[str]] = None,
    plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Attach an answered question + its citations & covered JD requirements to the active plan."""
    target = plan if plan is not None else _ACTIVE_PLAN
    if not target:
        return {}
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "question": str(question or "")[:300],
        "answer": str(answer or "")[:1200],
        "tier": str(tier or ""),
        "citations": list(citations or []),
        "requirements_covered": list(requirements_covered or []),
    }
    target.setdefault("answers_audit", []).append(entry)
    return entry


def persist_application_answer_plan(
    plan: Optional[Dict[str, Any]] = None,
    output_path: str = DEFAULT_PLANS_LOG_PATH,
) -> str:
    """Persist the application's Requirement -> Evidence mapping + answers audit to JSONL."""
    target = plan if plan is not None else _ACTIVE_PLAN
    if not target:
        return ""
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    record = dict(target)
    record["persisted_at"] = datetime.now(timezone.utc).isoformat()
    with open(output_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return output_path
