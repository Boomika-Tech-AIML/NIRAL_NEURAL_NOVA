"""
Small shared helpers: JSON responses, validation, time and number formatting.
"""
from datetime import datetime, timezone

from flask import jsonify


def utcnow() -> datetime:
    """Naive UTC 'now' - the database stores DATETIME columns in UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def ok_response(**data):
    payload = {"ok": True}
    payload.update(data)
    return jsonify(payload)


def error_response(message: str, status: int = 400):
    return jsonify(ok=False, error=message), status


def parse_float(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def sanitize_str(value, max_len: int = 180, default: str = "") -> str:
    """Coerce any input to a trimmed, bounded string (basic input hygiene)."""
    if value is None:
        return default
    text = str(value).strip()
    return text[:max_len]


def safe_filename(name: str) -> str:
    keep = [c if (c.isalnum() or c in "-_") else "_" for c in name]
    return "".join(keep)[:80]


def money(value, currency: str = "USD") -> str:
    try:
        return f"{currency} {float(value):,.2f}"
    except (TypeError, ValueError):
        return f"{currency} 0.00"


def pct(value) -> str:
    try:
        return f"{float(value):.1f}%"
    except (TypeError, ValueError):
        return "0.0%"


def human_bytes(num) -> str:
    try:
        num = float(num)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(num) < 1024.0:
            return f"{num:,.1f} {unit}"
        num /= 1024.0
    return f"{num:,.1f} EB"
