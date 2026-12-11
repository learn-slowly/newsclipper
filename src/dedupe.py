"""
중복 제거 모듈

URL 해시 기반 DB 중복 체크 + 제목 유사도 기반 중복 제거(동일 회차 및 최근 48시간 발송 기사 비교)를 수행한다.
"""

from difflib import SequenceMatcher
from typing import Optional

from loguru import logger

from src.collect import Article
from src.section_builder import (
    _extract_local_conflict_regions,
    _has_stage_conflict,
    _matches_by_event_tokens,
    canonicalize_title_for_matching,
    extract_event_tokens,
    find_spacing_matched_compounds,
    match_event_tokens,
    matches_by_body_facts,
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

    if _has_region_conflict(norm_a, norm_b):
        return False

    if _has_stage_conflict(title, sent_title):
        return False

    canon_a = canonicalize_title_for_matching(norm_a)
    canon_b = canonicalize_title_for_matching(norm_b)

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
    if (
        len(exact_shared) >= CROSS_RUN_MIN_SHARED_STRICT
        and overlap_ratio >= CROSS_RUN_TOKEN_MIN_OVERLAP
        and best_sim >= CROSS_RUN_TOKEN_SIMILARITY_MIN
    ):
        return True

    # 5. 저유사도(0.15+)에서도 지역 충돌·범위 불일치·사설 혼동 없이 고유 사건 핵심어가 충분히 일치할 때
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
    ):
        return True

    # 6. 본문/AI 요약 앞부분 고유 사실 핵심어·금액 겹침 확인
    if matches_by_body_facts(title, summary, sent_title, sent_ai_summary):
        return True

    return False


def deduplicate_similar(
    articles: list[Article],
    recent_titles: Optional[list[str]] = None,
    recent_articles: Optional[list[tuple[str, str]]] = None,
) -> list[Article]:
    """제목 유사도·본문 핵심어 기반 중복 제거 (최근 발송 기사 대비 + 동일 회차 내)

    1. recent_articles(또는 recent_titles)가 전달되면 최근 48시간 이내 이미 발송된 기사와
       명백히 같은 사건의 재발송 후보를 먼저 제외한다.
    2. 남은 기사들 중 동일 회차 안에서 제목이 매우 유사한 기사가 있으면 먼저 나온 기사만 남긴다.

    Args:
        articles: 기사 리스트
        recent_titles: 최근 발송 완료된 기사 제목 목록 (선택, 하위 호환)
        recent_articles: 최근 발송 완료된 기사의 (제목, AI 요약) 튜플 목록 (선택)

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

    candidates = articles
    if sent_entries:
        filtered: list[Article] = []
        for article in articles:
            if any(
                is_duplicate_of_sent_title(
                    article.title,
                    sent_title,
                    summary=article.summary or "",
                    sent_ai_summary=sent_summary,
                )
                for sent_title, sent_summary in sent_entries
            ):
                logger.debug(f"최근 발송 기사와 유사 중복 제외: {article.title[:45]}")
                continue
            filtered.append(article)
        cross_removed = len(articles) - len(filtered)
        if cross_removed > 0:
            logger.info(f"최근 발송 기사 유사 중복 {cross_removed}건 제거")
        candidates = filtered

    unique: list[Article] = []
    kept_norms: list[tuple[str, str]] = []

    for article in candidates:
        norm_title = normalize_title_for_comparison(article.title)
        canon_title = canonicalize_title_for_matching(norm_title)
        is_duplicate = False
        for kept_norm, kept_canon in kept_norms:
            if _has_region_conflict(norm_title, kept_norm):
                continue
            if _has_stage_conflict(article.title, kept_norm):
                continue
            sim = max(
                _title_similarity(norm_title, kept_norm),
                _title_similarity(canon_title.replace(" ", ""), kept_canon.replace(" ", "")),
            )
            if sim >= TITLE_SIMILARITY_THRESHOLD:
                is_duplicate = True
                break

        if not is_duplicate:
            unique.append(article)
            kept_norms.append((norm_title, canon_title))

    removed = len(candidates) - len(unique)
    if removed > 0:
        logger.info(f"유사 제목 중복 {removed}건 제거")

    return unique
