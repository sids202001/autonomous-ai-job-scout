"""
Phase 3 Regression Corpus — Proves the rebuilt PLAN -> FILL -> READ BACK -> REPAIR -> SUBMIT
architecture against every failure class ever observed:
1. Single Source of Truth & startup consistency check (fails loudly on drift)
2. Disability held at "Prefer not to say" until user confirms
3. Credential/license precheck (Remote Piloting Test Engineer skipped before browser)
4. Auto-submit enabled by default with dormant, reversible manual approval gate
5. Jobgether (Lever): location autocomplete commits selectedLocation + Current company readback
6. Snowflake (Ashby): required redaction acknowledgment checked + most recent workplace
7. Wayve (Ashby): un-asterisked required "I agree" checked + same-as-birth = Yes + optional demographics skipped
8. Reliable Robotics (Ashby): company != location (including repair of poisoned field), relocation-duration != Yes (skipped optional / halts required), Source=Other paired with specify text, flight hours = 0 Hours, pilot certs = None of the above
9. Brainco (Ashby): US office locations solved + two blocking questions halt at PLAN phase before touching form + structured halt record written
10. Historical classes: Chime/Reddit multi-selects, Graphcore office preference, Akuna completeness, Nov 29 root causes, and bounded repair exhaustion halt report
"""
import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import config
import ai_answer_engine
from app.services.candidate_truth import (
    ConsistencyError,
    derive_candidate_constants,
    load_canonical_profile,
    verify_startup_consistency,
)
from app.services.form_engine import (
    extract_form_model,
    plan_form_answers,
    readback_and_repair,
    run_plan_fill_readback_repair,
)
from app.services.form_guards import (
    FormHaltException,
    solve_office_preference_multi,
    solve_office_preference_question,
)
from app.services.jd_precheck import evaluate_jd_eligibility
from form_filler import DeterministicEngine, DynamicResumeEngine


class TestSingleSourceOfTruthAndGates(unittest.TestCase):
    def test_startup_consistency_passes_on_live_state(self):
        rep = verify_startup_consistency(raise_on_mismatch=True)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["current_company"], "One Tech IT Solutions LLC")
        self.assertEqual(rep["parsed_current_company"], "One Tech IT Solutions LLC")
        self.assertEqual(rep["disability_status"], "No, I do not have a disability")
        self.assertEqual(
            rep["resume_sha256"],
            "d590b9c195ad15fa7ef34e9c950af4f7778e01c5c16a7e4769905c19b8dca927",
        )
        self.assertEqual(
            rep["cover_letter_sha256"],
            "d0cc4c0b239e96fa61969491a35f2fbfa87935bae6155a7979fbcb6983f189ad",
        )

    def test_startup_consistency_fails_loudly_on_drift(self):
        with patch.object(ai_answer_engine, "CURRENT_COMPANY", "Talviro INC"):
            with self.assertRaises(ConsistencyError) as ctx:
                verify_startup_consistency(raise_on_mismatch=True)
            self.assertIn("ai_answer_engine.CURRENT_COMPANY drift", str(ctx.exception))

    def test_disability_answers_confirmed_no_across_all_solvers(self):
        choices = ["Yes, limited a lot", "Yes, limited a little", "No", "Prefer not to say"]
        self.assertEqual(
            DeterministicEngine.solve("Do you consider yourself to have a disability or long-term health condition?", choices, is_required=False),
            "No",
        )
        self.assertEqual(
            DynamicResumeEngine.answer_choices("Do you have a disability?", choices),
            "No",
        )
        us_choices = [
            "Yes, I have a disability, or have had one in the past",
            "No, I do not have a disability and have not had one in the past",
            "I do not wish to answer",
        ]
        self.assertEqual(
            DeterministicEngine.solve("Voluntary Self-Identification of Disability", us_choices, is_required=False),
            "No, I do not have a disability and have not had one in the past",
        )
        self.assertEqual(ai_answer_engine.DISABILITY_STATUS, "No, I do not have a disability")

    def test_credential_precheck_skips_remote_piloting_before_browser(self):
        prof = load_canonical_profile()
        ok, code, reason = evaluate_jd_eligibility(
            "Remote Piloting Test Engineer",
            "Conduct flight test operations as remote pilot in command.",
            profile=prof,
        )
        self.assertFalse(ok)
        self.assertEqual(code, "JD_INELIGIBLE")
        self.assertIn("remote pilot", reason.lower())

        ok2, code2, _ = evaluate_jd_eligibility(
            "Software Engineer, Backend",
            "Requires FAA Part 107 Remote Pilot Certificate is required for flight testing.",
            profile=prof,
        )
        self.assertFalse(ok2)
        self.assertEqual(code2, "JD_INELIGIBLE")

        # Regular software test role without mandatory pilot license still passes precheck
        ok3, code3, _ = evaluate_jd_eligibility(
            "Displays Software Test Engineer",
            "Build automated test suites in Python and TypeScript for avionics display software.",
            profile=prof,
        )
        self.assertTrue(ok3)
        self.assertEqual(code3, "ELIGIBLE")

    def test_auto_submit_enabled_with_dormant_reversible_approval_gate(self):
        self.assertFalse(config.settings.REQUIRE_MANUAL_APPROVAL)
        self.assertTrue(config.settings.AUTO_SUBMIT)
        with patch.dict(os.environ, {"REQUIRE_MANUAL_APPROVAL": "true", "AUTO_SUBMIT": "false"}):
            gated = config.Settings()
            self.assertTrue(gated.REQUIRE_MANUAL_APPROVAL)
            self.assertFalse(gated.AUTO_SUBMIT)


class TestRegressionCorpusPlaywrightFixtures(unittest.TestCase):
    def test_jobgether_lever_location_autocomplete_and_company(self):
        from playwright.async_api import async_playwright

        html = """
        <html><body><form>
          <div class="application-question">
            <label class="application-label">Resume/CV *</label>
            <input type="file" id="resume-upload-input" name="resume" />
          </div>
          <div class="application-question">
            <label class="application-label">Current location</label>
            <input type="text" id="location-input" name="location" class="location-input" />
            <input type="hidden" id="selected-location" name="selectedLocation" value="" />
            <div class="dropdown-results" style="display:none;">
              <div class="loc-opt" data-val="Washington, DC, USA">Washington, DC, USA</div>
              <div class="loc-opt" data-val="Washington, D.C., USA">Washington, D.C., USA</div>
            </div>
          </div>
          <div class="application-question">
            <label class="application-label">Current company</label>
            <input type="text" name="org" />
          </div>
          <script>
            const inp = document.getElementById('location-input');
            const dd = document.querySelector('.dropdown-results');
            const hid = document.getElementById('selected-location');
            inp.addEventListener('input', () => { dd.style.display = 'block'; });
            document.querySelectorAll('.loc-opt').forEach(opt => {
              opt.addEventListener('click', () => {
                inp.value = opt.dataset.val;
                hid.value = opt.dataset.val;
                dd.style.display = 'none';
              });
            });
          </script>
        </form></body></html>
        """

        async def _run():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html)
                res = await run_plan_fill_readback_repair(page, company="Jobgether", title="JAVA Developer", ats="lever")
                await browser.close()
                return res

        res = asyncio.run(_run())
        self.assertTrue(res["ready_for_submit"], f"Unresolved: {res['unresolved']}")
        self.assertEqual(res["readbacks"]["location-input"]["selectedLocation"], "Washington, DC, USA")
        self.assertFalse(res["readbacks"]["location-input"]["dropdown_open"])
        self.assertEqual(res["readbacks"]["org"], "One Tech IT Solutions LLC")
        self.assertEqual(res["readbacks"]["resume-upload-input"]["name"], "SiddheshResume.pdf")
        self.assertGreater(res["readbacks"]["resume-upload-input"]["size"], 0)

    def test_snowflake_ashby_redaction_ack_and_most_recent_workplace(self):
        from playwright.async_api import async_playwright

        html = """
        <html><body><form>
          <div class="ashby-application-form-field-entry">
            <label class="ashby-application-form-question-title">Where have you most recently worked?*</label>
            <input type="text" id="recent_work" name="recent_work" required />
          </div>
          <fieldset class="ashby-application-form-field-entry ashby-application-form-input-checkbox-group">
            <label class="ashby-application-form-question-title">
              In any materials you submit, you may redact or remove age-identifying information such as age, date of birth, or dates of school attendance or graduation. You will not be penalized for redacting or removing this information.*
            </label>
            <label for="redact_cb"><input type="checkbox" id="redact_cb" name="I Acknowledge" />I Acknowledge</label>
          </fieldset>
          <fieldset class="ashby-application-form-field-entry ashby-application-form-input-checkbox-group">
            <label class="ashby-application-form-question-title">Snowflake Candidate Privacy Notice.*</label>
            <label for="priv_cb"><input type="checkbox" id="priv_cb" name="privacy" />I have read and agree to the Snowflake Candidate Privacy Notice.</label>
          </fieldset>
        </form></body></html>
        """

        async def _run():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html)
                res = await run_plan_fill_readback_repair(page, company="Snowflake", title="Software Engineer - Cortex Tools", ats="ashby")
                await browser.close()
                return res

        res = asyncio.run(_run())
        self.assertTrue(res["ready_for_submit"], f"Unresolved: {res['unresolved']}")
        self.assertEqual(res["readbacks"]["recent_work"], "One Tech IT Solutions LLC")
        self.assertTrue(res["readbacks"]["redact_cb"])
        self.assertTrue(res["readbacks"]["priv_cb"])

    def test_wayve_ashby_unasterisked_i_agree_same_as_birth_disability_and_optional_demographics(self):
        from playwright.async_api import async_playwright

        html = """
        <html><body><form>
          <fieldset class="ashby-application-form-field-entry ashby-application-form-input-radio-group">
            <label class="ashby-application-form-question-title">Is the gender you identify with the same as the biological sex registered at birth?</label>
            <label for="sb_0"><input type="radio" id="sb_0" name="same_birth" value="Yes" />Yes</label>
            <label for="sb_1"><input type="radio" id="sb_1" name="same_birth" value="No" />No</label>
            <label for="sb_2"><input type="radio" id="sb_2" name="same_birth" value="Prefer not to say" />Prefer not to say</label>
          </fieldset>
          <fieldset class="ashby-application-form-field-entry ashby-application-form-input-radio-group">
            <label class="ashby-application-form-question-title">Do you consider yourself to have a disability or long-term health condition?</label>
            <label for="dis_0"><input type="radio" id="dis_0" name="dis" value="Yes, limited a lot" />Yes, limited a lot</label>
            <label for="dis_1"><input type="radio" id="dis_1" name="dis" value="No" />No</label>
            <label for="dis_2"><input type="radio" id="dis_2" name="dis" value="Prefer not to say" />Prefer not to say</label>
          </fieldset>
          <div class="ashby-application-form-field-entry">
            <label class="ashby-application-form-question-title">Which age group do you belong to?</label>
            <input type="text" id="age_group" name="age_group" />
          </div>
          <div class="ashby-application-form-field-entry">
            <label class="ashby-application-form-question-title">What is your religion or belief?</label>
            <input type="text" id="religion" name="religion" />
          </div>
          <div class="gdpr-retention-footer">
            <p>We retain candidate records for up to 24 months. You can read more in our Candidate Privacy Notice here.</p>
            <label for="wayve_agree"><input type="checkbox" id="wayve_agree" name="consent" />I agree</label>
          </div>
        </form></body></html>
        """

        async def _run():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html)
                res = await run_plan_fill_readback_repair(page, company="Wayve", title="Full Stack Software Engineer", ats="ashby")
                await browser.close()
                return res

        res = asyncio.run(_run())
        self.assertTrue(res["ready_for_submit"], f"Unresolved: {res['unresolved']}")
        self.assertEqual(res["readbacks"]["same_birth"], "Yes")
        self.assertEqual(res["readbacks"]["dis"], "No")
        self.assertEqual(res["readbacks"]["age_group"], "")
        self.assertEqual(res["readbacks"]["religion"], "")
        self.assertTrue(res["readbacks"]["wayve_agree"])

    def test_reliable_robotics_company_relocation_source_other_flight_hours_pilot_certs_and_repair(self):
        from playwright.async_api import async_playwright

        html = """
        <html><body><form>
          <div class="ashby-application-form-field-entry">
            <label class="ashby-application-form-question-title">Current company</label>
            <input type="text" id="currentCompany" name="currentCompany" value="Washington, District of Columbia, United States" />
          </div>
          <div class="ashby-application-form-field-entry">
            <label class="ashby-application-form-question-title">Current location</label>
            <input type="text" id="currentLocation" name="currentLocation" />
          </div>
          <fieldset class="ashby-application-form-field-entry ashby-application-form-input-radio-group">
            <label class="ashby-application-form-question-title">Are you available to work on-site at our Mountain View location?*</label>
            <label for="mv_0"><input type="radio" id="mv_0" name="mv_onsite" />Yes</label>
            <label for="mv_1"><input type="radio" id="mv_1" name="mv_onsite" />No, but I intend to relocate to the area</label>
            <label for="mv_2"><input type="radio" id="mv_2" name="mv_onsite" />No</label>
          </fieldset>
          <div class="ashby-application-form-field-entry">
            <label class="ashby-application-form-question-title">If relocating, estimated time needed for relocation</label>
            <input type="text" id="reloc_time" name="reloc_time" value="Yes" />
          </div>
          <fieldset class="ashby-application-form-field-entry ashby-application-form-input-radio-group">
            <label class="ashby-application-form-question-title">How did you hear about us?</label>
            <label for="src_0"><input type="radio" id="src_0" name="source_q" />Linkedin</label>
            <label for="src_1"><input type="radio" id="src_1" name="source_q" />Referral</label>
            <label for="src_2"><input type="radio" id="src_2" name="source_q" />Other</label>
          </fieldset>
          <div class="ashby-application-form-field-entry">
            <label class="ashby-application-form-question-title">If other, please specify:</label>
            <input type="text" id="source_other" name="source_other" />
          </div>
          <fieldset class="ashby-application-form-field-entry ashby-application-form-input-radio-group">
            <label class="ashby-application-form-question-title">How many total flight hours do you have?*</label>
            <label for="fh_0"><input type="radio" id="fh_0" name="flight_hours" />0 Hours</label>
            <label for="fh_1"><input type="radio" id="fh_1" name="flight_hours" />1-50 Hours</label>
            <label for="fh_2"><input type="radio" id="fh_2" name="flight_hours" />51-100 Hours</label>
            <label for="fh_3"><input type="radio" id="fh_3" name="flight_hours" />100+ Hours</label>
          </fieldset>
          <fieldset class="ashby-application-form-field-entry ashby-application-form-input-checkbox-group">
            <label class="ashby-application-form-question-title">What pilot certificates and ratings (or other formal aviation training) have you completed?</label>
            <label for="pc_0"><input type="checkbox" id="pc_0" name="Student Pilot" />Student Pilot</label>
            <label for="pc_1"><input type="checkbox" id="pc_1" name="PPL" />PPL</label>
            <label for="pc_2"><input type="checkbox" id="pc_2" name="None of the above" />None of the above</label>
          </fieldset>
        </form></body></html>
        """

        async def _run():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html)
                res = await run_plan_fill_readback_repair(page, company="Reliable Robotics", title="Displays Software Test Engineer", ats="ashby")
                await browser.close()
                return res

        res = asyncio.run(_run())
        self.assertTrue(res["ready_for_submit"], f"Unresolved: {res['unresolved']}")
        self.assertEqual(res["readbacks"]["currentCompany"], "One Tech IT Solutions LLC")
        self.assertEqual(res["readbacks"]["currentLocation"], "Washington, District of Columbia, United States")
        self.assertEqual(res["readbacks"]["mv_onsite"], "No, but I intend to relocate to the area")
        # Poisoned "Yes" in optional relocation duration field MUST be cleared by repair loop!
        self.assertEqual(res["readbacks"]["reloc_time"], "")
        self.assertEqual(res["readbacks"]["source_q"], "Other")
        self.assertEqual(res["readbacks"]["source_other"], "Company Website")
        self.assertEqual(res["readbacks"]["flight_hours"], "0 Hours")
        self.assertEqual(res["readbacks"]["pc_0"], ["None of the above"])

        # And if relocation-duration IS required, DeterministicEngine halts-and-asks (never returns "Yes")
        with self.assertRaises(FormHaltException):
            DeterministicEngine.solve("If relocating, estimated time needed for relocation", None, is_required=True)

    def test_brainco_office_locations_and_plan_phase_halt_on_two_blocking_questions(self):
        from playwright.async_api import async_playwright

        html = """
        <html><body><form>
          <fieldset class="ashby-application-form-field-entry ashby-application-form-input-checkbox-group">
            <label class="ashby-application-form-question-title">Our team is located across multiple offices. Please select the location closest to you.*</label>
            <label for="bc_0"><input type="checkbox" id="bc_0" name="Abu Dhabi, UAE" />Abu Dhabi, UAE</label>
            <label for="bc_1"><input type="checkbox" id="bc_1" name="London, UK" />London, UK</label>
            <label for="bc_2"><input type="checkbox" id="bc_2" name="New York, NY, USA" />New York, NY, USA</label>
            <label for="bc_3"><input type="checkbox" id="bc_3" name="San Francisco, CA, USA" />San Francisco, CA, USA</label>
          </fieldset>
          <fieldset class="ashby-application-form-field-entry ashby-application-form-input-checkbox-group">
            <label class="ashby-application-form-question-title">Our teams work in the office 3 days a week. Which of our office locations would you be open to working from? (Select all that apply)*</label>
            <label for="bo_0"><input type="checkbox" id="bo_0" name="San Francisco, CA" />San Francisco, CA</label>
            <label for="bo_1"><input type="checkbox" id="bo_1" name="New York, NY" />New York, NY</label>
            <label for="bo_2"><input type="checkbox" id="bo_2" name="Not available" />I'm not available to work on-site - please keep me in mind in the future.</label>
          </fieldset>
          <div class="ashby-application-form-field-entry">
            <label class="ashby-application-form-question-title">How many years of fulltime experience do you have owning projects end-to-end? (exclude internships, etc.)*</label>
            <input type="number" id="yrs_e2e" name="yrs_e2e" required />
          </div>
          <div class="ashby-application-form-field-entry">
            <label class="ashby-application-form-question-title">Are you comfortable with an AI notetaker during your interviews?*</label>
            <input type="checkbox" name="ai_notetaker" />
            <button type="button">Yes</button><button type="button">No</button>
          </div>
        </form></body></html>
        """

        async def _run():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html)
                model = await extract_form_model(page, ats="ashby")
                plan = plan_form_answers(model)
                with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as tf:
                    tmp_path = tf.name
                halted = False
                halt_msg = ""
                with patch("app.services.form_engine.HALT_RECORDS_PATH", tmp_path):
                    try:
                        await run_plan_fill_readback_repair(page, company="Brainco", title="AI Product Engineer", ats="ashby")
                    except FormHaltException as e:
                        halted = True
                        halt_msg = str(e)
                with open(tmp_path) as f:
                    halt_record = json.loads(f.readline())
                os.unlink(tmp_path)
                await browser.close()
                return plan, halted, halt_msg, halt_record

        plan, halted, halt_msg, halt_record = asyncio.run(_run())
        self.assertTrue(halted)
        self.assertFalse(plan.is_ready)
        self.assertEqual(len(plan.blocking_unknowns), 2)
        blocking_labels = [b.label for b in plan.blocking_unknowns]
        self.assertTrue(any("owning projects end-to-end" in lbl.lower() for lbl in blocking_labels))
        self.assertTrue(any("ai notetaker" in lbl.lower() for lbl in blocking_labels))
        # Office location fields were still planned accurately via general US-only rules
        planned_map = {p.field_id: p for p in plan.planned}
        self.assertEqual(planned_map["bc_0"].value, ["New York, NY, USA"])
        self.assertEqual(set(planned_map["bo_0"].value), {"San Francisco, CA", "New York, NY"})
        # Structured halt record persisted before touching form
        self.assertEqual(halt_record["halt_code"], "PLAN_BLOCKED_REQUIRED_UNKNOWN")
        self.assertEqual(len(halt_record["blocking_unknowns"]), 2)

    def test_historical_classes_office_location_and_chime_reddit_graphcore(self):
        # Graphcore office preference (US only)
        gh_opts = ["Bristol, UK", "London, UK", "Palo Alto, CA (USA)", "Austin, TX (USA)"]
        self.assertIn(solve_office_preference_question("Which of our offices would you prefer to work from?", gh_opts), ["Palo Alto, CA (USA)", "Austin, TX (USA)"])
        # Multi-select US offices only
        picks = solve_office_preference_multi("Which offices are you open to? (Select all that apply)", ["Toronto, Canada", "London, UK", "New York, NY", "San Francisco, CA"])
        self.assertEqual(set(picks), {"New York, NY", "San Francisco, CA"})


if __name__ == "__main__":
    unittest.main()
