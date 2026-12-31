"""Deterministic simulated market clock utilities (Beijing time, UTC+8)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

BEIJING_TZ = timezone(timedelta(hours=8), name="CST")

# Initial classroom demo time: 2026-12-31 17:50:00 Beijing Time (UTC+8)
INITIAL_DEMO_ISO = "2026-12-31T17:50:00+08:00"
INITIAL_DEMO_EPOCH_S = int(datetime.fromisoformat(INITIAL_DEMO_ISO).timestamp())


def parse_beijing_time(value: str | int) -> int:
    """Parse an ISO-8601 timestamp (defaulting to UTC+8 if naive) or epoch seconds."""
    if isinstance(value, int):
        return value
    text = value.strip()
    if text.isdigit():
        return int(text)
    normalized = text.replace(" ", "T")
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BEIJING_TZ)
    return int(dt.timestamp())


def format_beijing_iso(epoch_s: int | None) -> str | None:
    if epoch_s is None:
        return None
    return datetime.fromtimestamp(epoch_s, tz=BEIJING_TZ).isoformat(timespec="seconds")


def format_beijing_display(epoch_s: int | None) -> str:
    if epoch_s is None:
        return "-"
    return datetime.fromtimestamp(epoch_s, tz=BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def format_beijing_short(epoch_s: int | None) -> str:
    if epoch_s is None:
        return "-"
    return datetime.fromtimestamp(epoch_s, tz=BEIJING_TZ).strftime("%m-%d %H:%M")


def format_duration_zh(seconds: int) -> str:
    if seconds <= 0:
        return "已到期"
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0 and minutes > 0:
        return f"{hours}小时{minutes}分"
    if hours > 0:
        return f"{hours}小时"
    if minutes > 0:
        return f"{minutes}分{secs}秒" if secs > 0 and minutes < 10 else f"{minutes}分"
    return f"{secs}秒"
