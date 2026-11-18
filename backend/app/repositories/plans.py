"""이동 계획 저장소. M1 은 조회만 (L2 용). 저장·수정·삭제는 M4 에서 추가한다."""
from __future__ import annotations

import json
from pathlib import Path

from app.config import get_settings
from app.db import connect
from app.schemas.plan import InterviewSummary, TravelPlan

JSON_COLUMNS = ("outbound_legs", "return_legs", "calendar_event_ids")
BOOL_COLUMNS = ("over_budget", "needs_review")


def get_plan(plan_id: int, db_path: Path | None = None) -> TravelPlan | None:
    conn = connect(db_path or get_settings().db_path)
    try:
        row = conn.execute(
            "SELECT p.*, i.company AS i_company, i.start_at AS i_start_at, i.end_at AS i_end_at, "
            "i.location_name AS i_location_name, i.address AS i_address "
            "FROM travel_plans p JOIN interviews i ON i.id = p.interview_id WHERE p.id = ?",
            (plan_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None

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
