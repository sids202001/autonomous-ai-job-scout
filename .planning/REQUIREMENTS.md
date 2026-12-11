# Milestone v2.0 Requirements

## 1. Snapshot-Folder Audit (AUDIT-01..03)
- **AUDIT-01**: Inventory every screenshot in `~/Desktop/screenshots` and preserved bot snapshot folders, recording company, role, portal, date, outcome shown, and visible defects.
- **AUDIT-02**: Group every visible defect (and mandatory Dec 10–11 alerts: Qube Research `Graduation Year — Privacy Policy` and Netic Ashby `UPLOAD_UNVERIFIED`) into general root-cause classes. Mark correct halts (CAPTCHA, employer cap, genuinely ungroundable question) as correct.
- **AUDIT-03**: Every defect class gets a general fix (no company-specific patches) and a regression corpus test.

## 2. Candidate Data Training (DATA-01..04)
- **DATA-01**: Diff closed-world fact ledger & `CANDIDATE_FACTS` against `profile.json`, `SiddheshResume.pdf`, `SiddheshSawantCoverLetter.pdf`, GitHub (`sids202001`), and Portfolio (`siddhesh202001-portfolio.netlify.app`); close every gap with citations.
- **DATA-02**: Implement general derivation classes from education and employment records: graduation year/month (default most recent GMU May 2024; named degree/school e.g. B.E./Mumbai → Aug 2022), degree+major, years of experience, employment dates and durations, current/most-recent employer. Never emit "No canonical answer" for a derivable fact.
- **DATA-03**: Strip section headers/suffixes (`"— Privacy Policy"`, EEO headers, etc.) before classification across all solvers. Build a phrasing-robustness pytest suite with >=10 variants for each of the 17+ canonical fact classes (including section-suffixed, inverted, and multi-select phrasings).
- **DATA-04**: Strengthen essay pipeline: always plan why-role/company, describe-a-project, and relevant-experience from `CANDIDATE_FACTS` + JD (project chosen by JD relevance); strip JD compensation boilerplate; trigger 1 bounded rewrite-repair on judge FAIL before halting; never `ESSAY_HALT` on optional "Additional Information" fields; quote verbatim question on genuine `ESSAY_HALT`.

## 3. Portal Hardening (PORTAL-01..04)
- **PORTAL-01 (Greenhouse)**: React-Select single & multi-select (including `[]` suffixed and `.select-shell`), CSS.escape numeric IDs, fix inverted location combobox branch, fix broken XPath ancestor description concat, EEO/demographic fields without blind `clean_opts[0]`, graduation & date selects (full/abbr/numeric month), file uploads, phone/country React-Select, accurate required-marker detection.
- **PORTAL-02 (Ashby)**: Wait for `"Fetching application form"` spinner to clear before acting; case-insensitive Yes/No toggle matching & readback (incl. uppercase `YES`/`NO` and hidden-checkbox `NO`); unique DOM handles for nameless autocompletes (no `.first` collisions); upload chip verification (skip Autofill dropzone when dedicated Resume input exists); dismiss datepicker popovers (`Escape` + blur); GDPR consent checkboxes outside field entries; education-history sections; multi-select checkbox groups (never by position); number/salary fields.
- **PORTAL-03 (Lever)**: Location autocomplete commit + verify hidden `selectedLocation` payload (never discard result or allow raw fallback); hCaptcha detection & clean parking; `org`/current-company field protection via post-fill readback/repair; source `"Other"` + `"please specify"` conditional pair → `"Company Website"`; custom question cards (incl. number/email).
- **PORTAL-04 (Unified Upload Verification)**: Accept each portal's real uploaded state (chip/filename/size/Remove-Replace UI or non-empty `files[0]`), poll briefly, retry once, and only then halt — with structured DOM evidence in `data/halt_records.jsonl`.

## 4. Tests & Halt Taxonomy (TEST-01..04)
- **TEST-01**: Regression corpus covering every root-cause class from the snapshot audit, every portal widget (diverse live-captured fixtures per portal, mandatory Qube & Netic fixtures), every derivation class, and every essay path (incl. judge-fail → rewrite-repair → pass).
- **TEST-02**: Phrasing-robustness suite runs in pytest.
- **TEST-03**: Full pytest suite green with zero tests deleted or weakened.
- **TEST-04**: Every halt record written to `data/halt_records.jsonl` includes `root_cause_class` (and production halts write structured records); zero repeat classes without a corpus case.

## 5. Alert Quality (ALERT-01..02)
- **ALERT-01**: Every UNMAPPED/MISSING alert states which record fields were checked and what derivation was attempted.
- **ALERT-02**: Detect when a halted question asks about a fact present in resume/profile/derivable ledger and flag it explicitly as a bot bug (`bot_bug: true`) in both the alert and the halt record.

## 6. Live Proof & Still-Owed Reports (LIVE-01, REP-01..03)
- **LIVE-01**: Supervised live batch of >=12 eligible live postings (>=4 per portal: Greenhouse, Ashby, Lever), including Qube (`8964966002`) and Netic (`6cf904cf`). Dry-run each to presubmit first; auto-submit those passing all gates (respecting caps/cooldown/150s pacing). Target: 0 preventable halts.
- **REP-01**: Dec 5 → now no-applications & auto-mode funnel report (per-day funnel across all 4 periods, daemon timeline, every launch + outcome, approval-card accounting, caps, Telegram dispatch log, ranked root-cause verdict, submissions since flip with receipts).
- **REP-02**: GSD/Ralph confirmation for Dec 7 rebuild (factual audit) and v2.0 milestone (`.planning/` current, Ralph iteration counts, `DEFERRED.md`).
- **REP-03**: Taxonomy remainder explaining the 748 `role_attempts` rows beyond the 1,167 categorized halts.
