"""이동 계획 저장소 (SPEC §6.3 travel_plans, FR-15).

- create_plan_from_option: judge 노드가 만든 동선 안(route_options[] 항목) → 한 행
  outbound_legs / return_legs 는 L2(desired_events)가 읽는 [{mode, name, service_no, from, to, ...}] 목록
- 수정은 허용한 열만 (시각·예매 상태·숙소·재검토·캘린더 일정 ID). 계산 값(비용·예산)은 고치지 않는다
- 겹침: 같은 기간에 이동 구간이 겹치는 다른 계획 (judge_overlap 재사용, 저장은 막지 않음)
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.agents.judge_overlap import PlanOverlap, find_plan_overlaps, window_of_plan
from app.agents.timeutil import iso, to_kst
from app.config import get_settings
from app.db import connect, now_iso
from app.schemas.plan import InterviewSummary, TravelPlan

JSON_COLUMNS = ("outbound_legs", "return_legs", "calendar_event_ids")
BOOL_COLUMNS = ("over_budget", "needs_review")
BOOKING_DUE_DAYS = 7
EDITABLE = {"outbound_depart_at", "outbound_arrive_at", "return_depart_at", "return_arrive_at", "outbound_status",
            "return_status", "lodging_status", "lodging_name", "lodging_address", "check_in_date", "needs_review",
            "calendar_event_ids"}

SELECT = ("SELECT p.*, i.company AS i_company, i.start_at AS i_start_at, i.end_at AS i_end_at, "
          "i.location_name AS i_location_name, i.address AS i_address "
          "FROM travel_plans p JOIN interviews i ON i.id = p.interview_id")


def _path(db_path: Path | None) -> Path:
    return db_path or get_settings().db_path


def _to_plan(row: Any) -> TravelPlan:
    data = {k: row[k] for k in row.keys() if not k.startswith("i_")}
    for col in JSON_COLUMNS:
        if data[col] is not None:
            data[col] = json.loads(data[col])
    for col in BOOL_COLUMNS:
        data[col] = bool(data[col])
    data["interview"] = InterviewSummary(
        id=row["interview_id"], company=row["i_company"], start_at=row["i_start_at"], end_at=row["i_end_at"],
        location_name=row["i_location_name"], address=row["i_address"],
    )
    return TravelPlan(**data)


def get_plan(plan_id: int, db_path: Path | None = None) -> TravelPlan | None:
    conn = connect(_path(db_path))
    try:
        row = conn.execute(f"{SELECT} WHERE p.id = ?", (plan_id,)).fetchone()
    finally:
        conn.close()
    return _to_plan(row) if row else None


def list_plans(db_path: Path | None = None, *, on_or_after: date | None = None) -> list[TravelPlan]:
    sql, params = f"{SELECT}", []
    if on_or_after is not None:
        sql += " WHERE p.plan_date >= ?"
        params.append(on_or_after.isoformat())
    sql += " ORDER BY p.plan_date, p.outbound_depart_at, p.id"
    conn = connect(_path(db_path))
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    return [_to_plan(r) for r in rows]


# ---- 동선 안 → 행 ----

def _svc(s: dict[str, Any] | None) -> dict[str, Any]:
    return s or {}


def legs_from_option(option: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None]:
    """동선 안 → 가는 편·귀가편 구간 목록 (집 → 터미널 / 도시 간 편 / 터미널 → 목적지)."""
    d = option.get("detail") or {}
    if d.get("city"):   # 같은 도시 안 이동: 시내 구간 하나씩 (도시 간 편 없음)
        return d["city"]["outbound_legs"], d["city"].get("return_legs")
    ob = d.get("outbound") or {}
    s = _svc(ob.get("service"))
    frm, to = option.get("from_name") or "출발 터미널", option.get("to_name") or "도착 터미널"
    dest = "숙소(면접장 근처)" if option.get("kind") == "OVERNIGHT" else "면접장"
    outbound = [
        {"mode": "CITY", "name": "시내 이동", "from": "집", "to": frm, "duration_min": ob.get("access_min")},
        {"mode": option.get("mode"), "name": s.get("service_type"), "service_no": s.get("service_no"),
         "seat_class": s.get("seat_class"), "from": frm, "to": to, "depart_at": s.get("depart_at"),
         "arrive_at": s.get("arrive_at"), "fare_krw": s.get("fare_krw")},
        {"mode": "CITY", "name": "시내 이동", "from": to, "to": dest, "duration_min": ob.get("egress_min")},
    ]
    rc = (d.get("return_choice") or {}).get("recommended")
    if not rc:
        return outbound, None
    r = _svc(rc.get("service"))
    back = [
        {"mode": "CITY", "name": "시내 이동", "from": "면접장", "to": to, "duration_min": rc.get("back_access_min")},
        {"mode": option.get("mode"), "name": r.get("service_type"), "service_no": r.get("service_no"),
         "seat_class": r.get("seat_class"), "from": to, "to": frm, "depart_at": r.get("depart_at"),
         "arrive_at": r.get("arrive_at"), "fare_krw": r.get("fare_krw")},
        {"mode": "CITY", "name": "시내 이동", "from": frm, "to": "집", "duration_min": rc.get("back_egress_min")},
    ]
    return outbound, back


def _lodging_text(area: dict[str, Any] | None) -> str | None:
    if not area:
        return None
    return f"반경 {area.get('radius_m')}m 안 숙박 {area.get('count')}곳"


def create_plan_from_option(interview_id: int, option: dict[str, Any], db_path: Path | None = None) -> int:
    d = option.get("detail") or {}
    ob = d.get("outbound") or {}
    rc = (d.get("return_choice") or {}).get("recommended") or {}
    cost = d.get("cost") or {}
    budget = d.get("budget") or {}
    outbound_legs, return_legs = legs_from_option(option)
    conn = connect(_path(db_path))
    try:
        iv = conn.execute("SELECT start_at FROM interviews WHERE id = ?", (interview_id,)).fetchone()
        if iv is None:
            raise LookupError(f"면접이 없습니다: {interview_id}")
        if not iv["start_at"]:
            raise ValueError("면접 시작 시각이 없는 면접에는 계획을 저장할 수 없습니다")
        interview_day = to_kst(datetime.fromisoformat(iv["start_at"])).date()
        depart = to_kst(datetime.fromisoformat(ob["home_depart_at"]))
        now = now_iso()
        cur = conn.execute(
            "INSERT INTO travel_plans (interview_id, plan_date, kind, outbound_legs, outbound_depart_at, outbound_arrive_at,"
            " return_legs, return_depart_at, return_arrive_at, outbound_cost_krw, return_cost_krw, round_trip_cost_krw,"
            " lodging_cap_krw, lodging_area, over_budget, booking_due_date, lodging_status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (interview_id, depart.date().isoformat(), option["kind"], json.dumps(outbound_legs, ensure_ascii=False),
             ob["home_depart_at"], ob["venue_arrive_at"],
             json.dumps(return_legs, ensure_ascii=False) if return_legs else None,
             (rc.get("service") or {}).get("depart_at"), rc.get("home_arrive_at"),
             cost.get("outbound_krw"), cost.get("return_krw"), cost.get("round_trip_krw"),
             budget.get("lodging_cap_krw"), _lodging_text(d.get("lodging_area")),
             int(budget.get("status") == "OVER"), (interview_day - timedelta(days=BOOKING_DUE_DAYS)).isoformat(),
             "NOT_BOOKED" if option["kind"] == "OVERNIGHT" else None, now, now))
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def update_plan(plan_id: int, fields: dict[str, Any], db_path: Path | None = None) -> TravelPlan:
    bad = set(fields) - EDITABLE
    if bad:
        raise ValueError(f"수정할 수 없는 항목: {', '.join(sorted(bad))}")
    if not fields:
        plan = get_plan(plan_id, db_path)
        if plan is None:
            raise LookupError(f"계획이 없습니다: {plan_id}")
        return plan
    values = []
    for k, v in fields.items():
        if k == "calendar_event_ids":
            v = json.dumps(v) if v is not None else None
        elif k == "needs_review":
            v = int(bool(v))
        elif isinstance(v, datetime):
            v = iso(v)
        elif isinstance(v, date):
            v = v.isoformat()
        values.append(v)
    conn = connect(_path(db_path))
    try:
        n = conn.execute(f"UPDATE travel_plans SET {', '.join(f'{k} = ?' for k in fields)}, updated_at = ? WHERE id = ?",
                         (*values, now_iso(), plan_id)).rowcount
        conn.commit()
    finally:
        conn.close()
    if n == 0:
        raise LookupError(f"계획이 없습니다: {plan_id}")
    return get_plan(plan_id, db_path)  # type: ignore[return-value]


def delete_plan(plan_id: int, db_path: Path | None = None) -> bool:
    conn = connect(_path(db_path))
    try:
        n = conn.execute("DELETE FROM travel_plans WHERE id = ?", (plan_id,)).rowcount
        conn.commit()
    finally:
        conn.close()
    return n > 0


def overlaps_for(plan: TravelPlan, db_path: Path | None = None) -> list[PlanOverlap]:
    """이 계획과 이동 구간이 겹치는 다른 계획 (앞뒤 하루 범위에서 찾음, FR-15)."""
    me = window_of_plan(plan)
    if me is None:
        return []
    others = [w for p in list_plans(db_path, on_or_after=plan.plan_date - timedelta(days=1))
              if p.id != plan.id and (w := window_of_plan(p)) is not None]
    return find_plan_overlaps(me, others)
