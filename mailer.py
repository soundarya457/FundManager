"""Sending the password-reset OTP by email.

Choose how with MAIL_PROVIDER (environment variable or the `.env` file):

  smtp      Any SMTP server, e.g. Gmail. SMTP_USERNAME, SMTP_PASSWORD (for Gmail: an App Password),
            optional SMTP_HOST (default smtp.gmail.com), SMTP_PORT (default 587; 465 = SSL),
            SMTP_FROM (default: SMTP_USERNAME), SMTP_STARTTLS (default 1).
  brevo     Brevo's web API (HTTPS, port 443). For hosts that block SMTP, such as Render's free plan.
            BREVO_API_KEY and MAIL_FROM (a sender address you verified in Brevo). Optional MAIL_FROM_NAME.
  console   Prints the email in the terminal. NOTHING IS SENT. Used when nothing is configured.

If MAIL_PROVIDER is not set: SMTP when SMTP_USERNAME + SMTP_PASSWORD are present, Brevo when
BREVO_API_KEY is present, otherwise console.
"""
import json
import logging
import os
import smtplib
import ssl
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr

log = logging.getLogger("fund_manager.mail")


class MailError(Exception):
    """The email could not be sent."""


def _env(name, default=""):
    return os.environ.get(name, default).strip()


def _from_address():
    return _env("MAIL_FROM") or _env("SMTP_FROM") or _env("SMTP_USERNAME")


# ------------------------------------------------------------------ providers
def _send_console(to, subject, body):
    print(f"\n[EMAIL - console provider, nothing is really sent]\n  To:      {to}\n  Subject: {subject}\n\n{body}\n",
          flush=True)
    log.warning("Mail provider is 'console': no real email was sent to %s. Configure Gmail SMTP or Brevo.", to)


def _send_smtp(to, subject, body):
    user = _env("SMTP_USERNAME")
    password = _env("SMTP_PASSWORD").replace(" ", "")      # Gmail shows App Passwords in 4-letter groups
    if not (user and password):
        raise MailError("SMTP is not configured (set SMTP_USERNAME and SMTP_PASSWORD).")
    host = _env("SMTP_HOST", "smtp.gmail.com")
    try:
        port = int(_env("SMTP_PORT", "587"))
    except ValueError:
        raise MailError("SMTP_PORT must be a number.")
    msg = EmailMessage()
    msg["From"] = formataddr((_env("MAIL_FROM_NAME", "Fund Manager"), _env("SMTP_FROM") or user))
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=20, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(host, port, timeout=20)
        with server:
            server.ehlo()
            if port != 465 and _env("SMTP_STARTTLS", "1") != "0":
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
            server.login(user, password)
            server.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        log.error("SMTP login refused (%s). For Gmail use an App Password, not your normal password.", e)
        raise MailError("The email server refused the login (for Gmail, use an App Password).")
    except (smtplib.SMTPException, OSError) as e:                # includes timeouts and blocked ports
        log.error("SMTP send failed: %s", e)
        raise MailError(f"Could not send through {host}:{port}.")


def _send_brevo(to, subject, body):
    key = _env("BREVO_API_KEY")
    sender = _from_address()
    if not (key and sender):
        raise MailError("Brevo is not configured (set BREVO_API_KEY and MAIL_FROM).")
    payload = json.dumps({"sender": {"name": _env("MAIL_FROM_NAME", "Fund Manager"), "email": sender},
                          "to": [{"email": to}], "subject": subject, "textContent": body}).encode()
    request = urllib.request.Request(
        _env("BREVO_URL", "https://api.brevo.com/v3/smtp/email"), data=payload, method="POST",
        headers={"api-key": key, "content-type": "application/json", "accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20):
            pass
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode()[:300]
        except Exception:
            pass
        log.error("Brevo rejected the email (HTTP %s): %s", e.code, detail)
        raise MailError(f"Brevo error {e.code}.")
    except Exception as e:
        log.error("Brevo request failed: %s", e)
        raise MailError("Could not reach Brevo.")


PROVIDERS = {"console": _send_console, "smtp": _send_smtp, "brevo": _send_brevo}


def provider_name():
    name = _env("MAIL_PROVIDER").lower()
    if name:
        return name
    if _env("SMTP_USERNAME") and _env("SMTP_PASSWORD"):
        return "smtp"
    if _env("BREVO_API_KEY"):
        return "brevo"
    return "console"


def send_email(to, subject, body):
    """Send a plain-text email. Raises MailError on failure."""
    name = provider_name()
    sender = PROVIDERS.get(name)
    if sender is None:
        raise MailError(f"Unknown MAIL_PROVIDER '{name}'. Use one of: {', '.join(PROVIDERS)}.")
    sender(to, subject, body)
