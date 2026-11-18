"""시각 유틸 (PLAN M2). 모든 시각은 Asia/Seoul aware datetime 으로 다룬다.

- at(day, "HH:MM")   : 시간표 시각 → datetime. 24시 이상('25:30')은 다음 날
- to_kst(value)      : ISO 문자열·datetime → Asia/Seoul. 시간대가 없으면 Asia/Seoul 로 본다
- iso(dt)            : Asia/Seoul ISO 8601 문자열 (초 단위)
- minutes(n)         : timedelta(minutes=n)
- overlaps(a, b)     : 반열린 구간 [start, end) 두 개가 겹치는가
- day_bounds(day)    : 그날 00:00 ~ 다음 날 00:00
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from app.config import TZ

__all__ = ["TZ", "at", "day_bounds", "iso", "minutes", "overlaps", "to_kst"]

_HHMM = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


def at(day: date, hhmm: str) -> datetime:
    """'HH:MM' + 날짜 → datetime(Asia/Seoul). 24시 이상(예: '25:30')은 다음 날 01:30."""
    m = _HHMM.match(hhmm or "")
    if not m:
        raise ValueError(f"시각 형식이 아닙니다: {hhmm!r} (HH:MM)")
    h, mi = int(m.group(1)), int(m.group(2))
    if mi >= 60 or h >= 48:
        raise ValueError(f"시각 범위를 벗어났습니다: {hhmm!r}")
    return datetime(day.year, day.month, day.day, tzinfo=TZ) + timedelta(hours=h, minutes=mi)


def to_kst(value: datetime | str) -> datetime:
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


def iso(dt: datetime) -> str:
    return to_kst(dt).isoformat(timespec="seconds")


def minutes(n: int | float) -> timedelta:
    return timedelta(minutes=n)


def overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    """[a_start, a_end) 와 [b_start, b_end) 가 겹치는가. 끝과 시작이 같으면 겹치지 않는다."""
    return to_kst(a_start) < to_kst(b_end) and to_kst(b_start) < to_kst(a_end)


def day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=TZ)
    return start, start + timedelta(days=1)
