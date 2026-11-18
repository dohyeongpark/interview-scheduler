"""2. Google Calendar API 점검 — L1 list_schedule, L2 register_plan_to_calendar (확장 FR-23).

확인할 것
- 기본 캘린더 시간대, 앞으로 N일 일정 조회 → L1 출력 형식(종일 일정 구분 포함)
- (--write) 에이전트 표시(extendedProperties.private)를 단 테스트 일정 등록
  → 표시로 검색 → 시각 수정 → 삭제
  서비스 정책상 에이전트가 만든 일정만 수정·삭제하므로, 이 스크립트도 자기가 만든 일정만 건드린다.

실행: python check_calendar.py [--days 14] [--write] [--keep] [--reauth]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from common import Checker, SkipCheck, save_json, show
from google_auth import get_credentials

KST = timezone(timedelta(hours=9))
AGENT_TAG = ("agent", "interview-scheduler")


def to_l1(ev: dict) -> dict:
    start, end = ev.get("start", {}), ev.get("end", {})
    priv = ev.get("extendedProperties", {}).get("private", {})
    return {
        "title": ev.get("summary", "(제목 없음)"),
        "start_at": start.get("dateTime") or start.get("date"),
        "end_at": end.get("dateTime") or end.get("date"),
        "all_day": "date" in start,
        "created_by_agent": priv.get(AGENT_TAG[0]) == AGENT_TAG[1],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14, help="조회 기간 (오늘부터 N일)")
    ap.add_argument("--write", action="store_true", help="테스트 일정 등록·수정·삭제까지 점검")
    ap.add_argument("--keep", action="store_true", help="--write 때 만든 일정을 지우지 않음")
    ap.add_argument("--reauth", action="store_true")
    args = ap.parse_args()

    c = Checker("Google Calendar API")
    ctx: dict = {}

    def auth():
        creds = get_credentials(reauth=args.reauth)
        ctx["svc"] = build("calendar", "v3", credentials=creds, cache_discovery=False)
        # calendars.get 은 calendar.events scope 로 403 → events.list 응답의 timeZone 으로 확인
        res = ctx["svc"].events().list(calendarId="primary", maxResults=1).execute()
        show("primary timeZone", res.get("timeZone"))

    def list_events():
        if "svc" not in ctx:
            raise SkipCheck("인증 실패")
        now = datetime.now(KST)
        res = ctx["svc"].events().list(
            calendarId="primary",
            timeMin=now.isoformat(),
            timeMax=(now + timedelta(days=args.days)).isoformat(),
            singleEvents=True,      # 반복 일정을 개별 일정으로 펼침
            orderBy="startTime",
            maxResults=50,
        ).execute()
        save_json("calendar_list", res)
        events = [to_l1(e) for e in res.get("items", [])]
        save_json("calendar_l1_output", {"events": events})
        show("일정 수", len(events))
        for e in events[:10]:
            show("-", f"{e['start_at']} ~ {e['end_at']}  {'[종일] ' if e['all_day'] else ''}{e['title'][:40]}", 6)

    def insert():
        if not args.write:
            raise SkipCheck("--write 를 주면 실행")
        if "svc" not in ctx:
            raise SkipCheck("인증 실패")
        day = (datetime.now(KST) + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        body = {
            "summary": "[API 점검] 교통편 예매하기",
            "description": "interview-scheduler check_calendar.py 가 만든 테스트 일정입니다.",
            "start": {"dateTime": day.isoformat(), "timeZone": "Asia/Seoul"},
            "end": {"dateTime": (day + timedelta(minutes=30)).isoformat(), "timeZone": "Asia/Seoul"},
            "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 0}]},
            "extendedProperties": {"private": {AGENT_TAG[0]: AGENT_TAG[1], "kind": "booking_reminder", "smoke_test": "true"}},
        }
        ev = ctx["svc"].events().insert(calendarId="primary", body=body).execute()
        save_json("calendar_insert", ev)
        ctx["event_id"] = ev["id"]
        show("event id", ev["id"])
        show("htmlLink", ev.get("htmlLink"))

    def find_by_tag():
        if "event_id" not in ctx:
            raise SkipCheck("등록 안 함")
        res = ctx["svc"].events().list(
            calendarId="primary",
            privateExtendedProperty=f"{AGENT_TAG[0]}={AGENT_TAG[1]}",
            timeMin=datetime.now(KST).isoformat(),
            singleEvents=True,
        ).execute()
        ids = [e["id"] for e in res.get("items", [])]
        show("에이전트 표시 일정 수", len(ids))
        assert ctx["event_id"] in ids, "방금 만든 일정이 표시 검색에 나오지 않음"

    def patch():
        if "event_id" not in ctx:
            raise SkipCheck("등록 안 함")
        ev = ctx["svc"].events().get(calendarId="primary", eventId=ctx["event_id"]).execute()
        assert to_l1(ev)["created_by_agent"], "에이전트가 만든 일정이 아님 → 수정 금지"
        start = datetime.fromisoformat(ev["start"]["dateTime"]) + timedelta(hours=1)
        upd = ctx["svc"].events().patch(
            calendarId="primary",
            eventId=ctx["event_id"],
            body={
                "start": {"dateTime": start.isoformat(), "timeZone": "Asia/Seoul"},
                "end": {"dateTime": (start + timedelta(minutes=30)).isoformat(), "timeZone": "Asia/Seoul"},
            },
        ).execute()
        show("변경된 시작", upd["start"]["dateTime"])

    def delete():
        if "event_id" not in ctx:
            raise SkipCheck("등록 안 함")
        if args.keep:
            raise SkipCheck(f"--keep: 일정 {ctx['event_id']} 남겨 둠")
        ctx["svc"].events().delete(calendarId="primary", eventId=ctx["event_id"]).execute()
        show("삭제", ctx["event_id"])

    def not_found():
        if "svc" not in ctx:
            raise SkipCheck("인증 실패")
        try:
            ctx["svc"].events().get(calendarId="primary", eventId="nosuchevent0000").execute()
        except HttpError as e:
            show("HTTP 상태", e.resp.status)
            assert e.resp.status in (404, 400)
            print("    → NOT_FOUND 로 변환")
            return
        raise AssertionError("없는 일정인데 오류가 나지 않음")

    c.run("OAuth 인증 + 기본 캘린더 조회", auth)
    c.run(f"일정 조회 (L1, {args.days}일)", list_events)
    c.run("테스트 일정 등록 (L2)", insert)
    c.run("에이전트 표시로 일정 검색", find_by_tag)
    c.run("에이전트 일정 시각 수정 (면접 변경 대응)", patch)
    c.run("테스트 일정 삭제", delete)
    c.run("[기대 실패] 없는 일정 id → 404", not_found)
    c.summary()


if __name__ == "__main__":
    main()
