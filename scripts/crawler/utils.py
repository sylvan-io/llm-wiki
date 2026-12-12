"""Small shared helpers with no network or browser dependencies."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SHANGHAI_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
_ILLEGAL_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_DASH_RUN = re.compile(r"[-_\s]+")
_ARTICLE_QUERY_KEYS = {"__biz", "mid", "idx", "sn", "chksm"}


def slugify_component(value: str, *, fallback: str = "untitled", max_length: int = 80) -> str:
    """Return a readable, filesystem-safe path component while retaining CJK text."""

    normalized = unicodedata.normalize("NFKC", value or "").strip()
    normalized = _ILLEGAL_FILENAME.sub("-", normalized)
    normalized = _DASH_RUN.sub("-", normalized).strip("- .")
    if not normalized:
        normalized = fallback
    normalized = normalized[:max_length].rstrip("- .")
    if not normalized:
        normalized = fallback[:max_length]
    # Reserved DOS device names are still troublesome on macOS when copied to Windows.
    if normalized.upper().split(".")[0] in {
        "CON", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    }:
        normalized = f"_{normalized}"
    return normalized


def short_hash(value: str, length: int = 8) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def account_folder_name(account_name: str, external_id: str) -> str:
    suffix = short_hash(external_id)
    return f"{slugify_component(account_name, fallback='account', max_length=60)}_{suffix}"


def article_external_id(
    *,
    biz: str = "",
    mid: str = "",
    idx: str = "",
    sn: str = "",
    canonical_url: str = "",
) -> str:
    """Build a stable 12-character article identifier."""

    if biz and mid and idx:
        identity = f"{biz}:{mid}:{idx}"
    elif sn:
        identity = f"sn:{sn}"
    elif canonical_url:
        identity = f"url:{canonicalize_url(canonical_url)}"
    else:
        raise ValueError("article identity requires biz+mid+idx, sn, or canonical URL")
    return short_hash(identity, 12)


def canonicalize_url(url: str) -> str:
    """Normalize an article URL enough to compare links without tracking noise."""

    parts = urlsplit(url.strip())
    scheme = "https" if parts.scheme in {"http", "https", ""} else parts.scheme
    host = parts.hostname.lower() if parts.hostname else ""
    port = parts.port
    netloc = host
    if port and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
        netloc = f"{host}:{port}"
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)

    # Preserve article identity parameters, drop sharing/session/tracking noise.
    filtered = [(key, value) for key, value in query_pairs if key in _ARTICLE_QUERY_KEYS]
    query = urlencode(sorted(filtered))
    return urlunsplit((scheme, netloc, parts.path or "/", query, ""))


def parse_published_at(value: object, *, now: datetime | None = None) -> datetime | None:
    """Parse common WeChat timestamps and Chinese date labels into Shanghai time."""

    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) or (
        isinstance(value, str) and value.strip().isdigit()
    ):
        timestamp = int(float(value))
        if timestamp > 10_000_000_000:
            timestamp //= 1000
        if timestamp > 0:
            return datetime.fromtimestamp(timestamp, tz=SHANGHAI_TZ)

    text = str(value).strip()
    if not text:
        return None

    # Some article templates emit ISO 8601 directly.
    iso_candidate = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso_candidate)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
        return parsed.astimezone(SHANGHAI_TZ)
    except ValueError:
        pass

    current = (now or datetime.now(tz=SHANGHAI_TZ)).astimezone(SHANGHAI_TZ)
    normalized = text.replace("年", "-").replace("月", "-").replace("日", "")
    normalized = re.sub(r"\s+", " ", normalized).strip()

    formats = (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d",
        "%b %d, %Y, %I:%M %p",
        "%b %d, %Y %I:%M %p",
        "%m-%d %H:%M",
    )
    for fmt in formats:
        try:
            parsed = datetime.strptime(normalized, fmt)
            if fmt == "%m-%d %H:%M":
                parsed = parsed.replace(year=current.year)
            return parsed.replace(tzinfo=SHANGHAI_TZ)
        except ValueError:
            continue

    relative = re.match(r"^(\d+)\s*(分钟|小时|天)前$", normalized)
    if relative:
        amount = int(relative.group(1))
        unit = relative.group(2)
        delta = {
            "分钟": timedelta(minutes=amount),
            "小时": timedelta(hours=amount),
            "天": timedelta(days=amount),
        }[unit]
        return current - delta

    time_match = re.search(r"(\d{1,2}):(\d{2})", normalized)
    if normalized.startswith("今天"):
        hour, minute = map(int, time_match.groups()) if time_match else (0, 0)
        return current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if normalized.startswith(("昨天", "昨日")):
        hour, minute = map(int, time_match.groups()) if time_match else (0, 0)
        base = current - timedelta(days=1)
        return base.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if normalized.startswith("前天"):
        base = current - timedelta(days=2)
        return base.replace(hour=0, minute=0, second=0, microsecond=0)

    return None
