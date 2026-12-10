"""Sending the OTP text message.

Choose the provider with the SMS_PROVIDER setting (environment variable or the `.env` file):

  console    Prints the message in the terminal where the app runs. NOTHING IS SENT. This is the
             fallback when no SMS service is configured, and is only good for trying the app on
             your own computer.
  fast2sms   Fast2SMS (India). FAST2SMS_API_KEY, FAST2SMS_SENDER_ID, FAST2SMS_MESSAGE_ID
             (DLT template Message ID). Optional: FAST2SMS_VARIABLES (default "{otp}").
  msg91      MSG91 (India). MSG91_AUTH_KEY, MSG91_TEMPLATE_ID. Optional: MSG91_OTP_VAR (default "otp").
  twilio     Twilio. TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM
             (a Twilio number, or a Messaging Service SID starting with MG).

If SMS_PROVIDER is not set, the first provider whose keys are present is used (Fast2SMS, MSG91,
Twilio); with no keys at all the app falls back to console.

India note: SMS to Indian mobiles must follow TRAI/DLT rules (registered sender ID and an approved
template), so every Indian provider needs that registered first. The OTP text you register must
match the wording the provider sends.
"""
import base64
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("fund_manager.sms")


class SMSError(Exception):
    """The message could not be sent."""


def _national(to):
    """+919876543210 -> 9876543210 (what Indian providers expect)."""
    return to[3:] if to.startswith("+91") else to.lstrip("+")


def _post(url, data, headers, label):
    request = urllib.request.Request(url, data=data, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=15) as resp:
            raw = resp.read().decode() or "{}"
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode()
        except Exception:
            pass
        log.error("%s rejected the SMS (HTTP %s): %s", label, e.code, raw[:300])
        try:
            detail = json.loads(raw).get("message", "")
        except Exception:
            detail = ""
        if isinstance(detail, list):
            detail = " ".join(str(d) for d in detail)
        raise SMSError(f"{label} error {e.code}: {detail}".strip())
    except Exception as e:                                   # network down, timeout ...
        log.error("%s request failed: %s", label, e)
        raise SMSError(f"Could not reach {label}.")
    try:
        return json.loads(raw)
    except ValueError:
        return {}


# ------------------------------------------------------------------ providers
def _send_console(to, body, otp=None):
    print(f"\n[SMS - console provider, nothing is really sent]\n  To:   {to}\n  Text: {body}\n", flush=True)
    log.warning("SMS provider is 'console': no real SMS was sent to %s. Configure Fast2SMS, MSG91 or Twilio.", to)


def _send_fast2sms(to, body, otp=None):
    key = os.environ.get("FAST2SMS_API_KEY", "").strip()
    sender = os.environ.get("FAST2SMS_SENDER_ID", "").strip()
    message_id = os.environ.get("FAST2SMS_MESSAGE_ID", "").strip()
    if not (key and sender and message_id):
        raise SMSError("Fast2SMS is not configured (set FAST2SMS_API_KEY, FAST2SMS_SENDER_ID, FAST2SMS_MESSAGE_ID).")
    if otp is None:
        raise SMSError("Fast2SMS needs the OTP value.")
    variables = os.environ.get("FAST2SMS_VARIABLES", "{otp}").replace("{otp}", otp)
    payload = _post(
        os.environ.get("FAST2SMS_URL", "https://www.fast2sms.com/dev/bulkV2"),
        urllib.parse.urlencode({"route": "dlt", "sender_id": sender, "message": message_id,
                                "variables_values": variables, "numbers": _national(to)}).encode(),
        {"authorization": key, "Content-Type": "application/x-www-form-urlencoded", "Cache-Control": "no-cache"},
        "Fast2SMS")
    if payload.get("return") is not True:
        detail = payload.get("message", "")
        detail = " ".join(map(str, detail)) if isinstance(detail, list) else str(detail)
        log.error("Fast2SMS refused the SMS: %s", payload)
        raise SMSError(f"Fast2SMS refused the message: {detail}".strip())


def _send_msg91(to, body, otp=None):
    key = os.environ.get("MSG91_AUTH_KEY", "").strip()
    template = os.environ.get("MSG91_TEMPLATE_ID", "").strip()
    if not (key and template):
        raise SMSError("MSG91 is not configured (set MSG91_AUTH_KEY and MSG91_TEMPLATE_ID).")
    if otp is None:
        raise SMSError("MSG91 needs the OTP value.")
    var = os.environ.get("MSG91_OTP_VAR", "otp").strip() or "otp"
    payload = _post(
        os.environ.get("MSG91_URL", "https://control.msg91.com/api/v5/flow"),
        json.dumps({"template_id": template, "short_url": "0",
                    "recipients": [{"mobiles": to.lstrip("+"), var: otp}]}).encode(),
        {"authkey": key, "Content-Type": "application/json", "accept": "application/json"},
        "MSG91")
    if str(payload.get("type", "success")).lower() == "error":
        log.error("MSG91 refused the SMS: %s", payload)
        raise SMSError(f"MSG91 refused the message: {payload.get('message', '')}".strip())


def _send_twilio(to, body, otp=None):
    sid = os.environ.get("TWILIO_ACCOUNT_SID", "")
    token = os.environ.get("TWILIO_AUTH_TOKEN", "")
    sender = os.environ.get("TWILIO_FROM", "")
    if not (sid and token and sender):
        raise SMSError("Twilio is not configured (set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM).")

    fields = {"To": to, "Body": body}
    fields["MessagingServiceSid" if sender.startswith("MG") else "From"] = sender
    payload = _post(
        os.environ.get("TWILIO_URL", f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"),
        urllib.parse.urlencode(fields).encode(),
        {"Authorization": "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode(),
         "Content-Type": "application/x-www-form-urlencoded"},
        "Twilio")
    if payload.get("status") in ("failed", "undelivered"):
        raise SMSError("The SMS service refused the message.")


PROVIDERS = {"console": _send_console, "fast2sms": _send_fast2sms, "msg91": _send_msg91, "twilio": _send_twilio}

# first provider whose key is present is used when SMS_PROVIDER is not set
_AUTO = (("fast2sms", "FAST2SMS_API_KEY"), ("msg91", "MSG91_AUTH_KEY"), ("twilio", "TWILIO_ACCOUNT_SID"))


def provider_name():
    """The provider that will be used: SMS_PROVIDER, else the first one with keys set, else console."""
    name = os.environ.get("SMS_PROVIDER", "").strip().lower()
    if name:
        return name
    for provider, env_key in _AUTO:
        if os.environ.get(env_key, "").strip():
            return provider
    return "console"


def send_sms(to, body, otp=None):
    """Send `body` to the phone number `to` (+91XXXXXXXXXX). `otp` is the bare code, needed by
    providers that fill it into their own registered template. Raises SMSError on failure."""
    name = provider_name()
    sender = PROVIDERS.get(name)
    if sender is None:
        raise SMSError(f"Unknown SMS_PROVIDER '{name}'. Use one of: {', '.join(PROVIDERS)}.")
    sender(to, body, otp=otp)
