"""
중복 제거 모듈

URL 해시 기반 DB 중복 체크 + 제목 유사도 기반 중복 제거(동일 회차 및 최근 48시간 발송 기사 비교)를 수행한다.
"""

from difflib import SequenceMatcher
import re
from typing import Optional

from loguru import logger

from src.collect import Article
from src.section_builder import (
    _extract_local_conflict_regions,
    _extract_specific_tokens,
    normalize_title_for_comparison,
)
from src.storage import Storage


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

# 회차 간 비교 시 사건 고유 핵심어에서 추가 제외할 의회 상임위·예산·연도·상투어 등 일반어
# 예: "경남도의회 문화복지위 2027년도 보건의료국 예산안 심사" vs
#     "경남도의회 교육위원회 2027년 교육청 본예산 심사 돌입" 오탐 방지
_CROSS_RUN_EXTRA_GENERIC_WORDS = frozenset({
    "교육", "학교", "학생", "국비", "사업", "추경", "본예산", "예산", "예산안",
    "위원회", "교육위", "교육위원회", "문화복지위", "문화복지위원회",
    "경제환경위", "경제환경위원회", "기획행정위", "기획행정위원회",
    "농해양수산위", "건설소방위", "예결특위", "상임위", "특별위원회",
    "내년도", "올해", "내년", "오늘", "어제", "전년",
    "1년", "2년", "3년", "4년", "5년", "10년",
    "제1회", "제2회", "제3회", "제4회",
    "국회", "정부", "도청", "시청", "군청", "경찰", "경찰청", "경남경찰", "경남경찰청",
    "노동부", "고용노동부",
    "경남도의원", "창원시의원", "양산시의원", "김해시의원", "진주시의원", "거제시의원",
    "의원", "시장", "지사", "대통령", "장관", "대표", "회장", "원장", "청장", "교육감",
    "유감", "깊은", "발생", "방문", "진행", "개최", "선정",
    "비판", "촉구", "반발", "논란", "입장", "주장", "지적", "강조", "기대", "전망",
    "개선", "대책", "대응", "지원", "확대", "강화", "현안", "논의", "점검", "확인",
    "관련", "대상", "위해", "통해", "따라", "함께", "가운데", "대한", "위한",
    "기자", "언론", "매체", "보도", "속보", "단독", "사설", "칼럼",
})
_YEAR_TOKEN_RE = re.compile(r"^\d{4}년?도?$")
_PURE_NUMBER_RE = re.compile(r"^\d+$")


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
    tokens = _extract_specific_tokens(normalized_title)
    return {
        token
        for token in tokens
        if token not in _CROSS_RUN_EXTRA_GENERIC_WORDS
        and not _YEAR_TOKEN_RE.match(token)
        and not _PURE_NUMBER_RE.match(token)
    }


def _match_event_tokens(tokens_a: set[str], tokens_b: set[str]) -> tuple[set[str], set[str]]:
    """두 사건 핵심어 집합의 정확 일치와 복합어 포함 일치를 함께 계산한다.

    예: '철도' ↔ '철도사업', '인종' ↔ '인종혐오'처럼 한쪽 핵심어가 다른 쪽 복합어의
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
            shorter, longer = (token_a, token_b) if len(token_a) <= len(token_b) else (token_b, token_a)
            if len(shorter) >= 2 and len(longer) >= len(shorter) + 1:
                if longer.startswith(shorter) or (len(shorter) >= 3 and shorter in longer):
                    matched.add(shorter)
                    used_b.add(token_b)
                    break

    return exact, matched


def _has_region_conflict(norm_a: str, norm_b: str) -> bool:
    """두 정규화 제목에 서로 겹치지 않는 시·군·타시도 지역명이 각각 명시돼 있는지 확인한다."""
    regions_a = _extract_local_conflict_regions(norm_a)
    regions_b = _extract_local_conflict_regions(norm_b)
    return bool(regions_a and regions_b and not (regions_a & regions_b))


def is_duplicate_of_sent_title(title: str, sent_title: str) -> bool:
    """신규 기사 제목이 최근 발송된 기사 제목과 명백한 중복 사건인지 판정한다.

    - 끝의 `- 매체명`·`| 매체명` 및 앞의 `[속보]`·`[단독]` 말머리를 제거한 정규화 제목으로 비교한다.
    - 양쪽 제목에 서로 다른 시·군·타시도 지역명이 명시돼 있으면(예: 양산시의회 vs 진주시의회)
      제목 구조가 비슷해도 절대 중복으로 보지 않는다.
    - 글자 순서 유사도뿐 아니라 어순 무관 유사도(정렬 비교)와 한국어 조사 제거 기반
      사건 고유 핵심어 겹침을 함께 확인해 조사·어순이 바뀐 같은 사건 재발송도 걸러낸다.
    """
    norm_a = normalize_title_for_comparison(title)
    norm_b = normalize_title_for_comparison(sent_title)
    if not norm_a or not norm_b:
        return False

    if _has_region_conflict(norm_a, norm_b):
        return False

    sim = _title_similarity(norm_a, norm_b)
    sorted_a = " ".join(sorted(norm_a.split()))
    sorted_b = " ".join(sorted(norm_b.split()))
    sort_sim = _title_similarity(sorted_a, sorted_b)
    best_sim = max(sim, sort_sim)

    tokens_a = _extract_event_tokens(norm_a)
    tokens_b = _extract_event_tokens(norm_b)
    if not tokens_a or not tokens_b:
        return False

    exact_shared, matched_shared = _match_event_tokens(tokens_a, tokens_b)
    regions_a = _extract_local_conflict_regions(norm_a)
    regions_b = _extract_local_conflict_regions(norm_b)
    same_local_region = bool(regions_a & regions_b)
    same_scope = same_local_region or (not regions_a and not regions_b)

    # 1. 기존 글자 순서 유사도 기준 (0.80 / 0.70 / 0.62)
    if sim >= CROSS_RUN_SIMILARITY_HIGH and len(exact_shared) >= CROSS_RUN_MIN_SHARED_HIGH:
        return True
    if sim >= CROSS_RUN_SIMILARITY_MEDIUM and len(exact_shared) >= CROSS_RUN_MIN_SHARED_MEDIUM:
        return True
    if sim >= CROSS_RUN_SIMILARITY_MIN:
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
    if (
        len(exact_shared) >= CROSS_RUN_MIN_SHARED_STRICT
        and overlap_ratio >= CROSS_RUN_TOKEN_MIN_OVERLAP
        and best_sim >= CROSS_RUN_TOKEN_SIMILARITY_MIN
    ):
        return True

    return False


def deduplicate_similar(
    articles: list[Article],
    recent_titles: Optional[list[str]] = None,
) -> list[Article]:
    """제목 유사도 기반 중복 제거 (최근 발송 기사 대비 + 동일 회차 내)

    1. recent_titles가 전달되면 최근 48시간 이내 이미 발송된 기사와 명백히 같은 사건의
       재발송 후보를 먼저 제외한다.
    2. 남은 기사들 중 동일 회차 안에서 제목이 유사한 기사가 있으면 먼저 나온 기사만 남긴다.

    Args:
        articles: 기사 리스트
        recent_titles: 최근 발송 완료된 기사 제목 목록 (선택)

    Returns:
        유사 중복 제거된 리스트
    """
    if not articles:
        return []

    candidates = articles
    if recent_titles:
        filtered: list[Article] = []
        for article in articles:
            if any(is_duplicate_of_sent_title(article.title, sent) for sent in recent_titles):
                logger.debug(f"최근 발송 기사와 유사 중복 제외: {article.title[:45]}")
                continue
            filtered.append(article)
        cross_removed = len(articles) - len(filtered)
        if cross_removed > 0:
            logger.info(f"최근 발송 기사 유사 중복 {cross_removed}건 제거")
        candidates = filtered

    unique: list[Article] = []
    kept_norms: list[str] = []

    for article in candidates:
        norm_title = normalize_title_for_comparison(article.title)
        is_duplicate = False
        for kept_norm in kept_norms:
            if _has_region_conflict(norm_title, kept_norm):
                continue
            if _title_similarity(norm_title, kept_norm) >= TITLE_SIMILARITY_THRESHOLD:
                is_duplicate = True
                break

        if not is_duplicate:
            unique.append(article)
            kept_norms.append(norm_title)

    removed = len(candidates) - len(unique)
    if removed > 0:
        logger.info(f"유사 제목 중복 {removed}건 제거")

    return unique
