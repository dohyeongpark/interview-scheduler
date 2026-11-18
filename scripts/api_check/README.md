# 외부 API 점검 (SPEC §10 기획 검증)

SPEC §4.3의 외부 API Tool(T1~T6, 확장 L1·L2)이 쓸 API를 **실제로 호출해** 응답 필드와 실패 응답 모양을 확인하는 스크립트입니다. Agent·FastAPI 코드와는 따로 돌아갑니다.

| 순서 | API | 스크립트 | 대응 Tool | 필요한 것 |
| --- | --- | --- | --- | --- |
| 1 | Gmail | `check_gmail.py` | T6 `search_interview_mails` | `credentials.json` (OAuth Desktop 클라이언트) |
| 2 | Google Calendar | `check_calendar.py` | L1 `list_schedule`, L2 `register_plan_to_calendar` | 1과 같은 `credentials.json`·`token.json` |
| 3 | ODsay | `check_odsay.py` | T1 `search_intercity_routes`, T2 `get_timetable`, T4 `search_city_route` | `ODSAY_API_KEY` |
| 4 | 카카오 로컬 | `check_kakao.py` | T3 `geocode_place`, T5 `search_lodging_area` | `KAKAO_REST_API_KEY` |

## 0. 공통 준비

```powershell
cd scripts\api_check
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env      # 키를 채운다
```

결과 읽는 법
- 항목마다 `[PASS]` / `[FAIL]` / `[SKIP]`이 나오고, 마지막에 요약이 나옵니다. FAIL이 하나라도 있으면 종료 코드는 1입니다.
- 키나 `credentials.json`이 없으면 `[MISSING_API_KEY]`를 출력하고 종료 코드 2로 끝납니다.
- `[기대 실패]` 항목은 **오류가 나야 PASS**입니다. 출력된 오류 코드를 SPEC §4.2 실패 코드 표에 반영합니다.
- 원본 응답은 `out/*.json`에 저장됩니다. 필드 이름은 콘솔 출력보다 이 파일로 확인하세요. 개인 메일·일정이 들어 있으므로 `out/`은 git에 올라가지 않습니다.
- FAIL 원인을 자세히 보려면 `.env`에 `API_CHECK_DEBUG=1`을 넣습니다.

---

## 1. Gmail

### 1-1. Google Cloud 설정 (Gmail·Calendar 공통, 한 번만)

1. [Google Cloud Console](https://console.cloud.google.com/)에서 새 프로젝트를 만듭니다.
2. **API 및 서비스 → 라이브러리**에서 `Gmail API`, `Google Calendar API`를 사용 설정합니다.
3. **Google 인증 플랫폼(OAuth 동의 화면)**
   - 브랜딩: 앱 이름, 지원 이메일
   - 대상: **외부(External)**, 게시 상태 **테스트(Testing)**
   - 테스트 사용자: 점검에 쓸 Gmail 계정 추가 (추가하지 않은 계정은 `403 access_denied`)
   - 데이터 액세스: `.../auth/gmail.readonly`, `.../auth/calendar.events` 추가
4. **클라이언트 → 클라이언트 만들기 → 데스크톱 앱** → JSON 다운로드 → 이 폴더에 `credentials.json`으로 저장합니다.
   - 올바른 파일은 최상위 키가 `"installed"`입니다. `"type": "service_account"`인 **서비스 계정 키는 쓸 수 없습니다**(개인 Gmail 접근 불가). 스크립트가 이 경우 `[AUTH_FAILED]`로 알려 줍니다.

**IAM(권한)**: 이 방식은 API를 **사용자 OAuth 토큰**으로 호출하므로 Gmail·Calendar 호출 자체에 IAM 역할이나 서비스 계정이 필요 없습니다. IAM은 위 1~4단계를 **설정하는 사람**에게만 필요합니다.

| 할 일 | 필요한 역할 |
| --- | --- |
| 프로젝트를 직접 만든 경우 | 이미 `소유자(roles/owner)` → 추가 설정 없음 |
| 팀원이 API 사용 설정 | `서비스 사용량 관리자(roles/serviceusage.serviceUsageAdmin)` |
| 팀원이 동의 화면·테스트 사용자·OAuth 클라이언트 관리 | `OAuth 구성 편집자(roles/oauthconfig.editor)`. 클라이언트 생성이 막히면 `편집자(roles/editor)` |

팀원 추가: **IAM 및 관리자 → IAM → 액세스 권한 부여** → 팀원 Google 계정 + 역할. 팀원이 자기 Gmail로 점검하려면 IAM과 별도로 **테스트 사용자**에도 추가해야 합니다.

### 1-2. 실행

```powershell
python check_gmail.py                       # 최근 7일, 기본 키워드
python check_gmail.py --days 30 --max 10    # 기간·상세 조회 수 늘리기
python check_gmail.py --query "subject:면접" # 키워드 바꾸기
python check_gmail.py --reauth              # token.json 무시하고 다시 동의
```

처음 실행하면 브라우저가 열립니다. "Google에서 확인하지 않은 앱" 화면이 나오면 **고급 → (앱 이름)(으)로 이동**을 누르고 두 권한에 모두 동의합니다. 동의가 끝나면 `token.json`이 생기고, 2번 Calendar 점검도 이 토큰을 씁니다.

결과 0건이면 검색 이후 항목이 SKIP됩니다. 다른 계정에서 제목에 "면접 안내"가 들어간 테스트 메일을 하나 보내고 다시 실행하세요.

### 1-3. 점검 항목과 확인할 것

| 항목 | 확인할 것 | SPEC 반영 |
| --- | --- | --- |
| OAuth 인증 + 프로필 조회 | 동의 → `token.json` 생성 | §8.2 Google 인증 |
| 면접 메일 검색 | `q = (면접 OR 인터뷰 OR interview OR 전형) newer_than:7d`의 결과 수 | T6 `since`·`keywords` 기본값 |
| 메일 상세·본문 추출 | `message_id`·`thread_id`·제목·보낸 사람·수신 시각·본문. 본문이 `text/plain`인지 HTML에서 뽑았는지, 한글이 깨지지 않는지 | T6 출력 형식 (`out/gmail_t6_output_*.json`) |
| thread_id로 스레드 조회 | 같은 스레드에 묶인 메일 수 | §2.6 면접 변경 안내 → 같은 `thread_id`인 `Interview` 갱신 |
| [기대 실패] 검색 0건 | 응답에 `messages` 키가 없음 | `NO_RESULT` |
| [기대 실패] 없는 message_id | HTTP 400/404 | `UPSTREAM_ERROR` 처리 |

`AUTH_FAILED` 확인: [Google 계정 → 보안 → 서드파티 앱 액세스](https://myaccount.google.com/connections)에서 앱 권한을 삭제하고 다시 실행하면 refresh 실패(`invalid_grant`) 메시지가 나옵니다. Testing 모드에서는 7일 뒤에도 같은 오류가 납니다.

---

## 2. Google Calendar (확장 FR-23)

1번을 먼저 끝내서 `token.json`이 있어야 합니다.

```powershell
python check_calendar.py                 # 조회만 (기존 일정을 건드리지 않음)
python check_calendar.py --write         # 테스트 일정 등록 → 검색 → 수정 → 삭제
python check_calendar.py --write --keep  # 등록한 일정을 남겨서 캘린더 앱에서 알림 확인
```

`--write`는 내일 09:00에 `[API 점검] 교통편 예매하기` 일정을 만들고, 끝나면 지웁니다. `--keep`으로 남긴 일정은 캘린더에서 직접 지우세요.

| 항목 | 확인할 것 | SPEC 반영 |
| --- | --- | --- |
| 인증 + 기본 캘린더 조회 | `primary`의 `timeZone`이 `Asia/Seoul`인지. `calendar.events` scope로는 `calendars.get`이 403이라 `events.list` 응답의 `timeZone`으로 확인 | 시각 변환 기준. Tool에서도 `calendars.get`을 쓰지 않음 |
| 일정 조회 (L1) | 반복 일정이 펼쳐지는지(`singleEvents`), 종일 일정은 `start.date`로 오는지 | L1 출력 (`out/calendar_l1_output_*.json`) |
| 테스트 일정 등록 (L2) | `extendedProperties.private.agent=interview-scheduler`, 알림 0분 팝업 | L2 "교통편 예매하기" 일정 |
| 에이전트 표시로 검색 | `privateExtendedProperty` 필터로 방금 만든 일정만 나오는지 | 에이전트 일정만 수정·삭제 |
| 시각 수정 | 수정 전에 에이전트 표시를 확인하고 `patch` | §2.6 면접 변경 시 일정 갱신 |
| 삭제 | 정상 삭제 | `BOOKED` 시 알림 일정 삭제 |
| [기대 실패] 없는 일정 id | HTTP 404 | `NOT_FOUND` |

---

## 3. ODsay

근거: ODsay LAB 가이드·API Reference (2026-11-18 확인). 스크립트 맨 위 docstring에 요약이 있습니다.

### 3-1. 키 발급

1. [ODsay LAB](https://lab.odsay.com/) 가입 → Application → **애플리케이션 등록** (계정당 최대 3개, 삭제해도 횟수는 돌아오지 않음)
2. 서비스 유형 **Basic**(무료, 하루 30건). 서비스 플랫폼 환경은 **Server**를 체크하고 이 PC의 **공인 IP**를 등록합니다(최대 5개).
   - 공인 IP 확인: `curl https://api.ipify.org`. 네트워크(교육장·집·핫스팟)가 바뀌면 IP를 추가해야 합니다.
   - **플랫폼마다 키가 따로 발급**됩니다. `.env`에는 Server 플랫폼의 키를 넣어야 합니다. URI 키는 브라우저 호출용입니다.
   - 플랫폼 설정을 바꾸면 반영까지 최대 1분 걸립니다.
3. 키를 `.env`의 `ODSAY_API_KEY`에 콘솔에 표시된 그대로 넣습니다. `+`, `/`는 스크립트가 URL 인코딩하므로 직접 인코딩하지 않습니다(이중 인코딩 방지).

### 3-2. 실행

전체 실행은 약 **11건**입니다. 키 인증이 한 번 실패하면 나머지 호출은 SKIP해서 한도를 아낍니다.

```powershell
python check_odsay.py                              # 전체 (약 11건)
python check_odsay.py --only intercity,timetable   # T1 → T2 (5건)
python check_odsay.py --only city                  # T4 (2건)
python check_odsay.py --only errors                # 실패 응답 (4건)
python check_odsay.py --only timetable --train <출발역ID> <도착역ID>
python check_odsay.py --only timetable --bus <출발터미널ID> <도착터미널ID> <4|6>
                                                   # T1 없이 ID를 직접 넣어 T2 만 (ID는 out/odsay_intercity_*.json 에서 복사)
```

### 3-3. 사용하는 API

| Tool | API | 주요 파라미터 | 주요 응답 필드 |
| --- | --- | --- | --- |
| T1 | `searchPubTransPathT` | `SX`·`SY`·`EX`·`EY` (경도·위도) | `result.searchType`(1 도시간 직통 / 2 도시간 환승), `trainCount`·`busCount`·`airCount`·`mixedCount`, `path[].pathType`(11 열차 / 12 고속·시외 / 13 항공 / 20 복합), `info.totalTime`·**`totalPayment`**, `subPath[].trafficType`(4 열차 / 5 고속 / 6 시외 / 7 항공)·`trainType`·`startID`·`endID`·`startName`·`startX`·`startY` |
| T2 열차 | `trainServiceTime` | `startStationID`, `endStationID` | `station[].trainClass`·`trainNo`·`departureTime`·`arrivalTime`·`runDay`·`generalFare{weekday,weekend,holiday}` |
| T2 버스 | `searchInterBusSchedule` (권장) | `startStationID`, `endStationID`, `stationClass`(4 고속 / 6 시외) | `firstTime`·`lastTime`, `schedule[].busClass`·`departureTime`·`wasteTime`(분)·`fare` — **금요일 기준 데이터** |
| T4 | `searchPubTransPathT` | 같음 | `info.totalTime`·`payment`·`busTransitCount`·`subwayTransitCount`, `subPath[].lane[].name`/`busNo` |

- 도시 간 결과는 **도시 간 구간만** 줍니다. 출발지→출발 터미널, 도착 터미널→면접장은 T4로 따로 조회해야 합니다(가이드 명시, SPEC 설계와 같음).
- 고속버스(`expressServiceTime`)·시외버스(`intercityServiceTime`) 개별 API도 남아 있지만, 문서가 `searchInterBusSchedule` 사용을 권장합니다.
- 역/터미널 ID를 이름으로 찾아야 하면 `trainTerminals`·`expressBusTerminals`·`intercityBusTerminals`(`terminalName` 또는 `CID`)를 씁니다.

### 3-4. 오류 코드 → SPEC 실패 코드

| ODsay 코드 | 뜻 | SPEC §4.2 |
| --- | --- | --- |
| `500` + `[ApiKeyAuthFailed]` | 키 인증 실패 (실제 확인) | `AUTH_FAILED` — 코드가 500이라 **메시지로** 구분 |
| `500` (그 외) | 서버 내부 오류 | `UPSTREAM_ERROR` |
| `-8`, `-9` | 입력값 형식·범위 오류, 필수값 누락 | `INVALID_INPUT` |
| `-98` | 출발·도착지가 700m 이내 | `INVALID_INPUT` (도보 안내) |
| `3`, `4`, `5` | 출발/도착 정류장 없음 | `NO_RESULT` |
| `-99` | 검색 결과 없음 | `NO_RESULT` |
| `6` | 서비스 지역 아님 | `NO_SERVICE` |

오류 응답 JSON 모양은 문서에 없습니다. 실제로 받은 형태는 `{"error": [{"code": "500", "message": "..."}]}`이고, 스크립트는 `{"error": {"code", "msg"}}` 형태도 받습니다.

### 3-5. 점검 항목

| 항목 | 확인할 것 |
| --- | --- |
| T1 도시 간 길찾기 (대구 반월당 → 강남역) | `searchType`이 1·2인지, 수단별 결과 수, 도시 간 구간의 `startID`·`endID`와 좌표 → T2로 넘길 ID |
| T2 열차 운행정보 | 가는 편과 **귀가 방향(ID 뒤집기)** 을 각각 호출. `runDay`, 일반실 평일·주말·공휴일 요금, 요금이 빈 편 수(`NO_FARE`) |
| T2 고속/시외버스 운행정보 | 가는 편·귀가 방향, 첫차·막차, 등급별 요금, 요금 없는 편 수 |
| T4 도시 내 길찾기 (서울역 ↔ 강남역) | 양방향을 따로 호출해 소요 시간·요금·환승 비교 |
| [기대 실패] 출발=도착 / 바다 좌표 / 필수값 누락 / 잘못된 키 | 각각 `-98` / `3·4·5·6·-99` / `-9` / `AUTH_FAILED`가 오는지 |

`[기대 실패]` 항목은 인증 오류를 PASS로 치지 않습니다. 키 인증이 실패하면 콘솔에 확인할 것 목록이 나옵니다.

---

## 4. 카카오 로컬

### 4-1. 키 발급

1. [Kakao Developers](https://developers.kakao.com/) → 내 애플리케이션 → 애플리케이션 추가
2. **앱 키 → REST API 키**를 `.env`의 `KAKAO_REST_API_KEY`에 넣습니다.
3. **제품 설정 → 카카오맵 → 사용 설정(ON)**. 꺼져 있으면 키가 맞아도 `403 ... disabled OPEN_MAP_AND_LOCAL service`가 납니다.

### 4-2. 실행

```powershell
python check_kakao.py
python check_kakao.py --address "대구 중구 달구벌대로 2100" --place "동대구역" --radius 2000
```

### 4-3. 점검 항목과 확인할 것

| 항목 | 확인할 것 | SPEC 반영 |
| --- | --- | --- |
| T3 주소 검색 → 좌표 | `x`=경도, `y`=위도이고 **문자열**로 옴 → `float` 변환 | T3 `places[] {lat, lng}` |
| T3 키워드(장소명) 검색 | 장소명은 주소 검색으로 0건, 키워드 검색으로 나오는지 | T3: 주소 검색 → 0건이면 키워드 검색 |
| [실패 코드] 여러 건 | `스타벅스` → `total_count`·`pageable_count`, `same_name` | `AMBIGUOUS` 판정 기준 |
| [실패 코드] 0건 | HTTP 200 + `documents: []` | `NO_RESULT` |
| T5 숙박(AD5) 검색 | `total_count`(전체) vs `pageable_count`(가져올 수 있는 수), `is_end`, 가격 필드가 없음 | T5 `count`, `samples[]` |
| [제한] radius=20001 / size=16 / page=46 | 400이 나면 문서상 한도(반경 20km, 한 번에 15건, 45페이지)가 맞음 | §12 "반경·결과 수 제한" 해결, Tool 입력 검증 |
| [기대 실패] 잘못된 REST 키 | HTTP 401 | `AUTH_FAILED` |

---

## 5. 점검 후 할 일

1. `out/` 원본 JSON에서 확인한 실제 필드 이름과 실패 코드를 SPEC §4.2·§4.3에 반영합니다.
2. SPEC §10 체크리스트 중 끝난 항목에 표시합니다.
3. 이 스크립트의 `call()`·`extract_body()`·`to_l1()`·`to_place()`는 `backend/app/tools/{odsay,kakao,gmail,schedule}.py`의 출발점으로 옮겨 씁니다.
