"""
키워드 매칭 모듈

1. 사전 필터 (prefilter): 구글 알리미 등 비신뢰 소스 기사 중
   키워드가 하나도 없는 노이즈를 AI 분류 전에 걸러낸다.
2. 신뢰 매체 가산 (trusted boost): 기존 등록 매체 기사에 +1점.
3. 교차 매칭 가산 (cross boost): 지역명 × 카테고리 키워드 동시 매칭 시 +1점.
4. 의회 핵심 일정 가산 (council agenda boost, 2026-11-30): 제목에 도의회·시의회 + 예산·심사·조례·
   행정사무감사 같은 말이 함께 나오는 경남 기사에 +1점.
   ※ 3과 4가 둘 다 맞으면 더해서 주되, 합계는 council_agenda.max_total_boost(기본 +2)를 넘지 않는다.
     3끼리(지역명×주제어가 여러 개 맞아도)는 +1 한 번만이다.
5. 가산 제외 (boost exclude, 2026-11-30): 단체·기업의 기부·봉사·나눔·행사 성료 소식은
   제목에 정책·예산·노동 쟁점이 없으면 3·4의 가산을 주지 않는다.
"""

from functools import lru_cache
from pathlib import Path
import re

import yaml
from loguru import logger

from src.collect import (
    DEFAULT_GYEONGNAM_REGION_KEYWORDS,
    Article,
    _find_keyword_in_text,
    _strip_trailing_media_suffix,
    has_strong_gyeongnam_evidence,
    load_feeds,
    strip_navigation_region_menu,
)
from src.scrape import is_non_article_body_url


# ── 설정 파일 경로 ─────────────────────────────
KEYWORDS_PATH = Path(__file__).parent.parent / "config" / "keywords.yaml"

# 가산 후 최대 중요도
MAX_IMPORTANCE = 5

# 일반 교차 매칭 단독 가산 시 기본 중요도 상한 (3→4점 승격은 유지, 4→5점 과밀 방지)
DEFAULT_CROSS_BOOST_MAX_IMPORTANCE = 4

# 유튜브·SNS 주소 기사에서 교차 가산을 허용할 최소 본문 길이 (이 미만이면 짧은 미리보기 조각으로 보아 교차 가산·scope 승격 제외)
SHORT_SNS_CROSS_BOOST_MIN_LENGTH = 200

# 변형 사설·칼럼·기고·포토 말머리 기본 정규식 (keywords.yaml의 opinion_boost_cap.patterns 미지정 시 fallback)
# 대괄호([OO칼럼]), 겹괄호·꺾쇠(【기자칼럼】·《칼럼》), 대괄호 없는 제목 시작 말머리(현장칼럼-·OO칼럼:·기자수첩-·데스크칼럼- 등)를 모두 포괄한다.
DEFAULT_OPINION_TITLE_PATTERNS: tuple[str, ...] = (
    r"\[[^\]\n]{0,20}(?:칼럼|시론|사설|기고|기자\s*수첩|포토|포토뉴스|포토누스|발언대|기자의?\s*시각|데스크\s*(?:시각|시선)|5분\s*(?:자유)?\s*발언|오피니언|독자\s*투고)[^\]\n]{0,10}\]",
    r"^\s*(?:【[^】\n]{0,40}(?:칼럼|시론|사설|기고|기자\s*수첩|포토|발언대|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고)[^】\n]{0,40}】|《[^》\n]{0,25}(?:칼럼|시론|사설|기고|기자\s*수첩|포토|발언대|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고)[^》\n]{0,15}》|〈[^〉\n]{0,25}(?:칼럼|시론|사설|기고|기자\s*수첩|포토|발언대|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고)[^〉\n]{0,15}〉|<[^>\n]{0,25}(?:칼럼|시론|사설|기고|기자\s*수첩|포토|발언대|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고)[^>\n]{0,15}>)",
    r"^\s*(?:(?:[가-힣A-Za-z0-9]{1,8}\s?)?(?:칼럼|시론|사설|포토)|(?:독자|특별|외부|초대|초청|시민|전문가|현장|긴급|연속|명사|기획|열린|경남|지역)?\s*기고|기자\s*수첩|기자의?\s*시각|기자\s*발언대|데스크\s*(?:칼럼|시각|시선)|독자\s*투고|오피니언|5분\s*(?:자유)?\s*발언)\s*[-–—:：|ㅣ｜\]]",
    r"^\s*(?:[가-힣A-Za-z0-9]{1,8}(?:칼럼|시론)|(?:독자|특별|외부|초대|초청|시민|전문가|현장|긴급|연속|명사|기획)기고|기자\s*수첩|기자의?\s*시각|기자\s*발언대|데스크\s*(?:칼럼|시각|시선)|독자\s*투고|오피니언)\s+\S",
)


def load_keywords(path: Path = KEYWORDS_PATH) -> dict:
    """keywords.yaml 로드"""
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def find_cross_matches(text: str, regions: list[str], category_keywords: dict) -> list[dict]:
    """텍스트에서 지역명 × 카테고리 키워드 교차 매칭 검색

    Args:
        text: 검색 대상 텍스트 (제목 + 요약)
        regions: 지역명 리스트
        category_keywords: {"labor": ["노동", "파업", ...], ...}

    Returns:
        매칭 결과 리스트: [{"region": "창원", "category": "labor", "keyword": "파업"}, ...]
    """
    matched_regions = [r for r in regions if r in text]

    if not matched_regions:
        return []

    matches = []
    for category, keywords in category_keywords.items():
        for keyword in keywords:
            if keyword in text:
                for region in matched_regions:
                    matches.append({
                        "region": region,
                        "category": category,
                        "keyword": keyword,
                    })

    return matches


def find_council_agenda_match(text: str, council_config: dict) -> str | None:
    """도의회·시의회 핵심 일정(예산·심사·조례·행정사무감사 등) 기사인지 확인

    다른 지역 의회(경북도의회·경기도의회 등)는 먼저 지운 뒤에 찾는다.
    "경북도의회"에도 "도의회"라는 글자가 들어 있어서, 지우지 않으면 잘못 걸린다.

    Args:
        text: 검색 대상 텍스트 (제목 + 요약)
        council_config: keywords.yaml의 council_agenda 설정
            {"councils": [...], "agenda": [...], "exclude_councils": [...]}

    Returns:
        맞으면 "의회말+일정말" 형태의 설명 문자열, 아니면 None
    """
    for other in council_config.get("exclude_councils", []):
        text = text.replace(other, " ")

    council = next((c for c in council_config.get("councils", []) if c in text), None)
    if council is None:
        return None

    agenda = next((k for k in council_config.get("agenda", []) if k in text), None)
    if agenda is None:
        return None

    return f"{council}+{agenda}"


def is_boost_excluded(title: str, exclude_config: dict) -> bool:
    """가산을 주지 않을 기사(기부·봉사·나눔·행사·시상·교육·상업 홍보·일반 건강 칼럼)인지 확인

    제목만 본다 (요약에는 '나눔'·'후원' 같은 말이 곁가지로 섞이는 일이 많아서).
    - exclude_compounds(예: '성매매', '인신매매')는 먼저 지워 정상 사회·인권 기사를 보호한다.
    - 제목에 정책·예산·노동 쟁점 말(exception_keywords)이 함께 있으면 예외로 가산을 그대로 준다.
    - 단, strict_event_keywords(기념식·표창·예방교육·건강 상식 칼럼 등)가 걸린 경우에는
      strict_ignore_exceptions('산재'·'노동')만으로는 예외를 허용하지 않는다.

    Args:
        title: 기사 제목
        exclude_config: keywords.yaml의 boost_exclude 설정

    Returns:
        가산 제외 대상이면 True
    """
    normalized = title.lower()
    for compound in exclude_config.get("exclude_compounds", []):
        if compound:
            normalized = normalized.replace(compound.lower(), " ")

    matched_keywords = [
        kw for kw in exclude_config.get("keywords", [])
        if kw and kw.lower() in normalized
    ]
    if not matched_keywords:
        return False

    strict_events = {
        kw.lower() for kw in exclude_config.get("strict_event_keywords", []) if kw
    }
    is_strict_event = any(kw.lower() in strict_events for kw in matched_keywords)
    ignored_exceptions = (
        {
            kw.lower()
            for kw in exclude_config.get("strict_ignore_exceptions", [])
            if kw
        }
        if is_strict_event
        else set()
    )

    has_issue = any(
        kw.lower() in normalized
        for kw in exclude_config.get("exception_keywords", [])
        if kw and kw.lower() not in ignored_exceptions
    )
    return not has_issue


def is_opinion_title(title: str, opinion_config: dict) -> bool:
    """제목이 사설·칼럼·기고·포토 등 의견/포토 기사 말머리를 포함하는지 확인한다."""
    if not opinion_config:
        return False
    raw_title = (title or "").strip()
    normalized = raw_title.lower()
    if any(
        kw.lower() in normalized
        for kw in opinion_config.get("keywords", [])
        if kw
    ):
        return True
    patterns = opinion_config.get("patterns")
    if patterns is None:
        patterns = DEFAULT_OPINION_TITLE_PATTERNS
    return any(
        bool(pattern and re.search(pattern, raw_title, re.IGNORECASE))
        for pattern in patterns
    )


def is_short_sns_article(
    article: Article,
    min_length: int = SHORT_SNS_CROSS_BOOST_MIN_LENGTH,
) -> bool:
    """본문이 짧은(기본 200자 미만) 유튜브·SNS 주소 기사인지 확인한다.

    구글 알리미 리다이렉트 주소(google.com/url?...)도 실제 주소를 꺼내 판별한다.
    """
    if not is_non_article_body_url(article.url):
        return False
    return len((article.summary or "").strip()) < min_length


@lru_cache(maxsize=1)
def _get_untrusted_gyeongnam_sources() -> frozenset[str]:
    """feeds.yaml에서 경남 전용 비신뢰 피드(scope=gyeongnam, trusted=false) 이름 집합을 1회 로드한다."""
    try:
        return frozenset(
            str(feed["name"])
            for feed in load_feeds()
            if feed.get("scope") == "gyeongnam" and feed.get("trusted", True) is False and feed.get("name")
        )
    except Exception as e:
        logger.warning(f"경남 비신뢰 피드 목록 로드 실패(빈 집합 사용): {e}")
        return frozenset()


def has_real_gyeongnam_evidence(
    title: str,
    summary: str,
    gn_region_kws: list[str] | tuple[str, ...] = DEFAULT_GYEONGNAM_REGION_KEYWORDS,
    other_region_kws: list[str] | tuple[str, ...] = (),
) -> bool:
    """제목 끝 매체명과 요약 속 사이트 지역 메뉴 조각을 걷어낸 뒤 실제 경남 근거가 있는지 판정한다."""
    title_clean = _strip_trailing_media_suffix((title or "").strip())
    summary_clean = strip_navigation_region_menu((summary or "").strip())
    combined = f"{title_clean} {summary_clean}".strip()
    if not combined:
        return False
    if other_region_kws and _find_keyword_in_text(combined, other_region_kws):
        return has_strong_gyeongnam_evidence(combined, gn_region_kws)
    return _find_keyword_in_text(combined, gn_region_kws) is not None


def is_other_region_title_without_gyeongnam(
    title: str,
    other_region_kws: list[str],
    gn_region_kws: list[str] | tuple[str, ...] = DEFAULT_GYEONGNAM_REGION_KEYWORDS,
) -> bool:
    """제목에 타 시도 지자체명이 명시돼 있고 확실한 경남 근거가 없는지 확인한다.

    예: '오산시, 양산1초 통학로 안전점검'은 타 시도명('오산시')이 명시돼 있고
    '양산1초'의 '양산'은 동명이인 지명이므로 True를 반환한다.
    '오산시·양산시 정책 교류'나 '경기도·경남도 공동 건의'는 확실한 경남 근거가 있어 False.
    """
    if not title or not other_region_kws:
        return False
    title_for_region = _strip_trailing_media_suffix(title.strip())
    if not _find_keyword_in_text(title_for_region, other_region_kws):
        return False
    return not has_strong_gyeongnam_evidence(title_for_region, gn_region_kws)


def prefilter_articles(
    articles: list[Article],
    trusted_sources: set[str],
    keywords_path: Path = KEYWORDS_PATH,
) -> tuple[list[Article], int]:
    """비신뢰 소스 기사 중 키워드가 없는 노이즈를 사전 필터링

    신뢰 매체(feeds.yaml에 등록된 기존 매체) 기사는 무조건 통과.
    구글 알리미 등 비신뢰 소스 기사는 제목+요약에 키워드가 하나라도 있어야 통과.

    Args:
        articles: 전체 기사 리스트
        trusted_sources: 신뢰 매체 이름 집합 (예: {"경남도민일보", "한겨레", ...})
        keywords_path: keywords.yaml 경로

    Returns:
        (필터 통과 기사 리스트, 필터링된 건수)
    """
    config = load_keywords(keywords_path)
    prefilter_kw = config.get("prefilter_keywords", [])

    if not prefilter_kw:
        logger.warning("사전 필터 키워드가 없어서 필터링을 건너뜁니다")
        return articles, 0

    passed = []
    filtered_count = 0

    for article in articles:
        # 신뢰 매체는 무조건 통과
        if article.source in trusted_sources:
            passed.append(article)
            continue

        # 비신뢰 소스: 키워드 매칭 검사
        text = f"{article.title} {article.summary}"
        if any(kw in text for kw in prefilter_kw):
            passed.append(article)
        else:
            filtered_count += 1
            logger.debug(f"사전 필터 제거: [{article.source}] {article.title[:40]}")

    logger.info(
        f"사전 필터: {len(articles)}건 → {len(passed)}건 통과 "
        f"({filtered_count}건 노이즈 제거)"
    )
    return passed, filtered_count


def apply_trusted_boost(
    articles: list[Article],
    trusted_sources: set[str],
    keywords_path: Path = KEYWORDS_PATH,
) -> list[Article]:
    """신뢰 매체 기사에 가산점 적용

    Args:
        articles: 분류 완료된 기사 리스트
        trusted_sources: 신뢰 매체 이름 집합
        keywords_path: keywords.yaml 경로

    Returns:
        가산 적용된 기사 리스트
    """
    config = load_keywords(keywords_path)
    boost = config.get("trusted_boost", 1)

    boosted_count = 0
    for article in articles:
        if article.source in trusted_sources:
            old = article.importance
            article.importance = min(article.importance + boost, MAX_IMPORTANCE)
            if article.importance > old:
                boosted_count += 1

    logger.info(f"신뢰 매체 가산: {boosted_count}건에 +{boost}점 적용")
    return articles


def calc_keyword_boost(
    cross_matched: bool,
    council_matched: bool,
    cross_boost: int,
    council_boost: int,
    max_total: int,
) -> int:
    """교차 매칭·의회 일정 가산을 합친 점수 (합계 상한 적용)

    예) 기본 설정(교차 1, 의회 1, 상한 2): 교차만 → 1, 의회만 → 1, 둘 다 → 2
        상한을 1로 바꾸면: 둘 다 맞아도 → 1
    """
    total = (cross_boost if cross_matched else 0) + (council_boost if council_matched else 0)
    return min(total, max_total)


def apply_keyword_boost(articles: list[Article], keywords_path: Path = KEYWORDS_PATH) -> list[Article]:
    """기사 리스트에 키워드 가산 적용 (교차 매칭 또는 의회 핵심 일정)

    AI 분류(classify) 이후에 호출한다.
    - 교차 매칭: 지역명 + 카테고리 키워드가 동시에 나오면
    - 의회 핵심 일정: 경남 기사(scope가 gyeongnam·both) 제목에 도의회·시의회 + 예산·심사 등이 나오면
    교차 매칭은 +boost_score(여러 개 맞아도 한 번), 의회 일정은 +council_agenda.boost.
    둘 다 맞으면 더하되 합계는 council_agenda.max_total_boost를 넘지 않는다.
    단, 기부·봉사·나눔·행사 성료 소식(boost_exclude)은 가산하지 않는다.

    Args:
        articles: 분류 완료된 기사 리스트
        keywords_path: keywords.yaml 경로

    Returns:
        가산 적용된 기사 리스트 (원본 수정)
    """
    config = load_keywords(keywords_path)
    regions = config.get("regions", [])
    category_keywords = config.get("categories", {})
    council_config = config.get("council_agenda", {})
    exclude_config = config.get("boost_exclude", {})
    opinion_config = config.get("opinion_boost_cap", {})
    collect_exclude = config.get("collect_exclude", {}) or {}
    other_region_kws = collect_exclude.get("other_region_exclude_keywords") or []
    gn_region_kws = (
        collect_exclude.get("gyeongnam_region_keywords")
        or DEFAULT_GYEONGNAM_REGION_KEYWORDS
    )
    boost = config.get("boost_score", 1)
    cross_max = min(
        MAX_IMPORTANCE,
        int(config.get("cross_boost_max_importance", DEFAULT_CROSS_BOOST_MAX_IMPORTANCE)),
    )
    council_boost = council_config.get("boost", boost)
    max_total = council_config.get("max_total_boost", boost)
    opinion_max = min(
        MAX_IMPORTANCE,
        int(opinion_config.get("max_importance", MAX_IMPORTANCE)),
    ) if opinion_config else MAX_IMPORTANCE

    untrusted_gn_sources = _get_untrusted_gyeongnam_sources()
    boosted_count = 0
    excluded_count = 0
    opinion_capped_count = 0

    for article in articles:
        is_opinion = is_opinion_title(article.title, opinion_config)
        is_other_region = is_other_region_title_without_gyeongnam(
            article.title, other_region_kws, gn_region_kws
        )
        title_clean = _strip_trailing_media_suffix((article.title or "").strip())
        summary_clean = strip_navigation_region_menu((article.summary or "").strip())
        is_untrusted_gn = article.source in untrusted_gn_sources
        lacks_gn_evidence_in_untrusted_gn = is_untrusted_gn and not has_real_gyeongnam_evidence(
            article.title, article.summary or "", gn_region_kws, other_region_kws
        )
        skip_cross_boost = (
            article.category == "other"
            or is_short_sns_article(article)
            or is_other_region
            or lacks_gn_evidence_in_untrusted_gn
        )

        # 제목(끝 매체명 제거) + 요약(사이트 상단 지역 메뉴 조각 제거)을 합쳐서 검색
        # AI가 other로 분류했거나, 본문이 짧은(200자 미만) 유튜브·SNS 주소 기사거나,
        # 제목에 타 시도 지자체명이 명시되고 확실한 경남 근거가 없는 기사,
        # 경남 전용 비신뢰 알리미인데 제목·정리된 미리보기에 실제 경남 근거가 전혀 없는 기사는
        # 지역×주제어 교차 가산(+1)과 scope both 승격을 적용하지 않는다.
        matches = []
        if not skip_cross_boost:
            text = f"{title_clean} {summary_clean}".strip()
            matches = find_cross_matches(text, regions, category_keywords)

        # 의회 핵심 일정은 경남 기사로 판정된 것만, 제목에서만 찾는다
        # (요약까지 보면 의회가 곁가지로 언급된 기사까지 걸린다)
        council_match = None
        if (
            not is_other_region
            and not lacks_gn_evidence_in_untrusted_gn
            and article.scope in ("gyeongnam", "both")
        ):
            council_match = find_council_agenda_match(article.title, council_config)

        if matches or council_match is not None:
            if is_boost_excluded(article.title, exclude_config):
                excluded_count += 1
                logger.debug(
                    f"가산 제외 (기부·봉사·행사·의전·포토뉴스·건강칼럼 등): [{article.title[:30]}]"
                )
            else:
                total = calc_keyword_boost(
                    bool(matches), council_match is not None, boost, council_boost, max_total
                )
                old_importance = article.importance
                # 일반 교차 매칭만 해당할 때는 cross_boost_max_importance(기본 4점)까지만 올리고,
                # AI가 이미 5점을 준 기사는 낮추지 않는다. 5점 승격은 의회 핵심 일정 가산에만 허용한다.
                boost_cap = (
                    MAX_IMPORTANCE
                    if council_match is not None
                    else max(old_importance, cross_max)
                )
                cap = min(boost_cap, opinion_max) if is_opinion else boost_cap
                article.importance = min(old_importance + total, cap)

                # scope도 지역 매칭이면 gyeongnam 또는 both로 조정
                if matches and article.scope == "national":
                    article.scope = "both"

                if article.importance > old_importance:
                    boosted_count += 1
                elif is_opinion and article.importance < old_importance:
                    opinion_capped_count += 1

                reasons = [f"{m['region']}+{m['keyword']}" for m in matches[:3]]
                if council_match:
                    reasons.append(f"의회일정:{council_match}")
                if is_opinion and old_importance + total > cap:
                    reasons.append(f"사설·칼럼·포토 상한:{cap}점")
                elif council_match is None and old_importance + total > cap:
                    reasons.append(f"교차매칭 상한:{cross_max}점")
                logger.debug(
                    f"가산 적용: [{article.title[:30]}] "
                    f"{old_importance}→{article.importance}점 ({', '.join(reasons)})"
                )

        # 키워드 가산·제외 여부와 무관하게 의견/포토 기사는 상한(기본 4점)을 강제한다 (AI가 이미 5점 부여한 경우 포함)
        if is_opinion and article.importance > opinion_max:
            old_importance = article.importance
            article.importance = min(article.importance, opinion_max)
            opinion_capped_count += 1
            logger.debug(
                f"사설·칼럼·포토 상한 강제: [{article.title[:30]}] "
                f"{old_importance}→{article.importance}점 (상한 {opinion_max}점)"
            )

    logger.info(
        f"키워드 가산: {boosted_count}/{len(articles)}건에 적용 "
        f"(기부·봉사·행사 소식 {excluded_count}건은 가산 제외, "
        f"의견·포토 상한 조정 {opinion_capped_count}건)"
    )
    return articles
