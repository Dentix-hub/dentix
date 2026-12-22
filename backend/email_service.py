# === Email Service (SMTP) ===
"""
Email Service for sending password reset emails via Gmail SMTP.
Production-ready with timeout protection, improved headers, and anti-enumeration safety.
"""

import html
import logging
import os
import smtplib
import uuid
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

# Added: email.utils for RFC 2822 compliant Date header
from email.utils import formatdate, make_msgid

# Configure module logger instead of print statements for production
logger = logging.getLogger(__name__)

# Load environment variables from .env file
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass  # python-dotenv not installed

# Email configuration - set these environment variables
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))

# Support multiple variable names to prevent user errors
SMTP_USER = (
    os.getenv("SMTP_USER")
    or os.getenv("SMTP_USERNAME")
    or os.getenv("EMAIL_USER")
    or ""
)
SMTP_PASSWORD = (
    os.getenv("SMTP_PASSWORD")
    or os.getenv("SMTP_PASS")
    or os.getenv("EMAIL_PASSWORD")
    or ""
)
APP_URL = (os.getenv("APP_URL") or os.getenv("FRONTEND_URL") or "http://localhost:5173").rstrip("/")

# SMTP timeout in seconds
SMTP_TIMEOUT = int(os.getenv("SMTP_TIMEOUT", "30"))

# HTTPS email API (Resend). Used when RESEND_API_KEY is set; needed on hosts
# that block outbound SMTP ports (e.g. Hugging Face free Spaces).
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
EMAIL_FROM = os.getenv("EMAIL_FROM", "") or SMTP_USER or "support@dentixs.app"
EMAIL_REPLY_TO = os.getenv("EMAIL_REPLY_TO", "") or "support@dentixs.app"


def _resend_send(to_email: str, subject: str, text_body: str, html_body: str | None = None) -> bool:
    import json
    import urllib.request

    payload = {
        "from": f"DENTIX <{EMAIL_FROM}>",
        "to": [to_email],
        "subject": subject,
        "text": text_body,
        "reply_to": EMAIL_REPLY_TO,
        "headers": {
            "X-Entity-Ref-ID": str(uuid.uuid4()),
        },
    }
    if html_body:
        payload["html"] = html_body
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
            "User-Agent": "dentix/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=SMTP_TIMEOUT) as resp:
            ok = 200 <= resp.status < 300
        if ok:
            logger.info("Email sent via API to %s", _mask_email(to_email))
        return ok
    except Exception as e:
        status = getattr(e, "code", "")
        logger.error("Email API send failed: %s %s", type(e).__name__, status)
        return False


def _smtp_deliver(msg) -> None:
    """Shared SMTP delivery handshake (STARTTLS + auth + send)."""
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.sendmail(SMTP_USER, msg["To"], msg.as_string())


def _mask_email(email: str) -> str:
    masked = (
        email[:3] + "***" + email[email.index("@") :]
        if "@" in email
        else "***"
    )
    return masked


def send_plain_email(to_email: str, subject: str, text_body: str) -> bool:
    """
    Send a simple UTF-8 plain-text email (e.g. support notifications).

    Returns True only when the message was actually handed to the SMTP
    server; never logs recipient addresses or message content.
    """
    if RESEND_API_KEY:
        return _resend_send(to_email, subject, text_body)
    if not SMTP_USER or not SMTP_PASSWORD:
        logger.warning("SMTP not configured; cannot send email.")
        return False

    msg = MIMEText(text_body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = SMTP_USER
    msg["To"] = to_email
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=SMTP_HOST.replace("smtp.", ""))

    try:
        _smtp_deliver(msg)
        logger.info(
            "Plain-text email sent successfully to %s", _mask_email(to_email)
        )
        return True
    except smtplib.SMTPAuthenticationError:
        logger.error("SMTP authentication failed. Check SMTP_USER and SMTP_PASSWORD.")
        return False
    except TimeoutError:
        logger.error("SMTP connection timed out after %s seconds.", SMTP_TIMEOUT)
        return False
    except Exception as e:
        logger.error("Failed to send plain-text email: %s", type(e).__name__)
        return False


def _build_password_reset_bodies(
    username: str,
    reset_link: str,
    support_email: str,
) -> tuple[str, str]:
    """Build executive, emoji-free, email-client-safe RTL Arabic reset bodies."""
    safe_username = html.escape(username or "")
    safe_reset_link = html.escape(reset_link, quote=True)
    safe_support_email = html.escape(support_email, quote=True)

    preheader = (
        "استخدم هذا الرابط لإعادة تعيين كلمة المرور لحسابك في DENTIX "
        "(صالح لمدة 15 دقيقة)."
    )

    html_body = f"""\
<!DOCTYPE html>
<html dir="rtl" lang="ar">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="X-UA-Compatible" content="IE=edge">
    <title>إعادة تعيين كلمة المرور - DENTIX</title>
</head>
<body style="margin: 0; padding: 0; background-color: #f8fafc; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; color: #334155; -webkit-font-smoothing: antialiased;">
    <div style="display: none; max-height: 0; overflow: hidden; opacity: 0; mso-hide: all; font-size: 1px; line-height: 1px; color: #f8fafc;">
        {preheader}
    </div>
    <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="background-color: #f8fafc; width: 100%; border-collapse: collapse;">
        <tr>
            <td align="center" style="padding: 32px 16px;">
                <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="max-width: 560px; width: 100%; background-color: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; overflow: hidden; border-collapse: separate;">
                    <tr>
                        <td style="height: 4px; background-color: #0369a1; font-size: 0; line-height: 0;">&nbsp;</td>
                    </tr>
                    <tr>
                        <td align="right" dir="rtl" style="padding: 28px 32px 20px 32px; border-bottom: 1px solid #e2e8f0;">
                            <div style="font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 20px; font-weight: 700; color: #0369a1; letter-spacing: 1.5px; line-height: 1.2;">DENTIX</div>
                            <div style="font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 12px; color: #64748b; margin-top: 4px; line-height: 1.4;">نظام إدارة عيادات الأسنان</div>
                        </td>
                    </tr>
                    <tr>
                        <td align="right" dir="rtl" style="padding: 28px 32px 24px 32px; text-align: right;">
                            <h1 style="margin: 0 0 16px 0; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 20px; font-weight: 700; color: #0f172a; line-height: 1.4;">إعادة تعيين كلمة المرور</h1>
                            <p style="margin: 0 0 12px 0; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 15px; color: #334155; line-height: 1.8;">مرحباً <strong style="color: #0f172a;"><bdi dir="auto">{safe_username}</bdi></strong>،</p>
                            <p style="margin: 0 0 8px 0; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 15px; color: #334155; line-height: 1.8;">تلقّينا طلباً لإعادة تعيين كلمة المرور الخاصة بحسابك في DENTIX. اضغط على الزر أدناه لاختيار كلمة مرور جديدة:</p>
                            <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin: 24px 0;">
                                <tr>
                                    <td align="center" bgcolor="#0369a1" style="border-radius: 8px; background-color: #0369a1;">
                                        <a href="{safe_reset_link}" target="_blank" rel="noopener noreferrer" style="display: inline-block; padding: 14px 32px; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 15px; font-weight: 600; color: #ffffff; text-decoration: none; border-radius: 8px; border: 1px solid #0369a1;">إعادة تعيين كلمة المرور</a>
                                    </td>
                                </tr>
                            </table>
                            <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="margin: 0 0 24px 0; border-collapse: collapse;">
                                <tr>
                                    <td align="right" dir="rtl" style="background-color: #f8fafc; border-right: 3px solid #0369a1; padding: 12px 16px; border-radius: 6px;">
                                        <p style="margin: 0 0 6px 0; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 13px; color: #0f172a; line-height: 1.7; font-weight: 600;">هذا الرابط صالح لمدة 15 دقيقة فقط ويُستخدم لمرة واحدة.</p>
                                        <p style="margin: 0; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 13px; color: #475569; line-height: 1.7;">إذا لم تطلب إعادة تعيين كلمة المرور، يمكنك تجاهل هذه الرسالة بأمان ولن يتغير أي شيء في حسابك.</p>
                                    </td>
                                </tr>
                            </table>
                            <p style="margin: 0 0 6px 0; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 12px; color: #64748b; line-height: 1.6;">إذا لم يعمل الزر أعلاه، انسخ الرابط التالي والصقه في المتصفح:</p>
                            <p dir="ltr" style="margin: 0; direction: ltr; text-align: left; word-break: break-all; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 12px; line-height: 1.6; color: #0369a1;">
                                <a href="{safe_reset_link}" target="_blank" rel="noopener noreferrer" style="color: #0369a1; text-decoration: underline; word-break: break-all;">{safe_reset_link}</a>
                            </p>
                        </td>
                    </tr>
                    <tr>
                        <td align="right" dir="rtl" style="padding: 18px 32px; background-color: #f8fafc; border-top: 1px solid #e2e8f0; text-align: right;">
                            <p style="margin: 0 0 4px 0; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 12px; font-weight: 600; color: #475569; line-height: 1.6;">DENTIX — نظام إدارة عيادات الأسنان</p>
                            <p style="margin: 0; font-family: 'Segoe UI', Tahoma, Arial, sans-serif; font-size: 12px; color: #64748b; line-height: 1.6;">للدعم الفني: <a href="mailto:{safe_support_email}" style="color: #0369a1; text-decoration: none;">{safe_support_email}</a></p>
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
</body>
</html>
"""

    text_body = (
        "إعادة تعيين كلمة المرور - DENTIX\n\n"
        f"مرحباً {username}،\n\n"
        "تلقّينا طلباً لإعادة تعيين كلمة المرور الخاصة بحسابك في DENTIX.\n\n"
        "افتح الرابط التالي لاختيار كلمة مرور جديدة:\n"
        f"{reset_link}\n\n"
        "هذا الرابط صالح لمدة 15 دقيقة فقط ويُستخدم لمرة واحدة.\n"
        "إذا لم تطلب إعادة تعيين كلمة المرور، يمكنك تجاهل هذه الرسالة بأمان ولن يتغير أي شيء في حسابك.\n\n"
        f"DENTIX — نظام إدارة عيادات الأسنان | الدعم الفني: {support_email}\n"
    )

    return text_body, html_body


def send_password_reset_email(to_email: str, reset_token_or_link: str, username: str, is_firebase_link: bool = False) -> bool:
    """
    Send password reset email with reset link.
    Supports both legacy tokens and direct Firebase reset links.
    """
    if not RESEND_API_KEY and (not SMTP_USER or not SMTP_PASSWORD):
        # Detailed Debugging
        logger.warning("SMTP Config Missing:")
        logger.warning(f"- SMTP_USER: {'Set' if SMTP_USER else 'MISSING'}")
        logger.warning(f"- SMTP_PASSWORD: {'Set' if SMTP_PASSWORD else 'MISSING'}")

        return False

    if is_firebase_link:
        reset_link = reset_token_or_link
    else:
        reset_link = f"{APP_URL}/reset-password?token={reset_token_or_link}"

    # Create email message with multipart/alternative for HTML + plaintext
    msg = MIMEMultipart("alternative")
    msg["Subject"] = "إعادة تعيين كلمة المرور - DENTIX"
    msg["From"] = SMTP_USER
    msg["To"] = to_email
    # Added: RFC 2822 Date header for improved deliverability
    msg["Date"] = formatdate(localtime=True)
    # Added: Unique Message-ID to prevent spam filtering
    msg["Message-ID"] = make_msgid(domain=SMTP_HOST.replace("smtp.", ""))
    # Added: Reply-To header for professional appearance
    msg["Reply-To"] = SMTP_USER
    # Added: X-Mailer header (optional but helps deliverability)
    msg["X-Mailer"] = "DENTIX Password Reset Service"

    support_email = EMAIL_REPLY_TO or EMAIL_FROM or "support@dentixs.app"
    text_body, html_body = _build_password_reset_bodies(
        username=username,
        reset_link=reset_link,
        support_email=support_email,
    )

    # Attach plain text first, HTML second (email clients prefer last)
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    if RESEND_API_KEY:
        return _resend_send(to_email, "إعادة تعيين كلمة المرور - DENTIX", text_body, html_body)

    try:
        # Added: timeout parameter to prevent hanging on HuggingFace
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT) as server:
            # EHLO identifies client to server (improves deliverability)
            server.ehlo()
            server.starttls()
            # Re-identify after TLS handshake (required by RFC)
            server.ehlo()
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.sendmail(SMTP_USER, to_email, msg.as_string())
        # Log success without exposing email address fully
        masked_email = (
            to_email[:3] + "***" + to_email[to_email.index("@") :]
            if "@" in to_email
            else "***"
        )
        logger.info(f"Password reset email sent successfully to {masked_email}")
        return True
    except smtplib.SMTPAuthenticationError:
        # Authentication failed - log securely without exposing credentials
        logger.error("SMTP authentication failed. Check SMTP_USER and SMTP_PASSWORD.")
        return False
    except smtplib.SMTPConnectError as e:
        # Connection failed - often firewall/network issue
        logger.error(
            f"SMTP connection failed: {e.smtp_code if hasattr(e, 'smtp_code') else 'unknown'}"
        )
        return False
    except smtplib.SMTPRecipientsRefused:
        # Recipient rejected - don't log full email to prevent enumeration
        logger.warning("Email recipient was refused by server.")
        return False
    except TimeoutError:
        # Timeout - common on serverless platforms like HuggingFace
        logger.error(f"SMTP connection timed out after {SMTP_TIMEOUT} seconds.")
        return False
    except Exception as e:
        # Catch-all for unexpected errors - log type only, not full message
        logger.error(f"Failed to send email: {type(e).__name__}")
        return False
