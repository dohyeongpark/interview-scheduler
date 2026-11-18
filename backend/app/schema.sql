-- SPEC §6.3 데이터 모델. 시각은 ISO 8601 문자열(Asia/Seoul, +09:00), JSON 은 TEXT.
-- anomaly_reports(확장 FR-20)는 MVP 범위 밖이라 만들지 않는다.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS user_settings (
    id                      INTEGER PRIMARY KEY CHECK (id = 1),   -- 단일 사용자
    home_address            TEXT,
    home_lat                REAL,
    home_lng                REAL,
    budget_krw              INTEGER,                              -- 왕복 기준
    arrival_buffer_min      INTEGER NOT NULL DEFAULT 45 CHECK (arrival_buffer_min BETWEEN 30 AND 60),
    transfer_buffer_min     INTEGER NOT NULL DEFAULT 10,
    google_status           TEXT    NOT NULL DEFAULT 'DISCONNECTED'
                                    CHECK (google_status IN ('CONNECTED', 'DISCONNECTED')),
    google_token_issued_at  TEXT
);

CREATE TABLE IF NOT EXISTS mail_records (
    message_id    TEXT PRIMARY KEY,
    thread_id     TEXT NOT NULL,
    received_at   TEXT NOT NULL,
    notice_type   TEXT,          -- PLAN §1.1 분류 값
    processed_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_mail_records_thread ON mail_records(thread_id);

CREATE TABLE IF NOT EXISTS interviews (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      TEXT NOT NULL,
    source          TEXT NOT NULL CHECK (source IN ('PASTE', 'MAIL')),
    message_id      TEXT,
    thread_id       TEXT,
    company         TEXT,
    start_at        TEXT,
    end_at          TEXT,        -- 없으면 "종료 미확인"
    location_name   TEXT,
    address         TEXT,
    lat             REAL,
    lng             REAL,
    dress_code      TEXT,
    items_to_bring  TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(items_to_bring)),
    notes           TEXT,
    source_quotes   TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(source_quotes)),
    status          TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT', 'CONFIRMED')),
    change_history  TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(change_history)),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_interviews_thread  ON interviews(thread_id);
CREATE INDEX IF NOT EXISTS idx_interviews_company ON interviews(company, start_at);

CREATE TABLE IF NOT EXISTS travel_plans (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    interview_id          INTEGER NOT NULL REFERENCES interviews(id),
    plan_date             TEXT NOT NULL,
    kind                  TEXT NOT NULL CHECK (kind IN ('SAME_DAY', 'OVERNIGHT', 'BUDGET')),
    outbound_legs         TEXT NOT NULL CHECK (json_valid(outbound_legs)),
    outbound_depart_at    TEXT NOT NULL,
    outbound_arrive_at    TEXT NOT NULL,
    return_legs           TEXT CHECK (return_legs IS NULL OR json_valid(return_legs)),
    return_depart_at      TEXT,
    return_arrive_at      TEXT,
    outbound_cost_krw     INTEGER,      -- NULL = 판단 보류 (요금 없는 구간)
    return_cost_krw       INTEGER,
    round_trip_cost_krw   INTEGER,
    lodging_cap_krw       INTEGER,
    lodging_area          TEXT,
    over_budget           INTEGER NOT NULL DEFAULT 0 CHECK (over_budget IN (0, 1)),
    needs_review          INTEGER NOT NULL DEFAULT 0 CHECK (needs_review IN (0, 1)),
    outbound_status       TEXT NOT NULL DEFAULT 'NOT_BOOKED' CHECK (outbound_status IN ('NOT_BOOKED', 'BOOKED')),
    return_status         TEXT NOT NULL DEFAULT 'NOT_BOOKED' CHECK (return_status IN ('NOT_BOOKED', 'BOOKED')),
    booking_due_date      TEXT NOT NULL,  -- 면접일 − 7일
    lodging_status        TEXT CHECK (lodging_status IS NULL OR lodging_status IN ('NOT_BOOKED', 'ENTERED', 'VERIFIED')),
    lodging_name          TEXT,
    check_in_date         TEXT,
    lodging_address       TEXT,
    calendar_event_ids    TEXT CHECK (calendar_event_ids IS NULL OR json_valid(calendar_event_ids)),
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_travel_plans_interview ON travel_plans(interview_id);
CREATE INDEX IF NOT EXISTS idx_travel_plans_date      ON travel_plans(plan_date);

-- 실행 로그: INSERT 와 세션 단위 DELETE 만 허용 (FR-13, FR-14)
CREATE TABLE IF NOT EXISTS execution_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT    NOT NULL,
    run_id      TEXT    NOT NULL,
    seq         INTEGER NOT NULL,
    ts          TEXT    NOT NULL,
    type        TEXT    NOT NULL CHECK (type IN
                    ('node_start', 'node_end', 'tool_call', 'tool_result', 'llm_decision', 'replan', 'error')),
    node        TEXT,
    payload     TEXT    NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
    UNIQUE (run_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_execution_logs_session ON execution_logs(session_id, run_id, seq);

CREATE TRIGGER IF NOT EXISTS execution_logs_no_update
BEFORE UPDATE ON execution_logs
BEGIN
    SELECT RAISE(ABORT, 'execution_logs is append-only');
END;

-- 로컬 캘린더 (FR-23 LocalScheduleStore). Google Calendar 로 바꿔도 입출력 형식은 같다.
-- created_by_agent = 0 인 행은 사용자의 기존 일정을 흉내 낸 것 (개발·시연용)
CREATE TABLE IF NOT EXISTS schedule_events (
    id                TEXT PRIMARY KEY,
    title             TEXT NOT NULL,
    start_at          TEXT NOT NULL,     -- 종일 일정은 그날 00:00
    end_at            TEXT NOT NULL,     -- 종일 일정은 다음 날 00:00 (끝 제외)
    all_day           INTEGER NOT NULL DEFAULT 0 CHECK (all_day IN (0, 1)),
    created_by_agent  INTEGER NOT NULL DEFAULT 0 CHECK (created_by_agent IN (0, 1)),
    kind              TEXT,              -- 에이전트 일정: booking_reminder_outbound | booking_reminder_return | outbound | return
    plan_id           INTEGER,
    description       TEXT,
    reminder_minutes  INTEGER,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    CHECK (end_at > start_at)
);
CREATE INDEX IF NOT EXISTS idx_schedule_events_range ON schedule_events(start_at, end_at);
CREATE INDEX IF NOT EXISTS idx_schedule_events_plan  ON schedule_events(plan_id);

CREATE TABLE IF NOT EXISTS cache_entries (
    key            TEXT PRIMARY KEY,
    api            TEXT NOT NULL,
    response_json  TEXT NOT NULL CHECK (json_valid(response_json)),
    created_at     TEXT NOT NULL,
    expires_at     TEXT NOT NULL
);
