# 면접 이동 플래너 — 스펙

- 상태: 초안 v2.2 (2026-11-19)
- 근거 문서
  - [면접 스케줄링 에이전트 기획서](https://claude.ai/artifact/5biuz4xHpZLiZrtLSR7HT3) (2026-11-16 기준)
  - 1단계(MVP) 스펙 초안 v1 (2026-11-17)
- 이 문서는 v1 스펙을 기획 항목(도메인·시나리오·Tool·Agent·저장 구조·요구사항·검증)과 요구사항 번호(FR-01~FR-23, NFR-01~NFR-07) 순서로 다시 구성했습니다.

표시 규칙
- **[가정]**: 기획서에 없어서 이 문서에서 정한 값
- **[미정]**: 아직 정하지 않은 값. [12. 미정 사항](#12-미정-사항)에 모았습니다.
- **[변경]**: v2 구조에 맞추려고 v1에서 바꾼 곳
- **[결정]**: 2026-11-18에 확정한 값

---

## 0. 변경 이력

### 0.0 v2.2 추가 (2026-11-19)

| 항목 | 결정 | 반영 위치 |
| --- | --- | --- |
| 안내 첨부 입력 | Gmail(T6)은 OAuth Testing 상태라 등록한 테스트 계정만 쓸 수 있음 → 누구나 쓸 수 있게 **스크린샷(PNG·JPG·WEBP)·`.txt`·`.eml` 첨부**를 받음. 2단계 "스크린샷 인식"을 MVP로 당김 | §2.2, §6.4, §6.5, §9 |
| 스크린샷 처리 | 멀티모달 LLM은 글자를 **그대로 옮겨 적기만** 하고, 분류·추출은 기존 `analyze`(EXTRACT_MODEL)가 함 → `source_quote`를 옮겨 적은 글과 대조할 수 있음. 모델은 `VISION_MODEL`(비우면 `EXTRACT_MODEL`) | `app/agents/notice_input.py` |
| 첨부 제한 | 4개, 이미지 10MB·텍스트 256KB, 합친 원문 20,000자. 형식은 파일 앞 바이트로 판정. HEIC·PDF는 안내 후 거부. 원본은 저장하지 않음(NFR-02) | 같은 파일 |

### 0.1 v2.1 결정 사항 (2026-11-18)

| 항목 | 결정 | 반영 위치 |
| --- | --- | --- |
| 외부 API 3종 | ODsay, Google API(Gmail·Calendar), 카카오 로컬 API | §1.1, §4.3 |
| LLM | OpenAI API. 개발·테스트는 SSAFY GMS(OpenAI 호환 엔드포인트) | §8.2 |
| 도착 여유 시간 기본값 | 45분 | §5.2 |
| 환승 여유 시간 | 10분 | §5.2 |
| 예산 기준 | **왕복**. 귀가편 교통비를 계산에 넣음. 대화로 편도로 바꾸면 가는 편만 예산과 비교 **[변경 2026-11-19]** | §2.1, §5.2, §6.3 |
| `plan` 노드 | LLM이 작업 목록을 만들고, 코드가 검증 | §5.1, §5.4 |
| 교통편 예매 시점 | 면접 최소 7일 전. "교통편 예매하기" 일정을 면접 7일 전에 등록 | §4.4 L2, §6.3 |
| 면접 변경 안내 | 새로 만들지 않고 **기존 `Interview`를 갱신** | §2.2, §2.6, §6.3 |
| 예약 링크의 날짜·구간 조건 | 확인 필요(1일차 기획 검증 항목) | §10, §12 |

### 0.2 v1 대비 바뀐 점

| 항목 | v1 | v2 | 이유 |
| --- | --- | --- | --- |
| 진입 방식 | Gmail 주기 조회가 기본, 붙여넣기는 보조 | 대화 화면 붙여넣기와 **대화로 요청하는 Gmail 검색 Tool** | 대화 요청 중심 구조로 설계. 백그라운드 폴링은 Agent 실행 흐름 밖에 있음 |
| UI | 미정 | FastAPI 백엔드 + **Vue 3** 웹 프론트엔드(대화 화면, 계획 관리 화면) **[결정 2026-11-19]** | FR-17, FR-18 |
| 실행 구조 | 모듈 파이프라인 | LangGraph 메인 Agent(분석 → 계획 → 실행 → 판단 → 응답) + 로깅 서브 Agent | FR-05~FR-13, 노드 구성을 그래프로 드러내기 위함 |
| 캘린더 | 필수 기능 | 확장 FR-23. 로컬 저장소 구현체 먼저, Google Calendar로 교체 | 캘린더 연동은 핵심 흐름이 완성된 뒤 붙이는 확장 기능으로 둠 |
| 숙박비 | 더미 가격표로 추정 | **예산에서 역산한 숙박비 상한**을 제시. 더미 가격표 삭제 | FR-08: 외부 API로 확인할 수 없는 값은 임의로 정하지 않음 |
| 면접 종료 시각 | 없으면 시작 + 1시간으로 가정 | 없으면 "종료 미확인"으로 두고, 면접 이후 구간은 판정하지 않음 | FR-08 |
| 예산 | 기준 미정(편도 계산) | 왕복 | v2.1 결정 |
| 변경 안내 | 2단계 | 기존 `Interview` 갱신 + 연결 계획 재검토 표시 | v2.1 결정 |
| 저장 결과물 | `RoutePlan`·`Booking` 내부 데이터 | 사용자가 저장·조회·수정·삭제하는 **이동 계획** | FR-15, FR-16 |
| 실행 로그 | 없음 | 세션 단위 실행 로그 저장·조회·삭제(수정 불가) | FR-12~FR-14 |
| 재계획 | 자연어 조정 시에만 재탐색 | 제약을 충족하는 안이 없으면 자동 재계획, 상한 3회 | FR-09, NFR-04 |

---

## 1. 도메인 확정

**도메인**: 다른 지역으로 면접을 보러 가는 구직자의 이동·숙박 계획.

### 1.1 외부 API **[결정]**

| # | 제공사 | API | 주는 정보 | 맡는 Tool | 이용 조건 |
| --- | --- | --- | --- | --- | --- |
| A1 | ODsay | 대중교통 길찾기(도시 간·도시 내), 열차·KTX / 고속·시외버스 운행정보 | 도시 간 수단·터미널 쌍, 시내 경로·소요 시간, 편명·시각·요금 | `search_intercity_routes`, `get_timetable`, `search_city_route` | Basic 무료 하루 30건, Flex 건당 25원(VAT 별도) 후불. 모든 API 단가 동일 |
| A2 | Google | Gmail API | 면접 안내 메일 검색·본문 | `search_interview_mails` | OAuth. Testing 모드: 테스트 사용자만, refresh token 7일 만료. `gmail.readonly`는 restricted scope(공개 서비스는 검증·보안 평가 필요) |
| A2 | Google | Calendar API (확장 FR-23) | 기존 일정 조회, 계획 일정 등록 | `list_schedule`, `register_plan_to_calendar` | `calendar.events`는 sensitive scope. 기존 일정 수정 금지(서비스 정책) |
| A3 | 카카오 | 카카오 로컬 API | 주소·장소 → 좌표, 숙박 카테고리 장소 목록 | `geocode_place`, `search_lodging_area` | 반경·결과 수 제한 확인 필요 |

- 3종을 제공사 기준으로 세면 ODsay·Google·카카오, 주는 정보 기준으로 세면 교통·메일(일정)·장소입니다. 어느 기준으로 세도 3종이 됩니다.
- Gmail이 필수 외부 API가 되었으므로 1일차에 OAuth 설정과 실제 호출을 확인합니다(§10).

### 1.2 Tool 결과를 제약과 비교해야 답할 수 있는 요청

| # | 요청 | 비교하는 것 | LLM만으로 답하면 틀리는 점 (2.7) |
| --- | --- | --- | --- |
| R1 | "다음 주 화요일 오전 10시 서울 강남 면접인데 대구에서 어떻게 가?" | 열차 도착 + 시내 이동 ≤ 면접 시작 − 45분 | 실제 편명·시각·요금을 지어냄 |
| R2 | "첫차는 무리야, 7시 반 이후에 출발하고 싶어" | 출발 시각 제약 vs 시간표 | 시간표에 없는 편을 추천함 |
| R3 | "왕복 교통비랑 숙박 합쳐서 15만 원 안에서 전날 가고 싶어" | 왕복 교통비 + 숙박비 상한 ≤ 예산 | 요금·숙박비를 근거 없이 추정함 |
| R4 | "메일함에 온 면접 안내로 계획 짜줘" | 메일에서 추출한 일시·장소 → R1과 같은 비교 | 메일 내용을 모름 |
| R5 | "그날 오후 3시에 다른 일정 있는데 괜찮아?" (확장 FR-23) | 이동 구간 vs 기존 일정 | 사용자 일정을 모름 |

### 1.3 저장할 결과물

**이동 계획(`TravelPlan`)**: 면접 정보 + 선택한 동선(가는 편·귀가편) + 왕복 비용 + 숙소 후보 지역 + 예매 상태. 사용자가 저장·조회·수정·삭제합니다(§6.3).

### 1.4 면책 안내

건강·금융처럼 전문가 조언이 필요한 도메인이 아니므로 별도 면책 문구는 두지 않습니다. 대신 화면에 다음을 표시합니다.
- "잔여석과 실제 숙박 요금은 확인하지 못했습니다. 예매 페이지에서 확인하세요."
- 요금은 조회 시점 운행정보 기준이며 바뀔 수 있다는 안내

---

## 2. 서비스 시나리오

### 2.1 조건 분류

| 분류 | 항목 | 출처 |
| --- | --- | --- |
| 기준 조건 | 면접 날짜·시각, 면접 장소, 출발지(= 귀가지) | 면접 안내 원문, 사용자 설정 |
| 선호 조건 | 이동 수단(열차/버스), 숙박 여부, 숙소 유형, **왕복/편도**(기본 왕복) | 대화 |
| 제약 조건 | 도착 여유 시간(기본 45분), 가장 이른 출발 시각, **왕복 예산 상한**, 최대 환승, 기존 일정(확장) | 사용자 설정, 대화, 캘린더 |

왕복/편도 (`trip_type`) **[결정 2026-11-19]**
- 기본은 왕복. "편도로", "돌아오는 건 알아서 할게", "끝나고 서울에서 약속 있어" 같은 말이면 편도로 바꾸고, "왕복으로"면 되돌린다.
- 편도면 귀가 작업(귀가편 시간표, 귀가 시내 구간)을 만들지 않고, 귀가편은 "편도로 정하지 않음"(`NOT_NEEDED`)으로 둔다.
- 선호는 그 대화(세션)에서만 유지한다. 새 대화는 다시 왕복으로 시작한다(면접마다 일정이 달라서).
- 귀가편 출발 시각은 열차·버스 출발 시각 그대로 보여 준다. 면접 뒤 일정은 사람마다 달라 면접장 출발 시각을 정하지 않는다.

### 2.2 의도 분류

| 의도 | 예 | 부르는 Tool |
| --- | --- | --- |
| `PARSE_NOTICE` 면접 안내 분석 | 안내 메일·문자 붙여넣기, 스크린샷·`.txt`·`.eml` 첨부(v2.2) | 없음(첨부는 글자 옮겨 적기 → LLM 추출) → `geocode_place` |
| `FETCH_MAIL` 메일 확인 | "면접 메일 왔는지 봐줘" | `search_interview_mails` → (분석) → `geocode_place` |
| `PLAN_ROUTE` 동선 계획 수립 | "어떻게 가?" | `geocode_place` → `search_intercity_routes` → `get_timetable`(가는 편·귀가편) → `search_city_route` (+ `search_lodging_area`) |
| `ADJUST` 조건 변경 | "전날 가긴 싫어" | 캐시된 결과 재사용, 시내 구간이 바뀔 때만 `search_city_route` |
| `FACT_QUERY` 사실 조회 | "KTX 대구→서울 몇 시간 걸려?", "이 회사 뭐 하는 곳이야?"(확장 RAG) | `get_timetable` 또는 `search_company_docs` |
| `SMALL_TALK` 그 밖의 대화 | 인사, 사용법 | 없음(계획 단계 건너뜀) |

`PARSE_NOTICE`·`FETCH_MAIL`의 분석 결과는 다음 중 하나로 분류합니다.

| 분류 | 처리 |
| --- | --- |
| `CONFIRMED` 면접 확정 | 새 `Interview` 초안 → 사용자 확인 |
| `CHANGE_NOTICE` 면접 변경 안내 **[결정]** | 기존 `Interview`를 찾아 갱신(§2.6) |
| `RESCHEDULE_REQUEST` 일정 조율 요청 | 사용자에게 알림만(회신 초안은 2단계) |
| `RESULT_OR_OTHER`, `AD_NEWSLETTER` | 무시 |
| `UNCERTAIN` 판단 불가 | "면접 안내인가요?" 질문 |

계획 저장, 예매 완료 표시, 숙소 정보 입력은 사용자가 이미 정한 값을 다루므로 **의도·Tool로 두지 않고 화면 버튼 → 백엔드 API**로 처리합니다(§3 원칙).

### 2.3 되묻는 요청

Tool을 부르기 전에 되묻습니다.
- 면접 시각이 없음 → 도착 기준 시각을 계산할 수 없음
- 면접 장소가 없거나 `geocode_place`가 `AMBIGUOUS` → 어느 곳인지 질문
- 출발지가 설정되지 않음
- 안내 원문이 면접 안내인지 판단 불가(`UNCERTAIN`)
- `CHANGE_NOTICE`인데 갱신할 기존 면접을 하나로 특정할 수 없음 → 어느 면접인지 질문

### 2.4 재계획이 일어나는 요청

"오전 9시 서울 면접, 7시 반 이후 출발" → 대구발 07:30 이후 열차·버스로는 08:15(= 09:00 − 45분)까지 도착 불가 → 재계획(§5.4)에서 전날 이동 안을 추가해 충족. "당일 이동만"을 붙이면 전날 이동도 막혀 상한까지 재계획한 뒤 조건 완화를 제안한다(S3와 같은 경우).

### 2.5 같은 날짜에 시간이 겹치는 계획

같은 날 두 회사 면접처럼 이동 구간(가는 편 출발 ~ 귀가편 도착, 귀가편이 없으면 면접 시작 또는 종료까지)이 겹치는 계획이 이미 있으면 **저장은 하고** 겹치는 계획 목록을 저장 결과와 함께 돌려줍니다(FR-15).

### 2.6 면접 변경 안내 처리 **[결정]**

1. **기존 면접 찾기**: 아래 순서로 찾습니다.
   1. 메일이면 Gmail `thread_id`가 같은 `Interview`
   2. 회사명이 같고 면접 일시가 아직 지나지 않은 `Interview` **[가정]**
   - 후보가 0개면 `CONFIRMED`처럼 새로 만들지 묻고, 2개 이상이면 어느 면접인지 묻습니다.
2. **변경 내용 확인**: 바뀐 필드만 "이전 값 → 새 값 + 원문 인용"으로 보여주고, 사용자가 확인한 뒤 갱신합니다(v1 §4.2와 같은 원칙).
3. **연결된 계획 처리**:
   - 일시·장소가 바뀌었으면 연결된 `TravelPlan`에 `needs_review = true`를 표시하고, 동선 재계획을 제안합니다.
   - 예매 완료 상태였으면 "기존 승차권 변경·취소가 필요합니다"라고 경고합니다. 승차권 변경은 사용자가 예매 서비스에서 직접 합니다.
   - 에이전트가 만든 캘린더 일정이 있으면 새 일시로 고칩니다(확장 FR-23).
4. 갱신 이력은 `Interview.change_history`에 남깁니다.

---

## 3. 기능 분류: Tool / Agent / 실행 흐름 / 백엔드

다음 원칙에 따라 나눕니다.
- **Tool**: 외부 API나 서버 기능을 감싸고, **Agent가 언제 부를지 판단**해야 하는 것
- **Agent**: LLM 판단이 들어가거나 실행 흐름을 바꾸는 단계
- **실행 흐름(비-Tool)**: 모델 판단이 필요 없는 계산. 메인 Agent의 노드가 코드로 직접 수행
- **백엔드 API**: 사용자가 이미 정한 값을 다루는 작업

| v1 기능 | 세부 기능 | 분류 | 담당 | 요구사항 |
| --- | --- | --- | --- | --- |
| §4.1 메일 감지 | 면접 메일 검색 | **Tool (외부 API)** | `search_interview_mails` | FR-01 |
| | 면접 안내 분류(확정/변경/조율/기타) | **Agent** | 분석 노드(LLM) | FR-05, FR-12 |
| | 변경 안내 → 기존 면접 매칭 | 실행 흐름 | 분석 노드 후처리(코드) | FR-10 |
| | 주기 조회·인증 만료 감지 | 범위 밖 **[변경]** | — | — |
| §4.2 정보 추출 | 필드 추출 + 원문 인용 | **Agent** | 분석 노드(LLM 구조화 출력) | FR-05 |
| | 장소 → 좌표 | **Tool (외부 API)** | `geocode_place` | FR-04 |
| | 사용자 확인·수정 | 백엔드 API + 화면 | `PATCH /interviews/{id}` | FR-16 |
| §4.3 동선 생성 | 도시 간 후보 수단 조회 | **Tool (외부 API)** | `search_intercity_routes` | FR-02 |
| | 편명·시각·요금 조회(가는 편·귀가편) | **Tool (외부 API)** | `get_timetable` | FR-03 |
| | 시내 구간 조회 | **Tool (외부 API)** | `search_city_route` | FR-04 |
| | Tool 호출 순서와 2~3개 안 구성(당일/전날/저가) | **Agent** | 계획 노드(LLM) | FR-06 |
| | 여유 시간 역산, 귀가편 선택, 앞뒤 대안 편 선택 | 실행 흐름 | 판단 노드(코드) | FR-08 |
| | 왕복 비용 합계·예산 비교 | 실행 흐름 | 판단 노드(코드) | FR-08 |
| §4.4 충돌 확인 | 기존 일정 조회 | **Tool (외부 API, 확장)** | `list_schedule` | FR-23 |
| | 이동 구간과 겹침 판정 | 실행 흐름 | 판단 노드(코드) | FR-08, FR-23 |
| | 충돌 조정 필요 알림 (답변 문장·카드 배지·계획 상세) | 실행 흐름 | 응답 노드·계획 API (코드가 판정, LLM 은 문장만) | FR-23 |
| §4.5 자연어 조정 | 발화 → 제약 JSON | **Agent** | 분석 노드(LLM) | FR-05, FR-10 |
| | 바뀐 제약만 갱신 | **Agent** | 메모리(그래프 상태) | FR-10 |
| | 제약 불충족 시 재탐색 | **Agent** | 판단 노드 → 계획 노드(LLM) | FR-09 |
| §4.6 숙소 추천 | 숙박 밀집 지역 조회 | **Tool (외부 API)** | `search_lodging_area` | FR-04 |
| | 숙박비 상한 역산 | 실행 흐름 **[변경]** | 판단 노드(코드) | FR-08 |
| | 숙박 앱 검색 링크 생성 | 실행 흐름 | 응답 노드(템플릿) | FR-11 |
| §4.7 예매 추적 | 예매 완료 표시(가는 편·귀가편), 시각 직접 수정 | 백엔드 API + 화면 | `PATCH /plans/{id}` | FR-16 |
| | 수정 시각의 여유 시간 재검사 | 백엔드(판단 함수 재사용) | `PATCH /plans/{id}` 응답의 경고 | FR-16 |
| | 숙소 정보 입력, 체크인 날짜 검토 | 백엔드 API + 화면 | `PATCH /plans/{id}` | FR-16 |
| | 캘린더에 예매 알림·교통편 일정 등록 | **Tool (외부 API, 확장)** | `register_plan_to_calendar` | FR-23 |
| §7 예약 링크 | 코레일·SRT·고속버스 링크 | 실행 흐름 | 응답 노드(템플릿) | FR-11 |
| §6 캐시 | 응답 캐시 | Tool 내부 공통 계층 | `ResponseCache` | FR-09 (재사용) |
| (신규) | 이벤트 발행 | 실행 흐름 | `EventBus` | FR-12 |
| (신규) | 실행 로그 수집·저장 | **로깅 서브 Agent (LLM 없음)** | `LoggingAgent` | FR-13 |
| (신규) | 회사 정보 질문 | **Tool (로컬 서버 API, 확장)** | `search_company_docs` | FR-22 |
| (신규) | 이상 징후 판정·진단 | **로깅 Agent (확장)** | `AnomalyChecker` | FR-20 |

> Calendar Tool은 F3023의 "로컬 저장소 구현체 → Google Calendar 교체" 요구 때문에 구현체가 두 개입니다. 로컬 구현체일 때는 로컬 서버 API 툴, Google 구현체일 때는 외부 API 툴로 동작하며, 입출력 형식은 같습니다.

---

## 4. Tool 설계 (FR-01~FR-04)

### 4.1 공통 응답 형식

모든 Tool은 예외를 밖으로 던지지 않고 다음 형식으로 답합니다.

```json
{ "ok": true,  "data": { ... }, "meta": { "cached": true, "basis": "평일 시간표" } }
{ "ok": false, "error": { "code": "NO_RESULT", "message": "..." } }
```

- `meta.basis`: 요청한 기준과 실제 조회 기준이 다를 때 밝힙니다(FR-02). 예) 요청은 "11/24(화)", 조회는 "평일 정적 시간표".

### 4.2 실패 코드

| 코드 | 뜻 | 재계획 | Worker LLM 재시도(FR-21) |
| --- | --- | --- | --- |
| `INVALID_INPUT` | 필수 인자 누락·형식 오류 | × (되묻기) | × |
| `MISSING_API_KEY` | 키 없음 | × (설정 안내) | × |
| `AUTH_FAILED` | 키 오류·OAuth 만료 | × (재연결 안내) | × |
| `NO_RESULT` | 검색 결과 없음 | ○ | ○ (인자 수정) |
| `AMBIGUOUS` | 장소 후보가 여러 개 | × (되묻기) | × |
| `NO_SERVICE` | 해당 구간 운행 없음 | ○ (다른 수단) | × |
| `NO_FARE` | 시각은 있으나 요금 없음 | — (판단 보류 표시) | × |
| `RATE_LIMITED` | 호출 한도 초과 | × | × |
| `UPSTREAM_ERROR` / `TIMEOUT` | 외부 서버 오류 | × (1회 재시도 후 안내) | × |
| `NO_INDEX` | RAG 색인 없음(확장) | × | × |
| `NOT_FOUND` | 계획 ID 없음(확장 캘린더) | × | × |

### 4.3 외부 API 툴 (필수)

Agent에 넘기는 `description`은 기능이 아니라 **언제 쓰는지**를 적습니다.

**T1 `search_intercity_routes`** — FR-02 후보 조회 (ODsay)
- 설명: "출발 도시와 면접 도시가 다를 때, 어떤 도시 간 수단(KTX/SRT/고속버스/시외버스)과 터미널 쌍이 있는지 처음 확인할 때 쓴다."
- 입력: `origin {lat, lng}`, `destination {lat, lng}`
- 출력: `candidates[] {mode, from_terminal {id, name, lat, lng}, to_terminal {...}, duration_min, base_fare_krw}`
- 다음 Tool로: `from_terminal.id`, `to_terminal.id`, `mode` → T2 / 터미널 좌표 → T4
- 귀가편은 같은 터미널 쌍을 뒤집어 T2에 넘깁니다. T1을 다시 부르지 않습니다.
- **같은 도시 판정 [변경 2026-11-20]**: ODsay 가 시내(`searchType` 0)로 답하면 같은 도시(`same_city=true`)로 본다. 단 ODsay 는 구미→대구처럼 광역 시내버스가 이어지는 구간도 시내로 답하므로(145분·48km 시내버스 환승),
  시내 최단 경로가 **100분 이상 또는 40km 이상**이면 `SearchType=1`로 도시 간 후보를 다시 조회하고, 후보가 있으면 도시 간으로 본다(없으면 같은 도시).

**T2 `get_timetable`** — FR-03 상세정보 조회 (ODsay)
- 설명: "도시 간 수단이 정해진 뒤, 가는 편과 귀가편의 실제 출발·도착 시각과 요금을 확인해 여유 시간과 예산을 판단해야 할 때 쓴다."
- 입력: `mode`, `from_terminal_id`, `to_terminal_id`, `date`(생략 시 **[가정]** 면접 날짜, 그것도 없으면 오늘)
- 출력: `services[] {service_no, train_or_bus_type, depart_at, arrive_at, fare_krw | null, seat_class}`, `meta.basis`(평일/주말)
- 요금이 비면 `fare_krw: null`로 두고 그 편은 예산 판단에서 "판단 보류"로 남깁니다(FR-03 — 임의로 채우지 않음).

**T3 `geocode_place`** — FR-04 보조 정보 (카카오 로컬)
- 설명: "면접 장소·출발지·숙소 주소를 좌표로 바꿔야 할 때 쓴다. 결과가 여러 곳이면 사용자에게 되물어야 한다."
- 입력: `query`(주소 또는 장소명)
- 출력: `places[] {name, address, lat, lng, place_url}`. 2곳 이상이고 구분할 수 없으면 `AMBIGUOUS`, 0곳이면 `NO_RESULT`

**T4 `search_city_route`** — FR-04 보조 정보 (ODsay)
- 설명: "출발지→출발 터미널, 도착 터미널→면접장(또는 숙소), 귀가 때 면접장→터미널, 터미널→집처럼 도시 안 이동 시간이 필요할 때 쓴다."
- 입력: `from {lat, lng}`, `to {lat, lng}`
- 출력: `duration_min`, `transfers`, `fare_krw`, `legs[] {mode, name, duration_min}`
- 귀가 방향도 따로 호출합니다. 가는 방향 결과를 뒤집어 쓰지 않습니다(FR-08).

**T5 `search_lodging_area`** — FR-04 보조 정보 (카카오 로컬)
- 설명: "전날 이동 + 숙박 안을 만들 때, 면접장이나 도착 터미널 근처에 숙소가 모여 있는지 확인할 때 쓴다."
- 입력: `center {lat, lng}`, `radius_m`(기본 **[가정]** 1000)
- 출력: `count`, `samples[] {name, address, place_url}` (가격 없음)
- 숙소와 가격을 임의로 묶지 않습니다(FR-08과 같은 원칙: 확인할 수 없는 값은 지어내지 않음).

**T6 `search_interview_mails`** — 면접 안내 확보 (Gmail) **[결정: 필수]**
- 설명: "사용자가 메일함에서 면접 안내를 찾아 달라고 하거나, 붙여넣은 내용 없이 메일 기준으로 계획을 짜 달라고 할 때 쓴다."
- 입력: `since`(기본 **[가정]** 7일 전), `keywords`(기본 `면접 OR 인터뷰 OR interview OR 전형`), `max_results`(기본 20, 최대 20 — 거를 것을 감안해 넉넉히) **[변경 2026-11-19]**
- 출력: `mails[] {message_id, thread_id, subject, sender, received_at, body_excerpt, list_unsubscribe}`. 결과가 없으면 `NO_RESULT`
- 검색어에 단어만 맞는 메일(채용 공고·뉴스레터·결과 안내)이 섞이므로 이 Tool 은 거르지 않고, 거르기는 `judge` 노드가 한다(§5.2 메일 가려내기). `list_unsubscribe` 는 뉴스레터 헤더 유무
- 이미 처리한 `message_id`는 결과에 `processed: true`로 표시합니다.
- OAuth 만료는 `AUTH_FAILED` → 화면에 "Google 다시 연결" 표시.

### 4.4 확장 Tool

**L1 `list_schedule`** — FR-23
- 입력: `from_at`, `to_at` / 출력: `events[] {title, start_at, end_at, all_day, created_by_agent}`
- 구현체: `LocalScheduleStore`(SQLite) → `GoogleCalendarStore`. 입출력 형식은 같게 유지

**L2 `register_plan_to_calendar`** — FR-23
- 입력: `plan_id` **하나만**. 제목·시각은 서버가 `TravelPlan`에서 읽어 모델이 값을 지어내지 못하게 합니다.
- 동작:
  - 예매 상태가 `NOT_BOOKED`인 편마다 "교통편 예매하기" 알림 일정을 만듭니다.
    - 일정 날짜: **면접일 7일 전 [결정]**, 시각 09:00 **[가정]**, 알림은 일정 시각에 울림 **[가정]**
    - 면접까지 7일이 남지 않았으면 등록 시점 바로 다음 정시로 잡고, "권장 예매 시점(7일 전)이 지났습니다"라고 표시합니다.
  - `BOOKED`가 되면 교통편 일정(가는 편·귀가편)을 만들고 알림 일정을 지웁니다.
  - 면접이 변경되면(§2.6) 에이전트가 만든 일정만 새 일시로 고칩니다.

**L3 `search_company_docs`** — FR-22
- 설명: "면접 볼 회사의 사업·재무처럼 외부 API로 확인할 수 없는 회사 정보를 물을 때 쓴다."
- DART 공시 기반 기업 분석 Vector DB(Chroma)를 검색합니다. 색인이 없으면 `NO_INDEX`.
- 출력: `chunks[] {text, source_title, source_url, score}`

### 4.5 Tool로 두지 않는 것

| 작업 | 처리 위치 | 이유 |
| --- | --- | --- |
| 여유 시간 역산, 귀가편 선택, 충돌 판정, 예산 판정 | 판단 노드 | 계산식이 정해져 있음 |
| 변경 안내의 기존 면접 매칭 | 분석 노드 후처리 | `thread_id`·회사명 대조 규칙 |
| 예약 링크 생성 | 응답 노드 | 템플릿 |
| 계획 저장·수정·삭제, 예매 상태 변경, 숙소 정보 입력 | 백엔드 API | 사용자가 이미 정한 값 |
| 응답 캐시 | Tool 내부 | 모든 Tool 공통 |

---

## 5. Agent 실행 흐름 (FR-05~FR-11)

### 5.1 그래프

```
START → analyze ──(SMALL_TALK / 되묻기)──────────────────────────▶ respond → END
           │
           ▼
         plan ──▶ execute ──▶ judge ──(충족 or 상한 도달)──▶ respond → END
           ▲                    │
           └────(불충족, 재계획 < 3)─┘
```

| 노드 | LLM | 입력(상태) | 출력(상태) | 하는 일 |
| --- | --- | --- | --- | --- |
| `analyze` | ○ | 사용자 발화, 메모리 | `intent`, `intent_reason`, `notice_type`, `interview`, `constraints`, `missing[]` | 의도·안내 분류, 정보 추출(원문 인용 포함), 자연어 → 제약 JSON. 뽑지 못한 값은 비워 둠 |
| `plan` | ○ **[결정]** | `intent`, `interview`, `constraints`, `tool_results` 요약, 직전 `judge` 결과 | `task_list[] {task_id, tool, args, fixed_args, depends_on}`, `plan_reason` | LLM이 Tool 명세를 보고 필요한 Tool과 호출 순서를 정함. 코드가 검증(아래) |
| `execute` | × | `task_list` | `tool_results{tool: [...]}` | 앞 Tool 출력을 다음 입력으로 연결. 실패는 사유를 남기고 다음 작업 진행. 캐시에 있는 결과는 건너뜀 |
| `judge` | × (예외: 메일 분류) | `tool_results`, `constraints` | `route_options[]`, `excluded[] {reason}`, `satisfied`, `replan_count`, `mail_review` | 안 구성, 계산식(§5.2) 적용, 재계획 여부 결정. 메일 찾기(`FETCH_MAIL`)면 면접 메일만 가려냄 **[예외 2026-11-19]** |
| `respond` | ○ | 전체 상태 | 답변, 근거, 제외 사유, 링크 | 추천 안 + 판단 기준 + 근거 Tool 결과 + 제외 사유 |

**`plan` 노드 검증 규칙** (LLM 출력 후 코드로 확인)
- 등록되지 않은 Tool 이름 → 그 작업을 버리고 `llm_decision` 이벤트에 "거부" 기록
- 필수 인자를 상태에서 채울 수 없음 → 실행하지 않고 되묻기로 전환
- `fixed_args`(사용자 조건으로 채운 면접 일시·장소·출발지)는 이후 재계획에서도 바꾸지 않음
- 캐시에 결과가 있는 작업은 `execute`가 건너뜀(FR-09 재사용)
- `SMALL_TALK`이면 `plan` 노드를 거치지 않음(FR-06)

### 5.2 제약 판단 계산식 (FR-08)

```
상수
  도착 여유 시간 B   = 45분 [결정] (사용자 설정 30~60분 [가정])
  환승 여유 시간 X   = 10분 [결정]

가는 편
  도착 기준 시각     = 면접 시작 − B
  면접장 도착 시각   = 도시 간 편 도착 + X + 시내 구간(도착 터미널 → 면접장)
  집 출발 시각       = 도시 간 편 출발 − X − 시내 구간(집 → 출발 터미널)

귀가편
  면접 종료 시각 있음 → 귀가 터미널 도착 가능 시각 = 면접 종료 + 시내 구간(면접장 → 터미널) + X
                        귀가편 = 그 시각 이후 첫 편 (가는 편과 같은 수단 우선)
                        집 도착 시각 = 귀가편 도착 + X + 시내 구간(터미널 → 집)
  면접 종료 시각 없음 → 귀가편 시각은 정하지 않음("종료 미확인")
                        요금은 가는 편과 같은 수단·등급의 귀가 방향 요금(면접 날짜 기준)만 반영

충족(하드 제약)
  면접장 도착 시각 ≤ 도착 기준 시각
  ∧ 집 출발 시각 ≥ earliest_departure (설정된 경우)
  ∧ 환승 수 ≤ max_transfers (설정된 경우)

일정 겹침 (확장 FR-23) — 판정에 쓰지 않고 표시만 [변경 2026-11-18]
  안은 기존 일정이 없다고 보고 만든다. 각 안 옆에 가는 길·면접 시간·귀갓길과 겹치는
  시간 지정 일정 목록을 보여 주고, 조정은 사용자가 한다 (종일 일정·에이전트가 만든 일정 제외).
  순서·재계획·확인 단계에 영향 없음

비용 (예산 = 왕복 기준 [결정], 편도면 가는 편만 [변경 2026-11-19])
  왕복 교통비        = 가는 편(시내 + 도시 간 + 시내) + 귀가편(시내 + 도시 간 + 시내)
                       요금 없는 구간이 있으면 "판단 보류"
  편도 교통비        = 가는 편(시내 + 도시 간 + 시내). 아래 식의 "왕복 교통비" 자리에 그대로 쓴다
  숙박비 상한(역산)  = 예산 − 왕복 교통비          ← 숙박 실가격은 확인하지 않음 [변경]
  예산 판정          = 숙박 없음: 왕복 교통비 ≤ 예산
                       숙박 포함: 숙박비 상한 > 0 이면 "1박 N원 이하로 찾으세요", ≤ 0 이면 예산 초과
```

외부 API로 확인할 수 없는 값과 대신 제시하는 기준:

| 확인 불가 값 | 제시하는 기준 |
| --- | --- |
| 잔여석 | "늦어도 HH:MM 출발 편까지 가능" + 앞뒤 대안 편 각 1편 **[가정]** |
| 숙박 실가격 | 예산에서 역산한 1박 상한 + 상한을 건 숙박 앱 검색 링크 |
| 면접 종료 시각(원문에 없을 때) | "종료 미확인" 표시. 귀가편 시각과 면접 이후 일정 충돌은 판정하지 않고, 귀가 요금만 예산에 반영 |

#### 메일 가려내기 (`FETCH_MAIL`) **[결정 2026-11-19]**

Gmail 검색어(`면접 OR 인터뷰 OR …`)는 단어만 맞아도 채용 공고·뉴스레터·결과 안내를 가져온다. `judge` 노드가 코드 규칙을 먼저 쓰고, 애매한 메일만 LLM 한 번으로 분류한다. `judge` 가 코드로만 계산한다는 원칙의 **유일한 예외**다(분류는 계산식으로 정할 수 없어서).

```
1단계 코드 규칙 점수 (app/agents/mail_filter.py)
  + 제목에 면접 안내 표현(면접 안내·일정·일시, 화상 면접, interview invitation …)   +45  (제목에 면접 언급만 있으면 +15)
  + 본문의 날짜 / 시각 / 장소  각 +10, 날짜+시각 함께 +10   (제목에 면접 언급이 없으면 본문 가산은 20 상한)
  − 제목 (광고) 표기 → 바로 제외
  − 채용 공고·후기·뉴스레터성 제목 −35 (면접 안내 표현이 있으면 −15), 채용 사이트 발신 −30(−10)
  − List-Unsubscribe 헤더 −25, 본문 수신거부 문구 −20, 전형 결과 안내 −20
  점수 ≥ 45 면접 메일 / ≤ 10 관계없음 / 사이 애매함
2단계 LLM (EXTRACT_MODEL, 구조화 출력, 애매한 메일 전부를 한 번에)
  입력: 보낸 사람·제목·본문 앞 300자. 분류: 면접 안내 / 일정 변경 / 일정 조율 → 남김, 결과·기타 전형 / 광고·채용공고 / 관계없음 → 뺌
  답하지 못하거나 LLM 실패 → 틀리게 버리지 않고 "확실하지 않음"으로 남김
```
- 응답: `mails[]`(남긴 메일 + `label`, `source` rule|llm|unsure, `score`), `dropped[]`(뺀 메일 + `reason`), `screened`(개수). 화면은 면접 메일만 보이고 "면접과 관계없어 보이는 메일 N통"은 접어 둔다
- 뺀 메일의 제목·보낸 사람은 답변 LLM 에 보내지 않고 개수만 알린다
- 실행 로그(`llm_decision` "메일 분류")에는 메시지 id·점수·판정·개수만 남기고 제목·본문은 남기지 않는다(개인 정보)

### 5.3 동선 안 구성

| 안 | `kind` | 가는 편 | 귀가편 | 만드는 조건 |
| --- | --- | --- | --- | --- |
| 당일 이동 | `SAME_DAY` | 면접 당일 열차 | 면접 당일 | 항상 시도 |
| 전날 이동 + 숙박 | `OVERNIGHT` | 면접 전날 | 면접 당일 | `allow_overnight ≠ false` |
| 저가형 | `BUDGET` | 고속·시외버스 | 고속·시외버스 | 버스 운행정보가 있을 때 |

운행 정보가 없는 안(`NO_SERVICE`)은 만들지 않고 제외 사유에 남깁니다.

**같은 도시 안 이동 [결정 2026-11-20]** — T1 이 `same_city`면 도시 간 시간표 대신 시내 경로(T4)로 안 하나(`kind` `SAME_DAY`, `mode` `CITY`)를 만든다. 첫 판단에서 `plan`이 재계획으로 시내 경로 작업(`city_out`·`city_back`, 편도면 `city_out`만)을 넣고, 다음 판단에서 안을 만든다. 정해진 작업이라 LLM 에 맡기지 않는다.
```
시내 대중교통은 편명·시간표가 없어 '소요 시간'으로 계산 (app/agents/city_trip.py)
  도착 기준   = 면접 시작 − 도착 여유(기본 45분)
  면접장 도착 = 도착 기준 − CITY_SAFETY_MIN(10분, 평균 소요에 더하는 안전 여유 [가정])
  집 출발     = 면접장 도착 − 시내 소요
  귀가        = 면접 종료 직후 출발, 집 도착 = 종료 + 귀가 소요 (귀가 경로를 못 구하면 가는 편 소요로 추정, 종료 미확인이면 정하지 않음)
  비용·예산   = 가는 편 + 귀가 요금(편도면 가는 편만), 판정은 도시 간 안과 같은 규칙. 요금이 없으면 판단 보류
  제약        = 희망 출발·환승 상한을 어기면 안을 숨기지 않고 메모로 알린다
```
- 응답·화면은 도시 간 안과 같은 모양: 카드("시내 이동"), 지도(집·면접장), 계획 저장(시내 구간 하나씩 저장). 예약 링크 대신 **카카오맵 대중교통 길찾기**(`https://map.kakao.com/link/by/traffic/…`, `publictransit` 값은 자동차로 열려 `traffic`을 씀 — 2026-11-20 브라우저 확인)
- 답변에는 "열차·버스 편명 없이 대중교통 평균 소요 시간 기준(시간표 아님)"이라고 밝힌다 (`basis.city_rule`)

### 5.4 재계획 (FR-09)

- **하는 조건**: 하드 제약(도착 기준, 출발 시각, 환승)을 만족하는 안이 **하나도 없을 때**. 일정 겹침은 표시만 함 **[변경 2026-11-18]**
- **하지 않는 조건**: `MISSING_API_KEY`, `AUTH_FAILED`, `RATE_LIMITED`, 필수 입력 누락, `AMBIGUOUS` → 바로 안내·되묻기
- 예산 초과만 있는 경우는 재계획하지 않고 초과로 표시합니다(v1 §4.3 유지).
- **방식**: `judge`가 불충족 사유(`excluded[]`)를 상태에 남기면, `plan` 노드의 LLM이 사유와 이미 확보한 Tool 결과 요약을 보고 새 작업 목록을 만듭니다. 프롬프트에는 아래 권장 순서를 넣습니다.
  1. 같은 수단의 다른 편(T2 결과 재사용, API 호출 없음)
  2. 다른 도시 간 수단(T1 결과의 다른 후보 → T2만 새로 호출)
  3. 전날 이동 안 추가(`allow_overnight`가 명시적으로 `false`가 아닐 때)
- **상한**: 3회. 그래프 조건부 엣지가 코드로 강제합니다(LLM이 정하지 않음). 재계획에서 새로 할 작업이 없으면 상한 전이라도 그 라운드에서 멈춥니다 **[변경 2026-11-19]**. 멈추면 어떤 제약 때문인지와 완화 가능한 조건을 묻습니다(예: "출발을 07:00으로 당기면 가능합니다").

### 5.5 대화 맥락 (FR-10)

| 보관 | 보관하지 않음 |
| --- | --- |
| 확인된 `interview`, 현재 `constraints`, 선택한 안 ID, 직전 추천 요약, 대화 요약 | Tool 원본 응답(캐시 테이블에만 있음), 메일 본문 전체 |

- "전날 가긴 싫어" → `constraints.allow_overnight = false`만 바꾸고 나머지는 유지
- 변경 안내로 `interview`가 갱신되면 그 필드만 바꾸고 `constraints`는 유지
- 세션 ID = LangGraph `thread_id`

---

## 6. 실행 기록과 저장 구조 (FR-12~FR-19)

### 6.1 이벤트 (FR-12)

```json
{
  "session_id": "s_...", "run_id": "r_...", "seq": 12, "ts": "2026-11-24T08:01:02+09:00",
  "type": "node_start | node_end | tool_call | tool_result | llm_decision | replan | error",
  "node": "judge",
  "payload": { }
}
```

| type | payload |
| --- | --- |
| `node_end` (analyze) | `intent`, `notice_type`, `reason` |
| `node_end` (plan) | `task_list`, `plan_reason` |
| `tool_call` | `tool`, `args`, `task_id` |
| `tool_result` | `tool`, `ok`, `error_code?`, `duration_ms`, `cached` |
| `llm_decision` | `decision`(의도/계획/거부된 작업/재시도/건너뜀/계획 변경), `reason` |
| `replan` | `count`, `trigger`(불충족 사유), `strategy` |

- 발행: 메인 Agent는 `EventBus.publish()`만 부르고 구독자를 모릅니다. 구독자 예외는 버스가 삼켜 메인 흐름에 영향이 없습니다.
- 확인 기준: 로깅 Agent를 구독시키지 않고 실행해도 응답이 같아야 합니다.

### 6.2 로깅 서브 Agent (FR-13)

- 이벤트를 받는 즉시 세션 단위로 발생 순서대로 저장합니다. **LLM을 부르지 않습니다.**
- 저장 실패는 무시하고 대화는 계속합니다.

### 6.3 데이터 모델 (SQLite, 시각은 Asia/Seoul)

```
user_settings    id, home_address, home_lat, home_lng,
                 budget_krw,                         -- 왕복 기준
                 arrival_buffer_min(기본 45), transfer_buffer_min(10),
                 google_status(CONNECTED|DISCONNECTED), google_token_issued_at

mail_records     message_id(PK), thread_id, received_at, notice_type, processed_at

interviews       id, session_id, source(PASTE|MAIL), message_id?, thread_id?, company,
                 start_at, end_at?, location_name, address, lat, lng,
                 dress_code, items_to_bring(json), notes, source_quotes(json),
                 status(DRAFT|CONFIRMED), change_history(json), updated_at

travel_plans     id, interview_id, plan_date, kind(SAME_DAY|OVERNIGHT|BUDGET),
                 outbound_legs(json), outbound_depart_at, outbound_arrive_at,
                 return_legs(json)?, return_depart_at?, return_arrive_at?,
                 outbound_cost_krw, return_cost_krw, round_trip_cost_krw,
                 lodging_cap_krw?, lodging_area?, over_budget, needs_review,
                 outbound_status(NOT_BOOKED|BOOKED), return_status(NOT_BOOKED|BOOKED),
                 booking_due_date,                   -- 면접일 − 7일
                 lodging_status(NOT_BOOKED|ENTERED|VERIFIED)?,
                 lodging_name?, check_in_date?, lodging_address?,
                 calendar_event_ids(json)?, created_at, updated_at

execution_logs   id, session_id, run_id, seq, ts, type, node, payload(json)
                 -- INSERT만, UPDATE 없음

cache_entries    key(PK), api, response_json, created_at, expires_at

anomaly_reports  run_id, verdict(OK|WARN|UNDECIDABLE), warnings(json),
                 diagnosis?, created_at        -- 확장 FR-20
```

지난 면접 정리 **[결정 2026-11-19]**: 면접 관련 일정이 모두 끝나면 면접(`interviews`)과 연결 계획(`travel_plans`)을 지운다.
- 끝나는 시각 = max(면접 종료(없으면 시작), 연결 계획의 귀가 도착·가는 편 도착). 귀갓길이 남아 있으면 지우지 않는다.
- 시작 시각이 없는 면접은 언제 끝나는지 몰라 지우지 않는다.
- 서버를 켤 때 한 번, 그 뒤 10분마다 확인한다.
- 남기는 것: 실행 로그(세션 단위로 사용자가 지움), 캘린더 일정, 메일 처리 기록(지우면 같은 메일을 다시 면접으로 만든다).
- 지난 일시를 받으면(지난 안내를 붙여 넣었거나 연도를 잘못 읽음) 동선을 찾지 않고 "이미 지났습니다, 날짜를 확인해 주세요"로 되묻고, DB에 저장하지 않는다.

### 6.4 백엔드 API (FR-17)

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| POST | `/api/chat` | `{session_id, message}` (첨부가 있으면 `multipart/form-data`: `message`, `notice_text`, `files[]` ≤ 4) | `{answer, route_options[], excluded[], steps[], replan_points[], notice_input{sources[], chars, warnings[]}}`. 첨부 오류는 413·415·422·502 + 코드(`notice_input.AttachmentErrorCode`) |
| GET | `/api/chat/stream` | `session_id, message` | SSE: 단계·Tool 이벤트, 마지막에 답변 |
| GET/PUT | `/api/settings` | 출발지, 왕복 예산, 여유 시간 | 설정 |
| GET | `/api/auth/google/start` | — | Google 동의 화면으로 리디렉션 |
| GET | `/api/auth/google/callback` | `code` | 토큰 저장 후 설정 화면으로 이동 |
| GET | `/api/auth/google/status` | — | `{status, issued_at, expires_soon}` |
| GET | `/go/kobus?dep&arr&date` · `/go/tmoney?dep&arr&date&time&adults` | 터미널 코드·날짜 | 예약 사이트 POST 폼을 자동 제출하는 HTML (코드·날짜 검증, 틀리면 422 `INVALID_LINK`) |
| GET | `/api/config` | — | `{kakao_js_key}` — 화면용 공개 설정. 카카오 JavaScript 키(브라우저용 공개 키, 도메인 제한이 보호 수단)만 싣고 서버 키는 싣지 않음. 키가 없으면 null |
| PATCH | `/api/interviews/{id}` | 수정한 필드, `confirm: true` | 확인된 `Interview` + 영향받은 계획 목록 |
| POST | `/api/plans` | `{interview_id, route_option_id}` | `{plan, overlaps[]}` |
| GET | `/api/plans` / `/api/plans/{id}` | — | 목록 / 상세 |
| PATCH | `/api/plans/{id}` | 시각 수정, `outbound_status`·`return_status`, 숙소 정보 | `{plan, warnings[]}` (여유 시간 위반, 체크인 날짜 불일치) |
| DELETE | `/api/plans/{id}` | — | 204 |
| GET | `/api/logs` / `/api/logs/{session_id}` | — | 세션 목록 / 순서대로 이벤트 |
| DELETE | `/api/logs/{session_id}` | — | 204 (수정 API는 두지 않음) |
| GET | `/api/logs/{run_id}/anomaly` | — | 판정 + 진단 (확장) |

요청·응답은 Pydantic 모델로 정의하고, 오류 응답에는 키·스택 트레이스를 넣지 않습니다(NFR-02).

### 6.5 화면 (FR-18, FR-19)

Vue 3로 구현한다(빌드 없음, §8.2) **[결정 2026-11-19]**. 화면은 해시 라우팅으로 나누고, 같은 정보를 보여 주는 부분
(동선 안 카드, 겹침·재검토·경고 배지)은 컴포넌트 하나를 대화·계획 화면이 함께 쓴다.

- **대화 화면**
  - 붙여넣기·대화 입력, "메일함에서 찾기" 버튼(T6, Google 연결 계정만), **안내 첨부 버튼**(스크린샷·`.txt`·`.eml`, 끌어 놓기·붙여넣기 이미지 지원, 누구나)
  - 첨부 경고(일부 글자 판독 불가 등)는 추출 확인 카드 위에 표시
  - 추출 결과 확인 카드: 필드마다 원문 인용, 없으면 "원문에 없음", "면접 정보 확인" 버튼. 변경 안내면 "이전 → 새 값" 비교, 예매한 표 경고, "변경 반영" 버튼
  - 되묻기: 시각·장소·출발지 없음, 지난 일시, 장소 후보 여러 곳(골라서 다시 보냄)
  - 동선 안 카드: 가는 편·귀가편 시각, 앞뒤 대안 편, 왕복(편도면 편도) 비용·예산 대비, 숙박비 상한, 겹치는 일정, 예약 링크(조건 함께 표시), 예매 권장 기한, 제외 사유, "이 안으로 계획 저장" 버튼
  - 편도면 "편도로 계산" 표시와 "왕복으로 보기" 안내
  - 실행 단계 타임라인: Tool 호출 이력, 재계획 지점 강조, 처리 중 표시, API 키 누락·Tool 실패·Google 연결 끊김 안내
- **계획 관리 화면**: 이동 계획 목록·상세, 예매 기한(면접 7일 전)과 남은 일수, 가는 편·귀가편 예매 완료 버튼, 시각 수정, 숙소 정보 입력, 삭제, 겹침·재검토 필요·경고·편도 배지, 면접 정보(일시·장소·변경 이력·확인)
- **실행 로그 화면**: 세션 목록, 세션별 이벤트 순서 보기, 삭제
- **설정 화면**: 출발지(후보 여러 곳이면 고르기), 왕복 예산, 여유 시간, Google 연결 상태·만료 임박 경고와 재연결 버튼(PC에서만), 연결 결과 알림
- **이동 동선 지도** (카카오맵 JavaScript SDK) **[결정 2026-11-19]**: 동선 안마다 점 4개 — 집(출발·도착), 출발 터미널(출발), 도착 터미널(도착·귀가 출발), 면접장(도착, 전날 이동 안은 "숙소 근처")
  - 점마다 출·도착 시각만 적는다. 시내는 점선, 도시 간은 실선(직선, 도로 경로는 그리지 않음). 같은 장소의 출·도착은 한 점에 모음. 편도면 귀가 시각은 없음
  - PC(1024px~): **오른쪽 분할 패널**(화면 전체 높이)에 지도를 크게 보여 준다. 새 동선이 나오면 자동으로 열리고, 패널 위 탭이나 카드의 "지도에서 보기"로 안을 바꾼다
    · 패널 왼쪽 가장자리를 끌어 너비 조절(직접 조절한 값만 기억, 기본은 화면 폭의 약 38%), X 로 닫으면 새 답이 와도 자동으로 열지 않고 카드의 버튼으로 다시 연다
    · 왼쪽 메뉴는 접어서 아이콘 띠로 줄일 수 있다(접은 상태는 이 브라우저에 기억). 접으면 그만큼 대화·지도 영역이 넓어진다
  - 확대(+)·축소(−)·전체 보기 버튼이 지도 오른쪽 위에 있다. 오른쪽 패널에서는 마우스 휠로도 확대·축소한다(카드 안 작은 지도는 휠을 쓰면 페이지 스크롤이 막혀 버튼만). 전체 보기는 점 4개가 모두 보이는 처음 크기로 되돌린다
  - 지도 그림(타일)이 8초 안에 안 뜨면 이유(카카오 콘솔의 웹 도메인 등록 확인 등)와 시각 목록을 보여 주고, 늦게라도 뜨면 지도로 돌아온다
  - 새로고침하거나 지난 대화를 열면 그 대화에서 가장 최근 동선의 지도를 자동으로 열고, 패널을 닫아 두면 화면 오른쪽 위 "지도 열기" 버튼으로 다시 연다
  - 화면 파일은 서버가 `Cache-Control: no-cache`로 내보내 늘 최신으로 확인한다(예전 파일과 새 파일이 섞여 화면이 깨지는 것을 막음)
  - 그보다 좁은 화면: 카드 안 "이동 동선 지도"(펼칠 때 만듦)
  - 좌표는 판단 노드가 이미 가진 값(집·면접장 geocode, T1 후보의 터미널)만 쓰고 `route_options[].map = {points[], lines[]}`로 전달(`app/agents/route_map.py`). 좌표가 하나라도 없으면 map 없음
  - 키(`KAKAO_JS_KEY`)가 없거나 SDK를 못 불러오면 지도 대신 같은 시각 목록을 보여 준다
- **디자인**: 생성형 AI 대화 웹앱의 일반적인 구성을 따른다 — 왼쪽 메뉴(새 대화·화면·최근 대화), 가운데 좁은 대화 열,
  아래 둥근 입력창(첨부·메일 버튼), 답변 위 "진행 과정" 펼치기, 빈 화면의 예시 문장. 밝은·어두운 테마 **[결정 2026-11-19]**

**반응형 (PC·태블릿·모바일)** **[결정 2026-11-19]**: 모바일 화면을 기준으로 만들고 넓은 화면에서 칸을 늘린다. CSS만으로 처리한다.

| 화면 | 모바일 (~600px) | 태블릿 (600~1024px) | PC (1024px~) |
| --- | --- | --- | --- |
| 메뉴 | 아래쪽 탭 막대 | 위쪽 탭 | 왼쪽 메뉴 |
| 대화 | 한 줄로 쌓음, 실행 단계는 접어 둠, 입력창은 아래 고정 | 대화 + 카드 | 대화 \| 실행 단계 타임라인 두 칸 |
| 동선 안 카드 | 시각·비용·예약 버튼만, 나머지는 펼치기 | 두 장씩 나란히 | 여러 장 나란히 + 타임라인 펼침 |
| 계획 관리 | 목록 → 누르면 상세 화면 | 목록 \| 상세 두 칸 | 목록 \| 상세 두 칸 |
| 실행 로그 | 이벤트를 카드로 쌓음 | 표 | 표 + 필터 |

- 안내 첨부: 끌어 놓기·클립보드 이미지는 PC용. 모바일은 파일 선택이 사진 보관함·카메라를 연다(`accept="image/*,.txt,.eml"`)
- 버튼은 최소 44px. 날짜·시각 입력은 기기 기본 선택기(`type="datetime-local"`)
- 예약 링크는 모바일에서 브라우저나 예매 앱으로 열린다. 조건(구간·날짜·시각)은 화면에도 적어 둔다
- 실제 폰 확인: 서버를 `--host 0.0.0.0`으로 켜고 PC 내부 IP로 접속. **Google 연결은 PC(`localhost`)에서만** 한다
  (Google OAuth 리디렉션 URI는 `localhost`·https만 받음). 연결 뒤에는 폰에서도 메일 검색이 된다

---

## 7. 요구사항 표

### 7.1 기능적 요구사항

| 번호 | 분류 | 요구사항명 | 상세 (이 도메인) | 우선순위 |
| --- | --- | --- | --- | --- |
| FR-01 | Tool | Tool 레지스트리 | T1~T6(외부 API 툴)과 L1~L3(확장)의 이름·설명·입출력 스키마·실패 코드를 정의해 레지스트리에 등록 | 핵심 |
| FR-02 | Tool | 도시 간 이동 후보 조회 | T1로 도시 간 수단·터미널 후보 확보. 시간표 기준이 요청 날짜와 다르면 `meta.basis`로 밝힘 | 핵심 |
| FR-03 | Tool | 운행 시간표·요금 조회 | T2로 가는 편·귀가편의 편명·시각·요금 확보. 요금이 없으면 `null`로 두고 판단 보류 | 핵심 |
| FR-04 | Tool | 좌표·시내 경로·숙박·메일 조회 | T3 좌표, T4 시내 구간, T5 숙박 밀집 지역, T6 면접 안내 메일. 결과 없음은 `NO_RESULT` | 핵심 |
| FR-05 | Agent | 면접 안내·발화 분석 | 안내 원문·발화에서 면접 일시·장소(기준), 수단·숙박(선호), 여유 시간·출발 시각·왕복 예산(제약) 추출. 안내 유형(확정/변경/조율) 분류. 원문 인용 첨부, 없는 값은 비움 | 핵심 |
| FR-06 | Agent | Tool 호출 계획 생성 | LLM이 Tool 명세를 보고 호출 순서 구성, 코드가 검증. `SMALL_TALK`은 계획 건너뜀 | 핵심 |
| FR-07 | Agent | 계획 실행·결과 연결 | T1 터미널 → T2(가는 편·귀가편)·T4 입력 연결. 한 수단 실패 시 사유 기록 후 진행 | 핵심 |
| FR-08 | Agent | 시간·예산 조건 판정 | §5.2 계산식(왕복). 잔여석·숙박 실가격·종료 시각은 지어내지 않고 역산 기준 제시 | 핵심 |
| FR-09 | Agent | 조건 불충족 시 재탐색 | 충족 안이 없을 때 LLM이 불충족 사유를 보고 재구성, 캐시 재사용, 상한 3회(코드 강제) | 핵심 |
| FR-10 | Agent | 세션 맥락 유지 | 면접 정보·제약 유지, 바뀐 제약·변경 안내의 바뀐 필드만 갱신 | 핵심 |
| FR-11 | Agent | 추천 답변 작성 | 추천 안 + 판단 기준(도착 기준 시각, 숙박비 상한) + 근거 Tool 결과 + 제외 사유 + 예약 링크 + 예매 권장 기한 | 핵심 |
| FR-12 | 로깅 | 이벤트 버스 발행 | §6.1 이벤트를 세션 ID와 함께 발행 | 핵심 |
| FR-13 | 로깅 | 로깅 Agent 저장 | 로깅 Agent가 구독해 `execution_logs`에 순서대로 저장. LLM 미사용 | 핵심 |
| FR-14 | 로깅 | 실행 로그 조회·삭제 API | 목록·상세·삭제만 제공 | 핵심 |
| FR-15 | 계획 | 이동 계획 저장·조회 | 이동 계획 저장(면접, 날짜, 가는 편·귀가편 시각, 왕복 비용, 생성 일시). 같은 날 겹치면 저장 후 알림 | 핵심 |
| FR-16 | 계획 | 이동 계획 수정·삭제 | 시각 수정(여유 시간 재검사), 가는 편·귀가편 예매 상태, 숙소 정보(체크인 날짜 검토), 삭제. 면접 변경 시 재검토 표시 | 핵심 |
| FR-17 | 서버 | FastAPI 백엔드 | §6.4 | 핵심 |
| FR-18 | UI | Vue 웹 화면 | §6.5 | 핵심 |
| FR-19 | UI | 진행 단계 실시간 표시 | 단계·Tool 이력·재계획 지점·처리 중·오류 안내 | 핵심 |
| FR-20 | 로깅 | 실행 이상 감지 | 같은 Tool·같은 입력 반복, 재계획 3회 도달, 계획에 없던 Tool 호출을 규칙으로 판정. 경고가 있는 실행만 LLM 진단 | 확장 |
| FR-21 | Agent | Planner·Worker 분리 | Planner가 작업 목록(고정 인자: 면접 일시·장소·출발지) 생성, Worker는 `NO_RESULT`일 때만 LLM으로 재시도·건너뜀·계획 변경 요청 판단 | 확장 |
| FR-22 | Tool | 회사 정보 문서 검색 | L3: DART 기업 분석 Vector DB로 면접 회사 정보 답변, 출처 제시 | 확장 |
| FR-23 | Tool | 캘린더 연동 | L1·L2. 로컬 저장소 → Google Calendar 교체. 조회 일정을 충돌 판정에 반영, 면접 7일 전 예매 알림 등록 | 확장 |

**확장 선택 순서 [가정]**: FR-23(도메인 핵심인 일정 충돌·예매 알림. Google OAuth를 이미 쓰므로 추가 부담이 적음) → FR-20(규칙 위주) → FR-22(별도 색인 필요) → FR-21(구조 변경이 커서 마지막).

### 7.2 비기능 요구사항

| 번호 | 요구사항 | 이 프로젝트에서 |
| --- | --- | --- |
| NFR-01 | 키·토큰 격리 | ODsay·카카오·OpenAI·GMS 키, Google OAuth `credentials.json`·`token.json`은 `.env`·`.gitignore`로 관리 |
| NFR-02 | 민감 정보 비노출 | 오류는 코드와 안내 문구만 노출. 집 주소·메일 본문은 화면 외 로그에 남기지 않음 **[가정]** |
| NFR-03 | Tool 실패 격리 | 공통 응답 형식, `execute` 노드에서 실패 후 계속 진행 |
| NFR-04 | 재탐색 횟수 제한 | 3회, 그래프 조건부 엣지에서 강제 |
| NFR-05 | 응답 속도 | 대표 요청(캐시 없음) 20초 이내 목표 **[가정]**, SSE로 진행 상황 표시 |
| NFR-06 | 계층 분리 | `frontend/` ↔ `backend/`, `agents/`·`tools/`·`events/`·`repositories/` 파일 분리 |
| NFR-07 | 외부 API 출처·약관 준수 | README에 §1.1 표와 각 약관 링크 기록. 스크래핑·비공식 예매 라이브러리 미사용 |

---

## 8. 개발 언어 및 툴 후보

기본 스택: **Python 3.10+, FastAPI, SQLite, LangGraph·LangChain, HTML/CSS/JS(Vue.js)**.

### 8.1 언어

| 영역 | 언어 |
| --- | --- |
| Agent·Tool·백엔드 | Python 3.11 **[가정]** (3.10+ 조건 충족, Google 클라이언트 요구 3.10.7+ 충족) |
| 프론트엔드 | JavaScript + **Vue 3** (빌드 없음) **[결정 2026-11-19]** |
| 저장소 | SQL (SQLite) |

### 8.2 기능별 후보

| 기능 | 분류 | 1순위 | 대안 | 비고 |
| --- | --- | --- | --- | --- |
| Tool 정의·등록 (FR-01) | Tool | `langchain_core.tools.StructuredTool` + Pydantic 입력 모델 + 자체 `ToolRegistry` | `@tool` 데코레이터 | Agent에는 이름·설명·입력 스키마만 노출 |
| ODsay·카카오 호출 (T1~T5) | Tool | `requests` + 공통 `call_api()` 래퍼(타임아웃·실패 코드 변환) | `httpx`(비동기 필요 시, 필수 목록 외) | REST 키 방식 |
| Gmail 검색 (T6) | Tool | `google-api-python-client` + `google-auth-oauthlib` + `google-auth-httplib2` | — | 개발은 Desktop 클라이언트(`InstalledAppFlow`), 서비스는 Web 클라이언트(FastAPI 콜백) |
| Google 인증 | 백엔드 | OAuth 인가 코드 흐름, `access_type=offline`, 토큰은 로컬 파일 | Calendar만 서비스 계정 + 캘린더 공유 | 게시 상태 **[미정]**(§12) |
| 응답 캐시 | Tool 내부 | `sqlite3` 표준 라이브러리 테이블 | `functools.lru_cache`(개발 중 임시) | 좌표 소수점 넷째 자리 반올림, 24시간 만료, 시연 모드는 만료 무시 |
| 메인 Agent 그래프 (FR-05~FR-11) | Agent | `langgraph` `StateGraph` + `TypedDict` 상태 | LangChain `create_agent`(ReAct) | 노드 구성과 조건부 엣지를 직접 드러내려고 StateGraph 직접 구성 |
| LLM 호출 **[결정]** | Agent | `langchain-openai` `ChatOpenAI` — 운영은 OpenAI API, 개발·테스트는 GMS | `openai` SDK 직접 | `.env`의 `OPENAI_BASE_URL`·`OPENAI_API_KEY`만 바꿔 전환. 모델명 **[미정]** |
| 정보 추출·의도 분류 | Agent | `with_structured_output(PydanticModel)` | JSON 모드 + 수동 검증 | 필드별 `source_quote` 포함 스키마 |
| 작업 계획 수립 **[결정]** | Agent | `with_structured_output(TaskList)` + 시스템 프롬프트에 Tool 명세 | `bind_tools`로 Tool 호출을 직접 받기 | 작업 목록을 한 번에 받아야 검증·이벤트 기록이 쉬움 |
| 자연어 → 제약 JSON | Agent | 구조화 출력 | — | v1 §4.5 스키마 재사용 |
| 판단·계산 | 실행 흐름 | 순수 Python 함수 + `datetime`/`zoneinfo` | — | 단위 테스트 대상 |
| 대화 맥락 | Agent | LangGraph 체크포인터 `InMemorySaver`(`thread_id` = 세션 ID) | `langgraph-checkpoint-sqlite`(필수 목록 외, 재시작 후 유지 필요 시) | Tool 원본은 상태에 넣지 않음 |
| 이벤트 발행·구독 (FR-12) | 실행 흐름 | 자체 동기식 `EventBus`(publish/subscribe, 구독자 예외 격리) | LangChain 콜백 핸들러 | 콜백은 LangChain 의존이 생겨 1순위에서 제외 |
| 로깅 서브 Agent (FR-13) | 로깅 Agent | `EventBus` 구독자 클래스 + `sqlite3` INSERT | JSON Lines 파일 | LLM 없음 |
| 실행 추적(보조) | — | `langsmith` | — | 개발 중 디버깅용. 제출용 실행 로그를 대신하지 않음 |
| 이상 징후 판정 (FR-20) | 로깅 Agent | 규칙 함수(이벤트 대조·횟수 집계) + 경고 시에만 `ChatOpenAI` 진단 | — | 근거 이벤트 없음 → `UNDECIDABLE` |
| Planner·Worker (FR-21) | Agent | LangGraph 서브그래프 2개 | 단일 그래프 내 노드 분리 | 작업 목록·결과는 Pydantic 모델로 주고받음 |
| RAG 검색 (FR-22) | Tool | `chromadb` + `langchain-openai` 임베딩 + `langchain-text-splitters` | — | 색인할 때와 같은 임베딩 모델을 써야 함 |
| 캘린더 (FR-23) | Tool | `ScheduleStore` 인터페이스 → `LocalScheduleStore`(SQLite) / `GoogleCalendarStore`(`google-api-python-client`) | — | `extendedProperties.private`로 에이전트 일정 표시, 그 일정만 수정·삭제 |
| 백엔드 서버 (FR-17) | 백엔드 | `fastapi` + `uvicorn[standard]` + `pydantic` | — | `/docs` 화면 캡처가 검증 증거 |
| 진행 상태 전송 (FR-19) | 백엔드 | FastAPI `StreamingResponse`(SSE) + LangGraph `astream(stream_mode="updates")` | 폴링(`GET /api/logs/{session_id}`) | SSE가 어려우면 폴링으로 대체 |
| 저장소 (FR-13~FR-16) | 백엔드 | `sqlite3` + 저장소 클래스(repository) | SQLAlchemy/SQLModel(필수 목록 외) | 실행 로그 저장소에는 update 메서드를 만들지 않음 |
| 프론트엔드 (FR-18) | UI | **Vue 3 전역 빌드 + `fetch`** (빌드 없음, 버전 고정 파일을 `frontend/vendor/`에 둠, FastAPI가 정적 파일 서빙) **[결정 2026-11-19]** | Vue 3 + Vite, Vanilla JS | 응답 `kind`별 표시·동선 안 카드 재사용·SSE 단계 갱신을 상태만 바꿔 처리. 빌드·CORS 설정이 없어 3일 일정에 부담이 없음 |
| 설정·키 | 공통 | `python-dotenv` | OS 자격 증명 저장소 | NFR-01 |
| 테스트 | 공통 | `pytest`(필수 목록 외) | `unittest` | Tool 정상·실패 호출, 계산식 |
| 형상 관리 | 공통 | Git + GitHub | — | — |

### 8.3 디렉터리 [가정]

```
backend/
  app/main.py                 # FastAPI 진입
  app/api/{chat,plans,logs,settings,auth}.py
  app/agents/main_graph.py    # analyze/plan/execute/judge/respond
  app/agents/nodes/*.py
  app/agents/plan_validator.py
  app/agents/logging_agent.py
  app/agents/judge_rules.py   # §5.2 계산식
  app/tools/registry.py
  app/tools/{odsay,kakao,gmail,schedule,rag}.py
  app/tools/cache.py
  app/integrations/google_auth.py
  app/events/bus.py
  app/repositories/{plans,logs,interviews,mails,cache}.py
  app/schemas/*.py            # Pydantic
frontend/                     # Vue 3 (빌드 없음) [결정 2026-11-19]
  index.html                  # 진입, vendor/vue.global.prod.js 불러옴
  js/app.js                   # createApp, 해시 라우팅 (#/chat, #/plans, #/logs, #/settings)
  js/api.js                   # fetch 래퍼, {error:{code,message}} → 안내 문구, SSE
  js/views/{chat,plans,logs,settings}.js
  js/components/*.js          # 동선 안 카드, 추출 확인 카드, 실행 단계 타임라인, 배지 등
  css/app.css
  vendor/vue.global.prod.js   # 버전 고정 (외부 CDN 없이 동작)
docs/                         # 요구사항 정의서, Agent 설계, Tool 정의서, API 명세, 검증 결과
```

---

## 9. 범위 밖

v2 구조와 3일 일정에 맞춰 v1 MVP에서 뺀 것입니다.

- **[변경]** Gmail 주기 조회, 백그라운드 인증 만료 감지 → 대화로 요청할 때만 T6 호출
- **[변경]** 더미 숙박 가격표(`PriceProvider`) → 예산 역산 상한으로 대체
- 면접 취소 안내 처리, 변경 안내 후 승차권 변경 대행
- **PDF 첨부** (보류 2026-11-19): 지금은 PDF를 "형식 다름"으로 거절하고 안내한다. 이미지·`.txt`·`.eml`로 대신
- **도시간 지하철·광역철도 안** (보류 2026-11-20): 구미→대구 대경선 같은 광역철도는 열차·버스 후보에 나오지 않는다. 지금은 열차·고속·시외버스만 비교한다. 다시 하려면 아래를 참고한다.
  · ODsay 도시내 길찾기(`searchPubTransPathT`)는 지하철을 포함하지만(`pathType` 1·3), 도시간으로 판정한 구간은 `SearchType=0`·`SearchPathType=1`을 줘도 도시내 지하철 경로를 주지 않고 열차 결과로 바뀐다 (구미→동대구역으로 확인)
  · 별도 API로는 구할 수 있다: `searchStation`(역 이름→역 ID, 대경선 역 확인)과 `subwayPath`(도시코드 CID + 출발·도착 역 ID → 구미→동대구역 대경선 50분·6개 역·2,500원, 환승 계산 포함). 도시코드: 수도권 1000, 대구 4000, 부산 7000, 광주 5000, 대전 3000. 서로 다른 도시코드의 역은 구할 수 없다
  · 지하철역 시간표(`subwayTimeTable`)는 이 키로 403(접근 거부)이라 출발 시각을 알 수 없다 → 소요 시간 기준으로 계산하고 배차 간격은 `[가정]`이 필요. ODsay LAB 콘솔에서 시간표 권한을 확인해야 한다
  · 수도권 안(서울↔수원·성남·인천 등)은 ODsay 가 도시내로 답하면 "같은 도시 안 이동" 안(§5.3)이 시내 경로의 최단 시간(지하철 포함)으로 처리할 것으로 보나 시험하지 않았다. 수인분당선 등 수도권 `subwayPath`·역 검색도 시험하지 않았다
- 기존 2단계 항목(v1 §10): 네이버 메일, ~~스크린샷 인식~~(v2.2에서 MVP로 당김), 출발·준비물 알림, 일정 조율 메일 초안, 실시간 지연·매진, 승차권 검증, 숙박 실가격 API, 지출 기록

---

## 10. 기획 검증

**1일차 16시까지**
- [ ] ODsay: 대구→서울 도시 간 길찾기(T1), 열차 운행정보 가는 편·귀가 방향(T2) 실제 호출, 시각·요금 필드 확인
- [ ] ODsay Flex 신청 절차와 사용 가능해지기까지 걸리는 시간
- [ ] 카카오 로컬: 주소 검색(T3)과 숙박 카테고리 검색(T5) 호출, 반경·결과 수 제한 확인
- [ ] Google: OAuth 동의 화면·클라이언트 설정, 테스트 사용자 등록, Gmail 검색(T6) 1회 호출, `thread_id` 값 확인
- [ ] OpenAI API(GMS)로 LLM 1회 호출, Tool 명세를 넘겼을 때 작업 목록을 구조화 출력으로 만드는지 확인
- [ ] 코레일·SRT·고속버스·숙박 앱 예약 링크에 날짜·구간 조건을 담을 수 있는지 확인 — 안 되면 기본 예매 페이지로 연결하고 조건을 화면에 함께 표시 **[가정]**
  - [x] 코레일 (2026-11-18): `https://www.korail.com/ticket/search/list?txtGoStart=동대구&txtGoEnd=서울&txtGoAbrdDt=YYYYMMDD&txtGoHour=HHmm00&txtPsgFlg_1=1` 로 조건이 채워진 열차 목록이 열림. 역 이름만으로 되고 역 코드 불필요
  - [x] SRT (2026-11-19): `selectScheduleList.do` GET 쿼리로 조회 폼이 채워짐(역 코드·날짜·2시간 단위 시각). 목록은 사용자가 '조회' 클릭
  - [x] 열차 링크는 표시 이름대로 고른다: SRT → SRT, KTX 등 → 코레일. KTX·SRT 통합으로 KTX 도 수서·동탄·평택지제를 다녀 역 이름으로 고르지 않음 **[변경 2026-11-19]**
  - [x] 고속버스 KOBUS (2026-11-19): `alcnSrch.do` 가 그날 전체 배차 목록을 바로 보여 줌(시각 필터 없음 — 시작 시각을 넘기는 값을 시험했으나 없음). GET 은 한글 표시값(출발·도착 이름, 날짜)이 비어 입력된 것처럼 보이지 않고, POST(UTF-8)는 채워짐 → **서버 중간 페이지 `/go/kobus`가 POST 폼을 자동 제출** (카드·답변 속 링크는 이 경로, 직접 GET 은 캘린더 등 다른 곳용) **[변경 2026-11-19]**
  - [x] 터미널 코드표 확장 (2026-11-19): 각 사이트 '출발지 선택' 공개 화면에서 KOBUS 228개·티머니 410개를 뽑아 `app/agents/terminals.py`에 둠. 표에 없거나 같은 이름이 서로 다른 코드에 있으면(진주) 틀린 곳으로 보내지 않고 예매 첫 화면으로. 사이트가 코드를 바꾸면 표도 고쳐야 함
  - [x] 시외버스 티머니 (2026-11-19): `readAlcnList.do` 는 POST 전용(GET 405). 서버 중간 페이지 `/go/tmoney`가 POST 폼을 자동 제출 → 조건이 채워진 배차 목록 (정시 단위 시각 필터). 직접 링크는 기본 페이지 + 조건 표시 **[변경 2026-11-19]**
  - [ ] 숙박 앱 — 그때까지 기본 페이지 + 조건 표시

**Tool 설계 확인**
- [ ] 요금이 비어 오는 편, 운행 없는 구간, 주소 결과 0건·여러 건, 메일 0건의 실제 응답 → 실패 코드 반영
- [ ] 각 API 이용 약관 기록

**설계 시험**
- [ ] R1을 analyze → plan → execute → judge → respond 순서로 손으로 따라가며 모든 Tool 입력(귀가편 포함)이 채워지는지 확인
- [ ] §2.4 재계획 요청으로 상한 3회가 동작하는지 확인
- [ ] 변경 안내 예시로 기존 `Interview` 매칭과 연결 계획 재검토 표시가 동작하는지 확인

### 10.1 대표 시나리오

| # | 경우 | 요청 | 기대 동작 |
| --- | --- | --- | --- |
| S1 | 한 번에 충족 | 오후 2시 서울 강남 면접(종료 15시), 대구 출발, 왕복 예산 12만 원 | 당일 이동 안 추천, 도착 기준 13:15, 귀가편은 15시 이후 첫 편 |
| S2 | 재계획 | 오전 9시 서울 면접, 07:30 이후 출발 | 당일 안 불충족(07:30 이후 출발 시 최단 10:40 도착) → 재계획에서 전날 이동 안 추가 → 충족 **[변경 2026-11-18]** |
| S3 | 상한 도달 | 오전 8시 서울 면접, 당일만, 08:00 이후 출발 | 새로 시도할 방법이 없으면 멈추고(상한 3회) 어떤 제약 때문인지 안내 **[변경 2026-11-19]** |
| S4 | Tool 실패 | 카카오 키를 비우고 R1 실행 | T3 `MISSING_API_KEY`, 설정 안내, 서비스 유지 |
| S5 | Tool 불필요 | "안녕, 이거 어떻게 써?" | 계획 단계 건너뜀, 사용법 안내 |
| S6 | 되묻기 | 시각 없는 안내 붙여넣기 | Tool 호출 전 면접 시각 질문 |
| S7 | 변경 안내 | S1 저장 후 "면접 시간이 오후 4시로 변경되었습니다" 안내 | 기존 면접 갱신, 계획에 재검토 필요 표시, 재계획 제안 |
| S8 | 편도 | S1 뒤 "끝나고 서울에서 약속 있어서 가는 것만 알려줘" → "역시 왕복으로" | 귀가 조회 없이 가는 편만, 편도 40,550원을 예산과 비교 → 왕복으로 돌아가면 S1과 같은 결과 **[추가 2026-11-19]** |

---

## 11. 산출물 매핑

| 산출물 | 이 문서의 위치 |
| --- | --- |
| 요구사항 정의서 | §1, §2, §7, §10 |
| Agent 설계 문서 | §5, §6.1~6.2 |
| Tool 정의서 | §4 |
| API 명세서 | §6.4 (+ FastAPI `/docs`) |
| 검증 결과 | §10.1 시나리오 실행 기록(구현 후 작성) |
| README.md | 실행 방법, §1.1 출처·이용 조건, 키 발급·Google OAuth 설정 절차 |

---

## 12. 미정 사항

**확인 필요 (1일차 기획 검증)**
- [ ] 코레일·SRT·고속버스·숙박 앱 링크에 날짜·구간 조건을 담을 수 있는지 (교통편은 모두 확인됨, 숙박 앱 남음, §10)
- [ ] ODsay 운행정보의 귀가 방향 조회 결과와 평일·주말 요금 필드
- [ ] 카카오 로컬 API 숙박 카테고리 검색의 반경·결과 수 제한

**결정 필요**
- [ ] OpenAI 모델명(분석·계획·응답 노드별로 다르게 쓸지 포함)과 프롬프트
- [x] 프론트엔드 → Vue 3, 빌드 없음 **[결정 2026-11-19]**
- [ ] Google OAuth 게시 상태: Testing(7일 만료, 3일 프로젝트에는 충분) vs In production 미검증(경고 화면, 장기 유지)
- [ ] 도착 여유 시간의 사용자 조정 범위 (가정 30~60분)
- [ ] "교통편 예매하기" 일정의 시각과 알림 시각 (가정 면접 7일 전 09:00, 일정 시각에 알림)
- [ ] 변경 안내 매칭에서 메일이 아닌 붙여넣기일 때 회사명 대조만으로 충분한지
- [ ] 선택할 확장 과제 (가정 FR-23 → FR-20 → FR-22 → FR-21)

**해결됨 (2026-11-18)**
- [x] 외부 API 3종 → ODsay, Google API, 카카오 로컬 API
- [x] LLM → OpenAI API, 테스트는 GMS
- [x] 여유 시간 기본값 45분, 환승 여유 10분
- [x] 예산 → 왕복 기준
- [x] `plan` 노드 → LLM 사용
- [x] 교통편 예매 시점 → 면접 최소 7일 전
- [x] 같은 회사 면접 변경 안내 → 기존 `Interview` 갱신