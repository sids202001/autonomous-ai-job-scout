"""
Unified Form Automation Engine: PLAN -> FILL -> READ BACK -> REPAIR -> SUBMIT.

Replaces fragile label-regex-only filling with a semantic, Playwright-native pipeline:
1. FormModel Extraction (`extract_form_model`): discovers every interactive control across
   Greenhouse, Ashby, and Lever (including un-asterisked required consent checkboxes and
   hidden committed-value fields like Lever's `selectedLocation`), classifying each field
   by meaning + widget + surrounding context.
2. Pre-Fill Planning (`plan_form_answers`): resolves every field through ONE unified
   semantic QA layer backed by `profile.json` + `closed_world_qa` + `grounded_essay`.
   If any required field cannot be grounded in the candidate's record, halts BEFORE
   touching the form with exact field labels and options.
3. ATS Widget Protocols (`fill_form_plan`): executes commit-verified fill protocols for
   autocompletes (Lever/Ashby/Greenhouse React-Select), checkboxes, radios, toggles,
   file uploads (verified by filename + size > 0), and conditional re-planning.
4. Read-Back & Bounded Repair (`readback_and_repair`): reads every field back from the
   DOM, checks semantic invariants (company != location, duration != "Yes", Lever
   `selectedLocation` committed, Source=Other paired with specify text, required consent
   checked, credential groups = "None of the above", zero-experience = "0 Hours"), and
   repairs mismatches up to `max_repairs` attempts per field before halting.
5. Structured Halt Records (`record_structured_halt`): persists full form model, plan,
   readbacks, repairs tried, and screenshot path to `data/halt_records.jsonl`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger(__name__)

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HALT_RECORDS_PATH = os.path.join(_REPO_ROOT, "data", "halt_records.jsonl")


# ============================================================================
# 1. Data Model: FormModel, FieldSpec, AnswerPlan, PlannedAnswer, Readback
# ============================================================================

@dataclass
class FieldSpec:
    field_id: str
    selector: str
    label: str
    context_text: str
    widget_type: str  # text, textarea, number, file, autocomplete, react_select, native_select, radio_group, checkbox_single, checkbox_group, yes_no_toggle
    required: bool
    semantic_class: str
    name: str = ""
    dom_id: str = ""
    options: List[str] = field(default_factory=list)
    option_selectors: Dict[str, str] = field(default_factory=dict)
    conditional_parent: Optional[str] = None
    ats: str = "generic"


@dataclass
class FormModel:
    ats: str
    url: str
    fields: List[FieldSpec] = field(default_factory=list)

    def by_id(self, field_id: str) -> Optional[FieldSpec]:
        for f in self.fields:
            if f.field_id == field_id:
                return f
        return None


@dataclass
class PlannedAnswer:
    field_id: str
    label: str
    semantic_class: str
    widget_type: str
    required: bool
    action: str  # "fill", "select", "check", "multi_check", "upload", "skip", "halt_unknown"
    value: Any = None
    source_rule: str = ""
    options: List[str] = field(default_factory=list)


@dataclass
class AnswerPlan:
    ats: str
    url: str
    planned: List[PlannedAnswer] = field(default_factory=list)
    blocking_unknowns: List[PlannedAnswer] = field(default_factory=list)

    @property
    def is_ready(self) -> bool:
        return len(self.blocking_unknowns) == 0


@dataclass
class ReadbackMismatch:
    field_id: str
    label: str
    semantic_class: str
    planned_value: Any
    readback_value: Any
    reason: str
    repairs_tried: List[str] = field(default_factory=list)


# ============================================================================
# 2. Semantic Field Classifier (Meaning + Widget + Context, NOT label regex alone)
# ============================================================================

_LOCATION_STR_RE = re.compile(
    r"\b(?:washington,\s*d\.?c\.?|district\s+of\s+columbia|united\s+states|miami,\s*fl|new\s+york,\s*ny|san\s+francisco,\s*ca)\b",
    re.IGNORECASE,
)

_DURATION_Q_RE = re.compile(
    r"\b(?:estimated\s+time\s+needed|how\s+long|how\s+much\s+time|timeline|time\s+frame|timeframe|weeks?\s+or\s+months?|duration)\b",
    re.IGNORECASE,
)

_CONSENT_ACK_RE = re.compile(
    r"\b(?:privacy\s+(?:notice|policy)|candidate\s+privacy|retain\s+candidate\s+records|"
    r"redact\s+or\s+remove\s+age-?identifying|not\s+be\s+penalized\s+for\s+redacting|"
    r"interview\s+work\s+product|confidential\s+information\s+acknowledg|"
    r"i\s+acknowledge|i\s+agree|i\s+have\s+read\s+and\s+agree|"
    r"certify\s+that.*true|data\s+processing|gdpr)\b",
    re.IGNORECASE,
)

_NON_STANDARD_WAIVER_RE = re.compile(
    r"\b(?:marketing\s+emails?|newsletter|promotional\s+offers?|talent\s+(?:pool|community)|"
    r"waive\s+my\s+right\s+to\s+sue|class\s+action\s+waiver)\b",
    re.IGNORECASE,
)

_CREDENTIAL_GROUP_RE = re.compile(
    r"\b(?:pilot\s+certificates?|aviation\s+training|ratings?\b.*completed|"
    r"professional\s+licenses?|certifications?\s+you\s+hold|active\s+licenses?|bar\s+admission)\b",
    re.IGNORECASE,
)

_ZERO_EXP_DOMAIN_RE = re.compile(
    r"\b(?:flight\s+hours|total\s+flight\s+hours|hours\s+of\s+flight|flying\s+hours|"
    r"clinical\s+hours|patient\s+care\s+hours|trucking\s+miles|cdl\s+years)\b",
    re.IGNORECASE,
)

_GENDER_BIRTH_RE = re.compile(
    r"\b(?:gender\s+you\s+identify\s+with\s+(?:the\s+)?same\s+as.*(?:sex|gender).*birth|"
    r"same\s+as\s+(?:the\s+)?(?:biological\s+)?sex\s+registered\s+at\s+birth|"
    r"gender\s+identity.*match.*sex\s+assigned\s+at\s+birth)\b",
    re.IGNORECASE,
)

_OPTIONAL_DEMOGRAPHIC_RE = re.compile(
    r"\b(?:which\s+age\s+group|age\s+bracket|age\s+range|religion\s+or\s+belief|religious\s+belief|"
    r"socio-?economic|caring\s+responsibilities|free\s+school\s+meals|first-?generation)\b",
    re.IGNORECASE,
)

_HARD_LIMIT_DECISION_RE = re.compile(
    r"\b(?:ai\s+notetaker|note-?taker\s+during\s+(?:your\s+)?interviews?|"
    r"years\s+of\s+full-?time\s+experience.*owning\s+projects\s+end-?to-?end|"
    r"owning\s+projects\s+end-?to-?end)\b",
    re.IGNORECASE,
)


def classify_field_semantics(
    label: str,
    context_text: str,
    widget_type: str,
    name: str = "",
    dom_id: str = "",
    options: Optional[List[str]] = None,
) -> str:
    """Classify what a form field is asking by meaning + widget + context."""
    opts = options or []
    lbl = (label or "").strip()
    ctx = (context_text or "").strip()
    combined = f"{lbl} {ctx}".strip()
    low = combined.lower()
    lbl_low = lbl.lower()
    ident_low = f"{name} {dom_id}".lower()

    if widget_type == "file":
        if "cover" in ident_low or "cover letter" in lbl_low or ("additional" in lbl_low and "cover letter" in low):
            return "cover_letter_upload"
        if "transcript" in ident_low or "transcript" in lbl_low:
            return "transcript_upload"
        if "resume" in ident_low or "cv" in ident_low or "resume" in lbl_low or ("attach" in lbl_low and "additional" not in lbl_low):
            return "resume_upload"
        return "other_file_upload"

    # Cover letter text field
    if widget_type in ("textarea", "text") and "cover letter" in lbl_low and "upload" not in lbl_low:
        return "cover_letter_text"

    # Core identity fields (exact name/id + label meaning)
    if ident_low.strip() in ("_systemfield_name", "name") or re.search(r"^(?:preferred\s+)?full\s+name\*?$|^name\*?$", lbl_low):
        return "full_name"
    if re.search(r"\b(?:legal\s+)?first\s+name\b|\bgiven\s+name\b", lbl_low) or name == "first_name" or dom_id == "first_name":
        return "first_name"
    if re.search(r"\b(?:legal\s+)?(?:last\s+name|surname|family\s+name)\b", lbl_low) or name == "last_name" or dom_id == "last_name":
        return "last_name"
    if re.search(r"\bpreferred\s+(?:first\s+)?name\b", lbl_low) or name == "preferred_name":
        return "preferred_name"
    if widget_type == "text" and ("email" in ident_low or re.search(r"^e-?mail\b", lbl_low)):
        return "email"
    if "phone" in ident_low or re.search(r"^phone\b|^mobile\b", lbl_low):
        return "phone"
    if "pronoun" in lbl_low:
        return "pronouns"
    if "linkedin" in lbl_low or "linkedin" in ident_low:
        return "linkedin_url"
    if "github" in lbl_low or "github" in ident_low:
        return "github_url"
    if "portfolio" in lbl_low or "website" in lbl_low or "portfolio" in ident_low:
        return "portfolio_url"

    # Current company vs location (STRICTLY SEPARATED by meaning & DOM attributes)
    if name in ("org", "currentCompany") or dom_id in ("currentCompany", "org") or re.search(
        r"\b(?:current\s+company|current\s+employer|where\s+have\s+you\s+most\s+recently\s+worked|"
        r"most\s+recent\s+(?:workplace|employer|company|organization))\b",
        lbl_low,
    ):
        return "current_company"
    if re.search(r"\b(?:current\s+job\s+title|current\s+title|most\s+recent\s+(?:job\s+)?title)\b", lbl_low):
        return "current_title"
    if (
        name in ("location", "currentLocation")
        or dom_id in ("location-input", "candidate-location", "currentLocation")
        or re.search(r"^(?:current\s+)?location(?:\s*\(city\))?\*?$", lbl_low)
    ):
        return "location_autocomplete" if widget_type in ("autocomplete", "react_select") else "location_text"

    # Hard-limit candidate decision / unverified metric questions (MUST check before generic yes/no or years)
    if _HARD_LIMIT_DECISION_RE.search(low):
        return "hard_limit_unknown"

    # Relocation duration / timeline vs willingness (NEVER confuse duration with yes/no willingness!)
    if "relocat" in low and _DURATION_Q_RE.search(low) and widget_type in ("text", "textarea", "number"):
        return "relocation_duration"

    # Source & conditional "If other, please specify"
    if re.search(r"\b(?:how\s+did\s+you\s+hear|where\s+did\s+you\s+hear|referral\s+source|source\s+of\s+application)\b", lbl_low):
        return "source_select"
    if re.search(r"\bif\s+other\b.*\bspecify\b|\bplease\s+specify\b.*\bother\b", lbl_low):
        return "source_other_specify"

    # Aviation / domain zero-experience questions
    if _ZERO_EXP_DOMAIN_RE.search(low):
        return "zero_experience_domain"

    # Credential / license checkbox groups
    if widget_type == "checkbox_group" and _CREDENTIAL_GROUP_RE.search(low):
        return "credential_checkbox_group"

    # Consent / acknowledgment single checkboxes (even WITHOUT asterisk!)
    if widget_type == "checkbox_single":
        if _NON_STANDARD_WAIVER_RE.search(low):
            return "non_standard_waiver"
        if _CONSENT_ACK_RE.search(low):
            return "consent_acknowledgment"

    # Gender same as sex registered at birth (from Cisgender canonical)
    if _GENDER_BIRTH_RE.search(low):
        return "gender_same_as_birth"

    # Disability EEO (held at "Prefer not to say" until user confirms)
    if re.search(r"\bdisabilit", low) and widget_type in ("radio_group", "native_select", "react_select", "autocomplete"):
        return "disability_eeo"

    # Office location single or multi-select
    if re.search(r"\b(?:office\s+locations?|which\s+of\s+our\s+offices?|location\s+closest\s+to\s+you|work\s+from\s+which\s+office)\b", low):
        return "office_location"

    # On-site / hybrid / relocation willingness
    if re.search(r"\b(?:on-?site|in-?office|commut|relocat|hybrid)\b", low) and widget_type in ("radio_group", "yes_no_toggle", "native_select", "react_select"):
        return "relocation_or_onsite"

    # Optional demographic fields (age group, religion/belief)
    if _OPTIONAL_DEMOGRAPHIC_RE.search(low):
        return "optional_demographic"

    # Generic fallback handled by unified QA layer
    return "general_qa"


# ============================================================================
# 3. FormModel Extraction from Live Playwright DOM (Greenhouse, Ashby, Lever)
# ============================================================================

async def extract_form_model(target, ats: str = "auto") -> FormModel:
    """
    Inspect the live DOM before touching any control and return a complete FormModel.
    Discovers text/textarea/number, file, autocomplete, React-Select, native select,
    radio groups, checkbox groups, Yes/No toggles, AND standalone consent checkboxes.
    """
    url = ""
    try:
        url = target.url if hasattr(target, "url") else ""
    except Exception:
        pass
    if ats == "auto":
        u_low = url.lower()
        if "ashbyhq.com" in u_low:
            ats = "ashby"
        elif "lever.co" in u_low:
            ats = "lever"
        elif "greenhouse.io" in u_low or "grnh.se" in u_low:
            ats = "greenhouse"
        else:
            ats = "generic"

    raw_fields = await target.evaluate(
        r"""(ats) => {
            const fields = [];
            const seenEls = new Set();

            const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
            const isVisible = (el) => {
                if (!el) return false;
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') return false;
                return true;
            };
            const bestSel = (el) => {
                if (el.id) return '#' + CSS.escape(el.id);
                if (el.name) return `${el.tagName.toLowerCase()}[name="${el.name.replace(/"/g, '\\"')}"]`;
                let feid = el.getAttribute('data-fe-id');
                if (!feid) {
                    feid = 'fe_' + (fields.length + 1) + '_' + Math.random().toString(36).slice(2, 7);
                    el.setAttribute('data-fe-id', feid);
                }
                return `[data-fe-id="${feid}"]`;
            };

            // 1. Container-based discovery (Ashby entries/fieldsets, Lever .application-question/.application-field, Greenhouse .field)
            const containers = document.querySelectorAll(
                '.ashby-application-form-field-entry, fieldset, .application-question, .field, .application--field, [class*="consent" i]'
            );

            containers.forEach((cont, cIdx) => {
                // Skip outer wrapper if it contains inner field-entries
                if (cont.querySelector('.ashby-application-form-field-entry') && !cont.classList.contains('ashby-application-form-field-entry')) {
                    return;
                }
                const inputs = Array.from(cont.querySelectorAll('input, textarea, select')).filter(i => i.type !== 'hidden' && !seenEls.has(i));
                if (!inputs.length) return;

                const lblEl = cont.querySelector('legend, label.ashby-application-form-question-title, .ashby-application-form-question-title, .application-label, label');
                const labelText = norm(lblEl ? lblEl.innerText : '');
                const fullText = norm(cont.innerText || '').slice(0, 500);
                const lblReq = (lblEl && (/\*/.test(lblEl.innerText) || /required/i.test(lblEl.className || ''))) || /\*\s*$/.test(labelText);

                // A. File input
                const fileInp = inputs.find(i => i.type === 'file');
                if (fileInp) {
                    seenEls.add(fileInp);
                    fields.push({
                        field_id: fileInp.id || fileInp.name || `file_${cIdx}`,
                        selector: bestSel(fileInp) || `input[type="file"]`,
                        label: labelText || norm(fileInp.getAttribute('aria-label') || 'File Upload'),
                        context_text: fullText,
                        widget_type: 'file',
                        required: Boolean(fileInp.required || fileInp.getAttribute('aria-required') === 'true' || lblReq),
                        name: fileInp.name || '',
                        dom_id: fileInp.id || '',
                        options: [],
                        option_selectors: {},
                    });
                    return;
                }

                // B. Ashby Yes/No button toggle (hidden checkbox paired with Yes / No buttons)
                const btns = Array.from(cont.querySelectorAll('button')).map(b => norm(b.innerText)).filter(Boolean);
                const isYesNoToggle = btns.length === 2 &&
                    btns.some(b => /^yes$/i.test(b)) && btns.some(b => /^no$/i.test(b));
                if (isYesNoToggle) {
                    inputs.forEach(i => seenEls.add(i));
                    const cb = inputs[0];
                    fields.push({
                        field_id: cb.name || cb.id || `toggle_${cIdx}`,
                        selector: cb.name ? `input[name="${cb.name}"]` : `fieldset:nth-of-type(${cIdx + 1})`,
                        label: labelText || fullText.replace(/\b(yes|no)\b/gi, '').trim(),
                        context_text: fullText,
                        widget_type: 'yes_no_toggle',
                        required: Boolean(cb.required || cb.getAttribute('aria-required') === 'true' || lblReq),
                        name: cb.name || '',
                        dom_id: cb.id || '',
                        options: btns,
                        option_selectors: {},
                    });
                    return;
                }

                // C. Radio group
                const radios = inputs.filter(i => i.type === 'radio');
                if (radios.length > 0) {
                    radios.forEach(r => seenEls.add(r));
                    const opts = [];
                    const optSels = {};
                    radios.forEach(r => {
                        const oLbl = norm(
                            (r.id ? document.querySelector(`label[for="${CSS.escape(r.id)}"]`)?.innerText : '') ||
                            r.closest('label')?.innerText ||
                            r.parentElement?.innerText ||
                            r.value
                        );
                        if (oLbl) {
                            opts.push(oLbl);
                            optSels[oLbl] = bestSel(r);
                        }
                    });
                    const r0 = radios[0];
                    fields.push({
                        field_id: r0.name || r0.id || `radio_${cIdx}`,
                        selector: r0.name ? `input[type="radio"][name="${r0.name}"]` : bestSel(r0),
                        label: labelText || fullText.slice(0, 160),
                        context_text: fullText,
                        widget_type: 'radio_group',
                        required: Boolean(radios.some(r => r.required || r.getAttribute('aria-required') === 'true') || lblReq),
                        name: r0.name || '',
                        dom_id: r0.id || '',
                        options: opts,
                        option_selectors: optSels,
                    });
                    return;
                }

                // D. Checkboxes (single consent/ack vs multi checkbox group)
                const cbs = inputs.filter(i => i.type === 'checkbox');
                if (cbs.length > 0) {
                    cbs.forEach(c => seenEls.add(c));
                    const opts = [];
                    const optSels = {};
                    cbs.forEach(c => {
                        const oLbl = norm(
                            (c.id ? document.querySelector(`label[for="${CSS.escape(c.id)}"]`)?.innerText : '') ||
                            c.closest('label')?.innerText ||
                            c.parentElement?.innerText ||
                            c.name ||
                            c.value
                        );
                        if (oLbl) {
                            opts.push(oLbl);
                            optSels[oLbl] = bestSel(c);
                        }
                    });
                    const c0 = cbs[0];
                    const isSingle = cbs.length === 1;
                    // Consent checkboxes near submit often omit '*' even when required by Ashby/GDPR
                    const consentImplicitReq = isSingle && /i agree|i acknowledge|privacy|redact|work product/i.test(fullText);
                    fields.push({
                        field_id: c0.id || c0.name || `cb_${cIdx}`,
                        selector: bestSel(c0),
                        label: labelText || (opts[0] || fullText.slice(0, 140)),
                        context_text: fullText,
                        widget_type: isSingle ? 'checkbox_single' : 'checkbox_group',
                        required: Boolean(cbs.some(c => c.required || c.getAttribute('aria-required') === 'true') || lblReq || consentImplicitReq),
                        name: c0.name || '',
                        dom_id: c0.id || '',
                        options: opts,
                        option_selectors: optSels,
                    });
                    return;
                }

                // E. Native select
                const sel = inputs.find(i => i.tagName === 'SELECT');
                if (sel) {
                    seenEls.add(sel);
                    const opts = Array.from(sel.options).map(o => norm(o.textContent)).filter(t => t && !/^select\b/i.test(t));
                    fields.push({
                        field_id: sel.id || sel.name || `select_${cIdx}`,
                        selector: bestSel(sel),
                        label: labelText || norm(sel.getAttribute('aria-label') || sel.name),
                        context_text: fullText,
                        widget_type: 'native_select',
                        required: Boolean(sel.required || sel.getAttribute('aria-required') === 'true' || lblReq),
                        name: sel.name || '',
                        dom_id: sel.id || '',
                        options: opts,
                        option_selectors: {},
                    });
                    return;
                }

                // F. Text / Textarea / Number / Autocomplete / React-Select
                const inp = inputs[0];
                seenEls.add(inp);
                const cls = (inp.className || '').toString();
                const isReactSelect = Boolean(cont.querySelector('[class*="select__control"], [class*="select__input"]')) || inp.getAttribute('role') === 'combobox';
                const isAutocomplete = /autocomplete|location-input/i.test(cls) || inp.id === 'location-input' || inp.name === 'location' || /start typing/i.test(inp.placeholder || '');
                let wtype = 'text';
                if (inp.tagName === 'TEXTAREA') wtype = 'textarea';
                else if (inp.type === 'number') wtype = 'number';
                else if (isAutocomplete) wtype = 'autocomplete';
                else if (isReactSelect) wtype = 'react_select';

                fields.push({
                    field_id: inp.id || inp.name || `inp_${cIdx}`,
                    selector: bestSel(inp) || (isAutocomplete ? 'input.ashby-application-form-input-autocomplete, input#location-input' : ''),
                    label: labelText || norm(inp.getAttribute('aria-label') || inp.placeholder || inp.name),
                    context_text: fullText,
                    widget_type: wtype,
                    required: Boolean(inp.required || inp.getAttribute('aria-required') === 'true' || lblReq),
                    name: inp.name || '',
                    dom_id: inp.id || '',
                    options: [],
                    option_selectors: {},
                });
            });

            // 2. Catch ANY standalone checkboxes outside standard field containers (e.g. Wayve GDPR "I agree")
            document.querySelectorAll('form input[type="checkbox"], input[type="checkbox"]').forEach((cb, idx) => {
                if (seenEls.has(cb) || !isVisible(cb)) return;
                seenEls.add(cb);
                const wrap = cb.closest('label, div, section, p') || cb.parentElement;
                const oLbl = norm(
                    (cb.id ? document.querySelector(`label[for="${CSS.escape(cb.id)}"]`)?.innerText : '') ||
                    cb.closest('label')?.innerText ||
                    cb.parentElement?.innerText ||
                    cb.name
                );
                const ctx = norm((wrap?.parentElement?.innerText || wrap?.innerText || oLbl)).slice(0, 500);
                const implicitReq = /i agree|i acknowledge|privacy|consent|retain candidate/i.test(ctx);
                fields.push({
                    field_id: cb.id || cb.name || `standalone_cb_${idx}`,
                    selector: bestSel(cb) || `input[type="checkbox"]`,
                    label: oLbl || 'Consent Checkbox',
                    context_text: ctx,
                    widget_type: 'checkbox_single',
                    required: Boolean(cb.required || cb.getAttribute('aria-required') === 'true' || implicitReq),
                    name: cb.name || '',
                    dom_id: cb.id || '',
                    options: oLbl ? [oLbl] : [],
                    option_selectors: oLbl ? { [oLbl]: bestSel(cb) } : {},
                });
            });

            // 3. Catch standalone Lever/standard inputs (e.g. location-input, org) if not inside a matched container
            document.querySelectorAll('input[name="location"], input#location-input, input[name="org"], input[name="name"], input[name="email"], input[name="phone"]').forEach((inp, idx) => {
                if (seenEls.has(inp)) return;
                seenEls.add(inp);
                const row = inp.closest('.application-question, li, .field, div');
                const lbl = norm(row?.querySelector('.application-label, label')?.innerText || inp.name || inp.id);
                const wtype = (inp.id === 'location-input' || inp.name === 'location') ? 'autocomplete' : 'text';
                fields.push({
                    field_id: inp.id || inp.name || `lever_${idx}`,
                    selector: bestSel(inp),
                    label: lbl,
                    context_text: norm(row?.innerText || lbl).slice(0, 300),
                    widget_type: wtype,
                    required: Boolean(inp.required || inp.getAttribute('aria-required') === 'true' || /\*/.test(lbl)),
                    name: inp.name || '',
                    dom_id: inp.id || '',
                    options: [],
                    option_selectors: {},
                });
            });

            return fields;
        }""",
        ats,
    )

    specs: List[FieldSpec] = []
    source_field_id: Optional[str] = None
    reloc_field_id: Optional[str] = None
    for rf in raw_fields:
        sem = classify_field_semantics(
            rf["label"],
            rf["context_text"],
            rf["widget_type"],
            name=rf.get("name", ""),
            dom_id=rf.get("dom_id", ""),
            options=rf.get("options", []),
        )
        cond_parent = None
        if sem == "source_select":
            source_field_id = rf["field_id"]
        elif sem == "source_other_specify":
            cond_parent = source_field_id
        elif sem == "relocation_or_onsite":
            reloc_field_id = rf["field_id"]
        elif sem == "relocation_duration":
            cond_parent = reloc_field_id

        specs.append(
            FieldSpec(
                field_id=rf["field_id"],
                selector=rf["selector"],
                label=rf["label"],
                context_text=rf["context_text"],
                widget_type=rf["widget_type"],
                required=bool(rf["required"]),
                semantic_class=sem,
                name=rf.get("name", ""),
                dom_id=rf.get("dom_id", ""),
                options=list(rf.get("options") or []),
                option_selectors=dict(rf.get("option_selectors") or {}),
                conditional_parent=cond_parent,
                ats=ats,
            )
        )

    return FormModel(ats=ats, url=url, fields=specs)


# ============================================================================
# 4. Pre-Fill Planner: Unified Semantic QA Layer (PLAN BEFORE FILLING)
# ============================================================================

def _pick_opt(candidates: List[str], options: List[str]) -> Optional[str]:
    if not options:
        return None
    opts_low = [(o, o.lower().strip()) for o in options]
    for kw in candidates:
        k = kw.lower().strip()
        for orig, low in opts_low:
            if low == k:
                return orig
    for kw in candidates:
        k = kw.lower().strip()
        for orig, low in opts_low:
            if k in low:
                return orig
    return None


def plan_form_answers(
    form_model: FormModel,
    profile: Optional[Dict[str, Any]] = None,
    jd_context: Optional[Dict[str, Any]] = None,
) -> AnswerPlan:
    """
    Plan every field's intended value and rule BEFORE touching the form.
    Any required field that cannot be grounded in the candidate's record is placed
    in `blocking_unknowns` so the caller halts BEFORE filling anything.
    """
    import config
    from app.services.candidate_truth import load_canonical_profile, derive_candidate_constants
    from app.services.form_guards import (
        solve_how_did_you_hear,
        solve_office_preference_question,
        solve_office_preference_multi,
        FormHaltException,
    )
    from form_filler import DeterministicEngine

    prof = profile if isinstance(profile, dict) else load_canonical_profile()
    truth = derive_candidate_constants(prof)
    sc = prof.get("screening_canonical") or {}
    plan = AnswerPlan(ats=form_model.ats, url=form_model.url)

    # Track parent selections during planning (e.g. Source=Other -> fill "If other, please specify")
    planned_by_id: Dict[str, PlannedAnswer] = {}

    for f in form_model.fields:
        sem = f.semantic_class
        pa: Optional[PlannedAnswer] = None

        if sem == "resume_upload":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "upload", config.resolve_resume_path(), "truth:resume_path")
        elif sem == "cover_letter_upload":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "upload", config.resolve_cover_letter_path(), "truth:cover_letter_path")
        elif sem == "cover_letter_text":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", config.get_cover_letter_text(), "truth:cover_letter_text")
        elif sem == "transcript_upload" or sem == "other_file_upload":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "skip", None, "optional_file_skip")
        elif sem == "full_name":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["FULL_NAME"], "profile:personal_info.full_name")
        elif sem == "first_name":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["FIRST_NAME"], "profile:personal_info.first_name")
        elif sem == "last_name":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["LAST_NAME"], "profile:personal_info.last_name")
        elif sem == "preferred_name":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["PREFERRED_NAME"], "profile:personal_info.preferred_name")
        elif sem == "email":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["EMAIL"], "profile:personal_info.email")
        elif sem == "phone":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["PHONE"], "profile:personal_info.phone")
        elif sem == "pronouns":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", "He/Him", "profile:pronouns")
        elif sem == "linkedin_url":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["LINKEDIN_URL"], "profile:personal_info.linkedin_url")
        elif sem == "github_url":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["GITHUB_URL"], "profile:personal_info.github_url")
        elif sem == "portfolio_url":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["PORTFOLIO_URL"], "profile:personal_info.portfolio_url")
        elif sem == "current_company":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["CURRENT_COMPANY"], "profile:current_company")
        elif sem == "current_title":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["CURRENT_TITLE"], "profile:current_title")
        elif sem in ("location_autocomplete", "location_text"):
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", truth["LOCATION"], "profile:personal_info.location")
        elif sem == "consent_acknowledgment":
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "check", True, "rule:standard_consent_ack", f.options)
        elif sem == "non_standard_waiver":
            if f.required:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "halt_unknown", None, "hard_limit:non_standard_waiver", f.options)
            else:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "skip", None, "rule:skip_optional_waiver", f.options)
        elif sem == "gender_same_as_birth":
            is_cis = str(sc.get("cisgender", "")).strip().lower() == "yes" or "cisgender" in str(sc.get("gender_identity", "")).strip().lower()
            target = "Yes" if is_cis else "Prefer not to say"
            chosen = _pick_opt([target, "yes", "prefer not to say"], f.options) if f.options else target
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "select", chosen, "profile:screening_canonical.cisgender", f.options)
        elif sem == "disability_eeo":
            d_pref = str(truth.get("DISABILITY_STATUS") or "No, I do not have a disability").strip()
            if any(k in d_pref.lower() for k in ("prefer not", "decline", "do not wish", "don't wish")):
                chosen = _pick_opt(
                    ["prefer not to say", "i do not wish to answer", "i don't wish to answer", "decline to self-identify", "decline"],
                    f.options,
                ) if f.options else d_pref
            else:
                chosen = _pick_opt(
                    ["no, i do not have a disability", "no, i don't have a disability", "do not have a disability", "no"],
                    f.options,
                ) if f.options else d_pref
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "select", chosen or d_pref, "profile:compliance_and_eeo.disability_status", f.options)
        elif sem == "source_select":
            chosen = solve_how_did_you_hear(f.label, f.options or None, is_required=f.required)
            pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "select", chosen, "rule:source_how_did_you_hear", f.options)
        elif sem == "source_other_specify":
            parent_pa = planned_by_id.get(f.conditional_parent) if f.conditional_parent else None
            parent_val = str(parent_pa.value or "").strip().lower() if parent_pa else ""
            if parent_val == "other" or (not parent_pa and f.required):
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", "Company Website", "rule:source_other_paired_specify")
            else:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "skip", None, "rule:source_other_not_selected")
        elif sem == "relocation_duration":
            # NEVER type "Yes" into a relocation duration/timeline field!
            reloc_time = (prof.get("preferences") or {}).get("relocation_timeline")
            if reloc_time:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", str(reloc_time), "profile:preferences.relocation_timeline")
            elif f.required:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "halt_unknown", None, "hard_limit:relocation_duration_unspecified")
            else:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "skip", None, "rule:relocation_duration_optional_skip")
        elif sem == "relocation_or_onsite":
            # Candidate lives in Washington, DC and is willing to relocate anywhere in the US
            q_low = (f.label + " " + f.context_text).lower()
            is_dc = bool(re.search(r"\b(?:washington|d\.?c\.?|district\s+of\s+columbia|arlington|virginia|maryland)\b", q_low))
            if f.options:
                if not is_dc:
                    reloc_opt = _pick_opt(["intend to relocate", "willing to relocate", "open to relocating", "no, but i intend to relocate"], f.options)
                    chosen = reloc_opt or _pick_opt(["yes"], f.options)
                else:
                    chosen = _pick_opt(["yes", "already reside"], f.options)
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "select", chosen, "rule:relocation_willing_us_anywhere", f.options)
            else:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "fill", "Yes", "rule:relocation_willing_us_anywhere")
        elif sem == "zero_experience_domain":
            # Domain experience absent from record (e.g. flight hours) -> select 0 / None option
            zero_opt = _pick_opt(["0 hours", "0", "none", "none of the above", "no experience"], f.options) if f.options else "0"
            if zero_opt is not None:
                act = "select" if f.options else "fill"
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, act, zero_opt, "rule:zero_experience_absent_domain", f.options)
            elif f.required:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "halt_unknown", None, "hard_limit:no_zero_option", f.options)
            else:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "skip", None, "optional_skip", f.options)
        elif sem == "credential_checkbox_group":
            none_opt = _pick_opt(["none of the above", "none", "not applicable", "n/a"], f.options)
            if none_opt:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "multi_check", [none_opt], "rule:credential_group_none_held", f.options)
            elif f.required:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "halt_unknown", None, "hard_limit:credential_group_no_none_option", f.options)
            else:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "skip", None, "optional_credential_skip", f.options)
        elif sem == "office_location":
            if f.widget_type == "checkbox_group" and f.options:
                if "closest to you" in f.label.lower():
                    # Closest US office to Washington, DC -> New York / East Coast preferred
                    chosen = _pick_opt(["washington", "new york", "boston", "arlington", "san francisco"], f.options)
                    if chosen:
                        pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "multi_check", [chosen], "rule:office_location_closest_us_to_dc", f.options)
                if pa is None:
                    picks = solve_office_preference_multi(f.label, f.options)
                    if picks:
                        pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "multi_check", picks, "rule:office_location_us_multi_select", f.options)
            elif f.options:
                chosen = solve_office_preference_question(f.label, f.options)
                if chosen:
                    pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "select", chosen, "rule:office_location_us_single", f.options)
            if pa is None:
                pa = PlannedAnswer(
                    f.field_id, f.label, sem, f.widget_type, f.required,
                    "halt_unknown" if f.required else "skip",
                    None, "rule:office_location_no_us_option", f.options,
                )
        elif sem == "optional_demographic":
            if f.required:
                chosen = _pick_opt(["prefer not to say", "decline", "i don't wish to answer"], f.options) if f.options else None
                if chosen:
                    pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "select", chosen, "rule:required_demographic_decline", f.options)
                else:
                    pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "halt_unknown", None, "hard_limit:required_demographic_unanswered", f.options)
            else:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "skip", None, "rule:skip_optional_demographic", f.options)
        elif sem == "hard_limit_unknown":
            if f.required:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "halt_unknown", None, "hard_limit:candidate_decision_required", f.options)
            else:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "skip", None, "hard_limit:optional_skip", f.options)
        else:
            # Unified QA fallback via DeterministicEngine + closed_world_qa + grounded_essay
            try:
                ans = DeterministicEngine.solve(f.label, f.options or None, is_required=f.required)
            except FormHaltException:
                ans = None
            except Exception as e:
                logger.debug(f"Planner QA exception on '{f.label}': {e}")
                ans = None

            if ans is not None and str(ans).strip() != "":
                act = "select" if f.widget_type in ("radio_group", "native_select", "react_select", "yes_no_toggle") else (
                    "check" if f.widget_type == "checkbox_single" else "fill"
                )
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, act, ans, "unified_qa", f.options)
            elif f.required:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "halt_unknown", None, "unified_qa:unmapped_required", f.options)
            else:
                pa = PlannedAnswer(f.field_id, f.label, sem, f.widget_type, f.required, "skip", None, "unified_qa:optional_skip", f.options)

        plan.planned.append(pa)
        planned_by_id[f.field_id] = pa
        if pa.action == "halt_unknown":
            plan.blocking_unknowns.append(pa)

    return plan


# ============================================================================
# 5. ATS Widget Fill-and-Commit Protocols
# ============================================================================

async def commit_lever_location_autocomplete(target, value: str = "Washington, DC") -> Tuple[bool, str]:
    """
    Lever Location Autocomplete protocol:
    1. Clear & type query into `#location-input` / `input[name="location"]`
    2. Wait for Lever suggestion dropdown (`.dropdown-results div`, `.location-dropdown div`)
    3. Click matching DC / US suggestion
    4. Verify hidden `input#selected-location` (`name="selectedLocation"`) is committed
       and the dropdown is closed so it cannot obscure `input[name="org"]`.
    """
    loc_inp = target.locator('#location-input, input[name="location"]').first
    if await loc_inp.count() == 0:
        return False, "no_location_input"

    query = "Washington, DC" if "washington" in value.lower() else value
    await loc_inp.click(timeout=3000)
    await loc_inp.fill("")
    await loc_inp.type(query, delay=35)
    await asyncio.sleep(1.0)

    suggestion_selectors = [
        ".dropdown-results div",
        ".dropdown-results li",
        ".location-dropdown div",
        ".location-dropdown li",
        "[class*='location' i] [role='option']",
        ".pac-item",
    ]
    clicked = False
    for sel in suggestion_selectors:
        opts = target.locator(sel)
        cnt = await opts.count()
        if cnt > 0:
            # Prefer exact DC, USA option
            best_idx = 0
            for idx in range(min(cnt, 8)):
                txt = (await opts.nth(idx).inner_text() or "").strip().lower()
                if "washington" in txt and ("dc" in txt or "d.c." in txt) and ("usa" in txt or "united states" in txt):
                    best_idx = idx
                    break
            try:
                await opts.nth(best_idx).click(timeout=3000)
                clicked = True
                break
            except Exception:
                continue

    await asyncio.sleep(0.5)
    # Close any lingering dropdown with Escape/blur so it never covers input[name="org"]
    if not clicked:
        try:
            await loc_inp.press("ArrowDown")
            await asyncio.sleep(0.2)
            await loc_inp.press("Enter")
        except Exception:
            pass
    try:
        await loc_inp.press("Escape")
    except Exception:
        pass

    val_read = (await loc_inp.input_value() or "").strip()
    hidden_loc = target.locator('#selected-location, input[name="selectedLocation"]').first
    hidden_val = ""
    if await hidden_loc.count() > 0:
        hidden_val = (await hidden_loc.input_value() or "").strip()

    committed = bool(hidden_val) or (clicked and bool(val_read))
    return committed, hidden_val or val_read


async def fill_field_with_protocol(target, spec: FieldSpec, pa: PlannedAnswer) -> bool:
    """Execute the appropriate ATS widget commit protocol for one planned field."""
    if pa.action in ("skip", "halt_unknown"):
        return True

    if pa.action == "upload":
        if not pa.value or not os.path.isfile(str(pa.value)):
            raise FileNotFoundError(f"Upload file missing: {pa.value}")
        inp = target.locator(spec.selector).first
        if await inp.count() == 0:
            return False
        await inp.set_input_files(str(pa.value), timeout=5000)
        await asyncio.sleep(0.4)
        return True

    if spec.widget_type == "autocomplete" and spec.ats == "lever" and spec.semantic_class == "location_autocomplete":
        ok, _ = await commit_lever_location_autocomplete(target, str(pa.value or "Washington, DC"))
        return ok

    if spec.widget_type == "autocomplete":
        inp = target.locator(spec.selector).first
        if await inp.count() == 0:
            return False
        await inp.click(timeout=3000)
        await inp.fill("")
        query = "Washington, DC" if spec.semantic_class == "location_autocomplete" and "washington" in str(pa.value).lower() else str(pa.value)
        await inp.type(query, delay=30)
        await asyncio.sleep(1.0)
        for menu_sel in (
            ".ashby-application-form-input-autocomplete-popup [role='option']",
            "[role='listbox'] [role='option']",
            ".select__menu .select__option",
            "[class*='autocomplete' i] [role='option']",
            "ul[role='listbox'] li",
        ):
            opt = target.locator(menu_sel).first
            if await opt.count() > 0:
                try:
                    await opt.click(timeout=3000)
                    await asyncio.sleep(0.3)
                    return True
                except Exception:
                    pass
        return True

    if spec.widget_type == "checkbox_single" and pa.action == "check":
        cb = target.locator(spec.selector).first
        if await cb.count() == 0:
            return False
        if not await cb.is_checked():
            try:
                await cb.check(force=True, timeout=3000)
            except Exception:
                lbl = target.locator(f'label[for="{spec.dom_id}"]').first if spec.dom_id else cb.locator("..")
                await lbl.click(force=True, timeout=3000)
        return await cb.is_checked()

    if spec.widget_type == "checkbox_group" and pa.action == "multi_check":
        targets = pa.value if isinstance(pa.value, list) else [pa.value]
        ok_all = True
        for opt_label in targets:
            sel = spec.option_selectors.get(opt_label)
            if not sel:
                ok_all = False
                continue
            cb = target.locator(sel).first
            if await cb.count() == 0:
                ok_all = False
                continue
            if not await cb.is_checked():
                try:
                    await cb.check(force=True, timeout=3000)
                except Exception:
                    await cb.click(force=True, timeout=3000)
            if not await cb.is_checked():
                ok_all = False
        return ok_all

    if spec.widget_type == "radio_group" and pa.action == "select":
        sel = spec.option_selectors.get(str(pa.value))
        if not sel:
            # Fuzzy lookup in option_selectors
            v_low = str(pa.value).lower().strip()
            for k, s in spec.option_selectors.items():
                if k.lower().strip() == v_low or v_low in k.lower().strip():
                    sel = s
                    break
        if not sel:
            return False
        rad = target.locator(sel).first
        if await rad.count() == 0:
            return False
        if not await rad.is_checked():
            try:
                await rad.check(force=True, timeout=3000)
            except Exception:
                await rad.click(force=True, timeout=3000)
        return await rad.is_checked()

    if spec.widget_type == "yes_no_toggle" and pa.action == "select":
        # Ashby Yes/No toggle buttons sit beside the named checkbox inside the field entry
        container = target.locator(spec.selector).first.locator("xpath=ancestor::div[contains(@class,'field-entry') or contains(@class,'_fieldEntry')][1]")
        if await container.count() == 0:
            container = target.locator(spec.selector).first.locator("..")
        btn = container.locator("button").filter(has_text=re.compile(rf"^\s*{re.escape(str(pa.value))}\s*$", re.IGNORECASE)).first
        if await btn.count() > 0:
            await btn.click(timeout=3000)
            await asyncio.sleep(0.2)
            return True
        return False

    if spec.widget_type == "native_select" and pa.action == "select":
        sel_el = target.locator(spec.selector).first
        if await sel_el.count() == 0:
            return False
        await sel_el.select_option(label=str(pa.value), timeout=3000)
        return True

    if spec.widget_type in ("text", "textarea", "number") and pa.action == "fill":
        inp = target.locator(spec.selector).first
        if await inp.count() == 0:
            return False
        await inp.click(timeout=3000)
        await inp.fill("")
        await inp.fill(str(pa.value))
        return True

    return False


# ============================================================================
# 6. Read Back Everything + Semantic Mismatch Diagnosis + Bounded Repair
# ============================================================================

async def readback_field_value(target, spec: FieldSpec) -> Any:
    """Read back the actual committed DOM value for a FieldSpec."""
    if spec.widget_type == "file":
        inp = target.locator(spec.selector).first
        if await inp.count() == 0:
            return None
        return await inp.evaluate("el => el.files && el.files[0] ? {name: el.files[0].name, size: el.files[0].size} : null")

    if spec.widget_type == "autocomplete" and spec.ats == "lever" and spec.semantic_class == "location_autocomplete":
        inp = target.locator('#location-input, input[name="location"]').first
        hid = target.locator('#selected-location, input[name="selectedLocation"]').first
        vis_val = (await inp.input_value() or "").strip() if await inp.count() > 0 else ""
        hid_val = (await hid.input_value() or "").strip() if await hid.count() > 0 else ""
        dd_open = await target.locator(".dropdown-results:visible, .location-dropdown:visible").count() > 0
        return {"visible": vis_val, "selectedLocation": hid_val, "dropdown_open": dd_open}

    if spec.widget_type == "checkbox_single":
        cb = target.locator(spec.selector).first
        return await cb.is_checked() if await cb.count() > 0 else False

    if spec.widget_type == "checkbox_group":
        checked = []
        for lbl, sel in spec.option_selectors.items():
            el = target.locator(sel).first
            if await el.count() > 0 and await el.is_checked():
                checked.append(lbl)
        return checked

    if spec.widget_type == "radio_group":
        for lbl, sel in spec.option_selectors.items():
            el = target.locator(sel).first
            if await el.count() > 0 and await el.is_checked():
                return lbl
        return None

    if spec.widget_type == "yes_no_toggle":
        cb = target.locator(spec.selector).first
        if await cb.count() == 0:
            return None
        container = cb.locator("xpath=ancestor::div[contains(@class,'field-entry') or contains(@class,'_fieldEntry')][1]")
        if await container.count() == 0:
            container = cb.locator("..")
        active_txt = await container.evaluate(
            """el => {
                const btns = Array.from(el.querySelectorAll('button'));
                for (const b of btns) {
                    const cls = (b.className || '').toLowerCase();
                    if (b.getAttribute('aria-pressed') === 'true' || cls.includes('active') || cls.includes('selected')) {
                        return (b.innerText || '').trim();
                    }
                }
                return '';
            }"""
        )
        if active_txt:
            return active_txt
        return "Yes" if await cb.is_checked() else None

    if spec.widget_type == "native_select":
        el = target.locator(spec.selector).first
        if await el.count() == 0:
            return None
        return await el.evaluate("el => el.options[el.selectedIndex]?.textContent?.trim() || ''")

    if spec.widget_type in ("text", "textarea", "number", "autocomplete"):
        el = target.locator(spec.selector).first
        return (await el.input_value() or "").strip() if await el.count() > 0 else ""

    return None


def diagnose_semantic_mismatch(spec: FieldSpec, pa: PlannedAnswer, readback: Any) -> Optional[str]:
    """Compare readback semantically against the planned answer and hard invariants."""
    if pa.action in ("skip", "halt_unknown"):
        # Even for skipped fields, enforce safety invariants (e.g. never "Yes" in duration, never location in company)
        if spec.semantic_class == "relocation_duration" and isinstance(readback, str) and readback.strip().lower() in ("yes", "no"):
            return f"Relocation duration field holds boolean '{readback}' instead of empty/duration"
        return None

    if pa.action == "upload":
        expected_name = os.path.basename(str(pa.value))
        if not isinstance(readback, dict) or readback.get("name") != expected_name or not (readback.get("size", 0) > 0):
            return f"Upload mismatch: expected {expected_name} (size>0), got {readback}"
        return None

    if spec.semantic_class == "location_autocomplete" and spec.ats == "lever" and isinstance(readback, dict):
        if not readback.get("selectedLocation") and not readback.get("visible"):
            return "Lever location autocomplete uncommitted (selectedLocation empty)"
        if readback.get("dropdown_open"):
            return "Lever location dropdown still open (obscures Current company)"
        return None

    if spec.semantic_class == "current_company":
        rb_str = str(readback or "").strip()
        if not rb_str:
            return "Current company is empty"
        if _LOCATION_STR_RE.search(rb_str):
            return f"Location string '{rb_str}' typed into Current company field!"
        if rb_str.lower() != str(pa.value).strip().lower():
            return f"Current company mismatch: intended='{pa.value}', got='{rb_str}'"
        return None

    if spec.semantic_class == "relocation_duration":
        rb_str = str(readback or "").strip()
        if rb_str.lower() in ("yes", "no"):
            return f"Duration field holds invalid boolean '{rb_str}'"
        return None

    if pa.action == "check":
        if readback is not True:
            return f"Required checkbox '{spec.label}' is unchecked"
        return None

    if pa.action == "multi_check":
        expected_set = {str(x).strip().lower() for x in (pa.value or [])}
        actual_set = {str(x).strip().lower() for x in (readback or [])}
        if not expected_set.issubset(actual_set):
            return f"Checkbox group mismatch: expected={sorted(expected_set)}, got={sorted(actual_set)}"
        return None

    if pa.action == "select":
        if not readback:
            return f"Selection '{spec.label}' is empty (expected '{pa.value}')"
        if str(readback).strip().lower() != str(pa.value).strip().lower() and str(pa.value).strip().lower() not in str(readback).strip().lower():
            return f"Selection mismatch: intended='{pa.value}', got='{readback}'"
        return None

    if pa.action == "fill":
        rb_str = str(readback or "").strip()
        exp_str = str(pa.value or "").strip()
        if not rb_str:
            return f"Text field '{spec.label}' is empty (expected '{exp_str[:40]}')"
        if spec.semantic_class == "location_autocomplete":
            if "washington" in exp_str.lower() and ("washington" in rb_str.lower() and ("dc" in rb_str.lower() or "d.c." in rb_str.lower() or "district of columbia" in rb_str.lower())):
                return None
        if exp_str.lower() not in rb_str.lower() and rb_str.lower() not in exp_str.lower():
            return f"Text mismatch: intended='{exp_str[:40]}', got='{rb_str[:40]}'"
        return None

    return None


async def readback_and_repair(
    target,
    form_model: FormModel,
    plan: AnswerPlan,
    max_repairs: int = 2,
) -> Tuple[Dict[str, Any], List[ReadbackMismatch]]:
    """
    Read back every field from DOM, check semantic invariants, and repair mismatches
    up to `max_repairs` times per field before reporting remaining failures.
    """
    readbacks: Dict[str, Any] = {}
    unresolved: List[ReadbackMismatch] = []

    for pa in plan.planned:
        spec = form_model.by_id(pa.field_id)
        if not spec:
            continue
        rb = await readback_field_value(target, spec)
        readbacks[spec.field_id] = rb
        err = diagnose_semantic_mismatch(spec, pa, rb)
        repairs_tried: List[str] = []

        attempt = 0
        while err and attempt < max_repairs:
            attempt += 1
            repairs_tried.append(f"attempt_{attempt}: {err}")
            logger.info(f"[FORM_ENGINE REPAIR {attempt}/{max_repairs}] {spec.label}: {err}")
            try:
                if pa.action == "skip" and spec.semantic_class == "relocation_duration":
                    # Clear bad boolean value from skipped duration field
                    el = target.locator(spec.selector).first
                    if await el.count() > 0:
                        await el.fill("")
                else:
                    await fill_field_with_protocol(target, spec, pa)
                await asyncio.sleep(0.3)
            except Exception as rep_e:
                repairs_tried.append(f"attempt_{attempt}_error: {rep_e}")
            rb = await readback_field_value(target, spec)
            readbacks[spec.field_id] = rb
            err = diagnose_semantic_mismatch(spec, pa, rb)

        if err:
            unresolved.append(
                ReadbackMismatch(
                    field_id=spec.field_id,
                    label=spec.label,
                    semantic_class=spec.semantic_class,
                    planned_value=pa.value,
                    readback_value=rb,
                    reason=err,
                    repairs_tried=repairs_tried,
                )
            )

    return readbacks, unresolved


# ============================================================================
# 7. Structured Halt Record Writer (Learn From Every Halt)
# ============================================================================

def record_structured_halt(
    company: str,
    title: str,
    url: str,
    ats: str,
    halt_code: str,
    form_model: Optional[FormModel],
    plan: Optional[AnswerPlan],
    readbacks: Optional[Dict[str, Any]] = None,
    mismatches: Optional[List[ReadbackMismatch]] = None,
    screenshot_path: Optional[str] = None,
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Write a complete structured failure record to `data/halt_records.jsonl`."""
    rec = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "company": company,
        "title": title,
        "url": url,
        "ats": ats,
        "halt_code": halt_code,
        "screenshot_path": screenshot_path,
        "form_model": [asdict(f) for f in form_model.fields] if form_model else [],
        "plan": [asdict(p) for p in plan.planned] if plan else [],
        "blocking_unknowns": [asdict(b) for b in plan.blocking_unknowns] if plan else [],
        "readbacks": readbacks or {},
        "mismatches": [asdict(m) for m in (mismatches or [])],
    }
    path = output_path or HALT_RECORDS_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


async def run_plan_fill_readback_repair(
    target,
    company: str = "",
    title: str = "",
    profile: Optional[Dict[str, Any]] = None,
    ats: str = "auto",
    max_repairs: int = 2,
    halt_on_blocking_unknowns: bool = True,
) -> Dict[str, Any]:
    """
    Full FormEngine pipeline (stops BEFORE submit click):
    1. Extract FormModel
    2. Plan every answer (if required unknowns exist and halt_on_blocking_unknowns=True,
       emit structured halt record BEFORE touching the form and raise FormHaltException)
    3. Fill every planned field with ATS widget protocols + re-plan newly revealed conditionals
    4. Read back every field & run bounded repair loop
    5. Return full verification summary (model, plan, readbacks, unresolved mismatches)
    """
    from app.services.form_guards import FormHaltException

    model = await extract_form_model(target, ats=ats)
    plan = plan_form_answers(model, profile=profile)

    if not plan.is_ready and halt_on_blocking_unknowns:
        record_structured_halt(
            company=company,
            title=title,
            url=model.url,
            ats=model.ats,
            halt_code="PLAN_BLOCKED_REQUIRED_UNKNOWN",
            form_model=model,
            plan=plan,
        )
        details = "; ".join(
            f"{b.label} (options={b.options})" if b.options else b.label
            for b in plan.blocking_unknowns
        )
        raise FormHaltException(
            "UNMAPPED_SCREENING_QUESTION",
            f"Halted BEFORE filling — required field(s) cannot be answered from candidate record: {details}",
            question=plan.blocking_unknowns[0].label,
            choices=plan.blocking_unknowns[0].options or None,
        )

    # Execute fill protocols (file uploads + parents first, then remaining fields)
    for pa in plan.planned:
        spec = model.by_id(pa.field_id)
        if spec:
            await fill_field_with_protocol(target, spec, pa)

    # Re-scan once for any newly revealed conditional fields (e.g. Source=Other -> Specify)
    model_after = await extract_form_model(target, ats=model.ats)
    existing_ids = {f.field_id for f in model.fields}
    newly_revealed = [f for f in model_after.fields if f.field_id not in existing_ids]
    if newly_revealed:
        sub_model = FormModel(ats=model.ats, url=model.url, fields=newly_revealed)
        sub_plan = plan_form_answers(sub_model, profile=profile)
        for f in newly_revealed:
            model.fields.append(f)
        for pa in sub_plan.planned:
            plan.planned.append(pa)
            spec = model.by_id(pa.field_id)
            if spec:
                await fill_field_with_protocol(target, spec, pa)

    # Read back everything & bounded repair
    readbacks, unresolved = await readback_and_repair(target, model, plan, max_repairs=max_repairs)

    if unresolved:
        record_structured_halt(
            company=company,
            title=title,
            url=model.url,
            ats=model.ats,
            halt_code="READBACK_REPAIR_EXHAUSTED",
            form_model=model,
            plan=plan,
            readbacks=readbacks,
            mismatches=unresolved,
        )

    return {
        "ats": model.ats,
        "url": model.url,
        "model": model,
        "plan": plan,
        "readbacks": readbacks,
        "unresolved": unresolved,
        "ready_for_submit": len(unresolved) == 0 and plan.is_ready,
    }
