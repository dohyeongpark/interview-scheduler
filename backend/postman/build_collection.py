"""Postman 컬렉션·환경 파일을 만든다 (PLAN M4 완료 기준). 요청을 고칠 때는 이 파일을 고치고 다시 실행한다.

    cd backend
    .venv\\Scripts\\python postman\\build_collection.py
    postman collection run postman\\interview-scheduler.postman_collection.json ^
        -e postman\\local.postman_environment.json --timeout-request 180000

흐름: S1 동선 → 편도 전환 → 왕복 복귀 → 면접 확인 → 계획 저장·예매 완료 → 로그 조회 → 오류 경우 → 정리(계획·로그 삭제).
서버(uvicorn app.main:app)가 켜져 있어야 한다. live 모드면 LLM·ODsay·카카오를 실제로 부른다.
설정(PUT)은 검증 오류 요청만 보낸다 — 실제 집 주소·예산을 바꾸지 않는다. 키·토큰 값은 어디에도 넣지 않는다.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "면접 이동 플래너 API"
S1 = "11월 24일 오후 2시 서울 강남구 테헤란로 212 면접(15시 종료), 반월당역 출발, 왕복 예산 12만 원"

ERROR_SHAPE = """
pm.test("오류 형식 {error:{code,message}}", () => {
  const e = pm.response.json().error;
  pm.expect(e).to.be.an("object");
  pm.expect(e.code).to.be.a("string");
  pm.expect(e.message).to.be.a("string");
});"""

NO_SECRETS = """
pm.test("키·토큰 문자열 없음", () => {
  const t = pm.response.text();
  ["client_secret", "refresh_token", "Bearer ", "LLM_API_KEY"].forEach(s => pm.expect(t).to.not.include(s));
});"""


def status(code: int) -> str:
    return f'pm.test("HTTP {code}", () => pm.response.to.have.status({code}));'


def req(name: str, method: str, path: str, tests: str, body: dict | None = None, desc: str = "") -> dict:
    url = "{{base_url}}" + path
    raw_path, _, query = path.partition("?")
    item: dict = {
        "name": name,
        "event": [{"listen": "test", "script": {"type": "text/javascript", "exec": tests.strip().splitlines()}}],
        "request": {
            "method": method, "description": desc,
            "header": [{"key": "Content-Type", "value": "application/json"}] if body is not None else [],
            "url": {"raw": url, "host": ["{{base_url}}"], "path": [p for p in raw_path.split("/") if p],
                    **({"query": [{"key": k, "value": v} for k, v in (kv.split("=", 1) for kv in query.split("&"))]}
                       if query else {})},
        },
    }
    if body is not None:
        item["request"]["body"] = {"mode": "raw", "raw": json.dumps(body, ensure_ascii=False, indent=2),
                                   "options": {"raw": {"language": "json"}}}
    return item


def folder(name: str, items: list[dict], desc: str = "") -> dict:
    return {"name": name, "description": desc, "item": items}


ITEMS = [
    folder("0 상태", [
        req("서버 상태", "GET", "/api/health", f"""
{status(200)}
pm.test("status ok", () => pm.expect(pm.response.json().status).to.eql("ok"));"""),
    ]),
    folder("1 대화", [
        req("S1 동선 찾기", "POST", "/api/chat", f"""
{status(200)}
const b = pm.response.json();
pm.test("동선 안 답변", () => {{
  pm.expect(b.kind).to.eql("plan");
  pm.expect(b.route_options).to.be.an("array").that.is.not.empty;
  pm.expect(b.answer).to.be.a("string").and.not.empty;
}});
pm.test("6개 노드를 거침", () => pm.expect(b.steps.map(s => s.node)).to.include.members(
  ["analyze", "analyze_post", "plan", "execute", "judge", "respond"]));
pm.test("왕복 기본: 귀가편 있음", () => pm.expect(b.route_options[0].return.status).to.not.eql("NOT_NEEDED"));
pm.environment.set("session_id", b.session_id);
pm.environment.set("interview_id", b.interview_id);
pm.environment.set("option_id", b.route_options[0].option_id);
{NO_SECRETS}""", {"message": S1}, "SPEC §10.1 S1. session_id·interview_id·option_id 를 환경 변수에 저장"),
        req("편도로 바꾸기", "POST", "/api/chat", f"""
{status(200)}
const r = pm.response.json().route_options[0];
pm.test("귀가편 계산 안 함", () => pm.expect(r.return.status).to.eql("NOT_NEEDED"));
pm.test("비용은 가는 편만", () => pm.expect(r.cost.round_trip_krw).to.eql(r.cost.outbound_krw));
pm.test("예산 문구 편도", () => pm.expect(r.budget.message).to.include("편도"));""",
            {"session_id": "{{session_id}}", "message": "끝나고 서울에서 약속 있어서 가는 것만 알려줘"},
            "SPEC §10.1 S8. 같은 세션에서 편도로 전환 (LLM 이 편도 의사를 알아들어야 통과)"),
        req("왕복으로 되돌리기", "POST", "/api/chat", f"""
{status(200)}
const r = pm.response.json().route_options[0];
pm.test("귀가편 다시 있음", () => pm.expect(r.return.status).to.not.eql("NOT_NEEDED"));
pm.test("왕복 비용 > 가는 편", () => pm.expect(r.cost.round_trip_krw).to.be.above(r.cost.outbound_krw));
pm.environment.set("option_id", r.option_id);""",
            {"session_id": "{{session_id}}", "message": "역시 왕복으로 봐줘"}, "계획 저장에 쓸 option_id 를 다시 저장"),
    ]),
    folder("2 면접", [
        req("면접 상세", "GET", "/api/interviews/{{interview_id}}", f"""
{status(200)}
pm.test("S1 면접 시각", () => pm.expect(pm.response.json().start_at).to.eql("2026-11-24T14:00:00+09:00"));"""),
        req("면접 확인", "PATCH", "/api/interviews/{{interview_id}}", f"""
{status(200)}
pm.test("CONFIRMED", () => pm.expect(pm.response.json().interview.status).to.eql("CONFIRMED"));""",
            {"confirm": True, "session_id": "{{session_id}}"}),
    ]),
    folder("3 계획", [
        req("계획 저장", "POST", "/api/plans", f"""
{status(201)}
const p = pm.response.json().plan;
pm.test("왕복 계획", () => {{
  pm.expect(p.return_legs).to.be.an("array").that.is.not.empty;
  pm.expect(p.outbound_status).to.eql("NOT_BOOKED");
}});
pm.environment.set("plan_id", p.id);""",
            {"session_id": "{{session_id}}", "interview_id": "{{interview_id}}", "route_option_id": "{{option_id}}"}),
        req("계획 목록", "GET", "/api/plans", f"""
{status(200)}
pm.test("저장한 계획이 목록에 있음", () => pm.expect(pm.response.json().map(x => x.plan.id))
  .to.include(Number(pm.environment.get("plan_id"))));"""),
        req("가는 편 예매 완료", "PATCH", "/api/plans/{{plan_id}}", f"""
{status(200)}
pm.test("BOOKED", () => pm.expect(pm.response.json().plan.outbound_status).to.eql("BOOKED"));""",
            {"outbound_status": "BOOKED"}),
        req("계획 상세", "GET", "/api/plans/{{plan_id}}", f"""
{status(200)}
pm.test("예매 상태 저장됨", () => pm.expect(pm.response.json().plan.outbound_status).to.eql("BOOKED"));"""),
    ]),
    folder("4 로그", [
        req("세션 목록", "GET", "/api/logs", f"""
{status(200)}
pm.test("이번 세션이 있음", () => pm.expect(pm.response.json().map(s => s.session_id))
  .to.include(pm.environment.get("session_id")));"""),
        req("세션 이벤트", "GET", "/api/logs/{{session_id}}", f"""
{status(200)}
const b = pm.response.json();
pm.test("대화 3턴 = run 3개", () => pm.expect(b.runs).to.have.lengthOf(3));
pm.test("run 마다 발생 순서대로 (seq 는 run 안에서 1부터)", () => {{
  b.runs.forEach(run => {{
    const seq = b.events.filter(e => e.run_id === run).map(e => e.seq);
    pm.expect(seq).to.eql([...seq].sort((x, y) => x - y));
  }});
  pm.expect([...new Set(b.events.map(e => e.run_id))]).to.eql(b.runs);   // run 도 발생 순서대로
}});
pm.test("노드·도구 이벤트", () => pm.expect(b.events.map(e => e.type)).to.include.members(
  ["node_start", "node_end", "tool_call", "tool_result"]));
{NO_SECRETS}"""),
        req("로그는 수정할 수 없음", "PATCH", "/api/logs/{{session_id}}", f"""
{status(405)}
{ERROR_SHAPE}""", {}, "FR-14: 실행 로그 수정 API 없음"),
    ]),
    folder("5 설정·인증", [
        req("설정 조회", "GET", "/api/settings", f"""
{status(200)}
pm.test("settings 객체", () => pm.expect(pm.response.json().settings).to.have.property("arrival_buffer_min"));"""),
        req("설정 검증 오류 (저장 안 됨)", "PUT", "/api/settings", f"""
{status(422)}
pm.test("INVALID_INPUT", () => pm.expect(pm.response.json().error.code).to.eql("INVALID_INPUT"));
{ERROR_SHAPE}""", {"arrival_buffer_min": 90}, "도착 여유는 30~60분. 실제 설정을 바꾸지 않는 요청만 보낸다"),
        req("Google 연결 상태", "GET", "/api/auth/google/status", f"""
{status(200)}
pm.test("상태 값", () => pm.expect(pm.response.json().status).to.be.oneOf(["CONNECTED", "DISCONNECTED"]));
{NO_SECRETS}"""),
    ]),
    folder("6 오류 경우", [
        req("없는 동선 안 저장", "POST", "/api/plans", f"""
{status(404)}
pm.test("OPTION_NOT_FOUND", () => pm.expect(pm.response.json().error.code).to.eql("OPTION_NOT_FOUND"));
{ERROR_SHAPE}""", {"session_id": "{{session_id}}", "interview_id": "{{interview_id}}", "route_option_id": "NOPE"}),
        req("없는 면접", "GET", "/api/interviews/999999", f"""
{status(404)}
{ERROR_SHAPE}"""),
        req("형식이 틀린 대화 요청", "POST", "/api/chat", f"""
{status(422)}
{ERROR_SHAPE}""", {"unknown": 1}),
    ]),
    folder("7 정리", [
        req("계획 삭제", "DELETE", "/api/plans/{{plan_id}}", status(204)),
        req("삭제한 계획은 없음", "GET", "/api/plans/{{plan_id}}", f"""
{status(404)}
{ERROR_SHAPE}"""),
        req("세션 로그 삭제", "DELETE", "/api/logs/{{session_id}}", status(204)),
        req("삭제한 로그는 없음", "GET", "/api/logs/{{session_id}}", f"""
{status(404)}
{ERROR_SHAPE}"""),
    ], "면접 기록은 삭제 API 가 없어 남는다"),
]

COLLECTION = {
    "info": {"name": NAME, "description": __doc__,
             "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
    "item": ITEMS,
}
ENVIRONMENT = {
    "name": "local",
    "values": [{"key": "base_url", "value": "http://localhost:8000", "type": "default", "enabled": True},
               *({"key": k, "value": "", "type": "default", "enabled": True}
                 for k in ("session_id", "interview_id", "option_id", "plan_id"))],
}


def main() -> None:
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for name, data in (("interview-scheduler.postman_collection.json", COLLECTION),
                       ("local.postman_environment.json", ENVIRONMENT)):
        (HERE / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("만듦:", HERE / name)


if __name__ == "__main__":
    main()
