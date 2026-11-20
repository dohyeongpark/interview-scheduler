"""analyze 노드의 LLM 구조화 출력 스키마 (PLAN §1.1, SPEC §2.2, §5.1).

json_schema strict 모드에 맞춰 모든 필드를 필수로 두고, 값이 없으면 null 로 받는다 (기본값 없음).
- IntentOutput   : CHAT_MODEL — 의도·대화 속 면접 정보·출발지·제약 변경 (모든 발화의 첫 호출)
- NoticeOutput   : EXTRACT_MODEL — 안내 원문 분류 + 추출 (원문이 있을 때만)
필드마다 근거 원문(source_quote)을 받는다. 코드가 원문에 실제로 있는지 확인한다.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Intent = Literal["PARSE_NOTICE", "FETCH_MAIL", "PLAN_ROUTE", "ADJUST", "FACT_QUERY", "SAVE_PLAN", "SMALL_TALK"]

NoticeCategory = Literal["interview_confirmed", "change_notice", "schedule_request", "rejection_or_result",
                         "ad_newsletter", "unknown"]

# PLAN §1.1 분류 값 → SPEC §2.2 분류
NOTICE_TYPE = {
    "interview_confirmed": "CONFIRMED",
    "change_notice": "CHANGE_NOTICE",
    "schedule_request": "RESCHEDULE_REQUEST",
    "rejection_or_result": "RESULT_OR_OTHER",
    "ad_newsletter": "AD_NEWSLETTER",
    "unknown": "UNCERTAIN",
}


class Quoted(BaseModel):
    value: str | None = Field(description="추출한 값. 원문에 없으면 null. 지어내지 않는다")
    source_quote: str | None = Field(description="값의 근거가 된 원문 구절을 그대로 복사. 값이 null 이면 null")


class InterviewFields(BaseModel):
    company: Quoted = Field(description="회사명")
    date: Quoted = Field(description="면접 날짜 YYYY-MM-DD. 상대 날짜(내일, 다음 주 화요일)는 오늘 날짜 기준으로 계산")
    start_time: Quoted = Field(description="면접 시작 시각 HH:MM (24시간제)")
    end_time: Quoted = Field(description="면접 종료 시각 HH:MM. 원문에 없으면 null (소요 시간으로 추정하지 않음)")
    location_name: Quoted = Field(description="면접 장소 이름 (건물·회사·역 이름)")
    address: Quoted = Field(description="면접 장소 주소. 원문에 주소가 없으면 null")


class ConstraintUpdate(BaseModel):
    """이번 발화가 바꾸는 제약만 채운다. 언급하지 않은 항목은 null."""
    arrival_buffer_min: int | None = Field(description="면접 시작 몇 분 전까지 도착하고 싶은지 (30~60)")
    earliest_departure: str | None = Field(description="집에서 이 시각 이후에 출발 HH:MM")
    max_transfers: int | None = Field(description="최대 환승 횟수")
    budget_krw: int | None = Field(description="왕복 교통 예산(원). '12만 원' → 120000")
    allow_overnight: bool | None = Field(description="전날 이동·숙박 허용 여부. '당일만', '전날 가긴 싫어' → false")
    preferred_mode: Literal["TRAIN", "BUS"] | None = Field(description="선호 수단. 열차/KTX → TRAIN, 버스 → BUS")
    prefer_cheap: bool | None = Field(description="싼 편을 우선해 달라고 했는지")
    trip_type: Literal["ROUND", "ONE_WAY"] | None = Field(description=(
        "왕복/편도. 기본은 왕복이라 말하지 않으면 null. '편도로', '돌아오는 건 알아서 할게', '끝나고 서울에서 약속 있어', "
        "'가는 것만 알려줘' → ONE_WAY / '왕복으로', '귀가편도 봐줘' → ROUND"))
    clear: list[Literal["arrival_buffer_min", "earliest_departure", "max_transfers", "budget_krw",
                        "allow_overnight", "preferred_mode", "prefer_cheap", "trip_type"]] = Field(
        description="사용자가 없애 달라고 한 제약 (예: '예산은 상관없어' → budget_krw). 없으면 빈 목록")


class IntentOutput(BaseModel):
    intent: Intent = Field(description=(
        "PARSE_NOTICE: 면접 안내 원문(메일·문자)을 붙여넣음 / FETCH_MAIL: 메일함 확인 요청 / "
        "PLAN_ROUTE: 면접 장소까지 가는 방법·동선 질문 / ADJUST: 이미 받은 동선의 조건 변경 / "
        "FACT_QUERY: 소요 시간 등 사실 질문 / "
        "SAVE_PLAN: 직전에 추천받은 동선 안을 계획으로 저장하거나 캘린더에 등록·반영해 달라는 요청 "
        "(예: '추천안으로 저장해줘', '이걸로 일정 저장하고 캘린더에 넣어줘', '저렴한 안으로 저장해줘') / "
        "SMALL_TALK: 인사·사용법 등 그 밖의 대화"))
    reason: str = Field(description="이 의도로 판단한 이유 한 문장")
    interview: InterviewFields = Field(description="발화에 직접 적힌 면접 정보 (안내 원문이 아닌 대화 속 정보)")
    origin: Quoted = Field(description="출발지(= 귀가지). '대구 출발', '반월당역에서' 처럼 말한 경우만")
    constraints: ConstraintUpdate


class NoticeOutput(BaseModel):
    category: NoticeCategory = Field(description=(
        "interview_confirmed: 면접 일정 확정 안내 / change_notice: 이미 안내한 면접의 일시·장소 변경 / "
        "schedule_request: 가능한 일정을 묻는 조율 요청 / rejection_or_result: 합격·불합격 등 결과 / "
        "ad_newsletter: 광고·뉴스레터 / unknown: 판단 불가"))
    reason: str = Field(description="분류 근거 한 문장")
    interview: InterviewFields
    changed_fields: list[Literal["company", "date", "start_time", "end_time", "location_name", "address"]] = Field(
        description="change_notice 일 때 바뀐 항목. 그 밖에는 빈 목록")
    dress_code: Quoted
    items_to_bring: list[str] = Field(description="준비물 목록. 없으면 빈 목록")
    notes: Quoted = Field(description="그 밖에 면접 당일 알아야 할 안내 (한두 문장)")


# ---- 면접 메일 가려내기 (mail_filter.py): 애매한 메일만 LLM 한 번으로 분류 ----
MailCategory = Literal["interview_confirmed", "change_notice", "schedule_request", "rejection_or_result",
                       "ad_newsletter", "unrelated"]


class MailVerdict(BaseModel):
    index: int = Field(description="입력 메일 번호 그대로")
    category: MailCategory = Field(description="면접 안내 / 일정 변경 / 일정 조율 / 결과·기타 전형 / 광고·채용공고 / 관계없음")
    reason: str = Field(description="판단 이유 한 문장 (40자 이내). 메일에 없는 내용을 지어내지 않는다")


class MailBatchOutput(BaseModel):
    verdicts: list[MailVerdict] = Field(description="입력한 모든 메일에 하나씩")
