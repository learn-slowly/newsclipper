# 작업 기록

> 쌓기만 한다. 위를 고치지 않고 아래에 붙인다.

## 2026-08-12 — CLAUDE.md 정리 + 이메일 흔적 제거

- CLAUDE.md: 이메일 참조 9곳 제거, 카테고리 표 중복 제거(PRD 가리킴), 이력→규칙 분리, cron/seen.db/worklog 사실 정정. 11KB→약 7KB
- 삭제: src/email_send.py, config/recipients.yaml.example, templates/ 폴더
- 정리: .env.example 이메일 줄, pyproject.toml email 의존성
- PRD.md: 이메일 항목 완료 처리, worklog 참조 추가
- todolist: 이메일 항목 제거, 번호 재정렬
- 정정: CLAUDE.md 실제 9.5KB (약 7KB는 오기), jinja2 의존성도 제거

## 2026-08-12 — 섹션별 최소 보장 + 섹션당 상한

- _cap_groups를 1단계(돌아가며 최소 보장) + 2단계(중요도별 돌아가며 채우기)로 재작성
- 실측 결함: 8/12 아침 노동 24건 독식 → 수정 후 노동 10, 기후 10, 경남정치 9건

## 2026-08-11 — 같은 사건 묶기 + 30건 상한

- 주제 묶기(오작동) 제거, 제목 유사도 0.45만 사용
- _cap_groups 신설, build_sections를 요약보다 먼저 실행
- 요약 대상: 회당 52→30건, 비용 월 $29→$20 예상

## 2026-08-11 — 발송 대상만 요약 (낭비 제거)

- 꺼진 섹션(여성·청년·복지) 기사도 요약하고 버리던 낭비 발견
- is_sendable 도입 → 발송될 기사만 요약. 요약 대상 79→52건, 월 $41→$29

## 2026-08-11 — 프로젝트 파악 + 문서 실측 정정

- PRD/todolist 6군데를 실측치로 바로잡음 (수집처 개수, 발송량, 비용, 고장 목록)


## 2026-08-12 — Phase 3: 수집 빈틈 복구 + 중앙당 논평 연동

- PRD.md에 Phase 3 기획 추가 (수집 빈틈 복구 + 대응 필요도 + 논평 매칭)
- 수집 빈틈 복구: 프레시안 스크래핑 전환(20건), 참세상 RSS 주소 교체(30건), 구글알리미·MBC경남·민중의소리 정상 확인
- jpnews 구글시트 6열 전환 (날짜·유형·제목·주제·본문·원문링크), 백업 탭 보존
- jpnews 코드 수정: Gemini 모델 교체(gemini-3.5-flash-lite), 신규 메시지만 분류, 분류 실패 시 저장 방지
- jpnews 백필 스크립트 제작: 순번 ID + 실패 건 1건 재시도 + 유형 정규화. 약 4,100건 처리, 2,615건 남음
- newsclipper에 jpnews_reader.py 추가: 구글시트에서 논평 로드 + 키워드 겹침 기반 매칭
- classify.txt에 response_needed(high/medium/none) 추가, classify.py 검증·기본값·적용
- telegram_push.py: 📢 대응필요 + 📌 참고 논평/없음 표시 (그룹 있는/없는 경로 모두)
- GitHub Actions: JPNEWS_SHEETS_CREDENTIALS/JPNEWS_SHEET_ID 시크릿 추가, 수동 실행 성공 (논평 108건 로드, 발송 성공)
- 테스트 37개 전부 통과 (기존 18 + 논평 표시 13 + 분류 파싱 6)

## 2026-08-12 — 여성·청년·복지 섹션 활성화 + jpnews 빈칸 채우기

- section_builder.py: PHASE1_ACTIVE에 3, 4, 5 추가 → 9개 섹션 전부 활성화
- jpnews 구글시트 빈칸 채우기: 2,615건 중 2,613건 완료 (99.9%), 2건은 분류 불가
- jpnews 나머지 2건 수동 처리 (이모지 전용 메시지 → "기타"로 채움, 빈 행 0건 달성)
- summarize.py: 비용 안전장치 수리 — IMPORTANCE_THRESHOLD_HIGH 4→5 (월 $30 초과 시 실제 작동)
- 비용 안전장치 테스트 3개 추가 ($30 경계에서 4점/5점 동작 검증, 테스트 40개 통과)

## 2026-08-13 — Phase 4: 실용성 강화 (이슈 추적 + 속보 알림 + 주간 요약)

- main.py: --mode CLI 인자 추가 (briefing / alert / weekly 지원)
- issue_tracker.py: 최근 7일 DB 기사 제목 유사도(0.45) 기반 이슈 경과 추적 ("📋 N일째 진행 중") 추가
- telegram_push.py: 이슈 경과 맥락 표시 + 속보(🚨) 및 주간 요약(📊) 메시지 포맷 함수 추가
- storage.py: alert_seen 테이블 추가 (속보 점검 중복 발송 및 재분류 방지), get_recent_articles 추가
- weekly_summary.py: 지난 7일 기사 분석 및 Sonnet 4.6 기반 월요일 주간 리포트 생성 기능 추가
- Workflows: .github/workflows/alert-check.yml (3시간 간격) 및 weekly-summary.yml (월요일 8시 KST) 생성
- 테스트: 총 46개 테스트 통과 (새 기능 단위 테스트 6개 추가)

## 2026-08-19 — 양산시 집중 프로토타입 (수집 보강 + 전용 섹션)

- feeds.yaml: 양산 지역지 그룹 추가 — 양산신문·양산뉴스파크 RSS (실측: 24시간 내 50건/2건 수집 확인)
- keywords.yaml: regions에 양산 세부 지명(물금·웅상·덕계·평산·서창·사송), regional_politics에 양산시의회·양산시장·양산시청·웅상출장소, prefilter_keywords에 양산 키워드 추가
- classify.txt: 양산 관련 기사 판정 지침 추가 (지명/기관명 포함 시 scope=gyeongnam)
- section_builder.py: 섹션 10 "📍 양산시 집중 소식" 신설 — is_yangsan_article() 하나로 편입/제외 판정 (중복·누락 방지), _matches_section에 섹션 번호 전달
- scrape.yaml: 경남신문(홈페이지 스크래핑, 63건)·웅상신문(모바일 목록, 2026-08-15 제호 변경: 양산웅상신문) 추가
- scrape.py: 웅상신문 블록 단위 파싱(경계 침범 방지) + news_modify 날짜 파싱 + 48시간 필터 — 목록이 오래된 순이라 2022~2023년 기사가 '오늘 뉴스'로 실리는 문제 방지
- PRD/CLAUDE.md: 섹션 3·4·5 상태 표기 정정(이미 활성화됨), 경남신문 수집 가능 정정(JS 로딩 아님), 섹션 개수 9→10(CLAUDE.md 60행만)
- 테스트: 양산 전용 섹션 5개 + scrape 신규 3개 (총 62개 통과)

## 2026-08-19 — 지자체·공공기관 보도자료 수집 연동 (도청·양산·창원·교육청)

- feeds.yaml: 경남도청 공식 보도자료 RSS 피드 추가 (공식 RSS 2.0 직접 수집)
- scrape.yaml: 양산시청, 창원시청, 경남교육청 3개 지자체·교육청 보도자료 스크래핑 소스 등록
- scrape.py:
  - 양산시청: `newsEpctNo` 파라미터 및 읍·면·동 단순 미담/나눔 필터링 파서 추가 (AI 토큰 비용 방어)
  - 창원시청: `10432.web` 목록에서 제목·요약문·담당부서·날짜 추출 및 `&amp;` 언이스케이프 URL 조립 파서 추가
  - 경남교육청: 교육홍보관 보도자료 목록에서 제목·요약문·날짜 추출 파서 추가
  - 목록에서 이미 요약문(`summary`)이 추출된 기사는 Jina Reader 외부 본문 조회를 생략하도록 최적화
- 테스트: `tests/test_scrape.py`에 지자체 3곳 단위 테스트 추가 (총 65개 테스트 전체 통과)
- 실측 검증: 경남도청(10건), 양산시청(6건), 창원시청(10건), 경남교육청(6건) 실시간 정상 수집 확인
## 2026-11-29 — 경남 시군 소식 확대 (지역지 5곳 + 섹션 10 확대 + 경남 가산)

- feeds.yaml: 시군 지역지 그룹 추가 — 김해뉴스·김해일보·단디뉴스(진주)·거제신문·거제타임즈 (실측: 72시간 내 10·11·10·23·22건, robots.txt 수집 허용 확인)
- section_builder.py: 섹션 10 "📍 양산시 집중 소식" → "🏘 경남 시군 소식", 안에 📍양산·김해·진주·창원(마산·진해)·거제 소제목
  - 판정: find_sigun_section_region() 하나 — 지역 기사 중 주제가 분명한 카테고리(노동·기후·여성·청년·복지·정의당·연대정당)는 주제 섹션에 남기고, 지역 정치·기타만 시군 소식으로 (B안). 양산도 같은 규칙 (예전 방식은 sigun_exclusive_regions로 되돌릴 수 있음)
  - 분량: 시군 소식 안에서 지역마다 최소 2·최대 4묶음 (_cap_groups에 칸별 최소·최대 지정 추가)
- keywords.yaml: regions에 경남·경상남도 추가(교차 방식 그대로), max_items 30→40, sigun_regions·sigun_min_per_region·sigun_max_per_region·sigun_exclusive_regions 추가
- telegram_push.py: 시군 소식을 📍 지역 소제목으로 나눠 표시
- 테스트: 양산 전용 섹션 테스트를 새 규칙으로 바꾸고 시군 테스트 추가 (총 101개 통과)

## 2026-11-30 — 채점 개선 (도의회 핵심 일정 가산 + 기부·봉사·행사 소식 점수 낮추기)

- keywords.yaml: `council_agenda`(제목에 도의회·시의회·군의회 + 예산·추경·심사·심의·조례·행정사무감사·행감·정례회, 다른 지역 의회는 제외) 추가. 교차 매칭과 합쳐 최대 +1
- keywords.yaml: `boost_exclude`(제목에 기탁·후원·나눔·김장·성금·봉사·성료 등이 있으면 가산 안 함, 예산·조례·노동 등 쟁점 말이 함께 있으면 예외) 추가
- keyword_boost.py: `find_council_agenda_match()`·`is_boost_excluded()` 추가, `apply_keyword_boost()`가 두 규칙을 반영
- classify.txt: 단체·기업의 기부·봉사·나눔·행사 성료 소식은 지역 가산 없이 2점 이하(정책·예산·노동 쟁점이 있으면 예외) 기준 추가
- 지난 기록 추정(AI 호출 없음): 가산 제외만으로 4점→3점 이하 206건(양산신문 11-29 4점 이상 26→18건), 의회 일정 가산으로 3→4점 4건(MBC경남 '도의회, 내일부터 새해 예산안 심사 돌입' 포함)
- 테스트: tests/test_keyword_boost.py 12개 추가 (총 113개 통과)

## 2026-11-30 — 의회 일정 가산 합계 상한 +2 (레고님 결정)

- keywords.yaml: `council_agenda.boost`(1)·`council_agenda.max_total_boost`(2) 추가 — 교차 매칭과 의회 일정이 둘 다 맞으면 +2, 교차 매칭끼리는 그대로 +1. 상한을 1로 바꾸면 예전 방식
- keyword_boost.py: `calc_keyword_boost()` 추가 (합계 상한 계산)
- 지난 기록 추정: 둘 다 맞는 기사 102건 중 3→4점 2건, 4→5점 74건 (주된 효과는 섹션 안 순서가 앞으로 오는 것)
- 테스트: 상한 관련 4개 추가·1개 수정 (총 128개 통과)

## 2026-12-20 — 개발 문서(`CLAUDE.md`, `PRD.md`, `docs/todolist.md`) 최신화 (PR #9~#23 반영)

- `CLAUDE.md`: 없는 파일(`docs/PRD.md`)·해결된 항목(`docs/todolist.md` 항목 4) 참조 제거, 비용 안전장치 작동 상태·워크플로 시간표·텔레그램 발송 방식(`httpx`)·프로젝트 구조(`body_fetch`·`jarchive_client`·`jpnews_reader`·`issue_tracker`·`weekly_summary`·`config/certs`·`scripts`)·분류/요약 프롬프트 규칙·PR 기반 브랜치 전략·환경변수(`JARCHIVE_API_URL`, `JPNEWS_*`)를 실제 코드 기준으로 갱신
- `PRD.md`: 2026-08~11 기준 문구를 `main`(PR #23) 실제 동작 기준으로 전면 갱신 — 시군 소식 분량 제한(`1~3`, 전체 최대 8)·의견 기사 상한(최대 2)·정렬 우선순위·`other` 대형 사건 안전망, 직접 읽기 우선 + Jina 보조 본문 확보·보안 차단 방어·대표 기사 자동 교체, 30일/48시간 중복 차단·구식 예고 차단, `jarchive` 1순위 + 시트 2순위 논평 매칭, 속보 심야 방해금지·4점+긴급 키워드/산재 교차 감지·48시간 중복 차단 및 예비→확정 단계 전환 허용, 이슈 추적 표기 문구·주간 요약 입력 범위·실측 월 비용 반영 및 이미 해결된 옛 고장 목록 정리
- `docs/todolist.md`: 구글 알리미 2개(`경상남도노동`, `정의당경남`)의 12월 실제 수집 현황을 반영해 사유 문구 갱신

## 2026-12-20 — AI 모델 교체 (GPT 제거, Claude 5.5로 통일) + 월 한도 $60 (레고님 결정)

- 분류: GPT-5.6 Luna → `claude-haiku-5-5` (고정 지침 프롬프트 캐싱, JSON 스키마로 허용된 값만 받기)
- 요약·주간 보고서: `claude-sonnet-4-6` → `claude-sonnet-5-5` (사고 토큰이 포함돼 출력 한도 1,400→6,000 / 1,500→8,000)
- `src/claude_api.py` 추가: 모델 이름, 글자 블록만 읽기, 캐시 할인을 반영한 입력 토큰 환산
- 월 비용 한도 $30 → $60, 비용 단가를 새 모델 기준으로 갱신
- `OPENAI_API_KEY`를 코드·워크플로·문서에서 제거 (GitHub 시크릿 삭제는 병합 후 따로)
- `scripts/compare_luna.py` → `scripts/compare_classify.py` (저장된 분류와 새 모델 비교). 실제 기사 비교는 아직 안 함
- 테스트: 총 318개 통과 (실제 API 호출 없음)
