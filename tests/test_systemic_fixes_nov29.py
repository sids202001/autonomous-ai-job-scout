"""
Systemic Root-Cause Fix Tests (Nov 29, 2026)

Covers the 5 systemic architectural fixes:
1. Citation-Verified Closed-World Q&A Layer (app/services/closed_world_qa.py)
   - Tier 1 semantic fact classes (Snowflake workplace, Benchling AI tools, Zip education status,
     Akuna currently-pursuing truthful halt, Method employment status, Taxreliefadvocates relatives,
     Sierra truthfulness attestation)
   - Tier 2 citation-verified LLM mechanical verifier (accepts cited exact answers; rejects
     hallucinated citations, invented choices, false US citizenship, false enrollment, banned
     sources, non-US offices, unowned tech, fabricated metrics)
   - Hard-limit guard (age/DOB, self-ratings, travel industry, video uploads)
   - Presubmit review integration (verified closed-world answers pass deterministically)
2. General Office-Location Selection & Relocation Ordering (app/services/form_guards.py)
   - Brainco single-choice & multi-choice office questions (US only, never Dubai/London, never
     hijacked by RELOCATION_OPTION_MISSING)
   - Graphcore / Plaid / Gecko Robotics / Writer proximity preservation
   - Removal of blind len(choices)==1 shortcut in DeterministicEngine
3. Contact-Field SMS-Consent Phone Mismatch Fix (app/services/llm_verifier.py)
   - Ramp / Crusoe SMS consent radio with 'Phone' label does not overwrite tel input
4. Retry-Lock Self-Abort Fix & Stranded Recovery (app/services/retry_queue.py)
   - allow_in_progress_retry prevents retry worker self-abort
   - recover_stranded_retries self-heals Graphcore-style stranded QUEUED_FOR_RETRY rows
   - EMPLOYER_CAP_BLOCKED resolves terminally (Braintrust)
"""

import asyncio
import os
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from app.services.closed_world_qa import (
    build_fact_ledger,
    is_hard_limit_question,
    lookup_verified_qa,
    solve_closed_world,
    _verify_llm_qa_response,
)
from app.services.form_guards import (
    FormHaltException,
    is_current_location_or_proximity_question,
    is_office_location_choice_question,
    is_relocation_willingness_question,
    solve_office_preference_multi,
    solve_office_preference_question,
)
from app.services.presubmit_review import run_presubmit_review
from app.services.retry_queue import RetryQueueManager
from form_filler import DeterministicEngine, GeminiSolver


class TestClosedWorldQA(unittest.TestCase):
    def test_snowflake_most_recent_workplace_any_phrasing(self):
        for q in [
            "Where have you most recently worked?",
            "What was your last place of employment?",
            "Where do you currently work?",
            "What is your most recent organization?",
        ]:
            ans = DeterministicEngine.solve(q, None, is_required=True)
            self.assertEqual(ans, "One Tech IT Solutions LLC", f"Failed for phrasing: {q}")

    def test_benchling_ai_tools_question_grounded(self):
        q = "What AI tools are you currently using today and how are you using them?"
        ans = DeterministicEngine.solve(q, None, is_required=True)
        self.assertIsNotNone(ans)
        self.assertIn("Claude", ans)
        self.assertIn("MCP", ans)
        # Verify presubmit_review accepts the citation-verified closed-world answer
        rev = run_presubmit_review([{"label": q, "value": ans, "type": "textarea", "required": True}])
        self.assertTrue(rev["passed"], f"Presubmit review rejected grounded AI tools answer: {rev['summary']}")

    def test_zip_education_status_picks_completed_never_enrolled(self):
        q = "What is your current education status?"
        choices = [
            "I have completed my undergraduate degree",
            "I am currently enrolled in an undergraduate program",
            "I am currently enrolled in a higher education program but can work a full time job",
            "I am currently enrolled in a higher education program and cannot work a full time job",
        ]
        ans = DeterministicEngine.solve(q, choices, is_required=True)
        self.assertEqual(ans, "I have completed my undergraduate degree")
        rev = run_presubmit_review([{"label": q, "value": ans, "type": "select", "required": True}])
        self.assertTrue(rev["passed"], f"Presubmit review failed: {rev['summary']}")

    def test_akuna_currently_pursuing_without_completed_option_refuses_to_lie(self):
        q = "What education level are you currently pursuing?"
        choices = ["Bachelors", "Masters", "PhD"]
        # Must NOT falsely claim candidate is currently pursuing a degree when graduated May 2024
        res = solve_closed_world(q, choices=choices, allow_llm=False)
        self.assertIsNone(res)

    def test_akuna_currently_pursuing_with_none_option_picks_none(self):
        q = "What education level are you currently pursuing?"
        choices = ["Bachelors", "Masters", "PhD", "Not currently pursuing a degree"]
        ans = DeterministicEngine.solve(q, choices, is_required=True)
        self.assertEqual(ans, "Not currently pursuing a degree")

    def test_method_employment_status_choice_semantics(self):
        q = "Employment Status"
        choices = [
            "I'm authorized to work in the United States",
            "I'm looking for visa sponsorship",
        ]
        ans = DeterministicEngine.solve(q, choices, is_required=True)
        self.assertEqual(ans, "I'm looking for visa sponsorship")

    def test_taxreliefadvocates_relatives_or_friends_at_company(self):
        q = "Do you have any relatives or friends currently working at the company?"
        ans = DeterministicEngine.solve(q, ["Yes", "No"], is_required=True)
        self.assertEqual(ans, "No")

    def test_sierra_truthfulness_attestation(self):
        q = (
            "Trust is one of Sierra’s values. I confirm that the information I provide is true, "
            "complete, and reflects my own experience and thinking, and I understand that an offer "
            "may be withdrawn, or employment ended, if Sierra learns otherwise."
        )
        ans = DeterministicEngine.solve(q, ["Yes", "No"], is_required=True)
        self.assertEqual(ans, "Yes")

    def test_hard_limits_always_blocked(self):
        for q in [
            "What is your current age?",
            "Based on your current impression, how would you rate Plaid’s position in AI compared to other tech companies?",
            "Please send us a 30-second video or voice recording stating your full name",
        ]:
            is_hl, _ = is_hard_limit_question(q)
            self.assertTrue(is_hl, f"Hard limit missed for: {q}")

    def test_tier2_llm_citation_verifier_accepts_and_rejects_strictly(self):
        ledger = build_fact_ledger()
        # 1. Valid cited answer -> PASS
        ok = _verify_llm_qa_response(
            {
                "answerable": True,
                "answer": "Talviro INC",
                "citations": ["profile.current_company"],
                "reasoning": "Current company in profile.json.",
            },
            "Who is your latest employer?",
            None,
            ledger,
        )
        self.assertIsNotNone(ok)
        self.assertEqual(ok.answer, "Talviro INC")

        # 2. Hallucinated citation key -> REJECT
        bad_cite = _verify_llm_qa_response(
            {
                "answerable": True,
                "answer": "Talviro INC",
                "citations": ["profile.fake_hallucinated_key"],
                "reasoning": "Made up.",
            },
            "Who is your latest employer?",
            None,
            ledger,
        )
        self.assertIsNone(bad_cite)

        # 3. Invented choice not in choices -> REJECT
        bad_choice = _verify_llm_qa_response(
            {
                "answerable": True,
                "answer": "Maybe",
                "citations": ["profile.compliance_and_eeo.authorized_to_work_us"],
                "reasoning": "Not in options.",
            },
            "Are you eligible?",
            ["Yes", "No"],
            ledger,
        )
        self.assertIsNone(bad_choice)

        # 4. False US citizen claim -> REJECT
        bad_citizen = _verify_llm_qa_response(
            {
                "answerable": True,
                "answer": "U.S. Citizen",
                "citations": ["profile.compliance_and_eeo.authorized_to_work_us"],
                "reasoning": "Wrong.",
            },
            "What is your citizenship status?",
            ["U.S. Citizen", "Visa Holder"],
            ledger,
        )
        self.assertIsNone(bad_citizen)

        # 5. False non-US office -> REJECT
        bad_office = _verify_llm_qa_response(
            {
                "answerable": True,
                "answer": "London, UK",
                "citations": ["profile.relocation_willing"],
                "reasoning": "Wrong.",
            },
            "Which office location?",
            ["London, UK", "Dubai, UAE"],
            ledger,
        )
        self.assertIsNone(bad_office)

        # 6. Banned LinkedIn source -> REJECT
        bad_src = _verify_llm_qa_response(
            {
                "answerable": True,
                "answer": "LinkedIn",
                "citations": ["profile.preferences.how_did_you_hear"],
                "reasoning": "Wrong.",
            },
            "Where did you hear about this job?",
            ["LinkedIn", "Other"],
            ledger,
        )
        self.assertIsNone(bad_src)

    def test_gemini_solver_uses_tier2_verified_qa_and_fails_closed(self):
        solver = GeminiSolver()
        q = "Which programming language do you primarily write backend services in?"
        choices = ["Python", "Ruby", "PHP"]
        with patch.dict(os.environ, {"CLOSED_WORLD_QA_DISABLE_LLM": "0"}), \
             patch("app.services.closed_world_qa._call_closed_world_llm") as mock_llm:
            mock_llm.return_value = {
                "answerable": True,
                "answer": "Python",
                "citations": ["profile.skills.programming_languages"],
                "reasoning": "Python is the first listed programming language.",
            }
            ans = solver.solve(q, choices, is_required=True)
            self.assertEqual(ans, "Python")
            self.assertIsNotNone(lookup_verified_qa(q, "Python"))

        # Unanswerable must still fail closed with UNMAPPED_SCREENING_QUESTION
        q_unk = "What is your favorite brand of espresso machine?"
        with patch.dict(os.environ, {"CLOSED_WORLD_QA_DISABLE_LLM": "0"}), \
             patch("app.services.closed_world_qa._call_closed_world_llm") as mock_llm:
            mock_llm.return_value = {"answerable": False, "answer": "", "citations": [], "reasoning": "Not in ledger."}
            with self.assertRaises(FormHaltException) as ctx:
                solver.solve(q_unk, ["Breville", "La Marzocco"], is_required=True)
            self.assertEqual(ctx.exception.code, "UNMAPPED_SCREENING_QUESTION")


class TestOfficeLocationAndRelocationRules(unittest.TestCase):
    def test_brainco_single_office_not_hijacked_by_relocation_willingness(self):
        q = "Our teams work in the office 3 days a week. Which of our office locations would you be open to working from? (Select all that apply)"
        choices = ["San Francisco, CA"]
        self.assertTrue(is_office_location_choice_question(q, choices))
        self.assertFalse(is_relocation_willingness_question(q, choices))
        self.assertFalse(is_current_location_or_proximity_question(q, choices))
        self.assertEqual(DeterministicEngine.solve(q, choices, is_required=True), "San Francisco, CA")

    def test_brainco_multi_country_selects_only_us_offices_never_dubai_or_london(self):
        q = "Our team is located across multiple locations. Which of our office locations would you be open to working from? (Select all that apply)"
        choices = ["Dubai, UAE", "London, UK", "New York, NY, USA", "San Francisco, CA, USA"]
        selected = solve_office_preference_multi(q, choices)
        self.assertEqual(selected, ["New York, NY, USA", "San Francisco, CA, USA"])
        self.assertNotIn("Dubai, UAE", selected)
        self.assertNotIn("London, UK", selected)

    def test_plaid_preferred_location_picks_dc_first_excludes_non_us(self):
        q = "Preferred Location"
        choices = [
            "San Francisco HQ",
            "New York City Office",
            "Washington DC Office",
            "Remote US",
            "Remote Canada",
            "London Office",
            "Amsterdam Office",
        ]
        self.assertEqual(solve_office_preference_question(q, choices), "Washington DC Office")

    def test_non_us_only_offices_return_none(self):
        q = "Which of our office locations would you be open to working from?"
        choices = ["London, UK", "Dubai, UAE", "Remote Canada"]
        self.assertIsNone(solve_office_preference_multi(q, choices))
        self.assertIsNone(solve_office_preference_question(q, choices))

    def test_gecko_robotics_office_willingness_answered_yes(self):
        q = "Office location requirement"
        choices = [
            "Yes, I am able and willing to work in the office location listed in the job description.",
            "No, I am unable and/or unwilling to work in the office location listed in the job description.",
        ]
        self.assertFalse(is_current_location_or_proximity_question(q, choices))
        self.assertTrue(is_relocation_willingness_question(q, choices))
        ans = DeterministicEngine.solve(q, choices, is_required=True)
        self.assertTrue(ans.startswith("Yes"))

    def test_writer_50_mile_proximity_still_halts(self):
        q = "Are you located within 50 miles of one of the following office hubs?"
        choices = ["San Francisco - Union Square", "New York City - Midtown"]
        self.assertFalse(is_office_location_choice_question(q, choices))
        self.assertTrue(is_current_location_or_proximity_question(q, choices))
        with self.assertRaises(FormHaltException) as ctx:
            DeterministicEngine.solve(q, choices, is_required=True)
        self.assertEqual(ctx.exception.code, "HUB_NOT_NEAR_RESIDENCE")

    def test_single_choice_no_longer_blindly_returns_arbitrary_option(self):
        # Previously len(choices)==1 blindly returned 'Dubai, UAE' and 'Still Student?'
        self.assertIsNone(DeterministicEngine.solve("Random custom group", ["Dubai, UAE"], is_required=False))
        self.assertIsNone(DeterministicEngine.solve("Education History", ["Still Student?"], is_required=False))
        # Explicit single-choice acknowledgement still works
        self.assertEqual(DeterministicEngine.solve("Notice", ["I acknowledge"], is_required=True), "I acknowledge")


class TestPhoneSmsConsentVerifierFix(unittest.TestCase):
    def test_ramp_and_crusoe_sms_consent_radio_does_not_cause_phone_mismatch(self):
        from app.services.llm_verifier import llm_pre_submit_audit

        fake_state = {
            "fields": [
                {"tag": "input", "type": "text", "name": "name", "label": "Full Name", "value": "Siddhesh Santosh Sawant", "required": True},
                {"tag": "input", "type": "email", "name": "email", "label": "Email", "value": "siddheshs202001@gmail.com", "required": True},
                {"tag": "input", "type": "tel", "name": "phone", "label": "Phone Number", "value": "(445) 208-2299", "required": True},
                # Ashby SMS consent radio sharing the 'Phone' card label!
                {"tag": "input", "type": "radio", "name": "sms_consent", "label": "Phone", "value": "Yes - I consent to receiving SMS text messages", "required": False},
            ],
            "resume_attached": True,
            "extraction_error": None,
        }
        profile = {
            "personal_info": {
                "full_name": "Siddhesh Santosh Sawant",
                "email": "siddheshs202001@gmail.com",
                "phone": "(445) 208-2299",
            }
        }
        with patch("app.services.llm_verifier.extract_form_state", new=AsyncMock(return_value=fake_state)), \
             patch("app.services.llm_verifier.call_llm_json", new=AsyncMock(return_value={"approved": True, "reason": "All fields valid", "issues": []})):
            mock_page = AsyncMock()
            ok, reason, issues = asyncio.run(llm_pre_submit_audit(mock_page, profile, "/tmp/test_sms_consent_ss.png"))
            self.assertTrue(ok, f"False phone mismatch returned: {reason} ({issues})")
            self.assertEqual(issues, [])


class TestRetryLockAndStrandedRecovery(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_retry.db")
        self.mgr = RetryQueueManager(db_path=self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_retry_worker_does_not_self_abort_on_retrying_lock(self):
        t0 = 1_700_000_000.0
        self.mgr.record_attempt_start("Graphcore Early Careers", "Graduate Engineer", "https://boards.greenhouse.io/graphcore/jobs/8893623002")
        self.mgr.record_attempt_result(
            "Graphcore Early Careers", "Graduate Engineer", "https://boards.greenhouse.io/graphcore/jobs/8893623002",
            status="FAILED", reason="Submit button still visible", current_time=t0
        )
        t_after = t0 + 4 * 3600 + 60
        pending = self.mgr.get_pending_retries(current_time=t_after)
        self.assertEqual(len(pending), 1)
        qid = pending[0]["queue_id"]

        # Worker marks retrying
        self.mgr.mark_retry_in_progress(qid)

        # External scanner is STILL blocked from duplicating
        can_ext, reason_ext, _ = self.mgr.can_attempt_role(
            "Graphcore Early Careers", "Graduate Engineer", "https://boards.greenhouse.io/graphcore/jobs/8893623002",
            current_time=t_after, allow_in_progress_retry=False,
        )
        self.assertFalse(can_ext)
        self.assertIn("RETRY_IN_PROGRESS", reason_ext)

        # Retry worker itself is ALLOWED (no self-abort!)
        can_wrk, reason_wrk, att = self.mgr.can_attempt_role(
            "Graphcore Early Careers", "Graduate Engineer", "https://boards.greenhouse.io/graphcore/jobs/8893623002",
            current_time=t_after, allow_in_progress_retry=True,
        )
        self.assertTrue(can_wrk)
        self.assertEqual(att, 2)
        self.assertIn("ELIGIBLE_RETRY_WORKER", reason_wrk)

    def test_recover_stranded_graphcore_row_re_enqueues_automatically(self):
        now = time.time()
        self.mgr.record_attempt_start("Graphcore Early Careers", "Graduate Engineer, System Validation", "https://job-boards.greenhouse.io/graphcore-early-careers/jobs/8893623002")
        self.mgr.record_attempt_result(
            "Graphcore Early Careers", "Graduate Engineer, System Validation", "https://job-boards.greenhouse.io/graphcore-early-careers/jobs/8893623002",
            status="FAILED", reason="Submit button still visible", current_time=now - 5 * 3600
        )
        # Simulate prior self-abort deleting the retry_queue row while leaving role_attempts stranded (5h old)
        from datetime import datetime, timezone, timedelta
        five_hours_ago = (datetime.fromtimestamp(now, tz=timezone.utc) - timedelta(hours=5)).isoformat()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM retry_queue")
            conn.execute("UPDATE role_attempts SET last_attempt_at = ?", (five_hours_ago,))
            conn.commit()
        self.assertEqual(self.mgr.get_pending_retries(current_time=now), [])

        recovered = self.mgr.recover_stranded_retries(current_time=now)
        self.assertEqual(recovered, 1)
        pending = self.mgr.get_pending_retries(current_time=now)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["company"], "Graphcore Early Careers")

    def test_employer_cap_blocked_resolves_terminally_never_queued(self):
        self.mgr.record_attempt_start("Braintrust", "GTM Engineer", "https://jobs.ashbyhq.com/Braintrust/65e834aa-ef60-45de-aed6-bc0fe9066f09/application")
        queued, code = self.mgr.record_attempt_result(
            "Braintrust", "GTM Engineer", "https://jobs.ashbyhq.com/Braintrust/65e834aa-ef60-45de-aed6-bc0fe9066f09/application",
            status="EMPLOYER_CAP_BLOCKED", reason="Candidate application limit reached"
        )
        self.assertFalse(queued)
        self.assertIn("TERMINAL_BLOCKED", code)
        info = self.mgr.get_role_attempt_info("Braintrust", "GTM Engineer", "https://jobs.ashbyhq.com/Braintrust/65e834aa-ef60-45de-aed6-bc0fe9066f09/application")
        self.assertEqual(info["terminal"], 1)
        self.assertEqual(self.mgr.get_pending_retries(current_time=time.time() + 10 * 3600), [])


if __name__ == "__main__":
    unittest.main()
