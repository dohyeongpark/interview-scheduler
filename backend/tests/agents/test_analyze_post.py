"""변경 안내 매칭 (SPEC §2.6, S7) + 면접 저장소."""
from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.agents.main_graph import AgentContext, Nodes, build_graph, run_turn, turn_reset
from app.agents.nodes.analyze_post import analyze_post
from app.agents.nodes.respond import build_response, render_text
from app.db import connect, init_db
from app.events import EventBus, EventType, RunEmitter
from app.repositories import interviews as repo
from app.schemas.extract import InterviewFields

NOW = datetime.fromisoformat("2026-11-19T10:00:00+09:00")
S1 = {"company": "가나전자", "start_at": "2026-11-24T14:00:00+09:00", "end_at": "2026-11-24T15:00:00+09:00",
      "address": "서울 강남구 테헤란로 212", "lat": 37.5, "lng": 127.04, "source_quotes": {"start_at": "오후 2시"}}


@pytest.fixture
def db(tmp_path):
    return init_db(tmp_path / "t.db")


def add_plan(db, interview_id, outbound="NOT_BOOKED"):
    conn = connect(db)
    conn.execute("INSERT INTO travel_plans (interview_id, plan_date, kind, outbound_legs, outbound_depart_at, "
                 "outbound_arrive_at, booking_due_date, outbound_status, created_at, updated_at) "
                 "VALUES (?, '2026-11-24', 'SAME_DAY', '[]', '2026-11-24T09:56:00+09:00', '2026-11-24T12:40:00+09:00', "
                 "'2026-11-17', ?, 'x', 'x')", (interview_id, outbound))
    conn.commit()
    pid = conn.execute("SELECT max(id) FROM travel_plans").fetchone()[0]
    conn.close()
    return pid


def q(value=None, quote=None):
    return {"value": value, "source_quote": quote if quote is not None else value}


def fields(**kw):
    base = {k: q() for k in InterviewFields.model_fields}
    base.update(kw)
    return base


NOTICE_TEXT = "[가나전자] 면접 시간이 오후 4시로 변경되었습니다. 장소는 동일합니다."


def change_state(company="가나전자", f=None, **kw):
    f = f or fields(company=q(company) if company else q(), start_time=q("16:00", "오후 4시"))
    return {**turn_reset("변경 안내 왔어", NOTICE_TEXT), "intent": "PARSE_NOTICE", "notice_type": "CHANGE_NOTICE",
            "notice": {"notice_type": "CHANGE_NOTICE", "draft": {"company": company}, "changed_fields": ["start_time"],
                       "fields": f}, **kw}


def run_post(state, db):
    events = []
    bus = EventBus()
    bus.subscribe(events.append)
    ctx = AgentContext(emitter=RunEmitter(bus, "s_1"), extra={"db_path": db, "now": NOW})
    return analyze_post(state, SimpleNamespace(context=ctx)), events


# ---- 매칭 ----

def test_s7_company_match_builds_proposal(db):
    iid = repo.create_interview("s_1", S1, db_path=db)
    pid = add_plan(db, iid)
    upd, events = run_post(change_state(), db)
    p = upd["change_proposal"]
    assert p["interview_id"] == iid and p["matched_by"] == "company"
    assert p["changes"] == [{"field": "start_at", "label": "시작", "old": "2026-11-24T14:00:00+09:00",
                             "new": "2026-11-24T16:00:00+09:00", "quote": "오후 4시", "verified": True}]
    assert p["affects_route"] and p["plans"] == [pid] and p["booked_plans"] == []
    assert upd["respond_only"] is True and upd["missing"] == []
    assert repo.get_interview(iid, db)["start_at"] == S1["start_at"]      # 확인 전에는 DB 그대로
    assert [e.payload["decision"] for e in events if e.type is EventType.LLM_DECISION] == ["변경 대상"]


def test_thread_id_first(db):
    repo.create_interview("s_1", S1, db_path=db)
    iid = repo.create_interview("s_1", {**S1, "company": "다른회사"}, source="MAIL", thread_id="th1", db_path=db)
    upd, _ = run_post(change_state(notice_meta={"thread_id": "th1", "message_id": "m2"}), db)
    assert upd["change_proposal"]["interview_id"] == iid and upd["change_proposal"]["matched_by"] == "thread_id"


def test_company_name_normalized_and_past_ignored(db):
    repo.create_interview("s_1", {**S1, "company": "(주)가나 전자"}, db_path=db)
    repo.create_interview("s_1", {**S1, "start_at": "2026-11-01T10:00:00+09:00"}, db_path=db)   # 지난 면접
    upd, _ = run_post(change_state("주식회사 가나전자"), db)
    assert upd["change_proposal"]["company"] == "(주)가나 전자"


def test_no_target_asks_create(db):
    upd, events = run_post(change_state(), db)
    assert upd["missing"] == ["change_target_unknown"] and upd["change_proposal"] is None
    assert "새 면접으로 등록할까요" in render_text(build_response({**change_state(), **upd}, NOW.date()))


def test_two_targets_ask_which(db):
    a = repo.create_interview("s_1", S1, db_path=db)
    b = repo.create_interview("s_1", {**S1, "start_at": "2026-11-26T10:00:00+09:00"}, db_path=db)
    upd, _ = run_post(change_state(), db)
    assert upd["missing"] == ["change_target_ambiguous"] and [c["id"] for c in upd["change_candidates"]] == [a, b]
    text = render_text(build_response({**change_state(), **upd}, NOW.date()))
    assert "어느 면접인가요" in text and "1. 가나전자 · 11/24 14:00" in text and "2. 가나전자 · 11/26 10:00" in text


def test_no_company_uses_context_interview(db):
    iid = repo.create_interview("s_1", S1, db_path=db)
    upd, _ = run_post(change_state(company=None, interview={**S1, "id": iid}), db)
    assert upd["change_proposal"]["matched_by"] == "context"


def test_place_change_and_nothing_new(db):
    iid = repo.create_interview("s_1", S1, db_path=db)
    moved = fields(company=q("가나전자"), address=q("서울 중구 세종대로 110", "세종대로 110"))
    upd, _ = run_post(change_state(f=moved), db)
    assert [c["field"] for c in upd["change_proposal"]["changes"]] == ["address"]
    assert upd["change_proposal"]["changes"][0]["verified"] is False   # 원문에 '세종대로 110' 없음
    same = fields(company=q("가나전자"), start_time=q("14:00", "오후 2시"))
    upd, _ = run_post(change_state(f=same), db)
    assert upd["missing"] == ["change_nothing_new"]


def test_other_notices_pass_through(db):
    upd, _ = run_post({**turn_reset("x"), "notice_type": "CONFIRMED", "notice": {"fields": {}}}, db)
    assert upd == {}


def test_booked_plan_warned_in_proposal(db):
    iid = repo.create_interview("s_1", S1, db_path=db)
    pid = add_plan(db, iid, outbound="BOOKED")
    upd, _ = run_post(change_state(), db)
    assert upd["change_proposal"]["booked_plans"] == [pid]
    text = render_text(build_response({**change_state(), **upd}, NOW.date()))
    assert "가나전자 변경 안내입니다. 아래 내용으로 바꿀까요?" in text
    assert '- 시작: 11/24 14:00 → 11/24 16:00 (원문: "오후 4시")' in text
    assert "재검토 필요" in text and "승차권은 변경·취소가 필요합니다" in text


# ---- 확인 후 반영 (M4 PATCH 가 부름) ----

def test_apply_change_updates_history_and_plans(db):
    iid = repo.create_interview("s_1", S1, db_path=db)
    p1, p2 = add_plan(db, iid, outbound="BOOKED"), add_plan(db, iid)
    out = repo.apply_interview_change(iid, [{"field": "start_at", "old": S1["start_at"],
                                             "new": "2026-11-24T16:00:00+09:00", "quote": "오후 4시"}], "CHANGE_NOTICE", db)
    iv = out["interview"]
    assert iv["start_at"] == "2026-11-24T16:00:00+09:00" and iv["source_quotes"]["start_at"] == "오후 4시"
    assert iv["change_history"][-1]["changes"][0]["old"] == S1["start_at"]
    assert out["affected_plans"] == [{"id": p1, "booked": ["가는 편"]}, {"id": p2, "booked": []}]
    assert len(out["warnings"]) == 1 and "변경·취소가 필요" in out["warnings"][0]
    conn = connect(db)
    assert [r[0] for r in conn.execute("SELECT needs_review FROM travel_plans ORDER BY id")] == [1, 1]
    conn.close()


def test_apply_place_change_drops_coords_and_company_change_keeps_plans(db):
    iid = repo.create_interview("s_1", S1, db_path=db)
    pid = add_plan(db, iid)
    out = repo.apply_interview_change(iid, [{"field": "address", "old": S1["address"], "new": "세종대로 110"}], "x", db)
    assert out["interview"]["lat"] is None and out["affected_plans"][0]["id"] == pid
    iid2 = repo.create_interview("s_1", S1, db_path=db)
    add_plan(db, iid2)
    out = repo.apply_interview_change(iid2, [{"field": "company", "old": "가나전자", "new": "가나전자㈜"}], "x", db)
    assert out["affected_plans"] == []                                    # 일시·장소가 아니면 재검토 없음


def test_apply_change_errors(db):
    with pytest.raises(ValueError):
        repo.apply_interview_change(1, [{"field": "id", "new": 3}], "x", db)
    with pytest.raises(LookupError):
        repo.apply_interview_change(999, [{"field": "company", "new": "x"}], "x", db)


def test_create_interview_roundtrip(db):
    iid = repo.create_interview("s_1", {**S1, "items_to_bring": ["신분증"]}, db_path=db)
    iv = repo.get_interview(iid, db)
    assert iv["items_to_bring"] == ["신분증"] and iv["source_quotes"] == {"start_at": "오후 2시"}
    assert iv["status"] == "CONFIRMED" and iv["change_history"] == []


# ---- 그래프 연결 ----

def test_graph_change_notice_goes_to_respond_without_tools(db):
    iid = repo.create_interview("s_1", S1, db_path=db)
    calls = []

    def analyze_stub(state, runtime):
        calls.append("analyze")
        return {k: v for k, v in change_state().items() if k in ("intent", "notice_type", "notice")} | {"missing": []}

    def stub(name):
        def fn(state, runtime):
            calls.append(name)
            return {"answer": render_text(build_response(state, NOW.date()))} if name == "respond" else {}
        return fn

    graph = build_graph(Nodes(analyze_stub, stub("plan"), stub("execute"), stub("judge"), stub("respond"),
                              analyze_post=analyze_post))
    res = run_turn(graph, "s_1", "변경 안내 왔어", NOTICE_TEXT, extra={"db_path": db, "now": NOW})
    assert calls == ["analyze", "respond"]                                # S7: 확인 전 Tool 호출 없음
    assert "11/24 14:00 → 11/24 16:00" in res.answer
    assert res.state["change_proposal"]["interview_id"] == iid
