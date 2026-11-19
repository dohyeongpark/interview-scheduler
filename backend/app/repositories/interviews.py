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
        rows = conn.execute("SELECT id, kind, plan_date, outbound_status, return_status, needs_review "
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
