# 3. Tool 정의서 — 면접 이동 플래너

- 작성일: 2026-11-20 | 대상: `interview-scheduler` (`app/tools/`, `app/schemas/tool.py`)

---

## 1. Tool 공통 규약

- **선정 원칙**: Agent가 호출 시점과 인자를 판단하는 외부 API·저장소 조회만 Tool로 등록한다. 정해진 계산식(`judge`), 예약 링크(`respond`), 사용자 확정 CRUD(백엔드 API)는 비-Tool로 분리한다.
- **공통 응답 (`ToolResult`)**: `@safe_tool`이 모든 예외를 잡아 예외 대신 아래 형식으로 반환한다.
  - 성공: `{"ok": true, "data": {...}, "meta": {"cached": bool, "basis": "조회 기준|null"}, "error": null}`
  - 실패: `{"ok": false, "data": null, "meta": {"cached": false, "basis": null}, "error": {"code": "...", "message": "...", "details": {...}}}`
- **공통 캐시·실행 모드 (`http.py`, `cache.py`)**: ODsay·카카오 호출은 `call_api()`를 경유한다. 키는 좌표 소수점 4자리 반올림 + 파라미터 정렬 해시(API 키 제외)로 생성하며, `TOOL_MODE`에 따라 `live`(SQLite 24h 캐시 + 실호출), `record`(픽스처 녹화), `replay`(픽스처 재생)로 동작한다. 개인 메일·일정은 캐시하지 않는다.

---

## 2. Tool별 상세 정의

### 2.1 레지스트리 등록 Tool (Agent 호출 대상: 7종)

| ID / 이름 | 출처 | 설명 (언제 쓰는지) | 입력 파라미터 | 출력 구조 (`data` / `meta.basis`) |
| --- | --- | --- | --- | --- |
| **T1** `search_intercity_routes` | ODsay `searchPubTransPathT` | 출발 도시와 면접 도시가 다를 때 도시 간 수단(열차/고속/시외버스)과 터미널 쌍을 처음 확인할 때 사용 (귀가편 재호출 금지) | `origin: LatLng`, `destination: LatLng` | `same_city: bool`, `candidates[] {mode, train_type, from_terminal{id,name,lat,lng}, to_terminal, duration_min, base_fare_krw, rank_minutes}` (수단별 상위 2쌍), `excluded[]` *(시내 ≥100분·40km면 `SearchType=1` 재조회)* |
| **T2** `get_timetable` | ODsay `trainServiceTime` / `searchInterBusSchedule` | 도시 간 수단 확정 후 가는 편·귀가편(터미널 역전)·전날 편의 실제 시각·요금을 확인할 때 사용 | `mode: TRAIN\|EXPRESS_BUS\|INTERCITY_BUS`, `from_terminal_id: int`, `to_terminal_id: int`, `date?: YYYY-MM-DD` (기본 오늘) | `mode`, `date`, `from_terminal`, `to_terminal`, `services[] {service_no, train_or_bus_type, depart_at, arrive_at, fare_krw\|null, seat_class}`, `no_fare_count` / `meta.basis`(평일·주말/금요일 기준) |
| **T3** `geocode_place` | 카카오 로컬 주소→키워드 검색 | 면접 장소·출발지·숙소 주소를 좌표로 바꿀 때 사용 (다수 후보 시 `AMBIGUOUS`로 되묻기) | `query: str` (1~100자) | `places[] {name, address, lat, lng, place_url}`, `source(address\|keyword)` *(500m 내 단일화, 다수 시 `error.details.candidates`)* |
| **T4** `search_city_route` | ODsay `searchPubTransPathT` | 집↔터미널, 터미널↔면접장, 같은 도시 이동의 시내 소요·환승·요금 조회 (귀가 방향 개별 호출) | `from: LatLng`, `to: LatLng` | `duration_min`, `transfers`, `fare_krw`, `legs[] {mode, name, duration_min}` *(700m 이내 `-98`은 도보 추정으로 성공 반환)* |
| **T5** `search_lodging_area` | 카카오 로컬 카테고리(AD5) | 전날 이동+숙박 안 구성 시 면접장·터미널 근처 숙박 밀집 여부 확인 (가격 미제공) | `center: LatLng`, `radius_m?: int` (기본 1000, 1~20000) | `count`, `radius_m`, `samples[≤5] {name, address, place_url, distance_m}` |
| **T6** `search_interview_mails` | Gmail API `users.messages` | 메일함에서 면접 안내를 찾아 달라고 하거나 메일 기준 계획을 요청할 때 사용 | `since?: YYYY-MM-DD` (기본 7일 전), `keywords?: str` (기본 면접/인터뷰/전형), `max_results?: int` (기본·최대 20) | `query`, `mails[] {message_id, thread_id, subject, sender, received_at, list_unsubscribe, body_excerpt(≤500자), processed}` |
| **L1** `list_schedule` *(확장 FR-23)* | `ScheduleStore` (로컬 SQLite / Google Calendar) | 동선 계산 시 면접 전날 0시~다음 날 06시 기존 일정 충돌 확인 (선택 정보: 실패해도 계속 진행) | `from_at: datetime`, `to_at: datetime` (`to_at > from_at`, ≤62일) | `events[] {title, start_at, end_at, all_day, created_by_agent}` *(일정 0건도 빈 배열 성공)* |

### 2.2 서버 직접 호출 캘린더 Tool (레지스트리 미등록: 3종, `app/tools/schedule.py`)
모델의 일정 값 환각 및 무단 수정 방지를 위해 `plan_id` 하나만 받아 `api/plans.py`·`analyze_post.py`에서 직접 호출한다.

| 함수 | 입력 | 출력 (`data`) | 설명 |
| --- | --- | --- | --- |
| **L2** `register_plan_to_calendar` | `plan_id: int` | `plan_id`, `event_ids`, `category("면접")`, `author`, `dedicated_calendar`, `created/updated/deleted/kept[]`, `warnings[]` | 면접 본 일정·예매 알림(7일 전 09:00, 경과 시 다음 정시)·`BOOKED` 교통편 일정을 '면접' 캘린더에 멱등 동기화 |
| `delete_conflicting_events` | `plan_id: int` | `plan_id`, `deleted[] {event_id, title, start_at, end_at, phase}` | 사용자 명시 요청 시 이동·면접 구간과 겹치는 기존 개인 일정 삭제(종일·에이전트 일정 제외) |
| `remove_plan_from_calendar` | `plan_id: int` | `plan_id`, `deleted[]` | 해당 계획의 에이전트 생성 캘린더 일정만 제거 |

> *(미구현 확장 설계)* **L3 `search_company_docs`** (FR-22): DART 기업 분석 Chroma DB 검색 (`chunks[]`, 색인 없음 시 `NO_INDEX`).

---

## 3. Tool 실패 케이스와 처리 방식

### 3.1 표준 실패 코드 (`ErrorCode`)

| 코드 | 발생 원인 (API 매핑 포함) | 재계획 | 처리 방식 |
| --- | --- | --- | --- |
| `INVALID_INPUT` | Pydantic 오류, 미등록 Tool, ODsay `-8`/`-9`, 카카오 400 | × | 사유 기록 또는 사용자 되묻기 |
| `MISSING_API_KEY` | `.env` 키 누락, Google `token.json` 없음 | × | `BLOCKING` → 재계획 중단, 키/연결 설정 안내 |
| `AUTH_FAILED` | ODsay `500`+`ApiKeyAuthFailed`, 카카오 401/403, Google 401/403/`RefreshError` | × | `BLOCKING` → 재연결·IP/키 확인 안내 *(단, `schedule`은 무시)* |
| `AMBIGUOUS` | `geocode_place` 500m 초과 다수 후보 | × | `BLOCKING` → `details.candidates`로 후보 선택 되묻기 |
| `RATE_LIMITED` | 카카오 429, Google 429/403 `rateLimitExceeded` | × | `BLOCKING` → 잠시 후 재시도 안내 |
| `NO_RESULT` | ODsay `3`/`4`/`5`/`-99`, 카카오 `documents:[]`, Gmail `messages` 없음 | ○ | 부분 진행 후 `judge` 제외 사유·재계획 반영 |
| `NO_SERVICE` | ODsay `6`, T1 후보 0건, T2 해당 요일 운행 0건 | ○ | 다른 수단 또는 전날 이동 재계획 |
| `NO_FARE` | T2 요금 누락 (`fare_krw: null`) | — | 오류 처리 없이 예산 `PENDING`(판단 보류) 표시 |
| `UPSTREAM_ERROR` / `TIMEOUT` | HTTP 5xx, 네트워크 오류, 10초 타임아웃 | × | `call_api`/Google 클라이언트 **1회 자동 재시도** 후 부분 진행 |
| `NOT_FOUND` | 계획/일정 ID 없음, 비-에이전트 일정 수정 시도, Google 404/410 | × | API 404/경고 반환, 개인 일정 보호 |
| `NO_INDEX` / `FIXTURE_MISSING` | 확장 RAG 색인 없음 / `replay` 픽스처 누락(테스트 전용) | × | 안내 / 테스트 즉시 실패 |

### 3.2 계층별 실패 처리 흐름
1. **Tool (`@safe_tool`)**: 모든 예외를 `ToolResult(ok=False)`로 변환(스택·키 미노출).
2. **호출 계층 (`call_api`, `google_auth.execute`)**: `UPSTREAM_ERROR`·`TIMEOUT`만 1회 재시도, 오류 응답은 캐시하지 않음.
3. **실행 노드 (`execute`)**: 선행 의존 실패 시 후속 `skipped`, `for_each` 일부 실패 시 `partial`로 계속 진행. `OPTIONAL_ROLES`(`schedule`)는 `BLOCKING` 오류가 나도 핵심 동선 탐색을 중단하지 않는다.

---

## 4. Tool 등록 및 확장 방법

### 4.1 등록 구조 (`app/tools/registry.py`)
- 각 Tool을 `ToolSpec(name, description, input_model, func, output, errors, source)`로 선언해 `ToolRegistry`에 `register()`한다.
- `ToolRegistry`는 `plan` 프롬프트용 명세(`prompt_text()`), 인자 검증 실행(`invoke()`), LangChain 변환(`as_langchain_tools()`)을 일원화한다.

### 4.2 신규 Tool 추가 절차
1. **입력 모델 & 함수 작성**: Pydantic `BaseModel` 입력 스키마와 `@safe_tool` 데코레이터 함수를 작성하고 `ToolResult.success()` 또는 `ApiError`로 응답한다.
2. **레지스트리 등록**: `app/tools/registry.py`의 `T_SPECS`에 `ToolSpec` 항목을 추가한다.
3. **작업 역할·검증 연동**: `FACT_QUERY`(`role="fact"`)는 즉시 사용 가능하며, 전용 역할이 필요하면 `app/schemas/tasks.py`의 `Role`·`ROLE_TOOL`(선택 정보면 `OPTIONAL_ROLES`)과 `app/agents/nodes/respond.py`의 `SOURCES`를 갱신한다.
4. **테스트 추가**: `tests/tools/`에 정상 1건 및 주요 실패 코드 단위 테스트를 작성한다.

### 4.3 구현체 교체 확장 (`ScheduleStore` Protocol)
캘린더 Tool(L1·L2)은 `ScheduleStore` 프로토콜에 의존하므로 `SCHEDULE_BACKEND=local|google` 설정만으로 `LocalScheduleStore` ↔ `GoogleCalendarStore`를 입출력 변경 없이 교체할 수 있으며, 다른 캘린더 백엔드도 동일 프로토콜 구현만으로 확장 가능하다.
