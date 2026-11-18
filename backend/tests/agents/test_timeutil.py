from datetime import date, datetime, timedelta, timezone

import pytest

from app.agents.timeutil import at, day_bounds, iso, minutes, overlaps, to_kst

D = date(2026, 11, 24)


def k(s: str) -> datetime:
    return datetime.fromisoformat(s + "+09:00")


@pytest.mark.parametrize(("hhmm", "expected"), [
    ("05:48", "2026-11-24T05:48"),
    ("7:05", "2026-11-24T07:05"),
    (" 23:59 ", "2026-11-24T23:59"),
    ("24:00", "2026-11-25T00:00"),
    ("25:30", "2026-11-25T01:30"),
])
def test_at(hhmm, expected):
    assert at(D, hhmm) == k(expected)


@pytest.mark.parametrize("bad", ["", "0530", "05:60", "48:00", "aa:bb", "05:3"])
def test_at_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        at(D, bad)


def test_to_kst():
    assert to_kst("2026-11-24T14:00:00") == k("2026-11-24T14:00")                 # 시간대 없음 → KST
    assert to_kst("2026-11-24T05:00:00Z") == k("2026-11-24T14:00")                # UTC → KST
    assert to_kst(datetime(2026, 11, 24, 5, tzinfo=timezone.utc)).utcoffset() == timedelta(hours=9)


def test_iso():
    assert iso(datetime(2026, 11, 24, 14, 0, 30, 123456)) == "2026-11-24T14:00:30+09:00"


def test_minutes():
    assert k("2026-11-24T13:15") == k("2026-11-24T14:00") - minutes(45)


@pytest.mark.parametrize(("a", "b", "expected"), [
    (("10:00", "12:00"), ("11:00", "13:00"), True),
    (("10:00", "12:00"), ("12:00", "13:00"), False),  # 끝과 시작이 같음
    (("10:00", "12:00"), ("08:00", "10:00"), False),
    (("10:00", "12:00"), ("10:30", "11:00"), True),   # 포함
    (("10:00", "12:00"), ("09:00", "13:00"), True),
])
def test_overlaps(a, b, expected):
    assert overlaps(at(D, a[0]), at(D, a[1]), at(D, b[0]), at(D, b[1])) is expected


def test_day_bounds():
    assert day_bounds(D) == (k("2026-11-24T00:00"), k("2026-11-25T00:00"))
