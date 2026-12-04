"""
섹션 구성 모듈

분류된 기사를 10개 섹션으로 조직한다.
같은 사건을 다룬 여러 언론사 기사는 하나의 묶음으로 합쳐서 보여준다.
2026-08-19: 양산시 집중 섹션(10) 추가.
2026-11-29: 섹션 10을 '경남 시군 소식'으로 넓힘 — 안에 📍양산/김해/진주/창원/거제 소제목.
  - 노동·기후처럼 주제가 분명한 지역 기사는 주제 섹션에 남긴다.
  - 주제가 애매한 지역 생활·시정 기사만 시군 섹션으로 모은다.
"""

from dataclasses import dataclass, field
from difflib import SequenceMatcher

from loguru import logger

from src import MIN_CONTENT_LENGTH
from src.collect import Article, _is_google_redirect_url, is_google_news_article_url


# 같은 사건으로 묶는 제목 유사도 임계값
# 2026-08-11 실측: 같은 사건 0.53~0.68, 다른 사건 0.19~0.25 → 0.45가 안전한 경계.
# 이전에는 "키워드 2개 이상 겹침" 규칙도 있었으나, 같은 사건이 아니라 비슷한 주제까지
# 묶어버려(창원 시내버스 기사에 우체국 택배 기사가 붙는 식) 제거했다.
TITLE_SIMILARITY_THRESHOLD = 0.45

# 대표 기사 선정 시 "본문이 넉넉한 일반 기사"로 보는 기준 길이 (80~110자 구글알리미 미리보기와 구분)
RICH_CONTENT_LENGTH = 200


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
    (9, "노동당·녹색당·진보당 동향", "🤝🌿", "allied_parties", None),
    (10, "경남 시군 소식", "🏘", "regional_politics", "gyeongnam"),
]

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

# 시군 섹션 안에서 지역(소제목)마다 최소 보장 / 최대 건수
# (keywords.yaml의 sigun_min_per_region / sigun_max_per_region)
# 지역 5곳 × 최대 4건 = 시군 섹션 최대 20건
DEFAULT_SIGUN_MIN_PER_REGION = 2
DEFAULT_SIGUN_MAX_PER_REGION = 4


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

    규칙 (2026-11-29 B안):
    1. 시군 지역이 안 나오는 기사 → None (주제 섹션으로)
    2. exclusive_regions에 든 지역 기사 → 주제와 상관없이 시군 섹션으로
       (예전 양산 방식으로 되돌리고 싶으면 keywords.yaml에 양산을 적는다)
    3. 노동·기후 등 주제가 분명한 기사(TOPIC_CATEGORIES) → None (주제 섹션에 남김)
    4. 나머지(지역 정치·시정, 기타) → 시군 섹션
    """
    region = find_region(article, regions)
    if region is None:
        return None
    if exclusive_regions and region in exclusive_regions:
        return region
    if article.category in TOPIC_CATEGORIES:
        return None
    return region


def _matches_topic_section(
    article: Article,
    category: str,
    scope_filter: str | None,
) -> bool:
    """기사가 주제 섹션(1~9)에 들어가는지 판정 (카테고리 + 지역 범위)

    시군 섹션으로 가는 기사는 build_sections에서 미리 빼고 이 함수를 부른다.
    """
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
    sigun_exclusive_regions: list[str] | None = None,
) -> list[Section]:
    """기사를 섹션별로 조직하고, 같은 사건은 하나로 묶고, 분량을 제한한다

    순서:
    1. 발송 기준 점수 미달 기사 제외
    2. 기사마다 시군 섹션 행인지 먼저 판정 (find_sigun_section_region)
    3. 시군 섹션 행이 아닌 기사는 주제 섹션(카테고리 + 지역 범위)으로
    4. 같은 사건을 다룬 여러 언론사 기사를 하나의 묶음으로 합침
    5. 섹션별 최소 보장 + 섹션당 상한 + 전체 중요도순으로 max_items개만 남김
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

    Returns:
        기사가 있는 섹션만 반환 (빈 섹션은 생략)
    """
    active = active_sections if active_sections is not None else set(range(1, 11))
    regions = sigun_regions or DEFAULT_SIGUN_REGIONS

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
                key=lambda a: (a.importance, _content_quality_tier(a), len((a.summary or "").strip())),
                reverse=True,
            )
            per_section[number] = _group_similar(matched)

    if sigun_on:
        for region in regions:
            matched = [a for a, r in placed if r == region]
            if matched:
                matched.sort(
                    key=lambda a: (a.importance, _content_quality_tier(a), len((a.summary or "").strip())),
                    reverse=True,
                )
                per_section[(SIGUN_SECTION_NUMBER, region)] = _group_similar(matched)

    # 5. 분량 제한
    if max_items is not None:
        region_keys = [k for k in per_section if isinstance(k, tuple)]
        kept = _cap_groups(
            per_section,
            max_items,
            min_per_section,
            max_per_section,
            min_overrides={k: sigun_min_per_region for k in region_keys},
            max_overrides={k: sigun_max_per_region for k in region_keys},
        )
    else:
        kept = per_section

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


def _cap_groups(
    per_section: dict,
    max_items: int,
    min_per_section: int = DEFAULT_MIN_PER_SECTION,
    max_per_section: int = DEFAULT_MAX_PER_SECTION,
    min_overrides: dict | None = None,
    max_overrides: dict | None = None,
) -> dict:
    """섹션별 최소 보장 + 섹션당 상한 + 나머지는 전체 중요도순

    1단계: 각 섹션에서 중요도 높은 순으로 min_per_section개를 가져간다.
           단, 전체 합이 max_items를 넘으면 거기서 멈춘다.
    2단계: 남은 자리를 전체 잔여에서 중요도순으로 채우되,
           한 섹션이 max_per_section을 넘지 않게 한다.

    어떤 설정 조합이든 총량은 max_items를 절대 넘지 않는다.
    전체가 max_items 이하여도 섹션당 상한(max_per_section)은 항상 적용된다.
    min_per_section > max_per_section이면 max_per_section으로 내린다.

    min_overrides / max_overrides: 특정 키만 최소·최대를 따로 정할 때 쓴다.
    (시군 섹션의 지역별 칸 — 키 (10, "김해") 등 — 에 지역별 최소·최대를 준다)
    """
    min_overrides = min_overrides or {}
    max_overrides = max_overrides or {}

    def _max_of(n) -> int:
        return max_overrides.get(n, max_per_section)

    def _min_of(n) -> int:
        # 모순 방지: 최소 보장이 상한보다 크면 상한으로 내림
        return min(min_overrides.get(n, min_per_section), _max_of(n))

    total = sum(len(gs) for gs in per_section.values())

    # 로그용: 일반 섹션의 실제 최소 보장
    effective_min = min(min_per_section, max_per_section)

    _sort_key = lambda g: (max(a.importance for a in g.all_articles), len(g.related))

    # 각 섹션을 중요도 내림차순 큐로 준비
    queues: dict = {
        n: sorted(gs, key=_sort_key, reverse=True)
        for n, gs in per_section.items()
    }

    # 1. 최소 보장 — 돌아가며 1건씩 (순서 편향 방지)
    # 모든 섹션이 1건씩 받은 뒤 2건, 3건... effective_min까지 반복.
    # 예산이 떨어지면 거기서 멈춘다.
    kept: dict = {n: [] for n in queues}
    budget = max_items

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
            kept[n].append(queues[n].pop(0))
            budget -= 1

    # 남은 기사를 2단계 풀로 — 중요도별 묶음
    leftover: list[tuple[int, ArticleGroup]] = [
        (n, g) for n, q in queues.items() for g in q
    ]
    leftover.sort(key=lambda t: _sort_key(t[1]), reverse=True)

    # 2. 같은 중요도 안에서는 섹션을 돌아가며 하나씩 (순서 편향 방지)
    i = 0
    while i < len(leftover) and budget > 0:
        # 현재 중요도 레벨의 항목들을 섹션별로 분류
        level_key = _sort_key(leftover[i][1])
        by_sec: dict[int, list[ArticleGroup]] = {}
        start = i
        while i < len(leftover) and _sort_key(leftover[i][1]) == level_key:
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
                if len(kept.get(n, [])) >= _max_of(n):
                    by_sec[n] = []  # 이 섹션은 더 이상 받지 않음
                    continue
                kept.setdefault(n, []).append(by_sec[n].pop(0))
                budget -= 1
                took = True
            if not took:
                break

    sent = sum(len(v) for v in kept.values())
    dropped = total - sent
    logger.info(
        f"  분량 제한: {sent}건 발송 "
        f"({dropped}건 제외, 섹션당 최소 {effective_min}/최대 {max_per_section})"
    )
    return kept

def _is_no_body_source_url(url: str) -> bool:
    """본문을 직접 얻을 수 없는 영상·미해석 구글뉴스 중계 주소인지 확인한다."""
    lowered = (url or "").lower()
    return (
        "youtube.com/watch" in lowered
        or "youtu.be/" in lowered
        or is_google_news_article_url(url)
    )


def _has_sufficient_content(article: Article) -> bool:
    """AI 요약이 가능할 만큼 본문(요약문)이 충분한 기사인지 판정한다.

    - low_content(본문 미확인) 플래그가 켜져 있으면 부족으로 본다.
    - 유튜브 영상이나 원문 해석이 안 된 구글뉴스 중계 주소는 본문 부족으로 본다.
    - 요약문(summary) 길이가 MIN_CONTENT_LENGTH(80자) 이상이어야 충분한 본문으로 본다.
    """
    if getattr(article, "low_content", False):
        return False
    if _is_no_body_source_url(article.url) and not getattr(article, "body_fetched", False):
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


def _primary_sort_key(article: Article) -> tuple[int, int, bool, int]:
    """같은 사건 묶음에서 대표 기사(primary)를 고르는 우선순위 키

    1. 본문 충실도 등급: 일반 매체 충분 본문(2) > 짧은 구글알리미 미리보기(1) > 본문 없음(0)
    2. 등급이 같으면 중요도가 높은 기사를 우선한다
    3. 중요도까지 같으면 200자 이상 넉넉한 본문을 우선한다
    4. 마지막으로 요약문이 더 긴 기사를 우선한다
    """
    summary_len = len((article.summary or "").strip())
    return (
        _content_quality_tier(article),
        article.importance,
        summary_len >= RICH_CONTENT_LENGTH,
        summary_len,
    )


def _is_same_issue(a: Article, b: Article) -> bool:
    """두 기사가 같은 사건을 다루는지 판단 (제목 유사도만 사용)

    여러 언론사가 같은 사건을 보도하면 제목이 비슷해진다.
    주제가 비슷하다는 이유로 묶으면 다른 사건이 섞이므로 제목만 본다.
    """
    return SequenceMatcher(None, a.title, b.title).ratio() >= TITLE_SIMILARITY_THRESHOLD


def _group_similar(articles: list[Article]) -> list[ArticleGroup]:
    """같은 이슈를 다룬 기사를 그룹으로 묶기

    제목이 닮은 기사를 같은 묶음으로 합친 뒤,
    본문이 충분한 기사(len(summary) >= MIN_CONTENT_LENGTH) → 중요도 → 요약문 길이 순으로
    대표 기사(primary)를 선정한다.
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

    # 같은 사건 묶음 내에서 본문 있는 기사를 대표로 재선정한다
    for group in groups:
        if not group.related:
            continue
        members = group.all_articles
        best = max(members, key=_primary_sort_key)
        if best is not group.primary:
            group.primary = best
            group.related = [a for a in members if a is not best]

    grouped_count = sum(1 for g in groups if g.related)
    if grouped_count:
        logger.info(f"  이슈 묶음: {grouped_count}개 그룹에 관련 기사 병합")

    return groups
