# 2. Agent 설계 문서 — 면접 이동 플래너

- 작성일: 2026-11-20 | 대상: `interview-scheduler` (`app/agents/`, `app/events/`)

---

## 1. 메인 Agent 실행 단계와 단계별 입출력

LangGraph `StateGraph(AgentState, context_schema=AgentContext)` 기반 6개 노드로 동작한다. 첨부 파일(스크린샷·`.txt`·`.eml`)이 있으면 그래프 진입 전 `notice_input.py`에서 텍스트(`notice_text`)로 변환한다.

```mermaid
flowchart LR
    S([START]) --> A["analyze<br/>(LLM)"] --> AP["analyze_post<br/>(코드)"]
    AP -- "SMALL_TALK / 되묻기 /<br/>SAVE_PLAN / 변경확인" --> R["respond<br/>(LLM)"]
    AP -- "Tool 필요" --> P["plan<br/>(LLM+검증)"]
    P -- "새 작업 없음 / 되묻기" --> R
    P -- "작업 있음" --> E["execute<br/>(코드)"] --> J["judge<br/>(코드*)"]
    J -- "재계획 (≤ 3회)" --> P
    J -- "충족 / 상한 / blocking" --> R --> END([END])
```

### 1.1 단계별 입출력 요약

| 단계 | LLM | 주요 입력 (`AgentState`) | 주요 출력 (상태 갱신) | 역할 |
| --- | --- | --- | --- | --- |
| (전처리) `notice_input` | 조건부 (`VISION_MODEL`) | `notice_text`, 첨부 파일(≤4) | `notice_text`, 첨부 요약 | 이미지 OCR 전사, `.txt`/`.eml` 텍스트 추출(원본 미저장) |
| 1. `analyze` | ○ (`CHAT`, `EXTRACT`) | `user_input`, `notice_text`, 메모리 | `intent`, `notice_type`, `interview`, `constraints`, `origin`, `notice`, `missing[]`, `respond_only` | 의도 7종·제약 추출(1차), 원문 있으면 안내 6종·`source_quote` 추출(2차), 되묻기·지난 일시 판정 |
| 2. `analyze_post` | × | `intent`, `notice_type`, `last_options`, `interview` | `change_proposal`, `saved_plan`, `selected_option_id`, `missing[]`, `respond_only` | `SAVE_PLAN` 저장·충돌 삭제·캘린더 동기화 / `CHANGE_NOTICE` 기존 면접 매칭 및 변경 diff 생성 |
| 3. `plan` | ○ (`PLAN`) | `intent`, 메모리, `task_list`, `tool_results`, `replan_*` | `task_list`(누적), `new_task_ids`, `plan_reason`, `plan_strategy`, `missing[]` | Tool 명세 기반 `TaskListOutput` 생성 → `plan_validator` 검증·위상 정렬, 실패/누락 시 템플릿 대체 |
| 4. `execute` | × | `task_list`, `new_task_ids`, `tool_results` | `tool_results`(누적), `blocking_error` | 새 작업만 의존 순·`for_each`(≤8) 실행, 참조(`{{...}}`) 치환, 중복 호출 메모이제이션, 부분 실패 시 계속 진행 |
| 5. `judge` | × *(예외: 메일 분류)* | `intent`, `tool_results`, 메모리, `replan_count` | `route_options[]`, `last_options[]`, `excluded[]`, `satisfied`, `relax[]`, `mail_review`, `replan_*` | 좌표 캐싱, `FETCH_MAIL` 규칙+LLM 필터, 동선·예산·숙박비 상한·시내 이동·일정 겹침 계산, 재계획 판정 |
| 6. `respond` | 조건부 (`PLAN`) | 전체 상태 | `answer`, `response`, `last_recommendation`, `conversation_summary` | 화면용 구조·예약 링크·예매 기한 생성, LLM 문장 생성 후 사실 외 시각·금액 검출 시 코드 문장 대체 |

### 1.2 핵심 제약 계산식 (`judge_rules.py`, `judge_options.py`, `city_trip.py`)
- **도착 기준**: `면접 시작 − 도착 여유(기본 45분)`, 환승 여유 `10분`
- **하드 제약**: `면접장 도착 ≤ 도착 기준` ∧ `집 출발 ≥ earliest_departure` ∧ `환승 ≤ max_transfers`
- **귀가·비용**: 종료 시각 있으면 이후 첫 귀가편, 없으면 시각 미확정(`END_UNKNOWN`)·요금만 반영, 편도면 귀가 생략(`NOT_NEEDED`). `숙박비 상한 = 예산 − 교통비` (예산 2배 초과 안 제외).
- **같은 도시·일정 겹침**: 같은 도시면 평균 시내 소요 + 10분 여유로 시내 안 구성. 기존 일정 겹침(종일·에이전트 일정 제외)은 판정·재계획에 쓰지 않고 표시만 한다.

---

## 2. 계획 수립과 재계획의 판단 조건

### 2.1 계획 수립(`plan`) 진입 및 검증 조건
- **건너뛰는 조건 (`route_after_analyze`)**: `error`, `intent`가 `None`/`SMALL_TALK`, `missing` 비어 있지 않음(정보 누락·지난 일시 등), `respond_only=True`(`SAVE_PLAN`, 변경 확인, 광고·결과·조율 메일).
- **검증 규칙 (`plan_validator.py`)**:
  - 미등록 Tool·role 불일치·중복 ID·20개 초과·순환 의존 작업은 거부(`llm_decision` 기록).
  - 사용자 조건(`fixed_args`: 면접 날짜·장소·출발지)은 상태 값으로 강제 고정.
  - 편도(`ONE_WAY`)면 귀가 작업 제거, `allow_overnight=False`거나 첫 계획(`allow_overnight≠True`)이면 전날 이동 작업 제거.
  - LLM 2회 실패 또는 첫 계획 필수 role 누락 시 표준 템플릿(`template_plan`) 대체, 첫 동선 계획에 `list_schedule` 자동 주입.
- **실행 중단 (`route_after_plan`)**: `error`, `missing`, 또는 **`new_task_ids`가 비면** `execute`를 건너뛰고 `respond`로 종료.

### 2.2 재계획(`replan`) 판단 조건

| 구분 | 조건 | 처리 |
| --- | --- | --- |
| **재계획 수행** | ① 하드 제약 충족 안이 0개 (`satisfied=False`)<br>② T1이 `same_city=True`이고 시내 경로(`city_out`) 미조회 | `replan_count += 1` → `plan` 재진입(`replan` 이벤트 발행). 권장 순서: **① 같은 수단 다른 편 → ② 다른 수단 → ③ 전날 이동+숙박** *(같은 도시는 템플릿으로 시내 경로 즉시 조회)* |
| **재계획 미수행** | ① `satisfied=True` ② `blocking_error`(`MISSING_API_KEY`, `AUTH_FAILED`, `RATE_LIMITED`, `AMBIGUOUS`) ③ `replan_count ≥ 3` ④ 예산 초과·일정 겹침만 존재 ⑤ 재계획 결과 `new_task_ids=[]` | 즉시 `respond`로 종료. 불충족 시 제외 사유와 완화 제안(`relax`) 안내 |

- **상한 3회(`MAX_REPLAN=3`) 이중 강제**: `judge`의 `request_replan()`과 그래프 엣지 `route_after_judge()` 두 곳에서 코드로 강제한다.

---

## 3. 메인 Agent와 로깅 Agent의 관계 및 이벤트 흐름

- **결합도 분리 (Pub-Sub)**: 메인 Agent는 `RunEmitter`로 `EventBus.publish()`만 호출하며 `LoggingAgent`를 모른다(`with_logging=False`여도 응답 동일). `EventBus`는 구독자마다 `payload` 사본을 넘기고 구독자 예외를 삼켜 메인 흐름을 보호한다. SSE 스트리밍(`/api/chat/stream`)도 동일 버스에 임시 구독해 진행한다.
- **로깅 Agent (`LoggingAgent`)**: **LLM을 사용하지 않고** 이벤트를 받는 즉시 SQLite `execution_logs`에 `INSERT OR IGNORE` 한다. 저장 실패는 무시하고 대화를 계속한다.

```mermaid
sequenceDiagram
    participant MG as Main Agent
    participant BUS as EventBus (동기)
    participant LOG as LoggingAgent (LLM 없음)
    participant DB as SQLite (execution_logs)
    participant SSE as SSE Collector

    MG->>BUS: publish(node_start / tool_call / tool_result / llm_decision / replan / node_end / error)
    BUS->>LOG: handle(Event 사본)
    LOG->>DB: INSERT OR IGNORE (Lock, UPDATE 금지 트리거)
    BUS-->>SSE: 실시간 step 이벤트 전송
```

- **이벤트 스키마 & 보안**: `{session_id, run_id, seq, ts, type, node, payload}` (7종 타입). 비밀 키(`api_key`, `token` 등)는 `"***"` 마스킹, 원문·메일 본문은 `"<본문 N자 생략>"` 치환, 64KB 초과 payload는 키 목록·크기만 축약 저장한다.

---

## 4. 대화 맥락(Memory)의 보관 범위와 갱신 방식

LangGraph `InMemorySaver` 체크포인터를 사용하며 `thread_id = session_id`로 세션을 구분한다.

| 구분 | 항목 | 설명 |
| --- | --- | --- |
| **보관 (`MEMORY_KEYS`)** | `interview`, `constraints`, `origin`, `selected_option_id`, `last_recommendation`, `last_options`, `conversation_summary` | 면접 정보·좌표, 현재 제약, 출발지, 직전 추천 안 목록/요약, 최근 4턴 축약 대화 |
| **미보관 / 매 턴 초기화** | `task_list`, `tool_results`, `route_options`, `replan_count`, `missing`, `error` 등 / Tool 원본 응답 / 첨부 파일·메일 전문 | 매 턴 `turn_reset()`으로 초기화. Tool 원본은 `cache_entries`에만 저장, 첨부 이미지는 즉시 폐기 |

- **갱신 방식**:
  - **제약**: 언급된 항목만 덮어쓰고, 해제 요청(`clear`)은 키 삭제 대신 `None`으로 기록해 기본 설정으로 되돌아가지 않게 함.
  - **면접·좌표**: 장소 변경 시 기존 좌표 자동 제거; `judge`가 찾은 좌표를 메모리에 캐싱해 다음 턴 geocode 생략.
  - **대화 요약**: 매 턴 종료 시 최근 4턴만 슬라이딩 윈도우 유지.
  - **API 동기화·삭제**: 턴 종료 시 DB `DRAFT`의 `interview.id` 주입, 면접 수정/확정·계획 저장 시 `graph.update_state()` 동기화, `DELETE /api/chat/{session_id}` 시 스레드·로그 일괄 삭제.

---

## 5. 확장 구조(Planner·Worker) 및 LLM 호출 조건

### 5.1 확장 구조 적용 현황 및 확장 흐름
- **현재 적용**: 확장 항목 중 **FR-23(캘린더 연동)**을 적용했으며, **FR-21(Planner·Worker 서브그래프 분리)**은 미적용(단일 그래프 내 `plan`/`execute` 역할 분리).
- **FR-21 확장 시 역할 분담·검증 흐름**:
  - **Planner**: 작업 목록과 사용자 고정 인자(`fixed_args`) 생성·검증 후 Worker에 위임, Worker의 계획 변경 요청 시 상한(3회) 내 재계획.
  - **Worker**: 작업 실행 담당. 정상·차단 오류는 LLM 없이 반환하고, **`NO_RESULT` 발생 시에만** LLM으로 비고정 인자 수정 재시도 / 건너뜀 / 계획 변경 요청 중 하나를 판단.

### 5.2 각 Agent·노드별 LLM 호출 조건 vs 미호출 조건

| 구성 요소 | 모델 | LLM 호출 조건 | LLM 미호출 조건 |
| --- | --- | --- | --- |
| `notice_input` (전처리) | `VISION_MODEL` | 첨부 파일 중 이미지(`PNG`/`JPG`/`WEBP`/`GIF`)가 있을 때 | 첨부 없음, `.txt`/`.eml`만 첨부, 형식·용량 사전 거부 시 |
| `analyze` | `CHAT_MODEL`, `EXTRACT_MODEL` | ① 1차(`CHAT`): 모든 발화<br>② 2차(`EXTRACT`): `notice_text` 존재 또는 `PARSE_NOTICE`일 때 | 2차(`EXTRACT`)는 원문 없는 일반 동선/조정/메일검색/저장/잡담 시 미호출 |
| `analyze_post` | — | 없음 | 항상 코드 실행 (`SAVE_PLAN`, `CHANGE_NOTICE` 매칭) |
| `plan` *(확장 시 Planner)* | `PLAN_MODEL` | Tool 실행이 필요한 첫 계획·일반 재계획 시 | `SMALL_TALK`/되묻기/`respond_only` (미진입), `same_city` 시내 경로 재계획(템플릿 사용) |
| `execute` *(확장 시 Worker)* | — *(확장 시 `CHAT`)* | *(현재)* 없음 *(FR-21 시 `NO_RESULT` 한정)* | *(현재)* 항상 코드 실행 *(FR-21 시 성공·캐시·기타 오류 미호출)* |
| `judge` | `EXTRACT_MODEL` (예외) | `FETCH_MAIL`에서 1단계 규칙 점수가 애매 구간(`10 < score < 45`)인 메일이 있을 때 1회 일괄 호출 | 모든 동선·예산·겹침 계산, 규칙 점수로 확정된 메일 |
| `respond` | `PLAN_MODEL` | `kind`가 `plan`, `unsatisfied`, `notice`, `mails`, `fact`, `saved`, `small_talk`일 때 | `ask`(되묻기), `blocked`(키/인증/한도), `change`(변경 확인), `error` — 코드 문장 고정 |
| `LoggingAgent` | — | 없음 | 항상 미호출 (수신 즉시 DB `INSERT`) |
