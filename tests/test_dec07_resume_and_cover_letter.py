"""
Tests for Dec 7 resume & cover letter update:
- Resume & cover letter path resolution + fail-loudly on missing files
- Current-company & most-recent-workplace solvers return One Tech IT Solutions LLC
- No solver returns Talviro INC as current employer
- Cover letter attaches on file upload field AND its text inserts on a text field
- No stale markers (Talviro Present, COVID 80%, auto-apply language, PostgreSQL AWS-query wording) remain in any fact source
- ResumeParser extracts all 5 employment history entries with exact dates and Kubernetes/XGBoost skills
"""
import asyncio
import json
import os
import re
import unittest
from unittest.mock import patch

import config
import ai_answer_engine
from app.services.grounded_essay import CANDIDATE_FACTS
from app.services.closed_world_qa import build_fact_ledger, solve_semantic_fact_classes
from app.services.resume_parser import ResumeParser
from form_filler import (
    DeterministicEngine,
    DynamicResumeEngine,
    upload_resume,
    upload_cover_letter,
)


class TestDec07ResumeAndCoverLetter(unittest.TestCase):
    def test_resume_and_cover_letter_paths_resolve_to_new_files(self):
        r_path = config.resolve_resume_path()
        cl_path = config.resolve_cover_letter_path()
        self.assertTrue(r_path.endswith("SiddheshResume.pdf"), f"Unexpected resume path: {r_path}")
        self.assertTrue(os.path.isfile(r_path))
        self.assertTrue(cl_path.endswith("SiddheshSawantCoverLetter.pdf"), f"Unexpected cover letter path: {cl_path}")
        self.assertTrue(os.path.isfile(cl_path))

    def test_missing_resume_file_fails_loudly(self):
        missing = "/tmp/nonexistent_siddhesh_resume_999999.pdf"
        with self.assertRaises(FileNotFoundError):
            config.resolve_resume_path(missing)

        with patch.object(config.settings, "RESUME_PATH", missing), patch.object(config, "RESUME_PATH", missing):
            with self.assertRaises(FileNotFoundError):
                asyncio.run(upload_resume(target=None))

    def test_current_company_and_most_recent_workplace_solvers(self):
        prompts = [
            "Current Company",
            "Current Employer",
            "What is your current company?",
            "Where have you most recently worked?",
            "What is your most recent workplace?",
            "Where do you currently work?",
            "What is your most recent organization?",
        ]
        for q in prompts:
            det_ans = DeterministicEngine.solve(q, None, is_required=True)
            self.assertEqual(det_ans, "One Tech IT Solutions LLC", f"DeterministicEngine failed for: {q}")
            self.assertNotEqual(det_ans, "Talviro INC")

            cw_res = solve_semantic_fact_classes(q, None)
            if cw_res is not None:
                self.assertEqual(cw_res.answer, "One Tech IT Solutions LLC", f"closed_world_qa failed for: {q}")
                self.assertNotEqual(cw_res.answer, "Talviro INC")

        for q in ["Current Company", "Current Employer", "Where have you most recently worked?"]:
            ae_ans = ai_answer_engine.get_ai_answer(q, field_type="text")
            self.assertEqual(ae_ans, "One Tech IT Solutions LLC", f"ai_answer_engine failed for: {q}")

    def test_no_solver_returns_talviro_as_current(self):
        self.assertEqual(ai_answer_engine.CURRENT_COMPANY, "One Tech IT Solutions LLC")
        self.assertNotEqual(ai_answer_engine.CURRENT_COMPANY, "Talviro INC")
        ledger = build_fact_ledger()
        self.assertEqual(ledger.get("profile.current_company"), "One Tech IT Solutions LLC")
        self.assertEqual(ledger.get("derived.most_recent_employer"), "One Tech IT Solutions LLC")
        self.assertNotEqual(ledger.get("derived.most_recent_employer"), "Talviro INC")

    def test_cover_letter_text_inserts_on_text_field(self):
        text = DeterministicEngine.solve("Cover Letter", None, is_required=False)
        self.assertIsNotNone(text)
        self.assertIn("Dear Hiring Manager", text)
        self.assertIn("One Tech IT Solutions", text)
        self.assertIn("FundPilot", text)

        ae_text = ai_answer_engine.get_ai_answer("Please paste your cover letter", field_type="textarea")
        self.assertIn("Dear Hiring Manager", ae_text)

    def test_cover_letter_attaches_on_upload_field_and_text_fills_textarea_playwright(self):
        from playwright.async_api import async_playwright

        async def _run():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(
                    """
                    <html><body>
                      <form>
                        <label for="resume_file">Resume</label>
                        <input id="resume_file" name="resume" type="file" />
                        <label for="cover_letter_file">Cover Letter</label>
                        <input id="cover_letter_file" name="cover_letter" type="file" />
                        <label for="cover_letter_text">Cover Letter Text</label>
                        <textarea id="cover_letter_text" name="cover_letter_text"></textarea>
                      </form>
                    </body></html>
                    """
                )
                r_ok = await upload_resume(page)
                cl_ok = await upload_cover_letter(page)
                r_name = await page.locator("#resume_file").evaluate("el => el.files[0] ? el.files[0].name : ''")
                cl_name = await page.locator("#cover_letter_file").evaluate("el => el.files[0] ? el.files[0].name : ''")

                cl_text = DeterministicEngine.solve("Cover Letter Text", None, is_required=False)
                await page.locator("#cover_letter_text").fill(cl_text)
                readback = await page.locator("#cover_letter_text").input_value()
                await browser.close()
                return r_ok, cl_ok, r_name, cl_name, readback

        r_ok, cl_ok, r_name, cl_name, readback = asyncio.run(_run())
        self.assertTrue(r_ok)
        self.assertTrue(cl_ok)
        self.assertEqual(r_name, "SiddheshResume.pdf")
        self.assertEqual(cl_name, "SiddheshSawantCoverLetter.pdf")
        self.assertIn("Dear Hiring Manager", readback)
        self.assertIn("One Tech IT Solutions", readback)

    def test_no_stale_markers_in_any_fact_source(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "profile.json"), "r", encoding="utf-8") as f:
            profile_raw = f.read()
        profile_obj = json.loads(profile_raw)

        facts_blob = "\n".join(v.get("text", "") for v in CANDIDATE_FACTS.values())
        ledger_blob = "\n".join(f"{k}: {v}" for k, v in build_fact_ledger().items())
        dre_blob = "\n".join(ans for _, ans in DynamicResumeEngine.RESUME_DOMAINS)
        ae_blob = "\n".join([
            ai_answer_engine.CURRENT_COMPANY,
            ai_answer_engine.CURRENT_LOCATION,
            ai_answer_engine.CURRENT_EXPERIENCE_DESCRIPTION,
            ai_answer_engine.PREVIOUS_EXPERIENCE_DESCRIPTION,
            ai_answer_engine.RESUME_TEXT,
        ])

        all_blobs = {
            "profile.json": profile_raw,
            "CANDIDATE_FACTS": facts_blob,
            "closed_world_qa_ledger": ledger_blob,
            "DynamicResumeEngine": dre_blob,
            "ai_answer_engine": ae_blob,
        }

        stale_patterns = [
            (r"Talviro[^.\n]*Present", "Talviro marked as Present"),
            (r"\b80%", "Stale COVID 80% claim"),
            (r"applies to jobs on my behalf|applies to jobs on Greenhouse", "Stale auto-apply wording"),
            (r"Redshift and PostgreSQL", "Stale PostgreSQL AWS-query wording"),
        ]
        for source_name, blob in all_blobs.items():
            for pat, desc in stale_patterns:
                self.assertIsNone(
                    re.search(pat, blob, re.IGNORECASE),
                    f"Stale marker ({desc}) found in {source_name}",
                )

        # Verify current location stayed Washington, DC (never Miami or NJ)
        self.assertEqual(profile_obj["personal_info"]["location"], "Washington, District of Columbia, United States")
        self.assertEqual(ai_answer_engine.CURRENT_LOCATION, "Washington, District of Columbia, United States")

        # Verify new facts are grounded
        self.assertIn("EXP_ONE_TECH", CANDIDATE_FACTS)
        self.assertIn("PROJ_FUNDPILOT", CANDIDATE_FACTS)
        self.assertIn("Kubernetes", CANDIDATE_FACTS["SKILLS_STACK"]["text"])
        self.assertIn("XGBoost", CANDIDATE_FACTS["SKILLS_STACK"]["text"])

    def test_resume_parser_extracts_employment_history_from_new_pdf(self):
        parser = ResumeParser()
        parsed = parser.parse_pdf(config.resolve_resume_path())
        self.assertTrue(parsed["success"])
        sd = parser.extract_structured_data(parsed["raw_text"])
        hist = sd["employment_history"]
        self.assertEqual(len(hist), 5)
        self.assertEqual(hist[0]["company"], "One Tech IT Solutions LLC")
        self.assertEqual(hist[0]["start_date"], "Dec 2026")
        self.assertTrue(hist[0]["is_current"])
        self.assertEqual(hist[1]["company"], "Talviro INC")
        self.assertEqual(hist[1]["start_date"], "Jun 2026")
        self.assertEqual(hist[1]["end_date"], "Nov 2026")
        self.assertFalse(hist[1]["is_current"])
        self.assertEqual(hist[2]["company"], "Amazon Web Services")
        self.assertEqual(hist[2]["start_date"], "Mar 2025")
        self.assertEqual(hist[2]["end_date"], "Mar 2026")
        self.assertEqual(hist[3]["company"], "George Mason University")
        self.assertEqual(hist[3]["start_date"], "Jun 2024")
        self.assertEqual(hist[3]["end_date"], "Feb 2025")
        self.assertEqual(hist[4]["company"], "Subhash Construction")
        self.assertEqual(hist[4]["start_date"], "Jan 2021")
        self.assertEqual(hist[4]["end_date"], "Jan 2022")
        self.assertIn("Kubernetes", sd["skills"])
        self.assertIn("XGBoost", sd["skills"])


if __name__ == "__main__":
    unittest.main()
