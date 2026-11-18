import sqlite3

import pytest

from app.db import init_db, now_iso

TABLES = {"user_settings", "mail_records", "interviews", "travel_plans", "execution_logs", "cache_entries"}


def test_tables_created(db):
    names = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names


def test_default_settings_row(db):
    row = db.execute("SELECT * FROM user_settings WHERE id = 1").fetchone()
    assert row["arrival_buffer_min"] == 45
    assert row["transfer_buffer_min"] == 10
    assert row["google_status"] == "DISCONNECTED"


def test_init_is_idempotent(tmp_path):
    path = tmp_path / "again.db"
    init_db(path)
    init_db(path)


def _insert_log(db, seq=1):
    db.execute(
        "INSERT INTO execution_logs (session_id, run_id, seq, ts, type, node, payload) "
        "VALUES ('s_1', 'r_1', ?, ?, 'node_start', 'analyze', '{}')",
        (seq, now_iso()),
    )


def test_execution_logs_append_only(db):
    _insert_log(db)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE execution_logs SET node = 'plan'")
    db.execute("DELETE FROM execution_logs WHERE session_id = 's_1'")  # 세션 삭제는 허용 (FR-14)
    assert db.execute("SELECT COUNT(*) FROM execution_logs").fetchone()[0] == 0


def test_execution_logs_reject_unknown_type(db):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO execution_logs (session_id, run_id, seq, ts, type) VALUES ('s', 'r', 1, ?, 'oops')",
            (now_iso(),),
        )


def test_plan_requires_existing_interview(db):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO travel_plans (interview_id, plan_date, kind, outbound_legs, outbound_depart_at, "
            "outbound_arrive_at, booking_due_date, created_at, updated_at) "
            "VALUES (999, '2026-11-24', 'SAME_DAY', '[]', 'x', 'x', '2026-11-17', 'x', 'x')"
        )
