# 면접 이동 플래너 (Interview Scheduler)

타 지역(및 동일 도시) 면접을 보러 가는 구직자를 위한 **LangGraph 기반 AI 에이전트 이동·숙박·일정 플래너**입니다.  
면접 안내 메일·문자·스크린샷을 분석해 도착 여유 시간(기본 45분)·환승(10분)·왕복/편도 예산·기존 캘린더 일정을 실제 교통 API와 대조하고, 당일/전날(+1박)/저렴한 안을 자동 계획·재계획하여 예매 링크와 캘린더 동기화까지 한 번에 관리합니다.

---

## 1. 주요 기능

- **다양한 면접 안내 입력**: 자연어 대화, 안내 원문 붙여넣기, **스크린샷(PNG·JPG·WEBP·GIF)·`.txt`·`.eml` 첨부**(멀티모달 OCR 전사), **Gmail 면접 메일 검색**(코드 규칙 + 애매 메일 LLM 2단계 필터링)
- **자동 동선 계획 및 재계획**: `analyze → analyze_post → plan → execute → judge → respond` LangGraph 파이프라인. 당일 이동 불가 시 최대 3회 상한 내에서 **전날 이동 + 숙박 밀집 지역** 자동 재계획(캐시·이전 결과 재사용)
- **현실 제약 계산 (순수 코드 검증)**: 도착 기준 시각 역산, 앞뒤 대안 편 제시, 왕복/편도 대화 전환, 예산 기반 **1박 숙박비 상한 역산**, 같은 도시 시내 대중교통 안, 요금 누락 시 판단 보류(`PENDING`) 처리
- **기존 일정 충돌 비교 및 캘린더 동기화 (확장 FR-23)**: `LocalScheduleStore`(SQLite) ↔ `GoogleCalendarStore`(Google Calendar `'면접'` 보조 캘린더) 교체 지원, 이동 중 일정 충돌 타임라인 비교, 계획 저장 시 면접·예매 알림(7일 전 09:00)·교통편 일정 자동 동기화, 사용자 명시 요청 시 충돌 일정 삭제
- **예약 링크 및 POST 브릿지**: 코레일·SRT·고속버스(`/go/kobus`)·시외버스(`/go/tmoney`)·카카오맵 길찾기 링크 제공(스크래핑 미사용)
- **실행 로그 및 계획 관리**: 비-LLM `LoggingAgent`가 `EventBus` 이벤트를 세션 단위 append-only(`UPDATE` 금지)로 저장·조회·삭제, Vue 3 반응형 웹 UI(PC·태블릿·모바일) 및 SSE 실시간 진행 표시

---

## 2. 기술 스택 및 구조

| 영역 | 기술 |
| --- | --- |
| Backend / Agent | Python 3.11, FastAPI, Uvicorn, Pydantic v2, LangGraph, LangChain(`langchain-openai`), SQLite |
| Frontend | Vue 3 (빌드 없는 전역 빌드 `vendor/vue.global.prod.js`), CSS 반응형, SSE, 카카오맵 JS SDK |
| 외부 API | ODsay(교통), 카카오 로컬 API(좌표·숙박), Google Gmail & Calendar API |

```text
interview-scheduler/
├── backend/
│   ├── app/
│   │   ├── main.py                  # FastAPI 진입점, 정적 파일 서빙, 지난 면접 정리
│   │   ├── config.py / db.py / schema.sql
│   │   ├── api/                     # chat, plans, interviews, logs, settings, google_oauth, go, client_config
│   │   ├── agents/                  # main_graph, agent, logging_agent, plan_validator, judge_*, nodes/
│   │   ├── tools/                   # registry, http, cache, odsay, kakao, gmail, schedule
│   │   ├── events/                  # EventBus, RunEmitter, Event 모델 (비밀키 마스킹)
│   │   ├── integrations/            # Google OAuth 자격증명 관리
│   │   ├── repositories/            # SQLite 저장소 (plans, interviews, logs, settings, mails)
│   │   └── schemas/                 # Pydantic 입출력 스키마
│   ├── cli.py                       # CLI 실행기
│   ├── scripts/                     # check_llm.py, check_vision.py, google_login.py, record_fixtures.py
│   ├── postman/                     # Postman 검증 컬렉션
│   ├── tests/                       # pytest 자동화 테스트 및 replay 픽스처
│   ├── .env.example                 # 환경 변수 템플릿
│   └── requirements.txt
├── frontend/                        # Vue 3 SPA (대화·계획·로그·설정 화면, 지도·충돌 캘린더 패널)
├── scripts/api_check/               # 외부 API 단독 점검 스크립트
├── docs/                            # 산출물 5종 (요구사항·Agent·Tool·API·검증 결과 + 스크린샷·로그)
└── SPEC.md                          # 서비스 상세 스펙
```

---

## 3. 설치 및 환경 설정

### 3.1 Python 가상환경 및 패키지 설치 (Windows PowerShell 기준)
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

### 3.2 `backend/.env` 환경 변수 설정

| 변수명 | 필수 | 설명 |
| --- | --- | --- |
| `LLM_BASE_URL`, `LLM_API_KEY` | 필수 | OpenAI API 또는 OpenAI 호환 엔드포인트 URL과 API 키 |
| `EXTRACT_MODEL`, `CHAT_MODEL`, `PLAN_MODEL` | 필수 | 안내 추출 / 의도·제약 분석 / 작업 계획·응답 생성 모델명 |
| `VISION_MODEL` | 선택 | 스크린샷 첨부 OCR용 멀티모달 모델 (비우면 `EXTRACT_MODEL` 사용) |
| `ODSAY_API_KEY` | 동선 시 필수 | ODsay LAB **Server** 플랫폼 키 (콘솔 표시 그대로 입력, URL 인코딩 금지) |
| `KAKAO_REST_API_KEY` | 동선 시 필수 | Kakao Developers REST API 키 (카카오맵 사용 설정 ON 필수) |
| `KAKAO_JS_KEY` | 선택 | 동선 지도용 JavaScript 키 (비우면 지점별 시각 목록으로 자동 대체) |
| `SCHEDULE_BACKEND` | 선택 | 캘린더 백엔드: `local` (기본, SQLite) 또는 `google` (Google Calendar) |
| `GOOGLE_CREDENTIALS_FILE`, `GOOGLE_TOKEN_FILE` | Google 연동 시 | 데스크톱 OAuth 클라이언트(`secrets/credentials.json`) 및 토큰 저장 경로 |
| `GOOGLE_WEB_CLIENT_FILE`, `GOOGLE_REDIRECT_URI` | 웹 OAuth 시 | 웹 OAuth 클라이언트(`secrets/google_web_client.json`) 및 콜백 URI(`http://localhost:8000/api/auth/google/callback`) |
| `TOOL_MODE` | 선택 | `live`(기본, 실호출+24h 캐시) / `record`(픽스처 녹화) / `replay`(픽스처 재생) |
| `CACHE_TTL_HOURS`, `CACHE_IGNORE_EXPIRY` | 선택 | REST 응답 캐시 유효 시간(기본 `24`), `1` 설정 시 만료 무시(시연 모드) |
| `DB_PATH` | 선택 | SQLite DB 경로 (기본 `data/app.db`) |

### 3.3 외부 API 키 발급 및 연동 요약
1. **ODsay LAB** ([lab.odsay.com](https://lab.odsay.com/)): 애플리케이션 등록 → **Server** 플랫폼 선택 → 현재 PC 공인 IP 등록(최대 5개, `curl https://api.ipify.org`) → Server 키를 `ODSAY_API_KEY`에 입력.
2. **Kakao Developers** ([developers.kakao.com](https://developers.kakao.com/)): 앱 생성 → **제품 설정 → 카카오맵 사용 설정 ON** → `REST API 키`를 `KAKAO_REST_API_KEY`에 입력. 지도 표시 시 `JavaScript 키`를 `KAKAO_JS_KEY`에 입력하고 **플랫폼 → Web → 사이트 도메인**에 `http://localhost:8000` 등록.
3. **Google Cloud (Gmail · Calendar — 선택)**: [console.cloud.google.com](https://console.cloud.google.com/)에서 `Gmail API`, `Google Calendar API` 사용 설정 → OAuth 동의 화면(외부/Testing, 본인 계정 테스트 사용자 등록, scope: `gmail.readonly`, `calendar`) →
   - **웹 연결 방식**: 웹 애플리케이션 OAuth JSON을 `backend/secrets/google_web_client.json`에 저장(리디렉션 URI: `http://localhost:8000/api/auth/google/callback`) 후, 서버 실행 뒤 설정 화면(`/#/settings`)에서 **Google 연결** 버튼 클릭.
   - **데스크톱 CLI 방식**: 데스크톱 앱 OAuth JSON을 `backend/secrets/credentials.json`에 저장 후 아래 명령 실행:
     ```powershell
     cd backend
     .\.venv\Scripts\python scripts\google_login.py
     ```
   - 자세한 절차는 [`scripts/api_check/README.md`](scripts/api_check/README.md)를 참고하세요.

---

## 4. 실행 방법

### 4.1 웹 서비스 실행 (백엔드 API + Vue 3 프론트엔드 통합)
FastAPI가 `frontend/` 정적 파일을 `/`에 함께 서빙하므로 별도 프론트엔드 빌드나 CORS 설정이 필요 없습니다.

```powershell
cd backend
.\.venv\Scripts\uvicorn app.main:app --reload
```

- **웹 앱 접속**: `http://localhost:8000`
- **Swagger API 문서**: `http://localhost:8000/docs`
- **모바일 실기기 접속(같은 Wi-Fi)**:
  ```powershell
  .\.venv\Scripts\uvicorn app.main:app --host 0.0.0.0 --port 8000
  ```
  > 참고: Google OAuth 연결은 `http://localhost:8000` (PC)에서 진행하세요. 연결 완료 후에는 모바일에서도 메일 검색·캘린더 연동이 동작합니다.

### 4.2 CLI 실행 (`backend/cli.py`)
```powershell
cd backend
# 단건 동선 질문
.\.venv\Scripts\python cli.py "11월 24일 오후 2시 서울 강남구 테헤란로 212 면접(15시 종료), 반월당역 출발, 왕복 예산 12만 원"

# 대화 모드 (같은 세션 유지)
.\.venv\Scripts\python cli.py -i

# 면접 안내 텍스트 파일 전달 + 이벤트 추적 출력
.\.venv\Scripts\python cli.py --notice notice.txt --trace "이 메일 분석해줘"

# 녹화 픽스처 재생 모드 (외부 API 과금 없음) / 로깅 비활성 비교
.\.venv\Scripts\python cli.py --mode replay --no-log "안녕, 이거 어떻게 써?"
```

---

## 5. 화면별 기능 사용 가이드 및 실행 화면

### 5.1 설정 화면 (`http://localhost:8000/#/settings`)
1. **출발지(집 주소)**를 입력해 저장하면 자동으로 좌표가 변환됩니다(후보가 여러 곳이면 목록에서 선택).
2. **왕복 예산**, **도착 여유 시간**(30~60분, 기본 45분), **환승 여유 시간**(기본 10분)을 설정합니다.
3. Gmail·Google Calendar 기능을 사용하려면 **Google 연결** 상태와 7일 만료 예정 안내를 확인합니다.

![설정 화면](docs/screenshots/14_settings.png)

### 5.2 대화 화면 (`http://localhost:8000/#/chat`)
- **초기 화면**: 예시 문장 칩을 클릭하거나 하단 입력창에 면접 일시·장소·출발지를 입력해 바로 시작할 수 있습니다.

![초기 대화 화면](docs/screenshots/12_chat_welcome.png)

- **동선 질문 & 카카오맵 동선 지도**: `"11월 24일 오후 2시 서울 강남구 테헤란로 212 면접(15시 종료), 반월당역 출발, 왕복 예산 12만 원"`처럼 입력하면 SSE로 실시간 진행 단계를 표시한 뒤 추천 안·저렴한 안 카드와 오른쪽 분할 패널(카카오맵 동선 지도 · 일정 충돌 타임라인)을 보여줍니다.

![동선 추천 및 카카오맵 이동 동선 지도](docs/screenshots/13_chat_s1_map.png)

- **기존 일정 충돌 비교 (FR-23)**: 이동 구간과 겹치는 기존 일정이 있으면 카드에 `일정 조정 필요` 배지를 띄우고, 오른쪽 `일정 충돌` 탭에서 시간표 형태로 겹치는 구간을 한눈에 비교합니다.

![기존 일정 충돌 타임라인 비교](docs/screenshots/04_chat_s1_conflict.png)

- **면접 안내 붙여넣기 / 첨부**: 이메일·문자 원문을 붙여넣거나 입력창의 **클립 아이콘**(끌어 놓기·클립보드 이미지 붙여넣기 지원)으로 스크린샷(PNG·JPG·WEBP·GIF)·`.txt`·`.eml`을 최대 4개까지 첨부할 수 있습니다. 추출 카드에서 필드별 원문 인용(`source_quote`)과 미기재 항목(`원문에 없음`)을 확인·확정하세요.

![면접 안내 원문 추출 확인 카드](docs/screenshots/15_chat_parse_notice.png)

- **메일함 검색**: 입력창의 **메일 아이콘** 또는 `"메일함에서 면접 안내 찾아줘"` 입력 시 채용 공고·뉴스레터·결과 메일을 자동 필터링해 면접 관련 메일만 보여줍니다.
- **자연어 후속 조정 및 자동 재계획**: 같은 대화에서 조건만 바꿔 이어서 질문할 수 있습니다.
  - 편도 전환/복귀: `"끝나고 서울에서 약속 있어서 가는 것만 알려줘"` → `"역시 왕복으로 봐줘"`
  - 제약 조정·재계획: `"7시 반 이후에 출발하고 싶어"` (당일 불가 시 자동 재계획으로 전날 이동 + 1박 숙박비 상한 제시), `"전날 가긴 싫어"`, `"예산은 상관없어"`

![당일 이동 불가 시 자동 재계획 및 전날 이동 안내](docs/screenshots/06_chat_s2_replan.png)

- **대화로 계획 저장 및 충돌 일정 정리**:
  - `"추천안으로 저장해줘"` / `"저렴한 안으로 저장해줘"` → 이동 계획 저장 + 캘린더 자동 동기화
  - `"겹치는 일정 지우고 추천안으로 저장해줘"` → 겹치는 기존 개인 일정 삭제 후 새 면접·이동 일정 동기화
- **면접 변경 안내**: 기존 저장 면접의 일시·장소 변경 메일을 붙여넣으면 *"이전 값 → 새 값"* 비교 카드를 띄우고, 반영 시 연결 계획에 **재검토 필요** 배지 표시 및 캘린더 일정을 갱신합니다.

### 5.3 계획 관리 화면 (`http://localhost:8000/#/plans`)
- 저장된 이동 계획 목록과 상세(가는 편/귀가편 구간, 예매 권장 기한 `면접 7일 전` D-day, 겹침·예산 초과·재검토 배지)를 확인합니다.
- **예매 상태 관리**: `가는 편` / `귀가편` 예매 완료 버튼 클릭 시 상태가 `BOOKED`로 바뀌며, 캘린더의 예매 알림 일정이 실제 교통편 이동 일정으로 자동 전환됩니다.
- **시각 수정 · 숙소 입력**: 실제 예매한 시각으로 수정하면 도착 여유 시간과 귀가 시각을 자동 재검사해 경고를 표시합니다. 전날 이동 안은 숙소 이름·체크인 날짜·주소를 기록할 수 있습니다.
- **캘린더 제어**: 수동 동기화, 충돌 일정 삭제 후 동기화, 에이전트 일정 제거, 계획 삭제를 지원합니다.

![계획 관리 화면](docs/screenshots/09_plans_detail.png)

### 5.4 실행 로그 화면 (`http://localhost:8000/#/logs`)
- 세션별 실행 횟수(`runs`), 이벤트 수, 재계획(`다시 계획`)·오류 건수를 한눈에 확인하고, 종류/노드별 필터와 이벤트 `payload` 상세를 확인할 수 있습니다.
- 실행 로그는 무결성 정책상 수정 기능이 없으며 **세션 단위 삭제**만 지원합니다.

![실행 로그 화면](docs/screenshots/10a_logs_sessions.png)

---

## 6. 테스트 및 검증

```powershell
# 1) 전체 자동화 테스트 (replay 모드, 외부 API 비용 0원)
cd backend
.\.venv\Scripts\pytest -q

# 2) LLM 연결 및 구조화 출력 점검
.\.venv\Scripts\python scripts\check_llm.py

# 3) Postman CLI 통합 검증 (서버 실행 상태에서)
postman collection run postman\interview-scheduler.postman_collection.json -e postman\local.postman_environment.json --timeout-request 180000
```

---

## 7. 외부 API 출처·이용 조건 및 고지 (NFR-07)

| 제공사 | API | 출처 및 이용 조건 |
| --- | --- | --- |
| **ODsay** | 대중교통 길찾기(`searchPubTransPathT`), 열차(`trainServiceTime`), 고속·시외버스(`searchInterBusSchedule`) | [ODsay LAB](https://lab.odsay.com/) — Basic 일 30건 무료 / Flex 건당 25원(VAT 별도, 후불), Server 공인 IP 등록 필요. 정적 요일/금요일 기준 시간표 |
| **카카오** | 카카오 로컬 API (`address`/`keyword`/`category`), 카카오맵 JavaScript SDK | [Kakao Developers](https://developers.kakao.com/) — REST 키(`KakaoAK`), 반경 ≤20km·회당 15건·최대 45페이지, 숙박 가격 미제공. JS SDK 웹 도메인 제한 |
| **Google** | Gmail API (`gmail.readonly`), Google Calendar API (`calendar`) | [Google Cloud](https://console.cloud.google.com/) — OAuth 2.0 (Testing 모드 등록 테스트 사용자 전용, refresh token 7일 만료) |
| **OpenAI** | Chat Completions API (Structured Outputs · Vision) | OpenAI API / OpenAI 호환 엔드포인트 |

- **고지 사항**: 본 서비스는 예매 사이트를 스크래핑하거나 비공식 예매 자동화 라이브러리를 사용하지 않습니다. 잔여석, 실시간 지연·매진, 실제 숙박 요금은 외부 API로 조회되지 않으므로 제공된 예약 링크에서 최종 확인하시기 바랍니다.

---

## 8. 관련 산출물 문서

- [요구사항 정의서](docs/01_요구사항_정의서.md)
- [Agent 설계 문서](docs/02_Agent_설계_문서.md)
- [Tool 정의서](docs/03_Tool_정의서.md)
- [API 명세서](docs/04_API_명세서.md)
- [검증 결과 (스크린샷·실행 로그 포함)](docs/05_검증_결과.md)
- [상세 스펙 (SPEC.md)](SPEC.md) · [개발 계획 (docs/PLAN.md)](docs/PLAN.md)
