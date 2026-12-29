"""
섹션 구성 모듈

분류된 기사를 10개 섹션으로 조직한다.
같은 사건을 다룬 여러 언론사 기사는 하나의 묶음으로 합쳐서 보여준다.
2026-08-19: 양산시 집중 섹션(10) 추가.
2026-11-29: 섹션 10을 '경남 시군 소식'으로 넓힘 — 안에 📍양산/김해/진주/창원/거제 소제목.
  - 노동·기후처럼 주제가 분명한 지역 기사는 주제 섹션에 남긴다.
  - 주제가 애매한 지역 생활·시정 기사만 시군 섹션으로 모은다.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from functools import lru_cache
import re

from loguru import logger

from src import MIN_CONTENT_LENGTH
from src.classify import (
    ALLIED_PARTY_KEYWORDS,
    resolve_allied_party_category,
    resolve_justice_party_category,
)
from src.collect import (
    DEFAULT_MAX_ORIGIN_AGE_DAYS,
    Article,
    _is_google_redirect_url,
    extract_video_title_date,
    find_other_region_exclude_reason,
    is_google_news_article_url,
    is_stale_origin_article,
    is_video_url,
    load_collect_exclude_rules,
    load_feeds,
    strip_navigation_region_menu,
)
from src.keyword_boost import (
    DEFAULT_OPINION_TITLE_PATTERNS,
    MAX_IMPORTANCE,
    is_gyeongnam_justice_party_article,
    is_opinion_title,
    load_keywords,
)
from src.summarize import (
    LOW_CONTENT_SUMMARY,
    _build_low_content_summary,
    _is_truncated_preview,
)


# 같은 사건으로 묶는 제목 유사도 임계값
# 2026-08-11 실측: 같은 사건 0.53~0.68, 다른 사건 0.19~0.25 → 0.45가 안전한 경계.
# 2026-12-04 보강: 비교용 정규화 제목(매체명·말머리·기호 제거) + 어순 무관 유사도 + 고유 핵심어 확인.
# 2026-12-08 보강: 숫자/금액·동의어 정규화 + 지역 충돌 없는 고유 사건 핵심어 기반 저유사도(0.15+) 병합.
TITLE_SIMILARITY_THRESHOLD = 0.45
TITLE_SORTED_SIMILARITY_THRESHOLD = 0.48
TITLE_HIGH_SIMILARITY_THRESHOLD = 0.72
TITLE_SHORT_TOKEN_SIMILARITY_THRESHOLD = 0.55
TITLE_SHARED_TOKEN_MIN_OVERLAP = 0.40
TITLE_SHARED_TOKEN_MIN_SIMILARITY = 0.30
TITLE_LONG_COMPOUND_MIN_LENGTH = 5
TITLE_LONG_COMPOUND_MIN_SIMILARITY = 0.40
EVENT_TOKEN_MIN_SIMILARITY = 0.15
EVENT_TOKEN_COMPOUND_MIN_LENGTH = 6
EVENT_TOKEN_MATCHED_MIN_CHARS = 5
CROSS_RUN_LOCAL_COMPOUND_MIN_SIMILARITY = 0.25
REGION_PREFIX_COMPOUND_MIN_REMAINDER = 4

# 본문/요약 앞부분 기반 고유 사실 매칭 상수 (2026-12-10 보강)
BODY_FACT_MAX_CHARS = 500              # 본문·AI 요약에서 사실 핵심어를 추출할 앞부분 최대 글자 수
BODY_FACT_MIN_BODY_CHARS = 30          # 한쪽 본문이 실질적으로 존재한다고 보는 최소 글자 수
BODY_FACT_MIN_SHARED_STRONG = 4        # 금액/숫자 없이 고유 사실 핵심어만으로 매칭할 최소 개수
BODY_FACT_MIN_STRONG_WITH_NUM = 2      # 금액/숫자 1개 이상 일치 시 필요한 고유 핵심어 최소 개수
BODY_FACT_EDITORIAL_MIN_STRONG = 4     # 사설·칼럼과 스트레이트 보도 병합 시 필요한 고유 핵심어 최소 개수
BODY_FACT_TITLE_ONLY_MIN_STRONG = 3    # 한쪽이 제목뿐일 때 다른 쪽 본문/요약과 겹쳐야 하는 최소 고유 핵심어 개수
BODY_FACT_TITLE_ONLY_MIN_OVERLAP = 0.50
BODY_FACT_STRONG_MIN_TOTAL_CHARS = 12  # 숫자 없는 본문 사실 매칭 시 고유 핵심어 합산 최소 글자 수
BODY_FACT_NUM_STRONG_MIN_CHARS = 6     # 숫자 일치 시 고유 핵심어 합산 최소 글자 수
COMPOUND_JOIN_MIN_LENGTH = 4           # 띄어쓰기 차이 복합어 결합 일치 최소 길이

# 같은 정당 지역위원회·도당 성명의 타 매체 중복 보도 매칭 상수 (2026-12-15 보강)
_PARTY_STATEMENT_NAMES: tuple[str, ...] = ("정의당", "진보당", "노동당", "녹색당")
PARTY_STATEMENT_MIN_SIMILARITY = 0.35
PARTY_STATEMENT_BODY_MIN_STRONG = 2
PARTY_STATEMENT_BODY_MIN_LONG_LEN = 3
PARTY_STATEMENT_BODY_MIN_CHARS = 6
PARTY_STATEMENT_BODY_NO_BRIDGE_MIN_STRONG = 3
PARTY_STATEMENT_BODY_NO_BRIDGE_MIN_CHARS = 10
_STANCE_SUPPORT_KEYWORDS: tuple[str, ...] = ("찬성", "환영", "지지")
_STANCE_OPPOSE_KEYWORDS: tuple[str, ...] = ("반대", "부결", "철회", "규탄", "중단", "폐기")

# 대표 기사 선정 시 "본문이 넉넉한 일반 기사"로 보는 기준 길이 (80~110자 구글알리미 미리보기와 구분)
RICH_CONTENT_LENGTH = 200

# 요약 직전 본문 보완이 최종 실패한 비신뢰 구글알리미·구글뉴스 기사에 요구하는 최소 본문 길이
# (이 미만이면 코멘트 없는 반쪽 요약으로 발송하지 않고 묶음 내 정상 기사로 교체하거나 제외한다)
UNTRUSTED_MIN_BODY_LENGTH = 100

# 본문 없는 영상 링크(유튜브 등)의 정기 브리핑 최대 허용 경과 시간 (기본 24시간)
DEFAULT_NO_BODY_VIDEO_MAX_AGE_HOURS = 24
_KST = timezone(timedelta(hours=9))

# 대응 필요도 정렬 가중치 (같은 중요도 내 우선순위: high=2 > medium=1 > none=0)
RESPONSE_NEEDED_PRIORITY: dict[str, int] = {
    "high": 2,
    "medium": 1,
    "none": 0,
}

# 비교용 제목 정규화 패턴 (화면 표시용 article.title은 절대 수정하지 않음)
# 다단 경로·매체 꼬리표(예: " - NEWS > 상세 | MBC경남", " | 뉴스 > 사회 | OO일보") 선제 제거
_TRAILING_BREADCRUMB_MEDIA_RE = re.compile(
    r"\s+[-|ㅣ｜]\s+[^-|ㅣ｜]*>[^-|ㅣ｜]*(?:\s+[-|ㅣ｜]\s+[^-|ㅣ｜]+)*$"
)
_TRAILING_MEDIA_RE = re.compile(r"\s+[-|ㅣ｜]\s+[^-|ㅣ｜]+$")
_TRAILING_PIPE_SEGMENT_RE = re.compile(r"(?:\s+[|ㅣ]\s+|\s*｜\s*)[^-|ㅣ｜]{1,20}$")
# 앞쪽 대괄호·겹낫표·꺾쇠 말머리([속보], [핫라인], 【핫라인】, <뉴스데스크>, 〈짧은뉴스〉 등) 제거
_LEADING_BRACKET_TAG_RE = re.compile(
    r"^(?:(?:\[[^\]]+\]|【[^】]+】|〈[^〉]+〉|《[^》]+》|<[^>]{1,20}>)\s*)+"
)
# 괄호 없이 구분자로 시작하는 방송·코너 머리말(예: "핫라인 | ...", "뉴스데스크｜...") 제거
_LEADING_BROADCAST_CORNER_RE = re.compile(
    r"^(?:핫라인|뉴스데스크|뉴스\s*\d+|이슈&현장|짧은뉴스|자막뉴스|풀영상|생중계|LIVE|뉴스특보|뉴스라인|뉴스룸|뉴스와이드|정치부회의)\s*[|ㅣ｜/:·]\s*",
    re.IGNORECASE,
)
# 복합 방송·영상 제목의 절 분리 구분자(예: '[핫라인] A···B', 'A…B', 'A / B')
_BROADCAST_CLAUSE_SPLIT_RE = re.compile(r"\s*(?:···|\.{3}|…|\s+/\s+|\s+[|ㅣ]\s+|\s*｜\s*)\s*")
# 언론 제목 한자 약어 비교 전용 변환 규칙 (오치환 없는 대표 약어만 선별, _SHARED_SUFFIX_ABBREV_RE보다 먼저 적용)
# 예: "부산·경남銀" → "부산·경남은행" → "부산은행 경남은행"
_MEDIA_HANJA_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"銀"), "은행"),
    (re.compile(r"檢"), "검찰"),
    (re.compile(r"警"), "경찰"),
    (re.compile(r"(?<=[가-힣])黨"), "당"),
    (re.compile(r"(?<=[가-힣])市"), "시"),
    (re.compile(r"(?<=[가-힣])道"), "도"),
    (re.compile(r"(?<=[가-힣])郡"), "군"),
    (re.compile(r"(?<=[가-힣])大"), "대"),
)

# 한국어 가운뎃점 축약어 보완 (예: "경남·부산은행" → "경남은행 부산은행", 이미 풀어진 "부산은행·경남은행"은 제외)
_SHARED_SUFFIX_ABBREV_RE = re.compile(
    r"(?:^|(?<=[\s'\"‘’“”(\[]))([가-힣]{2})[·ㆍ]([가-힣]{2})(은행|노조|병원|공항|산단|항만|지부)"
)
# 숫자 내부 쉼표("7,866억" → "7866억"), 한글 단위 숫자("7천8백억" → "7800억"), 금액 공백("7866억 원" → "7866억원") 정리
_DIGIT_COMMA_RE = re.compile(r"(?<=\d),(?=\d)")
_KOREAN_UNIT_NUM_RE = re.compile(r"(?:(\d+)천)?(?:(\d+)백)?(?:(\d+)십)?(\d)?(억|만|조)")
_AMOUNT_WON_SPACE_RE = re.compile(r"(\d+(?:억|만|조))\s+원")
_TITLE_PUNCT_RE = re.compile(
    r"(?:(?<!\d)\.|(?<=\d)\.(?!\d)|['\"‘’“”`·ㆍ…,!?/()\[\]<>~:;–—\-*])+"
)

# 사설·칼럼·기고 등 의견 기사 말머리 판별 (스트레이트 보도와 저유사도 오병합 방지)
# 대괄호([사설]·[OO칼럼]·[기자수첩]), 겹괄호·꺾쇠(【기자칼럼】·《칼럼》), 대괄호 없는 시작 말머리(현장칼럼-·사설-·기자수첩-·기자수첩 ... 등)를 포함한다.
_EDITORIAL_PREFIX_RE = re.compile(
    r"^(?:"
    r"\[[^\]\n]{0,20}(?:사설|칼럼|기고|시론|기자\s*수첩|천왕봉|촉석루|정정당담|기자의?\s*시각|데스크\s*(?:시각|시선)|세상을\s*보며|독자\s*투고|오피니언|발언대)[^\]\n]{0,10}\]"
    r"|사설\]"
    r"|【[^】\n]{0,40}(?:칼럼|시론|사설|기고|기자\s*수첩|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고|발언대)[^】\n]{0,40}】"
    r"|《[^》\n]{0,25}(?:칼럼|시론|사설|기고|기자\s*수첩|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고|발언대)[^》\n]{0,15}》"
    r"|〈[^〉\n]{0,25}(?:칼럼|시론|사설|기고|기자\s*수첩|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고|발언대)[^〉\n]{0,15}〉"
    r"|<[^>\n]{0,25}(?:칼럼|시론|사설|기고|기자\s*수첩|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고|발언대)[^>\n]{0,15}>"
    r"|(?:(?:[가-힣A-Za-z0-9]{1,8}\s?)?(?:칼럼|시론|사설)|(?:독자|특별|외부|초대|초청|시민|전문가|현장|긴급|연속|명사|기획|열린|경남|지역)?\s*기고|기자\s*수첩|기자의?\s*시각|기자\s*발언대|데스크\s*(?:칼럼|시각|시선)|독자\s*투고|오피니언)\s*[-–—:：|ㅣ｜\]]"
    r"|(?:[가-힣A-Za-z0-9]{1,8}(?:칼럼|시론)|(?:독자|특별|외부|초대|초청|시민|전문가|현장|긴급|연속|명사|기획)기고|기자\s*수첩|기자의?\s*시각|기자\s*발언대|데스크\s*(?:칼럼|시각|시선)|독자\s*투고|오피니언)\s+\S"
    r")",
    re.IGNORECASE,
)
# 전국 다수 지역 나열 표현(예: "서울 등 5개 지역")은 특정 단일 지역 충돌로 보지 않는다
_MULTI_REGION_LIST_RE = re.compile(r"[가-힣]{2,4}\s+등\s+\d+개\s*(?:지역|시도|시군|곳)")

# 비교 전용 동의어·표기 변형 통일 규칙 (순서대로 적용, 원본 article.title은 건드리지 않음)
_CANONICAL_PHRASE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"필수경비"), "의무경비"),
    (re.compile(r"의무경비\s+부족"), "의무경비 미편성"),
    (re.compile(r"돌려막기식?\s*예산"), "돌려막기예산"),
    (re.compile(r"돌려막기식"), "돌려막기"),
    (re.compile(r"지방노동감독(?:제|관)"), "지방노동감독"),
    (re.compile(r"(?<![A-Za-z0-9가-힣])bnk\s*은행", re.IGNORECASE), "경남은행"),
    (re.compile(r"(?<![가-힣])합병"), "통합"),
    (re.compile(r"선거법\s+무혐의"), "사법리스크"),
    (re.compile(r"쇄신"), "개혁"),
    (re.compile(r"섬\s+진료"), "병원선 진료"),
    (re.compile(r"세관\s+출입국"), "국제공항 세관 출입국"),
    (re.compile(r"탄핵소추안"), "탄핵안"),
    # 2026-12-10 보강: 띄어쓰기·유사 표현 통일 (비상수송대책 상황실, 철도파업, 민선 9기, 지역 주도 등)
    (re.compile(r"민선\s+(\d+)기"), r"민선\1기"),
    (re.compile(r"지역\s+주도"), "지역주도"),
    (re.compile(r"비상수송대책\s+상황실"), "비상수송대책상황실"),
    (re.compile(r"비상수송(?:대책상황실|대책본부|대책|체제|체계)"), "비상수송대책"),
    (re.compile(r"(?<![가-힣])철도파업"), "철도노조 파업"),
    (re.compile(r"파업예고"), "파업 예고"),
    (re.compile(r"예비(?:차량|버스)"), "예비차량"),
    (re.compile(r"소형모듈원전"), "소형모듈원자로"),
    # 2026-12-19 보강: 주요 한글/영문 약어 표기 통일 (AAV↔미래항공기체, UAM↔도심항공교통, SMR↔소형모듈원자로)
    (re.compile(r"(?<![A-Za-z0-9])aav(?![A-Za-z0-9])", re.IGNORECASE), "미래항공기체"),
    (re.compile(r"(?<![A-Za-z0-9])uam(?![A-Za-z0-9])", re.IGNORECASE), "도심항공교통"),
    (re.compile(r"(?<![A-Za-z0-9])smr(?![A-Za-z0-9])", re.IGNORECASE), "소형모듈원자로"),
    # 2026-12-23 보강: 산업전기요금↔산업용 전기요금, 화살표 기호(↓/↑) 표기 통일
    (re.compile(r"산업(?:용)?\s*(?:지역\s*)?전기요금(?:제)?"), "산업용전기요금"),
    (re.compile(r"↓"), " 인하 "),
    (re.compile(r"↑"), " 인상 "),
    # 2026-12-27 보강: 산재 사망·사고 표현(추락사↔추락해 숨져·추락사고 사망 등),
    # 지방이전·이전계획 및 같은 기관 발표 문서 형식(성명서↔결의안 등) 표기 통일
    (re.compile(r"(추락|질식|감전|매몰|끼임|깔림|붕괴|폭발|화재)사고"), r"\1 사고"),
    (re.compile(r"(추락|질식|감전|매몰|끼임)사(?:로|에|의|를|은|는|이|가|도|한)?(?=\s|$)"), r"\1 사망"),
    (re.compile(r"(?<![가-힣])압사(?:로|에|의|를|은|는|이|가|도|한)?(?=\s|$)"), "깔림 사망"),
    (re.compile(r"떨어져\s*(?:숨져|숨진|숨졌다|사망)"), "추락 사망"),
    (re.compile(r"(추락|질식|감전|매몰)(?:해|한|돼|된|하다|하며|했다|됐다)(?=\s|$)"), r"\1"),
    (re.compile(r"(?<![가-힣])깔(?:려|린)(?=\s|$)"), "깔림"),
    (re.compile(r"(?<![가-힣])끼(?:여|어|인)(?=\s|$)"), "끼임"),
    (re.compile(r"(?<![가-힣])숨(?:져|진|졌다)(?=\s|$)"), "사망"),
    (re.compile(r"지방이전"), "지방 이전"),
    (re.compile(r"이전(?:계획|방안)"), "이전 계획"),
    (re.compile(r"(?:성명서|결의안|건의안|입장문|호소문)"), "성명"),
)

# 방송 원고·통신사 바이라인·언론사 저작권 고지 등 본문 정형 잡음 제거 패턴
_BODY_NOISE_RE = re.compile(
    r"(?:\[(?:앵커|리포트|기자|[^\]]{1,15})\]|<(?:앵커|기자|리포트)>|속보\s*=|"
    r"\([^)]{1,20}=\s*[^)]{1,15}\)\s*[가-힣]{2,4}\s*기자\s*=|"
    r"<[^<>]*(?:저작권|무단전재|재배포)[^<>]*>|"
    r"[가-힣]{2,4}\s*기자의\s*다른기사\s*검색)"
)
# 한국어 서술어·어미로 끝나는 일반 동사/형용사 제거 (본문 고유 명사 추출 정밀도 향상)
_VERB_ENDING_RE = re.compile(
    r"(?:했다|됐다|된다|한다|있다|없다|였다|았다|었다|습니다|입니다|겠다|했다며|한다고|된다고|"
    r"이라며|이라고|밝혔|말했|전했|보였|나타났|이어졌|드러났|확인됐|예상된|전망된|추진한|추진된|"
    r"진행한|진행된|마련한|마련된|열렸다|열린|가졌다|내놨다|제시했|요구했|촉구했|건의했|전달했|"
    r"기록했|증가했|감소했|줄었다|늘었다|올랐다|내렸다|선정됐|추정된|알려졌|전해졌)$"
)

# 금액·인원·대수·건수·소수점 비율 등 사건 특정 숫자 사실 추출 패턴
_NUM_EOK_RE = re.compile(r"(\d+)억")
_NUM_JO_RE = re.compile(r"(\d+)조")
_NUM_MANWON_RE = re.compile(r"(\d{2,})만원")
_NUM_MAN_MYEONG_RE = re.compile(r"(\d+)만\s*(\d{1,4})?명")
_NUM_MYEONG_RE = re.compile(r"(?<!\d)(\d{2,})명")
_NUM_DAE_RE = re.compile(r"(?<!\d)(\d{2,})대(?![학통])")
_NUM_COUNT_RE = re.compile(r"(?<!\d)(\d{2,})(?:개소|곳|개|건)")
_NUM_PERCENT_RE = re.compile(r"(\d+\.\d+)%")
_NUM_DECIMAL_WON_RE = re.compile(r"(\d+\.\d+)원")
_NUM_MANTON_RE = re.compile(r"(\d{2,})만\s*(?:t|톤)", re.IGNORECASE)

# 사건 단계 반전(예고/대비 vs 잠정합의/파업유보/타결/수정의결) 충돌 차단 키워드
_STAGE_RESOLUTION_KEYWORDS = (
    "잠정합의", "잠정 합의", "최종합의", "최종 합의", "파업 유보", "파업유보",
    "파업 철회", "파업철회", "파업 종료", "타결", "수정의결", "원안가결",
)
_STAGE_PRE_EVENT_KEYWORDS = (
    "파업예고", "파업 예고", "총파업 예고", "총파업 대비", "비상수송", "비상상황실",
    "심사 돌입", "심의 돌입", "협상결렬", "협상 결렬", "파업 초읽기", "파업 기로",
)
# 중대재해·사고 전개 전환 보호 키워드 (진행·구조 중 → 사망 확인·행정조치 전환)
_STAGE_ACCIDENT_ONGOING_KEYWORDS: tuple[str, ...] = (
    "고립", "실종", "매몰", "구조 중", "구조중", "구조 작업", "구조작업",
    "인명 구조", "인명구조", "구조 나서", "구조 총력", "수색 중", "수색중",
)
# '구조' 단독 표현 중 비(非)인명구조 문맥(구조조정·구조적·산업구조 등) 오탐 방지용 제외어
_NON_RESCUE_STRUCTURE_WORDS: tuple[str, ...] = (
    "구조조정", "구조적", "구조개혁", "구조 개혁", "구조개편", "구조 개편",
    "구조물", "지배구조", "산업구조", "임금구조", "고용구조", "인구구조",
    "재정구조", "수익구조", "유통구조", "사회구조", "권력구조", "경제구조", "인력구조",
)
_STAGE_ACCIDENT_OUTCOME_KEYWORDS: tuple[str, ...] = (
    "사망", "숨져", "숨진", "시신", "특별감독", "작업중지", "작업 중지",
    "추락사", "질식사", "감전사", "매몰사", "압사", "끼임사",
)

# 날짜·순번·비율·순수 금액/수치 토큰 판별 (본문 고유 텍스트 핵심어에서 제외해 숫자 중복 카운트 및 날짜 오탐 방지)
_DATE_OR_NUM_TOKEN_RE = re.compile(
    r"^(?:제?\d+(?:\.\d+)?[년월일시분초회차기개곳건명원억조만%대]+|\d+(?:\.\d+)?%?|\d+만\d*[명원]?)$"
)
# '~도'가 조사가 아니라 한자어 어근인 복합명사 보호 (예: 지역주도 → 지역주 방지)
_PROTECTED_DO_SUFFIXES = (
    "주도", "제도", "속도", "온도", "연도", "강도", "밀도", "한도", "철도", "수도", "지도", "보도", "태도", "정도",
)
# 제목 교량(title bridge) 검사 시 무시할 일반 기관·지역·상투어
_TITLE_BRIDGE_IGNORED = frozenset({
    "경남", "경남도", "경상남도", "경남도의회", "도의회", "시의회", "군의회",
    "도의원", "시의원", "군의원", "의원", "경남교육청", "경남도교육청", "교육청",
    "양산", "양산시", "김해", "김해시", "창원", "창원시", "창원특례시",
    "진주", "진주시", "거제", "거제시", "통영", "밀양", "사천", "마산", "진해",
    "부산", "울산", "전국", "지역", "도내", "시민", "도민", "정부", "국회",
    "내년", "올해", "오늘", "내일", "지난", "최근", "내년부터", "역대", "최대",
    "촉구", "발표", "추진", "개최", "운영", "지원", "강화", "대책", "방안",
    "마련", "계획", "사업", "관련", "확대", "반발", "우려", "요구", "지적",
    "발의", "통과", "논의", "검토", "진행", "실시", "논란", "확보", "개선",
    "예산", "예산안", "조례", "조례안", "심사", "심의", "본회의", "정례회",
    "예결위", "예결특위", "위원회", "기자회견", "성명", "사설", "칼럼",
    "그대로", "여부", "밀양시장", "통영시장", "사천시장", "양산시장", "김해시장", "창원시장", "진주시장", "거제시장",
})

# 본문 고유 사실 핵심어에서 제외할 일반 기관·직함·법원 접미사
_BODY_GENERIC_SUFFIXES = (
    "위원회", "시의회", "도의회", "군의회", "지방법원", "지법", "단독", "판사",
    "시장", "군수", "구청장", "경찰서", "경찰청", "교육청", "노동조합",
)
# '40대', '50대' 등 연령대 표현은 차량/장비 대수(예: 68대)에서 제외
_AGE_DECADE_NUMS = frozenset({10, 20, 30, 40, 50, 60, 70, 80, 90})

# 본문 고유 사실 매칭에서 광범위 주제어·상투어·법원/의회/보도자료 정형어를 제외하기 위한 보조 목록
_BROAD_BODY_WORDS = frozenset({
    "청년", "청년층", "일자리", "취업자", "노동", "노동자", "근로자", "파업", "산재", "노조",
    "기후", "환경", "탄소", "여성", "어르신", "노인", "아동", "복지", "돌봄", "의료", "병원",
    "건강", "산업", "경제", "제조업", "조선", "방산", "기업", "주민", "시민", "도민", "국민",
    "지자체", "행정", "행정통합", "공공", "공공의료", "시설", "안전", "현장", "피해", "예방",
    "구축", "확충", "정비", "재정비", "개편", "출범", "신설", "투입", "유치", "기반", "체계",
    "모델", "방향", "과제", "성과", "현황", "비전", "전략", "성장", "발전", "위기", "변화",
    "방침", "예정", "시작", "종료", "유지", "평가", "수준", "규모", "비중", "비율", "증가",
    "감소", "반등", "최소", "최고", "최다", "지난해", "상반기", "하반기", "이번", "이날",
    "당초", "본격", "본격화", "적극", "직접", "전체", "전반", "각각", "모두", "특히", "다만",
    "아울러", "한편", "현재", "당시", "이후", "이전", "이상", "이하", "분야", "부문", "기준",
    "결과", "상황", "문제", "필요", "중요", "가능", "어려움", "부족", "한계", "격차", "심화",
    "악화", "인구", "유출", "시군", "권역", "광역", "지방", "수도권", "국가", "글로벌", "세계",
    "최강", "미래", "혁신", "공약", "시정", "도정", "의정", "부서", "기관", "단체", "협의",
    "협력", "공동", "통합", "연대", "교류", "간담회", "토론회", "설명회", "회의", "위원장",
    "관계자", "참석자", "담당자", "졸업자", "대학", "교사", "학부모", "공모", "주관", "보고",
    "보고서", "분석", "조사", "건의", "해소", "지방비", "국비", "참석", "계획", "정책",
    "방안", "추진", "운영", "지원", "확대", "강화", "개선", "조성", "확보", "도입", "선정",
    "검토", "논의", "점검", "대책", "대응", "발표", "개최", "우려", "반발", "강조", "지적",
    "설명", "열어", "위한", "대한", "관한", "따른", "있는", "없는", "하는", "되는", "같은",
    "다른", "새로운", "다양한", "높은", "많은", "것으로", "따르면", "대해", "밝혀", "말해",
    "전년", "전년도", "민선", "지역별", "맞춤형", "실효성", "생활권", "위기감", "추세",
    # 보도자료·행사·기관 정형어 (교육청·지자체 별개 보도자료 오병합 방지)
    "공유", "공유하기", "특강", "역량", "우수", "사례", "행사", "담당", "성과나눔회", "성과공유회",
    "나눔회", "공유회", "지원사업", "사업별", "참여", "경상남도교육청", "경남도교육청",
    "경상남도의회", "경상남도", "경남도지사", "대한민국", "권순기", "박종훈", "교육감",
    # 법원·검찰·경찰 사건 정형어 (별개 재판/수사 기사 오병합 방지)
    "혐의", "피고인", "재판부", "재판", "선고", "항소", "항소심", "기각", "징역", "벌금",
    "판사", "법원", "검찰", "수사", "기소", "입건", "송치", "구속", "집행유예", "집유",
    # 의회 정례회·5분 자유발언 정형어 (같은 회기 다른 의원 발언 오병합 방지)
    "자유발언", "본회의", "정례회", "임시회", "상임위", "예결특위", "예결위", "행정사무감사",
    "질의", "건의안", "조례안", "결의안", "대표발의", "만장일치", "의결", "통과", "심의",
    "심사", "예비심사", "수정", "복원", "삭감", "증액", "문턱",
    # 조사 잔여·일반 부사/동사
    "등을", "등은", "등의", "등에", "등이", "등과", "등도", "것으", "것이", "것을", "것은", "것에",
    "명의", "명이", "명을", "속에", "오히려", "밝혔다", "말했다", "전했다", "했다", "됐다",
    "선정됐다고", "밝혔다고", "말했다고", "전했다고", "반영한", "여전", "잇따라", "무더기",
    "앞두고", "따라", "위해", "통해", "비롯해", "가운데", "대상이", "대상을", "있으며",
    "위반", "사업장", "적발", "지급", "체불", "계약", "의혹", "제기", "갈등", "해법",
    "민주노총", "한국노총", "공공연대노조", "기금운용계획안", "양형", "기소된",
    "여부", "그대로", "신규", "시는", "도는", "군은", "받고", "활용한", "종합적", "정지",
})

# 6자 이상 복합어라도 단독 일치만으로 병합하지 않을 기관·단체·법안·시설 접미사
# (예: 달빛어린이병원·초광역특구법·석탄화력발전소 등 단일 단어 오병합·오삭제 방지)
_ORG_TOKEN_SUFFIXES = (
    "은행", "공사", "공단", "병원", "학교", "협회", "재단", "센터",
    "의회", "교육청", "위원회", "구청", "시청", "도청", "경찰청",
    "조합", "노조", "그룹", "지주", "도당", "시당", "정당", "구단",
    "법", "특별법", "특구법", "개정안", "조례안", "시행령", "기본법", "지원법",
    "발전소", "공항", "항만", "산단", "산업단지",
    "대책위", "협의회", "추진단", "운동본부", "연대회의", "체계", "시스템",
)

# 48시간 회차 간 저유사도 중복 삭제에서도 단독 일치로 인정하는 명시적 단일 현안 복합어
_UNIQUE_CROSS_RUN_COMPOUNDS = frozenset({"돌려막기예산", "지방노동감독"})

# 경남도 단일 고유 자산·현안 명사 (양쪽 제목 모두 경남/경남도 맥락일 때 같은 사안으로 인정)
_UNIQUE_PROVINCIAL_ISSUE_TOKENS = frozenset({"병원선"})

# 사건 고유 핵심어 추출 시 추가 제외할 상임위·예산·연도·타시도·상투어·반복 일반 주제어
# (서로 다른 상임위 심사·기관 보도·일반 주제어 2개 조합 오병합·오삭제 방지)
_EXTRA_GENERIC_EVENT_WORDS = frozenset({
    "교육", "학교", "학생", "국비", "사업", "추경", "본예산", "예산", "예산안",
    "위원회", "교육위", "교육위원회", "문화복지위", "문화복지위원회",
    "경제환경위", "경제환경위원회", "기획행정위", "기획행정위원회",
    "농해양수산위", "건설소방위", "예결특위", "상임위", "특별위원회",
    "내년도", "올해", "내년", "오늘", "어제", "전년",
    "1년", "2년", "3년", "4년", "5년", "10년",
    "제1회", "제2회", "제3회", "제4회",
    "국회", "정부", "도청", "시청", "군청", "경찰", "경찰청", "경남경찰", "경남경찰청",
    "노동부", "고용노동부", "양산지청", "창원지청", "진주지청", "통영지청",
    "경남도의원", "창원시의원", "양산시의원", "김해시의원", "진주시의원", "거제시의원",
    "의원", "시장", "지사", "대통령", "장관", "대표", "회장", "원장", "청장", "교육감",
    "유감", "깊은", "발생", "방문", "진행", "개최", "선정",
    "비판", "촉구", "반발", "반대", "찬성", "환영", "규탄", "논란", "입장", "주장", "지적", "강조", "기대", "전망",
    "개선", "대책", "대응", "지원", "확대", "강화", "현안", "논의", "점검", "확인",
    "관련", "대상", "위해", "통해", "따라", "함께", "가운데", "대한", "위한",
    "기자", "언론", "매체", "보도", "속보", "단독", "사설", "칼럼",
    "서울", "경기", "인천", "대전", "대구", "광주", "세종", "강원",
    "충북", "충남", "전북", "전남", "경북", "제주", "전남광주",
    # 2026-12-19 보강: 여러 별개 사건에 반복 등장하는 일반 주제어(단독·2개 조합 오탐 차단)
    "노동", "노동자", "근로자", "작업자", "사망", "사망사고", "숨져", "창고", "현장", "사고", "산재",
    "기후", "위기", "기후위기", "환경", "탄소", "탄소중립", "폐지", "전환", "대응체계",
    "탄핵", "책임", "정치", "정치적", "법안", "특검",
    "직장", "직장내", "괴롭힘", "직장내괴롭힘",
    "ai", "인공지능", "데이터센터", "플랫폼", "체계", "시스템",
})
_YEAR_TOKEN_RE = re.compile(r"^\d{4}년?도?$")
_PURE_NUMBER_RE = re.compile(r"^\d+$")
# 정당 조직명(경남도당·거제시위원회 등)은 사건 고유 핵심어가 아니므로 서로 다른 성명 오병합을 막기 위해 제외한다
_PARTY_CHAPTER_TOKEN_RE = re.compile(
    r"^(?:(?:경남|경상남도|부산|울산|서울|경기|인천|대구|대전|광주|세종|강원|충북|충남|전북|전남|경북|제주)?(?:도당|시당)"
    r"|중앙당|지역위원회|[가-힣]{2,4}(?:시|군|구)위원회)$"
)

# 같은 사건 판정에서 제외할 일반 기관명·지역명·흔한 기사 동사 (오병합 방지용)
# 예: "경남도의회 A의원 예산 지적" vs "경남도의회 B의원 조례 발의"가 기관명·의원만 겹쳐 묶이지 않게 한다.
_GENERIC_TITLE_WORDS = frozenset({
    "경남", "경남도", "경상남도", "경남도의회", "도의회", "시의회", "군의회",
    "도의원", "시의원", "군의원", "의원", "경남교육청", "경남도교육청", "교육청",
    "양산", "양산시", "양산시의회", "양산시장", "양산시청",
    "김해", "김해시", "김해시의회", "김해시장", "김해시청",
    "창원", "창원시", "창원특례시", "창원시의회", "창원특례시의회", "창원시장", "창원시청",
    "진주", "진주시", "진주시의회", "진주시장", "진주시청",
    "거제", "거제시", "거제시의회", "거제시장", "거제시청",
    "통영", "통영시", "밀양", "밀양시", "사천", "사천시", "마산", "진해",
    "의령", "의령군", "함안", "함안군", "창녕", "창녕군", "고성", "고성군",
    "남해", "남해군", "하동", "하동군", "산청", "산청군", "함양", "함양군",
    "거창", "거창군", "합천", "합천군", "군수", "군청",
    "부산", "울산", "전국", "지역", "도내", "시민", "도민",
    "내년", "올해", "오늘", "내일", "지난", "최근", "내년부터", "앞으로", "역대", "최대",
    "촉구", "발표", "추진", "개최", "운영", "지원", "강화", "대책", "방안",
    "마련", "계획", "사업", "관련", "확대", "확산", "반발", "우려", "요구",
    "지적", "발의", "통과", "채택", "논의", "검토", "진행", "실시", "논란",
    "확보", "주요", "개선", "예산", "예산안", "조례", "조례안", "심사", "심의",
    "대표발의", "본회의", "정례회", "예결위", "위원회", "기자회견", "성명",
    "소식", "기사", "보도", "뉴스",
    "국민의힘", "더불어민주당", "민주당", "정의당", "진보당", "녹색당", "노동당",
})

# 한국어 조사 제거용 접미사 (긴 조사부터 검사)
_KOREAN_PARTICLES = (
    "에서는", "에서도", "에서의", "으로는", "으로도", "에게는", "에게서",
    "까지도", "부터는", "이라는", "라며", "라고",
    "에서", "에게", "으로", "까지", "부터", "처럼", "보다", "마저", "조차",
    "하고", "하며", "에도", "에는",
    "은", "는", "이", "가", "을", "를", "의", "에", "도", "로", "와", "과", "서", "만",
)

# 서로 다른 시·군·타시도 기사 간 오병합을 막기 위한 지역명 매핑
# 두 제목 모두 지역명을 명시했는데 겹치는 지역이 하나도 없으면 별개 지역 사건으로 본다.
_LOCAL_CONFLICT_REGIONS: dict[str, tuple[str, ...]] = {
    "양산": ("양산", "물금", "웅상", "덕계", "평산", "서창", "사송"),
    "김해": ("김해",),
    "진주": ("진주",),
    "창원": ("창원", "마산", "진해"),
    "거제": ("거제",),
    "통영": ("통영",),
    "밀양": ("밀양",),
    "사천": ("사천",),
    "의령": ("의령",),
    "함안": ("함안",),
    "창녕": ("창녕",),
    "고성": ("고성",),
    "남해": ("남해",),
    "하동": ("하동",),
    "산청": ("산청",),
    "함양": ("함양",),
    "거창": ("거창",),
    "합천": ("합천",),
    "서울": ("서울",),
    "경기": ("경기",),
    "인천": ("인천",),
    "대전": ("대전",),
    "대구": ("대구",),
    "광주": ("광주",),
    "세종": ("세종",),
    "강원": ("강원",),
    "충북": ("충북", "충청북"),
    "충남": ("충남", "충청남"),
    "전북": ("전북", "전라북"),
    "전남": ("전남", "전라남"),
    "경북": ("경북", "경상북"),
    "제주": ("제주",),
}

_REGION_TOKEN_PREFIXES: tuple[str, ...] = tuple(
    sorted(_LOCAL_CONFLICT_REGIONS.keys(), key=len, reverse=True)
)


@lru_cache(maxsize=1)
def _get_untrusted_gyeongnam_sources() -> frozenset[str]:
    """feeds.yaml에서 경남 전용 비신뢰 피드(scope=gyeongnam, trusted=false) 이름 집합을 1회 로드한다."""
    try:
        return frozenset(
            str(feed["name"])
            for feed in load_feeds()
            if feed.get("scope") == "gyeongnam"
            and feed.get("trusted", True) is False
            and feed.get("name")
        )
    except Exception as e:
        logger.warning(f"경남 비신뢰 피드 목록 로드 실패(빈 집합 사용): {e}")
        return frozenset()


@lru_cache(maxsize=1)
def _get_default_collect_exclude_rules() -> dict:
    """keywords.yaml의 collect_exclude 설정을 1회 읽어 캐시한다."""
    try:
        return load_collect_exclude_rules()
    except Exception as e:
        logger.warning(f"collect_exclude 설정 로드 실패(빈 규칙 사용): {e}")
        return {}


# 섹션 간 같은 사건 병합 시 섹션 우선순위 (작을수록 우선: 주제·정당 > 일반 지역정치 > 시군)
_LABOR_SECTION_NUMBER = 1
_REGIONAL_POLITICS_SECTION_NUMBER = 6
_REGIONAL_POLITICS_PRIORITY = 50
_SIGUN_SECTION_PRIORITY = 100

# 노동(1번) 섹션의 노조·노동계 입장·반발 기사가 일반 지역정치·시군 묶음에 흡수되지 않도록
# 판별하는 노동 주체 키워드 (양쪽 모두 노조·노동계를 다룬 동일 사건은 기존대로 병합 허용)
_LABOR_UNION_STANCE_ACTORS: tuple[str, ...] = (
    "노조",
    "노동조합",
    "노동계",
    "민주노총",
    "한국노총",
    "총연맹",
    "공공운수",
    "공공연대",
    "금속노조",
    "전교조",
    "공무원노조",
    "노련",
)

# other 카테고리 구제 안전망 기준 (6번 경남 지역 정치·선거 섹션으로 배치):
# - 전국 포함: importance >= 4 이고 response_needed == "high"
# - 경남 관련(scope in {"gyeongnam", "both"}): importance >= 4 이고 response_needed in {"high", "medium"}
# (response_needed == "none", 3점 이하, 전국(national) medium 기사는 잡기사 유입 방지를 위해 미구제)
CRITICAL_OTHER_MIN_IMPORTANCE = 4
CRITICAL_OTHER_REQUIRED_RESPONSE = "high"
CRITICAL_OTHER_GYEONGNAM_RESPONSES: frozenset[str] = frozenset({"high", "medium"})
CRITICAL_OTHER_FALLBACK_CATEGORY = "regional_politics"


@dataclass
class ArticleGroup:
    """같은 이슈를 다룬 기사 묶음"""

    primary: Article  # 대표 기사 (중요도 최고, 요약 있는 것 우선)
    related: list[Article] = field(default_factory=list)  # 관련 기사들

    @property
    def all_articles(self) -> list[Article]:
        return [self.primary] + self.related


@dataclass
class Section:
    number: int
    name: str
    emoji: str
    articles: list[Article]
    groups: list[ArticleGroup] = field(default_factory=list)
    # 소제목별 묶음 (시군 섹션만 사용): [("양산", [묶음...]), ("김해", [...]), ...]
    subsections: list[tuple[str, list[ArticleGroup]]] = field(default_factory=list)


# ── 10개 섹션 정의 ───────────────────────────
# (번호, 이름, 이모지, 카테고리, 스코프 필터)
# 섹션 10(시군)은 category/scope_filter를 무시하고 find_sigun_section_region()만 본다.
SECTION_DEFS = [
    (1, "노동·파업·산재", "💼", "labor", None),
    (2, "기후·환경", "🌱", "climate", None),
    (3, "여성·소수자", "⚧", "gender_minority", None),
    (4, "청년·청소년", "🎓", "youth", None),
    (5, "복지·돌봄", "🤝", "welfare_care", None),
    (6, "경남 지역 정치·선거", "🗳", "regional_politics", "gyeongnam"),
    (7, "정의당 — 경남", "🟡", "justice_party", "gyeongnam"),
    (8, "정의당 — 전국", "🟨", "justice_party", "national"),
    (9, "노동당·녹색당 동향", "🤝🌿", "allied_parties", None),
    (10, "경남 시군 소식", "🏘", "regional_politics", "gyeongnam"),
]

# 정의당·연대정당 섹션 번호 (Step 5-b 본문 보완 후 정당 오분류 재배치용)
JUSTICE_PARTY_SECTION_NUMBERS = frozenset({7, 8})
ALLIED_PARTIES_SECTION_NUMBER = 9

# 시군 섹션 번호 (예전 이름 YANGSAN_SECTION_NUMBER도 같은 번호로 남겨 둔다)
SIGUN_SECTION_NUMBER = 10
YANGSAN_SECTION_NUMBER = SIGUN_SECTION_NUMBER

# 양산 관련 판정 키워드 (제목/요약에 하나라도 포함되면 양산 기사로 판정)
# 2026-08-19: 양산시 집중 프로토타입 — 세부 지명 + 시청·의회 등 기관명
YANGSAN_KEYWORDS = [
    "양산",
    "물금",
    "웅상",
    "덕계",
    "평산",
    "서창",
    "사송",
    "양산시의회",
    "양산시장",
    "양산시청",
    "웅상출장소",
]

# 시군 섹션의 소제목(지역)과 판정 단어 — 순서가 곧 브리핑에 보이는 소제목 순서.
# keywords.yaml의 sigun_regions로 바꿀 수 있다 (없으면 이 기본값).
DEFAULT_SIGUN_REGIONS: dict[str, list[str]] = {
    "양산": YANGSAN_KEYWORDS,
    "김해": ["김해"],
    "진주": ["진주"],
    "창원": ["창원", "마산", "진해"],
    "거제": ["거제"],
}

# 주제가 분명한 카테고리 — 지역 기사여도 시군 섹션이 아니라 주제 섹션에 남긴다.
# 여기 없는 카테고리(지역 정치·시정 regional_politics, 기타 other)의 지역 기사만 시군 섹션으로 간다.
TOPIC_CATEGORIES = {
    "labor",
    "climate",
    "gender_minority",
    "youth",
    "welfare_care",
    "justice_party",
    "allied_parties",
}

# Phase 1 활성화 섹션 번호 (2026-07-03: 연대정당 섹션 9 활성화)
# 2026-08-19: 양산시 집중 섹션 10 추가 (2026-11-29 경남 시군 소식으로 확대)
PHASE1_ACTIVE = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10}

# 발송 기준 중요도 기본값 (keywords.yaml의 min_importance로 재정의 가능)
DEFAULT_MIN_IMPORTANCE = 4

# 회당 최대 발송 묶음 수 기본값 (keywords.yaml의 max_items로 재정의 가능)
# 2026-11-29: 시군 섹션 확대로 30 → 40
DEFAULT_MAX_ITEMS = 40

# 섹션당 최소 보장 (이 건수만큼은 어떤 섹션이든 우선 채움, keywords.yaml의 min_per_section)
DEFAULT_MIN_PER_SECTION = 3

# 섹션당 최대 (한 섹션이 브리핑을 독식하지 않게, keywords.yaml의 max_per_section)
DEFAULT_MAX_PER_SECTION = 10

# 회당 의견 기사(사설·칼럼·기고·포토 등) 최대 건수 기본값 (keywords.yaml의 max_opinion_items)
DEFAULT_MAX_OPINION_ITEMS = 2

# 시군 섹션 안에서 지역(소제목)마다 최소 보장 / 최대 건수 + 시군 섹션 전체 총량 상한
# (keywords.yaml의 sigun_min_per_region / sigun_max_per_region / sigun_max_total)
DEFAULT_SIGUN_MIN_PER_REGION = 1
DEFAULT_SIGUN_MAX_PER_REGION = 3
DEFAULT_SIGUN_MAX_TOTAL = 8


def is_yangsan_article(article: Article) -> bool:
    """기사가 양산시 관련인지 판정 (제목/요약에 양산 키워드 포함 여부)"""
    text = f"{article.title} {article.summary}"
    return any(kw in text for kw in YANGSAN_KEYWORDS)


def _earliest_region(text: str, regions: dict[str, list[str]]) -> str | None:
    """글에서 가장 먼저 나오는 지역 이름을 돌려준다 (없으면 None)"""
    best_region = None
    best_pos = len(text) + 1
    for region, keywords in regions.items():
        for kw in keywords:
            pos = text.find(kw)
            if pos != -1 and pos < best_pos:
                best_region, best_pos = region, pos
    return best_region


def find_region(
    article: Article,
    regions: dict[str, list[str]] | None = None,
) -> str | None:
    """기사가 어느 시군 기사인지 판정 (양산·김해·진주·창원·거제 중 하나, 없으면 None)

    여러 지역이 나오면 제목에서 먼저 나오는 지역을 고른다.
    제목에 지역이 없으면 요약에서 먼저 나오는 지역을 고른다.
    """
    regions = regions or DEFAULT_SIGUN_REGIONS
    return _earliest_region(article.title, regions) or _earliest_region(
        article.summary or "", regions
    )


def find_sigun_section_region(
    article: Article,
    regions: dict[str, list[str]] | None = None,
    exclusive_regions: list[str] | None = None,
) -> str | None:
    """이 기사가 시군 섹션으로 가야 하면 그 지역 이름을, 아니면 None을 돌려준다

    규칙 (2026-11-29 B안, 2026-12-09 other 제목 기준 보강):
    1. 'other' 카테고리는 전국 기사 요약에 경남 시군 지명이 스쳐 지나가는 오배정을 막기 위해
       제목(article.title)에 시군 키워드가 직접 있을 때만 시군 지역을 판정한다.
       ('regional_politics' 등은 기존대로 제목→요약 순서로 판정)
    2. 시군 지역이 안 나오는 기사 → None (주제 섹션으로)
    3. exclusive_regions에 든 지역 기사 → 주제와 상관없이 시군 섹션으로
       (예전 양산 방식으로 되돌리고 싶으면 keywords.yaml에 양산을 적는다)
    4. 노동·기후 등 주제가 분명한 기사(TOPIC_CATEGORIES) → None (주제 섹션에 남김)
    5. 나머지(지역 정치·시정, 기타) → 시군 섹션
    """
    resolved_regions = regions or DEFAULT_SIGUN_REGIONS
    if article.category == "other":
        region = _earliest_region(article.title or "", resolved_regions)
    else:
        region = find_region(article, resolved_regions)
    if region is None:
        return None
    if exclusive_regions and region in exclusive_regions:
        return region
    if article.category in TOPIC_CATEGORIES:
        return None
    return region


def _is_critical_other_article(article: Article) -> bool:
    """other 분류라도 핵심 사건이 누락되지 않도록 6번 섹션 구제 대상인지 판정한다.

    - importance >= 4 이고 response_needed == 'high'인 기사 (전국·경남·both 모두)
    - importance >= 4 이고 scope가 gyeongnam 또는 both이며 response_needed가 'medium'인 기사
    - response_needed == 'none', 3점 이하, 전국(national) medium 기사는 구제하지 않는다.
    """
    if article.category != "other" or article.importance < CRITICAL_OTHER_MIN_IMPORTANCE:
        return False
    response = getattr(article, "response_needed", "none")
    if response == CRITICAL_OTHER_REQUIRED_RESPONSE:
        return True
    return _is_gyeongnam_scope(article) and response in CRITICAL_OTHER_GYEONGNAM_RESPONSES


def _matches_topic_section(
    article: Article,
    category: str,
    scope_filter: str | None,
) -> bool:
    """기사가 주제 섹션(1~9)에 들어가는지 판정 (카테고리 + 지역 범위)

    시군 섹션으로 가는 기사는 build_sections에서 미리 빼고 이 함수를 부른다.
    category='other'라도 중요도 4점 이상 + 대응 필요도 high이거나,
    경남 관련(gyeongnam/both) + 중요도 4점 이상 + 대응 필요도 medium인 핵심 기사는
    발송 대상에서 누락되지 않도록 6번(경남 지역 정치·선거) 섹션에 예외 배치한다.
    (response_needed가 none이거나 3점 이하, 전국 medium 기사는 구제하지 않는다.)
    """
    if category == CRITICAL_OTHER_FALLBACK_CATEGORY and _is_critical_other_article(article):
        return True
    if article.category != category:
        return False
    if scope_filter == "gyeongnam":
        # 경남 또는 both만
        return article.scope in ("gyeongnam", "both")
    if scope_filter == "national":
        # 전국만 (both 제외 — both는 경남 섹션에서 다룸)
        return article.scope == "national"
    # None이면 스코프 필터 없음 (전국+지역 모두 포함)
    return True


def build_sections(
    articles: list[Article],
    active_sections: set[int] | None = None,
    min_importance: int = DEFAULT_MIN_IMPORTANCE,
    max_items: int | None = DEFAULT_MAX_ITEMS,
    min_per_section: int = DEFAULT_MIN_PER_SECTION,
    max_per_section: int = DEFAULT_MAX_PER_SECTION,
    sigun_regions: dict[str, list[str]] | None = None,
    sigun_min_per_region: int = DEFAULT_SIGUN_MIN_PER_REGION,
    sigun_max_per_region: int = DEFAULT_SIGUN_MAX_PER_REGION,
    sigun_max_total: int | None = DEFAULT_SIGUN_MAX_TOTAL,
    sigun_exclusive_regions: list[str] | None = None,
    max_opinion_items: int | None = DEFAULT_MAX_OPINION_ITEMS,
    opinion_config: dict | None = None,
) -> list[Section]:
    """기사를 섹션별로 조직하고, 같은 사건은 하나로 묶고, 분량을 제한한다

    순서:
    1. 발송 기준 점수 미달 기사 제외
    2. 기사마다 시군 섹션 행인지 먼저 판정 (find_sigun_section_region)
    3. 시군 섹션 행이 아닌 기사는 주제 섹션(카테고리 + 지역 범위)으로
    4. 같은 사건을 다룬 여러 언론사 기사를 하나의 묶음으로 합침
    5. 섹션별 최소 보장 + 섹션당 상한 + 회당 의견 기사 상한 + 전체 중요도순으로 max_items개만 남김
       (시군 섹션은 지역마다 따로 최소 보장·상한을 둔다)

    한 기사는 시군 섹션과 주제 섹션 중 정확히 한 곳에만 들어간다 (중복·누락 없음).

    Args:
        articles: 분류 완료된 기사 리스트
        active_sections: 활성화할 섹션 번호 (None이면 전체)
        min_importance: 이 점수 이상만 섹션에 포함
        max_items: 회당 최대 발송 묶음 수 (None이면 제한 없음)
        min_per_section: 섹션당 최소 보장 건수
        max_per_section: 섹션당 최대 건수
        sigun_regions: 시군 소제목과 판정 단어 (None이면 기본값)
        sigun_min_per_region: 시군 섹션 안 지역마다 최소 보장 건수
        sigun_max_per_region: 시군 섹션 안 지역마다 최대 건수
        sigun_exclusive_regions: 주제와 상관없이 시군 섹션으로만 보낼 지역
        max_opinion_items: 회당 의견 기사(대표 기사가 사설·기고·칼럼·포토 등) 최대 묶음 수 (None이면 제한 없음)
        opinion_config: opinion_boost_cap 설정 딕셔너리 (None이면 keywords.yaml 기본값 사용)

    Returns:
        기사가 있는 섹션만 반환 (빈 섹션은 생략)
    """
    active = active_sections if active_sections is not None else set(range(1, 11))
    regions = sigun_regions or DEFAULT_SIGUN_REGIONS
    resolved_opinion_config = (
        opinion_config if opinion_config is not None else _get_default_opinion_config()
    )

    # 1. 발송 기준 미달 기사 제외
    articles = [a for a in articles if a.importance >= min_importance]

    # 2. 시군 섹션 행 판정 (시군 섹션이 꺼져 있으면 모두 주제 섹션으로)
    sigun_on = SIGUN_SECTION_NUMBER in active
    placed = [
        (a, find_sigun_section_region(a, regions, sigun_exclusive_regions) if sigun_on else None)
        for a in articles
    ]

    # 3~4. 섹션별 배치 + 같은 사건 묶기
    # 키: 주제 섹션은 번호(int), 시군 섹션은 (10, 지역) — 지역마다 따로 분량을 센다.
    per_section: dict = {}

    for number, _name, _emoji, category, scope_filter in SECTION_DEFS:
        if number not in active or number == SIGUN_SECTION_NUMBER:
            continue
        matched = [
            a for a, region in placed
            if region is None and _matches_topic_section(a, category, scope_filter)
        ]
        if matched:
            matched.sort(
                key=lambda a: _article_sort_key(a, resolved_opinion_config),
                reverse=True,
            )
            per_section[number] = _group_similar(
                matched, opinion_config=resolved_opinion_config
            )

    if sigun_on:
        for region in regions:
            matched = [a for a, r in placed if r == region]
            if matched:
                matched.sort(
                    key=lambda a: _article_sort_key(a, resolved_opinion_config),
                    reverse=True,
                )
                per_section[(SIGUN_SECTION_NUMBER, region)] = _group_similar(
                    matched, opinion_config=resolved_opinion_config
                )

    # 4-b. 섹션 간 같은 사건 중복 방지 (분량 제한 전에 병합해야 중복이 자리를 차지하지 않음)
    per_section = _merge_groups_across_sections(
        per_section, opinion_config=resolved_opinion_config
    )

    # 5. 분량 제한 (제한이 없어도 섹션 내 정렬 기준은 동일하게 적용)
    if max_items is not None:
        region_keys = [k for k in per_section if isinstance(k, tuple)]
        section_total_caps = (
            {SIGUN_SECTION_NUMBER: sigun_max_total}
            if sigun_max_total is not None
            else None
        )
        kept = _cap_groups(
            per_section,
            max_items,
            min_per_section,
            max_per_section,
            min_overrides={k: sigun_min_per_region for k in region_keys},
            max_overrides={k: sigun_max_per_region for k in region_keys},
            section_total_caps=section_total_caps,
            max_opinion_items=max_opinion_items,
            opinion_config=resolved_opinion_config,
        )
    else:
        kept = {
            k: sorted(
                gs,
                key=lambda g: _group_sort_key(g, resolved_opinion_config),
                reverse=True,
            )
            for k, gs in per_section.items()
        }

    # 섹션 객체 조립 (빈 섹션 생략)
    sections = []
    for number, name, emoji, _category, _scope_filter in SECTION_DEFS:
        if number == SIGUN_SECTION_NUMBER:
            subsections = [
                (region, kept[(number, region)])
                for region in regions
                if kept.get((number, region))
            ]
            groups = [g for _r, gs in subsections for g in gs]
        else:
            subsections = []
            groups = kept.get(number)
        if not groups:
            continue
        sections.append(Section(
            number=number,
            name=name,
            emoji=emoji,
            articles=[a for g in groups for a in g.all_articles],
            groups=groups,
            subsections=subsections,
        ))

    return sections


def _has_enriched_or_rich_body(
    article: Article,
    min_summary_length: int = RICH_CONTENT_LENGTH,
) -> bool:
    """요약 직전 본문 보완 후 대표 기사로 쓰기에 본문이 충분히 확보됐는지 판정한다.

    - 본문 미확인(low_content), 본문 없는 영상, 미해석 구글뉴스 중계 주소는 False
    - 요약문이 min_summary_length(기본 200자) 이상이면 True
    - Step 5-b 본문 보완(body_fetched=True)으로 MIN_CONTENT_LENGTH(80자) 이상 확보했으면 True
    """
    if not _has_sufficient_content(article):
        return False
    summary_len = len((article.summary or "").strip())
    if summary_len >= min_summary_length:
        return True
    return bool(getattr(article, "body_fetched", False) and summary_len >= MIN_CONTENT_LENGTH)


def replace_failed_primary_articles(
    sections: list[Section],
    enrich_fn: Callable[[list[Article]], object] | None = None,
    *,
    min_summary_length: int = RICH_CONTENT_LENGTH,
    opinion_config: dict | None = None,
) -> int:
    """Step 5-b에서 본문 확보에 실패한 대표 기사를 같은 묶음의 정상 본문 기사로 교체한다.

    대표 기사가 보안 차단 등으로 본문 보완에 실패해 여전히 짧거나 본문이 없을 때,
    같은 사건 묶음(group.related)에서
    1) 이미 충분한 본문(200자 이상 또는 본문 보완 완료)이 있는 기사,
    2) enrich_fn을 통해 본문 보완에 성공한 기사,
    3) (대표 기사가 본문 자체가 없을 때) 기본 본문 기준(80자 이상)을 충족하는 기사
    순으로 대체 대표를 찾아 교체하고 기존 대표는 group.related로 옮긴다.

    Args:
        sections: build_sections()가 반환한 섹션 목록 (in-place 수정)
        enrich_fn: 짧은 관련 기사 본문 보완을 시도할 콜백 (선택)
        min_summary_length: 대표 기사에 충분한 본문으로 인정할 기준 길이 (기본 200자)
        opinion_config: opinion_boost_cap 설정 딕셔너리 (None이면 keywords.yaml 기본값 사용)

    Returns:
        대표 기사가 교체된 묶음 건수
    """
    if not sections:
        return 0

    replaced_count = 0
    sort_key = lambda a: _primary_sort_key(a, opinion_config)

    for section in sections:
        section_changed = False
        for group in section.groups:
            if not group.related:
                continue
            if _has_enriched_or_rich_body(group.primary, min_summary_length=min_summary_length):
                continue

            replacement: Article | None = None

            # 1순위: 관련 기사 중 이미 충분한 본문이 확보된 기사
            ready = [
                a
                for a in group.related
                if _has_enriched_or_rich_body(a, min_summary_length=min_summary_length)
            ]
            if ready:
                replacement = max(ready, key=sort_key)

            # 2순위: 관련 기사 중 본문 보완(직접읽기/Jina)에 성공하는 기사 탐색
            if replacement is None and enrich_fn is not None:
                candidates = sorted(group.related, key=sort_key, reverse=True)
                for cand in candidates:
                    enrich_fn([cand])
                    if _has_enriched_or_rich_body(cand, min_summary_length=min_summary_length):
                        replacement = cand
                        break

            # 3순위: 대표가 본문 미확보 상태(80자 미만 등)인데 관련 기사에 기본 본문이 있는 경우
            if replacement is None and not _has_sufficient_content(group.primary):
                sufficient = [a for a in group.related if _has_sufficient_content(a)]
                if sufficient:
                    replacement = max(sufficient, key=sort_key)

            if replacement is not None:
                old_primary = group.primary
                group.primary = replacement
                group.related = [old_primary] + [a for a in group.related if a is not replacement]
                section_changed = True
                replaced_count += 1
                logger.info(
                    f"  대표 기사 교체(본문 확보 실패): "
                    f"[{old_primary.source}] → [{replacement.source}] {replacement.title[:40]}"
                )

        if section_changed:
            section.articles = [a for g in section.groups for a in g.all_articles]

    if replaced_count:
        logger.info(f"  대표 기사 자동 교체 완료: {replaced_count}건")

    return replaced_count


def is_unreadable_untrusted_google_article(
    article: Article,
    trusted_sources: set[str] | None = None,
) -> bool:
    """Step 5-b 이후에도 본문 보완이 최종 실패해 본문이 100자 미만만 남은 비신뢰 구글 기사인지 판정한다.

    - 유튜브 등 영상 보도(is_video_url)는 2026-12-04 결정에 따라 제외 대상이 아니다.
    - 신뢰 매체(trusted_sources) 기사나 본문 보완 성공 기사(body_fetched=True)는 제외하지 않는다.
    - 미해석 구글 뉴스 중계 주소, 본문 보완 실패로 정리된 본문이 100자 미만(UNTRUSTED_MIN_BODY_LENGTH)만
      남아 코멘트 없는 반쪽 요약이 되는 비신뢰 구글 알리미·구글 뉴스 기사를 True로 반환한다.
    """
    if is_video_url(article.url):
        return False
    if trusted_sources is not None and article.source in trusted_sources:
        return False

    source = article.source or ""
    is_google_source = (
        source.startswith(("구글알리미", "구글뉴스"))
        or _is_google_redirect_url(article.url)
        or is_google_news_article_url(article.url)
    )
    if not is_google_source:
        return False

    if is_google_news_article_url(article.url) and not getattr(article, "body_fetched", False):
        return True
    if getattr(article, "body_fetched", False):
        return False

    cleaned_summary = strip_navigation_region_menu((article.summary or "").strip())
    if len(cleaned_summary) < UNTRUSTED_MIN_BODY_LENGTH:
        return True
    is_low = (
        bool(getattr(article, "low_content", False))
        or _is_truncated_preview(cleaned_summary)
    )
    if not is_low:
        return False
    return _build_low_content_summary(cleaned_summary, article.title) == LOW_CONTENT_SUMMARY


def is_other_region_untrusted_gyeongnam_article(
    article: Article,
    *,
    trusted_sources: set[str] | None = None,
    exclude_rules: dict | None = None,
) -> bool:
    """경남 전용 비신뢰 구글알리미 기사가 원문 보완 후 타 시도 또는 울산·부산 단독 정치·시정 기사로 판별되는지 확인한다."""
    if trusted_sources is not None and article.source in trusted_sources:
        return False
    if article.source not in _get_untrusted_gyeongnam_sources():
        return False
    rules = exclude_rules if exclude_rules is not None else _get_default_collect_exclude_rules()
    return (
        find_other_region_exclude_reason(article.title or "", article.summary or "", rules)
        is not None
    )


def is_stale_no_body_video_article(
    article: Article,
    *,
    max_age_hours: int = DEFAULT_NO_BODY_VIDEO_MAX_AGE_HOURS,
    now: datetime | None = None,
) -> bool:
    """하루(기본 24시간) 이상 지난 본문 없는 영상 링크인지 판정한다.

    - KBS경남처럼 80자 이상 방송 원고가 정상 추출된 영상(_is_no_body_video_article=False)이나
      일반 글 기사는 제외하지 않는다.
    - 제목의 방송 날짜(예: '2026.12.25 (금) | ...') 또는 수집 시 보존된 origin_published_at이
      기준 시각(KST) 대비 하루(max_age_hours) 넘게 지났으면 True를 반환한다.
      (시각 정보가 없는 날짜 표기는 어제 저녁 뉴스가 다음 날 아침 브리핑에서 오차단되지 않도록
      해당 날짜 끝(다음 날 00:00 KST)을 기준으로 경과 시간을 계산한다.)
    - published_at이 기준 시각 대비 max_age_hours 이상 지났으면 True를 반환한다.
      (feedparser가 만드는 타임존 없는 UTC published_at은 aware 기준 시각을 UTC로 맞춰 비교한다.)
    """
    if max_age_hours <= 0:
        return False
    if not _is_no_body_video_article(article):
        return False

    max_delta = timedelta(hours=max_age_hours)
    if now is None:
        ref_kst_naive = datetime.now(_KST).replace(tzinfo=None)
        ref_utc_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        ref_aware: datetime | None = datetime.now(_KST)
    elif now.tzinfo is not None:
        ref_kst_naive = now.astimezone(_KST).replace(tzinfo=None)
        ref_utc_naive = now.astimezone(timezone.utc).replace(tzinfo=None)
        ref_aware = now
    else:
        ref_kst_naive = now
        ref_utc_naive = now
        ref_aware = None

    # 1. 제목 날짜 또는 수집 시 보존된 방송 날짜(origin_published_at) 확인
    title_date = extract_video_title_date(article.title or "")
    origin_dt = getattr(article, "origin_published_at", None)
    for dt in (title_date, origin_dt):
        if dt is None:
            continue
        dt_naive = dt.astimezone(_KST).replace(tzinfo=None) if dt.tzinfo is not None else dt
        if dt_naive.hour == 0 and dt_naive.minute == 0 and dt_naive.second == 0:
            # 시각 없는 달력 날짜는 해당 날짜 말(다음 날 00:00) 이후 max_age_hours 경과 시 만료
            end_of_day = dt_naive + timedelta(days=1)
            if ref_kst_naive - end_of_day >= max_delta:
                return True
        elif ref_kst_naive - dt_naive >= max_delta:
            return True

    # 2. RSS/유튜브 published_at 경과 시간 확인
    pub_dt = getattr(article, "published_at", None)
    if pub_dt is not None:
        if pub_dt.tzinfo is not None and ref_aware is not None:
            if ref_aware - pub_dt >= max_delta:
                return True
        elif pub_dt.tzinfo is not None:
            pub_kst_naive = pub_dt.astimezone(_KST).replace(tzinfo=None)
            if ref_kst_naive - pub_kst_naive >= max_delta:
                return True
        else:
            if ref_utc_naive - pub_dt >= max_delta:
                return True

    return False


def filter_unusable_groups(
    sections: list[Section],
    *,
    trusted_sources: set[str] | None = None,
    max_origin_age_days: int = DEFAULT_MAX_ORIGIN_AGE_DAYS,
    no_body_video_max_age_hours: int = DEFAULT_NO_BODY_VIDEO_MAX_AGE_HOURS,
    now: datetime | None = None,
    opinion_config: dict | None = None,
    exclude_rules: dict | None = None,
) -> tuple[list[Section], list[Article]]:
    """Step 5-b 직후 발송 불가 묶음(본문 보완 실패 100자 미만 비신뢰 구글 기사·오래된 과거 원문 기사·
    하루 넘은 본문 없는 영상 링크·원문 확인 결과 타 시도 또는 울산·부산 단독 정치·시정으로 판별된
    비신뢰 경남 알리미 기사)을 정리한다.

    1. 대표 기사가 발송 불가 조건에 해당하면, 같은 묶음(group.related)에 정상 대체 기사가 있을 때
       일반 취재 보도를 우선해 대표 기사를 교체한다.
    2. 대체할 묶음 기사가 없는 단독 기사는 제외하고 dropped 목록으로 돌려준다.
    3. 시군 소식(subsections)과 일반 섹션(groups·articles)을 동기화하고 빈 섹션을 제거한다.

    Returns:
        (정리된 섹션 리스트, 제외된 기사 리스트)
    """
    if not sections:
        return [], []

    sort_key = lambda a: _primary_sort_key(a, opinion_config)

    def _is_unusable(art: Article) -> bool:
        if is_stale_origin_article(
            art,
            max_age_days=max_origin_age_days,
            now=now,
            trusted_sources=trusted_sources,
        ):
            return True
        if is_stale_no_body_video_article(
            art,
            max_age_hours=no_body_video_max_age_hours,
            now=now,
        ):
            return True
        if is_unreadable_untrusted_google_article(art, trusted_sources=trusted_sources):
            return True
        return is_other_region_untrusted_gyeongnam_article(
            art,
            trusted_sources=trusted_sources,
            exclude_rules=exclude_rules,
        )

    def _keep_or_swap_group(group: ArticleGroup) -> bool:
        if not _is_unusable(group.primary):
            return True
        usable_related = [a for a in group.related if not _is_unusable(a)]
        if usable_related:
            old_primary = group.primary
            best = max(usable_related, key=sort_key)
            group.primary = best
            group.related = [a for a in usable_related if a is not best]
            logger.info(
                f"  대표 기사 교체(발송 불가 대표 정리): "
                f"[{old_primary.source}] → [{best.source}] {best.title[:40]}"
            )
            return True
        return False

    updated_sections: list[Section] = []
    dropped_articles: list[Article] = []
    dropped_group_count = 0

    for section in sections:
        if section.subsections:
            new_subsections: list[tuple[str, list[ArticleGroup]]] = []
            for region, region_groups in section.subsections:
                kept_region_groups: list[ArticleGroup] = []
                for group in region_groups:
                    if _keep_or_swap_group(group):
                        kept_region_groups.append(group)
                    else:
                        dropped_group_count += 1
                        dropped_articles.extend(group.all_articles)
                        logger.info(
                            f"  발송 제외(본문 미확보·구기사): [{group.primary.source}] {group.primary.title[:45]}"
                        )
                if kept_region_groups:
                    new_subsections.append((region, kept_region_groups))
            new_groups = [g for _r, gs in new_subsections for g in gs]
            if new_groups:
                section.subsections = new_subsections
                section.groups = new_groups
                section.articles = [a for g in new_groups for a in g.all_articles]
                updated_sections.append(section)
        else:
            kept_groups: list[ArticleGroup] = []
            for group in section.groups:
                if _keep_or_swap_group(group):
                    kept_groups.append(group)
                else:
                    dropped_group_count += 1
                    dropped_articles.extend(group.all_articles)
                    logger.info(
                        f"  발송 제외(본문 미확보·구기사): [{group.primary.source}] {group.primary.title[:45]}"
                    )
            if kept_groups:
                section.groups = kept_groups
                section.articles = [a for g in kept_groups for a in g.all_articles]
                updated_sections.append(section)

    if dropped_group_count:
        logger.info(f"  발송 불가 묶음 제외 완료: {dropped_group_count}건")

    return updated_sections, dropped_articles


def revalidate_justice_party_sections(sections: list[Section]) -> list[Section]:
    """Step 5-b 원문 보완 직후 정의당(섹션 7·8)·연대정당(섹션 9) 묶음을 재검증해 오분류를 재배치·제외한다.

    - 정의당(7·8번): 원문 확인 결과 '정의당'이 없고 연대정당('노동당'·'녹색당')이 확인되면
      category를 'allied_parties'로 교정하고 연대정당 섹션(9번)으로 이동한다.
      '정의당'도 연대정당명도 없고 타 정당(진보당 등)이거나 본문이 충분히 확보된 경우에는
      category를 'other'로 교정하고 발송 대상에서 제외한다.
    - 연대정당(9번): 원문 확인 결과 '노동당'·'녹색당'이 없고 비연대 정당(진보당·조국혁신당·
      기본소득당·사회민주당 등)이거나 본문이 충분히 확보된 경우에는 category를 'other'로
      교정하고 발송 대상에서 제외한다.
    - 이동·제외 결과 비어 버린 섹션은 목록에서 정리한다.
    """
    if not sections:
        return []

    moved_to_allied: list[ArticleGroup] = []
    dropped_count = 0
    updated_sections: list[Section] = []

    for section in sections:
        if section.number in JUSTICE_PARTY_SECTION_NUMBERS:
            remaining_groups: list[ArticleGroup] = []
            for group in section.groups:
                resolved = resolve_justice_party_category(group.primary)
                if resolved == "justice_party":
                    remaining_groups.append(group)
                elif resolved == "allied_parties":
                    group.primary.category = "allied_parties"
                    moved_to_allied.append(group)
                else:
                    group.primary.category = "other"
                    dropped_count += 1

            if remaining_groups:
                section.groups = remaining_groups
                section.articles = [a for g in remaining_groups for a in g.all_articles]
                updated_sections.append(section)
            continue

        if section.number == ALLIED_PARTIES_SECTION_NUMBER:
            remaining_groups = []
            for group in section.groups:
                resolved = resolve_allied_party_category(group.primary)
                if resolved == "allied_parties":
                    remaining_groups.append(group)
                else:
                    group.primary.category = "other"
                    dropped_count += 1

            if remaining_groups:
                section.groups = remaining_groups
                section.articles = [a for g in remaining_groups for a in g.all_articles]
                updated_sections.append(section)
            continue

        updated_sections.append(section)

    if moved_to_allied:
        allied_section = next(
            (s for s in updated_sections if s.number == ALLIED_PARTIES_SECTION_NUMBER),
            None,
        )
        if allied_section is not None:
            allied_section.groups = sorted(
                allied_section.groups + moved_to_allied,
                key=_group_sort_key,
                reverse=True,
            )
            allied_section.articles = [a for g in allied_section.groups for a in g.all_articles]
        else:
            allied_def = next(d for d in SECTION_DEFS if d[0] == ALLIED_PARTIES_SECTION_NUMBER)
            sorted_moved = sorted(moved_to_allied, key=_group_sort_key, reverse=True)
            new_allied = Section(
                number=allied_def[0],
                name=allied_def[1],
                emoji=allied_def[2],
                articles=[a for g in sorted_moved for a in g.all_articles],
                groups=sorted_moved,
                subsections=[],
            )
            updated_sections.append(new_allied)
            updated_sections.sort(key=lambda s: s.number)

    if moved_to_allied or dropped_count:
        logger.info(
            f"  정당 섹션 본문 재검증: 연대정당 이동 {len(moved_to_allied)}건, "
            f"발송 제외 {dropped_count}건"
        )

    return updated_sections


def _cap_groups(
    per_section: dict,
    max_items: int,
    min_per_section: int = DEFAULT_MIN_PER_SECTION,
    max_per_section: int = DEFAULT_MAX_PER_SECTION,
    min_overrides: dict | None = None,
    max_overrides: dict | None = None,
    section_total_caps: dict[int, int] | None = None,
    max_opinion_items: int | None = DEFAULT_MAX_OPINION_ITEMS,
    opinion_config: dict | None = None,
) -> dict:
    """섹션별 최소 보장 + 섹션당 상한 + 상위 섹션 총량 상한 + 회당 의견 기사 상한 + 나머지는 전체 우선순위순

    1단계: 각 섹션에서 우선순위 높은 순으로 min_per_section개를 가져간다.
           단, 전체 합이 max_items를 넘거나 section_total_caps에 걸리면 멈춘다.
           대표 기사가 의견 기사인 묶음은 전체 회차 합계가 max_opinion_items를 넘지 않도록
           건너뛰고, 같은 섹션의 다음 일반 취재 보도로 자리를 채운다.
    2단계: 남은 자리를 전체 잔여에서 우선순위순으로 채우되,
           한 섹션이 max_per_section을 넘지 않고, 시군 소식 등 하위 칸 묶음의 총합이
           section_total_caps를, 의견 기사 총합이 max_opinion_items를 절대 넘지 않게 한다.

    어떤 설정 조합이든 총량은 max_items를 절대 넘지 않는다.
    전체가 max_items 이하여도 섹션당 상한(max_per_section), section_total_caps,
    max_opinion_items는 항상 적용된다.
    min_per_section > max_per_section이면 max_per_section으로 내린다.

    min_overrides / max_overrides: 특정 키만 최소·최대를 따로 정할 때 쓴다.
    (시군 섹션의 지역별 칸 — 키 (10, "김해") 등 — 에 지역별 최소·최대를 준다)
    section_total_caps: 상위 섹션 번호별 총량 상한 (예: {10: 8} → 시군 소식 전체 최대 8건)
    max_opinion_items: 회당 의견 기사(대표 기사가 사설·칼럼·기고·포토 등) 최대 건수 (None이면 제한 없음)
    """
    min_overrides = min_overrides or {}
    max_overrides = max_overrides or {}
    total_caps = section_total_caps or {}
    resolved_opinion_config = (
        opinion_config if opinion_config is not None else _get_default_opinion_config()
    )

    def _parent_section(n) -> int:
        return n[0] if isinstance(n, tuple) else int(n)

    def _max_of(n) -> int:
        return max_overrides.get(n, max_per_section)

    def _min_of(n) -> int:
        # 모순 방지: 최소 보장이 상한보다 크면 상한으로 내림
        return min(min_overrides.get(n, min_per_section), _max_of(n))

    def _is_opinion_group(group: ArticleGroup) -> bool:
        return _is_opinion_article(group.primary, resolved_opinion_config)

    total = sum(len(gs) for gs in per_section.values())

    # 로그용: 일반 섹션의 실제 최소 보장
    effective_min = min(min_per_section, max_per_section)

    # 각 섹션을 중요도·대응 필요도·본문 유무·일반 취재 우선·경남 우선·관련 기사 수 내림차순 큐로 준비
    queues: dict = {
        n: sorted(
            gs,
            key=lambda g: _group_sort_key(g, resolved_opinion_config),
            reverse=True,
        )
        for n, gs in per_section.items()
    }

    # 1. 최소 보장 — 돌아가며 1건씩 (순서 편향 방지)
    # 모든 섹션이 1건씩 받은 뒤 2건, 3건... effective_min까지 반복.
    # 예산이 떨어지거나 상위 섹션 총량 상한에 도달하면 거기서 멈춘다.
    kept: dict = {n: [] for n in queues}
    parent_counts: dict[int, int] = {}
    budget = max_items
    opinion_count = 0
    opinion_dropped = 0

    def _can_take(n) -> bool:
        if len(kept.get(n, [])) >= _max_of(n):
            return False
        parent = _parent_section(n)
        if parent in total_caps and parent_counts.get(parent, 0) >= total_caps[parent]:
            return False
        return True

    def _opinion_capped() -> bool:
        return max_opinion_items is not None and opinion_count >= max_opinion_items

    def _pop_next_eligible(queue: list[ArticleGroup]) -> ArticleGroup | None:
        nonlocal opinion_dropped
        while queue:
            cand = queue.pop(0)
            if _is_opinion_group(cand) and _opinion_capped():
                opinion_dropped += 1
                continue
            return cand
        return None

    def _record_take(n, group: ArticleGroup) -> None:
        nonlocal budget, opinion_count
        kept.setdefault(n, []).append(group)
        parent = _parent_section(n)
        parent_counts[parent] = parent_counts.get(parent, 0) + 1
        if _is_opinion_group(group):
            opinion_count += 1
        budget -= 1

    # 0. 최우선 보호: 정의당 경남도당(지역위) 5점 성명·논평은 분량 제한에서도 절대 밀리지 않게 먼저 확보한다.
    for n in queues:
        if budget <= 0:
            break
        remaining_q: list[ArticleGroup] = []
        for g in queues[n]:
            if (
                budget > 0
                and _can_take(n)
                and max(a.importance for a in g.all_articles) >= MAX_IMPORTANCE
                and any(is_gyeongnam_justice_party_article(a) for a in g.all_articles)
            ):
                _record_take(n, g)
            else:
                remaining_q.append(g)
        queues[n] = remaining_q

    max_rounds = max((_min_of(n) for n in queues), default=0)
    for round_i in range(max_rounds):
        if budget <= 0:
            break
        for n in queues:
            if budget <= 0:
                break
            if round_i >= _min_of(n):
                continue  # 이 칸의 최소 보장은 이미 채움
            if len(kept[n]) > round_i:
                continue  # 이미 이 라운드까지 받음
            if not queues[n]:
                continue  # 이 섹션에 더 줄 게 없음
            if not _can_take(n):
                continue  # 상위 섹션 총량 상한 도달
            cand = _pop_next_eligible(queues[n])
            if cand is None:
                continue  # 남은 기사가 모두 의견 기사 상한에 걸림
            _record_take(n, cand)

    # 남은 기사를 2단계 풀로 — 우선순위별 묶음
    leftover: list[tuple, ArticleGroup] = [
        (n, g) for n, q in queues.items() for g in q
    ]
    leftover.sort(
        key=lambda t: _group_sort_key(t[1], resolved_opinion_config),
        reverse=True,
    )

    # 2. 같은 우선순위 안에서는 섹션을 돌아가며 하나씩 (순서 편향 방지)
    i = 0
    while i < len(leftover) and budget > 0:
        # 현재 우선순위 레벨의 항목들을 섹션별로 분류
        level_key = _group_sort_key(leftover[i][1], resolved_opinion_config)
        by_sec: dict = {}
        while (
            i < len(leftover)
            and _group_sort_key(leftover[i][1], resolved_opinion_config) == level_key
        ):
            n, g = leftover[i]
            by_sec.setdefault(n, []).append(g)
            i += 1

        # 이 레벨 안에서 돌아가며 채움
        while budget > 0:
            took = False
            for n in list(by_sec):
                if budget <= 0:
                    break
                if not by_sec[n]:
                    continue
                if not _can_take(n):
                    by_sec[n] = []  # 이 섹션(또는 상위 시군 섹션)은 상한 도달
                    continue
                cand = _pop_next_eligible(by_sec[n])
                if cand is None:
                    continue
                _record_take(n, cand)
                took = True
            if not took:
                break

    sent = sum(len(v) for v in kept.values())
    dropped = total - sent
    opinion_note = (
        f", 의견 기사 상한({max_opinion_items}건) 초과 {opinion_dropped}건 제외"
        if opinion_dropped
        else ""
    )
    logger.info(
        f"  분량 제한: {sent}건 발송 "
        f"({dropped}건 제외, 섹션당 최소 {effective_min}/최대 {max_per_section}{opinion_note})"
    )
    return kept

def _is_no_body_video_article(article: Article) -> bool:
    """유튜브 등 영상 주소이면서 본문(요약문)이 비어 있거나 부족한 영상 기사인지 판정한다.

    KBS경남처럼 방송 원고(80자 이상)가 추출된 영상 기사는 False(본문 있는 기사)로 본다.
    """
    if not is_video_url(article.url):
        return False
    if getattr(article, "body_fetched", False):
        return False
    return len((article.summary or "").strip()) < MIN_CONTENT_LENGTH


def _response_needed_rank(article: Article) -> int:
    """대응 필요도 정렬 순위를 반환한다 (high=2 > medium=1 > none=0)."""
    return RESPONSE_NEEDED_PRIORITY.get(getattr(article, "response_needed", "none"), 0)


@lru_cache(maxsize=1)
def _get_default_opinion_config() -> dict:
    """keywords.yaml의 opinion_boost_cap 설정을 1회 읽어 캐시한다."""
    try:
        return load_keywords().get("opinion_boost_cap", {}) or {}
    except Exception as e:
        logger.warning(f"opinion_boost_cap 설정 로드 실패(기본 패턴 사용): {e}")
        return {"patterns": list(DEFAULT_OPINION_TITLE_PATTERNS)}


def _is_opinion_article(
    article: Article,
    opinion_config: dict | None = None,
) -> bool:
    """기사가 사설·칼럼·기고·포토 등 의견/포토 기사인지 판정한다."""
    config = opinion_config if opinion_config is not None else _get_default_opinion_config()
    return is_opinion_title(article.title or "", config)


def _is_gyeongnam_scope(article: Article) -> bool:
    """기사가 경남 지역 범위(gyeongnam 또는 both)인지 판정한다."""
    return getattr(article, "scope", "national") in ("gyeongnam", "both")


def _article_sort_key(
    article: Article,
    opinion_config: dict | None = None,
) -> tuple[int, int, int, int, int, int]:
    """섹션 내 기사 초기 정렬 키 (높을수록 우선).

    1. 중요도
    2. 정의당 경남도당(지역위) 성명·논평 최우선 보호
    3. 대응 필요도 (high=2 > medium=1 > none=0)
    4. 본문 확보 여부 (영상·본문 없음 후순위)
    5. 일반 취재 보도 우선 (사설·기고·칼럼·포토 등 의견 기사는 후순위)
    6. 경남 지역 기사 우선 (gyeongnam·both > national)
    """
    is_gn_jp = 1 if is_gyeongnam_justice_party_article(article) else 0
    has_body = 0 if _is_no_body_video_article(article) else (1 if _has_sufficient_content(article) else 0)
    is_regular_news = 0 if _is_opinion_article(article, opinion_config) else 1
    is_gyeongnam = 1 if _is_gyeongnam_scope(article) else 0
    return (
        article.importance,
        is_gn_jp,
        _response_needed_rank(article),
        has_body,
        is_regular_news,
        is_gyeongnam,
    )


def _group_sort_key(
    group: ArticleGroup,
    opinion_config: dict | None = None,
) -> tuple[int, int, int, int, int, int, int]:
    """섹션 내·전체 분량 제한 정렬 키 (높을수록 우선).

    1. 묶음 내 최고 중요도
    2. 같은 중요도 안에서는 정의당 경남도당(지역위) 성명·논평을 최우선한다
    3. 대응 필요도(high=2 > medium=1 > none=0)를 우선한다
    4. 같은 대응 필요도 안에서는 본문 없는 영상 기사를 본문 있는 일반 기사보다 뒤로 보낸다
    5. 일반 취재 보도를 사설·기고·칼럼·포토 등 의견 기사보다 우선한다
    6. 경남 지역 기사(구성 기사 중 하나라도 gyeongnam·both)를 전국 기사보다 우선한다
    7. 관련 기사 수(여러 매체가 다룬 이슈 우선)
    """
    is_gn_jp = 1 if any(is_gyeongnam_justice_party_article(a) for a in group.all_articles) else 0
    is_regular_news = 0 if _is_opinion_article(group.primary, opinion_config) else 1
    has_gyeongnam = 1 if any(_is_gyeongnam_scope(a) for a in group.all_articles) else 0
    return (
        max(a.importance for a in group.all_articles),
        is_gn_jp,
        max(_response_needed_rank(a) for a in group.all_articles),
        0 if _is_no_body_video_article(group.primary) else 1,
        is_regular_news,
        has_gyeongnam,
        len(group.related),
    )


def _has_sufficient_content(article: Article) -> bool:
    """AI 요약이 가능할 만큼 본문(요약문)이 충분한 기사인지 판정한다.

    - low_content(본문 미확인) 플래그가 켜져 있으면 부족으로 본다.
    - 원문 해석이 안 된 구글뉴스 중계 주소는 제목+언론사명만 들어 있으므로 부족으로 본다.
    - 본문이 비어 있거나 짧은 유튜브 영상 기사(MBC경남 등)는 부족으로 본다.
      단, KBS경남처럼 RSS에서 방송 원고(80자 이상)를 추출한 영상 기사는 충분한 본문으로 본다.
    - 요약문(summary) 길이가 MIN_CONTENT_LENGTH(80자) 이상이어야 충분한 본문으로 본다.
    """
    if getattr(article, "low_content", False):
        return False
    if is_google_news_article_url(article.url) and not getattr(article, "body_fetched", False):
        return False
    if _is_no_body_video_article(article):
        return False
    return len((article.summary or "").strip()) >= MIN_CONTENT_LENGTH


def _is_short_google_alert_preview(article: Article) -> bool:
    """80~110자 수준의 짧은 구글알리미 검색 미리보기인지 판정한다.

    구글알리미 미리보기는 종종 본문 일부나 옆줄 타 기사 목록만 담겨 있어
    본문이 넉넉한 일반 매체 기사(200자 이상)보다 대표 기사 순위를 낮춘다.
    """
    if getattr(article, "body_fetched", False):
        return False
    is_alert = _is_google_redirect_url(article.url) or (article.source or "").startswith("구글알리미")
    if not is_alert:
        return False
    return len((article.summary or "").strip()) < RICH_CONTENT_LENGTH


def _content_quality_tier(article: Article) -> int:
    """대표 기사 선정용 본문 충실도 등급을 반환한다 (높을수록 우선).

    - 2: 본문이 충분한 일반 매체 기사 또는 200자 이상의 넉넉한 본문
    - 1: 80~199자 수준의 짧은 구글알리미 검색 미리보기 (요약 전 본문 보완 가능)
    - 0: 본문 없음·미확인·유튜브·미해석 구글뉴스 중계 주소
    """
    if not _has_sufficient_content(article):
        return 0
    if _is_short_google_alert_preview(article):
        return 1
    return 2


def _primary_scope_rank(article: Article) -> int:
    """대표 기사 선정용 지역 범위 순위를 반환한다 (gyeongnam=2 > both=1 > national=0)."""
    scope = getattr(article, "scope", "national")
    if scope == "gyeongnam":
        return 2
    if scope == "both":
        return 1
    return 0


def _primary_sort_key(
    article: Article,
    opinion_config: dict | None = None,
) -> tuple[bool, int, int, int, int, int, bool, int]:
    """같은 사건 묶음에서 대표 기사(primary)를 고르는 우선순위 키

    1. 본문 확보 여부: 최소 본문이 있는 기사(tier > 0) > 본문 없음·미확인·유튜브·미해석 구글뉴스(tier == 0)
    2. 일반 취재 보도 우선: 사설·칼럼·기고·포토 등 의견 기사보다 일반 취재 보도를 대표로 우선한다
    3. 중요도가 높은 기사를 우선한다 (본문 확보 기사 간 5점이 4점보다 우선)
    4. 경남 관련 여부 우선 (scope=='gyeongnam'(2) > 'both'(1) > 'national'(0))
    5. 본문 충실도 등급: 일반 매체 충분 본문(2) > 짧은 구글알리미 미리보기(1) > 본문 없음(0)
    6. 대응 필요도: high(2) > medium(1) > none(0)
    7. 200자 이상 넉넉한 본문을 우선한다
    8. 마지막으로 요약문이 더 긴 기사를 우선한다
    """
    tier = _content_quality_tier(article)
    is_regular_news = 0 if _is_opinion_article(article, opinion_config) else 1
    summary_len = len((article.summary or "").strip())
    return (
        tier > 0,
        is_regular_news,
        article.importance,
        _primary_scope_rank(article),
        tier,
        _response_needed_rank(article),
        summary_len >= RICH_CONTENT_LENGTH,
        summary_len,
    )


def _normalize_korean_units(text: str) -> str:
    """한글 단위 숫자 표기(예: '7천8백억')를 아라비아 숫자('7800억')로 정리한다."""
    def _replace(match: re.Match[str]) -> str:
        thousands, hundreds, tens, ones, unit = match.groups()
        if not (thousands or hundreds or tens):
            return match.group(0)
        value = (
            (int(thousands) * 1000 if thousands else 0)
            + (int(hundreds) * 100 if hundreds else 0)
            + (int(tens) * 10 if tens else 0)
            + (int(ones) if ones else 0)
        )
        return f"{value}{unit}"

    return _KOREAN_UNIT_NUM_RE.sub(_replace, text)


def strip_leading_broadcast_tags(title: str) -> str:
    """제목 앞의 대괄호·겹낫표·방송 코너 머리말([핫라인], 【핫라인】, '핫라인 | ' 등)을 반복 제거한다."""
    text = (title or "").strip()
    while text:
        cleaned = _LEADING_BRACKET_TAG_RE.sub("", text).strip()
        cleaned = _LEADING_BROADCAST_CORNER_RE.sub("", cleaned).strip()
        if cleaned == text or not cleaned:
            break
        text = cleaned
    return text


def split_broadcast_title_clauses(title: str) -> list[str]:
    """방송·영상 제목에서 머리말·매체 꼬리표를 걷어낸 뒤 복합 구절('···', '…', ' / ', '｜')을 절 단위로 나눈다."""
    text = strip_leading_broadcast_tags(title)
    text = _TRAILING_BREADCRUMB_MEDIA_RE.sub("", text).strip()
    text = _TRAILING_MEDIA_RE.sub("", text).strip()
    while _TRAILING_PIPE_SEGMENT_RE.search(text):
        stripped = _TRAILING_PIPE_SEGMENT_RE.sub("", text).strip()
        if not stripped:
            break
        text = stripped
    text = strip_leading_broadcast_tags(text)
    if not text:
        return []
    clauses = [part.strip() for part in _BROADCAST_CLAUSE_SPLIT_RE.split(text) if len(part.strip()) >= 6]
    return clauses


def normalize_title_for_comparison(title: str) -> str:
    """같은 사건 비교 전용으로 제목을 정규화한다 (원본 article.title은 변경하지 않음).

    - 앞의 `[속보]`, `[단독]`, `[핫라인]`, `【핫라인】`, `핫라인 | ` 등 말머리·방송 코너 머리말 제거
    - 끝의 ` - 매체명`, ` | 매체명`, ` ㅣ 매체명`, `｜방송꼬리표` 제거
    - 숫자 쉼표(`7,866억` → `7866억`), 한글 단위 숫자(`7천8백억` → `7800억`),
      금액 공백(`7866억 원` → `7866억원`) 정리
    - 따옴표·가운뎃점·별표(`*`)·말줄임표 등 기호를 공백으로 정리
    """
    text = strip_leading_broadcast_tags(title)
    text = _TRAILING_BREADCRUMB_MEDIA_RE.sub("", text).strip()
    text = _TRAILING_MEDIA_RE.sub("", text).strip()
    while _TRAILING_PIPE_SEGMENT_RE.search(text):
        stripped = _TRAILING_PIPE_SEGMENT_RE.sub("", text).strip()
        if not stripped:
            break
        text = stripped
    text = strip_leading_broadcast_tags(text)
    for pattern, replacement in _MEDIA_HANJA_RULES:
        text = pattern.sub(replacement, text)
    text = _SHARED_SUFFIX_ABBREV_RE.sub(r"\1\3 \2\3", text)
    text = _DIGIT_COMMA_RE.sub("", text)
    text = _normalize_korean_units(text)
    text = _AMOUNT_WON_SPACE_RE.sub(r"\1원", text)
    text = _TITLE_PUNCT_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def canonicalize_title_for_matching(normalized_title: str) -> str:
    """비교용 정규화 제목의 대표 표기 변형·동의어를 통일한다 (원본 제목은 유지)."""
    text = normalized_title
    for pattern, replacement in _CANONICAL_PHRASE_RULES:
        text = pattern.sub(replacement, text)
    return re.sub(r"\s+", " ", text).strip()


def _is_editorial_title(raw_title: str) -> bool:
    """제목이 사설·칼럼·기고 등 의견 기사 말머리로 시작하는지 확인한다."""
    return bool(_EDITORIAL_PREFIX_RE.match((raw_title or "").strip()))


def _is_gyeongnam_provincial_title(normalized_title: str) -> bool:
    """제목에 광역 경남(경남·경상남도·부울경) 맥락이 명시돼 있는지 확인한다."""
    return any(kw in normalized_title for kw in ("경남", "경상남도", "부울경"))


def _strip_korean_particle(word: str) -> str:
    """비교용 단어 끝의 한국어 조사를 가볍게 벗겨낸다."""
    if len(word) <= 2:
        return word
    for particle in _KOREAN_PARTICLES:
        if particle == "도" and word.endswith(_PROTECTED_DO_SUFFIXES):
            continue
        if len(word) > len(particle) + 1 and word.endswith(particle):
            return word[: -len(particle)]
    return word


def _extract_specific_tokens(normalized_title: str) -> set[str]:
    """정규화 제목에서 일반 기관명·지역명·상투어를 뺀 사건 고유 핵심어를 뽑는다."""
    tokens: set[str] = set()
    for word in normalized_title.split():
        if len(word) < 2:
            continue
        stemmed = _strip_korean_particle(word)
        if len(stemmed) < 2 or stemmed in _GENERIC_TITLE_WORDS or word in _GENERIC_TITLE_WORDS:
            continue
        tokens.add(stemmed)
    return tokens


def extract_event_tokens(canonical_title: str) -> set[str]:
    """동의어 통일 제목에서 상임위·예산·연도·타시도·정당 조직명·상투어·일반 주제어를 제외한 사건 고유 핵심어를 뽑는다.

    '김해고용노동지청'처럼 시군 지역명이 4자 이상 복합어 앞에 바로 붙은 경우,
    지역명을 떼어낸 복합어('고용노동지청')도 함께 추출해 띄어 쓴 표기와 매칭되도록 한다.
    """
    tokens = _extract_specific_tokens(canonical_title)
    filtered = {
        token
        for token in tokens
        if token not in _EXTRA_GENERIC_EVENT_WORDS
        and token.lower() not in _EXTRA_GENERIC_EVENT_WORDS
        and not _YEAR_TOKEN_RE.match(token)
        and not _PURE_NUMBER_RE.match(token)
        and not _PARTY_CHAPTER_TOKEN_RE.match(token)
    }
    region_stripped: set[str] = set()
    for token in filtered:
        for prefix in _REGION_TOKEN_PREFIXES:
            if token.startswith(prefix) and len(token) - len(prefix) >= REGION_PREFIX_COMPOUND_MIN_REMAINDER:
                remainder = token[len(prefix):]
                if (
                    remainder not in _GENERIC_TITLE_WORDS
                    and remainder not in _EXTRA_GENERIC_EVENT_WORDS
                    and remainder.lower() not in _EXTRA_GENERIC_EVENT_WORDS
                    and not _PARTY_CHAPTER_TOKEN_RE.match(remainder)
                ):
                    region_stripped.add(remainder)
                break
    return filtered | region_stripped


def match_event_tokens(tokens_a: set[str], tokens_b: set[str]) -> tuple[set[str], set[str]]:
    """두 사건 핵심어 집합의 정확 일치와 복합어 포함 일치를 함께 계산한다.

    예: '철도' ↔ '철도사업', '의료' ↔ '의료기관'처럼 한쪽 핵심어가 다른 쪽 복합어의
    접두어(2자 이상)이거나 내부 핵심 어근(3자 이상)인 경우 보조 일치로 묶는다.

    Returns:
        (정확 일치 핵심어 집합, 정확+복합 일치 핵심어 집합)
    """
    exact = tokens_a & tokens_b
    matched = set(exact)
    rem_a = tokens_a - exact
    rem_b = tokens_b - exact
    used_b: set[str] = set()

    for token_a in sorted(rem_a, key=len, reverse=True):
        if len(token_a) < 2:
            continue
        for token_b in sorted(rem_b, key=len, reverse=True):
            if token_b in used_b or len(token_b) < 2:
                continue
            shorter, longer = (
                (token_a, token_b) if len(token_a) <= len(token_b) else (token_b, token_a)
            )
            if len(shorter) >= 2 and len(longer) >= len(shorter) + 1:
                if longer.startswith(shorter) or (len(shorter) >= 3 and shorter in longer):
                    matched.add(shorter)
                    used_b.add(token_b)
                    break

    return exact, matched


def _is_specific_event_compound(token: str) -> bool:
    """6자 이상의 고유 사건·정책 복합명사인지 판정한다(단순 기관·단체명 제외)."""
    if len(token) < EVENT_TOKEN_COMPOUND_MIN_LENGTH:
        return False
    return not token.endswith(_ORG_TOKEN_SUFFIXES)


def _matches_by_event_tokens(
    raw_a: str,
    raw_b: str,
    norm_a: str,
    norm_b: str,
    regions_a: set[str],
    regions_b: set[str],
    exact_shared: set[str],
    matched_shared: set[str],
    best_sim: float,
    *,
    strict: bool = False,
) -> bool:
    """글자 순서 유사도가 낮아도(0.15+) 고유 사건 핵심어가 충분히 겹치는 같은 사안인지 판정한다.

    오병합·오삭제 방지 조건:
    - 사설·칼럼·기고와 스트레이트 보도 간 저유사도 오병합 방지
    - 시군 단독 기사와 전국 일반 기사 간 범위 불일치(예: 김해 달빛어린이병원 vs 전국 달빛어린이병원) 방지
    - 단순 기관명·법안명·시설명 1개 일치(예: 경남은행 캠페인, 초광역특구법, 석탄화력발전소)는 절대 통과시키지 않는다
    - strict=True(48시간 회차 간 사전 삭제)는 같은 회차 묶기보다 보수적으로 판정해
      임의의 6자 복합어 1개나 짧은 2자 핵심어 조합만으로 사전 삭제하지 않는다.
    """
    if best_sim < EVENT_TOKEN_MIN_SIMILARITY:
        return False
    if _is_editorial_title(raw_a) != _is_editorial_title(raw_b):
        return False

    same_local_region = bool(regions_a & regions_b)
    same_scope = same_local_region or (not regions_a and not regions_b)
    both_provincial = _is_gyeongnam_provincial_title(norm_a) and _is_gyeongnam_provincial_title(norm_b)
    if not (same_scope or both_provincial):
        return False

    # 1. 사건 고유 핵심어 2개 이상 정확 일치 (예: 의무경비+미편성, 사천공항+국제공항, 나동연+사법리스크, 경남은행+통합, 경남FC+개혁)
    #    strict(48시간 삭제)에서는 짧은 2자 단어 2개만 겹치는 우연 일치를 막기 위해 합산 5자 이상을 요구한다.
    if len(exact_shared) >= 2:
        if not strict or sum(len(token) for token in exact_shared) >= EVENT_TOKEN_MATCHED_MIN_CHARS:
            return True

    # 2. 정확 일치 1개 + 복합어 포함 일치 1개 이상 & 합산 길이 5자 이상 (예: 병원선 + 의료/의료기관)
    #    strict(48시간 삭제)에서는 정확 일치 핵심어가 3자 이상 고유어일 때만 허용해 일반 2자 단어 오삭제를 막는다.
    if (
        len(exact_shared) >= 1
        and len(matched_shared) >= 2
        and sum(len(token) for token in matched_shared) >= EVENT_TOKEN_MATCHED_MIN_CHARS
    ):
        if not strict or any(len(token) >= 3 for token in exact_shared):
            return True

    # 3. 6자 이상 고유 정책·사건 복합명사 정확 일치
    #    - strict=False(같은 회차 묶기): 기관·법안·시설 접미사를 제외한 고유 복합명사 허용
    #    - strict=True(48시간 삭제): 명시된 단일 현안 복합어이거나, 같은 시군이 양쪽 제목에
    #      모두 명시돼 있고 최소 유사도(0.25+)를 만족하는 6자 이상 고유 복합명사만 허용한다.
    if strict:
        if bool(exact_shared & _UNIQUE_CROSS_RUN_COMPOUNDS):
            return True
        if (
            same_local_region
            and best_sim >= CROSS_RUN_LOCAL_COMPOUND_MIN_SIMILARITY
            and any(_is_specific_event_compound(token) for token in exact_shared)
        ):
            return True
    elif any(_is_specific_event_compound(token) for token in exact_shared):
        return True

    # 4. 광역 경남 고유 단일 자산·현안 명사 일치 (예: 경남도 병원선)
    if both_provincial and bool(exact_shared & _UNIQUE_PROVINCIAL_ISSUE_TOKENS):
        return True

    return False


def has_accident_ongoing_keyword(text: str) -> bool:
    """제목에 중대재해·사고의 진행·구조 단계 표현(고립·실종·매몰·구조 등)이 있는지 확인한다."""
    raw = text or ""
    if any(kw in raw for kw in _STAGE_ACCIDENT_ONGOING_KEYWORDS):
        return True
    # '구조조정'·'구조적'·'산업구조' 등 비(非)인명구조 문맥을 걷어낸 뒤 '구조'가 남아 있으면 구조 단계로 본다
    masked = raw
    for non_rescue in _NON_RESCUE_STRUCTURE_WORDS:
        masked = masked.replace(non_rescue, " ")
    return "구조" in masked


def has_accident_outcome_keyword(text: str) -> bool:
    """제목에 중대재해·사고의 사망 확인·행정조치 전환 표현(사망·숨져·시신·특별감독·작업중지)이 있는지 확인한다."""
    raw = text or ""
    return any(kw in raw for kw in _STAGE_ACCIDENT_OUTCOME_KEYWORDS)


def _extract_local_conflict_regions(normalized_title: str) -> set[str]:
    """제목에 명시된 시·군·타시도 지역 집합을 뽑는다('서울 등 5개 지역' 같은 다지역 나열은 제외)."""
    cleaned = _MULTI_REGION_LIST_RE.sub(" ", normalized_title)
    return {
        canonical
        for canonical, aliases in _LOCAL_CONFLICT_REGIONS.items()
        if any(alias in cleaned for alias in aliases)
    }


def _build_joined_bigrams(canonical_text: str) -> set[str]:
    """정규화 텍스트에서 인접 두 어절을 붙여 만든 복합어 후보 집합을 생성한다.

    예: '비상수송대책 상황실' → '비상수송대책상황실', '공약 사업' → '공약사업'
    """
    words = canonical_text.split()
    joined: set[str] = set()
    for i in range(len(words) - 1):
        w1 = words[i]
        w2 = words[i + 1]
        if not w1 or not w2:
            continue
        w2_stem = _strip_korean_particle(w2)
        for second in (w2_stem, w2):
            cand = w1 + second
            if len(cand) >= COMPOUND_JOIN_MIN_LENGTH:
                joined.add(cand)
    return joined


def find_spacing_matched_compounds(
    canon_a: str,
    canon_b: str,
    tokens_a: set[str],
    tokens_b: set[str],
) -> set[str]:
    """띄어쓰기 차이로 갈린 복합어 일치를 찾아 정확 일치 후보로 반환한다.

    1. 한쪽의 4자 이상 고유 핵심어(예: '비상수송대책상황실')가 다른 쪽 인접 두 어절을 붙인
       문자열('비상수송대책' + '상황실')과 정확히 같으면 일치로 인정한다.
    2. 한쪽의 6자 이상 고유 정책·사건 복합명사(예: '고용노동지청')가 다른 쪽의 두 고유 핵심어를
       이어 붙인 문자열('고용노동' + '지청')과 정확히 같으면 비인접 분할 복합어로도 인정한다.
    """
    bigrams_a = _build_joined_bigrams(canon_a)
    bigrams_b = _build_joined_bigrams(canon_b)
    matched: set[str] = set()
    for token in tokens_a:
        if len(token) >= COMPOUND_JOIN_MIN_LENGTH and token in bigrams_b:
            matched.add(token)
    for token in tokens_b:
        if len(token) >= COMPOUND_JOIN_MIN_LENGTH and token in bigrams_a:
            matched.add(token)
    for src_tokens, dst_tokens in ((tokens_a, tokens_b), (tokens_b, tokens_a)):
        for token in src_tokens:
            if not _is_specific_event_compound(token):
                continue
            for part_head in dst_tokens:
                if len(part_head) >= 2 and token.startswith(part_head):
                    part_tail = token[len(part_head):]
                    if len(part_tail) >= 2 and part_tail in dst_tokens:
                        matched.add(token)
                        break
    return matched


def _has_stage_conflict(raw_a: str, raw_b: str) -> bool:
    """한쪽은 잠정합의·파업유보·타결·수정의결 등 반전/결과 단계이고 다른 쪽은 예고·대비·심사 돌입 단계인지 확인한다."""
    a = raw_a or ""
    b = raw_b or ""
    a_res = any(kw in a for kw in _STAGE_RESOLUTION_KEYWORDS)
    b_res = any(kw in b for kw in _STAGE_RESOLUTION_KEYWORDS)
    a_pre = any(kw in a for kw in _STAGE_PRE_EVENT_KEYWORDS)
    b_pre = any(kw in b for kw in _STAGE_PRE_EVENT_KEYWORDS)
    return (a_res and b_pre and not b_res) or (b_res and a_pre and not a_res)


def _normalize_body_for_fact_matching(body: str) -> str:
    """본문/AI 요약 앞부분을 고유 사실 핵심어 추출용으로 정규화한다."""
    text = (body or "").strip()[:BODY_FACT_MAX_CHARS]
    if not text:
        return ""
    text = _BODY_NOISE_RE.sub(" ", text)
    for pattern, replacement in _MEDIA_HANJA_RULES:
        text = pattern.sub(replacement, text)
    text = _SHARED_SUFFIX_ABBREV_RE.sub(r"\1\3 \2\3", text)
    text = _DIGIT_COMMA_RE.sub("", text)
    text = _normalize_korean_units(text)
    text = _AMOUNT_WON_SPACE_RE.sub(r"\1원", text)
    text = _TITLE_PUNCT_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return canonicalize_title_for_matching(text)


def _extract_numeric_facts(canonical_text: str) -> set[str]:
    """정규화 텍스트에서 사건을 특정할 수 있는 금액·대규모 인원·대수·건수·소수점 비율을 추출한다.

    연도(2026년)·날짜(9일)·소규모 순번(3개, 4대) 등 흔한 숫자는 제외해 오탐을 막는다.
    """
    facts: set[str] = set()
    for match in _NUM_EOK_RE.finditer(canonical_text):
        val = int(match.group(1))
        if val > 0:
            facts.add(f"{val}억")
    for match in _NUM_JO_RE.finditer(canonical_text):
        val = int(match.group(1))
        if val > 0:
            facts.add(f"{val}조")
    for match in _NUM_MANWON_RE.finditer(canonical_text):
        facts.add(f"{int(match.group(1))}만원")
    for match in _NUM_MAN_MYEONG_RE.finditer(canonical_text):
        man = int(match.group(1)) * 10000
        rem = int(match.group(2)) if match.group(2) else 0
        facts.add(f"{man + rem}명")
    for match in _NUM_MYEONG_RE.finditer(canonical_text):
        facts.add(f"{int(match.group(1))}명")
    for match in _NUM_DAE_RE.finditer(canonical_text):
        val = int(match.group(1))
        if val not in _AGE_DECADE_NUMS:
            facts.add(f"{val}대")
    for match in _NUM_COUNT_RE.finditer(canonical_text):
        facts.add(f"{int(match.group(1))}건")
    for match in _NUM_PERCENT_RE.finditer(canonical_text):
        facts.add(f"{match.group(1)}%")
    for match in _NUM_DECIMAL_WON_RE.finditer(canonical_text):
        facts.add(f"{match.group(1)}원")
    for match in _NUM_MANTON_RE.finditer(canonical_text):
        facts.add(f"{int(match.group(1))}만톤")
    return facts


def _extract_body_fact_tokens(canonical_text: str) -> set[str]:
    """정규화 텍스트(제목+본문 앞부분)에서 일반 서술어·날짜/수치 토큰을 뺀 사건 핵심어를 추출한다."""
    raw_tokens = extract_event_tokens(canonical_text)
    return {
        token
        for token in raw_tokens
        if not _VERB_ENDING_RE.search(token)
        and not _DATE_OR_NUM_TOKEN_RE.match(token)
    }


def _has_title_topic_bridge(canon_title_a: str, canon_title_b: str) -> bool:
    """두 제목 사이에 일반 지역/기관명을 제외한 주제어 연결고리가 하나라도 있는지 확인한다.

    예: '필수의료' ↔ '의료공백' ('의료'), '체육시설' ↔ '생활체육시설', '청년', '박완수', '섬진강', '공약'
    전혀 다른 사건이 본문의 우연한 공통 표현(예: '15만원', '재판부', '성과나눔회')만으로 묶이는 것을 차단한다.
    """
    words_a = {
        _strip_korean_particle(w)
        for w in canon_title_a.split()
        if len(w) >= 2 and w not in _TITLE_BRIDGE_IGNORED
    }
    words_b = {
        _strip_korean_particle(w)
        for w in canon_title_b.split()
        if len(w) >= 2 and w not in _TITLE_BRIDGE_IGNORED
    }
    words_a = {
        w for w in words_a
        if len(w) >= 2 and w not in _TITLE_BRIDGE_IGNORED and not _DATE_OR_NUM_TOKEN_RE.match(w)
    }
    words_b = {
        w for w in words_b
        if len(w) >= 2 and w not in _TITLE_BRIDGE_IGNORED and not _DATE_OR_NUM_TOKEN_RE.match(w)
    }
    if not words_a or not words_b:
        return False
    if words_a & words_b:
        return True
    _, matched = match_event_tokens(words_a, words_b)
    if matched:
        return True
    # '필수의료' ↔ '의료공백', '국민체육센터' ↔ '생활체육시설'처럼 2자 핵심어근 공유 확인
    for wa in words_a:
        for wb in words_b:
            if len(wa) >= 2 and len(wb) >= 2:
                # 2자 이상 공통 부분문자열(한글)이 양쪽 복합명사에 함께 들어 있는지 확인
                if len(wa) >= 4 and len(wb) >= 4:
                    for i in range(len(wa) - 1):
                        sub = wa[i : i + 2]
                        if sub in wb and sub not in ("경남", "지역", "사업", "지원", "계획", "대책", "예산", "추진", "강화", "확대", "개선"):
                            return True
    return False


def matches_by_body_facts(
    title_a: str,
    body_a: str,
    title_b: str,
    body_b: str,
) -> bool:
    """본문/AI 요약 앞부분의 고유 사실 핵심어·금액/숫자 겹침으로 같은 사건인지 보수적으로 판정한다.

    - 같은 회차: 양쪽 기사의 summary 비교
    - 회차 간: 신규 기사의 summary와 기발송 기사의 ai_summary 비교
    - 최소 한쪽은 본문/요약이 있어야 동작한다(제목만 있는 경우는 제목 규칙에 위임).
    - 시군 지역 충돌이나 단계 반전(파업 예고 vs 잠정 합의)이 있으면 절대 묶지 않는다.
    - 같은 보고서/사건을 다룬 [사설]과 스트레이트 보도는 양쪽 본문이 모두 있고
      강한 고유 사실이 겹칠 때만 허용한다.
    """
    clean_body_a = (body_a or "").strip()
    clean_body_b = (body_b or "").strip()
    if len(clean_body_a) < BODY_FACT_MIN_BODY_CHARS and len(clean_body_b) < BODY_FACT_MIN_BODY_CHARS:
        return False

    norm_title_a = normalize_title_for_comparison(title_a)
    norm_title_b = normalize_title_for_comparison(title_b)
    if not norm_title_a or not norm_title_b:
        return False

    # 제목 시군·타시도 지역 충돌 차단
    title_regions_a = _extract_local_conflict_regions(norm_title_a)
    title_regions_b = _extract_local_conflict_regions(norm_title_b)
    if title_regions_a and title_regions_b and not (title_regions_a & title_regions_b):
        return False

    # 전개 반전(파업 예고 vs 잠정 합의·유보, 심사 돌입 vs 수정의결) 차단
    if _has_stage_conflict(title_a, title_b):
        return False

    canon_title_a = canonicalize_title_for_matching(norm_title_a)
    canon_title_b = canonicalize_title_for_matching(norm_title_b)
    canon_body_a = _normalize_body_for_fact_matching(clean_body_a)
    canon_body_b = _normalize_body_for_fact_matching(clean_body_b)

    combined_a = f"{canon_title_a} {canon_body_a}".strip()
    combined_b = f"{canon_title_b} {canon_body_b}".strip()

    # 한쪽 제목에 특정 시군이 명시됐는데 다른 쪽 제목·본문에 그 시군이 전혀 없으면 별개 지역 사안으로 차단
    all_regions_a = _extract_local_conflict_regions(combined_a)
    all_regions_b = _extract_local_conflict_regions(combined_b)
    if title_regions_a and not title_regions_b and not (title_regions_a & all_regions_b):
        return False
    if title_regions_b and not title_regions_a and not (title_regions_b & all_regions_a):
        return False

    tokens_a = _extract_body_fact_tokens(combined_a)
    tokens_b = _extract_body_fact_tokens(combined_b)
    if not tokens_a or not tokens_b:
        return False

    exact_shared, matched_shared = match_event_tokens(tokens_a, tokens_b)
    spacing_shared = find_spacing_matched_compounds(combined_a, combined_b, tokens_a, tokens_b)
    exact_shared = exact_shared | spacing_shared
    matched_shared = matched_shared | spacing_shared

    strong_exact = {
        t for t in exact_shared
        if t not in _BROAD_BODY_WORDS and len(t) >= 2 and not t.endswith(_BODY_GENERIC_SUFFIXES)
    }
    strong_matched = {
        t for t in matched_shared
        if t not in _BROAD_BODY_WORDS and len(t) >= 2 and not t.endswith(_BODY_GENERIC_SUFFIXES)
    }

    nums_a = _extract_numeric_facts(combined_a)
    nums_b = _extract_numeric_facts(combined_b)
    shared_nums = nums_a & nums_b

    has_body_a = len(clean_body_a) >= BODY_FACT_MIN_BODY_CHARS
    has_body_b = len(clean_body_b) >= BODY_FACT_MIN_BODY_CHARS
    is_mixed_editorial = _is_editorial_title(title_a) != _is_editorial_title(title_b)
    has_bridge = _has_title_topic_bridge(canon_title_a, canon_title_b)

    # 사설·칼럼과 스트레이트 보도: 양쪽 본문이 모두 있고 제목 주제 연결 + 강한 고유 사실이 겹칠 때만 허용
    if is_mixed_editorial:
        if not (has_body_a and has_body_b and has_bridge):
            return False
        if len(shared_nums) >= 1 and len(strong_exact) >= 3:
            return True
        long_strong = [t for t in strong_exact if len(t) >= 3]
        if (
            len(strong_exact) >= BODY_FACT_EDITORIAL_MIN_STRONG
            and len(long_strong) >= 2
            and sum(len(t) for t in strong_exact) >= BODY_FACT_STRONG_MIN_TOTAL_CHARS
        ):
            return True
        return False

    # 한쪽만 본문/AI 요약이 있고 다른 쪽은 제목뿐인 경우 (예: 구글뉴스 빈 요약 vs 기발송 AI 요약)
    if has_body_a != has_body_b:
        if not has_bridge:
            return False
        title_only_tokens = tokens_a if not has_body_a else tokens_b
        overlap_ratio = len(exact_shared) / len(title_only_tokens) if title_only_tokens else 0.0
        long_strong = [t for t in strong_exact if len(t) >= 4]
        both_provincial = _is_gyeongnam_provincial_title(norm_title_a) and _is_gyeongnam_provincial_title(norm_title_b)
        same_local = bool(title_regions_a & title_regions_b)

        if len(shared_nums) >= 1 and len(strong_exact) >= BODY_FACT_MIN_STRONG_WITH_NUM:
            return True
        if len(strong_exact) >= BODY_FACT_TITLE_ONLY_MIN_STRONG and len([t for t in strong_exact if len(t) >= 3]) >= 2:
            return True
        if (
            (both_provincial or same_local)
            and len(long_strong) >= 2
            and overlap_ratio >= BODY_FACT_TITLE_ONLY_MIN_OVERLAP
        ):
            return True
        return False

    # 양쪽 모두 본문/요약이 있는 경우
    # 제목 주제 연결고리가 없는 두 기사는 본문 고유 사실이 압도적으로 겹칠 때만 허용한다
    if not has_bridge:
        if len(shared_nums) >= 2 and len(strong_exact) >= 3:
            return True
        if (
            len(strong_exact) >= 5
            and len([t for t in strong_exact if len(t) >= 4]) >= 3
            and sum(len(t) for t in strong_exact) >= 18
        ):
            return True
        return False

    # 1. 금액·대규모 수치 사실 1개 이상 일치 + 고유 핵심어 2개 이상(합산 6자 이상)
    if (
        len(shared_nums) >= 1
        and len(strong_matched) >= BODY_FACT_MIN_STRONG_WITH_NUM
        and sum(len(t) for t in strong_matched) >= BODY_FACT_NUM_STRONG_MIN_CHARS
    ):
        return True

    # 2. 고유 핵심어 4개 이상 정확 일치 (3자 이상 2개 포함, 합산 12자 이상)
    long_strong_3 = [t for t in strong_exact if len(t) >= 3]
    long_strong_4 = [t for t in strong_exact if len(t) >= 4]
    if (
        len(strong_exact) >= BODY_FACT_MIN_SHARED_STRONG
        and len(long_strong_3) >= 2
        and sum(len(t) for t in strong_exact) >= BODY_FACT_STRONG_MIN_TOTAL_CHARS
    ):
        return True

    # 3. 4자 이상 고유 복합명사 2개 이상 포함해 고유 핵심어 3개 이상 정확 일치 (합산 11자 이상)
    #    예: 한국은행+경남본부+학력별 / 호남권+클러스터+섬진강
    if (
        len(strong_exact) >= 3
        and len(long_strong_4) >= 2
        and sum(len(t) for t in strong_exact) >= 11
    ):
        return True

    return False


def _has_stance_conflict(raw_a: str, raw_b: str) -> bool:
    """한쪽은 찬성·환영·지지이고 다른 쪽은 반대·부결·철회 등 정반대 논조인지 확인한다."""
    a = raw_a or ""
    b = raw_b or ""
    a_sup = any(kw in a for kw in _STANCE_SUPPORT_KEYWORDS)
    a_opp = any(kw in a for kw in _STANCE_OPPOSE_KEYWORDS)
    b_sup = any(kw in b for kw in _STANCE_SUPPORT_KEYWORDS)
    b_opp = any(kw in b for kw in _STANCE_OPPOSE_KEYWORDS)
    return (a_sup and not a_opp and b_opp and not b_sup) or (
        b_sup and not b_opp and a_opp and not a_sup
    )


def _extract_title_word_bigrams(canonical_title: str) -> set[tuple[str, str]]:
    """정규화 제목에서 조사를 벗긴 인접 2어절 구(예: ('조례', '개정')) 집합을 추출한다."""
    words = [_strip_korean_particle(w) for w in canonical_title.split() if len(w) >= 2]
    return {
        (words[i], words[i + 1])
        for i in range(len(words) - 1)
        if len(words[i]) >= 2 and len(words[i + 1]) >= 2
    }


def _is_party_or_region_word(word: str, party_names: set[str]) -> bool:
    """어절이 정당명 또는 지역명인지 확인한다."""
    if any(party in word for party in party_names):
        return True
    return any(
        alias in word
        for aliases in _LOCAL_CONFLICT_REGIONS.values()
        for alias in aliases
    )


def _matches_same_party_statement(
    a: Article,
    b: Article,
    norm_a: str,
    norm_b: str,
    canon_a: str,
    canon_b: str,
    regions_a: set[str],
    regions_b: set[str],
    shared_event: set[str],
    best_sim: float,
) -> bool:
    """같은 정당 지역위원회·도당 성명의 타 매체 중복 보도를 보수적으로 판정한다.

    오병합 방지 조건:
    - 양쪽 제목에 동일한 정당명(정의당·진보당·노동당·녹색당)이 명시돼야 한다.
    - 같은 시군 지역위원회(예: 거제) 또는 둘 다 광역 경남(경남도당)이어야 한다(시군↔광역, 타 시군 불일치 차단).
    - 찬성/환영 vs 반대/부결 등 정반대 논조나 사설 혼합은 차단한다.
    - ① 같은 시군 지역위원회 성명은 사건 핵심어가 포함된 공통 2어절 주제구(예: '조례 개정') + 최소 유사도(0.35+)가 있어야 한다.
    - ② 양쪽 본문이 모두 있으면 정당·지역 일치 전제하에 고유 사실 핵심어 2개 이상(3자+ 포함, 합산 6자+) + 제목 연결고리(또는 3개·10자+)로 확인한다.
    """
    if _is_editorial_title(a.title) != _is_editorial_title(b.title):
        return False
    if _has_stance_conflict(a.title, b.title):
        return False

    parties_a = {p for p in _PARTY_STATEMENT_NAMES if p in norm_a}
    parties_b = {p for p in _PARTY_STATEMENT_NAMES if p in norm_b}
    if not parties_a or parties_a != parties_b:
        return False

    same_local_region = bool(regions_a & regions_b)
    both_provincial = (
        not regions_a
        and not regions_b
        and _is_gyeongnam_provincial_title(norm_a)
        and _is_gyeongnam_provincial_title(norm_b)
    )
    if not (same_local_region or both_provincial):
        return False

    # 1. 같은 시군 지역위원회 성명: 공통 2어절 주제구(예: '조례 개정') + 사건 핵심어 + 최소 유사도 충족
    if same_local_region and shared_event and best_sim >= PARTY_STATEMENT_MIN_SIMILARITY:
        shared_bigrams = _extract_title_word_bigrams(canon_a) & _extract_title_word_bigrams(canon_b)
        topic_bigrams = {
            (w1, w2)
            for w1, w2 in shared_bigrams
            if (w1 in shared_event or w2 in shared_event)
            and not _is_party_or_region_word(w1, parties_a)
            and not _is_party_or_region_word(w2, parties_a)
        }
        if topic_bigrams:
            return True

    # 2. 같은 시군·도당 성명에서 양쪽 본문이 모두 있는 경우: 고유 사실 핵심어 겹침 확인
    clean_body_a = (a.summary or "").strip()
    clean_body_b = (b.summary or "").strip()
    if len(clean_body_a) >= BODY_FACT_MIN_BODY_CHARS and len(clean_body_b) >= BODY_FACT_MIN_BODY_CHARS:
        combined_a = f"{canon_a} {_normalize_body_for_fact_matching(clean_body_a)}".strip()
        combined_b = f"{canon_b} {_normalize_body_for_fact_matching(clean_body_b)}".strip()
        tokens_a = _extract_body_fact_tokens(combined_a)
        tokens_b = _extract_body_fact_tokens(combined_b)
        if tokens_a and tokens_b:
            exact_shared, _ = match_event_tokens(tokens_a, tokens_b)
            spacing_shared = find_spacing_matched_compounds(combined_a, combined_b, tokens_a, tokens_b)
            strong_exact = {
                t for t in (exact_shared | spacing_shared)
                if t not in _BROAD_BODY_WORDS and len(t) >= 2 and not t.endswith(_BODY_GENERIC_SUFFIXES)
            }
            if (
                len(strong_exact) >= PARTY_STATEMENT_BODY_MIN_STRONG
                and any(len(t) >= PARTY_STATEMENT_BODY_MIN_LONG_LEN for t in strong_exact)
                and sum(len(t) for t in strong_exact) >= PARTY_STATEMENT_BODY_MIN_CHARS
            ):
                if _has_title_topic_bridge(canon_a, canon_b):
                    return True
                if (
                    len(strong_exact) >= PARTY_STATEMENT_BODY_NO_BRIDGE_MIN_STRONG
                    and sum(len(t) for t in strong_exact) >= PARTY_STATEMENT_BODY_NO_BRIDGE_MIN_CHARS
                ):
                    return True

    return False


_LOCAL_PARTY_CHAPTER_RE = re.compile(r"[가-힣]{2,4}(?:시|군|구)위원회")
_PROVINCIAL_OR_CENTRAL_CHAPTER_RE = re.compile(
    r"(?:경남|경상남도|부산|울산|서울|경기|인천|대구|대전|광주|세종|강원|충북|충남|전북|전남|경북|제주)?(?:도당|시당)|중앙당"
)


def _has_party_chapter_conflict(
    norm_a: str,
    body_a: str,
    regions_a: set[str],
    norm_b: str,
    body_b: str,
    regions_b: set[str],
) -> bool:
    """한쪽은 시군 지역위원회 성명이고 다른 쪽은 그 시군 언급이 전혀 없는 도당·중앙당 성명인지 판정한다."""
    a_local = bool(_LOCAL_PARTY_CHAPTER_RE.search(norm_a) and regions_a)
    b_local = bool(_LOCAL_PARTY_CHAPTER_RE.search(norm_b) and regions_b)
    a_upper = bool(_PROVINCIAL_OR_CENTRAL_CHAPTER_RE.search(norm_a)) and not a_local
    b_upper = bool(_PROVINCIAL_OR_CENTRAL_CHAPTER_RE.search(norm_b)) and not b_local

    if a_local and b_upper:
        b_all_regions = _extract_local_conflict_regions(f"{norm_b} {body_b or ''}")
        if not (regions_a & b_all_regions):
            return True
    if b_local and a_upper:
        a_all_regions = _extract_local_conflict_regions(f"{norm_a} {body_a or ''}")
        if not (regions_b & a_all_regions):
            return True
    return False


def _is_same_issue(a: Article, b: Article) -> bool:
    """두 기사가 같은 사건을 다루는지 판단 (비교용 정규화 제목 + 본문 앞부분 고유 사실 기반)

    - 원본 article.title은 건드리지 않고 비교용 정규화·동의어 통일 제목만 사용한다.
    - 서로 다른 시·군·타시도가 양쪽 제목에 각각 명시된 경우(예: 양산 vs 김해) 별개 사건으로 본다.
    - 단순 기관명·의원명만 겹치는 오병합(예: 경남도의회 A의원 예산 지적 vs B의원 조례 발의)을
      막기 위해 사건 고유 핵심어 일치를 함께 확인한다.
    - 어순이 바뀐 제목(예: 부산은행·경남은행 통합 vs 경남은행·부산은행 통합)과
      띄어쓰기가 다른 복합어(비상수송대책 상황실 vs 비상수송대책상황실),
      본문 앞부분 고유 사실 핵심어·금액이 강하게 겹치는 같은 사건도 안전하게 묶는다.
    """
    norm_a = normalize_title_for_comparison(a.title)
    norm_b = normalize_title_for_comparison(b.title)
    if not norm_a or not norm_b:
        return False

    # 정의당 경남도당(지역위) 성명·논평 기사는 타 기관·타 정당·타 시도당 기사와
    # 현안 단어가 겹치더라도 같은 사건 묶음으로 합치지 않는다.
    # (양쪽 모두 정의당 경남도당(지역위) 기사인 다매체 보도는 기존대로 1건 묶음으로 병합)
    if is_gyeongnam_justice_party_article(a) != is_gyeongnam_justice_party_article(b):
        return False

    # 양쪽 제목에 서로 겹치지 않는 시군·타시도가 명시돼 있으면 다른 지역 사건으로 제외
    regions_a = _extract_local_conflict_regions(norm_a)
    regions_b = _extract_local_conflict_regions(norm_b)
    if regions_a and regions_b and not (regions_a & regions_b):
        return False

    # 시군 지역위원회 성명과 해당 시군 언급이 전혀 없는 도당·중앙당 성명은 별개 사안으로 분리
    if _has_party_chapter_conflict(norm_a, a.summary or "", regions_a, norm_b, b.summary or "", regions_b):
        return False

    # 전개 반전(파업 예고 vs 잠정 합의·유보, 심사 돌입 vs 수정의결)은 다른 단계이므로 분리
    if _has_stage_conflict(a.title, b.title):
        return False

    canon_a = canonicalize_title_for_matching(norm_a)
    canon_b = canonicalize_title_for_matching(norm_b)

    sim = SequenceMatcher(None, canon_a, canon_b).ratio()
    sorted_a = " ".join(sorted(canon_a.split()))
    sorted_b = " ".join(sorted(canon_b.split()))
    sort_sim = SequenceMatcher(None, sorted_a, sorted_b).ratio()
    compact_sim = SequenceMatcher(None, canon_a.replace(" ", ""), canon_b.replace(" ", "")).ratio()
    best_sim = max(sim, sort_sim, compact_sim)

    event_tokens_a = extract_event_tokens(canon_a)
    event_tokens_b = extract_event_tokens(canon_b)
    tokens_a = _extract_specific_tokens(canon_a)
    tokens_b = _extract_specific_tokens(canon_b)
    spacing_shared = find_spacing_matched_compounds(canon_a, canon_b, event_tokens_a, event_tokens_b)
    shared = (event_tokens_a & event_tokens_b) | spacing_shared

    # 1. 기본 제목 유사도 통과 (단, 일반 기관명·상임위·연도만 겹치는 오병합을 막기 위해 고유 핵심어 확인)
    if sim >= TITLE_SIMILARITY_THRESHOLD and (
        len(shared) >= 1
        or (sim >= TITLE_HIGH_SIMILARITY_THRESHOLD and not (tokens_a and tokens_b))
    ):
        if (
            len(shared) == 1
            and max(len(w) for w in shared) <= 2
            and sim < TITLE_SHORT_TOKEN_SIMILARITY_THRESHOLD
        ):
            return False
        return True

    # 2. 어순이 달라진 같은 사건 (정렬 유사도 + 고유 핵심어)
    if sort_sim >= TITLE_SORTED_SIMILARITY_THRESHOLD and len(shared) >= 1:
        if (
            len(shared) == 1
            and max(len(w) for w in shared) <= 2
            and sort_sim < TITLE_SHORT_TOKEN_SIMILARITY_THRESHOLD
        ):
            return False
        return True

    # 3. 사건 고유 핵심어 2개 이상 일치 + 최소 겹침 비율 또는 유사도 충족
    min_tokens = min(len(event_tokens_a), len(event_tokens_b))
    if (
        len(shared) >= 2
        and min_tokens > 0
        and (
            len(shared) / min_tokens >= TITLE_SHARED_TOKEN_MIN_OVERLAP
            or best_sim >= TITLE_SHARED_TOKEN_MIN_SIMILARITY
        )
    ):
        return True

    # 4. 5글자 이상 구체적 복합명사(예: 아동급식카드) 공유 + 기본 유사도 충족
    if (
        any(len(w) >= TITLE_LONG_COMPOUND_MIN_LENGTH for w in shared)
        and best_sim >= TITLE_LONG_COMPOUND_MIN_SIMILARITY
    ):
        return True

    # 5. 저유사도(0.15+)에서도 지역 충돌·범위 불일치 없이 엄격 사건 핵심어가 충분히 일치할 때
    if event_tokens_a and event_tokens_b:
        exact_shared, matched_shared = match_event_tokens(event_tokens_a, event_tokens_b)
        exact_shared = exact_shared | spacing_shared
        matched_shared = matched_shared | spacing_shared
        if _matches_by_event_tokens(
            a.title,
            b.title,
            norm_a,
            norm_b,
            regions_a,
            regions_b,
            exact_shared,
            matched_shared,
            best_sim,
        ):
            return True

    # 6. 제목만으로 잡히지 않더라도 본문/요약 앞부분의 고유 사실 핵심어·금액이 강하게 겹칠 때
    if matches_by_body_facts(a.title, a.summary or "", b.title, b.summary or ""):
        return True

    # 7. 같은 정당 지역위원회·도당 성명의 타 매체 중복 보도 보수적 매칭
    if _matches_same_party_statement(
        a,
        b,
        norm_a,
        norm_b,
        canon_a,
        canon_b,
        regions_a,
        regions_b,
        shared,
        best_sim,
    ):
        return True

    return False


# 연대정당(노동당·녹색당) 공식 성명·논평 판별용 행동·입장 키워드
_ALLIED_STATEMENT_ACTION_KEYWORDS: tuple[str, ...] = (
    "성명", "논평", "입장", "기자회견", "회견", "촉구", "규탄", "반대",
    "비판", "철회", "중단", "요구", "반발", "부결", "폐기", "재검토",
    "백지화", "사퇴", "퇴진", "고발", "항의", "유감", "환영", "지지",
    "제안", "건의", "호소", "발표", "선언", "경고", "지적", "질타",
    "하라", "해야", "말라", "멈춰", "나서라", "책임져",
)


def _is_justice_party_section(section_key) -> bool:
    """섹션 키가 정의당 전용 섹션(7번 경남·8번 전국)인지 확인한다."""
    return isinstance(section_key, int) and section_key in JUSTICE_PARTY_SECTION_NUMBERS


def _is_allied_party_section(section_key) -> bool:
    """섹션 키가 연대정당 전용 섹션(9번 노동당·녹색당)인지 확인한다."""
    return isinstance(section_key, int) and section_key == ALLIED_PARTIES_SECTION_NUMBER


def _has_allied_party_statement_article(group: ArticleGroup) -> bool:
    """묶음 내 기사가 노동당·녹색당의 공식 성명·논평인지 확인한다.

    제목에 '노동당' 또는 '녹색당'이 명시돼 있고, 성명·논평·촉구·반대 등 공식 입장 표현
    또는 직접 인용이 함께 있으면 True를 반환한다(사설·칼럼 등 의견 기사는 제외).
    """
    for article in group.all_articles:
        title = (article.title or "").strip()
        if not title or _is_editorial_title(title):
            continue
        if not any(party in title for party in ALLIED_PARTY_KEYWORDS):
            continue
        if any(kw in title for kw in _ALLIED_STATEMENT_ACTION_KEYWORDS) or any(
            q in title for q in ('"', "“", "”", "'", "‘", "’")
        ):
            return True
    return False


def _is_regional_politics_or_sigun_section(section_key) -> bool:
    """섹션 키가 경남 지역 정치(6번) 또는 경남 시군 소식(10번)인지 확인한다."""
    if isinstance(section_key, tuple):
        return int(section_key[0]) == SIGUN_SECTION_NUMBER
    return int(section_key) == _REGIONAL_POLITICS_SECTION_NUMBER


def _has_labor_union_actor_title(group: ArticleGroup) -> bool:
    """묶음 내 기사 제목에 노조·노동계 주체 표현이 명시돼 있는지 확인한다."""
    return any(
        any(kw in (article.title or "") for kw in _LABOR_UNION_STANCE_ACTORS)
        for article in group.all_articles
    )


# 노동(1번) 섹션의 노조·노동계 입장 기사가 일반 지역정치·시군 묶음과 교차 병합을 허용할 최소 직접 일치 기준
_LABOR_REGIONAL_DIRECT_MERGE_MIN_SIM = 0.65
_LABOR_REGIONAL_DIRECT_MERGE_MIN_SHARED = 3


def _is_direct_labor_regional_overlap(a: Article, b: Article) -> bool:
    """두 기사가 같은 경남 단일 사안을 직접 다룬 높은 유사도의 중복 보도인지 확인한다."""
    if getattr(a, "scope", "national") != "gyeongnam" or getattr(b, "scope", "national") != "gyeongnam":
        return False
    norm_a = normalize_title_for_comparison(a.title)
    norm_b = normalize_title_for_comparison(b.title)
    if not norm_a or not norm_b:
        return False
    canon_a = canonicalize_title_for_matching(norm_a)
    canon_b = canonicalize_title_for_matching(norm_b)
    if SequenceMatcher(None, canon_a, canon_b).ratio() < _LABOR_REGIONAL_DIRECT_MERGE_MIN_SIM:
        return False
    shared = extract_event_tokens(canon_a) & extract_event_tokens(canon_b)
    return len(shared) >= _LABOR_REGIONAL_DIRECT_MERGE_MIN_SHARED


def _should_skip_labor_regional_merge(
    sec_a,
    group_a: ArticleGroup,
    sec_b,
    group_b: ArticleGroup,
) -> bool:
    """노동(1번) 섹션의 노조·노동계 입장 기사가 일반 지역정치(6번)·시군(10번) 묶음에 통째로 흡수되지 않도록 보호한다.

    단, 아래 두 경우는 기존대로 교차 병합을 허용한다:
    1) 지역정치·시군 묶음 쪽 제목에도 노조·노동계가 함께 명시된 경우 (예: 정치권·노동계 공동 반발)
    2) 양쪽 모두 경남 범위이면서 제목 유사도(0.65+)와 사건 핵심어(3개+)가 직접 강하게 일치하는 동일 단일 사안
    """
    if sec_a == _LABOR_SECTION_NUMBER and _is_regional_politics_or_sigun_section(sec_b):
        labor_group, regional_group = group_a, group_b
    elif sec_b == _LABOR_SECTION_NUMBER and _is_regional_politics_or_sigun_section(sec_a):
        labor_group, regional_group = group_b, group_a
    else:
        return False

    if not _has_labor_union_actor_title(labor_group):
        return False
    if _has_labor_union_actor_title(regional_group):
        return False
    return not any(
        _is_direct_labor_regional_overlap(a, b)
        for a in labor_group.all_articles
        for b in regional_group.all_articles
    )


def _section_priority(section_key) -> int:
    """섹션 간 병합 시 어느 섹션을 우선할지 정하는 순위 값 (작을수록 우선)."""
    if isinstance(section_key, tuple):
        return _SIGUN_SECTION_PRIORITY
    if section_key == _REGIONAL_POLITICS_SECTION_NUMBER:
        return _REGIONAL_POLITICS_PRIORITY
    return int(section_key)


def _groups_match(g1: ArticleGroup, g2: ArticleGroup) -> bool:
    """두 기사 묶음에 같은 사건을 다룬 기사 쌍이 하나라도 있는지 확인한다."""
    return any(
        _is_same_issue(a, b)
        for a in g1.all_articles
        for b in g2.all_articles
    )


def _merge_groups_across_sections(
    per_section: dict,
    opinion_config: dict | None = None,
) -> dict:
    """서로 다른 섹션에 나뉘어 들어간 같은 사건 묶음을 하나로 합친다.

    예: '경남은행·부산은행 합병' 기사가 노동(1)과 경남 지역 정치(6)에 나뉜 경우,
    일반 취재 보도 포함 여부 → 중요도 → 섹션 우선순위(주제·정당 > 지역정치 > 시군) →
    본문 충실도 → 기사 수 기준으로 대표 섹션을 정하고,
    대표 기사도 사설·칼럼 등 의견 기사보다 일반 취재 보도를 우선 선정해 통합한다.
    """
    entries: list[tuple] = [
        (sec_key, group)
        for sec_key, groups in per_section.items()
        for group in groups
    ]
    n = len(entries)
    if n < 2:
        return per_section

    # Union-Find로 연결된 같은 사건 묶음을 한 번에 통합 (순서 비의존적)
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(n):
        is_jp_i = _is_justice_party_section(entries[i][0])
        is_allied_i = _is_allied_party_section(entries[i][0])
        is_allied_stmt_i = _has_allied_party_statement_article(entries[i][1])
        for j in range(i + 1, n):
            # 정의당 전용 섹션(7·8번)의 성명·동향은 비정당 일반 보도 섹션으로 흡수되지 않도록 보호한다.
            # (정의당 섹션 내부 및 7↔8 정의당 섹션 간 중복 묶기는 정상 동작 유지)
            if is_jp_i != _is_justice_party_section(entries[j][0]):
                continue
            # 연대정당 전용 섹션(9번 노동당·녹색당) 및 노동당·녹색당 공식 성명·논평은
            # 노동·지역정치 등 다른 섹션 묶음에 흡수돼 빠지지 않도록 보호한다.
            # (섹션 9 내부 동일 성명 다매체 중복 묶기는 정상 동작 유지)
            if is_allied_i != _is_allied_party_section(entries[j][0]):
                continue
            if is_allied_stmt_i != _has_allied_party_statement_article(entries[j][1]):
                continue
            # 노동(1번) 섹션의 노조·노동계 입장 기사는 일반 지역정치(6번)·시군(10번) 묶음에 흡수되지 않게 분리한다.
            if _should_skip_labor_regional_merge(
                entries[i][0], entries[i][1], entries[j][0], entries[j][1]
            ):
                continue
            ri, rj = _find(i), _find(j)
            if ri == rj:
                continue
            if _groups_match(entries[i][1], entries[j][1]):
                parent[rj] = ri

    # 연결 요소별로 합쳐진 기사 수집
    components: dict[int, list[int]] = {}
    for idx in range(n):
        components.setdefault(_find(idx), []).append(idx)

    merged_per_section: dict = {}
    cross_merged_count = 0
    primary_key = lambda a: _primary_sort_key(a, opinion_config)

    for indices in components.values():
        if len(indices) == 1:
            sec_key, group = entries[indices[0]]
            merged_per_section.setdefault(sec_key, []).append(group)
            continue

        # 어떤 섹션에 둘지 결정 (각 섹션이 가진 기사 기준으로 평가)
        by_sec: dict = {}
        all_members: list[Article] = []
        seen_ids: set[int] = set()
        for idx in indices:
            sec_key, group = entries[idx]
            for art in group.all_articles:
                by_sec.setdefault(sec_key, []).append(art)
                if id(art) not in seen_ids:
                    seen_ids.add(id(art))
                    all_members.append(art)

        if len(by_sec) > 1:
            cross_merged_count += len(indices) - 1

        winning_sec = max(
            by_sec.keys(),
            key=lambda sk: (
                1 if any(not _is_opinion_article(a, opinion_config) for a in by_sec[sk]) else 0,
                max(a.importance for a in by_sec[sk]),
                -_section_priority(sk),
                max(_content_quality_tier(a) for a in by_sec[sk]),
                len(by_sec[sk]),
            ),
        )
        best_primary = max(all_members, key=primary_key)
        related = [a for a in all_members if a is not best_primary]
        merged_per_section.setdefault(winning_sec, []).append(
            ArticleGroup(primary=best_primary, related=related)
        )

    if cross_merged_count:
        logger.info(f"  섹션 간 중복 병합: {cross_merged_count}개 묶음을 우선 섹션으로 통합")

    # 원래 섹션 키 순서 유지 (비어 있는 섹션 제외)
    return {
        sec_key: merged_per_section[sec_key]
        for sec_key in per_section
        if merged_per_section.get(sec_key)
    }


def _group_similar(
    articles: list[Article],
    opinion_config: dict | None = None,
) -> list[ArticleGroup]:
    """같은 이슈를 다룬 기사를 그룹으로 묶기

    제목이 닮은 기사를 같은 묶음으로 합친 뒤,
    본문 확보 여부 → 일반 취재 보도 우선(사설·칼럼 후순위) → 중요도 → 경남 범위 우선 →
    본문 충실도 → 대응 필요도 → 요약문 길이 순으로 대표 기사(primary)를 선정한다.
    """
    groups: list[ArticleGroup] = []

    for article in articles:
        matched_group = None

        for group in groups:
            # 그룹 내 아무 기사와 같은 이슈면 매칭
            for member in group.all_articles:
                if _is_same_issue(article, member):
                    matched_group = group
                    break
            if matched_group:
                break

        if matched_group:
            matched_group.related.append(article)
        else:
            groups.append(ArticleGroup(primary=article))

    # 같은 사건 묶음 내에서 본문 있는 일반 취재 보도를 대표로 재선정한다
    primary_key = lambda a: _primary_sort_key(a, opinion_config)
    for group in groups:
        if not group.related:
            continue
        members = group.all_articles
        best = max(members, key=primary_key)
        if best is not group.primary:
            group.primary = best
            group.related = [a for a in members if a is not best]

    grouped_count = sum(1 for g in groups if g.related)
    if grouped_count:
        logger.info(f"  이슈 묶음: {grouped_count}개 그룹에 관련 기사 병합")

    return groups
