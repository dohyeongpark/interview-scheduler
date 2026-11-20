# 4. API 명세서 — 면접 이동 플래너

- 작성일: 2026-11-20
- 대상 프로젝트: `interview-scheduler` (`FastAPI 0.1.0`, `app/main.py`)
- 기본 URL: `http://localhost:8000` (Swagger UI: `http://localhost:8000/docs`, OpenAPI JSON: `http://localhost:8000/openapi.json`)
- 프론트엔드 정적 서빙: `/` (`frontend/`, `Cache-Control: no-cache`, 동일 출처로 CORS 설정 불필요)

---

## 1. 공통 규약

### 1.1 시간·인코딩·인증
- **시각 형식**: ISO 8601 문자열, 시간대 `Asia/Seoul (+09:00)` (예: `2026-11-24T14:00:00+09:00`). 날짜는 `YYYY-MM-DD`.
- **요청/응답 인코딩**: `application/json; charset=utf-8` (단, 첨부 대화는 `multipart/form-data`, 스트림은 `text/event-stream`, 예매 브릿지는 `text/html`).
- **서버 시작 검증**: `LLM_BASE_URL`, `LLM_API_KEY`, `EXTRACT_MODEL`, `CHAT_MODEL`, `PLAN_MODEL` 누락 시 기동 중단(`ConfigError`).
- **백그라운드 정리**: 서버 기동 시 1회 및 600초(10분) 주기로 일정이 모두 종료된 지난 면접·연결 계획을 자동 삭제한다(실행 로그·메일 처리 기록·캘린더 일정은 유지).

### 1.2 공통 오류 응답 형식 (`app/api/errors.py`, NFR-02)
모든 예외(`ApiProblem`, `RequestValidationError`, `HTTPException`, 미처리 `Exception`)는 아래 형식으로 통일되며, API 키·토큰·스택 트레이스·내부 예외 원문은 응답에 절대 포함하지 않는다.

```json
{
  "error": {
    "code": "INVALID_INPUT",
    "message": "요청 형식이 올바르지 않습니다.",
    "fields": ["arrival_buffer_min"]
  }
}
```

| HTTP 상태 | 대표 `error.code` | 설명 |
| --- | --- | --- |
| `400` | `BAD_REQUEST` | 잘못된 요청 |
| `404` | `NOT_FOUND`, `OPTION_NOT_FOUND`, `PROPOSAL_NOT_FOUND` | 대상 리소스(계획·면접·로그·동선 안·변경 제안) 없음 |
| `405` | `METHOD_NOT_ALLOWED` | 허용되지 않은 메서드 (예: `PATCH /api/logs/{session_id}`) |
| `409` | `INTERVIEW_MISMATCH`, `AMBIGUOUS_ADDRESS` | 동선 안과 면접 불일치, 집 주소 후보 다수(`candidates[]` 포함) |
| `413` | `FILE_TOO_LARGE` | 첨부 용량 초과 (이미지 10MB / 텍스트 256KB) |
| `415` | `UNSUPPORTED_TYPE` | 미지원 파일 형식 (HEIC, PDF, 바이너리 등) |
| `422` | `INVALID_INPUT`, `INVALID_TIME`, `INVALID_LINK`, `TOO_MANY_FILES`, `EMPTY_INPUT`, `UNREADABLE` | 스키마·시각 역전·링크 코드·첨부 오류 |
| `502` | `VISION_UNSUPPORTED`, `VISION_FAILED` | 멀티모달 이미지 인식 모델 미지원 또는 호출 실패 |
| `503` | `MISSING_API_KEY`, `AUTH_FAILED`, `CALENDAR_ERROR` | Google OAuth 클라이언트 누락·캘린더 동기화 실패 |
| `500` | `INTERNAL_ERROR` | 서버 내부 미처리 오류 |

---

## 2. 엔드포인트 전체 요약

| 분류 | Method | 경로 | 설명 | 상태 코드 |
| --- | --- | --- | --- | --- |
| **시스템** | `GET` | `/api/health` | 서버 헬스 체크 | 200 |
| | `GET` | `/api/config` | 프론트엔드 공개 설정 (`kakao_js_key`, `schedule_backend`) | 200 |
| **대화 (Agent)** | `POST` | `/api/chat` | Agent 한 턴 실행 (JSON 또는 `multipart/form-data` 첨부) | 200 |
| | `GET` | `/api/chat/stream` | Agent 한 턴 실행 (SSE 실시간 진행 이벤트 + 최종 답변) | 200 |
| | `DELETE` | `/api/chat/{session_id}` | 대화 삭제 (LangGraph 체크포인트 + 실행 로그 삭제) | 204 |
| **면접 관리** | `GET` | `/api/interviews` | 면접 목록 조회 (`?session_id` 선택 필터) | 200 |
| | `GET` | `/api/interviews/{interview_id}` | 면접 상세 조회 (`source_quotes`, `change_history` 포함) | 200 |
| | `PATCH` | `/api/interviews/{interview_id}` | 면접 수정·확정(`confirm`) 또는 변경 안내 반영(`apply_change`) | 200 |
| **계획 관리** | `POST` | `/api/plans` | 채팅 동선 안을 이동 계획으로 저장 + 캘린더 자동 동기화 | 201 |
| | `GET` | `/api/plans` | 이동 계획 목록 조회 (날짜·출발 시각순) | 200 |
| | `GET` | `/api/plans/{plan_id}` | 이동 계획 상세 조회 (+ 계획 겹침·캘린더 충돌·경고) | 200 |
| | `PATCH` | `/api/plans/{plan_id}` | 시각·예매 상태·숙소 정보 수정 (+ 재검사 경고·캘린더 재동기화) | 200 |
| | `DELETE` | `/api/plans/{plan_id}` | 이동 계획 삭제 (+ 에이전트 캘린더 일정 정리) | 204 |
| | `POST` | `/api/plans/{plan_id}/calendar` | 계획의 면접·이동·예매 알림 일정 수동 캘린더 동기화 | 200 |
| | `POST` | `/api/plans/{plan_id}/replace-conflicts` | 겹치는 기존 개인 일정 삭제 후 새 면접·이동 일정 동기화 | 200 |
| | `DELETE` | `/api/plans/{plan_id}/calendar` | 에이전트가 캘린더에 등록한 해당 계획 일정만 제거 | 200 |
| **실행 로그** | `GET` | `/api/logs` | 실행 로그 세션 요약 목록 조회 (최근순) | 200 |
| | `GET` | `/api/logs/{session_id}` | 세션별(선택 `?run_id`) 이벤트 발생 순서 조회 | 200 |
| | `DELETE` | `/api/logs/{session_id}` | 세션 단위 실행 로그 삭제 *(수정 API 미제공)* | 204 |
| **설정·인증** | `GET` | `/api/settings` | 사용자 설정 조회 | 200 |
| | `PUT` | `/api/settings` | 사용자 설정 저장 (집 주소 자동 지오코딩) | 200 |
| | `GET` | `/api/auth/google/status` | Google OAuth 연결 상태 및 7일 만료 임박 여부 조회 | 200 |
| | `GET` | `/api/auth/google/start` | Google OAuth 2.0 동의 화면 리디렉션 | 302 |
| | `GET` | `/api/auth/google/callback` | OAuth 인가 코드 교환·토큰 저장 후 설정 화면 리디렉션 | 303 |
| **예매 브릿지** | `GET` | `/go/kobus` | 고속버스(KOBUS) 배차 목록 UTF-8 POST 자동 제출 HTML | 200 |
| | `GET` | `/go/tmoney` | 시외버스(티머니) 배차 목록 UTF-8 POST 자동 제출 HTML | 200 |

---

## 3. 도메인별 상세 API 명세

### 3.1 시스템 API

#### `GET /api/health`
- **응답 (200)**: `{"status": "ok"}`

#### `GET /api/config`
- **설명**: 브라우저 시작 시 필요한 공개 설정 반환(서버 비밀 키 미포함).
- **응답 (200)**:
  ```json
  {
    "kakao_js_key": "public_js_key_or_null",
    "schedule_backend": "local"
  }
  ```

---

### 3.2 대화 (Agent 실행) API (`/api/chat`)

#### `POST /api/chat` — Agent 한 턴 실행
- **요청 방식 1 (`application/json`)**:
  ```json
  {
    "session_id": "s_abc123def456",
    "message": "11월 24일 오후 2시 서울 강남구 테헤란로 212 면접(15시 종료), 반월당역 출발, 왕복 예산 12만 원",
    "notice_text": null
  }
  ```
  - `session_id` (선택, ≤64자): 생략 시 새 `s_<12hex>` 발급.
  - `message` (필수, 1~4,000자): 사용자 발화.
  - `notice_text` (선택, ≤20,000자): 붙여넣은 면접 안내 원문.
- **요청 방식 2 (`multipart/form-data`, 안내 첨부)**:
  - 폼 필드: `message` (필수), `session_id` (선택), `notice_text` (선택), `files` (파일 배열, 최대 4개: PNG/JPG/WEBP/GIF ≤10MB 또는 `.txt`/`.eml` ≤256KB).
  - 첨부 파일은 그래프 진입 전 `build_notice_input()`에서 텍스트로 변환되며 원본 바이트는 저장하지 않는다.
- **응답 (200 `ChatResponse`)**:
  ```json
  {
    "session_id": "s_abc123def456",
    "run_id": "r_9f8e7d6c5b4a",
    "answer": "추천 동선 안내 문장...",
    "kind": "plan",
    "response": {
      "kind": "plan",
      "answer_source": "llm",
      "recommended": { "option_id": "SAME_DAY:TRAIN:동대구->수서", "...": "..." },
      "others": [],
      "booking": { "due_date": "2026-11-17", "days_left": -3, "text": "예매 권장 기한 11/17(화) (면접 7일 전)" },
      "conflicts": { "count": 0, "moving": 0, "interview": 0 },
      "schedule_check": { "status": "OK", "events": 2 },
      "day_events": [],
      "basis": { "arrival_buffer_min": 45, "trip_type": "ROUND", "deadline_rule": "..." },
      "excluded": [],
      "evidence": [ { "tool": "get_timetable", "source": "ODsay 시간표", "ok": 4, "failed": 0, "basis": ["..."] } ]
    },
    "route_options": [ { "option_id": "SAME_DAY:TRAIN:동대구->수서", "kind": "SAME_DAY", "...": "..." } ],
    "excluded": [],
    "steps": [
      { "node": "analyze", "duration_ms": 820 },
      { "node": "analyze_post", "duration_ms": 1 },
      { "node": "plan", "duration_ms": 940 },
      { "node": "execute", "duration_ms": 610 },
      { "node": "judge", "duration_ms": 8 },
      { "node": "respond", "duration_ms": 790 }
    ],
    "replan_points": [],
    "interview_id": 1,
    "notice_input": null
  }
  ```
- **오류**: `413 FILE_TOO_LARGE`, `415 UNSUPPORTED_TYPE`, `422 INVALID_INPUT / TOO_MANY_FILES / EMPTY_INPUT / UNREADABLE`, `502 VISION_UNSUPPORTED / VISION_FAILED`.

#### `GET /api/chat/stream` — SSE 실시간 스트리밍 실행
- **Query 파라미터**: `message` (필수, 1~4,000자), `session_id` (선택, ≤64자).
- **응답 (`200 text/event-stream`)**:
  - `event: session` → `{"session_id": "s_..."}`
  - `event: step` (반복) → `{"type": "node_start|node_end|tool_call|tool_result|replan|error", "node": "...", "seq": 1, ...}` *(보안상 Tool 인자는 제외하고 이름·상태·소요 시간만 전송)*
  - `event: answer` (종료) → `ChatResponse` 전체 JSON
  - `event: error` (예외 종료) → `{"code": "INTERNAL_ERROR", "message": "답변을 만들지 못했습니다."}`

#### `DELETE /api/chat/{session_id}` — 대화 삭제
- **설명**: 해당 세션의 `execution_logs` 행과 LangGraph 메모리 스레드(`checkpointer.delete_thread`)를 삭제한다. 저장된 면접(`interviews`)과 이동 계획(`travel_plans`)은 삭제하지 않는다. 기록이 없어도 멱등하게 `204` 반환.
- **응답**: `204 No Content`

---

### 3.3 면접 관리 API (`/api/interviews`)

#### `GET /api/interviews`
- **Query 파라미터**: `session_id` (선택, ≤64자)
- **응답 (200)**: 면접 객체 배열 (`id`, `session_id`, `source`, `message_id`, `thread_id`, `company`, `start_at`, `end_at`, `location_name`, `address`, `lat`, `lng`, `dress_code`, `items_to_bring[]`, `notes`, `source_quotes{}`, `status(DRAFT|CONFIRMED)`, `change_history[]`, `created_at`, `updated_at`).

#### `GET /api/interviews/{interview_id}`
- **응답 (200)**: 면접 상세 객체 / **오류**: `404 NOT_FOUND`

#### `PATCH /api/interviews/{interview_id}` — 면접 수정·확정 및 변경 안내 반영
- **요청 Body (`InterviewPatch`, `extra="forbid"`)**:
  - **일반 수정·확정**:
    ```json
    {
      "company": "가나다전자",
      "start_at": "2026-11-24T16:00:00+09:00",
      "end_at": "2026-11-24T17:00:00+09:00",
      "location_name": "멀티캠퍼스 역삼",
      "address": "서울 강남구 테헤란로 212",
      "dress_code": "자유복장",
      "notes": "신분증 지참",
      "confirm": true,
      "session_id": "s_abc123def456"
    }
    ```
  - **변경 안내 반영**:
    ```json
    {
      "session_id": "s_abc123def456",
      "apply_change": true,
      "confirm": true
    }
    ```
- **동작**: 일시·장소가 변경되면 연결된 계획에 `needs_review = true`를 표시하고 `change_history`에 기록하며, 캘린더 연동 계획이 있으면 캘린더 일정도 새 일시로 자동 갱신한다. `session_id` 전달 시 대화 맥락의 `interview`도 동기화한다.
- **응답 (200 `InterviewOut`)**:
  ```json
  {
    "interview": { "id": 1, "status": "CONFIRMED", "...": "..." },
    "affected_plans": [ { "id": 3, "booked": true } ],
    "warnings": [ "이미 예매한 승차권은 변경·취소가 필요합니다." ],
    "replan_suggested": true
  }
  ```
- **오류**: `404 NOT_FOUND / PROPOSAL_NOT_FOUND`, `422 INVALID_INPUT / INVALID_TIME`.

---

### 3.4 이동 계획 관리 API (`/api/plans`)

#### `POST /api/plans` — 이동 계획 저장
- **요청 Body (`PlanCreate`)**:
  ```json
  {
    "session_id": "s_abc123def456",
    "interview_id": 1,
    "route_option_id": "SAME_DAY:TRAIN:동대구->수서"
  }
  ```
- **동작**: 해당 세션 마지막 상태의 `route_options`에서 동선 안을 찾아 `travel_plans`에 저장하고 캘린더 자동 동기화(`sync_plan_calendar`)를 수행한다. 다른 계획과 이동 구간이 겹쳐도 저장을 막지 않고 `overlaps[]`와 `warnings[]`로 알린다.
- **응답 (201 `PlanOut`)**:
  ```json
  {
    "plan": {
      "id": 1,
      "interview_id": 1,
      "plan_date": "2026-11-24",
      "kind": "SAME_DAY",
      "outbound_legs": [ { "mode": "CITY", "...": "..." }, { "mode": "TRAIN", "...": "..." } ],
      "outbound_depart_at": "2026-11-24T10:00:00+09:00",
      "outbound_arrive_at": "2026-11-24T12:55:00+09:00",
      "return_legs": [ { "...": "..." } ],
      "return_depart_at": "2026-11-24T15:51:00+09:00",
      "return_arrive_at": "2026-11-24T18:10:00+09:00",
      "outbound_cost_krw": 40550,
      "return_cost_krw": 40550,
      "round_trip_cost_krw": 81100,
      "lodging_cap_krw": null,
      "lodging_area": null,
      "over_budget": false,
      "needs_review": false,
      "outbound_status": "NOT_BOOKED",
      "return_status": "NOT_BOOKED",
      "booking_due_date": "2026-11-17",
      "lodging_status": null,
      "lodging_name": null,
      "check_in_date": null,
      "lodging_address": null,
      "calendar_event_ids": { "interview": "loc_...", "booking_reminder_outbound": "loc_..." },
      "created_at": "2026-11-20T15:00:00+09:00",
      "updated_at": "2026-11-20T15:00:00+09:00",
      "interview": { "id": 1, "company": "가나다전자", "start_at": "2026-11-24T14:00:00+09:00", "end_at": "2026-11-24T15:00:00+09:00", "location_name": "멀티캠퍼스 역삼", "address": "서울 강남구 테헤란로 212" }
    },
    "overlaps": [],
    "schedule_conflicts": [],
    "day_events": [],
    "warnings": [],
    "calendar_sync": {
      "synced": true,
      "backend": "로컬 일정 (면접)",
      "category": "면접",
      "author": "면접 일정 에이전트",
      "dedicated_calendar": true,
      "created": 3,
      "updated": 0,
      "deleted": 0,
      "kept": 0,
      "event_ids": { "...": "..." },
      "warnings": []
    }
  }
  ```
- **오류**: `404 NOT_FOUND / OPTION_NOT_FOUND`, `409 INTERVIEW_MISMATCH`, `422 INVALID_INPUT`.

#### `GET /api/plans` — 이동 계획 목록 조회
- **설명**: `plan_date`, `outbound_depart_at`, `id` 오름차순 반환. 목록 성능을 위해 캘린더 API는 호출하지 않는다(`schedule_conflicts: []`, `day_events: []`).
- **응답 (200)**: `PlanOut[]`

#### `GET /api/plans/{plan_id}` — 이동 계획 상세 조회
- **설명**: 계획 상세 + 계획 간 겹침(`overlaps`) + 캘린더 기존 일정 충돌(`schedule_conflicts`) + 해당 날짜 기존 일정(`day_events`) + 경고(`warnings`) 반환.
- **응답 (200)**: `PlanOut` / **오류**: `404 NOT_FOUND`

#### `PATCH /api/plans/{plan_id}` — 시각·예매 상태·숙소 정보 수정
- **요청 Body (`PlanPatch`, `extra="forbid"`, 변경 항목만 전송)**:
  ```json
  {
    "outbound_depart_at": "2026-11-24T10:15:00+09:00",
    "outbound_arrive_at": "2026-11-24T13:10:00+09:00",
    "return_depart_at": "2026-11-24T15:51:00+09:00",
    "return_arrive_at": "2026-11-24T18:10:00+09:00",
    "outbound_status": "BOOKED",
    "return_status": "NOT_BOOKED",
    "lodging_status": "ENTERED",
    "lodging_name": "역삼 스테이",
    "lodging_address": "서울 강남구 테헤란로 ...",
    "check_in_date": "2026-11-23"
  }
  ```
- **검증 및 동작**:
  - 출발 시각 ≥ 도착 시각이면 저장을 거부(`422 INVALID_TIME`).
  - 도착 기준 위반, 귀가 출발 < 면접 종료, 전날 이동 체크인 날짜 불일치, `needs_review`는 `warnings[]`로 반환.
  - 시각·예매 상태가 수정되거나 기존 캘린더 연동 ID가 있으면 캘린더를 자동 재동기화한다(`BOOKED` 전환 시 예매 알림 삭제 + 교통편 일정 등록).
- **응답 (200)**: `PlanOut` / **오류**: `404 NOT_FOUND`, `422 INVALID_INPUT / INVALID_TIME`.

#### `DELETE /api/plans/{plan_id}` — 이동 계획 삭제
- **동작**: `calendar_event_ids`가 있으면 에이전트가 만든 캘린더 일정을 먼저 정리한 뒤 DB 행 삭제.
- **응답**: `204 No Content` / **오류**: `404 NOT_FOUND`

#### 캘린더 연동 전용 엔드포인트 (확장 FR-23)
- **`POST /api/plans/{plan_id}/calendar`**: 계획의 면접·이동·예매 알림 일정을 캘린더에 수동 동기화 → `200 PlanOut` (실패 시 `404 / 422 / 503`).
- **`POST /api/plans/{plan_id}/replace-conflicts`**: 겹치는 기존 개인 일정을 삭제(`delete_conflicting_events`)한 뒤 새 일정을 동기화 → `200 PlanOut` (`calendar_sync.deleted_conflicts[]` 포함, 실패 시 `503`).
- **`DELETE /api/plans/{plan_id}/calendar`**: 에이전트가 캘린더에 만든 해당 계획의 일정만 제거 → `200 PlanOut` (실패 시 `503`).

---

### 3.5 실행 로그 관리 API (`/api/logs`, FR-14)
실행 로그는 **append-only** 정책을 따르므로 조회(`GET`)와 세션 단위 삭제(`DELETE`)만 제공한다. 수정(`PUT`/`PATCH`) 요청은 `405 Method Not Allowed`를 반환하며, DB 트리거(`execution_logs_no_update`)도 `UPDATE`를 차단한다.

#### `GET /api/logs` — 세션 요약 목록 조회
- **응답 (200 `SessionSummary[]`, 최근 활동순)**:
  ```json
  [
    {
      "session_id": "s_abc123def456",
      "started_at": "2026-11-20T15:00:01+09:00",
      "last_at": "2026-11-20T15:00:12+09:00",
      "runs": 2,
      "events": 28,
      "errors": 0,
      "replans": 1
    }
  ]
  ```

#### `GET /api/logs/{session_id}` — 세션 이벤트 순서 조회
- **Query 파라미터**: `run_id` (선택, ≤64자 — 특정 턴 실행만 필터링)
- **응답 (200 `SessionLogs`)**:
  ```json
  {
    "session_id": "s_abc123def456",
    "runs": ["r_9f8e7d6c5b4a"],
    "events": [
      {
        "session_id": "s_abc123def456",
        "run_id": "r_9f8e7d6c5b4a",
        "seq": 1,
        "ts": "2026-11-20T15:00:01+09:00",
        "type": "node_start",
        "node": "analyze",
        "payload": {}
      },
      {
        "session_id": "s_abc123def456",
        "run_id": "r_9f8e7d6c5b4a",
        "seq": 2,
        "ts": "2026-11-20T15:00:02+09:00",
        "type": "llm_decision",
        "node": "analyze",
        "payload": { "decision": "의도", "reason": "동선 계획 질문", "intent": "PLAN_ROUTE" }
      }
    ]
  }
  ```
- **오류**: `404 NOT_FOUND` (해당 세션 기록 없음)

#### `DELETE /api/logs/{session_id}` — 세션 실행 로그 삭제
- **응답**: `204 No Content` / **오류**: `404 NOT_FOUND` (삭제할 기록 없음)

---

### 3.6 사용자 설정 및 Google OAuth API

#### `GET /api/settings`
- **응답 (200 `SettingsOut`)**:
  ```json
  {
    "settings": {
      "home_address": "대구 중구 달구벌대로 2100",
      "home_lat": 35.8648,
      "home_lng": 128.5933,
      "budget_krw": 120000,
      "arrival_buffer_min": 45,
      "transfer_buffer_min": 10,
      "google_status": "CONNECTED"
    },
    "warnings": []
  }
  ```

#### `PUT /api/settings`
- **요청 Body (`SettingsIn`, `extra="forbid"`)**:
  - `home_address` (`str | null`, 1~200자), `home_lat` (`-90~90`), `home_lng` (`-180~180`) *(lat/lng는 쌍으로, `home_address`와 함께 전송)*
  - `budget_krw` (`int | null`, `0~10,000,000`, `null` 전송 시 예산 해제)
  - `arrival_buffer_min` (`int`, `30~60`), `transfer_buffer_min` (`int`, `0~30`)
- **동작**: `home_address`만 전달되면 내부적으로 `geocode_place`(T3)를 호출해 좌표를 함께 저장한다. 후보가 여러 곳(`AMBIGUOUS`)이면 저장하지 않고 `409 AMBIGUOUS_ADDRESS`와 `candidates[≤5]`를 반환한다.
- **응답 (200)**: `SettingsOut` / **오류**: `409 AMBIGUOUS_ADDRESS`, `422 INVALID_INPUT`.

#### `GET /api/auth/google/status`
- **설명**: 로컬 토큰 파일만 읽어 연결 상태와 Testing 모드 7일 만료 추정 시각을 반환한다(토큰 문자열 미포함).
- **응답 (200 `GoogleStatus`)**:
  ```json
  {
    "status": "CONNECTED",
    "issued_at": "2026-11-18T14:00:00+09:00",
    "expires_at": "2026-11-25T14:00:00+09:00",
    "expires_soon": false,
    "calendar_category_ready": true,
    "reason": null
  }
  ```

#### `GET /api/auth/google/start` & `GET /api/auth/google/callback`
- **`start`**: PKCE + 10분 TTL `state`를 생성해 Google OAuth 동의 화면(`access_type=offline`, `prompt=consent`, `gmail.readonly` + `calendar`)으로 `302` 리디렉션 (클라이언트 파일 누락 시 `503 MISSING_API_KEY`).
- **`callback`**: `?code&state` 검증 및 토큰 교환 → `GOOGLE_TOKEN_FILE` 원자적 저장 및 `user_settings` 갱신 → `303` 리디렉션(`/#/settings?google=connected` 또는 `?google=error&reason=INVALID_STATE|ACCESS_DENIED|NO_CODE|TOKEN_EXCHANGE_FAILED|SCOPES_MISSING|NO_REFRESH_TOKEN`).

---

### 3.7 예매 사이트 POST 브릿지 API (`/go`)
고속버스(KOBUS)의 GET 한글 깨짐과 시외버스(티머니)의 POST 전용 정책을 해결하기 위해, 서버가 예매 사이트를 직접 호출하지 않고 사용자 브라우저에서 UTF-8 POST 폼을 자동 제출하는 중간 HTML을 반환한다.

- **`GET /go/kobus?dep={코드≤3}&arr={코드≤3}&date={YYYYMMDD}`** → `200 text/html` (`Cache-Control: no-store`)
- **`GET /go/tmoney?dep={코드≤7}&arr={코드≤7}&date={YYYY-MM-DD}&time={HH:MM}&adults={1~9}`** → `200 text/html` (`Cache-Control: no-store`)
- **보안 및 검증**: `app/agents/terminals.py` 코드표와 날짜·시각 형식을 검증하고 모든 값을 HTML 이스케이프한다. 유효하지 않으면 `422 INVALID_LINK`.

---

## 4. SQLite 데이터 모델 및 API 검증 방법

### 4.1 테이블 요약 (`backend/app/schema.sql`)
| 테이블 | 용도 | 주요 제약 |
| --- | --- | --- |
| `user_settings` | 단일 사용자 설정 (`id=1`) | `arrival_buffer_min BETWEEN 30 AND 60` |
| `mail_records` | 처리된 Gmail `message_id`/`thread_id` | PK `message_id` |
| `interviews` | 면접 초안/확정, 원문 인용, 변경 이력 | `status IN ('DRAFT','CONFIRMED')`, JSON 유효성 |
| `travel_plans` | 이동 계획, 예매 상태, 숙소, 캘린더 ID | FK `interview_id`, `kind IN ('SAME_DAY','OVERNIGHT','BUDGET')` |
| `execution_logs` | 세션·실행 단위 이벤트 로그 | `UNIQUE(run_id, seq)`, `BEFORE UPDATE` 금지 트리거 |
| `schedule_events` | 로컬 캘린더 백엔드(`local`) 일정 | `end_at > start_at` |
| `cache_entries` | 외부 REST API 응답 캐시 | PK `key`, `expires_at` TTL |

### 4.2 검증 실행 방법
- **자동화 테스트 (`pytest`)**: `backend/`에서 `.\.venv\Scripts\pytest` 실행 (Tool, Agent, API, Repository, EventBus 전체 단위·E2E 테스트 통과 확인).
- **Postman CLI 컬렉션**: `backend/postman/interview-scheduler.postman_collection.json`으로 헬스 체크 → S1 동선 → 편도/왕복 전환 → 면접 확인 → 계획 저장/예매 완료 → 로그 조회·405 수정 차단 → 설정/오류 케이스 → 정리(계획·로그 삭제)까지 일괄 검증 가능.
