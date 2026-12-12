"""
Milestone v2.0 — Fact-Ledger Completeness, Derivation Classes,
Phrasing-Robustness Suite (>=10 variants x 17 canonical classes),
Essay Strength + Rewrite-Repair, and Alert Quality Tests.
"""
import json
import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from app.services.candidate_truth import load_canonical_profile, verify_startup_consistency
from app.services.closed_world_qa import build_fact_ledger, solve_closed_world
from app.services.form_engine import record_production_halt
from app.services.form_guards import FormHaltException, format_missing_info_request
from app.services.grounded_essay import (
    CANDIDATE_FACTS,
    rank_candidate_facts_for_question,
    rewrite_repair_grounded_essay,
    verify_grounded_essay,
    write_grounded_open_answer,
)
from app.services.label_and_derivation import (
    classify_canonical_question,
    compute_employment_metrics,
    derive_answer_from_records,
    diagnose_unmapped_question,
    format_unmapped_diagnostic_message,
    strip_section_headers_and_suffixes,
)
from app.services.presubmit_review import run_presubmit_review
from form_filler import DeterministicEngine, GeminiSolver


class TestFactLedgerCompleteness(unittest.TestCase):
    def test_startup_consistency_passes_after_fact_enrichment(self):
        rep = verify_startup_consistency(raise_on_mismatch=True)
        self.assertTrue(rep["ok"], f"Consistency errors: {rep.get('errors')}")

    def test_all_verified_sources_present_in_fact_ledger_and_candidate_facts(self):
        prof = load_canonical_profile()
        ledger = build_fact_ledger(prof)

        # Mandatory confirmed CANDIDATE_FACTS from Resume, Cover Letter, GitHub, and Portfolio
        # (EXP_SMS_GROUP + Odoo, D3.js, Android Studio, CloudFormation remain flagged provisional/uncitable per P0.7)
        for fid in (
            "EXP_ONE_TECH", "EXP_AWS_VALIDATION", "EXP_AWS_MONITORING", "EXP_AWS_MCP_ASSISTANT",
            "EXP_AWS_BACKEND", "EXP_AWS_ONCALL_SQL", "EXP_AWS_SUPPLY_CHAIN", "EXP_GMU_RA",
            "EXP_TALVIRO", "EXP_SUBHASH_SNOWFLAKE",
            "PROJ_JOB_SCOUT", "PROJ_FUNDPILOT", "PROJ_COVID_ML", "PROJ_STOCK_ANALYZER",
            "PROJ_CMS", "PROJ_BI_DASHBOARDS", "PROJ_BILL_SPLITTER",
            "PROJ_BANKING_AUTOMATION", "PROJ_AIRLINE_ANDROID",
            "SKILLS_STACK", "EDU",
        ):
            self.assertIn(fid, CANDIDATE_FACTS, f"Missing CANDIDATE_FACTS key: {fid}")
            self.assertIn(f"fact.{fid}", ledger, f"Missing ledger citation: fact.{fid}")
            self.assertTrue(CANDIDATE_FACTS[fid].get("source"), f"Missing source citation on {fid}")

        # Closed confirmed gaps from Resume + GitHub
        all_skills_low = ledger.get("derived.all_skills", "").lower()
        for expected_skill in (
            "python", "sql", "typescript", "javascript", "java", "c++",
            "sns", "sqs", "spacy", "nltk", "hugging face",
            "tailwind css", "jupyter", "dax", "power query", "telegram",
            "sec edgar", "webcrypto", "tesseract.js",
        ):
            self.assertIn(expected_skill, all_skills_low, f"Skill gap in ledger: {expected_skill}")

        # Derived education & employment citations
        self.assertEqual(ledger["derived.most_recent_graduation_year"], "2024")
        self.assertEqual(ledger["derived.most_recent_graduation_month"], "May")
        self.assertEqual(ledger["derived.most_recent_graduation_date"], "May 2024")
        self.assertEqual(ledger["derived.ms_graduation_year"], "2024")
        self.assertEqual(ledger["derived.be_graduation_year"], "2022")
        self.assertEqual(ledger["derived.be_graduation_date"], "Aug 2022")
        self.assertEqual(ledger["derived.most_recent_employer"], "One Tech IT Solutions LLC")
        self.assertEqual(ledger["derived.previous_employer"], "Talviro INC")
        self.assertIn("fundpilot-ten.vercel.app", ledger["derived.live_demo_urls"])


class TestSectionStrippingAndDerivations(unittest.TestCase):
    def test_section_header_and_suffix_stripping(self):
        cases = [
            ("Graduation Year — Privacy Policy *", "Graduation Year"),
            ("Graduation Year - Privacy Notice", "Graduation Year"),
            ("U.S. Equal Employment Opportunity Information — Gender", "Gender"),
            ("Voluntary Self-Identification: Race/Ethnicity", "Race/Ethnicity"),
            ("Equal Employment Opportunity | Veteran Status *", "Veteran Status"),
            ("Work Authorization: Are you legally authorized to work in the US?*", "Are you legally authorized to work in the US?"),
            ("Education — Highest Degree Completed (Optional)", "Highest Degree Completed"),
            ("Gender [EEO]", "Gender"),
            ("Graduation Year (Privacy Policy)", "Graduation Year"),
            # Real privacy consent question must NOT be wiped empty!
            ("I agree to the Privacy Policy", "I agree to the Privacy Policy"),
        ]
        for raw, expected in cases:
            self.assertEqual(strip_section_headers_and_suffixes(raw), expected, f"Failed on {raw!r}")

    def test_qube_research_graduation_year_privacy_policy_mandatory(self):
        years = [str(y) for y in range(1970, 2030)]
        ans_det = DeterministicEngine.solve("Graduation Year — Privacy Policy *", years, is_required=True)
        self.assertEqual(ans_det, "2024")
        ans_cw = solve_closed_world("Graduation Year — Privacy Policy *", choices=years, allow_llm=False)
        self.assertIsNotNone(ans_cw)
        self.assertEqual(ans_cw.answer, "2024")

    def test_derivation_classes_never_halt_unmapped(self):
        prof = load_canonical_profile()
        years = [str(y) for y in range(2015, 2030)]
        months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]

        # 1. Graduation year/month (default most recent GMU May 2024; named B.E./Mumbai -> Aug 2022)
        self.assertEqual(DeterministicEngine.solve("Graduation Year", years, is_required=True), "2024")
        self.assertEqual(DeterministicEngine.solve("Graduation Month", months, is_required=True), "May")
        self.assertEqual(DeterministicEngine.solve("When do you graduate (or when did you graduate)? Month and year", None, is_required=True), "May 2024")
        self.assertEqual(DeterministicEngine.solve("Bachelor's Graduation Year", years, is_required=True), "2022")
        self.assertEqual(DeterministicEngine.solve("University of Mumbai graduation month", months, is_required=True), "August")
        self.assertEqual(DeterministicEngine.solve("Undergraduate degree completion date", None, is_required=True), "Aug 2022")

        # 2. Degree + Major combined (Netic regression)
        self.assertEqual(
            DeterministicEngine.solve("What degree and major are you pursuing (or did you complete)?*", None, is_required=True),
            "M.S. in Information Systems",
        )

        # 3. Years of experience derived from experience[]
        metrics = compute_employment_metrics(prof, as_of=datetime(2026, 12, 11))
        self.assertGreaterEqual(metrics["total_months"], 36)
        self.assertEqual(metrics["swe_years_int"], 2)
        yoe_num = derive_answer_from_records("How many years of software engineering experience do you have?", profile=prof, as_of=datetime(2026, 12, 11))
        self.assertIsNotNone(yoe_num)
        self.assertEqual(yoe_num.answer, "2")
        yoe_bucket = derive_answer_from_records("Years of relevant experience", choices=["0-1 years", "1-3 years", "3-5 years", "5+ years"], profile=prof, as_of=datetime(2026, 12, 11))
        self.assertIsNotNone(yoe_bucket)
        self.assertEqual(yoe_bucket.answer, "1-3 years")

        # 4. Employment dates & durations
        aws_dur = derive_answer_from_records("How long did you work at Amazon Web Services?", profile=prof, as_of=datetime(2026, 12, 11))
        self.assertIsNotNone(aws_dur)
        self.assertIn("year", aws_dur.answer.lower())
        talviro_dates = derive_answer_from_records("Employment dates at Talviro INC", profile=prof, as_of=datetime(2026, 12, 11))
        self.assertIsNotNone(talviro_dates)
        self.assertIn("2026", talviro_dates.answer)

        # 5. Current & previous employer
        self.assertEqual(DeterministicEngine.solve("Where have you most recently worked?", None, is_required=True), "One Tech IT Solutions LLC")
        self.assertEqual(DeterministicEngine.solve("Previous employer", None, is_required=True), "Talviro INC")

        # GeminiSolver must never raise UNMAPPED_SCREENING_QUESTION for any of these!
        solver = GeminiSolver()
        for q, ch in [
            ("Graduation Year — Privacy Policy *", years),
            ("Bachelor's graduation year", years),
            ("Most recent employer — Application Questions", None),
            ("What is your cumulative GPA?", None),
            ("How many years of professional experience do you have?", None),
        ]:
            ans = solver.solve(q, ch, is_required=True)
            self.assertTrue(ans, f"GeminiSolver failed to derive answer for {q!r}")


class TestPhrasingRobustnessSuite(unittest.TestCase):
    """
    Section 2 requirement: >= 10 phrasing variants for EVERY canonical fact class
    (17 classes -> 170+ variants), including section-suffixed labels, inverted forms,
    and multi-select phrasings. Every variant must resolve to the canonical answer.
    """

    def _assert_variants(self, class_name, variants, expected_fn):
        self.assertGreaterEqual(len(variants), 10, f"{class_name} must have >=10 variants")
        prof = load_canonical_profile()
        fixed_now = datetime(2026, 12, 11)
        for item in variants:
            q, choices, wtype = item
            res = classify_canonical_question(q, choices=choices, profile=prof, widget_type=wtype, as_of=fixed_now)
            self.assertIsNotNone(res, f"[{class_name}] Failed to classify: {q!r} (choices={choices})")
            self.assertTrue(
                expected_fn(res.answer),
                f"[{class_name}] Wrong answer for {q!r}: got {res.answer!r} (class={res.canonical_class})",
            )

    def test_01_work_authorization_10_plus_variants(self):
        yn = ["Yes", "No"]
        variants = [
            ("Are you legally authorized to work in the United States?*", yn, "radio_group"),
            ("Work Authorization — Are you currently authorized to work in the US?", yn, "yes_no_toggle"),
            ("Legally eligible to work in the United States — Privacy Policy *", yn, "react_select"),
            ("Do you have the legal right to work in the United States?", yn, "radio_group"),
            ("Confirm you are currently authorized to work in the country to which you are applying", ["YES", "NO"], "yes_no_toggle"),
            ("Employment eligibility in the United States*", yn, "native_select"),
            ("Are you permitted to work in the US?", yn, "radio_group"),
            ("Authorized to work in US (Required)", yn, "radio_group"),
            ("Work Authorization (U.S.): Legally authorized to work in the US?", yn, "radio_group"),
            # Inverted form -> No!
            ("Are you NOT legally authorized to work in the United States?", yn, "radio_group"),
            ("Do you lack legal work authorization in the US?", yn, "radio_group"),
        ]
        for q, ch, wt in variants[:-2]:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer).lower(), "yes", f"{q} -> {res.answer}")
        for q, ch, wt in variants[-2:]:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer).lower(), "no", f"Inverted {q} -> {res.answer}")

    def test_02_sponsorship_10_plus_variants(self):
        yn = ["Yes", "No"]
        std = [
            ("Will you now or in the future require sponsorship for employment visa status?*", yn, "yes_no_toggle"),
            ("Do you require visa sponsorship?", yn, "radio_group"),
            ("Work Authorization — Will you need company sponsorship now or in the future?", ["YES", "NO"], "yes_no_toggle"),
            ("Will you require immigration sponsorship now or in the future? — Privacy Policy", yn, "react_select"),
            ("Do you need visa support or assistance to work in the US?", yn, "radio_group"),
            ("Sponsorship?", yn, "native_select"),
            ("Will you need us to sponsor a work visa now or in the future?", yn, "radio_group"),
            ("Do you require employer sponsorship for an employment visa?", yn, "radio_group"),
        ]
        inv = [
            ("Can you work in the United States without visa sponsorship now or in the future?", yn, "radio_group"),
            ("Are you able to work indefinitely without sponsorship?", yn, "yes_no_toggle"),
            ("Do you confirm you do not require visa sponsorship now or in the future?", yn, "radio_group"),
        ]
        self.assertGreaterEqual(len(std) + len(inv), 10)
        for q, ch, wt in std:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer).lower(), "yes", f"{q} -> {res.answer}")
        for q, ch, wt in inv:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer).lower(), "no", f"Inverted {q} -> {res.answer}")

    def test_03_visa_status_10_plus_variants(self):
        variants = [
            ("What is your current visa status?", None, "text", lambda a: "f-1" in a.lower()),
            ("Current immigration status — Work Authorization", ["US Citizen", "Green Card", "F-1 OPT", "H-1B"], "native_select", lambda a: "f-1" in a.lower()),
            ("Which visa do you require?*", ["H-1B", "TN", "O-1", "L-1"], "react_select", lambda a: "h-1b" in a.lower()),
            ("What type of visa sponsorship will you need?", None, "text", lambda a: "h-1b" in a.lower()),
            ("Visa category required — Privacy Policy", ["H-1B", "J-1", "Other"], "native_select", lambda a: "h-1b" in a.lower()),
            ("Are you a U.S. citizen or lawful permanent resident?", ["Yes", "No"], "radio_group", lambda a: a == "No"),
            ("U.S. Person status (ITAR / Export Control)", ["I am a U.S. person", "None of the above: I am a citizen of a different country"], "radio_group", lambda a: "none of the above" in a.lower()),
            ("Are you a US Person?", ["Yes", "No"], "yes_no_toggle", lambda a: a == "No"),
            ("Work authorization expiration date", None, "text", lambda a: a == "07/08/2027"),
            ("OPT expiration date (YYYY-MM-DD)", None, "date", lambda a: a == "2027-07-08"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, pred in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertTrue(pred(str(res.answer)), f"{q} -> {res.answer}")

    def test_04_graduation_dates_10_plus_variants(self):
        yrs = [str(y) for y in range(1970, 2030)]
        mos = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
        variants = [
            ("Graduation Year — Privacy Policy *", yrs, "react_select", "2024"),
            ("Expected or actual graduation year", yrs, "native_select", "2024"),
            ("Year of graduation", None, "number", "2024"),
            ("Education — Graduation Year *", yrs, "react_select", "2024"),
            ("Graduation Month", mos, "native_select", "May"),
            ("When do you graduate (or when did you graduate)? Month and year*", None, "text", "May 2024"),
            ("Most recent graduation date (MM/YYYY)", None, "text", "05/2024"),
            ("Bachelor's graduation year", yrs, "native_select", "2022"),
            ("Undergraduate degree completion month", mos, "native_select", "August"),
            ("University of Mumbai graduation year", yrs, "react_select", "2022"),
            ("Master's degree completion date", None, "text", "May 2024"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, exp in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer), exp, f"{q} -> {res.answer}")

    def test_05_education_history_10_plus_variants(self):
        variants = [
            ("What school do you attend (or most recently attended)?*", None, "text", lambda a: "george mason" in a.lower()),
            ("Education — University name", None, "text", lambda a: "george mason" in a.lower()),
            ("Undergraduate university", None, "text", lambda a: "mumbai" in a.lower()),
            ("What degree and major are you pursuing (or did you complete)?*", None, "text", lambda a: "m.s." in a.lower() and "information systems" in a.lower()),
            ("Bachelor's degree and major", None, "text", lambda a: "b.e." in a.lower() and "information technology" in a.lower()),
            ("Highest level of education completed", ["High School", "Bachelor's Degree", "Master's Degree", "PhD"], "native_select", lambda a: "master" in a.lower()),
            ("Field of study — Education", None, "text", lambda a: "information systems" in a.lower()),
            ("Cumulative GPA", None, "text", lambda a: a == "3.71"),
            ("Undergraduate GPA", None, "text", lambda a: a == "3.3"),
            ("Are you currently enrolled in a degree program?", ["Yes", "No"], "radio_group", lambda a: a == "No"),
            ("Currently pursuing a degree? — Privacy Policy", ["Yes", "No"], "yes_no_toggle", lambda a: a == "No"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, pred in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertTrue(pred(str(res.answer)), f"{q} -> {res.answer}")

    def test_06_employment_history_10_plus_variants(self):
        variants = [
            ("Current company", None, "text", lambda a: a == "One Tech IT Solutions LLC"),
            ("Where have you most recently worked?*", None, "text", lambda a: a == "One Tech IT Solutions LLC"),
            ("Most recent employer — Employment History", None, "text", lambda a: a == "One Tech IT Solutions LLC"),
            ("Current job title", None, "text", lambda a: a == "Software Developer"),
            ("Previous employer", None, "text", lambda a: a == "Talviro INC"),
            ("How many years of software engineering experience do you have?", None, "number", lambda a: a == "2"),
            ("Total years of work experience", None, "number", lambda a: a in ("3", "2")),
            ("Years of relevant experience", ["0-1 years", "1-3 years", "3-5 years"], "native_select", lambda a: a == "1-3 years"),
            ("Employment dates at Amazon Web Services", None, "text", lambda a: "2025" in a and "2026" in a),
            ("How long did you work at Talviro INC?", None, "text", lambda a: "month" in a.lower()),
            ("Have you previously worked at Amazon or AWS?", ["Yes", "No"], "radio_group", lambda a: a == "Yes"),
            ("May we contact your current employer?", ["Yes", "No"], "radio_group", lambda a: a == "Yes"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, pred in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt, as_of=datetime(2026, 12, 11))
            self.assertIsNotNone(res, q)
            self.assertTrue(pred(str(res.answer)), f"{q} -> {res.answer}")

    def test_07_relocation_willingness_vs_timing_10_plus_variants(self):
        yn = ["Yes", "No"]
        willing_yes = [
            ("Are you willing to relocate?*", yn, "radio_group"),
            ("Are you open to relocating for this role? — Privacy Policy", yn, "yes_no_toggle"),
            ("Do you currently reside within commuting distance or are you open to relocation to the local office?", ["YES", "NO"], "yes_no_toggle"),
            ("Are you able to work from our SF office five days per week?*", yn, "yes_no_toggle"),
            ("Willing to relocate anywhere in the United States?", yn, "radio_group"),
            ("Would you consider relocating to New York?", yn, "radio_group"),
            ("Are you located in either the Americas or Europe?*", yn, "radio_group"),
        ]
        for q, ch, wt in willing_yes:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer).lower(), "yes", f"{q} -> {res.answer}")

        # Mountain View onsite with relocate option picks relocate option!
        mv = classify_canonical_question(
            "Are you available to work on-site at our Mountain View location?*",
            choices=["Yes", "No, but I intend to relocate to the area", "No"],
            widget_type="radio_group",
        )
        self.assertEqual(mv.answer, "No, but I intend to relocate to the area")

        # Inverted relocation willingness -> No
        inv = classify_canonical_question("Are you unwilling to relocate for this position?", choices=yn, widget_type="radio_group")
        self.assertEqual(inv.answer, "No")

        # Relocation TIMING must NEVER return "Yes"!
        timing_qs = [
            "If relocating, estimated time needed for relocation",
            "What is your relocation timeline?",
            "How much time would you need to relocate?",
            "Relocation timeframe / duration",
        ]
        for tq in timing_qs:
            res = classify_canonical_question(tq, choices=None, widget_type="text")
            self.assertIsNotNone(res, tq)
            self.assertEqual(res.canonical_class, "relocation_timing")
            self.assertIsNone(res.answer, f"Relocation timing MUST NOT guess 'Yes': {tq} -> {res.answer}")

    def test_08_remote_preference_10_plus_variants(self):
        yn = ["Yes", "No"]
        modes = ["Remote", "Hybrid", "On-site"]
        variants = [
            ("Are you willing to work remotely?", yn, "radio_group", "Yes"),
            ("Are you open to remote work? — Application Questions", yn, "yes_no_toggle", "Yes"),
            ("Comfortable working remotely?", yn, "radio_group", "Yes"),
            ("Remote work preference*", modes, "native_select", "Remote"),
            ("Preferred work arrangement", modes, "radio_group", "Remote"),
            ("Work mode preference — Privacy Policy", ["Hybrid", "On-site", "Remote"], "react_select", "Remote"),
            ("Work setting preference", ["In-office", "Remote", "Hybrid"], "native_select", "Remote"),
            ("Open to remote or hybrid work?", yn, "yes_no_toggle", "Yes"),
            ("Are you able to work in a remote environment?", yn, "radio_group", "Yes"),
            # Inverted
            ("Are you unable to work remotely?", yn, "radio_group", "No"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, exp in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer), exp, f"{q} -> {res.answer}")

    def test_09_travel_10_plus_variants(self):
        yn = ["Yes", "No"]
        variants = [
            ("Are you willing to travel up to 25%?", yn, "radio_group", "Yes"),
            ("Are you willing to travel up to 50% for this role?", yn, "yes_no_toggle", "Yes"),
            ("Are you able to travel 30% of the time?", yn, "radio_group", "Yes"),
            ("Comfortable traveling occasionally for business travel?", yn, "radio_group", "Yes"),
            ("Travel requirement (up to 20%) — Application Questions", yn, "native_select", "Yes"),
            ("Are you willing to travel for client meetings (10%)?", yn, "radio_group", "Yes"),
            ("Willing to travel up to 40%? — Privacy Policy", yn, "yes_no_toggle", "Yes"),
            ("Can you meet a 50% travel requirement?", yn, "radio_group", "Yes"),
            ("Business travel willingness (up to 15%)", yn, "native_select", "Yes"),
            # Inverted
            ("Are you unable to travel for work?", yn, "radio_group", "No"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, exp in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer), exp, f"{q} -> {res.answer}")

    def test_10_salary_10_plus_variants(self):
        variants = [
            ("Expected salary*", None, "text", "100000"),
            ("Desired annual salary (numbers only)", None, "number", "100000"),
            ("Salary expectation — Application Questions", None, "text", "100000"),
            ("What is your target base salary?", None, "text", "100000"),
            ("Compensation expectation (USD)", None, "number", "100000"),
            ("Annual compensation requirement — Privacy Policy", None, "text", "100000"),
            ("Expected salary range", ["$80,000 - $90,000", "$90,000 - $110,000", "$130,000+"], "native_select", "$90,000 - $110,000"),
            ("Desired hourly rate", None, "number", "60"),
            ("Expected hourly pay ($/hr)", None, "number", "60"),
            ("Minimum annual salary*", None, "text", "100000"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, exp in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer), exp, f"{q} -> {res.answer}")

    def test_11_start_date_10_plus_variants(self):
        fixed_now = datetime(2026, 12, 11)
        variants = [
            ("Earliest start date*", None, "date", "2027-01-11"),
            ("Available start date", None, "text", "2027-01-11"),
            ("When can you start?", None, "text", "2027-01-11"),
            ("Desired start date (MM/DD/YYYY)", None, "text", "01/11/2027"),
            ("Availability to start — Application Questions", None, "date", "2027-01-11"),
            ("Notice period", None, "text", "1 month"),
            ("How soon could you start?", None, "text", "1 month"),
            ("Notice period required", ["Immediate", "2 weeks", "1 month", "2 months"], "native_select", "1 month"),
            ("How soon can you join?", ["Immediately", "Within 30 days", "60+ days"], "radio_group", "Within 30 days"),
            ("Target start date — Privacy Policy", None, "date", "2027-01-11"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, exp in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt, as_of=fixed_now)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer), exp, f"{q} -> {res.answer}")

    def test_12_eeo_demographics_10_plus_variants(self):
        variants = [
            ("U.S. Equal Employment Opportunity Information — Gender", ["Male", "Female", "Decline"], "radio_group", "Male"),
            ("Voluntary Self-Identification: Gender Identity", ["Man", "Woman", "Non-binary"], "radio_group", "Man"),
            ("Is the gender you identify with the same as the biological sex registered at birth?", ["Yes", "No", "Prefer not to say"], "radio_group", "Yes"),
            ("Do you identify as transgender? — EEO", ["Yes", "No", "Prefer not to say"], "radio_group", "No"),
            ("Sexual Orientation — Demographics", ["Heterosexual or Straight", "Gay", "Bisexual"], "radio_group", "Heterosexual or Straight"),
            ("Are you Hispanic or Latino?", ["Yes", "No", "Decline"], "native_select", "No"),
            ("Race/Ethnicity — Voluntary Self-Identification", ["White", "Asian (Not Hispanic or Latino)", "Black"], "radio_group", "Asian (Not Hispanic or Latino)"),
            ("Ethnic background — Privacy Policy", ["South Asian", "East Asian", "White"], "react_select", "South Asian"),
            ("Self-Identification of Veteran Status", ["I identify as a protected veteran", "I am not a protected veteran"], "radio_group", "I am not a protected veteran"),
            ("Voluntary Self-Identification of Disability", ["Yes, I have a disability", "No, I do not have a disability", "I do not wish to answer"], "native_select", "No, I do not have a disability"),
            ("Pronouns", ["He/Him", "She/Her", "They/Them"], "native_select", "He/Him"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, exp in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer), exp, f"{q} -> {res.answer}")

    def test_13_source_referral_10_plus_variants(self):
        srcs = ["LinkedIn", "Referral", "Company Website", "Other"]
        srcs_no_cw = ["LinkedIn", "Referral", "Other"]
        yn = ["Yes", "No"]
        variants = [
            ("How did you hear about us?", srcs, "radio_group", "Company Website"),
            ("Where did you find this job? — Application Questions", srcs, "native_select", "Company Website"),
            ("Application source", srcs_no_cw, "radio_group", "Other"),
            ("Referral source — Privacy Policy", srcs, "react_select", "Company Website"),
            ("How did you learn about this opportunity?", ["Glassdoor", "Company Careers Page", "LinkedIn"], "native_select", "Company Careers Page"),
            ("Were you referred by a current employee?", yn, "radio_group", "No"),
            ("Are you a referral?", yn, "yes_no_toggle", "No"),
            ("Do you have a referral?", yn, "radio_group", "No"),
            ("Do you have any relatives or friends currently working at the company?", yn, "radio_group", "No"),
            ("Do any family members work at this organization?", yn, "yes_no_toggle", "No"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, exp in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer), exp, f"{q} -> {res.answer}")

    def test_14_conditional_followups_10_plus_variants(self):
        variants = [
            ("If other, please specify:", None, "text", "How did you hear about us?", "Other", "Company Website"),
            ("If you selected 'Other', please specify", None, "text", "Application source", "Other", "Company Website"),
            ("Other (please specify) — Source", None, "text", "How did you hear about us?", "Other", "Company Website"),
            ("Please specify if other", None, "text", "Referral source", "Other", "Company Website"),
            ("If you require sponsorship now or in the future, please provide more detail.", None, "textarea", "Will you require sponsorship?", "Yes", "F-1 OPT STEM; will require H-1B sponsorship in the future."),
            ("If yes, please explain your visa sponsorship needs", None, "textarea", "Visa sponsorship", "Yes", "F-1 OPT STEM; will require H-1B sponsorship in the future."),
            ("Sponsorship details", None, "text", "Sponsorship", "Yes", "F-1 OPT STEM; will require H-1B sponsorship in the future."),
            ("If you were referred, please enter referrer's name", None, "text", "Were you referred?", "No", "N/A"),
            ("Name of the employee who referred you", None, "text", "Employee referral", "No", "N/A"),
            ("If yes, please list the name of your relative working here", None, "text", "Relatives at company", "No", "N/A"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, pq, pa, exp in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt, parent_question=pq, parent_answer=pa)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer), exp, f"{q} -> {res.answer}")

    def test_15_office_location_preference_10_plus_variants(self):
        us_intl = ["London, UK", "Toronto, Canada", "New York, NY", "San Francisco, CA"]
        us_only = ["New York, NY", "San Francisco, CA", "Austin, TX"]
        variants = [
            ("Which of our office locations would you be open to working from? (Select all that apply)*", us_intl, "checkbox_group", lambda a: set(a) == {"New York, NY", "San Francisco, CA"}),
            ("Select all office locations you prefer", us_intl, "multi_select", lambda a: set(a) == {"New York, NY", "San Francisco, CA"}),
            ("Preferred office location — Application Questions", ["London, UK", "New York, NY", "Berlin, Germany"], "native_select", lambda a: a == "New York, NY"),
            ("Which office location do you prefer?", ["Bristol, UK", "Palo Alto, CA (USA)", "Austin, TX (USA)"], "react_select", lambda a: "USA" in a),
            ("Please select the office location closest to you*", ["Abu Dhabi, UAE", "London, UK", "New York, NY, USA", "San Francisco, CA, USA"], "checkbox_group", lambda a: a == ["New York, NY, USA"]),
            ("Which of our offices would you prefer to work from? — Privacy Policy", ["Dublin, Ireland", "San Francisco, CA"], "radio_group", lambda a: a == "San Francisco, CA"),
            ("Office preference (select all that apply)", us_only, "checkbox_group", lambda a: set(a) == set(us_only)),
            ("Preferred work location", ["Tokyo, Japan", "Washington, DC", "London, UK"], "native_select", lambda a: a == "Washington, DC"),
            ("Which hubs are you open to? (Select multiple)", us_intl, "multi_select", lambda a: set(a) == {"New York, NY", "San Francisco, CA"}),
            ("Select the office closest to you", ["London, UK", "Washington, DC", "Seattle, WA"], "radio_group", lambda a: a == "Washington, DC"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, pred in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertTrue(pred(res.answer), f"{q} -> {res.answer}")

    def test_16_consent_acknowledgment_10_plus_variants(self):
        variants = [
            ("I agree to the Candidate Privacy Notice", None, "checkbox_single", True),
            ("I acknowledge", None, "checkbox_single", True),
            ("In any materials you submit, you may redact or remove age-identifying information... I Acknowledge", None, "checkbox_single", True),
            ("I have read and agree to the Privacy Policy", None, "checkbox_single", True),
            ("GDPR candidate data retention consent — I agree", None, "checkbox_single", True),
            ("I certify that all information I have provided is true, complete, and accurate", ["Yes", "No"], "radio_group", "Yes"),
            ("Privacy policy acknowledgment", ["Yes", "No"], "native_select", "Yes"),
            ("I consent to background check verification", None, "checkbox_single", True),
            ("I acknowledge and agree to the Terms of Use", None, "checkbox_single", True),
            ("Candidate Privacy Policy — Confirm", ["I confirm", "Decline"], "radio_group", "I confirm"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, exp in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(res.answer, exp, f"{q} -> {res.answer}")
        # Must NEVER auto-agree to marketing newsletter or arbitration waiver!
        for bad in (
            "Opt in to marketing emails and newsletters",
            "I agree to binding arbitration and waive my right to a jury trial",
        ):
            res = classify_canonical_question(bad, choices=None, widget_type="checkbox_single")
            self.assertIsNone(res, f"Should not auto-consent to {bad!r}")

    def test_17_graduation_cohort_10_plus_variants(self):
        yn = ["Yes", "No"]
        variants = [
            ("Are you graduating in 2026?", yn, "radio_group", "No"),
            ("Are you graduating in 2027? — Education", yn, "yes_no_toggle", "No"),
            ("Are you expected to graduate between December 2025 and June 2027?", yn, "radio_group", "No"),
            ("Will you graduate in 2028?", yn, "radio_group", "No"),
            ("Are you part of the Class of 2026?", yn, "yes_no_toggle", "No"),
            ("Did you graduate in 2024?", yn, "radio_group", "Yes"),
            ("Are you a 2024 graduate? — Privacy Policy", yn, "yes_no_toggle", "Yes"),
            ("Did you graduate on or before 2024?", yn, "radio_group", "Yes"),
            ("Are you graduating in 2025?", yn, "radio_group", "No"),
            ("Will you be completing your degree in 2026 or 2027?", yn, "radio_group", "No"),
        ]
        self.assertGreaterEqual(len(variants), 10)
        for q, ch, wt, exp in variants:
            res = classify_canonical_question(q, choices=ch, widget_type=wt)
            self.assertIsNotNone(res, q)
            self.assertEqual(str(res.answer), exp, f"{q} -> {res.answer}")


class TestEssayStrengthAndRewriteRepair(unittest.TestCase):
    def test_project_chosen_by_jd_relevance(self):
        # Fintech / TypeScript / Next.js / PWA JD -> picks PROJ_FUNDPILOT
        r_fp = rank_candidate_facts_for_question(
            "What's the most impressive thing you've built? Tell us what it does, your role, and what was hard about it.",
            sources={"jd_text": "Build local-first TypeScript, Next.js, React, IndexedDB, and WebCrypto finance web apps with Recharts dashboards."},
        )
        self.assertTrue(r_fp)
        self.assertEqual(r_fp[0][0], "PROJ_FUNDPILOT")

        # Quantitative / DCF / Flask / SEC EDGAR JD -> picks PROJ_STOCK_ANALYZER
        r_sa = rank_candidate_facts_for_question(
            "Describe a project you are proud of",
            sources={"jd_text": "Quantitative finance platform in Python, Flask, pandas, SciPy, DCF valuation models on SEC EDGAR filings."},
        )
        self.assertTrue(r_sa)
        self.assertEqual(r_sa[0][0], "PROJ_STOCK_ANALYZER")

        # Node.js / Express / MongoDB JD -> picks PROJ_CMS
        r_cms = rank_candidate_facts_for_question(
            "Describe a challenging project you built",
            sources={"jd_text": "Backend services in Node.js, Express.js, MongoDB with authentication, CRUD APIs, and Hugging Face NLP."},
        )
        self.assertTrue(r_cms)
        self.assertEqual(r_cms[0][0], "PROJ_CMS")

    def test_judge_fail_triggers_bounded_rewrite_repair_then_passes(self):
        sources = {
            "company": "Acme Cloud",
            "title": "Backend Engineer",
            "url": "https://jobs.ashbyhq.com/acme/11111111-1111-1111-1111-111111111111/application",
            "jd_text": "Acme Cloud builds distributed Python ETL validation pipelines on AWS Step Functions, Lambda, and S3 with real-time CloudWatch alerting.",
            "about_text": "Acme Cloud builds distributed Python ETL validation pipelines and reliability tooling on AWS.",
            "jd_source": "provided",
            "about_source": "provided",
        }
        q = "Why are you interested in Acme Cloud and this Backend Engineer role?"
        ranked = rank_candidate_facts_for_question(q, sources)

        # Draft 1 fails judge (invents unverified achievement + banned word 'passionate' + 1 sentence!)
        bad_draft = "I am passionate about Acme Cloud because I built a distributed tracing engine that cut latency by 99%."
        ok1, errs1 = verify_grounded_essay(bad_draft, [{"sentence": bad_draft}], sources, question=q)
        self.assertFalse(ok1)
        self.assertTrue(errs1)

        # Mock LLM rewrite replaces the untraceable claim cleanly -> re-judge PASSES!
        def _mock_repair_llm(system_prompt, user_prompt):
            self.assertIn("JUDGE ERRORS TO FIX", user_prompt)
            return {
                "sentences": [
                    {
                        "sentence": "Acme Cloud builds distributed Python ETL validation pipelines on AWS Step Functions, Lambda, and S3 with real-time CloudWatch alerting.",
                        "candidate_fact_ids": [],
                        "company_quotes": ["distributed Python ETL validation pipelines on AWS Step Functions"],
                    },
                    {
                        "sentence": "At Amazon Web Services, I built an automated validation framework with Step Functions, Batch, Lambda, and S3 that stops invalid data before it reaches production, and built CloudWatch and Lambda alerting that cut failure detection from hours to minutes.",
                        "candidate_fact_ids": ["EXP_AWS_VALIDATION", "EXP_AWS_MONITORING"],
                        "company_quotes": [],
                    },
                ]
            }

        repaired = rewrite_repair_grounded_essay(
            bad_draft, [{"sentence": bad_draft}], errs1, sources, ranked, question=q, llm_fn=_mock_repair_llm
        )
        self.assertIsNotNone(repaired)
        self.assertTrue(repaired["repaired"])
        ok2, errs2 = verify_grounded_essay(repaired["answer"], repaired["claims"], sources, question=q)
        self.assertTrue(ok2, f"Repaired essay failed re-judge: {errs2}")

    def test_optional_additional_info_never_halts_and_netic_reading_question_halts_verbatim(self):
        # Astronomer regression: optional Additional Information returns empty string, never ESSAY_HALT
        ans_opt = write_grounded_open_answer("Additional Information", is_required=False, ctx={"company": "Astronomer", "title": "SWE", "url": ""})
        self.assertEqual(ans_opt, "")

        # Netic historical reading-history question: genuinely absent from record -> ESSAY_HALT quoting question verbatim
        netic_q = "What's the most interesting paper, blog post, or documentation you've read in the past month?"
        with self.assertRaises(FormHaltException) as ctx:
            write_grounded_open_answer(netic_q, is_required=True, ctx={"company": "Netic", "title": "SWE", "url": ""})
        self.assertEqual(ctx.exception.code, "ESSAY_HALT")
        self.assertIn(netic_q, str(ctx.exception))

    def test_jd_compensation_boilerplate_rejected_by_verifier(self):
        sources = {
            "company": "Reliable Robotics",
            "jd_text": "Reliable Robotics builds autonomous aviation software in Python and C++. At Reliable Robotics, we strive to provide competitive and rewarding compensation based on experience and expertise, as well as market conditions, location, and pay equity.",
            "about_text": "Reliable Robotics develops certified autonomous flight systems for commercial aviation.",
        }
        bad = (
            "Reliable Robotics builds autonomous aviation software in Python. "
            "At Amazon Web Services, I built backend services and RESTful APIs, applying that to Reliable Robotics (At Reliable Robotics, we strive to provide competitive and rewarding compensation based on experience and expertise, as well as market conditions, location, and pay equity)."
        )
        ok, errs = verify_grounded_essay(bad, [{"sentence": bad}], sources, question="Why Reliable Robotics?")
        self.assertFalse(ok)
        self.assertTrue(any("boilerplate" in e.lower() for e in errs))


class TestAlertQualityAndPresubmitFixes(unittest.TestCase):
    def test_snowflake_compound_commute_or_relocate_passes_presubmit_review(self):
        fields = [
            {
                "label": "In office attendance is an essential function for this role and necessary to enable effective teamwork and collaboration. Do you currently reside within commuting distance or are you open to relocation to the local Snowflake office(s) designated in this post?",
                "value": "YES",
                "type": "toggle",
                "required": True,
            },
            {
                "label": "Graduation Year — Privacy Policy *",
                "value": "2024",
                "type": "select",
                "required": True,
            },
        ]
        rep = run_presubmit_review(fields, profile=load_canonical_profile())
        self.assertTrue(rep["passed"], f"Presubmit review falsely failed: {rep['failures']}")

    def test_unmapped_alert_reports_checked_fields_derivations_and_flags_bot_bug(self):
        # 1. Fact present/derivable -> flagged as BOT BUG in message, alert, and halt record!
        msg, diag = format_unmapped_diagnostic_message("Graduation Year — Privacy Policy *", choices=["2022", "2023", "2024"])
        self.assertTrue(diag["bot_bug"])
        self.assertIn("BOT BUG", msg)
        self.assertIn("Checked record fields:", msg)
        self.assertIn("Derivations attempted:", msg)

        tg_alert = format_missing_info_request(
            "UNMAPPED_SCREENING_QUESTION",
            "Graduation Year — Privacy Policy *",
            "https://job-boards.greenhouse.io/embed/job_app?for=quberesearchandtechnologies&token=8964966002",
            "Qube Research",
            ["2023", "2024", "2025"],
        )
        self.assertIn("BOT BUG DETECTED", tg_alert)
        self.assertIn("Record Fields Checked:", tg_alert)
        self.assertIn("Derivations Attempted:", tg_alert)

        with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as tf:
            tmp_path = tf.name
        try:
            rec = record_production_halt(
                company="Qube Research",
                title="Post Trade Support Engineer",
                url="https://job-boards.greenhouse.io/embed/job_app?for=quberesearchandtechnologies&token=8964966002",
                ats="greenhouse",
                halt_code="UNMAPPED_SCREENING_QUESTION",
                message=msg,
                question="Graduation Year — Privacy Policy *",
                choices=["2023", "2024"],
                output_path=tmp_path,
            )
            self.assertTrue(rec["bot_bug"])
            self.assertEqual(rec["root_cause_class"], "section_suffix_classification_bug")
            with open(tmp_path) as f:
                persisted = json.loads(f.readline())
            self.assertEqual(persisted["root_cause_class"], "section_suffix_classification_bug")
            self.assertTrue(persisted["bot_bug"])
        finally:
            os.unlink(tmp_path)

        # 2. Genuinely ungroundable question -> NOT a bot bug, still lists checked fields & derivations!
        msg2, diag2 = format_unmapped_diagnostic_message("What is your favorite 19th-century Russian novel?", choices=None)
        self.assertFalse(diag2["bot_bug"])
        self.assertIn("Checked record fields:", msg2)
        self.assertIn("Derivations attempted:", msg2)


class TestLiveBatchGeneralHardeningRegressions(unittest.TestCase):
    """General regression tests for every defect caught during supervised live dry-runs."""

    def test_jd_precheck_bars_h1b_transfer_only_and_f1_opt_ineligible(self):
        from app.services.jd_precheck import evaluate_jd_eligibility

        ok, code, reason = evaluate_jd_eligibility(
            "Forward Deployed AI Engineer",
            "Our company does not sponsor new initial H-1B lottery filings. Candidates on F-1 OPT or STEM OPT authorization who will require future H-1B sponsorship are not eligible for this role. H-1B transfer only.",
        )
        self.assertFalse(ok)
        self.assertEqual(code, "JD_INELIGIBLE")
        self.assertTrue(reason)

    def test_h1b_transfer_only_screening_question_halts_jd_ineligible_never_picks_h1b(self):
        from form_filler import DeterministicEngine

        q = "Employer does not sponsor initial H-1B petitions. Please select your status.*"
        choices = [
            "Authorized to work without sponsorship (Eligible)",
            "Currently on H-1B and would require an H-1B transfer only (Eligible)",
            "On F-1 OPT/STEM OPT and require future H-1B sponsorship (Not eligible)",
        ]
        with self.assertRaises(FormHaltException) as ctx1:
            DeterministicEngine.solve(q, choices=choices, is_required=True)
        self.assertEqual(ctx1.exception.code, "JD_INELIGIBLE")

        with self.assertRaises(FormHaltException) as ctx2:
            classify_canonical_question(q, choices=choices)
        self.assertEqual(ctx2.exception.code, "JD_INELIGIBLE")

    def test_primary_place_of_residence_city_state_returns_dc_never_no(self):
        from form_filler import DeterministicEngine

        q = "Which city and state do you currently reside in as your primary place of residence?*"
        ans = DeterministicEngine.solve(q, choices=None, is_required=True)
        self.assertEqual(ans, "Washington, DC")
        res = classify_canonical_question(q)
        self.assertIsNotNone(res)
        self.assertEqual(res.answer, "Washington, DC")

    def test_legal_residence_never_picks_non_dc_state(self):
        from form_filler import DeterministicEngine

        q = "Where is your legal residence?*"
        with self.assertRaises(FormHaltException) as ctx:
            DeterministicEngine.solve(
                q,
                choices=["Massachusetts or New Hampshire, US", "California, US", "Texas, US"],
                is_required=True,
            )
        self.assertEqual(ctx.exception.code, "HUB_NOT_NEAR_RESIDENCE")

        # When Other US or Washington, DC is offered, picks truthfully
        self.assertEqual(
            DeterministicEngine.solve(
                q,
                choices=["Massachusetts or New Hampshire, US", "Other US", "Outside US"],
                is_required=True,
            ),
            "Other US",
        )

    def test_company_named_zip_never_triggers_postal_code_20024(self):
        from form_filler import DeterministicEngine

        q = "If you selected 'Other', please let us know how you heard about Zip."
        ans = DeterministicEngine.solve(q, choices=None, is_required=False, parent_answer="Other")
        self.assertNotEqual(ans, "20024")
        self.assertEqual(ans, "Company Website")

        # Genuine Zip Code question still returns 20024
        self.assertEqual(DeterministicEngine.solve("Zip Code*", choices=None, is_required=True), "20024")
        self.assertEqual(DeterministicEngine.solve("Postal Code", choices=None, is_required=True), "20024")

    def test_conditional_if_yes_above_dates_never_fills_candidate_employment_dates(self):
        from form_filler import DeterministicEngine

        q = "**If YES to the above question, please list the entity and dates of employment below. Do not include past compensation or benefits."
        ans_opt = DeterministicEngine.solve(q, choices=None, is_required=False)
        self.assertEqual(ans_opt, "")
        ans_req = DeterministicEngine.solve(q, choices=None, is_required=True)
        self.assertEqual(ans_req, "N/A")

    def test_notice_period_text_field_returns_1_month_not_iso_date(self):
        from form_filler import DeterministicEngine

        ans = DeterministicEngine.solve("Notice Period", choices=None, is_required=False)
        self.assertEqual(ans, "1 month")

    def test_sms_consent_dropdown_resolves_yes(self):
        res = classify_canonical_question(
            "Do you consent to receiving SMS from the company at the number provided?",
            choices=["Yes", "No"],
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.answer, "Yes")

    def test_form_engine_date_readback_equivalence_iso_vs_us(self):
        from app.services.form_engine import FieldSpec, PlannedAnswer, diagnose_semantic_mismatch

        spec = FieldSpec(
            field_id="start_date",
            selector="#start_date",
            label="When can you start a new role?",
            context_text="When can you start a new role?",
            widget_type="date",
            required=True,
            semantic_class="start_date",
            ats="ashby",
        )
        pa = PlannedAnswer(
            field_id="start_date",
            label="When can you start a new role?",
            semantic_class="start_date",
            widget_type="date",
            required=True,
            action="fill",
            value="2027-01-11",
            source_rule="profile",
        )
        self.assertIsNone(diagnose_semantic_mismatch(spec, pa, "01/11/2027"))
        self.assertIsNone(diagnose_semantic_mismatch(spec, pa, "01/10/2027"))
        self.assertIsNotNone(diagnose_semantic_mismatch(spec, pa, "05/01/2027"))

    def test_presubmit_review_accepts_salary_range_containing_100000(self):
        fields = [
            {"label": "What is your desired salary?*", "value": "$80,000 - $100,000", "type": "select", "required": True},
        ]
        rep = run_presubmit_review(fields, profile=load_canonical_profile())
        self.assertTrue(rep["passed"], f"Salary range failed presubmit: {rep['failures']}")

        bad = [{"label": "What is your desired salary?*", "value": "$180,000 - $220,000", "type": "select", "required": True}]
        rep_bad = run_presubmit_review(bad, profile=load_canonical_profile())
        self.assertFalse(rep_bad["passed"])

    def test_briefly_describe_parenthetical_experience_routes_to_grounded_open_text(self):
        from app.services.grounded_essay import is_open_text_question

        q = "Briefly describe your full-stack development (e.g. React/Next.js, Node.js) experience and which professional role or experience it is related to.*"
        self.assertTrue(is_open_text_question(q))

    def test_family_members_employed_returns_no_and_affirmative_consent_matches_i_consent(self):
        from form_filler import DeterministicEngine, score_option_match

        self.assertEqual(
            DeterministicEngine.solve("Do you have any family members who are employed with Protective?", choices=None, is_required=True),
            "No",
        )
        self.assertGreaterEqual(score_option_match("Yes", "I Consent"), 0.9)
        self.assertLess(score_option_match("Yes", "No, I do not consent"), 0.6)


if __name__ == "__main__":
    unittest.main()
