"""
Milestone v2.1 Regression Tests — P0 Correctness Fixes & P1 Jobright-Level Grounded Answering.

Covers:
- P0.1: Exact GPA derivation (GMU 3.71, Mumbai 3.3 — never 3.8)
- P0.4: CHALLENGE_BLOCKED terminal parking by canonical posting ID (no relaunch on next scan) + 2-in-24h company pause
- P0.5: Company caps count verified submitted rows only (unverified rows annotated & excluded)
- P0.7: Provisional unconfirmed items (SMS Group, Odoo, D3.js, Android Studio, CloudFormation) uncitable everywhere
- P1.8: JD Requirement -> Verified Candidate Evidence plan built & persisted for audit
- P1.9: Tier-2 novel-question LLM path fires with telemetry (invoked/answered/halted) & citation verification
- P1.10: Multi-part decomposition, no-stub coverage gate in judge + presubmit_review, Whoop pay-range boilerplate guard
- P1.11: Master resume & generalized cover letter hashes untouched
"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.services.candidate_truth import load_canonical_profile, verify_startup_consistency
from app.services.closed_world_qa import (
    _LLM_QA_CACHE,
    _verify_llm_qa_response,
    build_fact_ledger,
    get_tier2_stats,
    reset_tier2_stats,
    solve_closed_world,
)
from app.services.company_cap import CompanyCapTracker
from app.services.grounded_essay import (
    CANDIDATE_FACTS,
    PROVISIONAL_UNCONFIRMED_FACTS,
    PROVISIONAL_UNCITABLE_TERMS,
    check_multipart_coverage,
    decompose_multipart_question,
    verify_grounded_essay,
)
from app.services.label_and_derivation import classify_canonical_question, derive_answer_from_records
from app.services.presubmit_review import run_presubmit_review
from app.services.requirement_evidence import (
    build_requirement_evidence_plan,
    format_plan_for_prompt,
    persist_application_answer_plan,
    record_application_answer,
)
from app.services.retry_queue import RetryQueueManager
from form_filler import DeterministicEngine


class TestP0CorrectnessFixes(unittest.TestCase):
    def test_p0_1_exact_gpa_values_gmu_371_mumbai_33_never_38(self):
        prof = load_canonical_profile()
        self.assertEqual(prof["education"][0]["gpa"], "3.71")
        self.assertEqual(prof["education"][1]["gpa"], "3.3")

        # Default / graduate / GMU GPA -> 3.71
        for q in (
            "GPA",
            "What is your cumulative GPA?",
            "George Mason University GPA",
            "Master's Degree GPA",
            "Graduate GPA — Education",
        ):
            d = derive_answer_from_records(q, profile=prof)
            self.assertIsNotNone(d, q)
            self.assertEqual(d.answer, "3.71", f"{q} -> {d.answer}")
            self.assertNotEqual(d.answer, "3.8")
            self.assertEqual(DeterministicEngine.solve(q, choices=None, is_required=True), "3.71")

        # Undergraduate / Bachelor's / B.E. / Mumbai GPA -> 3.3
        for q in (
            "Undergraduate GPA",
            "University of Mumbai GPA",
            "Bachelor's Degree GPA",
            "B.E. GPA",
        ):
            d = derive_answer_from_records(q, profile=prof)
            self.assertIsNotNone(d, q)
            self.assertEqual(d.answer, "3.3", f"{q} -> {d.answer}")
            self.assertEqual(DeterministicEngine.solve(q, choices=None, is_required=True), "3.3")

    def test_p0_4_challenge_blocked_terminal_parking_prevents_relaunch_until_new_posting_id(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "jobs_seen.db")
            rq = RetryQueueManager(db_path=db_path)

            co = "Jobgether"
            title = "DevSecOps / Python Engineer"
            url_v1 = "https://jobs.lever.co/jobgether/a06ae630-c974-41d2-ac96-ffed0c15f002/apply"

            ok0, _, _ = rq.can_attempt_role(co, title, url_v1)
            self.assertTrue(ok0)
            rq.record_attempt_start(co, title, url_v1)
            rq.record_attempt_result(co, title, url_v1, status="CHALLENGE_BLOCKED", reason="Lever hCaptcha")

            # Same posting ID MUST be blocked on next scan regardless of /apply suffix, query params, or title edit
            variants = [
                (title, url_v1),
                (title, "https://jobs.lever.co/jobgether/a06ae630-c974-41d2-ac96-ffed0c15f002"),
                (title, "https://jobs.lever.co/jobgether/a06ae630-c974-41d2-ac96-ffed0c15f002/apply?lever-source=LinkedIn"),
                ("DevSecOps Python Engineer (Remote)", "https://jobs.lever.co/jobgether/a06ae630-c974-41d2-ac96-ffed0c15f002/apply"),
            ]
            for v_title, v_url in variants:
                can_go, reason, _ = rq.can_attempt_role(co, v_title, v_url)
                self.assertFalse(can_go, f"Parked CHALLENGE_BLOCKED posting relaunched for {v_url}: {reason}")
                self.assertIn("TERMINAL_BLOCKED", reason)

            # Genuinely NEW posting ID IS eligible (not parked by old UUID)
            new_url = "https://jobs.lever.co/jobgether/11111111-2222-3333-4444-555555555555/apply"
            can_new, _, _ = rq.can_attempt_role(co, "Backend Engineer", new_url)
            self.assertTrue(can_new)

            # Company-level circuit breaker: 2 CHALLENGE_BLOCKED within 24h pauses company
            cap_db = os.path.join(td, "autoapply.db")
            cap = CompanyCapTracker(db_path=cap_db)
            cap.record_terminal_halt(co, url_v1, "CHALLENGE_BLOCKED")
            paused1, _ = cap.is_company_paused(co, url_v1)
            self.assertFalse(paused1)
            cap.record_terminal_halt(co, new_url, "CHALLENGE_BLOCKED")
            paused2, msg2 = cap.is_company_paused(co, new_url)
            self.assertTrue(paused2)
            self.assertIn("COMPANY_PAUSED", msg2)

    def test_p0_5_company_caps_count_verified_submitted_rows_only(self):
        with tempfile.TemporaryDirectory() as td:
            cap_db = os.path.join(td, "autoapply.db")
            cap = CompanyCapTracker(db_path=cap_db)
            # Bypass CSV seeding by clearing seeded rows
            with sqlite3.connect(cap_db) as conn:
                conn.execute("DELETE FROM company_submissions")
                # Insert 1 verified submitted (older than 1h cooldown), 1 unverified submitted, 3 submit_failed
                conn.execute(
                    """INSERT INTO company_submissions
                    (company_norm, company_raw, ats_domain, role_title, job_url, applied_at, status, match_reason, verified)
                    VALUES
                    ('acme', 'Acme', 'greenhouse:acme', 'SWE 1', 'https://boards.greenhouse.io/acme/jobs/1', '2026-12-10T10:00:00+00:00', 'submitted', 'Verified', 1),
                    ('acme', 'Acme', 'greenhouse:acme', 'SWE 2', 'https://boards.greenhouse.io/acme/jobs/2', '2026-12-10T11:00:00+00:00', 'submitted', 'The page does not definitively show application confirmation, and the submit button is not present.', 1),
                    ('acme', 'Acme', 'greenhouse:acme', 'SWE 3', 'https://boards.greenhouse.io/acme/jobs/3', '2026-12-10T12:00:00+00:00', 'unverified_submitted', 'Unverified', 0),
                    ('acme', 'Acme', 'greenhouse:acme', 'SWE 4', 'https://boards.greenhouse.io/acme/jobs/4', '2026-12-10T13:00:00+00:00', 'submit_failed', 'Failed', 1)
                    """
                )
                conn.commit()
            # Re-init runs non-destructive annotation migration
            cap2 = CompanyCapTracker(db_path=cap_db)
            capped, reason, cnt = cap2.is_company_capped("Acme", "https://boards.greenhouse.io/acme/jobs/5")
            self.assertFalse(capped)
            self.assertEqual(cnt, 1, f"Expected only 1 verified submitted row counted, got {cnt} ({reason})")

    def test_p0_7_provisional_unconfirmed_items_flagged_and_uncitable(self):
        prof = load_canonical_profile()
        # Flagged in profile.json provisional_unconfirmed with confirmed=False, citable=False
        prov = prof.get("provisional_unconfirmed") or {}
        self.assertFalse(prov.get("confirmed", True))
        self.assertFalse(prov.get("citable", True))

        # Absent from confirmed skills, CANDIDATE_FACTS, and Fact Ledger
        all_skills_low = " ".join(
            str(s).lower()
            for vals in (prof.get("skills") or {}).values()
            if isinstance(vals, list)
            for s in vals
        )
        facts_low = " ".join(f["text"].lower() for f in CANDIDATE_FACTS.values())
        ledger = build_fact_ledger(prof)
        ledger_low = " ".join(f"{k} {v}".lower() for k, v in ledger.items())

        for term in PROVISIONAL_UNCITABLE_TERMS:
            self.assertNotIn(term, all_skills_low, f"Provisional term '{term}' leaked into confirmed skills")
            self.assertNotIn(term, facts_low, f"Provisional term '{term}' leaked into CANDIDATE_FACTS")
            self.assertNotIn(term, ledger_low, f"Provisional term '{term}' leaked into Fact Ledger")

        self.assertIn("EXP_SMS_GROUP", PROVISIONAL_UNCONFIRMED_FACTS)
        self.assertFalse(PROVISIONAL_UNCONFIRMED_FACTS["EXP_SMS_GROUP"]["citable"])

        # Rejected by essay judge & Tier-2 closed-world verifier
        ok_e, errs_e = verify_grounded_essay(
            "At SMS Group, I built ERP workflows in Odoo and CloudFormation dashboards using D3.js and Android Studio. At Amazon Web Services, I built backend services and RESTful APIs.",
            claims=[],
            sources={},
            question="Describe your backend experience",
        )
        self.assertFalse(ok_e)
        self.assertTrue(any("provisional" in e.lower() for e in errs_e), errs_e)

        res_t2 = _verify_llm_qa_response(
            {"answerable": True, "answer": "Odoo and CloudFormation", "citations": ["profile.skills.cloud_and_data"], "reasoning": "test"},
            "What ERP tools have you used?",
            None,
            ledger,
        )
        self.assertIsNone(res_t2)


class TestP1JobrightLevelAnswering(unittest.TestCase):
    def test_p1_8_requirement_evidence_plan_mapping_and_audit_persistence(self):
        jd = (
            "We are hiring a Backend & AI Engineer to build Python FastAPI microservices, "
            "agentic LLM workflows with evaluation guardrails, AWS Step Functions & Lambda data pipelines, "
            "and Kubernetes CI/CD deployments."
        )
        plan = build_requirement_evidence_plan(
            company="Acme AI",
            title="Backend & AI Engineer",
            url="https://jobs.ashbyhq.com/acme/12345678-1234-1234-1234-123456789012/application",
            jd_text=jd,
            set_active=True,
        )
        self.assertGreaterEqual(plan["requirements_count"], 3)
        req_cats = {m["category"] for m in plan["requirement_evidence_map"]}
        self.assertIn("ai_llm_agents", req_cats)
        self.assertIn("cloud_infra_devops", req_cats)

        # Ensure every mapped evidence item is verified & non-provisional
        prompt_str = format_plan_for_prompt(plan)
        self.assertIn("JD REQUIREMENT -> VERIFIED CANDIDATE EVIDENCE MAP", prompt_str)
        for p_term in PROVISIONAL_UNCITABLE_TERMS:
            self.assertNotIn(p_term, prompt_str.lower())

        # Audit persistence
        record_application_answer(
            question="Why Acme AI?",
            answer="Grounded answer.",
            tier="grounded_essay_llm",
            citations=["PROJ_AUTOAPPLY", "EXP_AWS_VALIDATION"],
            requirements_covered=["REQ_AI_LLM_AGENTS"],
            plan=plan,
        )
        with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as tf:
            tmp_path = tf.name
        try:
            persist_application_answer_plan(plan=plan, output_path=tmp_path)
            with open(tmp_path) as f:
                saved = json.loads(f.readline())
            self.assertEqual(saved["company"], "Acme AI")
            self.assertEqual(len(saved["answers_audit"]), 1)
            self.assertEqual(saved["answers_audit"][0]["requirements_covered"], ["REQ_AI_LLM_AGENTS"])
        finally:
            os.unlink(tmp_path)

    def test_p1_9_tier2_novel_question_fires_with_citations_and_telemetry(self):
        reset_tier2_stats()
        _LLM_QA_CACHE.clear()

        def _fake_llm(question, choices, ledger):
            if "step functions" in question.lower():
                return {
                    "answerable": True,
                    "answer": "Amazon Web Services (AWS)",
                    "citations": ["profile.skills.cloud_and_data", "fact.EXP_AWS_VALIDATION"],
                    "reasoning": "Candidate built Step Functions and Lambda validation pipelines at AWS.",
                }
            return {"answerable": False, "answer": "", "citations": [], "reasoning": "Not in candidate record."}

        with patch("app.services.closed_world_qa._call_closed_world_llm", side_effect=_fake_llm):
            # 1. Novel question supported by record -> ANSWERED via Tier-2
            r1 = solve_closed_world(
                "Which cloud platform have you built Step Functions and Lambda pipelines on?",
                choices=["Amazon Web Services (AWS)", "Google Cloud Platform (GCP)", "Microsoft Azure"],
                allow_llm=True,
            )
            self.assertIsNotNone(r1)
            self.assertEqual(r1.answer, "Amazon Web Services (AWS)")
            self.assertEqual(r1.tier, "tier2_llm_verified")
            self.assertIn("profile.skills.cloud_and_data", r1.citations)

            # 2. Novel question absent from record -> HALTED (returns None cleanly)
            r2 = solve_closed_world(
                "Do you have experience certifying DO-178C aerospace avionics software?",
                choices=["Yes", "No"],
                allow_llm=True,
            )
            self.assertIsNone(r2)

        stats = get_tier2_stats()
        self.assertEqual(stats["invoked"], 2)
        self.assertEqual(stats["answered"], 1)
        self.assertEqual(stats["halted"], 1)
        self.assertEqual(len(stats["events"]), 2)
        # Verify presubmit lookup succeeds even when DOM label carries trailing '*'
        from app.services.closed_world_qa import lookup_verified_qa
        self.assertIsNotNone(
            lookup_verified_qa(
                "Which cloud platform have you built Step Functions and Lambda pipelines on?*",
                "Amazon Web Services (AWS)",
            )
        )

    def test_p1_10_multipart_coverage_no_stub_presubmit_gate_and_whoop_pay_boilerplate(self):
        q = "What's the most impressive thing you've built? Tell us what it does, your role, and what was hard about it."
        parts = decompose_multipart_question(q)
        part_ids = {p["part_id"] for p in parts}
        self.assertIn("problem_solved", part_ids)
        self.assertIn("your_role", part_ids)
        self.assertIn("what_was_hard", part_ids)

        # 1. Stub (1 sentence) -> rejected by coverage gate AND presubmit_review
        stub = "I built an AI agent in Python."
        cov_stub = check_multipart_coverage(q, stub)
        self.assertTrue(any("stub" in e.lower() for e in cov_stub), cov_stub)
        rep_stub = run_presubmit_review([{"label": q, "value": stub, "type": "textarea", "required": True}])
        self.assertFalse(rep_stub["passed"])

        # 2. Multi-sentence answer that OMITS "what was hard about it" -> rejected on multi-part coverage
        missing_hard = (
            "I built an Autonomous AI Agent with Verification Gate using Google Antigravity, Python, Playwright, Gemini, and FastAPI. "
            "My role was designing and implementing the SQLite run logger and Telegram evidence receipts."
        )
        cov_miss = check_multipart_coverage(q, missing_hard)
        self.assertTrue(any("what was hard" in e.lower() for e in cov_miss), cov_miss)

        # 3. Complete grounded multi-part answer covering all 3 parts -> PASSES coverage & judge
        complete = (
            "I built an Autonomous AI Agent with Verification Gate using Google Antigravity that generates application answers grounded only in verified source documents. "
            "My role was implementing the end-to-end verification gate, SQLite run logging, and Telegram evidence receipts in Python, Playwright, Gemini, and FastAPI. "
            "The hardest challenge was building a verification gate checking every answer against verified source documents so it cannot invent facts."
        )
        self.assertEqual(check_multipart_coverage(q, complete), [])
        ok_c, errs_c = verify_grounded_essay(complete, claims=[], sources={}, question=q)
        self.assertTrue(ok_c, f"Complete grounded multi-part answer failed judge: {errs_c}")

        # 4. Whoop pay-range boilerplate sentence rejected by judge
        whoop_bad = (
            "Within each range, individual pay is based on factors such as experience and location. "
            "At Amazon Web Services, I built backend services and RESTful APIs."
        )
        ok_w, errs_w = verify_grounded_essay(
            whoop_bad,
            claims=[],
            sources={"company": "Whoop", "jd_text": "WHOOP builds wearable backend services in Python and AWS. " * 10, "about_text": "WHOOP builds wearable performance coaching hardware and software. " * 4},
            question="Why are you interested in working at WHOOP?",
        )
        self.assertFalse(ok_w)
        self.assertTrue(any("boilerplate" in e.lower() for e in errs_w), errs_w)

    def test_p1_11_master_resume_and_cover_letter_hashes_unchanged(self):
        # Resume & cover letter must stay untouched; verify_startup_consistency asserts exact SHA-256 hashes
        truth = verify_startup_consistency(raise_on_mismatch=True)
        self.assertEqual(truth["current_company"], "One Tech IT Solutions LLC")
        self.assertTrue(truth["resume_sha256"].startswith("d590b9c195ad"))
        self.assertTrue(truth["cover_letter_sha256"].startswith("d0cc4c0b239e"))


class TestV21DryRunGeneralRegressions(unittest.TestCase):
    """General regression tests for every class caught during the 20-posting live dry-run."""

    def test_how_did_you_first_learn_routes_to_canonical_source(self):
        res = classify_canonical_question(
            "How did you first learn about Grow Therapy?",
            choices=["Social media ad", "Company Website", "LinkedIn", "Other"],
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.answer, "Company Website")
        self.assertEqual(
            DeterministicEngine.solve("How did you first learn about Grow Therapy?", choices=["LinkedIn", "Other"]),
            "Other",
        )

    def test_current_or_previous_company_employee_returns_no(self):
        q = "Are you a current or previous Pathward employee?"
        self.assertEqual(DeterministicEngine.solve(q, choices=["Yes", "No"]), "No")
        res = classify_canonical_question(q, choices=["Yes", "No"])
        self.assertIsNotNone(res)
        self.assertEqual(res.answer, "No")

    def test_multiselect_work_arrangement_checkboxes_selects_us_compatible_modes(self):
        q = "Which work arrangement(s) would you consider for this role? (Select all that apply)"
        res = classify_canonical_question(q, choices=["Hybrid", "In-office", "Remote"], widget_type="checkbox_group")
        self.assertIsNotNone(res)
        self.assertEqual(set(res.answer), {"Hybrid", "In-office", "Remote"})

    def test_working_out_of_us_office_resolves_yes(self):
        q = "Are you open to working out of our New York office 3x a week?"
        res = classify_canonical_question(q, choices=["Yes", "No"])
        self.assertIsNotNone(res)
        self.assertEqual(res.answer, "Yes")
        self.assertEqual(DeterministicEngine.solve(q, choices=["Yes", "No"]), "Yes")

    def test_standalone_signature_date_returns_today_iso(self):
        ans = DeterministicEngine.solve("Date", choices=None, is_required=True)
        self.assertRegex(str(ans), r"^\d{4}-\d{2}-\d{2}$")

    def test_ai_tools_currently_use_phrasing_passes_presubmit(self):
        q = "Which statement best describes how you currently use AI tools in work/life?*"
        val = "I regularly use AI tools (e.g., ChatGPT, Copilot, Claude, internal AI systems)"
        # Even when immediately preceded by a negative "Have you previously worked at Company?" = "No" question!
        rep = run_presubmit_review([
            {"label": "Have you previously worked at StackAdapt?*", "value": "No", "type": "select", "required": True},
            {"label": q, "value": val, "type": "select", "required": True},
        ])
        self.assertTrue(rep["passed"], f"AI tools dropdown failed presubmit after negative parent: {rep['failures']}")

    def test_us_citizenship_required_screening_question_halts_jd_ineligible(self):
        from app.services.form_guards import FormHaltException
        with self.assertRaises(FormHaltException) as ctx:
            DeterministicEngine.solve("This position requires U.S. citizenship. Are you a U.S. citizen?", choices=["Yes", "No"])
        self.assertEqual(ctx.exception.code, "JD_INELIGIBLE")

    def test_state_dropdown_returns_dc_never_co_substring_collision(self):
        from app.services.universal_registry import UniversalQuestionSolver
        res = UniversalQuestionSolver().solve("State", choices=["AL", "CA", "CO", "DC", "NY", "VA"])
        self.assertEqual(res[0], "DC", f"State dropdown collided with substring: got {res}")

    def test_what_visa_are_you_on_resolves_visa_status_not_no(self):
        q = "If you are or are not currently authorized to work in the US, what visa are you on or will you require?"
        res = classify_canonical_question(q, choices=None)
        self.assertIsNotNone(res)
        self.assertIn("F-1 OPT", res.answer)
        self.assertNotEqual(res.answer.lower(), "no")

    def test_work_out_of_the_us_office_resolves_yes_and_non_us_office_does_not(self):
        res_sf = classify_canonical_question(
            "Can you work out of the San Francisco office 5 days a week?",
            choices=["Yes", "No"],
        )
        self.assertIsNotNone(res_sf)
        self.assertEqual(res_sf.answer, "Yes")
        res_lon = classify_canonical_question(
            "Can you work out of the London office 5 days a week?",
            choices=["Yes", "No"],
        )
        self.assertTrue(res_lon is None or res_lon.answer != "Yes")

    def test_tier2_verified_qa_lookup_ignores_trailing_required_asterisk(self):
        from app.services.closed_world_qa import register_verified_qa, lookup_verified_qa
        register_verified_qa(
            "What is your fluency level with modern coding workflows?",
            "Controlled Delegation to AI & Agentic Workflows",
            ["fact.EXP_ONE_TECH", "fact.PROJ_JOB_SCOUT"],
            tier="tier2_llm",
        )
        hit = lookup_verified_qa(
            "What is your fluency level with modern coding workflows?*",
            "Controlled Delegation to AI & Agentic Workflows",
        )
        self.assertIsNotNone(hit)
        self.assertEqual(hit["citations"], ["fact.EXP_ONE_TECH", "fact.PROJ_JOB_SCOUT"])

    def test_in_office_policy_with_ada_accommodation_clause_not_flagged_as_disability_eeo(self):
        q = (
            "Suno fosters an in-office culture with reasonable flexibility. We will consider requests "
            "for accommodation to this policy and explore reasonable accommodations for physical or "
            "mental disabilities. Please confirm that you have read and understand Suno's in-office "
            "expectations and policy.*"
        )
        rep = run_presubmit_review([{"label": q, "value": "Yes", "type": "toggle", "required": True}])
        self.assertTrue(rep["passed"], f"Policy acknowledgment falsely flagged as EEO disability: {rep['failures']}")


if __name__ == "__main__":
    unittest.main()
