"""LLM 연결 확인 (PLAN §1.1, 1일차 16시 항목).

backend/.env 의 LLM_BASE_URL·LLM_API_KEY·EXTRACT_MODEL·CHAT_MODEL·PLAN_MODEL 로
1) 일반 호출  2) 구조화 출력 json_schema / function_calling / json_mode 를 모델마다 확인한다.
키는 출력하지 않는다.

    cd backend
    .venv\\Scripts\\python scripts\\check_llm.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from pydantic import BaseModel, Field  # noqa: E402

from app.agents.llm import get_llm  # noqa: E402
from app.config import LLM_TASK_ENV, get_settings  # noqa: E402

NOTICE = """[가나다전자] 1차 면접 안내
안녕하세요, 박지원 님. 가나다전자 인사팀입니다.
1차 실무 면접 일정을 안내드립니다.
- 일시: 2026년 11월 24일(화) 오후 2시 ~ 3시
- 장소: 서울 강남구 테헤란로 212 멀티캠퍼스 역삼 12층
- 준비물: 신분증
복장은 자유입니다. 참석 여부를 회신 부탁드립니다."""


class Field_(BaseModel):
    value: str | None = Field(description="추출한 값. 원문에 없으면 null")
    source_quote: str | None = Field(description="값의 근거가 된 원문 문장. 없으면 null")


class MailCheck(BaseModel):
    """면접 안내 메일 분류 + 추출 (PLAN §1.1 축소판)."""
    category: Literal["interview_confirmed", "change_notice", "schedule_request",
                      "rejection_or_result", "ad_newsletter", "unknown"]
    company: Field_
    start_at: Field_ = Field(description="ISO 8601, Asia/Seoul. 예) 2026-11-24T14:00:00+09:00")
    end_at: Field_
    location: Field_
    items_to_bring: list[str]


PROMPT = ("다음 메일을 분류하고 면접 정보를 추출하세요. 원문에 없는 값은 null 로 두고 지어내지 마세요. "
          "필드마다 근거가 된 원문 문장을 그대로 source_quote 에 넣으세요.\n\n" + NOTICE)


def judge(out: MailCheck) -> list[str]:
    problems = []
    if out.category != "interview_confirmed":
        problems.append(f"category={out.category}")
    if not (out.start_at.value or "").startswith("2026-11-24T14:00"):
        problems.append(f"start_at={out.start_at.value}")
    if not (out.end_at.value or "").startswith("2026-11-24T15:00"):
        problems.append(f"end_at={out.end_at.value}")
    if "테헤란로 212" not in (out.location.value or ""):
        problems.append(f"location={out.location.value}")
    if out.start_at.source_quote and out.start_at.source_quote.strip() not in NOTICE:
        problems.append("start_at.source_quote 가 원문에 없음")
    return problems


def timed(fn):
    t0 = time.perf_counter()
    try:
        return fn(), None, time.perf_counter() - t0
    except Exception as e:  # noqa: BLE001 - 점검 스크립트
        msg = str(e).replace(get_settings().llm_api_key or "\0", "***")
        return None, f"{type(e).__name__}: {msg[:300]}", time.perf_counter() - t0


def main() -> None:
    s = get_settings()
    s.validate_llm()
    print(f"LLM_BASE_URL = {s.llm_base_url}")
    tasks_by_model: dict[str, list[str]] = {}
    for task in LLM_TASK_ENV:
        tasks_by_model.setdefault(s.model_for(task), []).append(task)

    summary = []
    for model, tasks in tasks_by_model.items():
        llm = get_llm(tasks[0])  # type: ignore[arg-type]
        print(f"\n=== {model} (작업: {', '.join(tasks)}) ===")

        res, err, sec = timed(lambda: llm.invoke("한 단어로만 답하세요: 대한민국의 수도는?"))
        if err:
            print(f"  [FAIL] 일반 호출 {sec:.1f}s  {err}")
            summary.append((model, "일반 호출", "FAIL"))
            continue
        usage = getattr(res, "usage_metadata", None) or {}
        print(f"  [PASS] 일반 호출 {sec:.1f}s  답={res.content!r}  토큰={usage.get('total_tokens')}")
        summary.append((model, "일반 호출", "PASS"))

        for method in ("json_schema", "function_calling", "json_mode"):
            kwargs = {"strict": True} if method == "json_schema" else {}
            prompt = PROMPT + ("\n\nJSON 으로만 답하세요. 키: " + ", ".join(MailCheck.model_fields)
                               if method == "json_mode" else "")
            out, err, sec = timed(lambda: llm.with_structured_output(MailCheck, method=method, **kwargs).invoke(prompt))
            if err:
                print(f"  [FAIL] 구조화 출력 {method:16} {sec:.1f}s  {err}")
                summary.append((model, method, "FAIL"))
                continue
            problems = judge(out)
            status = "PASS" if not problems else "WARN"
            print(f"  [{status}] 구조화 출력 {method:16} {sec:.1f}s  "
                  f"category={out.category} start={out.start_at.value} end={out.end_at.value}")
            print(f"         location={out.location.value!r}  items={out.items_to_bring}")
            print(f"         start_at.source_quote={out.start_at.source_quote!r}")
            if problems:
                print(f"         확인 필요: {problems}")
            summary.append((model, method, status))

    print("\n=== 요약 ===")
    for model, item, status in summary:
        print(f"  {status:4}  {model:14} {item}")


if __name__ == "__main__":
    main()
