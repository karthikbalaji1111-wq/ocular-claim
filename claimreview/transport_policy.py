from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

MAX_RETRY_AFTER = 3600


def https_endpoint(value):
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == "https" and bool(parsed.hostname) and parsed.port != 0
                and parsed.username is None and parsed.password is None and not parsed.fragment
                and not any(character.isspace() for character in value))
    except ValueError:
        return False


def retry_after_seconds(value, now=None):
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return min(MAX_RETRY_AFTER, int(value)) if len(value) < 10 else MAX_RETRY_AFTER
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(0, min(MAX_RETRY_AFTER, int((date - (now or datetime.now(timezone.utc))).total_seconds())))
    except (TypeError, ValueError, OverflowError):
        return None


def bearer_value(value):
    return (isinstance(value, str) and 0 < len(value) <= 8192 and value.isascii()
            and all(character.isprintable() and not character.isspace() for character in value))
