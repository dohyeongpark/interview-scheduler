"""면접 저장소 (SPEC §2.6, §6.3). 변경 안내 매칭(analyze_post)과 확인 후 갱신(M4 PATCH)이 쓴다."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import TZ, get_settings
from app.db import connect, now_iso

JSON_COLUMNS = ("items_to_bring", "source_quotes", "change_history")
EDITABLE = ("company", "start_at", "end_at", "location_name", "address", "lat", "lng", "dress_code", "notes")
ROUTE_FIELDS = {"start_at", "end_at", "location_name", "address"}   # 바뀌면 연결 계획을 재검토
COMPANY_NOISE = re.compile(r"\(주\)|㈜|주식회사|\s+")


def _path(db_path: Path | None) -> Path:
    return db_path or get_settings().db_path


def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    for c in JSON_COLUMNS:
        if c in d and isinstance(d[c], str):
            d[c] = json.loads(d[c])
    return d


def normalize_company(name: str | None) -> str:
    return COMPANY_NOISE.sub("", name or "").lower()


def create_interview(session_id: str, draft: dict[str, Any], source: str = "PASTE", status: str = "CONFIRMED",
                     message_id: str | None = None, thread_id: str | None = None, db_path: Path | None = None) -> int:
    now = now_iso()
    conn = connect(_path(db_path))
    try:
        cur = conn.execute(
            "INSERT INTO interviews (session_id, source, message_id, thread_id, company, start_at, end_at, location_name,"
            " address, lat, lng, dress_code, items_to_bring, notes, source_quotes, status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (session_id, source, message_id, thread_id, draft.get("company"), draft.get("start_at"), draft.get("end_at"),
             draft.get("location_name"), draft.get("address"), draft.get("lat"), draft.get("lng"),
             draft.get("dress_code"), json.dumps(draft.get("items_to_bring") or [], ensure_ascii=False), draft.get("notes"),
             json.dumps(draft.get("source_quotes") or {}, ensure_ascii=False), status, now, now))
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def get_interview(interview_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    conn = connect(_path(db_path))
    try:
        r = conn.execute("SELECT * FROM interviews WHERE id = ?", (interview_id,)).fetchone()
    finally:
        conn.close()
    return _row(r) if r else None


def find_by_thread(thread_id: str, db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = connect(_path(db_path))
    try:
        rows = conn.execute("SELECT * FROM interviews WHERE thread_id = ? ORDER BY id", (thread_id,)).fetchall()
    finally:
        conn.close()
    return [_row(r) for r in rows]


def find_upcoming_by_company(company: str, now: datetime | None = None, db_path: Path | None = None
                             ) -> list[dict[str, Any]]:
    """회사명이 같고(공백·(주)·주식회사 무시) 면접 일시가 아직 지나지 않은 면접 [가정 SPEC §2.6]."""
    now = now or datetime.now(TZ)
    key = normalize_company(company)
    if not key:
        return []
    conn = connect(_path(db_path))
    try:
        rows = conn.execute("SELECT * FROM interviews WHERE start_at IS NOT NULL ORDER BY start_at").fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        d = _row(r)
        if normalize_company(d.get("company")) == key and datetime.fromisoformat(d["start_at"]) > now:
            out.append(d)
    return out


def plans_for_interview(interview_id: int, db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = connect(_path(db_path))
    try:
        rows = conn.execute("SELECT id, kind, plan_date, outbound_status, return_status, needs_review, calendar_event_ids "
                            "FROM travel_plans WHERE interview_id = ? ORDER BY id", (interview_id,)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def apply_interview_change(interview_id: int, changes: list[dict[str, Any]], source: str,
                           db_path: Path | None = None) -> dict[str, Any]:
    """사용자가 확인한 변경을 반영한다 (SPEC §2.6 ②~④).

    changes: [{field, old, new, quote}]. 일시·장소가 바뀌면 연결 계획에 needs_review=1.
    → {interview, affected_plans[{id, booked}], warnings[]}
    """
    fields = [c for c in changes if c.get("field") in EDITABLE]
    if not fields:
        raise ValueError("반영할 변경이 없습니다")
    now = now_iso()
    conn = connect(_path(db_path))
    try:
        row = conn.execute("SELECT * FROM interviews WHERE id = ?", (interview_id,)).fetchone()
        if row is None:
            raise LookupError(f"면접이 없습니다: {interview_id}")
        cur = _row(row)
        sets = {c["field"]: c["new"] for c in fields}
        if sets.keys() & {"address", "location_name"}:   # 장소가 바뀌면 좌표를 버림 (다시 찾음)
            sets.setdefault("lat", None)
            sets.setdefault("lng", None)
        quotes = dict(cur.get("source_quotes") or {})
        quotes.update({c["field"]: c["quote"] for c in fields if c.get("quote")})
        history = list(cur.get("change_history") or [])
        history.append({"at": now, "source": source,
                        "changes": [{k: c.get(k) for k in ("field", "old", "new", "quote")} for c in fields]})
        cols = ", ".join(f"{k} = ?" for k in sets)
        conn.execute(f"UPDATE interviews SET {cols}, source_quotes = ?, change_history = ?, updated_at = ? WHERE id = ?",
                     (*sets.values(), json.dumps(quotes, ensure_ascii=False), json.dumps(history, ensure_ascii=False),
                      now, interview_id))
        affected: list[dict[str, Any]] = []
        warnings: list[str] = []
        if ROUTE_FIELDS & sets.keys():
            plans = conn.execute("SELECT id, outbound_status, return_status FROM travel_plans WHERE interview_id = ?",
                                 (interview_id,)).fetchall()
            for p in plans:
                booked = [leg for leg, s in (("가는 편", p["outbound_status"]), ("귀가편", p["return_status"]))
                          if s == "BOOKED"]
                affected.append({"id": p["id"], "booked": booked})
                if booked:
                    warnings.append(f"계획 {p['id']}: 예매한 {'·'.join(booked)} 승차권은 변경·취소가 필요합니다 "
                                    "(예매 서비스에서 직접)")
            conn.execute("UPDATE travel_plans SET needs_review = 1, updated_at = ? WHERE interview_id = ?",
                         (now, interview_id))
        conn.commit()
    finally:
        conn.close()
    return {"interview": get_interview(interview_id, db_path), "affected_plans": affected, "warnings": warnings}


# ---- 대화 초안 저장·수정 (M4) ----

DRAFT_KEYS = ("company", "start_at", "end_at", "location_name", "address", "lat", "lng", "dress_code", "notes")


def list_interviews(session_id: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM interviews", []
    if session_id:
        sql += " WHERE session_id = ?"
        params.append(session_id)
    conn = connect(_path(db_path))
    try:
        rows = conn.execute(sql + " ORDER BY start_at IS NULL, start_at, id", params).fetchall()
    finally:
        conn.close()
    return [_row(r) for r in rows]


def upsert_draft(session_id: str, draft: dict[str, Any], interview_id: int | None = None, source: str = "PASTE",
                 db_path: Path | None = None) -> int:
    """대화 맥락의 면접 → DB. 확인(CONFIRMED)된 면접은 대화로 덮어쓰지 않는다 (변경은 변경 안내 확인으로만)."""
    if interview_id is not None:
        cur = get_interview(interview_id, db_path)
        if cur is not None:
            if cur["status"] == "CONFIRMED":
                return interview_id
            sets = {k: draft.get(k) for k in DRAFT_KEYS}
            conn = connect(_path(db_path))
            try:
                conn.execute(f"UPDATE interviews SET {', '.join(f'{k} = ?' for k in sets)}, items_to_bring = ?,"
                             " source_quotes = ?, updated_at = ? WHERE id = ?",
                             (*sets.values(), json.dumps(draft.get("items_to_bring") or [], ensure_ascii=False),
                              json.dumps(draft.get("source_quotes") or {}, ensure_ascii=False), now_iso(), interview_id))
                conn.commit()
            finally:
                conn.close()
            return interview_id
    return create_interview(session_id, draft, source="MAIL" if source == "MAIL" else "PASTE", status="DRAFT",
                            db_path=db_path)


def update_interview(interview_id: int, fields: dict[str, Any], confirm: bool, source: str = "USER_EDIT",
                     db_path: Path | None = None) -> dict[str, Any]:
    """PATCH /api/interviews/{id}: 사용자가 고친 값 반영 + confirm 이면 CONFIRMED.

    DRAFT 를 고치면 이력 없이 반영, CONFIRMED 를 고치면 apply_interview_change 로 이력·계획 재검토까지 처리한다.
    """
    cur = get_interview(interview_id, db_path)
    if cur is None:
        raise LookupError(f"면접이 없습니다: {interview_id}")
    bad = set(fields) - set(EDITABLE)
    if bad:
        raise ValueError(f"수정할 수 없는 항목: {', '.join(sorted(bad))}")
    changes = [{"field": k, "old": cur.get(k), "new": v, "quote": None} for k, v in fields.items() if cur.get(k) != v]
    result: dict[str, Any] = {"affected_plans": [], "warnings": []}
    if changes and cur["status"] == "CONFIRMED":
        result = apply_interview_change(interview_id, changes, source, db_path)
    elif changes:
        conn = connect(_path(db_path))
        try:
            cols = ", ".join(f"{c['field']} = ?" for c in changes)
            conn.execute(f"UPDATE interviews SET {cols}, updated_at = ? WHERE id = ?",
                         (*[c["new"] for c in changes], now_iso(), interview_id))
            conn.commit()
        finally:
            conn.close()
    if confirm and cur["status"] != "CONFIRMED":
        conn = connect(_path(db_path))
        try:
            conn.execute("UPDATE interviews SET status = 'CONFIRMED', updated_at = ? WHERE id = ?", (now_iso(), interview_id))
            conn.commit()
        finally:
            conn.close()
    return {"interview": get_interview(interview_id, db_path), "affected_plans": result["affected_plans"],
            "warnings": result["warnings"]}


def delete_interview(interview_id: int, db_path: Path | None = None) -> bool:
    conn = connect(_path(db_path))
    try:
        if conn.execute("SELECT 1 FROM travel_plans WHERE interview_id = ? LIMIT 1", (interview_id,)).fetchone():
            raise ValueError("연결된 이동 계획이 있어 삭제할 수 없습니다. 계획을 먼저 지워 주세요.")
        n = conn.execute("DELETE FROM interviews WHERE id = ?", (interview_id,)).rowcount
        conn.commit()
    finally:
        conn.close()
    return n > 0


# ---- 지난 면접 정리 [결정 2026-11-19] ----

def _ts(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v).astimezone(TZ) if v else None


def finished_at(interview: dict[str, Any], plans: list[dict[str, Any]]) -> datetime | None:
    """면접 관련 일정이 모두 끝나는 시각 = max(면접 종료(없으면 시작), 연결 계획의 귀가 도착·가는 편 도착).
    시작 시각이 없는 면접은 None (언제 끝나는지 몰라 지우지 않는다)."""
    start = _ts(interview.get("start_at"))
    if start is None:
        return None
    times = [_ts(interview.get("end_at")) or start]
    for p in plans:
        times += [t for t in (_ts(p.get("return_arrive_at")), _ts(p.get("outbound_arrive_at"))) if t]
    return max(times)


def purge_past_interviews(now: datetime | None = None, db_path: Path | None = None) -> list[int]:
    """일정이 모두 지난 면접과 그 이동 계획을 지운다 → 지운 면접 id.

    남기는 것: 실행 로그(세션 단위로 사용자가 지움), 캘린더 일정(사용자 캘린더 기록),
    메일 처리 기록(mail_records — 지우면 같은 메일을 다시 면접으로 만든다).
    """
    now = (now or datetime.now(TZ)).astimezone(TZ)
    conn = connect(_path(db_path))
    try:
        ivs = conn.execute("SELECT id, start_at, end_at FROM interviews WHERE start_at IS NOT NULL").fetchall()
        plans: dict[int, list[dict[str, Any]]] = {}
        for p in conn.execute("SELECT interview_id, outbound_arrive_at, return_arrive_at FROM travel_plans"):
            plans.setdefault(p["interview_id"], []).append(dict(p))
        gone = [r["id"] for r in ivs if (f := finished_at(dict(r), plans.get(r["id"], []))) is not None and f <= now]
        if gone:
            marks = ",".join("?" * len(gone))
            conn.execute(f"DELETE FROM travel_plans WHERE interview_id IN ({marks})", gone)
            conn.execute(f"DELETE FROM interviews WHERE id IN ({marks})", gone)
            conn.commit()
    finally:
        conn.close()
    return gone
