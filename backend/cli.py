"""CLI 실행기 (PLAN M3).

    python cli.py "11월 24일 오후 2시 테헤란로 212 면접, 반월당역 출발, 왕복 예산 12만 원"
    python cli.py --notice notice.txt "이 메일 봐줘"          # 안내 원문 파일
    python cli.py -i                                          # 대화 모드 (같은 세션으로 이어서)
    python cli.py --mode replay --trace "..."                # 녹화 응답만 사용, 이벤트 흐름 출력
    python cli.py --no-log "..."                             # 로깅 Agent 를 붙이지 않음 (FR-12 확인)

TOOL_MODE(live|record|replay)는 --mode 로 바꿀 수 있다. LLM 은 모드와 상관없이 GMS/OpenAI 를 부른다.
실행 기록은 DB_PATH 의 execution_logs 에 세션 ID 로 남는다 (--no-log 면 남기지 않음).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="면접 이동 플래너 CLI")
    p.add_argument("message", nargs="?", help="사용자 발화")
    p.add_argument("--notice", type=Path, help="면접 안내 원문 파일 (UTF-8)")
    p.add_argument("--session", help="세션 ID (생략하면 새로 만듦)")
    p.add_argument("-i", "--interactive", action="store_true", help="대화 모드")
    p.add_argument("--mode", choices=["live", "record", "replay"], help="TOOL_MODE 덮어쓰기")
    p.add_argument("--no-log", action="store_true", help="로깅 Agent 를 붙이지 않음")
    p.add_argument("--trace", action="store_true", help="이벤트 흐름 출력")
    p.add_argument("--json", action="store_true", help="response 구조를 JSON 으로 출력")
    return p.parse_args(argv)


def summarize(events: list[Any]) -> dict[str, Any]:
    nodes = [e.node for e in events if e.type.value == "node_start"]
    results = [e.payload for e in events if e.type.value == "tool_result"]
    return {
        "nodes": nodes,
        "tool_calls": len(results),
        "tool_cached": sum(1 for r in results if r.get("cached")),
        "tool_failed": dict(Counter(r.get("error_code") for r in results if not r.get("ok"))),
        "replans": [e.payload for e in events if e.type.value == "replan"],
        "decisions": [(e.node, e.payload.get("decision"), e.payload.get("reason")) for e in events
                      if e.type.value == "llm_decision"],
        "errors": [e.payload for e in events if e.type.value == "error"],
    }


def print_turn(res: Any, events: list[Any], args: argparse.Namespace, db_path: Path, logged: bool) -> None:
    print(res.answer)
    print()
    s = summarize(events)
    print(f"── 흐름: {' → '.join(s['nodes'])}")
    failed = ", ".join(f"{k} {v}" for k, v in s["tool_failed"].items())
    print(f"── Tool 호출 {s['tool_calls']}건 (캐시·재사용 {s['tool_cached']}건{', 실패 ' + failed if failed else ''})")
    for r in s["replans"]:
        print(f"── 재계획 {r['count']}회: {r['strategy']}  (사유: {'; '.join(r['trigger'])[:120]})")
    if args.trace:
        for node, decision, reason in s["decisions"]:
            print(f"   [{node}] {decision}: {reason}")
        for e in s["errors"]:
            print(f"   [error] {e}")
    if args.json:
        print(json.dumps(res.state.get("response"), ensure_ascii=False, indent=2, default=str))
    where = f"{db_path} (session_id={res.session_id}, run_id={res.run_id})" if logged else "남기지 않음 (--no-log)"
    print(f"── 실행 기록: {where}")


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows 콘솔 기본 cp949
    args = parse_args(argv)
    if args.mode:
        os.environ["TOOL_MODE"] = args.mode

    from app.agents.agent import build_agent
    from app.config import ConfigError, get_settings
    from app.db import init_db
    from app.events import new_session_id

    settings = get_settings()
    try:
        settings.validate_llm()
    except ConfigError as e:
        print(f"설정 오류: {e}")
        return 2
    init_db(settings.db_path)
    agent = build_agent(settings, with_logging=not args.no_log)
    events: list[Any] = []
    agent.bus.subscribe(events.append)
    session = args.session or new_session_id()
    notice = args.notice.read_text(encoding="utf-8") if args.notice else None
    print(f"[TOOL_MODE={settings.tool_mode.value} · 세션 {session}]")

    def one(text: str, notice_text: str | None) -> None:
        events.clear()
        res = agent.turn(session, text, notice_text)
        print_turn(res, events, args, settings.db_path, logged=not args.no_log)

    if args.message:
        one(args.message, notice)
        notice = None
    elif not args.interactive:
        print("발화를 넣거나 -i 로 대화 모드를 켜세요. (python cli.py -h)")
        return 1
    if args.interactive:
        print("대화 모드: 빈 줄이나 'exit' 로 끝냅니다.")
        while True:
            try:
                text = input("\n> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not text or text.lower() in ("exit", "quit"):
                break
            one(text, notice)
            notice = None
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
