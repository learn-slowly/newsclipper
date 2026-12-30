# CLAUDE.md

이 파일은 Claude Code가 `clipboard055` 프로젝트에서 작업할 때 따라야 할 지침이다.
새 세션에서 작업을 시작하기 전에 반드시 이 파일을 먼저 읽는다.

## 프로젝트 개요

**clipboard055**는 정의당 경남도당 간부들을 위한 일일 뉴스 브리핑 자동화 시스템이다.
매일 아침·저녁, RSS·스크래핑으로 뉴스를 수집하여 AI로 필터링·요약하고 텔레그램으로 발송한다.

- **전체 기획**: `PRD.md` 참조 (반드시 작업 전 확인)
- **개발자**: 레고 (비개발자, Claude Code로 개발 주도)
- **현재 단계와 로드맵**: `PRD.md` 참조 (Phase 0~4 완료)

## 기술 스택

- **언어**: Python 3.11
- **패키지 관리**: uv (선호) 또는 poetry
- **AI**: 2단계 구조 (싼 모델로 거르고, 좋은 모델로 요약)
  - **Haiku 5.5** (Anthropic) — 1차 분류 (카테고리·중요도·스코프)
  - **Sonnet 5.5** (Anthropic) — 2차 요약·코멘트 생성 (발송 대상 기사만)
- **저장소**: SQLite (`state/seen.db` — 원격에 매 실행마다 커밋됨)
- **발송**: httpx로 Telegram Bot API 직접 호출 (텔레그램 전용)
- **스케줄링**: 정기 브리핑(`daily-briefing.yml`)은 cron-job.org 트리거, 속보(`alert-check.yml`, 3시간)·주간 요약(`weekly-summary.yml`, 월 08:00 KST)은 GitHub Actions 자체 시간표 사용
- **RSS**: feedparser

## 핵심 규칙 (반드시 지킬 것)

### 1. 언어
- **모든 주석과 docstring은 한국어로** 작성한다
- 변수·함수·클래스명은 영어로 (표준 관례)
- 커밋 메시지는 한국어로 (Conventional Commits 형식: `feat: RSS 수집 모듈 추가`)
- 로그 메시지는 한국어

### 2. 저작권 준수 (중요)
- RSS에서 가져온 기사 원문을 **그대로 복사·저장하지 않는다**
- AI 요약만 생성하고, **원문 링크를 반드시 포함**한다
- 스크래핑 시 `robots.txt`를 확인하고 준수한다

### 3. 비용 관리 (중요)
- 분류(Haiku)와 요약(Sonnet) 호출 시 **토큰 사용량을 반드시 로그로 남긴다**
- `briefings` 테이블의 `haiku_tokens_in/out`(컬럼명은 초기 스키마 유지 — 내용물은 분류 모델 토큰, 입력은 캐시 할인을 반영한 환산값), `sonnet_tokens_in/out`, `estimated_cost_usd`에 기록
- 일일 비용이 $1.5 초과하면 경고 로그 출력
- 월 누적 비용 $60 이상 시: Sonnet 요약 기준을 4점 → 5점으로 자동 상향 (`src/summarize.py`)

### 4. 보안
- API 키·토큰은 **절대 코드에 하드코딩하지 않는다**
- 모든 비밀값은 환경변수(`.env` 파일) 또는 GitHub Secrets로 관리
- `.env`, `logs/` 폴더는 `.gitignore`에 포함

### 5. 오류 처리
- RSS 피드 하나가 실패해도 **전체 파이프라인은 계속 실행**한다 (graceful degradation)
- RSS 피드·웹 스크래핑·직접 읽기(403/연결 오류)·jarchive 논평 검색 시간초과 시 1회 재시도
- Sonnet 요약 API 오류·JSON 파싱 실패 시: 해당 기사만 요약 없이 건너뛰고 로그에 기록
- 텔레그램 발송 실패, AI 분류 전멸, 본문 가져오기 대량 실패, 주간 요약 실패, 파이프라인 오류 시: 본인(레고)에게 텔레그램 DM으로 알림

### 6. 중립성·편향 방지
- AI에게 "중립적으로" 요약하도록 프롬프트에 명시
- **자당(정의당)을 과대평가하지 않기**: 단순 보도자료를 무조건 중요도 5점 주지 않도록 프롬프트에 명시
- **연대정당(노동당·녹색당)을 과소평가하지 않기**: 수집 기사가 적을 수 있으므로 오히려 포함되기 쉽게 조정 (진보당·조국혁신당·기본소득당·사회민주당은 민주당 블럭/일반 정당으로 분류하며 `allied_parties`에 넣지 않음)
- 10개 섹션 중 특정 섹션에만 기사가 몰리지 않도록 RSS 피드 분산 구성

## DB 크기 관리 (중요)

`state/seen.db`는 매 실행마다 git에 커밋되므로 **파일 하나가 100MB를 넘으면 GitHub이 push를 거부**한다.

- `Storage.prune()`이 보존 기간(기사 45일, 중복 기록 30일)이 지난 레코드를 지우고 VACUUM한다
- 그래도 `DEFAULT_MAX_DB_SIZE_MB`(50MB)를 넘으면 오래된 기사부터 추가로 지워 상한 아래로 만든다
- 세 파이프라인(briefing·alert·weekly)은 종료 시(`finally`) 항상 prune을 실행한다
- 조정은 `src/storage.py`의 `DEFAULT_*` 상수, 수동 정리는 `python scripts/prune_db.py`

## 프로젝트 구조

```
clipboard055/
├── .github/workflows/     # GitHub Actions (정기 브리핑·속보·주간 요약)
├── src/
│   ├── main.py            # 파이프라인 실행 (--mode briefing/alert/weekly)
│   ├── collect.py         # RSS 수집·비신뢰 필터·구글뉴스 주소 해석
│   ├── scrape.py          # 웹 스크래핑·본문 보완(직접 읽기 + Jina 보조)
│   ├── body_fetch.py      # 기사 웹페이지 직접 읽기·HTML 본문 추출
│   ├── dedupe.py          # 중복 제거 (DB 30일 + 최근 48시간 회차 간 + 단발 사고 7일)
│   ├── classify.py        # Haiku 1차 분류 (9 카테고리·중요도·스코프·대응필요도)
│   ├── claude_api.py      # Claude 모델 이름·응답 해석 공용 도우미
│   ├── summarize.py       # Sonnet 2차 요약·코멘트
│   ├── section_builder.py # 10개 섹션 구성·묶기·분량 제한
│   ├── keyword_boost.py   # 사전 필터·키워드/의회 가산·상한
│   ├── jarchive_client.py # jarchive 논평 검색 (1순위)
│   ├── jpnews_reader.py   # 중앙당 논평 구글시트 읽기 (2순위 대체)
│   ├── issue_tracker.py   # 최근 7일 이슈 경과 추적
│   ├── weekly_summary.py  # 주간 요약 보고서 생성
│   ├── telegram_push.py   # 텔레그램 발송·오류 알림
│   ├── storage.py         # SQLite 관리·크기 정리(prune)
│   └── prompts/           # AI 프롬프트 (classify·summarize·weekly_summary)
├── config/                # feeds.yaml · scrape.yaml · keywords.yaml · certs/
├── scripts/               # 보조 스크립트 (prune_db.py 등)
├── state/                 # SQLite (원격에 매 실행마다 커밋)
├── logs/                  # 실행 로그 (gitignore)
├── tests/                 # pytest 단위 테스트
├── PRD.md                 # 전체 기획서·현재 동작
└── CLAUDE.md              # 이 파일
```

## 카테고리 분류 우선순위

9개 카테고리·10개 섹션 매핑 목록은 `PRD.md`의 섹션 구성 표와 `src/section_builder.py`의 `SECTION_DEFS` 참조.

분류 시 주의:
1. 정당명이 기사 핵심이면 정당 카테고리 우선 (예: "정의당, 노동 개혁안 발표" → `justice_party`, not `labor`)
2. 정책 분석이 중심이고 정당은 부차적이면 주제 카테고리
3. 정의당·노동당·녹색당 3당 공동 성명: 정의당 주도면 `justice_party`, 노동당·녹색당 주도면 `allied_parties`
4. `justice_party`는 기사에 "정의당"이 명시된 경우에만 유지 (`classify.py`·`section_builder.py`에서 사후 검증)
5. `allied_parties`는 오직 노동당·녹색당만 해당하며 기사에 "노동당"·"녹색당"이 명시된 경우에만 유지 (진보당·조국혁신당·기본소득당·사회민주당은 민주당 블럭/일반 정당으로 분류, `classify.py`·`section_builder.py`에서 사후 검증)

## 개발 원칙

- **코드 품질**: 단일 책임 원칙, 타입 힌트 적극 사용, 상수는 모듈 상단 `UPPER_SNAKE_CASE`, 매직 넘버 금지 (예: `IMPORTANCE_THRESHOLD = 4`)
- **테스트**: 기능 추가·수정 시 해당 모듈의 단위 테스트를 함께 작성·갱신. Anthropic·외부 네트워크 호출은 모킹(실제 호출 금지), 샘플 데이터는 `tests/fixtures/`에 저장
- **의존성 최소화**: 새 라이브러리 추가 전 표준 라이브러리로 해결 가능한지 먼저 검토

## AI 프롬프트 규칙

### 분류 프롬프트 (Haiku)
- `src/prompts/classify.txt`에 고정 지침을 저장 (`system` 메시지로 전달해 프롬프트 캐싱 활용 — 파일 안에 `{title}` 자리표시자를 넣지 않음)
- 기사 내용(`제목·요약·출처`)은 `user` 메시지로 분리하고, `구글알리미-` 출처명은 `구글알리미`로 중립화해 전달
- 응답은 **반드시 JSON만** 요청 (`category`, `importance`, `scope`, `response_needed`), 파싱 실패 시 `other`/1점으로 처리
- **9개 카테고리 구분 규칙을 프롬프트에 명확히 포함** (특히 `justice_party` vs `allied_parties`)

### Sonnet 요약·주간 보고서 프롬프트
- 일일 요약은 `src/prompts/summarize.txt`, 주간 보고서는 `src/prompts/weekly_summary.txt`에 저장
- `summary` 3-4문장, `comment` 1-2문장 (KST 기준 오늘 날짜 `{today}` 전달, 추측·기관 성격 단정 금지)
- 카테고리별 코멘트 방향 명시 (`justice_party`는 도당 실무 영향, `allied_parties`는 노동당·녹색당 3당 연대 시사점 등)
- 응답 실패 시 요약 없이 제목·링크만 발송 (본문 부족 시 건너뛰기 등 상세 동작은 `PRD.md` 참조)

## 커밋 규칙

Conventional Commits 한국어 형식 (`feat:` · `fix:` · `docs:` · `refactor:` · `test:` · `chore:`):
```
feat: RSS 수집 모듈 구현
fix: 중복 제거 시 한글 제목 비교 오류 수정
docs: 개발 문서 최신화
```

**브랜치 전략**: 기능·품질 개선은 작업 브랜치에서 PR을 만들어 검토 후 `main`에 반영 (자동 DB 업데이트만 `main` 직접 push)

## 환경변수

`.env.example` 참조. 실제 값은 `.env`에 저장 (gitignore):

- `ANTHROPIC_API_KEY` — 분류·요약·주간 보고서용
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL_ID`, `TELEGRAM_ADMIN_USER_ID` — 텔레그램 발송·오류 알림
- `JARCHIVE_API_URL` — jarchive 논평 검색 주소 (1순위)
- `JPNEWS_SHEETS_CREDENTIALS`, `JPNEWS_SHEET_ID` — 중앙당 논평 구글시트 (2순위 대체)
- `LOG_LEVEL`, `TIMEZONE` — 로그·시간대

## 작업 시작 전 체크리스트

1. [ ] `PRD.md`에서 현재 동작·설정 확인, `CLAUDE.md` 규칙 재확인
2. [ ] `pyproject.toml` 의존성 및 최근 커밋 로그 확인 (`git log --grep="DB 업데이트" --invert-grep -n 5 --oneline`)
3. [ ] 작업 완료 후 의미 단위로 작게 나눠 커밋 (PR로 `main` 반영)

## 레고의 작업 선호

- **점진적 개발**: 한 번에 완벽하게 만들기보다 작게 쪼개서 반복
- **실제 동작 우선**: 이론적으로 좋은 것보다 지금 돌아가는 것
- **설정 기반**: 코드 수정 없이 YAML만 바꿔서 운영 변경 가능하게
- **한국어 친화**: 에러 메시지·로그도 한국어로 읽기 쉽게
- **문서화**: 각 모듈 상단에 해당 모듈이 무엇을 하는지 한국어로 주석

## 주의사항

- **비개발자**와 작업 중이다. 전문 용어는 풀어서 설명하거나 간단한 주석을 달아준다
- 코드가 복잡해지면 레고에게 **왜 이렇게 설계했는지 한국어로 설명**한다
- 레고는 **레고 자신이 이해할 수 있는 코드**를 원한다. 화려한 추상화보다 직관적인 구조 선호

## 문서 지도 (읽는 순서)

1. `CLAUDE.md` (이 파일) — 개발 규칙. 매 세션 자동으로 읽힘
2. `PRD.md` — 무엇을 만드는가, 현재 상태, 로드맵
3. `docs/todolist.md` — 다음에 할 일 (항목마다 왜/어느 파일/어떤 방향)
4. `docs/worklog.md` — 작업 기록 (쌓기만 함, 위를 고치지 않음)

- 문서 갈래 나누는 기준은 전역 규칙(`~/dotfiles/doc-conventions.md`) 참조.
