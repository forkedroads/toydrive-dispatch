"""Test-only SMTP mailer for ToyDrive Dispatch.

SAFETY INVARIANT #1 & #2:
- ``send_to_test_sink`` MUST NOT accept a recipient parameter.
- The SMTP ``To`` header is ALWAYS ``TEST_RECIPIENT_EMAIL`` from the environment.
- Execution is rejected if ``TEST_RECIPIENT_EMAIL`` is unset or empty.
- Every subject is prefixed ``[TEST REDIRECT | Intended Org: <org_name>]``.
- The intended organization's contact appears only inside the body for verification.
"""

from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

SUBJECT_PREFIX_TEMPLATE = "[TEST REDIRECT | Intended Org: {org}]"
BANNER_TEMPLATE = (
    "[SAFE TEST MODE — DO NOT FORWARD]\n"
    "Intended Organization: {org}\n"
    "Scraped Contact (NOT emailed): {contact}\n"
    "------------------------------------------------------------\n"
)


def _require_test_recipient() -> str:
    recipient = (os.environ.get("TEST_RECIPIENT_EMAIL") or "").strip()
    if not recipient:
        raise RuntimeError(
            "TEST_RECIPIENT_EMAIL is unset or empty; refusing to send any email."
        )
    return recipient


def build_test_subject(intended_org: str, subject: str) -> str:
    prefix = SUBJECT_PREFIX_TEMPLATE.format(org=intended_org.strip())
    return f"{prefix} {subject.strip()}"


def build_test_body(intended_org: str, intended_contact: str | None, body: str) -> str:
    banner = BANNER_TEMPLATE.format(
        org=intended_org.strip(),
        contact=(intended_contact or "None listed"),
    )
    return banner + body


def send_to_test_sink(
    *,
    intended_org: str,
    intended_contact: str | None,
    subject: str,
    body: str,
) -> dict:
    """Send a real SMTP email ONLY to ``TEST_RECIPIENT_EMAIL``.

    There is deliberately no ``to_email`` / recipient argument. Any dynamic
    recipient (such as a scraped nonprofit contact) is display-only.
    """
    recipient = _require_test_recipient()
    if not intended_org or not intended_org.strip():
        raise ValueError("intended_org is required for the [TEST REDIRECT ...] prefix.")

    smtp_host = os.environ.get("SMTP_HOST", "smtp-relay.brevo.com")
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    smtp_username = os.environ.get("SMTP_USERNAME", "")
    smtp_password = os.environ.get("SMTP_PASSWORD", "")
    from_name = os.environ.get("SMTP_FROM_NAME", "ToyDrive Dispatch (Test Mode)")
    # From address must be a verified sender at the provider. Prefer the explicit
    # SMTP_FROM_EMAIL (e.g. when the SMTP login is a relay identity like
    # xxx@smtp-brevo.com); fall back to the SMTP username when it is an address.
    from_addr = (
        (os.environ.get("SMTP_FROM_EMAIL") or "").strip()
        or (smtp_username if "@" in smtp_username else "")
        or recipient
    )

    subject_sent = build_test_subject(intended_org, subject)
    body_sent = build_test_body(intended_org, intended_contact, body)

    msg = EmailMessage()
    msg["From"] = formataddr((from_name, from_addr))
    # HARD-CODED TEST SINK: never derived from intended_contact or any user input.
    msg["To"] = recipient
    msg["Subject"] = subject_sent
    msg["Message-ID"] = make_msgid(domain="toydrive-dispatch.local")
    msg.set_content(body_sent)

    context = ssl.create_default_context()
    server = smtplib.SMTP(smtp_host, smtp_port, timeout=20)
    try:
        server.ehlo()
        server.starttls(context=context)
        server.ehlo()
        if smtp_username and smtp_password:
            server.login(smtp_username, smtp_password)
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            pass

    return {
        "actual_recipient": recipient,
        "subject_sent": subject_sent,
        "body_sent": body_sent,
        "smtp_message_id": msg["Message-ID"],
    }
