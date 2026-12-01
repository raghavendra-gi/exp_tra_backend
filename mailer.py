"""
Sends e-mail through Brevo's HTTPS API.

Why not SMTP: Render's free plan blocks outgoing SMTP ports (25/465/587), so a normal mail
library cannot connect. An HTTPS call to Brevo works everywhere and needs no extra package.

Settings (app/.env locally, Render > Environment when deployed):
    MAIL_API_KEY   Brevo API key (restricted to "Transactional email")
    MAIL_FROM      a sender address verified in Brevo
    MAIL_FROM_NAME optional display name, default "Expense Tracker"
    FRONTEND_URL   address of the web app, used for the link in the e-mail

send_email() never raises: a mail problem must not break the request that triggered it, and the
caller must not be able to tell (from the response) whether an address exists.
"""
import json
import logging
import urllib.error
import urllib.request
from html import escape

from config import settings

log = logging.getLogger("uvicorn.error")

BREVO_URL = "https://api.brevo.com/v3/smtp/email"
TIMEOUT_SECONDS = 15


def mail_configured() -> bool:
    return bool(settings.mail_api_key and settings.mail_from)


def _mask(address: str) -> str:
    """raghavendra@example.com -> r***@example.com (keeps logs free of full addresses)."""
    name, _, domain = (address or "").partition("@")
    return f"{name[:1]}***@{domain}" if domain else "***"


def send_email(to_email: str, to_name: str, subject: str, text: str, html: str) -> bool:
    """Returns True if Brevo accepted the message. Never raises, never logs the message body."""
    if not mail_configured():
        log.warning("[mail] MAIL_API_KEY / MAIL_FROM are not set - e-mail to %s was NOT sent", _mask(to_email))
        return False

    payload = {
        "sender": {"name": settings.mail_from_name, "email": settings.mail_from},
        "to": [{"email": to_email, "name": to_name or to_email}],
        "subject": subject,
        "textContent": text,
        "htmlContent": html,
    }
    request = urllib.request.Request(
        BREVO_URL,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "api-key": settings.mail_api_key,
            "content-type": "application/json",
            "accept": "application/json",
            "user-agent": "expense-tracker-backend",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS):
            pass
        log.info("[mail] sent '%s' to %s", subject, _mask(to_email))
        return True
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode("utf-8", "replace") if hasattr(exc, "read") else ""
        log.error("[mail] Brevo refused the e-mail to %s (HTTP %s): %s", _mask(to_email), exc.code, detail)
    except Exception as exc:  # network down, timeout, DNS ...
        log.error("[mail] could not send e-mail to %s: %s", _mask(to_email), exc)
    return False


# ───────── The two e-mails of the password-reset feature ─────────

def _layout(title: str, body_html: str) -> str:
    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;max-width:480px;margin:0 auto;'
        'padding:24px;color:#1f2937">'
        f'<h2 style="margin:0 0 16px;font-size:20px">{escape(title)}</h2>{body_html}'
        '<p style="margin-top:24px;font-size:12px;color:#6b7280">Expense Tracker</p></div>'
    )


def send_reset_email(to_email: str, display_name: str, code: str, link_token: str) -> bool:
    minutes = settings.reset_expire_minutes
    name = display_name or "there"
    link = f"{settings.frontend_url}/#/reset-password?token={link_token}" if settings.frontend_url else ""

    text = (
        f"Hello {name},\n\n"
        "We received a request to reset your Expense Tracker password.\n\n"
        f"Your reset code: {code}\n"
        f"Enter it in the app. It works once and expires in {minutes} minutes.\n"
    )
    if link:
        text += f"\nOr open this link in your browser:\n{link}\n"
    text += "\nIf you did not ask for this, ignore this e-mail. Your password stays the same.\n"

    body = (
        f"<p>Hello {escape(name)},</p>"
        "<p>We received a request to reset your Expense Tracker password.</p>"
        '<p style="margin:20px 0 4px">Your reset code</p>'
        '<p style="font-size:32px;letter-spacing:8px;font-weight:bold;margin:0;'
        f'font-family:Consolas,Menlo,monospace">{escape(code)}</p>'
        f'<p style="font-size:13px;color:#6b7280">Enter it in the app. It works once and expires in {minutes} minutes.</p>'
    )
    if link:
        body += (
            f'<p style="margin:24px 0 8px">Or reset it in your browser:</p>'
            f'<p><a href="{escape(link)}" style="background:#1d4ed8;color:#fff;padding:10px 18px;'
            'border-radius:6px;text-decoration:none;display:inline-block">Reset password</a></p>'
        )
    body += '<p style="font-size:13px;color:#6b7280">If you did not ask for this, ignore this e-mail. Your password stays the same.</p>'

    return send_email(to_email, display_name, "Your Expense Tracker password reset code", text,
                      _layout("Reset your password", body))


def send_password_changed_email(to_email: str, display_name: str) -> bool:
    name = display_name or "there"
    text = (
        f"Hello {name},\n\nThe password of your Expense Tracker account was just changed.\n\n"
        "If this was you, no action is needed. If it was not, contact the Accounts team right away.\n"
    )
    body = (
        f"<p>Hello {escape(name)},</p><p>The password of your Expense Tracker account was just changed.</p>"
        "<p>If this was you, no action is needed. If it was <b>not</b>, contact the Accounts team right away.</p>"
    )
    return send_email(to_email, display_name, "Your Expense Tracker password was changed", text,
                      _layout("Password changed", body))
