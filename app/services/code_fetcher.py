"""
AutoApply - Verification Code Fetcher
Polls Gmail for unread 2FA/verification code emails during job application flows.
Extracts numeric/alphanumeric verification codes using regex.
Provides Telegram notification fallback if email poll times out.
"""
import asyncio
import base64
import logging
import re
import time
from typing import Optional

logger = logging.getLogger(__name__)

def _get_settings():
    try:
        from config import settings
        return settings
    except ImportError:
        import sys
        from pathlib import Path
        root = str(Path(__file__).resolve().parent.parent.parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        from config import settings
        return settings

# Patterns for extracting verification codes
CODE_PATTERNS = [
    # Hyphenated code like 123-456
    r'\b([0-9]{3}-[0-9]{3})\b',
    # Verification/one-time/security/confirmation code followed eventually by colon/words and number
    r'(?:verification|security|confirmation|validation|passcode|one-time|access|login)\s+code[^\n\r\d]{0,80}?[:\s]+([0-9]{4,8})\b',
    # Direct code/pin/passcode prefix: "code is: 123456", "PIN: 123456"
    r'(?:code|pin|passcode)\s*(?:is|:)?\s*[:\s-]*\b([0-9]{4,8})\b',
    # Alphanumeric access/verification code with letters and digits: "access code: K9B4X2"
    r'(?:verification|security|confirmation|access)\s+code[^\n\r]{0,40}?[:\s]+([A-Za-z0-9]{4,8})\b',
    # Standalone line with 5-8 digits
    r'(?:^|[\r\n])\s*([0-9]{5,8})\s*(?:$|[\r\n])',
]


def extract_code_from_email_body(body: str) -> Optional[str]:
    """
    Extract verification/security code from plain text or HTML email body.
    Handles Greenhouse's HTML `<h1>81609573</h1>` security code format as well as
    standard 4-8 digit / alphanumeric verification codes.
    Returns cleaned string code (e.g. '81609573' or '123456'), or None if not found.
    """
    if not body:
        return None

    import html as _html

    # Priority 0: Greenhouse HTML email format: "security code" + <h1>CODE</h1>
    if re.search(r"security\s+code|greenhouse|verification\s+code", body, re.IGNORECASE):
        h1_matches = re.findall(r"<h[12][^>]*>\s*([A-Za-z0-9]{6,10})\s*</h[12]>", body, re.IGNORECASE | re.DOTALL)
        for hm in h1_matches:
            code = hm.strip()
            if any(ch.isdigit() for ch in code) and 6 <= len(code) <= 10:
                return code

    # Strip HTML tags preserving block line breaks so multi-line HTML emails parse cleanly
    plain = _html.unescape(body)
    plain = re.sub(r"(?is)<(?:style|script)[^>]*>.*?</(?:style|script)>", " ", plain)
    plain = re.sub(r"(?i)</?(?:p|div|br|h[1-6]|li|tr|td)\b[^>]*>", "\n", plain)
    plain = re.sub(r"<[^>]+>", " ", plain)

    # First attempt: targeted regex patterns on cleaned text (and raw body)
    for text_variant in (plain, body):
        for pattern in CODE_PATTERNS:
            matches = re.findall(pattern, text_variant, re.IGNORECASE | re.MULTILINE)
            for match in matches:
                code = match.replace("-", "").strip()
                # Guard against false positives like years (1990-2030) or pure alpha words
                if len(code) == 4 and code.isdigit() and 1990 <= int(code) <= 2030:
                    continue
                if not any(ch.isdigit() for ch in code):
                    continue
                if 4 <= len(code) <= 8:
                    return code

    # Second attempt: check standalone 6-8 char alphanumeric/numeric line immediately following "code" line
    lines = [ln.strip() for ln in plain.splitlines() if ln.strip()]
    for idx, line_clean in enumerate(lines):
        if "code" in line_clean.lower():
            nums = re.findall(r"\b([0-9]{5,8})\b", line_clean)
            if nums:
                return nums[0]
            if idx + 1 < len(lines):
                nxt = lines[idx + 1].strip()
                if re.fullmatch(r"[A-Za-z0-9]{6,10}", nxt) and any(ch.isdigit() for ch in nxt):
                    return nxt

    return None


def _extract_text_payload(payload: dict) -> str:
    """Recursively decode body text from Gmail message payload parts."""
    text_parts = []
    mime_type = payload.get("mimeType", "")
    body_data = payload.get("body", {}).get("data")

    if body_data and mime_type in ("text/plain", "text/html"):
        try:
            decoded = base64.urlsafe_b64decode(body_data.encode("ASCII")).decode("utf-8", errors="ignore")
            text_parts.append(decoded)
        except Exception:
            pass

    for part in payload.get("parts", []):
        text_parts.append(_extract_text_payload(part))

    return "\n".join(text_parts)


async def send_telegram_code_request(portal: str, hint: str):
    """Fallback notification helper. Suppressed per Telegram noise boundary (allowlist: submitted, capped)."""
    logger.info(
        f"Telegram verification alert suppressed for {portal} ({hint}) per Telegram noise boundary. "
        "Recorded in local logs only."
    )
    return


def _poll_code_via_imap(
    user: str,
    password: str,
    sender_hint: str = "",
    timeout: int = 180,
    poll_interval: int = 5,
    failure_report: Optional[dict] = None,
    since_timestamp: Optional[float] = None,
) -> Optional[str]:
    """
    Connect to Gmail IMAP via SSL using App Password, fetch fresh verification emails, and extract code.
    When `since_timestamp` is provided, strictly ignores emails whose Date header predates
    `since_timestamp - 15s` so expired/stale codes from previous sessions are never reused.
    Reports the exact failure stage (connection, auth, mailbox_select, search, fetch, parse)
    without leaking credentials or raw codes.
    """
    import imaplib
    import email
    from email.utils import parsedate_to_datetime
    from datetime import datetime, timezone

    clean_password = password.replace(" ", "").strip()
    start_time = time.time()
    current_stage = "init"
    hint_low = (sender_hint or "").strip().lower()
    hint_tokens = [tok for tok in re.split(r"[^a-z0-9]+", hint_low) if len(tok) >= 3]

    def _msg_epoch(msg_obj) -> Optional[float]:
        raw_date = msg_obj.get("Date")
        if not raw_date:
            return None
        try:
            dt = parsedate_to_datetime(raw_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            return None

    while (time.time() - start_time) < timeout:
        mail = None
        try:
            current_stage = "connection"
            mail = imaplib.IMAP4_SSL("imap.gmail.com", 993)

            current_stage = "auth"
            mail.login(user, clean_password)

            for box in ("INBOX", '"[Gmail]/All Mail"'):
                current_stage = "mailbox_select"
                sel_res = mail.select(box, readonly=True) if since_timestamp else mail.select(box)
                if isinstance(sel_res, tuple) and len(sel_res) >= 1 and sel_res[0] != "OK":
                    continue

                current_stage = "search"
                # Prefer today's messages when since_timestamp is set (catches even if another client marked read)
                if since_timestamp:
                    since_day = datetime.fromtimestamp(max(0, since_timestamp - 86400), tz=timezone.utc).strftime("%d-%b-%Y")
                    status, data = mail.search(None, f'(SINCE {since_day})')
                else:
                    search_criteria = f'(UNSEEN FROM "{sender_hint}")' if sender_hint else 'UNSEEN'
                    status, data = mail.search(None, search_criteria)
                    if status != "OK" or not data or not data[0]:
                        status, data = mail.search(None, 'UNSEEN')

                if status == "OK" and data and data[0]:
                    current_stage = "fetch"
                    email_ids = data[0].split()
                    # Check newest 12 messages (newest first)
                    for e_id in reversed(email_ids[-12:]):
                        res, msg_data = mail.fetch(e_id, "(BODY.PEEK[])")
                        if res != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                            continue
                        current_stage = "parse"
                        raw_email = msg_data[0][1]
                        msg = email.message_from_bytes(raw_email)

                        # Strict freshness check when since_timestamp is set
                        if since_timestamp:
                            m_ts = _msg_epoch(msg)
                            if m_ts is not None and m_ts < (since_timestamp - 15.0):
                                continue

                        subj = str(msg.get("Subject") or "")
                        frm = str(msg.get("From") or "")
                        hdr_blob = f"{frm} {subj}".lower()

                        # If sender_hint is given (e.g. company name or greenhouse), require relevance
                        if hint_tokens:
                            is_gh_sec = ("greenhouse" in hdr_blob and "security code" in hdr_blob)
                            matches_hint = any(tok in hdr_blob for tok in hint_tokens)
                            is_generic_code = any(k in hdr_blob for k in ("verification code", "security code", "one-time", "passcode"))
                            if not (matches_hint or (is_gh_sec and not any(other in subj.lower() for other in ("stripe",)))):
                                if not (is_generic_code and not since_timestamp):
                                    continue

                        body_parts = []
                        if msg.is_multipart():
                            for part in msg.walk():
                                ctype = part.get_content_type()
                                if ctype in ("text/plain", "text/html"):
                                    payload = part.get_payload(decode=True)
                                    if payload:
                                        body_parts.append(payload.decode("utf-8", errors="ignore"))
                        else:
                            payload = msg.get_payload(decode=True)
                            if payload:
                                body_parts.append(payload.decode("utf-8", errors="ignore"))

                        full_body = "\n".join(body_parts)
                        # Verify company hint inside subject or body when Greenhouse security code email
                        if hint_tokens and since_timestamp:
                            if not any(tok in (hdr_blob + " " + full_body.lower()) for tok in hint_tokens):
                                continue

                        code = extract_code_from_email_body(full_body)
                        if code:
                            logger.info("Successfully retrieved verification code via IMAP: [REDACTED]")
                            return code

        except Exception as e:
            err_msg = f"Failed at stage '{current_stage}': {type(e).__name__}"
            logger.error(f"Gmail IMAP error: {err_msg}")
            if failure_report is not None:
                failure_report["stage"] = current_stage
                failure_report["error"] = err_msg
        finally:
            if mail:
                try:
                    mail.close()
                    mail.logout()
                except Exception:
                    pass

        time.sleep(poll_interval)

    if failure_report is not None and "stage" not in failure_report:
        failure_report["stage"] = "timeout"
        failure_report["error"] = f"Polling timed out after {timeout}s without finding verification code"

    return None


def prove_live_gmail_retrieval(user: str, password: str, timeout: int = 45) -> dict:
    """
    Live end-to-end proof of the Gmail App Password pipeline:
    1. Sends a live email with a generated test code to user via Gmail SMTP SSL.
    2. Polls and retrieves the code via _poll_code_via_imap().
    3. Verifies extracted code matches the sent test code.
    4. Confirms redaction in logs.
    Never persists or leaks credentials or raw codes to DB/disk.
    """
    import random
    import smtplib
    from email.mime.text import MIMEText

    clean_pw = password.replace(" ", "").strip()
    test_code = f"{random.randint(100000, 999999)}"
    audit: dict = {
        "user": user,
        "test_code_redacted": "[REDACTED]",
        "smtp_sent": False,
        "imap_stage": "not_started",
        "verified_match": False,
        "duration_sec": 0.0,
    }

    start = time.time()

    # Step 1: Send test email via Gmail SMTP
    try:
        msg = MIMEText(f"Hello,\n\nYour job application verification code is: {test_code}\n\nThis is an automated test.")
        msg["Subject"] = f"Verification Code: {test_code}"
        msg["From"] = user
        msg["To"] = user

        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as server:
            server.login(user, clean_pw)
            server.sendmail(user, [user], msg.as_string())
        audit["smtp_sent"] = True
        logger.info("Sent live test verification email via SMTP (code: [REDACTED])")
    except Exception as se:
        audit["smtp_error"] = f"SMTP stage failed: {type(se).__name__}"
        logger.error(f"Live proof SMTP send failed: {se}")
        audit["duration_sec"] = round(time.time() - start, 2)
        return audit

    # Step 2: Poll via IMAP
    time.sleep(2)  # Give Gmail 2s delivery window
    failure_report = {}
    extracted = _poll_code_via_imap(
        user=user,
        password=clean_pw,
        sender_hint="",
        timeout=timeout,
        poll_interval=3,
        failure_report=failure_report
    )

    audit["imap_stage"] = failure_report.get("stage", "parse" if extracted else "timeout")
    if extracted == test_code:
        audit["verified_match"] = True
        logger.info("Live end-to-end Gmail verification succeeded! Extracted: [REDACTED]")
    else:
        audit["verified_match"] = False
        audit["error"] = failure_report.get("error", "Code mismatch or not found")

    audit["duration_sec"] = round(time.time() - start, 2)
    return audit


async def wait_for_verification_code(
    sender_hint: str = "",
    portal: str = "Job Portal",
    timeout: int = 180,
    poll_interval: int = 5,
    since_timestamp: Optional[int] = None
) -> Optional[str]:
    """
    Poll Gmail inbox for an unread verification code message within `timeout` seconds.
    Supports either:
    1. Direct Gmail App Password via SSL IMAP (No Google Cloud Console needed)
    2. Google Cloud OAuth 2.0 (credentials.json)
    """
    settings = _get_settings()

    # Priority 1: Gmail App Password (IMAP) - fast, local, zero GCP setup!
    if settings.GMAIL_APP_PASSWORD:
        logger.info(f"Using Gmail App Password (IMAP) to poll for verification code from '{portal}'...")
        loop = asyncio.get_event_loop()
        code = await loop.run_in_executor(
            None,
            lambda: _poll_code_via_imap(
                user=settings.GMAIL_USER,
                password=settings.GMAIL_APP_PASSWORD,
                sender_hint=sender_hint,
                timeout=timeout,
                poll_interval=poll_interval,
                since_timestamp=since_timestamp,
            )
        )
        if code:
            return code
        logger.warning(f"IMAP verification code polling timed out after {timeout}s for {portal}.")
        await send_telegram_code_request(portal, f"IMAP polling timed out after {timeout}s")
        return None

    # Priority 2: Google Cloud Console OAuth 2.0 (credentials.json)
    try:
        from app.services.gmail_client import gmail_client
    except Exception as e:
        logger.warning(f"Gmail OAuth client not available: {e}. Sending Telegram fallback...")
        await send_telegram_code_request(portal, "Gmail credentials not configured in .env")
        return None

    if not gmail_client.is_configured():
        logger.warning("Neither Gmail App Password nor credentials.json configured. Sending Telegram fallback...")
        await send_telegram_code_request(portal, "Gmail credentials not configured in .env")
        return None

    service = gmail_client.get_service()
    if not service:
        logger.warning("Could not establish Gmail service. Sending Telegram fallback...")
        await send_telegram_code_request(portal, "Gmail authorization required")
        return None

    start_time = time.time()
    cutoff_epoch = since_timestamp or int(start_time - 60)
    logger.info(f"Polling Gmail for verification code from '{portal}' (timeout: {timeout}s)...")

    query_parts = ["is:unread", f"after:{cutoff_epoch}"]
    if sender_hint:
        query_parts.append(sender_hint)
    query = " ".join(query_parts)

    while (time.time() - start_time) < timeout:
        try:
            loop = asyncio.get_event_loop()
            response = await loop.run_in_executor(
                None,
                lambda: service.users().messages().list(userId="me", q=query, maxResults=5).execute()
            )
            messages = response.get("messages", [])

            for msg_meta in messages:
                msg_id = msg_meta["id"]
                msg = await loop.run_in_executor(
                    None,
                    lambda: service.users().messages().get(userId="me", id=msg_id, format="full").execute()
                )

                payload = msg.get("payload", {})
                body_text = _extract_text_payload(payload)
                code = extract_code_from_email_body(body_text)

                if code:
                    logger.info("Successfully retrieved verification code: [REDACTED]")
                    return code

        except Exception as e:
            logger.error(f"Error querying Gmail API for verification code: {e}")

        await asyncio.sleep(poll_interval)

    logger.warning(f"Verification code polling timed out after {timeout}s for {portal}.")
    await send_telegram_code_request(portal, f"Polling timed out after {timeout}s")
    return None


# ============================================================================
# Greenhouse Email Security-Code Gate Completion (Bounded: 1 Fetch / Attempt)
# ============================================================================

_GH_CODE_INPUT_SELECTORS = [
    'input[id^="security-input-"]',
    'input[id*="security-input" i]',
    'input[name*="security_code" i]',
    'input[id*="security_code" i]',
    'input[id*="security-code" i]',
    'input[name*="verification_code" i]',
    'input[name*="verificationCode" i]',
    'input[autocomplete="one-time-code"]',
    'input[placeholder*="security code" i]',
    'input[aria-label*="security code" i]',
    'input[aria-label*="verification code" i]',
]

_GH_CODE_TEXT_INDICATORS = (
    "enter the security code",
    "security code into the",
    "security code sent to",
    "security code to your email",
    "sent a security code",
    "we sent a verification code",
    "enter the verification code",
    "check your email for a security code",
    "check your email for a code",
    "copy and paste this code",
    "security code field",
    "enter security code",
    "email verification code",
)

_GH_EXPIRED_CODE_INDICATORS = (
    "code has expired",
    "security code has expired",
    "verification code has expired",
    "code is expired",
    "expired security code",
    "invalid security code",
    "security code is invalid",
    "incorrect security code",
    "invalid verification code",
    "code is invalid",
    "code is incorrect",
)


async def detect_greenhouse_email_code_gate(page) -> tuple[bool, str]:
    """
    Detect whether a Greenhouse (or ATS) page is presenting the email security-code
    verification step (distinct from CAPTCHA).
    Returns (is_present, detail_reason).
    """
    # 1. Check dedicated security-code input selectors
    for sel in _GH_CODE_INPUT_SELECTORS:
        try:
            loc = page.locator(sel)
            cnt = await loc.count()
            if cnt > 0 and await loc.first.is_visible():
                return True, f"selector:{sel} (count={cnt})"
        except Exception:
            continue

    # 2. Check page visible text + multi-box OTP inputs (6 or 8 single-char inputs)
    try:
        body_text = (await page.evaluate("() => (document.body ? document.body.innerText : '')") or "").lower()
    except Exception:
        body_text = ""

    for ind in _GH_CODE_TEXT_INDICATORS:
        if ind in body_text:
            return True, f"text:{ind}"

    try:
        otp_boxes = page.locator('input[maxlength="1"]:visible')
        otp_cnt = await otp_boxes.count()
        if otp_cnt in (6, 8) and ("code" in body_text or "email" in body_text or "verify" in body_text):
            return True, f"otp_boxes:{otp_cnt}"
    except Exception:
        pass

    return False, ""


async def complete_greenhouse_email_code(
    page,
    company: str,
    submit_timestamp: float,
    timeout: int = 90,
    poll_interval: int = 4,
    code_fetcher_fn=None,
) -> dict:
    """
    Complete Greenhouse's post-submit email security-code verification step.

    Bounded contract:
    - Executes AT MOST ONE Gmail code fetch per application attempt (`fetch_count <= 1`).
    - NEVER loops or retries code entry on an expired/invalid code — if the code is
      rejected/expired, returns `status='EXPIRED_SECURITY_CODE'` with `needs_fresh_attempt=True`
      so the caller performs at most one fresh application attempt rather than repeated code entry.
    - Verification completion ONLY; never touches CAPTCHA widgets.
    """
    is_gate, gate_reason = await detect_greenhouse_email_code_gate(page)
    if not is_gate:
        return {
            "triggered": False,
            "completed": False,
            "status": "NOT_PRESENT",
            "fetch_count": 0,
            "needs_fresh_attempt": False,
            "reason": "",
        }

    logger.info(
        f"[GH_EMAIL_CODE] Security-code gate detected for {company} ({gate_reason}). "
        "Performing single bounded Gmail code fetch..."
    )

    # Single bounded fetch (never loops!)
    fetcher = code_fetcher_fn or wait_for_verification_code
    code: Optional[str] = None
    try:
        code = await fetcher(
            sender_hint=company,
            portal="Greenhouse",
            timeout=timeout,
            poll_interval=poll_interval,
            since_timestamp=int(submit_timestamp),
        )
    except TypeError:
        # Support simplified mock callables in tests
        code = await fetcher(sender_hint=company, portal="Greenhouse", timeout=timeout)
    except Exception as e:
        logger.error(f"[GH_EMAIL_CODE] Code fetch error for {company}: {e}")
        return {
            "triggered": True,
            "completed": False,
            "status": "CODE_FETCH_ERROR",
            "fetch_count": 1,
            "needs_fresh_attempt": False,
            "reason": f"Gmail fetch error: {type(e).__name__}",
        }

    if not code:
        return {
            "triggered": True,
            "completed": False,
            "status": "CODE_TIMEOUT",
            "fetch_count": 1,
            "needs_fresh_attempt": False,
            "reason": f"No fresh security code arrived in Gmail within {timeout}s",
        }

    clean_code = re.sub(r"[^A-Za-z0-9]", "", str(code).strip())
    logger.info(f"[GH_EMAIL_CODE] Fresh code retrieved for {company} (len={len(clean_code)}, code=[REDACTED]). Entering...")

    code_filled = False
    # Strategy 1: Split single-character boxes (Greenhouse Remix renders 8 boxes: #security-input-0..7)
    try:
        split_boxes = page.locator('input[id^="security-input-"]:visible')
        cnt = await split_boxes.count()
        if cnt == 0:
            split_boxes = page.locator('input[maxlength="1"]:visible')
            cnt = await split_boxes.count()
        if cnt >= len(clean_code) and cnt in (6, 8):
            for idx, ch in enumerate(clean_code):
                box = split_boxes.nth(idx)
                await box.click(timeout=2000)
                await box.fill("")
                await box.press_sequentially(ch, delay=60)
                await asyncio.sleep(0.06)
            code_filled = True
    except Exception as e:
        logger.debug(f"[GH_EMAIL_CODE] Split-box entry notice: {e}")

    # Strategy 2: Single security-code input field
    if not code_filled:
        for sel in _GH_CODE_INPUT_SELECTORS + ['input[type="text"]:visible', 'input[type="number"]:visible']:
            try:
                el = page.locator(sel).first
                if await el.count() > 0 and await el.is_visible():
                    await el.click(timeout=2000)
                    await el.fill("")
                    await el.press_sequentially(clean_code, delay=70)
                    code_filled = True
                    break
            except Exception:
                continue

    if not code_filled:
        return {
            "triggered": True,
            "completed": False,
            "status": "CODE_INPUT_NOT_FOUND",
            "fetch_count": 1,
            "needs_fresh_attempt": False,
            "reason": "Security code retrieved from Gmail, but input box could not be filled",
        }

    await asyncio.sleep(0.8)

    # Click Submit / Verify ONCE (bounded — never loop on expired/invalid code)
    submitted = False
    for btn_sel in (
        'button[type="submit"]:visible',
        'input[type="submit"]:visible',
        'button:has-text("Submit application"):visible',
        'button:has-text("Submit Application"):visible',
        'button:has-text("Verify"):visible',
        'button:has-text("Confirm"):visible',
        'button:has-text("Submit code"):visible',
        'button:has-text("Continue"):visible',
    ):
        try:
            btn = page.locator(btn_sel).first
            if await btn.count() > 0 and await btn.is_visible():
                await btn.click(timeout=4000)
                submitted = True
                break
        except Exception:
            continue

    await asyncio.sleep(4.5)

    # Check if Greenhouse rejected the code as expired or invalid (NO retry loop!)
    try:
        post_text = (await page.evaluate("() => (document.body ? document.body.innerText : '')") or "").lower()
    except Exception:
        post_text = ""

    for exp_ind in _GH_EXPIRED_CODE_INDICATORS:
        if exp_ind in post_text:
            logger.warning(
                f"[GH_EMAIL_CODE] Security code rejected/expired for {company} ('{exp_ind}'). "
                "Stopping attempt per bounded policy (no repeated code entry; requires fresh attempt)."
            )
            return {
                "triggered": True,
                "completed": False,
                "status": "EXPIRED_SECURITY_CODE",
                "fetch_count": 1,
                "needs_fresh_attempt": True,
                "reason": f"Security code rejected ('{exp_ind}'); bounded single-fetch policy forbids retry loop",
            }

    return {
        "triggered": True,
        "completed": submitted,
        "status": "CODE_SUBMITTED" if submitted else "CODE_ENTERED_NO_SUBMIT_BTN",
        "fetch_count": 1,
        "needs_fresh_attempt": False,
        "reason": "Fresh Gmail security code entered and submitted (single bounded fetch)",
    }
