# Ralph Test-Iteration Loop Log (Milestone v2.0)

- **Bounds**: Dry-runs and tests only inside the loop, no live submissions mid-loop, max 30 iterations, `DEFERRED.md` for anything blocked.
- **Started**: 2026-12-11
- **Completed**: 2026-12-11 (11 iterations total; 0 deferred items)

## Iterations
- **Iteration 1**: Ran new suites (`test_phrasing_robustness_and_derivations.py`, `test_portal_hardening_corpus.py`, `test_form_engine_corpus.py`). Caught `label_and_derivation.py` regex word-boundary edge cases (`relocat\b`, `Sponsorship?\b`, `permitted to work`, `in a degree`) and Greenhouse Remix `.select-shell` `<label>` sibling lookup.
- **Iteration 2**: Fixed `label_and_derivation.py` patterns, `form_filler.py` JS syntax typo (`if (p)`), and restored `_verify_resume_in_dom` bool compatibility while adding `_verify_resume_in_dom_with_evidence`.
- **Iteration 3**: Fixed exact-before-relocate choice priority, `Candidate Privacy Policy — Confirm`, and Greenhouse Remix `.select-shell` container matching. All 32 new tests green.
- **Iteration 4**: Ran full pytest suite (465 tests). Caught 2 legacy test regressions in `test_general_rules_nov25_part2.py` (stateless optional conditional follow-up + Lever post-fill `#term-co` parent context).
- **Iteration 5**: Scoped Source=`Other` `"Company Website"` override strictly to `parent_answer == "other"` and added parent-question tracking in `form_engine.py`.
- **Iteration 6**: Cleaned up temp test screenshot in `test_upload_unverified_records_dom_evidence_and_root_cause_class`.
- **Iteration 7**: Full pytest suite green — **465 passed, 0 failed**.
- **Iteration 8**: Executed Live Dry-Run Iteration 1 across 12 postings (4 GH, 4 Ashby, 4 Lever) and visually inspected every screenshot. Caught 6 real general bugs: (1) H-1B transfer-only / F-1 OPT exclusion missed by `jd_precheck` and `_pick` (`Locus Robotics`), (2) `"Which city and state do you currently reside in?"` hijacked to `"No"` & `"Where is your legal residence?"` picking non-DC state, (3) company name `"Zip"` triggering postal-code `"20024"`, (4) `"If YES to the above question, list dates of employment"` hijacked by `derive_answer_from_records`, (5) `"Notice Period"` getting ISO date, (6) Greenhouse Remix iframe detection + Ashby Phone/SMS radio separation + Ashby Location/Date readback.
- **Iteration 9**: Fixed all 6 general bugs across `jd_precheck.py`, `form_guards.py`, `label_and_derivation.py`, `form_filler.py`, `form_engine.py`; added 9 regression tests (`37/37` green). Replaced ineligible `Locus Robotics` (H-1B transfer only) and `Runlaminar` (manufacturing/chemical). Executed Live Dry-Run Iteration 2: all 4 Ashby postings achieved **0 readback mismatches, 0 missing required, PASS presubmit**; exposed 4 remaining general bugs (`presubmit_review.py` salary range `$80,000 - $100,000`, `grounded_essay.py` parenthetical `"Briefly describe your ... experience"`, `form_filler.py` `"I Consent"` affirmative cluster & early `"family members employed"` check).
- **Iteration 10**: Fixed all 4 general bugs, added 3 more regression tests (`40/40` green), ran Dry-Run Iteration 3 delta (`Taxreliefadvocates` PASS with full FundPilot+StockAnalyzer essays, `Protective` Lever 17/17 clean to hCaptcha, `Moloco` 4th GH PASS). All 12 live-batch postings verified clean in dry-run with **0% preventable halts**.
- **Iteration 11**: Ran full pytest suite; caught headless Chromium `_human_fill` keystroke-tail retry race in `test_ashby_netic_snowflake_full_widget_and_chip_upload_hardening`, hardened `_human_fill` retry with DOM reset, re-ran full pytest suite → **477 passed, 0 failed** (194.19s). Exited Ralph loop for supervised live-submit pass.


---

# Ralph Test-Iteration Loop Log (Milestone v2.1)

- **Bounds**: Dry-runs and tests only inside the loop, no live submissions mid-loop, max 30 iterations, `DEFERRED.md` for anything blocked.
- **Started**: 2026-12-11
- **Completed**: 2026-12-11 (**5 iterations** total; 0 deferred items)

## Iterations
- **Iteration 1 (P0 + P1 Foundation & Unit Suite)**: Fixed GPA UI placeholder (`3.8` -> `3.71`) and `"Graduate GPA — Education"` graduation-date hijack; closed Jobgether terminal-parking canonical job-ID bypass (`retry_queue.py`) and wired `CHALLENGE_BLOCKED` circuit-breaker calls (`resume_bot.py`); migrated & annotated `company_submissions` (`verified` column, row `505` unverified) and `role_attempts` (`receipt_verified`, `verification_tier`); isolated provisional unconfirmed items (`SMS Group`, `Odoo`, `D3.js`, `Android Studio`, `CloudFormation`) as uncitable; built `app/services/requirement_evidence.py`, Tier-2 telemetry, and multi-part coverage/no-stub gate. Ran full pytest -> **485 passed, 0 failed**.
- **Iteration 2 (20-Posting Dry-Run Pass 1)**: Dry-ran initial 20 live postings across GH/Ashby/Lever. Caught 8 general classes: `"how did you first learn"`, `"current or previous <company> employee"`, multi-select work-arrangement checkboxes, `"working out of our <US city> office"`, standalone signature `"Date"`, `"currently use AI tools"` + negative-parent conditional hijack in `form_guards.py`, custom non-resume `.txt` coding-test file upload in `AuditRetry`, required US-citizenship `JD_INELIGIBLE` guard, and Ashby `role="combobox"` skip + no blind `filter_choices[0]` fallback (`Amplitude` Race/Ethnicity).
- **Iteration 3 (General Fixes + Fresh Replacements Dry-Run)**: Fixed all 8 general classes + fixed critical 2-letter state substring collision (`"CO"` inside `"District of COlumbia"` in `universal_registry.py`) + `"what visa are you on"` in `label_and_derivation.py`. Replaced ineligible/closed postings (`Quantiq`, `Grvty`, `Nasdaq`, `Kira`, `Patchmypc`, `Pathward`) with 6 clean live postings (`Mercury`, `Krollbondratingagency`, `Cerebras`, `Blee`, `Handshake`, `Suno`). 19/20 dry-run clean; `Suno` exposed `_qa_registry_key` trailing `*` mismatch.
- **Iteration 4 (Suno Visual Audit & Checkbox/Presubmit Hardening)**: Visually inspected `Amplitude` and `Suno` screenshots. Fixed `_qa_registry_key` trailing `*`/`✱` normalization (`closed_world_qa.py`), `"work out of (?:our|the) <US city> office"` with non-US guard (`label_and_derivation.py`), `AuditRetry` mutual-exclusion & label-matching guard for checkboxes/radios + `FormHaltException` re-raise (`form_filler.py`), and ADA reasonable-accommodation boilerplate exclusion from EEO disability rule (`presubmit_review.py`). Added regression tests for every class.
- **Iteration 5 (Final Verification)**: Re-ran `Suno` dry-run (`DRY_RUN_PASS`, `presubmit=PASS`, Tier-2 `1/1/0`, only `Yes` checked, 0 readback mismatches) and full pytest suite -> **497 passed, 0 failed** (197.34s). Exited Ralph loop for supervised live-submit pass.


---

# Ralph Test-Iteration Loop Log (Final Bundle — Maintenance Mode Closeout)

- **Started**: 2026-12-12
- **Completed**: 2026-12-12 (**3 iterations**; 0 deferred items)

## Iterations
- **Iteration 1 (Core Fixes + Greenhouse Readback Dry-Runs)**: Fixed Greenhouse Remix readback model (`#country` phone country code, `#iti-0__search-input` skip, optional custom `Attach` file input, `Acknowledge/Confirm` consent select, KBRA sponsorship vs government-agency guard), added automatic ATS JD hydration + 11-cluster extraction (`Geniussports` 0->10, `Mercury` 1->6, `KBRA` 1->6, `Moloco` 10), hardened `jd_precheck.py` TS/SCI/Secret clearance bar + unified supervised eligibility gate, wired bounded single-fetch Greenhouse email-code completion (`code_fetcher.py` + `resume_bot.py`), and added template-language/buzzword gate (`grounded_essay.py` + `presubmit_review.py`). Greenhouse dry-runs dropped from 2–4 mismatches to **0 mismatches** across Mercury, KBRA, and Moloco.
- **Iteration 2 (10-Sample Essay Quality Audit & 30B Writer Upgrade)**: Upgraded essay writer to `nvidia/nemotron-3.5-lightning-30b-a3b` (`enable_thinking=False`), isolated project vs incident fact sets, fixed `"What year did you graduate"` & `"Describe a challenging technical problem"` edge cases -> **32/32 new tests green** and **10/10 essay samples PASS**, exposing subtle third-person leak on `about_yourself`, repeated opener on `technical_problem`, and `FundPilot` comma-threshold false positive.
- **Iteration 3 (Humanized Voice Polish & Full Suite Verification)**: Fixed first-person voice, added third-person/repeated-opener/verbatim-duplicate guards in `check_template_language`, refined `(Tech: ...)` prose check and offline composer opener variation -> **10/10 humanized samples PASS**, full pytest regression suite **529 passed, 0 failed** (211.62s). Exited loop for live completions (`Moloco` 6960 via 8-box email code, `Mercury` 6961, `KBRA` 6962; `Redapt Sr.`/`Clickhouse Sr.` blocked by targeting gate; `Agentdynamics` queued 1 clean retry; `Whoop` clean retry parked on reCAPTCHA Enterprise).
