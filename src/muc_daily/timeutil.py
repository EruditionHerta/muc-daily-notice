"""时间处理：门户接口的时间统一按北京时间（UTC+8）解析。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

CHINA_TZ = timezone(timedelta(hours=8))

_STRING_FORMATS: tuple[tuple[str, int], ...] = (
    ("%Y-%m-%d %H:%M:%S", 19),
    ("%Y-%m-%d %H:%M", 16),
    ("%Y-%m-%d", 10),
    ("%Y年%m月%d日 %H:%M:%S", 21),
    ("%Y年%m月%d日 %H:%M", 16),
    ("%Y年%m月%d日", 12),
)


def now_cn() -> datetime:
    return datetime.now(CHINA_TZ)


def parse_api_time(value: object) -> datetime | None:
    """解析接口字段 notice_release_time：毫秒时间戳或 'YYYY-MM-DD HH:MM[:SS]' 字符串。"""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
            ts = float(value)
            if ts > 1e11:  # 毫秒时间戳
                ts /= 1000
            return datetime.fromtimestamp(ts, tz=CHINA_TZ)
        if isinstance(value, str):
            text = value.strip().replace("T", " ").split(".")[0]
            for fmt, width in _STRING_FORMATS:
                try:
                    return datetime.strptime(text[:width], fmt).replace(tzinfo=CHINA_TZ)
                except ValueError:
                    continue
    except (ValueError, OverflowError, OSError):
        return None
    return None


def format_dt(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.astimezone(CHINA_TZ).strftime("%Y-%m-%d %H:%M")
