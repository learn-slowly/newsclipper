"""
중복 제거 모듈

URL 해시 기반 DB 중복 체크 + 제목 유사도 기반 중복 제거(동일 회차 및 최근 48시간 발송 기사 비교)를 수행한다.
"""

from difflib import SequenceMatcher
from functools import lru_cache
import re
from typing import Optional

from loguru import logger

from src.collect import (
    Article,
    _is_google_redirect_url,
    is_google_news_article_url,
    load_feeds,
)
from src.keyword_boost import (
    is_gyeongnam_justice_party_article,
    is_gyeongnam_justice_party_text,
)
from src.section_builder import (
    BODY_FACT_MIN_BODY_CHARS,
    _BROAD_BODY_WORDS,
    _DATE_OR_NUM_TOKEN_RE,
    _GENERIC_TITLE_WORDS,
    _STAGE_PRE_EVENT_KEYWORDS,
    _STAGE_RESOLUTION_KEYWORDS,
    _content_quality_tier,
    _extract_local_conflict_regions,
    _has_stage_conflict,
    _has_title_topic_bridge,
    _is_editorial_title,
    _is_gyeongnam_provincial_title,
    _is_no_body_video_article,
    _is_specific_event_compound,
    _matches_by_event_tokens,
    _normalize_body_for_fact_matching,
    _strip_korean_particle,
    canonicalize_title_for_matching,
    extract_event_tokens,
    find_spacing_matched_compounds,
    has_accident_ongoing_keyword,
    has_accident_outcome_keyword,
    match_event_tokens,
    matches_by_body_facts,
    normalize_title_for_comparison,
    split_broadcast_title_clauses,
)
from src.storage import Storage
from src.summarize import LOW_CONTENT_SUMMARY, VIDEO_CONTENT_SUMMARY


# 동일 회차 내 제목 유사도 임계값 (0.0 ~ 1.0)
TITLE_SIMILARITY_THRESHOLD = 0.7

# 회차 간(최근 48시간 발송 기사 대비) 중복 판정 임계값
# 최근 7~14일 실제 발송 데이터 검증 기준 오탐 0건으로 튜닝한 보수적 경계값
CROSS_RUN_SIMILARITY_HIGH = 0.80
CROSS_RUN_SIMILARITY_MEDIUM = 0.70
CROSS_RUN_SIMILARITY_MIN = 0.62
CROSS_RUN_SORTED_SIMILARITY_MIN = 0.62
CROSS_RUN_LOCAL_SIMILARITY_MIN = 0.48
CROSS_RUN_LOCAL_MIN_OVERLAP = 0.45
CROSS_RUN_TOKEN_SIMILARITY_MIN = 0.45
CROSS_RUN_TOKEN_MIN_OVERLAP = 0.50
CROSS_RUN_MIN_SHARED_HIGH = 1
CROSS_RUN_MIN_SHARED_MEDIUM = 2
CROSS_RUN_MIN_SHARED_STRICT = 3

# 이미 종료·확정된 사안의 구식 예고·대비 기사 재발송 차단 키워드 (2026-12-11 추가)
# - 노동·파업 종료·타결 표현(이미 발송된 기사 기준)
_STALE_LABOR_RESOLVED_KEYWORDS: tuple[str, ...] = (
    "잠정합의",
    "잠정 합의",
    "최종합의",
    "최종 합의",
    "타결",
    "파업 유보",
    "파업유보",
    "파업 철회",
    "파업철회",
    "파업 종료",
    "파업종료",
)
# - 일반 종료·해제 표현 (타 주제 오차단을 막기 위해 주제·사건 핵심어가 함께 겹칠 때만 적용)
_STALE_GENERAL_RESOLVED_KEYWORDS: tuple[str, ...] = (
    "종료",
    "해제",
)
# - 새로 들어온 구식 예고·대비 기사 판별 표현
_STALE_PRE_EVENT_KEYWORDS: tuple[str, ...] = (
    "파업예고",
    "파업 예고",
    "총파업 예고",
    "총파업 대비",
    "파업 대비",
    "비상수송",
    "비상상황실",
    "돌입 예고",
    "돌입예고",
    "파업 초읽기",
    "파업 기로",
    "협상결렬",
    "협상 결렬",
)
# 구식 예고 기사 주제 비교 시 주체명(철도노조↔철도노사 등)을 추출하기 위한 접미사·접두사
_ACTOR_SUFFIXES: tuple[str, ...] = (
    "노동조합",
    "총연맹",
    "노조",
    "노사",
    "지부",
    "본조",
    "조합",
    "연대",
    "노련",
)
_ACTOR_PREFIXES: tuple[str, ...] = ("전국", "경남")
# 단계·행위 일반어(주체 일치 근거로 삼지 않음 — 예: '총파업'만으로 철도와 화물연대를 묶는 오탐 방지)
_STALE_STAGE_STOPWORDS: frozenset[str] = frozenset({
    "파업", "총파업", "전면파업", "부분파업", "경고파업",
    "예고", "대비", "돌입", "유보", "철회", "종료", "해제",
    "타결", "합의", "잠정", "최종", "협상", "결렬", "가동",
    "운영", "투입", "준비", "체제", "체계", "비상", "비상수송",
    "비상수송대책", "비상수송대책상황실", "비상상황실", "비상대책",
    "예비차량", "예비버스", "앞두고", "초읽기", "기로",
    "수정의결", "원안가결", "극적", "전격", "정상", "정상화", "운행",
})

# 회차 간 중복 판정에서 대형 현안의 입장 선회·정반대 논조 후속 기사를 보호하기 위한 키워드
_CROSS_RUN_STANCE_SHIFT_KEYWORDS: tuple[str, ...] = (
    "입장 선회",
    "입장선회",
    "입장 바꿔",
    "입장바꿔",
    "입장 철회",
    "입장철회",
    "입장 번복",
    "입장번복",
    "태세 전환",
    "태세전환",
    "전격 선회",
    "로 선회",
    "으로 선회",
)
_CROSS_RUN_SUPPORT_KEYWORDS: tuple[str, ...] = (
    "찬성",
    "환영",
    "지지",
    "수용",
    "동참",
)
_CROSS_RUN_OPPOSE_KEYWORDS: tuple[str, ...] = (
    "반대",
    "부결",
    "철회",
    "규탄",
    "중단",
    "폐기",
    "재검토",
    "백지화",
    "결사반대",
    "반발",
    "거부",
    "퇴진",
)

# 회차 간 중복 판정에서 대형 현안의 주체가 바뀐 후속 기사(예: 민주노총 성명, 민주당 경남도당 입장)를
# 분류 전 과다 삭제하지 않도록 식별하는 주요 정당·노동·공공 주체 그룹
# - '민주노총'·'한국노총'·'노조'·'노동계'처럼 서로 포함될 수 있는 노동 진영 명칭은
#   같은 주체군('노동계')으로 묶어 동일 사안 재보도가 다른 주체로 오인되지 않게 한다.
_CROSS_RUN_STATEMENT_ACTOR_GROUPS: dict[str, tuple[str, ...]] = {
    "노동계": (
        "민주노총",
        "한국노총",
        "노조",
        "노동조합",
        "노동계",
        "총연맹",
        "공공운수",
        "공공연대",
        "금속노조",
        "전교조",
        "공무원노조",
        "노련",
    ),
    "정의당": ("정의당",),
    "진보당": ("진보당",),
    "노동당": ("노동당",),
    "녹색당": ("녹색당",),
    "민주당": ("더불어민주당", "민주당", "민주 도당", "민주도당"),
    "국민의힘": ("국민의힘", "국힘"),
    "조국혁신당": ("조국혁신당",),
    "개혁신당": ("개혁신당",),
}
_CROSS_RUN_PUBLIC_ACTOR_GROUPS: dict[str, tuple[str, ...]] = {
    "대통령": ("대통령",),
    "도지사": ("도지사", "경남지사", "박완수", "박 지사"),
    "도의회": ("도의회", "도의원"),
    "시의회": ("시의회", "시의원"),
}
_CROSS_RUN_ALL_ACTOR_GROUPS: dict[str, tuple[str, ...]] = {
    **_CROSS_RUN_STATEMENT_ACTOR_GROUPS,
    **_CROSS_RUN_PUBLIC_ACTOR_GROUPS,
}
# 주체 전환 후속 기사로 인정하려면 새 기사 제목에 명시적 입장·반발·행동 표현이 있어야 한다
# ('참석'·'강조'·'환영' 같은 단일 행사·동일 입장 재보도는 예외 대상에서 제외)
_ACTOR_FOLLOWUP_ACTION_KEYWORDS: tuple[str, ...] = (
    "성명",
    "논평",
    "기자회견",
    "1인 시위",
    "1인시위",
    "집회",
    "시위",
    "결의안",
    "반대",
    "반발",
    "규탄",
    "철회",
    "중단",
    "폐기",
    "재검토",
    "백지화",
    "촉구",
    "요구",
    "비판",
    "유감",
    "퇴진",
    "파업",
    "전면전",
    "결사반대",
)
# 착공식·협약식·사고 등 단일 행사·현장 재보도는 인물이 달라도 주체 전환 예외를 적용하지 않는다
_SINGLE_EVENT_CEREMONY_RE = re.compile(
    r"(?:착공|기공|준공|개통|개관|개장|개막|폐막|협약|출범|현판|발대|기념|추모|시무|취임|이취임)식"
)
_SINGLE_EVENT_KEYWORDS: tuple[str, ...] = (
    "보고회",
    "설명회",
    "공청회",
    "간담회",
    "토론회",
    "포럼",
    "세미나",
    "결의대회",
    "압수수색",
    "구속영장",
    "구속",
    "선고",
    "판결",
    "추락",
    "붕괴",
    "화재",
    "폭발",
    "매몰",
    "사망사고",
    "산재",
)
# 저유사도 2단어 겹침(예: 공공기관+이전) 수준의 느슨한 매칭에만 주체 전환 예외를 제한한다
_ACTOR_SHIFT_MAX_EXACT_SHARED = 2
# '전통시장'·'노동시장' 오탐을 피하기 위해 지자체명이 붙은 시장 직함만 식별한다
_MAYOR_ACTOR_RE = re.compile(
    r"(?:양산|김해|진주|창원|거제|통영|밀양|사천|부산|울산|대구|광주|대전|인천|서울|세종)시장"
)
# 도의원·시의원·군의원이 아닌 국회의원 직함 식별 (예: '민홍철 ... 의원', '박대출 의원')
_NATIONAL_LAWMAKER_RE = re.compile(r"(?<![도군시])의원")

# 같은 기관의 같은 사안 규탄·입장 발표(성명서↔결의안·건의안·입장문·호소문) 중복 판정 상수
_ANNOUNCEMENT_FORM_KEYWORDS: tuple[str, ...] = (
    "성명",
    "성명서",
    "결의안",
    "건의안",
    "입장문",
    "호소문",
    "논평",
    "기자회견",
)
_SAME_ACTOR_ANNOUNCEMENT_MIN_SIM = 0.35

# 본문 없는 영상 링크와 기발송 글 기사 비교 시 어미 정규화 및 상수
_VIDEO_VERB_SUFFIX_RE = re.compile(r"(?:해야|하라|하라고|하자|했다|됐다|한다|된다|하며|하고)$")
_VIDEO_MIN_CLAUSE_TOKENS = 3
_VIDEO_MIN_COVERAGE_RATIO = 0.60
_VIDEO_MIN_ANCHOR_LENGTH = 3
_VIDEO_MIN_TOPIC_MATCHES = 2

# ── 단발 산업재해·사고 확장 중복 확인(5~7일) 판별 상수 (2026-12-29 추가) ──
# 예방·교육·법안 일반 보도 오탐을 막기 위해 검사 전 제거할 복합 표현
_INCIDENT_PREVENTION_PHRASES: tuple[str, ...] = (
    "중대재해예방",
    "중대재해 예방",
    "중대재해처벌법 교육",
    "중대재해 처벌법 교육",
    "중대재해 교육",
    "산재예방",
    "산재 예방",
    "산업재해 예방",
)
_INCIDENT_LAW_PHRASES: tuple[str, ...] = (
    "중대재해처벌법",
    "중대재해 처벌법",
    "중처법",
)
_INCIDENT_CEREMONY_KEYWORDS: tuple[str, ...] = (
    "기념식",
    "시상식",
    "표창",
    "예방교육",
    "안전교육",
    "캠페인",
    "수료식",
    "토론회",
    "포럼",
    "세미나",
    "워크숍",
)
# 단독 등장만으로도 단발 사고/산재 기사로 볼 수 있는 명시적 복합어
_INCIDENT_DIRECT_COMPOUNDS: tuple[str, ...] = (
    "추락사",
    "질식사",
    "감전사",
    "매몰사",
    "끼임사",
    "압사",
    "산재 사망",
    "산재사망",
    "사망사고",
    "사망 사고",
    "추락사고",
    "추락 사고",
    "끼임사고",
    "끼임 사고",
    "깔림사고",
    "깔림 사고",
    "붕괴사고",
    "붕괴 사고",
    "폭발사고",
    "폭발 사고",
    "매몰사고",
    "매몰 사고",
    "질식사고",
    "질식 사고",
    "감전사고",
    "감전 사고",
)
# 사고 유형어 + 인명 피해/상태어 조합 (예: '추락해 숨져', '폭발 ... 사망', '붕괴 ... 고립')
_INCIDENT_MECHANISM_KEYWORDS: tuple[str, ...] = (
    "추락",
    "끼임",
    "끼여",
    "끼어",
    "끼인",
    "깔림",
    "깔려",
    "깔린",
    "질식",
    "감전",
    "매몰",
    "붕괴",
    "폭발",
    "화재",
    "떨어져",
    "맞아",
    "치여",
    "치어",
    "중대재해",
    "산재",
    "산업재해",
)
_INCIDENT_CASUALTY_KEYWORDS: tuple[str, ...] = (
    "사망",
    "숨져",
    "숨진",
    "숨졌다",
    "심정지",
    "중상",
    "사상",
    "시신",
    "고립",
    "실종",
    "참사",
)
# 산업현장/노동자 + 구체적 사고·중대재해 조합 (예: '창원 공장서 중대재해 발생', '거제 조선소 폭발')
_INCIDENT_WORKPLACE_KEYWORDS: tuple[str, ...] = (
    "노동자",
    "작업자",
    "근로자",
    "하청",
    "조선소",
    "사업장",
    "공장",
    "공사장",
    "건설현장",
    "신축 현장",
    "신축현장",
    "산단",
    "산업단지",
    "제철소",
    "발전소",
    "작업 중",
    "작업중",
)
_INCIDENT_WORKPLACE_EVENT_KEYWORDS: tuple[str, ...] = (
    "중대재해",
    "사망",
    "숨져",
    "숨진",
    "숨졌다",
    "심정지",
    "중상",
    "추락",
    "끼임",
    "끼여",
    "끼어",
    "끼인",
    "깔림",
    "깔려",
    "깔린",
    "질식",
    "감전",
    "매몰",
    "붕괴",
    "폭발",
    "화재",
    "고립",
    "실종",
)

# 단발 사고 후속의 중대한 새 국면 전환 판별 키워드 (압수수색·특별감독·구속영장·기소)
# 단순 촉구·요구 성명('특별감독 촉구', '구속 처벌하라')이 실제 강제수사·행정처분으로 오인되지 않게 구분한다.
_ACCIDENT_MILESTONE_DEMAND_KEYWORDS: tuple[str, ...] = (
    "촉구",
    "요구",
    "하라",
    "해야",
    "건의",
    "청원",
)
_ACCIDENT_MILESTONE_EXECUTION_KEYWORDS: tuple[str, ...] = (
    "착수",
    "실시",
    "단행",
    "돌입",
    "진행",
    "청구",
    "신청",
    "발부",
    "기각",
    "영장",
    "구속기소",
    "구속 기소",
    "불구속",
    "약식기소",
    "재판에 넘겨",
    "넘겨",
    "노동부",
    "고용부",
    "고용노동부",
    "경찰",
    "검찰",
    "법원",
    "수사당국",
    "중수청",
)
_ACCIDENT_WARRANT_ISSUED_KEYWORDS: tuple[str, ...] = (
    "구속영장 발부",
    "영장 발부",
    "구속기소",
    "구속 기소",
)
_ACCIDENT_WARRANT_ANY_KEYWORDS: tuple[str, ...] = (
    "구속영장",
    "영장 청구",
    "영장 신청",
    "영장 심사",
    "영장 실질심사",
    "영장 발부",
)
_ACCIDENT_INDICTMENT_KEYWORDS: tuple[str, ...] = (
    "기소",
    "재판에 넘겨",
    "공소제기",
    "공소 제기",
)


def filter_seen(articles: list[Article], storage: Storage) -> list[Article]:
    """DB에 이미 있는 기사 제거

    Args:
        articles: 수집된 기사 리스트
        storage: Storage 인스턴스

    Returns:
        새로운 기사만 남긴 리스트
    """
    seen_hashes = storage.get_seen_hashes()

    new_articles = [a for a in articles if a.url_hash not in seen_hashes]

    filtered = len(articles) - len(new_articles)
    if filtered > 0:
        logger.info(f"DB 중복 {filtered}건 제거")

    return new_articles


def _title_similarity(a: str, b: str) -> float:
    """두 제목의 유사도 (0.0 ~ 1.0)"""
    return SequenceMatcher(None, a, b).ratio()


def _extract_event_tokens(normalized_title: str) -> set[str]:
    """정규화 제목에서 일반 기관명·상임위·예산·연도·상투어를 제외한 사건 고유 핵심어를 뽑는다."""
    return extract_event_tokens(normalized_title)


def _match_event_tokens(tokens_a: set[str], tokens_b: set[str]) -> tuple[set[str], set[str]]:
    """두 사건 핵심어 집합의 정확 일치와 복합어 포함 일치를 함께 계산한다."""
    return match_event_tokens(tokens_a, tokens_b)


def _has_region_conflict(norm_a: str, norm_b: str) -> bool:
    """두 정규화 제목에 서로 겹치지 않는 시·군·타시도 지역명이 각각 명시돼 있는지 확인한다."""
    regions_a = _extract_local_conflict_regions(norm_a)
    regions_b = _extract_local_conflict_regions(norm_b)
    return bool(regions_a and regions_b and not (regions_a & regions_b))


def is_single_incident_article(title: str, summary: str = "") -> bool:
    """기사가 중대재해·추락·끼임·사망 등 단발 산업재해/사고 기사인지 판정한다.

    - 5~7일 확장 중복 확인 대상을 단발 사고 기사로 한정해, 일반 정치·예산·교섭 기사의
      후속 보도가 48시간을 넘어 오차단되지 않게 한다.
    - '지지율 추락'·'9위 추락'·'소멸우려 추락' 같은 비유 표현과 '중대재해예방 표창'·
      '산재 예방교육' 같은 예방·행사 기사는 단발 사고로 보지 않는다.
    """
    raw_title = (title or "").strip()
    if not raw_title:
        return False

    cleaned = raw_title
    for phrase in _INCIDENT_PREVENTION_PHRASES:
        cleaned = cleaned.replace(phrase, " ")

    if any(kw in cleaned for kw in _INCIDENT_DIRECT_COMPOUNDS):
        return True

    if any(kw in raw_title for kw in _INCIDENT_CEREMONY_KEYWORDS):
        return False

    if any(kw in cleaned for kw in _INCIDENT_MECHANISM_KEYWORDS) and any(
        kw in cleaned for kw in _INCIDENT_CASUALTY_KEYWORDS
    ):
        return True

    cleaned_no_law = cleaned
    for phrase in _INCIDENT_LAW_PHRASES:
        cleaned_no_law = cleaned_no_law.replace(phrase, " ")

    if any(kw in cleaned_no_law for kw in _INCIDENT_WORKPLACE_KEYWORDS) and any(
        kw in cleaned_no_law for kw in _INCIDENT_WORKPLACE_EVENT_KEYWORDS
    ):
        return True

    return False


def _extract_accident_major_milestones(title: str) -> set[str]:
    """사고 후속 기사 제목에서 실제 집행·처분된 중대한 새 국면(압수수색·특별감독·구속영장·기소)을 추출한다.

    단순 촉구·요구 성명('특별감독 촉구', '책임자 구속 처벌하라')처럼 수사·행정 집행 근거가 없는
    발언 제목은 빈 집합을 돌려준다.
    """
    raw = (title or "").strip()
    if not raw:
        return set()

    has_demand = any(kw in raw for kw in _ACCIDENT_MILESTONE_DEMAND_KEYWORDS)
    has_exec = any(kw in raw for kw in _ACCIDENT_MILESTONE_EXECUTION_KEYWORDS)
    if has_demand and not has_exec:
        return set()

    milestones: set[str] = set()
    if "압수수색" in raw:
        milestones.add("압수수색")
    if "특별감독" in raw:
        milestones.add("특별감독")
    if any(kw in raw for kw in _ACCIDENT_WARRANT_ANY_KEYWORDS):
        milestones.add("구속영장")
    if any(kw in raw for kw in _ACCIDENT_WARRANT_ISSUED_KEYWORDS):
        milestones.add("구속영장")
        milestones.add("구속영장_발부")
    if any(kw in raw for kw in _ACCIDENT_INDICTMENT_KEYWORDS):
        milestones.add("기소")
    return milestones


def is_forward_stage_progression(new_title: str, sent_title: str) -> bool:
    """이미 발송된 기사에서 새 기사로 핵심 전개 반전이 일어났는지 확인한다.

    1. 파업·심사 예고/대비 → 잠정합의·타결·파업유보·수정의결 전환
    2. 중대재해·사고 진행/구조 단계(고립·실종·매몰·구조) → 사망 확인·행정조치(사망·숨져·추락사·시신·특별감독·작업중지) 전환
    3. 단발 사고 기발송 → 압수수색·특별감독·구속영장(청구→발부 포함)·기소 등 중대한 새 국면 전환
       (양쪽이 같은 국면이거나 단순 경위 재보도·작업 중단·노사 공방은 전환으로 보지 않음)
    """
    new_text = new_title or ""
    sent_text = sent_title or ""
    new_is_res = any(kw in new_text for kw in _STAGE_RESOLUTION_KEYWORDS)
    sent_is_res = any(kw in sent_text for kw in _STAGE_RESOLUTION_KEYWORDS)
    sent_is_pre = any(kw in sent_text for kw in _STAGE_PRE_EVENT_KEYWORDS)
    if new_is_res and sent_is_pre and not sent_is_res:
        return True

    new_is_accident_outcome = has_accident_outcome_keyword(new_text)
    sent_is_accident_outcome = has_accident_outcome_keyword(sent_text)
    sent_is_accident_ongoing = has_accident_ongoing_keyword(sent_text)
    if new_is_accident_outcome and sent_is_accident_ongoing and not sent_is_accident_outcome:
        return True

    is_incident_context = (
        sent_is_accident_outcome
        or sent_is_accident_ongoing
        or is_single_incident_article(sent_text)
        or is_single_incident_article(new_text)
    )
    if is_incident_context:
        new_milestones = _extract_accident_major_milestones(new_text)
        if new_milestones:
            sent_milestones = _extract_accident_major_milestones(sent_text)
            if new_milestones - sent_milestones:
                return True

    return False


_is_forward_stage_progression = is_forward_stage_progression


def _extract_stale_subject_tokens(canonical_text: str) -> set[str]:
    """구식 예고 기사 판정용 사건 주체 핵심어를 추출한다(예: 철도노조·철도노사 → '철도')."""
    base_tokens = extract_event_tokens(canonical_text)
    subjects: set[str] = set()
    for token in base_tokens:
        if token in _STALE_STAGE_STOPWORDS or _DATE_OR_NUM_TOKEN_RE.match(token):
            continue
        subjects.add(token)
        # 노조·노사·노동조합 등 접미사를 벗겨 같은 주체('철도노조' ↔ '철도노사')를 연결한다
        for suffix in _ACTOR_SUFFIXES:
            if token.endswith(suffix) and len(token) > len(suffix) + 1:
                stem = token[: -len(suffix)]
                if stem not in _STALE_STAGE_STOPWORDS:
                    subjects.add(stem)
                for prefix in _ACTOR_PREFIXES:
                    if stem.startswith(prefix) and len(stem) > len(prefix) + 1:
                        inner = stem[len(prefix):]
                        if inner not in _STALE_STAGE_STOPWORDS:
                            subjects.add(inner)
                break
    return subjects


def _is_stale_pre_event_of_resolved(
    title: str,
    sent_title: str,
    norm_a: str,
    norm_b: str,
    canon_a: str,
    canon_b: str,
    summary: str = "",
    sent_ai_summary: str = "",
) -> bool:
    """이미 종료·확정된 사안(잠정 합의·타결·파업 유보·종료·해제)의 구식 예고·대비 기사인지 판정한다.

    - 반대 방향(예고 → 타결)은 통과시키고, 이미 타결·유보·종료된 뒤 뒤늦게 들어온
      같은 주제의 예고·비상수송·대비 기사만 중복으로 차단한다.
    - 서로 다른 노조·주체(예: 철도노사 타결 vs 화물연대 총파업 예고)는 주체 핵심어가
      겹치지 않으므로 오차단하지 않는다.
    """
    raw_new_title = title or ""
    raw_sent_title = sent_title or ""
    new_combined = f"{raw_new_title} {summary or ''}"
    sent_combined = f"{raw_sent_title} {sent_ai_summary or ''}"

    # 새 기사 제목 자체가 결과·해결 단계이면 구식 예고 기사가 아니다
    if any(kw in raw_new_title for kw in (*_STALE_LABOR_RESOLVED_KEYWORDS, *_STAGE_RESOLUTION_KEYWORDS)):
        return False

    sent_labor_resolved = any(kw in raw_sent_title for kw in _STALE_LABOR_RESOLVED_KEYWORDS)
    sent_general_resolved = any(kw in raw_sent_title for kw in _STALE_GENERAL_RESOLVED_KEYWORDS)
    if not (sent_labor_resolved or sent_general_resolved):
        return False

    if not any(kw in new_combined for kw in _STALE_PRE_EVENT_KEYWORDS):
        return False

    # 이미 발송된 종료 기사가 특정 시군 한정이면, 해당 시군과 무관한 광역·전국 예고 기사는 차단하지 않는다
    regions_a = _extract_local_conflict_regions(norm_a)
    regions_b = _extract_local_conflict_regions(norm_b)
    if regions_b and not (regions_a & regions_b):
        return False

    subjects_a = _extract_stale_subject_tokens(canon_a)
    subjects_b = _extract_stale_subject_tokens(canon_b)
    if not subjects_a or not subjects_b:
        return False

    exact_subj, matched_subj = match_event_tokens(subjects_a, subjects_b)
    if not matched_subj:
        return False

    # 1. 노동·파업 타결/유보/철회/종료 기사 vs 같은 주체의 파업 예고·비상수송·대비 기사
    if sent_labor_resolved:
        return True

    # 2. 일반 종료·해제 기사는 양쪽 모두 '파업'이 명시되거나 고유 주체 핵심어 2개 이상이 겹칠 때만 차단
    both_strike = ("파업" in new_combined) and ("파업" in sent_combined)
    if both_strike or len(exact_subj) >= 2:
        return True

    return False


def _has_cross_run_stance_shift(new_title: str, sent_title: str) -> bool:
    """새 기사가 기발송 기사 대비 입장 선회 또는 정반대 논조(환영→재검토·반대 등)인지 판정한다."""
    new_text = new_title or ""
    sent_text = sent_title or ""
    new_has_shift = any(kw in new_text for kw in _CROSS_RUN_STANCE_SHIFT_KEYWORDS)
    sent_has_shift = any(kw in sent_text for kw in _CROSS_RUN_STANCE_SHIFT_KEYWORDS)
    if new_has_shift and not sent_has_shift:
        return True

    new_sup = any(kw in new_text for kw in _CROSS_RUN_SUPPORT_KEYWORDS)
    new_opp = any(kw in new_text for kw in _CROSS_RUN_OPPOSE_KEYWORDS)
    sent_sup = any(kw in sent_text for kw in _CROSS_RUN_SUPPORT_KEYWORDS)
    sent_opp = any(kw in sent_text for kw in _CROSS_RUN_OPPOSE_KEYWORDS)
    return (
        (new_sup and not new_opp and sent_opp and not sent_sup)
        or (sent_sup and not sent_opp and new_opp and not new_sup)
    )


def _extract_cross_run_actors(canonical_text: str) -> set[str]:
    """정규화 제목에서 대형 현안의 발언·행동 주체(노조·정당·행정·의회 등) 집합을 추출한다."""
    actors: set[str] = set()
    for group_name, keywords in _CROSS_RUN_ALL_ACTOR_GROUPS.items():
        if any(kw in canonical_text for kw in keywords):
            actors.add(group_name)
    if _MAYOR_ACTOR_RE.search(canonical_text):
        actors.add("시장")
    if (
        "도의회" not in actors
        and "시의회" not in actors
        and _NATIONAL_LAWMAKER_RE.search(canonical_text)
    ):
        actors.add("국회의원")
    return actors


def _shares_single_concrete_event(canon_new: str, canon_sent: str) -> bool:
    """두 제목이 착공식·협약식·사고 등 같은 단일 행사·현장 사건을 함께 가리키는지 확인한다."""
    if _SINGLE_EVENT_CEREMONY_RE.search(canon_new) and _SINGLE_EVENT_CEREMONY_RE.search(canon_sent):
        return True
    return any(kw in canon_new and kw in canon_sent for kw in _SINGLE_EVENT_KEYWORDS)


def _has_cross_run_actor_shift(
    new_title: str,
    canon_new: str,
    canon_sent: str,
    best_sim: float,
    exact_shared_count: int,
) -> bool:
    """저유사도·소수 핵심어 겹침(Rule 5·6) 단계에서 대형 현안의 주체가 바뀐 입장·반발 후속 기사인지 보수적으로 판정한다.

    중복 재보도 누락을 막기 위한 제한 조건:
    1. 이미 높은 제목 유사도(0.62+)나 3개 이상 정확 핵심어 일치(Rule 1~4)에 해당하는 사건은 보호하지 않는다.
    2. 착공식·협약식·사고 등 단일 행사·현장 키워드를 양쪽이 공유하면 인물이 달라도 같은 사건으로 본다.
    3. 새 기사 제목에 성명·반대·재검토·촉구·1인 시위 등 명시적 입장·행동 표현이 있어야 한다.
    4. '민주노총'·'한국노총'·'노조'·'노동계'는 같은 노동 진영('노동계')으로 묶어 다른 주체로 보지 않는다.
    """
    if best_sim >= CROSS_RUN_SIMILARITY_MIN:
        return False
    if exact_shared_count > _ACTOR_SHIFT_MAX_EXACT_SHARED:
        return False
    if _shares_single_concrete_event(canon_new, canon_sent):
        return False
    if not any(kw in (new_title or "") for kw in _ACTOR_FOLLOWUP_ACTION_KEYWORDS):
        return False

    actors_new = _extract_cross_run_actors(canon_new)
    actors_sent = _extract_cross_run_actors(canon_sent)
    if not actors_new:
        return False

    if actors_sent and not (actors_new & actors_sent):
        return True

    new_stmt_actors = actors_new & set(_CROSS_RUN_STATEMENT_ACTOR_GROUPS)
    if new_stmt_actors and not (new_stmt_actors & actors_sent):
        return True

    return False


def _matches_same_actor_announcement(
    new_title: str,
    sent_title: str,
    norm_a: str,
    norm_b: str,
    canon_a: str,
    canon_b: str,
    regions_a: set[str],
    regions_b: set[str],
    exact_shared: set[str],
    best_sim: float,
) -> bool:
    """같은 기관·주체가 같은 사안에 대해 낸 규탄·입장 발표(성명서↔결의안 등) 중복을 판정한다.

    - 양쪽 모두 명시적 발표 형식(성명서·결의안·건의안·입장문·호소문 등)과 동일한 주체(도의회·시의회·정당·노동계 등)를 공유해야 한다.
    - 단순 일반어·기관명/법안명/시설명 단독 일치는 제외하고, 6자 이상 고유 사안 복합명사 일치와
      최소 유사도(0.35+)를 함께 만족할 때만 중복으로 본다.
    """
    if best_sim < _SAME_ACTOR_ANNOUNCEMENT_MIN_SIM:
        return False
    if _is_editorial_title(new_title) != _is_editorial_title(sent_title):
        return False
    if not any(kw in (new_title or "") for kw in _ANNOUNCEMENT_FORM_KEYWORDS):
        return False
    if not any(kw in (sent_title or "") for kw in _ANNOUNCEMENT_FORM_KEYWORDS):
        return False

    actors_a = _extract_cross_run_actors(canon_a)
    actors_b = _extract_cross_run_actors(canon_b)
    if not (actors_a & actors_b):
        return False

    same_local_region = bool(regions_a & regions_b)
    same_scope = same_local_region or (not regions_a and not regions_b)
    both_provincial = _is_gyeongnam_provincial_title(norm_a) and _is_gyeongnam_provincial_title(norm_b)
    if not (same_scope or both_provincial):
        return False

    return any(_is_specific_event_compound(token) for token in exact_shared)


def is_duplicate_of_sent_title(
    title: str,
    sent_title: str,
    summary: str = "",
    sent_ai_summary: str = "",
) -> bool:
    """신규 기사가 최근 발송된 기사와 명백한 중복 사건인지 판정한다.

    - 끝의 `- 매체명`·`| 매체명` 및 앞의 `[속보]`·`[단독]` 말머리를 제거하고 언론 한자 약어(`銀`→`은행` 등)를 푼 정규화 제목으로 비교한다.
    - 숫자/금액 표기·동의어·띄어쓰기 차이 복합어(비상수송대책 상황실 vs 비상수송대책상황실 등)를 통일해 비교한다.
    - 양쪽 제목에 서로 다른 시·군·타시도 지역명이 명시돼 있으면(예: 양산시의회 vs 진주시의회)
      제목 구조가 비슷해도 절대 중복으로 보지 않는다.
    - 글자 순서 유사도뿐 아니라 어순 무관 유사도(정렬 비교), 공백 제거 유사도, 한국어 조사 제거 기반
      사건 고유 핵심어 겹침을 함께 확인해 조사·어순·띄어쓰기가 바뀐 같은 사건 재발송도 걸러낸다.
    - 제목만으로 잡히지 않더라도 신규 기사 summary와 기발송 기사 ai_summary의 앞부분 고유 사실 핵심어·금액이
      강하게 겹치고 지역 충돌·전개 반전이 없으면 중복으로 판정한다.
    """
    norm_a = normalize_title_for_comparison(title)
    norm_b = normalize_title_for_comparison(sent_title)
    if not norm_a or not norm_b:
        return False

    # 정의당 경남도당(지역위) 성명·논평 기사는 타 기관·타 정당·타 시도당의 기발송 기사와
    # 현안 단어(예: 경남은행·합병·중단)가 겹치더라도 48시간 중복으로 삭제하지 않는다.
    # (양쪽 모두 정의당 경남도당(지역위) 기사인 동일 성명 재보도는 기존대로 중복 판정)
    if is_gyeongnam_justice_party_text(title, summary) != is_gyeongnam_justice_party_text(
        sent_title, sent_ai_summary
    ):
        return False

    if _has_region_conflict(norm_a, norm_b):
        return False

    # 전개 반전 보호(예고·대비 기발송 → 잠정합의·타결·파업유보 신규)는 중복으로 막지 않는다.
    if _is_forward_stage_progression(title, sent_title):
        return False

    canon_a = canonicalize_title_for_matching(norm_a)
    canon_b = canonicalize_title_for_matching(norm_b)

    # 반대로 종료·확정 단계가 이미 발송된 뒤 같은 주제의 구식 예고·대비 기사가 오면 중복 차단한다.
    if _is_stale_pre_event_of_resolved(
        title,
        sent_title,
        norm_a,
        norm_b,
        canon_a,
        canon_b,
        summary=summary,
        sent_ai_summary=sent_ai_summary,
    ):
        return True

    if _has_stage_conflict(title, sent_title):
        return False

    # 대형 현안에서 환영→재검토·반대 등 입장 선회·정반대 논조 후속 기사는 중복으로 삭제하지 않는다.
    if _has_cross_run_stance_shift(title, sent_title):
        return False

    sim = _title_similarity(canon_a, canon_b)
    sorted_a = " ".join(sorted(canon_a.split()))
    sorted_b = " ".join(sorted(canon_b.split()))
    sort_sim = _title_similarity(sorted_a, sorted_b)
    compact_sim = _title_similarity(canon_a.replace(" ", ""), canon_b.replace(" ", ""))
    best_sim = max(sim, sort_sim, compact_sim)

    tokens_a = _extract_event_tokens(canon_a)
    tokens_b = _extract_event_tokens(canon_b)
    if not tokens_a or not tokens_b:
        return matches_by_body_facts(title, summary, sent_title, sent_ai_summary)

    exact_shared, matched_shared = _match_event_tokens(tokens_a, tokens_b)
    spacing_shared = find_spacing_matched_compounds(canon_a, canon_b, tokens_a, tokens_b)
    exact_shared = exact_shared | spacing_shared
    matched_shared = matched_shared | spacing_shared

    regions_a = _extract_local_conflict_regions(norm_a)
    regions_b = _extract_local_conflict_regions(norm_b)
    same_local_region = bool(regions_a & regions_b)
    same_scope = same_local_region or (not regions_a and not regions_b)

    # 1. 기존 글자 순서 유사도 기준 (0.80 / 0.70 / 0.62) + 공백 제거 유사도 보완
    if max(sim, compact_sim) >= CROSS_RUN_SIMILARITY_HIGH and len(exact_shared) >= CROSS_RUN_MIN_SHARED_HIGH:
        return True
    if max(sim, compact_sim) >= CROSS_RUN_SIMILARITY_MEDIUM and len(exact_shared) >= CROSS_RUN_MIN_SHARED_MEDIUM:
        return True
    if max(sim, compact_sim) >= CROSS_RUN_SIMILARITY_MIN:
        if len(exact_shared) >= CROSS_RUN_MIN_SHARED_STRICT:
            return True
        if len(exact_shared) >= CROSS_RUN_MIN_SHARED_MEDIUM and same_scope:
            return True

    # 2. 어순 차이 보완: 단어 정렬 유사도가 높고 사건 핵심어가 충분히 일치할 때
    if sort_sim >= CROSS_RUN_SORTED_SIMILARITY_MIN:
        if len(matched_shared) >= CROSS_RUN_MIN_SHARED_STRICT:
            return True
        if len(matched_shared) >= CROSS_RUN_MIN_SHARED_MEDIUM and same_scope:
            return True

    min_tokens = min(len(tokens_a), len(tokens_b))
    overlap_ratio = len(matched_shared) / min_tokens

    # 3. 같은 시·군 지역명 명시 + 중간 유사도(0.48+) + 사건 핵심어 겹침
    #    예: 창원특례시 핵심 철도사업 3건 반영 / 진주시 조직개편안 부결 / 거제 캠핑장 SUV 3명
    if same_local_region and best_sim >= CROSS_RUN_LOCAL_SIMILARITY_MIN:
        if len(matched_shared) >= CROSS_RUN_MIN_SHARED_STRICT:
            return True
        if len(exact_shared) >= CROSS_RUN_MIN_SHARED_MEDIUM and overlap_ratio >= CROSS_RUN_LOCAL_MIN_OVERLAP:
            return True

    # 4. 지역 충돌 없음 + 정확 사건 핵심어 3개 이상 & 겹침 비율 50% 이상 & 유사도 0.45+
    #    (사설·칼럼과 일반 취재·성명 간 저유사도 오삭제를 막기 위해 사설 여부 일치 확인)
    if (
        len(exact_shared) >= CROSS_RUN_MIN_SHARED_STRICT
        and overlap_ratio >= CROSS_RUN_TOKEN_MIN_OVERLAP
        and best_sim >= CROSS_RUN_TOKEN_SIMILARITY_MIN
        and _is_editorial_title(title) == _is_editorial_title(sent_title)
    ):
        return True

    # 저유사도 2단어 겹침(Rule 5)·본문 사실 겹침(Rule 6)에서만
    # 대형 현안의 주체가 바뀐 입장·반발 후속 기사(예: 민주노총 성명, 민주당 경남도당 재검토)를 보호한다.
    if _has_cross_run_actor_shift(title, canon_a, canon_b, best_sim, len(exact_shared)):
        return False

    # 5. 저유사도(0.15+)에서도 지역 충돌·범위 불일치·사설 혼동 없이 고유 사건 핵심어가 충분히 일치할 때
    #    48시간 사전 삭제는 같은 회차 묶기보다 보수적(strict=True)으로 판정해 과다 삭제를 막는다.
    if _matches_by_event_tokens(
        title,
        sent_title,
        norm_a,
        norm_b,
        regions_a,
        regions_b,
        exact_shared,
        matched_shared,
        best_sim,
        strict=True,
    ):
        return True

    # 5-b. 같은 기관·주체의 같은 사안 규탄·입장 발표(성명서↔결의안 등) 보강 매칭
    if _matches_same_actor_announcement(
        title,
        sent_title,
        norm_a,
        norm_b,
        canon_a,
        canon_b,
        regions_a,
        regions_b,
        exact_shared,
        best_sim,
    ):
        return True

    # 6. 본문/AI 요약 앞부분 고유 사실 핵심어·금액 겹침 확인
    if matches_by_body_facts(title, summary, sent_title, sent_ai_summary):
        return True

    return False


def _is_sent_text_article_summary(sent_ai_summary: str) -> bool:
    """기발송 기사의 AI 요약이 본문 없는 영상·미확인 안내 문구가 아닌 실제 글 기사 요약인지 확인한다."""
    cleaned = (sent_ai_summary or "").strip()
    if len(cleaned) < BODY_FACT_MIN_BODY_CHARS:
        return False
    if cleaned in (VIDEO_CONTENT_SUMMARY, LOW_CONTENT_SUMMARY):
        return False
    return not cleaned.startswith("🎬")


def _extract_video_match_tokens(canonical_text: str) -> set[str]:
    """영상 제목·기발송 글 요약 비교용 핵심 토큰을 추출한다 (정당·주체·주제어 보존, 어미·조사 정규화)."""
    tokens: set[str] = set()
    for word in canonical_text.split():
        if len(word) < 2:
            continue
        stemmed = _strip_korean_particle(word)
        if len(stemmed) >= 4:
            trimmed = _VIDEO_VERB_SUFFIX_RE.sub("", stemmed)
            if len(trimmed) >= 2:
                stemmed = trimmed
        if len(stemmed) < 2 or _DATE_OR_NUM_TOKEN_RE.match(stemmed):
            continue
        tokens.add(stemmed)
    return tokens


def is_no_body_video_duplicate_of_sent_text(
    article: Article,
    sent_title: str,
    sent_ai_summary: str = "",
) -> bool:
    """본문 없는 영상 링크가 최근 48시간 내 이미 발송된 글 기사와 같은 사안인지 판정한다.

    - 대상은 본문이 없는 영상 링크(_is_no_body_video_article=True)로 한정한다.
      (KBS경남처럼 80자 이상 방송 원고가 확보된 영상 기사나 일반 글 기사는 제외하지 않는다.)
    - 비교 대상 기발송 기사도 본문 기반 글 기사(_is_sent_text_article_summary=True)일 때만 동작한다.
    - [핫라인] 같은 방송·코너 머리말을 제거하고 복합 제목('···'·'…' 등)의 절 단위로도 비교하되,
      지역 충돌·전개 반전·입장 선회·주체 충돌이 있으면 절대 중복으로 제외하지 않는다.
    - 처음 나온 소식의 영상 링크가 빠지지 않도록 기발송 글 기사의 제목과 핵심 주제 연결고리가
      실제로 확인될 때만 중복으로 판정한다.
    """
    if not _is_no_body_video_article(article):
        return False
    if not _is_sent_text_article_summary(sent_ai_summary):
        return False

    norm_vid = normalize_title_for_comparison(article.title)
    norm_sent = normalize_title_for_comparison(sent_title)
    if not norm_vid or not norm_sent:
        return False

    if is_gyeongnam_justice_party_article(article) != is_gyeongnam_justice_party_text(
        sent_title, sent_ai_summary
    ):
        return False

    if _has_region_conflict(norm_vid, norm_sent):
        return False
    if _is_forward_stage_progression(article.title, sent_title):
        return False
    if _has_stage_conflict(article.title, sent_title):
        return False
    if _has_cross_run_stance_shift(article.title, sent_title):
        return False

    canon_sent = canonicalize_title_for_matching(norm_sent)
    canon_sent_body = _normalize_body_for_fact_matching(sent_ai_summary)
    sent_combined = f"{canon_sent} {canon_sent_body}".strip()
    sent_title_tokens = _extract_video_match_tokens(canon_sent)
    sent_all_tokens = _extract_video_match_tokens(sent_combined)
    sent_actors = _extract_cross_run_actors(canon_sent)
    sent_regions = _extract_local_conflict_regions(norm_sent)
    vid_sum_tokens = _extract_video_match_tokens(
        _normalize_body_for_fact_matching(article.summary or "")
    )

    # 전체 제목과 복합 방송 제목의 각 절(예: '[핫라인] A···B' → A, B)을 순서대로 검사
    candidate_segments: list[str] = [article.title]
    for clause in split_broadcast_title_clauses(article.title):
        if clause != article.title and clause not in candidate_segments:
            candidate_segments.append(clause)

    for segment in candidate_segments:
        seg_norm = normalize_title_for_comparison(segment)
        if not seg_norm:
            continue
        if _has_region_conflict(seg_norm, norm_sent):
            continue

        seg_canon = canonicalize_title_for_matching(seg_norm)
        seg_actors = _extract_cross_run_actors(seg_canon)
        # 절 자체의 명시적 주체가 기발송 기사 주체와 완전히 다르면 별개 사안으로 건너뛴다
        if seg_actors and sent_actors and not (seg_actors & sent_actors):
            continue

        if segment != article.title and is_duplicate_of_sent_title(
            segment,
            sent_title,
            summary=article.summary or "",
            sent_ai_summary=sent_ai_summary,
        ):
            return True

        seg_tokens = _extract_video_match_tokens(seg_canon)
        if len(seg_tokens) < _VIDEO_MIN_CLAUSE_TOKENS:
            continue

        _, matched_all = match_event_tokens(seg_tokens, sent_all_tokens)
        _, matched_title = match_event_tokens(seg_tokens, sent_title_tokens)
        _, combined_matched = match_event_tokens(seg_tokens | vid_sum_tokens, sent_all_tokens)

        topic_matched_all = {
            t for t in matched_all
            if t not in _GENERIC_TITLE_WORDS and t not in _BROAD_BODY_WORDS
        }
        topic_matched_title = {
            t for t in matched_title
            if t not in _GENERIC_TITLE_WORDS and t not in _BROAD_BODY_WORDS
        }
        combined_topic = {
            t for t in combined_matched
            if t not in _GENERIC_TITLE_WORDS and t not in _BROAD_BODY_WORDS
        }

        has_specific_anchor = any(len(t) >= _VIDEO_MIN_ANCHOR_LENGTH for t in combined_topic)
        has_title_bridge = bool(topic_matched_title) or _has_title_topic_bridge(seg_canon, canon_sent)
        if not (has_specific_anchor and has_title_bridge):
            continue

        shared_actor = bool(seg_actors & sent_actors)
        seg_regions = _extract_local_conflict_regions(seg_norm)
        same_local = bool(seg_regions & sent_regions)

        # 1. 같은 주체(예: 정의당) 또는 같은 시군(예: 함양) + 핵심 주제어 2개 이상 일치
        if (shared_actor or same_local) and len(combined_topic) >= _VIDEO_MIN_TOPIC_MATCHES:
            return True

        # 2. 절 핵심 토큰의 60% 이상이 기발송 글 기사에 포함되고 제목·본문 주제어가 2개 이상 일치
        coverage = len(matched_all) / len(seg_tokens)
        if (
            coverage >= _VIDEO_MIN_COVERAGE_RATIO
            and len(topic_matched_all) >= _VIDEO_MIN_TOPIC_MATCHES
            and bool(topic_matched_title)
        ):
            return True

    return False


@lru_cache(maxsize=1)
def _get_default_source_sets() -> tuple[frozenset[str], frozenset[str]]:
    """feeds.yaml·scrape.yaml에서 기본 신뢰 매체 집합과 경남 지역 신뢰 매체 집합을 1회 로드한다."""
    trusted: set[str] = set()
    gn_sources: set[str] = set()
    national_sources: set[str] = set()
    try:
        for feed in load_feeds():
            name = feed.get("name")
            if not name or feed.get("trusted", True) is False:
                continue
            trusted.add(str(name))
            if feed.get("scope") == "gyeongnam":
                gn_sources.add(str(name))
            elif feed.get("scope") == "national":
                national_sources.add(str(name))
    except Exception as e:
        logger.warning(f"기본 신뢰 피드 목록 로드 실패: {e}")

    try:
        from src.scrape import load_scrape_config

        for src_cfg in load_scrape_config():
            name = src_cfg.get("name")
            if not name:
                continue
            trusted.add(str(name))
            if src_cfg.get("scope") == "gyeongnam":
                gn_sources.add(str(name))
            elif src_cfg.get("scope") == "national":
                national_sources.add(str(name))
    except Exception as e:
        logger.warning(f"스크래핑 매체 목록 로드 실패: {e}")

    return frozenset(trusted), frozenset(gn_sources - national_sources)


def _is_google_aggregator_article(article: Article) -> bool:
    """구글 뉴스·구글 알리미 중계 기사인지 확인한다."""
    source = article.source or ""
    return (
        source.startswith(("구글알리미", "구글뉴스"))
        or _is_google_redirect_url(article.url)
        or is_google_news_article_url(article.url)
    )


def _same_batch_keep_priority(
    article: Article,
    trusted_sources: Optional[set[str]] = None,
) -> tuple[int, int, int, int, int]:
    """동일 회차 유사 제목 중복 시 보존할 기사 우선순위 키 (높을수록 우선).

    1. 본문 충실도 등급: 충분한 일반 매체 본문(2) > 짧은 구글알리미(1) > 본문 부족·미해석 구글뉴스(0)
    2. 신뢰 매체 여부 (trusted_sources 포함)
    3. 경남 지역 신뢰 매체 여부 (경남신문·경남도민일보·경남일보·시군 지역지 등)
    4. 직접 원매체 여부 (구글뉴스·구글알리미 중계 제외)
    5. 실제 확보된 요약/본문 길이
    """
    default_trusted, gyeongnam_trusted = _get_default_source_sets()
    effective_trusted = trusted_sources if trusted_sources is not None else default_trusted
    is_direct = 0 if _is_google_aggregator_article(article) else 1
    is_trusted = 1 if article.source in effective_trusted else 0
    is_gyeongnam_regional = 1 if article.source in gyeongnam_trusted else 0
    summary_len = len((article.summary or "").strip())
    return (
        _content_quality_tier(article),
        is_trusted,
        is_gyeongnam_regional,
        is_direct,
        summary_len,
    )


def deduplicate_similar(
    articles: list[Article],
    recent_titles: Optional[list[str]] = None,
    recent_articles: Optional[list[tuple[str, str]]] = None,
    recent_incident_articles: Optional[list[tuple[str, str]]] = None,
    trusted_sources: Optional[set[str]] = None,
) -> list[Article]:
    """제목 유사도·본문 핵심어 기반 중복 제거 (최근 발송 기사 대비 + 동일 회차 내)

    1. recent_articles(또는 recent_titles)가 전달되면 최근 48시간 이내 이미 발송된 기사와
       명백히 같은 사건의 재발송 후보를 먼저 제외한다.
    2. recent_incident_articles가 전달되면 중대재해·추락·끼임·사망 등 단발 산업재해/사고
       기사에 한해 최근 5~7일 내 이미 발송된 정기 브리핑·속보 기록과 추가 비교해 지연 재보도를
       차단한다 (진행/구조→사망, 압수수색·특별감독·구속영장·기소 등 새 국면 전환은 통과).
    3. 남은 기사들 중 동일 회차 안에서 제목이 매우 유사한 중복 쌍이 나오면
       무조건 먼저 나온 기사만 남기지 않고, 본문 충실도·신뢰 매체·경남 지역지 여부·본문 길이를
       비교해 더 나은 기사를 우선 보존한다.

    Args:
        articles: 기사 리스트
        recent_titles: 최근 발송 완료된 기사 제목 목록 (선택, 하위 호환)
        recent_articles: 최근 발송 완료된 기사의 (제목, AI 요약) 튜플 목록 (선택)
        recent_incident_articles: 최근 5~7일 발송된 정기 브리핑·속보의 (제목, AI 요약) 목록 (선택)
        trusted_sources: 신뢰 매체 이름 집합 (선택, 미지정 시 설정 파일 기본값 사용)

    Returns:
        유사 중복 제거된 리스트
    """
    if not articles:
        return []

    sent_entries: list[tuple[str, str]] = []
    if recent_articles:
        sent_entries.extend(recent_articles)
    if recent_titles:
        sent_entries.extend((t, "") for t in recent_titles)

    incident_entries: list[tuple[str, str]] = list(recent_incident_articles or [])

    candidates = articles
    if sent_entries or incident_entries:
        filtered: list[Article] = []
        incident_removed = 0
        for article in articles:
            matched_duplicate = any(
                is_duplicate_of_sent_title(
                    article.title,
                    sent_title,
                    summary=article.summary or "",
                    sent_ai_summary=sent_summary,
                )
                for sent_title, sent_summary in sent_entries
            )
            if not matched_duplicate and sent_entries:
                matched_duplicate = any(
                    is_no_body_video_duplicate_of_sent_text(
                        article,
                        sent_title,
                        sent_ai_summary=sent_summary,
                    )
                    for sent_title, sent_summary in sent_entries
                )
                if matched_duplicate:
                    logger.debug(
                        f"기발송 글 기사와 중복되는 본문 없는 영상 제외: {article.title[:45]}"
                    )
            elif matched_duplicate:
                logger.debug(f"최근 발송 기사와 유사 중복 제외: {article.title[:45]}")

            if (
                not matched_duplicate
                and incident_entries
                and is_single_incident_article(article.title, article.summary or "")
            ):
                matched_duplicate = any(
                    is_duplicate_of_sent_title(
                        article.title,
                        sent_title,
                        summary=article.summary or "",
                        sent_ai_summary=sent_summary,
                    )
                    for sent_title, sent_summary in incident_entries
                )
                if not matched_duplicate:
                    matched_duplicate = any(
                        is_no_body_video_duplicate_of_sent_text(
                            article,
                            sent_title,
                            sent_ai_summary=sent_summary,
                        )
                        for sent_title, sent_summary in incident_entries
                    )
                if matched_duplicate:
                    incident_removed += 1
                    logger.debug(
                        f"단발 사고 확장 기간 기발송 중복 제외: {article.title[:45]}"
                    )

            if matched_duplicate:
                continue
            filtered.append(article)
        cross_removed = len(articles) - len(filtered)
        if cross_removed > 0:
            incident_note = f" (단발 사고 확장 기간 {incident_removed}건 포함)" if incident_removed else ""
            logger.info(f"최근 발송 기사 유사 중복 {cross_removed}건 제거{incident_note}")
        candidates = filtered

    unique: list[Article] = []
    kept_norms: list[tuple[str, str, str, bool]] = []

    for article in candidates:
        norm_title = normalize_title_for_comparison(article.title)
        canon_title = canonicalize_title_for_matching(norm_title)
        article_is_gn_jp = is_gyeongnam_justice_party_article(article)
        matched_idx: Optional[int] = None
        for idx, (kept_norm, kept_canon, kept_raw_title, kept_is_gn_jp) in enumerate(kept_norms):
            # 정의당 경남도당(지역위) 성명 기사와 타 기관 기사는 제목이 유사해도 동일 회차 중복으로 삭제하지 않는다
            if article_is_gn_jp != kept_is_gn_jp:
                continue
            if _has_region_conflict(norm_title, kept_norm):
                continue
            if _has_stage_conflict(article.title, kept_raw_title):
                continue
            sim = max(
                _title_similarity(norm_title, kept_norm),
                _title_similarity(canon_title.replace(" ", ""), kept_canon.replace(" ", "")),
            )
            if sim >= TITLE_SIMILARITY_THRESHOLD:
                matched_idx = idx
                break

        if matched_idx is None:
            unique.append(article)
            kept_norms.append((norm_title, canon_title, article.title, article_is_gn_jp))
        else:
            existing = unique[matched_idx]
            if _same_batch_keep_priority(article, trusted_sources) > _same_batch_keep_priority(
                existing, trusted_sources
            ):
                logger.debug(
                    f"동일 회차 중복 우선 보존 교체: [{existing.source}({len((existing.summary or '').strip())}자)] "
                    f"→ [{article.source}({len((article.summary or '').strip())}자)] {article.title[:40]}"
                )
                unique[matched_idx] = article
                kept_norms[matched_idx] = (norm_title, canon_title, article.title, article_is_gn_jp)

    removed = len(candidates) - len(unique)
    if removed > 0:
        logger.info(f"유사 제목 중복 {removed}건 제거")

    return unique
