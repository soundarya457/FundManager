"""Tiny .env loader (no extra package needed).

Put settings such as the SMS keys in a file called `.env` next to app.py, one per line:

    SMS_PROVIDER=fast2sms
    FAST2SMS_API_KEY=xxxxxxxx

Real environment variables always win over the file. Lines starting with # are ignored.
"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def load_env(path=None):
    path = path or os.path.join(BASE_DIR, ".env")
    if not os.path.exists(path):
        return 0
    loaded = 0
    with open(path, encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if key.lower().startswith("export "):
                key = key[7:].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value
                loaded += 1
    return loaded
