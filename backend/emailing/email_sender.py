"""Unified email sending entrypoint."""

from __future__ import annotations

import asyncio
import email.utils
import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any
from uuid import uuid4

from emailing.body_cleanup import clean_email_body
from emailing.body_format import format_plaintext_email_body

logger = logging.getLogger(__name__)


def _send_via_smtp_sync(
    account: dict[str, Any],
    *,
    to_email: str,
    subject: str,
    body_text: str,
    reply_to: str | None = None,
    thread_key: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    brand: str = "",
) -> dict[str, Any]:
    msg = EmailMessage()
    msg["From"] = email.utils.formataddr((account.get("from_name", ""), account.get("from_email", "")))
    msg["To"] = to_email
    msg["Subject"] = subject
    if reply_to:
        msg["Reply-To"] = reply_to
    message_id = f"<{uuid4()}@{(account.get('from_email') or 'localhost').split('@')[-1] or 'localhost'}>"
    msg["Message-ID"] = message_id
    msg["Date"] = email.utils.formatdate(localtime=True)
    # Thread headers. Without In-Reply-To/References the customer's next
    # reply has no anchor, so our reply-detection (which matches on those
    # headers) would fall back to subject matching and break on any
    # "Re:" churn. Set them whenever we know the message we are answering.
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    # A body that still carries template placeholders ("[Your Name]",
    # "[Phone]") reads as an unfinished mail merge to the recipient, and
    # a body whose signature invents a person ("Alex Thompson",
    # "Phone: (555) 123-4567") points the customer at a stranger. Clean
    # both here — the sender is the one chokepoint every outbound path
    # goes through, so nothing can slip past it.
    # Addresses we genuinely send from are not invented identities, so
    # they are exempt from the signature cleanup.
    known_emails = {
        str(account.get("from_email", "") or "").strip(),
        str(account.get("reply_to", "") or "").strip(),
        str(account.get("smtp_username", "") or "").strip(),
    }
    known_emails = {address for address in known_emails if address}

    cleaned_body, removed = clean_email_body(
        body_text,
        from_name=str(account.get("from_name", "") or ""),
        from_email=str(account.get("from_email", "") or ""),
        brand=brand,
        known_emails=known_emails,
    )
    if removed:
        logger.warning(
            "[EmailSender] removed unfillable or invented content from body: %s",
            removed,
        )
    msg.set_content(format_plaintext_email_body(cleaned_body))

    host = str(account.get("smtp_host", "") or "").strip()
    port = int(account.get("smtp_port", 587) or 587)
    username = str(account.get("smtp_username", "") or "").strip()
    password = str(account.get("smtp_secret_encrypted", "") or "")
    use_tls = bool(account.get("use_tls", True))

    if not host or not username or not password:
        return {
            "ok": False,
            "provider": "smtp",
            "provider_message_id": "",
            "thread_key": thread_key or subject,
            "sent_at": "",
            "error": "smtp_account_incomplete",
            "error_type": "auth_error",
        }

    context = ssl.create_default_context()
    with smtplib.SMTP(host, port, timeout=20) as server:
        server.ehlo()
        if use_tls:
            server.starttls(context=context)
            server.ehlo()
        server.login(username, password)
        server.send_message(msg)

    return {
        "ok": True,
        "provider": "smtp",
        "provider_message_id": message_id,
        "thread_key": thread_key or subject,
        "sent_at": email.utils.formatdate(localtime=False),
        "error": "",
        "error_type": "",
    }


async def send_email(
    account: dict[str, Any],
    *,
    to_email: str,
    subject: str,
    body_text: str,
    reply_to: str | None = None,
    thread_key: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    brand: str = "",
) -> dict[str, Any]:
    """Send one email via the configured provider.

    ``brand`` is the name the thread was started under. It is the one
    identity claim we keep in a signature: the contact may have been
    sold on an older brand, and answering under that name is continuity
    rather than impersonation.
    """
    if not to_email.strip():
        return {
            "ok": False,
            "provider": str(account.get("provider_type", "smtp") or "smtp"),
            "provider_message_id": "",
            "thread_key": thread_key or subject,
            "sent_at": "",
            "error": "missing_recipient",
            "error_type": "invalid_recipient",
        }

    provider = str(account.get("provider_type", "smtp") or "smtp").lower()
    try:
        if provider == "smtp":
            return await asyncio.to_thread(
                _send_via_smtp_sync,
                account,
                to_email=to_email,
                subject=subject,
                body_text=body_text,
                reply_to=reply_to,
                thread_key=thread_key,
                in_reply_to=in_reply_to,
                references=references,
                brand=brand,
            )
        return {
            "ok": False,
            "provider": provider,
            "provider_message_id": "",
            "thread_key": thread_key or subject,
            "sent_at": "",
            "error": f"unsupported_provider:{provider}",
            "error_type": "permanent_failure",
        }
    except smtplib.SMTPAuthenticationError as exc:
        return {"ok": False, "provider": provider, "provider_message_id": "", "thread_key": thread_key or subject, "sent_at": "", "error": str(exc), "error_type": "auth_error"}
    except smtplib.SMTPRecipientsRefused as exc:
        return {"ok": False, "provider": provider, "provider_message_id": "", "thread_key": thread_key or subject, "sent_at": "", "error": str(exc), "error_type": "invalid_recipient"}
    except smtplib.SMTPResponseException as exc:
        error_type = "temporary_failure" if 400 <= exc.smtp_code < 500 else "permanent_failure"
        return {"ok": False, "provider": provider, "provider_message_id": "", "thread_key": thread_key or subject, "sent_at": "", "error": str(exc), "error_type": error_type}
    except (TimeoutError, OSError) as exc:
        return {"ok": False, "provider": provider, "provider_message_id": "", "thread_key": thread_key or subject, "sent_at": "", "error": str(exc), "error_type": "network_error"}
