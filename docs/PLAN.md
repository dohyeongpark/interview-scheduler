# 면접 이동 플래너 — MVP 개발 계획

- 상태: v1 (2026-11-18)
- 기준: [SPEC.md](../SPEC.md) v2.1, [API 점검 결과](../scripts/api_check/README.md) (2026-11-18 완료)
- 일정 **[가정]**: 1일차 2026-11-18(수) 오후 ~ 3일차 2026-11-20(금). 3일차 오후는 산출물·시연 준비

---

## 1. MVP 범위

| 포함 (필수 FR-01~FR-19, NFR-01~NFR-07) | 제외 |
| --- | --- |
| T1~T6 Tool + 레지스트리 + 응답 캐시 | 확장 FR-20~FR-22 (§5 여유 시간이 있을 때만) |
| **캘린더 Tool L1·L2 구현까지** (FR-23 일부, 2026-11-18 결정) | 캘린더의 Agent 연결: 레지스트리 등록, `judge` 일정 충돌 반영, 예매 상태 변경·면접 변경 시 일정 연동 → **[미정]** §5에서 결정 |
| LangGraph 그래프 analyze → plan → execute → judge → respond, 재계획 3회 | SPEC §9 범위 밖 항목 전부 |
| §5.2 판단 계산식(왕복 비용, 숙박비 상한, 귀가편) | 비동기(`httpx`), SQLAlchemy |
| `EventBus` + 로깅 서브 Agent + 실행 로그 조회·삭제 | 대화 맥락의 재시작 후 유지(`InMemorySaver`로 충분) |
| 이동 계획·면접 CRUD, 면접 변경 안내 처리(§2.6) | |
| FastAPI 서버 + 화면 4개(대화, 계획 관리, 실행 로그, 설정) + SSE 진행 표시 | |
| 시나리오 S1~S7 검증 기록 | |

**미정 사항 기본값** (SPEC §12 — 바꾸려면 1일차 안에 결정)

| 항목 | 기본값 | 이유 |
| --- | --- | --- |
| 프론트엔드 | **Vue 3 + `fetch`** (빌드 없음, Vue 전역 빌드를 `frontend/vendor/`에 고정, FastAPI가 정적 파일 서빙) **[변경 2026-11-19]** | 상태가 많은 대화·계획 화면을 데이터만 바꿔 갱신, 동선 안 카드 재사용. 빌드·CORS 설정 시간은 여전히 없음 |
| LLM 모델 | **[결정]** 작업별 3개 환경 변수 → §1.1 | — |
| Google OAuth 게시 상태 | Testing | 3일 프로젝트에는 7일 만료로 충분 |
| 도착 여유 시간 조정 범위 | 30~60분 | SPEC 가정 그대로 |
| 붙여넣기 변경 안내 매칭 | 회사명 대조 + 후보 2개 이상이면 되묻기 | SPEC §2.6 그대로 |

### 1.1 LLM 모델 설정 [결정]

**작업별 모델**

| 작업 | 환경 변수 | 기본 모델 | 쓰는 노드 | 비고 |
| --- | --- | --- | --- | --- |
| 메일 분류 + 면접 정보 추출 | `EXTRACT_MODEL` | `gpt-6.1-sol` | `analyze` (의도가 `PARSE_NOTICE`·`FETCH_MAIL`일 때) | 오추출이 치명적이라 정확도 우선. 후보 메일 본문 전체를 입력 |
| 의도 분류, 자연어 조정 → 제약 변환 | `CHAT_MODEL` | `gpt-6-luna` | `analyze` (모든 발화의 첫 호출) | 대화 중에 호출되므로 응답 속도 우선 |
| 작업 계획·재계획, 동선 안 선택·설명 | `PLAN_MODEL` | `gpt-6-luna` | `plan`, `respond` | 결과가 부족하면 `gpt-6.1-sol`로 교체 |

- `analyze`는 LLM을 최대 두 번 부릅니다. 먼저 `CHAT_MODEL`이 의도·제약을 판정하고, 안내 원문이나 메일이 있을 때만 `EXTRACT_MODEL`이 분류·추출을 합니다.
- 모델 이름은 코드에 하드코딩하지 않고 위 환경 변수로만 읽습니다.
- **GMS 확인 결과 (2026-11-18)**: 두 모델 모두 일반 호출과 구조화 출력(`json_schema`, `function_calling`)이 동작합니다. `temperature`는 기본값(1)만 받으므로 지정하지 않습니다(0이면 400). 모델 목록 조회(`/models`)는 GMS가 지원하지 않습니다.
- 엔드포인트와 키도 `LLM_BASE_URL`, `LLM_API_KEY`로 분리합니다. 개발 중에는 SSAFY GMS, 최종 제출 때는 OpenAI API를 씁니다. SPEC §8.2의 `OPENAI_BASE_URL`·`OPENAI_API_KEY`는 이 이름으로 바꿉니다.

**구조화 출력 규칙**
- 추출과 제약 변환은 JSON 스키마를 강제하는 구조화 출력(Structured Outputs)으로 받습니다.
- 스키마에 맞지 않으면 1회 재시도하고, 그래도 안 맞으면 사용자 확인으로 넘깁니다. 재시도는 `llm_decision` 이벤트에 남깁니다.
- 추출 결과에는 필드마다 근거가 된 원문 문장(`source_quote`)을 함께 받습니다. 확인 화면에서 원문 인용으로 표시합니다.

**메일 분류 값** (SPEC §2.2 분류와의 대응)

| 분류 값 | SPEC §2.2 | 처리 |
| --- | --- | --- |
| `interview_confirmed` | `CONFIRMED` | **같은 호출에서** 장소·시간·준비물 추출 → `Interview` 초안 → 사용자 확인 |
| `change_notice` **[유지]** | `CHANGE_NOTICE` | 기존 `Interview` 매칭·갱신(SPEC §2.6). 바뀐 필드만 같은 호출에서 추출 |
| `schedule_request` | `RESCHEDULE_REQUEST` | MVP에서는 사용자에게 알리기만 함 |
| `rejection_or_result` | `RESULT_OR_OTHER` | 무시 |
| `ad_newsletter` | `AD_NEWSLETTER` | 무시 |
| `unknown` | `UNCERTAIN` | 버리지 않고 "면접 안내인가요?" 질문 |

> 받은 설정의 분류 값에는 변경 안내가 없습니다. 하지만 SPEC v2.1에서 변경 안내는 기존 `Interview`를 갱신하기로 결정했고 시나리오 S7이 이 분류에 의존하므로, `change_notice`를 남겨 두었습니다.

---

## 2. API 점검에서 확인한 사실 → 설계 반영

SPEC §4.3을 구현하기 전에 아래를 반영합니다. 3일차 문서 정리 때 SPEC에도 옮깁니다.

| # | 확인한 사실 | 반영 |
| --- | --- | --- |
| A | ODsay는 **Flex(건당 25원, VAT 별도, 후불)로 전환함**(2026-11-18). 하루 한도는 없지만 R1 한 번에 T1 1 + T2 4(열차·버스 × 왕복) + T4 4 ≈ 9건(약 225원) | 개발 중에는 실제 호출 + 응답 캐시. 테스트는 결과가 매번 같도록 **픽스처 재생 모드**(§3.1)를 씀. 호출 건수는 `tool_result` 이벤트로 셈 |
| B | T1(`searchPubTransPathT`)이 대구→강남에 **후보 18개**를 줌(동대구→수서/서울/광명, 서대구·동대구 고속터미널, 항공 복합 등) | T1 정규화에서 `(mode, from_terminal, to_terminal)`로 중복 제거 후 **수단별 상위 2쌍**만 남김. 항공(`trafficType 7`)·복합(`pathType 20`)은 MVP에서 제외 사유로 기록 |
| C | 열차 운행정보(`trainServiceTime`)는 **날짜 입력이 없음**. `runDay`와 `generalFare{weekday,weekend,holiday}`로 옴. 요금이 문자열 | T2가 면접 날짜의 요일로 `runDay` 필터 + 요금 선택, `meta.basis = "정적 시간표, 평일 요금"`. 공휴일 판정은 **[가정]** 하지 않고 평일/주말만 |
| D | 버스(`searchInterBusSchedule`)는 **도착 시각이 없고 `wasteTime`(분)만** 있음. 데이터는 **금요일 기준**, `lastTime`이 `25:30`처럼 24시를 넘음 | `arrive_at = depart_at + wasteTime`을 Tool 안에서 계산하고 `meta.basis = "금요일 기준 시간표"`. `HH:MM` 파서는 24시 이상을 다음 날로 처리 |
| E | 버스 `busClass`가 숫자 코드(1·2·3), 등급별 요금이 다름 | `BUS_CLASS` 매핑은 점검 스크립트 것을 옮김. 저가형 안(`BUDGET`)은 같은 시각대 최저 요금 등급 |
| F | ODsay 키 오류가 `code 500` + `[ApiKeyAuthFailed]` 메시지로 옴 | 실패 코드 변환은 코드 + 메시지로 판정 (점검 README §3-4 표 그대로) |
| G | 카카오 좌표가 문자열, 장소명은 주소 검색 0건 → 키워드 검색 필요 | T3: 주소 검색 → 0건이면 키워드 검색 → `float` 변환. 여러 건이면 `AMBIGUOUS` |
| H | 카카오 숙박(AD5) 결과에 가격 없음, 한 번에 15건·반경 20km 한도 | T5 입력 검증에 한도 반영, `samples`는 최대 5건 |
| I | Gmail·Calendar OAuth(Desktop, Testing) 동작, `token.json` 공유 가능 | MVP는 Desktop 흐름 토큰을 백엔드가 읽음. 웹 콜백(`/api/auth/google/*`)은 M5에서 붙이고 막히면 "토큰 파일 재생성 안내"로 대체 |

---

## 3. 개발 원칙

### 3.1 픽스처 재생 (테스트 재현성·비용)

ODsay를 Flex로 바꿔서 하루 한도는 없어졌습니다. 그래도 정적 시간표 응답은 바뀔 수 있고 호출마다 요금이 들므로, 자동 테스트는 녹화한 응답으로 돌립니다.

```
TOOL_MODE=live     # 개발·시연 기본. 실호출 + 응답 캐시(24시간)
TOOL_MODE=record   # 실호출 후 픽스처로 저장 (캐시 계층과 같은 키 규칙)
TOOL_MODE=replay   # pytest 기본. tests/fixtures/<api>/<요청 해시>.json 을 읽음. 없으면 NO_RESULT 가 아니라 FIXTURE_MISSING 로 실패
```

- 픽스처는 `scripts/api_check/out/`의 원본 JSON에서 시작합니다. 개인 메일·일정이 든 Gmail·Calendar 응답은 **가명 처리한 샘플만** 커밋합니다.
- 캐시 키 규칙(SPEC §8.2: 좌표 소수점 넷째 자리 반올림)과 픽스처 키 규칙을 같게 해서 재생과 캐시가 한 함수를 씁니다.
- S1~S3는 `scripts/record_fixtures.py s1` 묶음 하나로 재생합니다. 시간표 API가 날짜·시각을 받지 않아 세 시나리오가 같은 요청을 보내기 때문입니다(2026-11-18 녹화, ODsay 17건).

### 3.2 판단 로직은 테스트 먼저

`judge_rules.py`(§5.2 계산식)는 LLM·API와 무관한 순수 함수라 가장 먼저, 가장 촘촘하게 테스트합니다. 재계획·예산·귀가편 버그가 대부분 여기서 납니다.

### 3.3 세로로 먼저 관통

UI·API보다 **CLI로 R1이 끝까지 도는 것**을 먼저 만듭니다(M3 완료 기준). 그 뒤에 FastAPI·화면을 얹습니다.

---

## 4. 마일스톤

각 마일스톤의 "완료 기준"을 만족해야 다음으로 넘어갑니다.

### M0. 뼈대 — 1일차 13:30~14:30

| 작업 | 파일 |
| --- | --- |
| `backend/` 디렉터리 구조(SPEC §8.3), `pyproject.toml` 또는 `requirements.txt`, `.env.example` | `backend/` |
| 설정 로더(`python-dotenv`, `TOOL_MODE`, `LLM_BASE_URL`, `LLM_API_KEY`, `EXTRACT_MODEL`, `CHAT_MODEL`, `PLAN_MODEL`). 모델 변수가 비면 시작할 때 오류 | `app/config.py`, `backend/.env.example` |
| LLM 클라이언트 팩토리: `get_llm("extract" \| "chat" \| "plan")` → `ChatOpenAI(base_url, api_key, model)` | `app/agents/llm.py` |
| SQLite 스키마(SPEC §6.3 중 `anomaly_reports` 제외) + 초기화 | `app/db.py`, `app/schema.sql` |
| Pydantic 공통 모델: `ToolResult{ok,data,meta,error}`, `ErrorCode` enum | `app/schemas/tool.py` |
| `pytest` 설정, 픽스처 폴더 | `tests/` |

완료 기준: `pytest`가 빈 테스트로 통과, DB 파일 생성

### M1. Tool 계층 (FR-01~FR-04, FR-23 Tool) — 1일차 14:30~20:00

| 작업 | 파일 | 비고 |
| --- | --- | --- |
| `call_api()` 공통 래퍼: 타임아웃, 1회 재시도, 실패 코드 변환, 캐시·픽스처 | `app/tools/http.py`, `app/tools/cache.py` | 점검 스크립트 `call()`에서 옮김 |
| T3 `geocode_place`, T5 `search_lodging_area` | `app/tools/kakao.py` | §2 G·H |
| T1 `search_intercity_routes`, T2 `get_timetable`, T4 `search_city_route` | `app/tools/odsay.py` | §2 B·C·D·E·F |
| T6 `search_interview_mails` | `app/tools/gmail.py`, `app/integrations/google_auth.py` | `extract_body()` 옮김, `processed` 표시는 `mail_records` 조회 |
| `ScheduleStore` 인터페이스 + `LocalScheduleStore`(SQLite `schedule_events` 테이블 추가) + `GoogleCalendarStore` | `app/tools/schedule.py` | 두 구현체의 입출력 형식이 같아야 함(FR-23). Google은 `extendedProperties.private.agent`로 에이전트 일정 표시, 그 일정만 수정·삭제. 점검 스크립트 `to_l1()` 옮김 |
| L1 `list_schedule` | `app/tools/schedule.py` | 반복 일정 펼침(`singleEvents`), 종일 일정 `all_day` |
| L2 `register_plan_to_calendar(plan_id)` | `app/tools/schedule.py`, `app/repositories/plans.py`(조회 함수만) | 예매 알림 일정(면접 7일 전 09:00, 지났으면 다음 정시 + 경고), `BOOKED` 편은 교통편 일정 + 알림 삭제. 일정 내용은 순수 함수로 만들어 따로 테스트 |
| `ToolRegistry`: `StructuredTool` + Pydantic 입력 모델, "언제 쓰는지" 설명 | `app/tools/registry.py` | **L1·L2는 등록하지 않음**(Agent 연결 미정) |
| Tool 테스트: 정상 1건 + 실패 코드별 1건 (재생 모드) | `tests/tools/` | |

완료 기준
- 6개 Tool이 live·재생 모드 모두에서 정상·실패 응답을 공통 형식으로 돌려줌. 키를 비우면 `MISSING_API_KEY`(S4)
- L1·L2가 두 구현체에서 같은 형식으로 답함. 없는 일정은 `NOT_FOUND`, 토큰 만료는 `AUTH_FAILED`. Google 구현체는 테스트 일정 등록 → 조회 → 삭제를 live로 1회 확인

> 캘린더 Tool 작업이 18시를 넘기면 `GoogleCalendarStore`를 뒤로 미루고 `LocalScheduleStore`만 끝냅니다. 나머지 Tool이 먼저입니다.

### M2. 판단 로직 (FR-08) — 2일차 09:00~11:00

| 작업 | 파일 |
| --- | --- |
| 시각 유틸: `HH:MM`(24시 이상 포함) + 날짜 → `datetime(Asia/Seoul)` | `app/agents/timeutil.py` |
| 가는 편 판정(도착 기준, 집 출발 시각, 환승 수), 앞뒤 대안 편 각 1편 | `app/agents/judge_rules.py` |
| 귀가편 선택(종료 시각 있음/없음), 왕복 비용, `NO_FARE` → 판단 보류 | 〃 |
| 숙박비 상한 역산, 예산 판정, 안 구성(`SAME_DAY`/`OVERNIGHT`/`BUDGET`) | `app/agents/judge_options.py` |
| 겹침 판정(같은 날 계획 간) — 저장 시 재사용. 기존 일정 목록(L1 출력 형식)도 입력으로 받게 만들어 두고, 연결 전에는 빈 목록을 넘김. 겹치는 일정은 판정에 쓰지 않고 안마다 표시만 **[변경 2026-11-18]** | `app/agents/judge_overlap.py` |
| 테스트: S1(13:15 기준, 15시 이후 귀가편), S2 당일 불충족·전날 충족, S3 불충족, 종료 미확인, 요금 null, 예산 초과 | `tests/agents/test_judge_*.py` |

완료 기준: 계산식 테스트 전부 통과. 이 모듈은 LLM·네트워크를 import하지 않음 (`test_judge_cases.py`에서 검사)

### M3. Agent 그래프 + 로깅 (FR-05~FR-13) — 2일차 11:00~17:00

| 작업 | 파일 | 비고 |
| --- | --- | --- |
| `EventBus`(동기, 구독자 예외 격리), 이벤트 모델(§6.1) | `app/events/bus.py` | |
| 로깅 서브 Agent: 구독 → `execution_logs` INSERT | `app/agents/logging_agent.py` | LLM 없음 |
| 그래프 상태 `TypedDict`, `StateGraph` 조립, 재계획 조건부 엣지(상한 3) | `app/agents/main_graph.py` | |
| `analyze`: ① `CHAT_MODEL`로 의도·제약 ② 원문이 있으면 `EXTRACT_MODEL`로 메일 분류 + 추출(필드별 `source_quote`). 스키마 불일치 1회 재시도 → 사용자 확인. 되묻기 판정 | `app/agents/nodes/analyze.py`, `app/schemas/extract.py` | §1.1 분류 값 |
| `plan`: `PLAN_MODEL`, Tool 명세 → `TaskList` 구조화 출력 + 검증기 | `app/agents/nodes/plan.py`, `app/agents/plan_validator.py` | 재계획 프롬프트에 SPEC §5.4 권장 순서 |
| `execute`: `depends_on` 순서 실행, 앞 결과 → 다음 인자 연결, 실패 후 계속 | `app/agents/nodes/execute.py` | T1 → T2·T4 인자 연결이 핵심 |
| `judge`: M2 함수 호출만 | `app/agents/nodes/judge.py` | |
| `respond`: `PLAN_MODEL`, 추천 안 + 기준 + 근거 + 제외 사유 + 예약 링크 + 예매 기한 | `app/agents/nodes/respond.py`, `app/agents/links.py` | 링크는 `links.build_booking_link` (완료). 코레일은 조건 담은 링크, 나머지는 기본 페이지 + 조건 표시 |
| 변경 안내 매칭(`thread_id` → 회사명), 연결 계획 `needs_review` | `app/agents/nodes/analyze_post.py` | §2.6 |
| CLI 실행기 | `backend/cli.py` | `python cli.py "..."` |

완료 기준 (재생 모드, CLI)
- S1: 당일 이동 안, 귀가편 포함 응답
- S2: `replan` 이벤트 1회 이상, 전날 이동(`OVERNIGHT`) 안으로 충족
- S3: 새로 시도할 방법이 없으면(전날 이동 금지) 그 라운드에서, 아니면 3회 후 멈추고 완화 조건 제시 **[변경 2026-11-19]**
- S5: `plan` 노드 미통과
- S6: Tool 호출 없이 면접 시각 질문
- 로깅 Agent를 구독시키지 않아도 응답이 같음(FR-12 확인 기준)

> **리스크 지점**: `plan` 노드 LLM이 인자를 잘못 만드는 경우. 검증기가 거부·되묻기를 하므로 흐름은 멈추지 않지만, 2일차 15시까지 S1이 안 돌면 **plan 출력을 의도별 템플릿 작업 목록으로 대체하고 LLM은 재계획에서만 쓰는** 축소안으로 전환합니다(LLM이 작업 목록을 구성한다는 설계는 재계획에서 유지).

### M4. 백엔드 API (FR-14~FR-17) — 2일차 17:00~20:00

| 작업 | 파일 |
| --- | --- |
| 저장소 클래스: plans, interviews, logs(update 없음), mails, settings | `app/repositories/*.py` |
| `/api/chat`, `/api/chat/stream`(SSE, `astream(stream_mode="updates")`). 첨부는 `multipart/form-data` → `UploadFile` 을 `notice_input.Attachment` 로 → `build_notice_input()` → `run_turn(notice_text=...)`. `AttachmentError` 는 `code.http_status` + 안내 문구로. 첨부 처리는 그래프 밖에서 하므로 이미지가 체크포인트에 남지 않음 (`python-multipart` 필요) | `app/api/chat.py` |
| `/api/plans` CRUD + 겹침 목록 + PATCH 경고(여유 시간 재검사, 체크인 날짜) | `app/api/plans.py` |
| `/api/interviews/{id}` PATCH(확인·변경 이력) | `app/api/interviews.py` |
| `/api/logs` 목록·상세·삭제 | `app/api/logs.py` |
| `/api/settings`, `/api/auth/google/status` | `app/api/settings.py`, `app/api/auth.py` |
| 오류 응답 미들웨어: 코드·안내 문구만(NFR-02) | `app/main.py` |
| API 테스트(`TestClient`) 주요 경로 | `tests/api/` |

완료 기준: `/docs`에서 S1 → 계획 저장 → 예매 완료 PATCH → 로그 조회 → 삭제가 됨. Postman CLI로 컬렉션 실행 가능하게 정리 **[가정]**

### M5. 화면 (FR-18, FR-19) — 3일차 09:00~13:00

| 화면 | 핵심 요소 |
| --- | --- |
| 대화 | 입력·붙여넣기, "메일함에서 찾기", **안내 첨부**(파일 선택·끌어 놓기·클립보드 이미지 붙여넣기, 미리보기·제거, 첨부 경고 표시), 추출 확인 카드(원문 인용·이전→새 값), 동선 안 카드, **실행 단계 타임라인**(SSE, 재계획 지점 강조), 오류 안내 |
| 계획 관리 | 목록·상세, 예매 기한·남은 일수, 가는 편·귀가편 예매 완료, 시각 수정, 숙소 입력, 삭제, 겹침·재검토·경고 배지 |
| 실행 로그 | 세션 목록, 이벤트 순서 보기, 삭제 |
| 설정 | 출발지, 왕복 예산, 여유 시간, Google 연결 상태 |

구현: Vue 3 (빌드 없음) **[변경 2026-11-19]**. `<script>`로 `vendor/vue.global.prod.js`를 불러오고, 컴포넌트는 템플릿 문자열로 쓴다(SFC·Vite 없음).

파일
- `frontend/index.html`, `frontend/css/app.css`, `frontend/vendor/vue.global.prod.js` (버전 고정)
- `frontend/js/app.js`: `createApp`, 해시 라우팅 `#/chat` `#/plans` `#/logs` `#/settings`
- `frontend/js/api.js`: `fetch` 래퍼, 오류 `{error:{code,message}}` → 안내 문구, SSE(`/api/chat/stream`) 구독
- `frontend/js/views/{chat,plans,logs,settings}.js`
- `frontend/js/components/`: 동선 안 카드(대화·계획 공용), 추출 확인 카드, 실행 단계 타임라인, 배지

백엔드 연결
- FastAPI가 `frontend/`를 정적 파일로 서빙 (같은 출처 → CORS 설정 없음)
- `GOOGLE_AUTH_DONE_URL`을 설정 화면(`/#/settings`)으로 바꾼다 (지금은 `/api/auth/google/status`)

반응형: PC·태블릿·모바일 모두 지원 (SPEC §6.5 표) **[변경 2026-11-19]**. 모바일 화면 기준으로 만들고 600px·1024px에서 배치를 바꾼다.
개발 중 확인은 브라우저 개발자 도구 기기 모드, 마지막에 실제 폰(`--host 0.0.0.0`, PC 내부 IP)으로 S1 한 번. Google 연결은 PC에서만

완료 기준: S1·S4·S7을 화면에서 끝까지 수행. 모바일(375px)·태블릿(768px)·PC(1280px) 폭에서 S1 수행(가로 스크롤 없음).
SSE가 막히면 `GET /api/logs/{session_id}` 폴링으로 대체

#### M5-b. 사용 후 수정 [추가 2026-11-19]

초안(`d3f0d0f`)을 써 보고 나온 의견. 작업마다 검토를 받고, 커밋은 요청할 때 한다.

| # | 작업 | 범위 | 완료 기준 |
| --- | --- | --- | --- |
| ① | **진행 과정 축소** — 진행 중에는 지금 단계 한 줄, 끝나면 6단계를 한 줄씩(도구 호출은 단계 옆 개수 "27건")만. 실패한 조회·다시 계획만 강조. 자세한 내용은 로그 화면 | 화면 | 반복되는 조회 줄이 답변 위에 나오지 않음 |
| ② | **동선 안 카드 정리** — 남길 것: 당일 이동·추천·예산 안 배지, 집 출발→면접장 도착, 귀가 집 도착, 왕복(편도) 비용, 조회 링크, 앞뒤 대안(접어 둠), 일정 겹침 배지, 저장 버튼. 뺄 것: 도착 기준·여유, 예산 설명, 메모, 예매 기한, 시간표 펼치기 | 화면 | 카드가 한 화면(모바일 기준 스크롤 1~2번)에 들어옴 |
| ③ ✅ | **고속버스·시외버스·수서 링크 확인·수정** — KOBUS 링크를 GET·POST·실제 브라우저로 열어 배차 목록이 나오는지 확인. 폼 제출이 되면 서버 중간 페이지(`/go/…`)가 폼을 자동 제출, 막히면 첫 화면 + 조건 크게 표시(자동 입력 표시는 지움). 티머니·코레일 수서 링크도 같이 | 확인 + `links.py` | 링크 종류마다 "목록이 열림/조건만 채워짐/첫 화면" 표시가 실제와 같음 — **결과: KOBUS GET은 이름·날짜 표시가 비어 있음 → `/go/kobus` 자동 제출로 해결, 티머니 `/go/tmoney`, 코레일 수서는 정상, 터미널 코드표 확장(서대구 등)** |
| ④ ✅ | **지도 이동 동선** (시간표 펼치기 대체) — **카카오맵 JavaScript SDK** [결정 2026-11-19]. PC는 **오른쪽 분할 패널**(전체 높이, 너비 조절·접기, 왼쪽 메뉴도 접기) [변경 2026-11-19 — 사용 후 "지도가 작다"], 모바일은 카드 아래 접어 둔 "지도 보기". 점마다 출·도착 시각만(집 출발 / 출발 터미널 출발 / 도착 터미널 도착 / 면접장 도착 / 귀가 터미널 출발 / 집 도착), 시내 이동은 점선·도시 간은 실선 직선. 판단 노드가 가진 좌표를 동선 안 응답 `points`로 전달. 실제 도로 선(ODsay 경로 그래픽)은 범위 밖 | 백엔드 `points` + 화면 + `GET /api/config` | 카드를 누르면 그 안의 점·시각이 지도에 나옴, 375·768·1280px에서 깨지지 않음 — **결과: 실제 키로 PC 오른쪽 패널·모바일 카드 안 지도 확인, 키 없을 때 시각 목록 대체 확인** |
| ⑤ ✅ | **면접 메일 필터링 강화** — 1단계 코드 규칙 점수(제목 표현·본문의 날짜+장소·뉴스레터 헤더·광고 발신자), 확실한 것은 바로 판정. 2단계 애매한 메일만 LLM 한 번에 묶어 분류(기존 안내 분류 재사용, 제목+본문 500자). judge 노드에서 처리, 근거는 로그. 화면은 면접 메일만 보이고 "관계없어 보이는 메일 N통"은 접어 둠 | 판단 노드 + LLM + 테스트(가짜 메일) | 채용 공고·뉴스레터·결과 안내가 면접 메일 목록에 안 나옴 — **결과: 규칙 점수 + 애매한 메일 LLM 1회, 가짜 메일 22통 시험·실제 LLM 분류 시험·실제 사서함 확인(제목 미출력)** |
| — | **PDF 첨부 보류** — SPEC §9 범위 밖에 기록. PDF 선택 시 서버 거절 안내가 화면에 보이는지만 확인 | SPEC | — |

**카카오맵 JavaScript SDK 설정** (④ 시작 전에 필요)
- 카카오 개발자 콘솔 → 같은 앱 → 앱 키 → **JavaScript 키** 복사 → `backend/.env`에 `KAKAO_JS_KEY=` 로 넣는다 (REST API 키와 다른 키)
- 플랫폼 → Web → 사이트 도메인에 `http://localhost:8000` 등록 (폰으로 확인할 때는 `http://<PC 내부 IP>:8000`도). 카카오맵 사용 설정 ON
- JavaScript 키는 화면 코드에 들어가는 공개용 키라 도메인 제한이 보호 수단이다. 서버는 `GET /api/config`로 키를 화면에 전달하고, 키가 없으면 지도 대신 점·시각 목록만 보여 준다
- SDK는 외부 스크립트(`dapi.kakao.com`)라 `vendor/`에 두지 않는다 (키·도메인 확인을 서버가 하므로 파일로 고정 불가)

#### M5-c. 버그 수정 [2026-11-20]

| # | 증상 (입력: "11월 25일 오후 3시 대구 동구 한국감정원 면접(5시 종료), 구미 임수동 94-1 출발, 왕복 예산 20만원") | 원인 | 수정 |
| --- | --- | --- | --- |
| 1 | 출발지(구미)와 면접장(대구)이 다른 지역인데 "같은 도시"로 판정, 도시 간 비교를 못 함 | ODsay 가 구미→대구를 시내(`searchType` 0, 광역 시내버스 환승 145분·48km)로 답하고 앱이 그대로 믿음 | T1: 시내 경로가 100분·40km 이상이면 `SearchType=1` 로 도시 간 후보를 다시 조회 (실제 확인: ITX 구미→동대구 33분, 시외버스 등 4개) |
| 2 | 같은 도시 안 이동은 "범위 밖"으로 끝나고 경로를 안 찾음 | 시내 경로(T4)를 판단에 연결하지 않았음 | 같은 도시면 시내 경로로 안을 만듦: 출발 시각·왕복 비용·예산 판정·지도·계획 저장·카카오맵 길찾기 링크 (SPEC §5.3) |

확인: 실제 도구(카카오·ODsay)로 구미→대구 동구(도시 간 후보로 계산), 대구 중구→수성구(시내 안, 집 13:44→14:05), 같은 도시 편도 모두 확인. 브라우저로 카드·지도 패널 확인.

**보류 [2026-11-20]**: 도시간 지하철·광역철도(대경선, 수인분당선 등) 안은 MVP에서 뺀다 (SPEC §9). ODsay API 목록을 `Downloads/ODsay.pdf`(85쪽, 이미지)로 다시 확인했고 `subwayPath`·`searchStation`은 쓸 수 있으나 지하철 시간표(`subwayTimeTable`)는 이 키로 403.

#### M5-d. 기존 일정 확인·충돌 조정 알림 [2026-11-20]

- 계획 노드가 첫 계획에 `list_schedule`(role `schedule`, 면접 전날 0시~다음 날 06시)을 넣는다. 선택 정보라 실패해도 동선 안내는 계속하고, 실패했다는 안내만 붙인다.
- 판단 노드가 이동 구간과 겹치는 일정을 모은다 (도시 간 안·시내 안 모두). 가는 길·귀갓길 겹침 = **조정 필요**, 면접 시간 겹침 = **확인 필요**(그 면접 일정일 수 있음). 겹침은 표시만 하고 추천 순서·재계획에는 영향을 주지 않는다.
- 응답 노드: `conflicts {count, moving, interview}`·`schedule_check` 를 응답에 담고 코드 문장에 ⚠ 안내를 넣는다. LLM 에는 일정 제목·시각을 보내지 않고(개수·구간만) 안내 문장이 빠지면 코드가 덧붙인다.
- 계획 저장·상세 API 는 `schedule_conflicts` 를 돌려준다 (목록은 캘린더를 부르지 않음, 캘린더 오류는 빈 목록). 카드는 "일정 조정 필요" 배지와 펼쳐진 겹침 목록, 계획 상세는 배너를 보인다. `/api/config` 가 `schedule_backend` 를 알린다.
- 실제 Google 캘린더 확인은 `backend/.env` 에 `SCHEDULE_BACKEND=google` 이 필요하다 (기본 local).

### M6. 검증·산출물 — 3일차 13:00~18:00

| 작업 | 산출물 |
| --- | --- |
| `TOOL_MODE=live`로 S1~S7 실행, 화면·로그 캡처 | `docs/verification.md` |
| SPEC §2 발견 사항 반영, §10·§12 체크 | `SPEC.md` |
| 요구사항 정의서·Agent 설계·Tool 정의서·API 명세(`/docs` 캡처) | `docs/` (SPEC §11 매핑) |
| README: 실행 방법, 키 발급·OAuth 절차(점검 README 재사용), 출처·약관(NFR-07) | `README.md` |
| 키·토큰·개인 데이터 미포함 확인(`git ls-files`, `.gitignore`) | — |

---

## 5. 일정표

| 날짜 | 오전 | 오후 | 저녁 |
| --- | --- | --- | --- |
| 1일차 11/18 | (완료) API 점검, ODsay Flex 전환 | (완료) M0, M1(캘린더 Tool 포함), GMS 모델 호출·구조화 출력 확인 | S1~S3 픽스처 record |
| 2일차 11/19 | M2 | M3 (15시 S1 관통 점검 → 축소안 판단) | M4 |
| 3일차 11/20 | M5 | M6 | — |

**캘린더 Agent 연결 결정 시점**: M4가 끝난 2일차 저녁. 연결하면 레지스트리 등록, `plan` 프롬프트에 L1 추가, `judge`에 일정 충돌 반영(M2에서 입력 자리를 만들어 둠), `PATCH /api/plans/{id}`에서 예매 상태가 바뀔 때 L2 호출, 면접 변경 시 일정 갱신(SPEC §2.6)을 합니다. 그다음 여유가 있으면 F3020을 붙입니다. 2일차 저녁에 M4가 끝나지 않았으면 확장는 하지 않습니다.

---

## 6. 시나리오 ↔ 검증 지점

| 시나리오 | 처음 통과해야 하는 곳 | 최종 확인 |
| --- | --- | --- |
| S1 한 번에 충족 | M2 단위 테스트 → M3 CLI | M5 화면 + live |
| S2 재계획 | M3 CLI (`replan` 이벤트) | 실행 로그 화면에서 재계획 지점 |
| S3 상한 도달 | M3 CLI (3회 후 종료) | 화면 안내 문구 |
| S4 Tool 실패 | M1 (`MISSING_API_KEY`) | 화면 오류 안내, 서버 유지 |
| S5 Tool 불필요 | M3 (`plan` 미통과) | 로그에 `plan` 노드 없음 |
| S6 되묻기 | M3 (Tool 호출 0건) | 화면 질문 |
| S7 변경 안내 | M3 매칭 + M4 `needs_review` | 계획 관리 화면 재검토 배지 |

---

## 7. 리스크

| 리스크 | 영향 | 대응 |
| --- | --- | --- |
| ODsay Flex 요금 누적(후불) | 예상 밖 비용 | 응답 캐시 필수, 테스트는 재생 모드(§3.1). 같은 Tool·같은 입력 반복 호출은 로그로 확인. 재계획 상한 3회가 호출 수 상한도 됨 |
| 공인 IP 변경(교육장↔집) | ODsay 전부 `AUTH_FAILED` | ODsay 콘솔에 IP 추가(최대 5개), 재생 모드로 계속 개발 |
| GMS에서 §1.1 모델을 쓸 수 없거나 구조화 출력(JSON 스키마 강제)을 지원하지 않음 | 추출·계획 노드 동작 불가 | **1일차 확인 완료**: 두 모델 모두 `json_schema` 동작. 제출 때 OpenAI API로 바꾸면 `scripts/check_llm.py`로 다시 확인. 안 되면 `function_calling`으로 대체 (`json_mode`는 스키마를 강제하지 않아 구조가 틀어짐 — 확인됨) |
| `plan` LLM 출력 불안정 | S1 실패 | 검증기 + 2일차 15시 축소안(M3 리스크 지점) |
| 정적 시간표가 실제와 다름(요일·공휴일·금요일 기준 버스) | 판단 오차 | `meta.basis`를 응답·화면에 노출, 예매 페이지 확인 안내(SPEC §1.4) |
| Google refresh token 7일 만료 | T6 `AUTH_FAILED` | 시연 전날 재동의, 화면에 재연결 안내 |
| SSE + LangGraph 스트리밍 연결 지연 | FR-19 일정 압박 | 폴링 대체안 |
