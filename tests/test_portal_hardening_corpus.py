"""
Milestone v2.0 — Three-Portal Hardening & Unified Upload Verification Regression Corpus.

Covers every root-cause class from the snapshot audit and every portal widget across:
- Greenhouse (Qube Research 8964966002 fixture + React-Select single/multi `[]` + `.select-shell`
  + EEO no blind clean_opts[0] + abbreviated/numeric month selects + phone country `#country`
  + non-inverted location combobox + accurate required-marker detection)
- Ashby (Netic 6cf904cf + Snowflake fixture: delayed "Fetching application form" spinner,
  Autofill dropzone skipped, chip-rendered upload with cleared input.files[0],
  datepicker popover dismissed via Escape/blur, uppercase YES/NO toggle readback,
  nameless autocompletes with unique data-fe-id and zero .first collisions,
  GDPR consent outside field entries, multi-select checkbox groups by label,
  number/salary fields, optional Additional Information left blank)
- Lever (location autocomplete committing hidden selectedLocation — and failing when empty,
  hCaptcha detection & clean parking, org/current-company repair protection,
  source=Other + specify='Company Website' conditional pair, custom question cards,
  privacy consent vs marketing opt-out guard)
- Unified Upload Verification (poll + retry + DOM evidence + root_cause_class in halt records)
"""
import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from app.services.form_engine import (
    extract_form_model,
    plan_form_answers,
    readback_and_repair,
    run_plan_fill_readback_repair,
)
from app.services.form_guards import FormHaltException
from form_filler import (
    CaptchaManager,
    HybridATSFormFiller,
    SafetyAuditor,
    enumerate_required_fields,
    load_profile,
    upload_resume,
)

FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def _load_fixture(name: str) -> str:
    with open(os.path.join(FIXTURES_DIR, name), "r", encoding="utf-8") as f:
        return f.read()


class TestPortalHardeningCorpus(unittest.TestCase):
    def test_greenhouse_qube_full_widget_hardening(self):
        from playwright.async_api import async_playwright

        html = _load_fixture("greenhouse_qube_full.html")

        async def _run():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html)

                prof = load_profile()
                filler = HybridATSFormFiller(page, prof, "greenhouse")
                await filler._fill_greenhouse(page)
                await SafetyAuditor.audit_and_correct(page, page, prof)

                req_fields = await enumerate_required_fields(page)
                state = await page.evaluate(
                    """() => ({
                        first: document.getElementById('first_name').value,
                        last: document.getElementById('last_name').value,
                        country: document.getElementById('val_country').innerText.trim(),
                        loc: document.getElementById('val_loc').innerText.trim(),
                        grad: document.getElementById('val_grad').innerText.trim(),
                        offices: Array.from(document.querySelectorAll('#multi_vals_offices .select__multi-value__label')).map(x => x.innerText.trim()),
                        sm0: document.getElementById('val_sm0').innerText.trim(),
                        em0: document.getElementById('val_em0').innerText.trim(),
                        sy0: document.getElementById('start-year--0').value,
                        ey0: document.getElementById('end-year--0').value,
                        gender: document.getElementById('eeo_gender').value,
                        chip: document.querySelector('#gh_resume_chip .filename').innerText.trim(),
                    })"""
                )
                await browser.close()
                return state, req_fields

        state, req_fields = asyncio.run(_run())
        self.assertEqual(state["first"], "Siddhesh Santosh")
        self.assertEqual(state["last"], "Sawant")
        self.assertIn("United States", state["country"])
        self.assertIn("Washington", state["loc"])
        # Mandatory Qube Research regression: Graduation Year — Privacy Policy -> 2024!
        self.assertEqual(state["grad"], "2024")
        # Multi-select [] React-Select picks BOTH US offices and skips London, UK
        self.assertEqual(set(state["offices"]), {"New York, NY", "San Francisco, CA"})
        # Abbreviated month select + year inputs
        self.assertEqual(state["sm0"], "Jan")
        self.assertEqual(state["em0"], "May")
        self.assertEqual(state["sy0"], "2023")
        self.assertEqual(state["ey0"], "2024")
        # EEO must be Male (NEVER blindly clean_opts[0] == Female!)
        self.assertEqual(state["gender"], "Male")
        self.assertEqual(state["chip"], "SiddheshResume.pdf")
        # Optional "No cover letter required" field must NOT be flagged required!
        req_labels = [f["label"].lower() for f in req_fields]
        self.assertFalse(any("additional note" in l for l in req_labels), f"False-positive required marker: {req_labels}")

    def test_ashby_netic_snowflake_full_widget_and_chip_upload_hardening(self):
        from playwright.async_api import async_playwright

        html = _load_fixture("ashby_netic_snowflake_full.html")

        async def _run():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html)

                filler = HybridATSFormFiller(page, load_profile(), "ashby")
                # Must wait for "Fetching application form" spinner to clear, skip Autofill dropzone,
                # verify Ashby upload chip even after input.files[0] is cleared, dismiss datepicker,
                # handle uppercase YES/NO toggles, unique nameless autocompletes, GDPR consent, etc.
                await filler._fill_ashby(page)

                model = await extract_form_model(page, ats="ashby")
                plan = plan_form_answers(model)
                readbacks, unresolved = await readback_and_repair(page, model, plan, max_repairs=2)
                req_fields = await enumerate_required_fields(page)

                dom = await page.evaluate(
                    """() => ({
                        spinnerVisible: getComputedStyle(document.getElementById('spinner')).display !== 'none',
                        autofillFiles: document.getElementById('autofill_file').files.length,
                        resumeInputFiles: document.getElementById('_systemfield_resume').files.length,
                        chipVisible: getComputedStyle(document.getElementById('ashby_resume_chip')).display !== 'none',
                        chipName: document.querySelector('#ashby_resume_chip .chip-filename').innerText.trim(),
                        calPopupVisible: getComputedStyle(document.getElementById('cal_popup')).display !== 'none',
                        startDate: document.getElementById('start_date_inp').value,
                        salaryNum: document.getElementById('salary_num').value,
                        degMaj: document.getElementById('deg_maj').value,
                        gradMy: document.getElementById('grad_my').value,
                        addlInfo: document.getElementById('addl_info').value,
                        ageGroup: document.querySelector('#ac_age_card input').value,
                        cbLon: document.getElementById('cb_lon').checked,
                        cbSf: document.getElementById('cb_sf').checked,
                        cbNy: document.getElementById('cb_ny').checked,
                        gdpr: document.getElementById('gdpr_agree').checked,
                    })"""
                )
                await browser.close()
                return dom, model, readbacks, unresolved, req_fields

        dom, model, readbacks, unresolved, req_fields = asyncio.run(_run())
        self.assertFalse(dom["spinnerVisible"])
        # Autofill dropzone was untouched; real Resume chip rendered AND input.files was cleared by Ashby
        self.assertEqual(dom["autofillFiles"], 0)
        self.assertEqual(dom["resumeInputFiles"], 0)
        self.assertTrue(dom["chipVisible"])
        self.assertEqual(dom["chipName"], "SiddheshResume.pdf")
        # Calendar popup dismissed!
        self.assertFalse(dom["calPopupVisible"])
        self.assertRegex(dom["startDate"], r"^\d{4}-\d{2}-\d{2}$")
        # Number/salary field filled numerically
        self.assertEqual(dom["salaryNum"], "100000")
        # Netic degree+major & graduation month/year
        self.assertEqual(dom["degMaj"], "M.S. in Information Systems")
        self.assertEqual(dom["gradMy"], "May 2024")
        # Optional Additional Information left blank (no ESSAY_HALT)
        self.assertEqual(dom["addlInfo"], "")
        # Nameless autocompletes got unique data-fe-id selectors (no .first collision -> ageGroup stayed blank!)
        ac_sels = [f.selector for f in model.fields if f.widget_type == "autocomplete"]
        self.assertEqual(len(ac_sels), len(set(ac_sels)), f"Colliding autocomplete selectors: {ac_sels}")
        self.assertEqual(dom["ageGroup"], "")
        # Multi-select checkbox group checked US offices by label, NEVER London by position 0!
        self.assertFalse(dom["cbLon"])
        self.assertTrue(dom["cbSf"])
        self.assertTrue(dom["cbNy"])
        # Standalone GDPR checkbox outside field entries checked
        self.assertTrue(dom["gdpr"])
        # Uppercase Snowflake YES/NO toggles read back cleanly (both YES and NO!)
        self.assertEqual(str(readbacks.get("toggle_in_office")).upper(), "YES")
        self.assertEqual(str(readbacks.get("toggle_gov")).upper(), "NO")
        # Resume readback verified via chip even though input.files is empty!
        self.assertTrue(readbacks["_systemfield_resume"]["chip_verified"])
        self.assertEqual(unresolved, [], f"Unexpected unresolved mismatches: {unresolved}")
        # enumerate_required_fields also accepts the Ashby upload chip as filled!
        file_reqs = [f for f in req_fields if f["type"] == "file"]
        self.assertTrue(file_reqs and all(f["is_filled"] for f in file_reqs), f"False-negative upload check: {file_reqs}")

    def test_lever_full_widget_hardening_and_hcaptcha_clean_parking(self):
        from playwright.async_api import async_playwright

        html = _load_fixture("lever_full.html")

        async def _run():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html)

                filler = HybridATSFormFiller(page, load_profile(), "lever")
                await filler._fill_lever(page)

                dom = await page.evaluate(
                    """() => ({
                        loc: document.getElementById('location-input').value,
                        hidLoc: document.getElementById('selected-location').value,
                        ddOpen: getComputedStyle(document.querySelector('.dropdown-results')).display !== 'none',
                        org: document.querySelector('input[name="org"]').value,
                        src: document.querySelector('select[name="source_select"]').value,
                        srcSpec: document.querySelector('input[name="source_specify"]').value,
                        sal: document.querySelector('input[name="cards[0][field0]"]').value,
                        authY: document.getElementById('auth_y').checked,
                        privacy: document.getElementById('lever_privacy').checked,
                        marketing: document.getElementById('lever_marketing').checked,
                        chip: document.getElementById('lever_file_chip').innerText.trim(),
                    })"""
                )

                # Now test empty hidden selectedLocation fails semantic verification!
                await page.evaluate("document.getElementById('selected-location').value = ''")
                model = await extract_form_model(page, ats="lever")
                plan = plan_form_answers(model)
                from app.services.form_engine import diagnose_semantic_mismatch, readback_field_value
                loc_spec = model.by_id("location-input")
                loc_pa = next(p for p in plan.planned if p.field_id == "location-input")
                rb_uncommitted = await readback_field_value(page, loc_spec)
                mismatch_msg = diagnose_semantic_mismatch(loc_spec, loc_pa, rb_uncommitted)

                # Test hCaptcha detection on Lever
                await page.set_content(
                    '<html><body><div class="h-captcha" data-sitekey="abc"></div>'
                    '<iframe src="https://newassets.hcaptcha.com/captcha/v1/challenge" style="width:300px;height:78px;"></iframe></body></html>'
                )
                has_hcaptcha = await CaptchaManager.is_captcha_present(page)

                await browser.close()
                return dom, mismatch_msg, has_hcaptcha

        dom, mismatch_msg, has_hcaptcha = asyncio.run(_run())
        self.assertEqual(dom["loc"], "Washington, DC, USA")
        self.assertEqual(dom["hidLoc"], "Washington, DC, USA")
        self.assertFalse(dom["ddOpen"])
        # Org protected & repaired from poisoned location string!
        self.assertEqual(dom["org"], "One Tech IT Solutions LLC")
        # Source=Other + specify="Company Website" conditional pair
        self.assertEqual(dom["src"], "Other")
        self.assertEqual(dom["srcSpec"], "Company Website")
        # Custom card number field & radios
        self.assertEqual(dom["sal"], "100000")
        self.assertTrue(dom["authY"])
        # Privacy checked, marketing NOT checked!
        self.assertTrue(dom["privacy"])
        self.assertFalse(dom["marketing"])
        self.assertEqual(dom["chip"], "SiddheshResume.pdf")
        # Empty hidden selectedLocation is caught!
        self.assertIsNotNone(mismatch_msg)
        self.assertIn("selectedLocation", mismatch_msg)
        # hCaptcha detected cleanly!
        self.assertTrue(has_hcaptcha)

    def test_upload_unverified_records_dom_evidence_and_root_cause_class(self):
        from playwright.async_api import async_playwright

        # Broken form with permanent spinner & zero file inputs -> polls, retries once, halts with DOM evidence!
        broken_html = "<html><body><div>Fetching application form</div></body></html>"

        async def _run():
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(broken_html)
                with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as tf:
                    tmp_path = tf.name
                caught = None
                with patch("app.services.form_engine.HALT_RECORDS_PATH", tmp_path):
                    try:
                        await upload_resume(page)
                    except FormHaltException as e:
                        caught = e
                if caught and caught.screenshot_path and os.path.exists(caught.screenshot_path):
                    os.unlink(caught.screenshot_path)
                with open(tmp_path) as f:
                    rec = json.loads(f.readline())
                os.unlink(tmp_path)
                await browser.close()
                return caught, rec

        caught, rec = asyncio.run(_run())
        self.assertIsNotNone(caught)
        self.assertEqual(caught.code, "UPLOAD_UNVERIFIED")
        self.assertEqual(caught.root_cause_class, "ashby_form_spinner_race")
        self.assertEqual(rec["halt_code"], "UPLOAD_UNVERIFIED")
        self.assertEqual(rec["root_cause_class"], "ashby_form_spinner_race")
        self.assertTrue(rec["bot_bug"])
        self.assertEqual(rec["dom_evidence"]["file_input_count"], 0)
        self.assertTrue(rec["dom_evidence"]["has_fetching_spinner"])


if __name__ == "__main__":
    unittest.main()
