# AutoApply / Job Scout — Project Definition

## Overview
Automated job search, eligibility gating, grounded form-filling, pre-submit verification, and evidence-backed submission engine for Siddhesh Santosh Sawant across **Greenhouse**, **Ashby**, and **Lever**.

## Core Invariants (Non-Negotiable Boundaries)
- **Single Source of Truth**: `profile.json` + canonical resume (`SiddheshResume.pdf`) + cover letter (`SiddheshSawantCoverLetter.pdf`) + GitHub (`sids202001`) + Portfolio (`siddhesh202001-portfolio.netlify.app`). Startup consistency check (`candidate_truth.verify_startup_consistency`) enforces parity.
- **Zero Fabrication / Closed-World Grounding**: Every screening answer and essay claim must trace to verified candidate records or derivation rules. Genuine ungroundable questions halt cleanly (`ESSAY_HALT` / `UNMAPPED_SCREENING_QUESTION`).
- **Canonical Answers**: Authorized to work in US (`Yes`), requires sponsorship (`Yes`, `H-1B`, `F-1 OPT (STEM Eligible)`), not a US Person (`No`), disability (`No, I do not have a disability`), willing to relocate anywhere in US (`Yes`), start date (`submit date + 1 month`), salary (`$100,000` / `$60/hr`).
- **Safety & Politeness**: 5 `SUBMITTED` per company per 14 days, 60-minute per-company cooldown, 150s fixed pacing between applications, 50/day cap, hard limits respected, CAPTCHA cleanly parked (`CHALLENGE_BLOCKED` — never bypassed), auto-submit mode enabled (`AUTO_SUBMIT=true`, `REQUIRE_MANUAL_APPROVAL=false`).
- **No Company-Specific Patches**: Every defect is fixed at the root-cause class level.

## Current Milestone
**v2.0 — Full Snapshot Audit, Complete Candidate Training, Three-Portal Widget Hardening & Zero-Preventable-Halt Live Proof** (started 2026-12-11).
