"""section_builder 모듈 단위 테스트

발송 기준(중요도 필터)과 연대정당 섹션 활성화를 검증한다.
2026-07-03 품질 개선: 분량 폭주 방지(min_importance)와
노동당·녹색당 섹션(9번) 활성화가 핵심이다.
"""

from src.collect import Article
from src.section_builder import (
    DEFAULT_SIGUN_MAX_PER_REGION,
    DEFAULT_SIGUN_MAX_TOTAL,
    DEFAULT_SIGUN_MIN_PER_REGION,
    PHASE1_ACTIVE,
    SECTION_DEFS,
    SIGUN_SECTION_NUMBER,
    ArticleGroup,
    Section,
    _is_same_issue,
    _primary_sort_key,
    build_sections,
    find_region,
    find_sigun_section_region,
    is_yangsan_article,
    normalize_title_for_comparison,
    replace_failed_primary_articles,
    revalidate_justice_party_sections,
)


def _article(title: str, category: str, importance: int, scope: str = "national") -> Article:
    a = Article(title=title, url=f"http://example.com/{title}", source="테스트", summary="요약")
    a.category = category
    a.importance = importance
    a.scope = scope
    return a


def _sigun(sections):
    """시군 섹션(10)을 찾아서 돌려준다 (없으면 None)"""
    return next((s for s in sections if s.number == SIGUN_SECTION_NUMBER), None)


def _sigun_titles(sections) -> dict[str, list[str]]:
    """시군 섹션의 {지역: [묶음 대표 제목...]} — 분량 제한은 묶음 수로 센다"""
    sigun = _sigun(sections)
    if sigun is None:
        return {}
    return {
        region: [g.primary.title for g in groups]
        for region, groups in sigun.subsections
    }


def test_시군_시정_기사는_시군_섹션_지역_소제목으로():
    """주제가 애매한 지역 정치·시정 기사는 시군 섹션의 해당 지역 소제목으로 간다."""
    articles = [
        _article("양산시의회, 예산안 심의", "regional_politics", 4, "gyeongnam"),
        _article("김해시, 버스 노선 개편", "other", 4, "gyeongnam"),
        _article("진주시장 기자회견", "regional_politics", 4, "gyeongnam"),
        _article("마산 어시장 재개발 논의", "regional_politics", 4, "gyeongnam"),
        _article("거제시의회 임시회", "regional_politics", 4, "gyeongnam"),
    ]
    sections = build_sections(articles)

    assert _sigun_titles(sections) == {
        "양산": ["양산시의회, 예산안 심의"],
        "김해": ["김해시, 버스 노선 개편"],
        "진주": ["진주시장 기자회견"],
        "창원": ["마산 어시장 재개발 논의"],  # 마산·진해는 창원 소제목
        "거제": ["거제시의회 임시회"],
    }
    # 소제목 순서: 양산 → 김해 → 진주 → 창원 → 거제
    assert [r for r, _ in _sigun(sections).subsections] == ["양산", "김해", "진주", "창원", "거제"]
    # 시군 정치 기사는 '경남 지역 정치' 섹션에 중복되지 않는다
    assert "경남 지역 정치·선거" not in [s.name for s in sections]


def test_주제가_분명한_지역_기사는_주제_섹션에_남음():
    """노동·기후·정의당처럼 주제가 분명하면 지역(양산 포함) 기사여도 주제 섹션에 남는다 (B안)."""
    articles = [
        _article("양산 공장 노동자 파업", "labor", 4, "gyeongnam"),
        _article("창원 산단 대기오염", "climate", 4, "gyeongnam"),
        _article("정의당, 양산 지역 후보 발표", "justice_party", 4, "national"),
    ]
    sections = build_sections(articles)
    names = [s.name for s in sections]

    assert "노동·파업·산재" in names
    assert "기후·환경" in names
    assert "정의당 — 전국" in names
    assert _sigun(sections) is None


def test_exclusive_지역은_주제와_상관없이_시군_섹션으로():
    """sigun_exclusive_regions에 양산을 적으면 예전처럼 양산 기사가 전부 시군 섹션으로 간다."""
    articles = [
        _article("양산 공장 노동자 파업", "labor", 4, "gyeongnam"),
        _article("김해 공장 노동자 파업", "labor", 4, "gyeongnam"),
    ]
    sections = build_sections(articles, sigun_exclusive_regions=["양산"])

    assert _sigun_titles(sections) == {"양산": ["양산 공장 노동자 파업"]}
    labor = next(s for s in sections if s.name == "노동·파업·산재")
    assert [a.title for a in labor.articles] == ["김해 공장 노동자 파업"]


def test_시군_지역_없는_경남_정치_기사는_경남정치_섹션():
    """시군 이름이 없는 도 단위 정치 기사(도의회 등)는 기존 섹션(6)에 그대로."""
    articles = [_article("경남도의회, 예산안 심의", "regional_politics", 4, "gyeongnam")]
    sections = build_sections(articles)

    assert [s.name for s in sections] == ["경남 지역 정치·선거"]


def test_여러_지역이면_제목에서_먼저_나온_지역():
    """제목에 지역이 둘 이상이면 먼저 나온 지역으로, 제목에 없으면 요약에서 찾는다."""
    a = _article("진주~창원 고속버스 증편", "other", 4, "gyeongnam")
    assert find_region(a) == "진주"

    b = _article("시내버스 파업 예고", "other", 4, "gyeongnam")
    b.summary = "거제와 김해에서"
    assert find_region(b) == "거제"

    c = _article("부산 소식", "other", 4, "gyeongnam")
    assert find_region(c) is None


def test_시군_배치_후_기사_누락_없음():
    """입력 기사 수 == 전체 섹션에 배치된 기사 수 (캡 적용 전), 중복 없음.

    시군 섹션 판정 하나로 편입/제외를 정하므로 어느 기사도 사라지거나 두 번 나오지 않는다.
    """
    articles = [
        _article("양산시의회, 예산안 심의", "regional_politics", 4, "gyeongnam"),
        _article("창원 노동 기사", "labor", 4, "gyeongnam"),
        _article("부산 기후 기사", "climate", 4, "gyeongnam"),
        _article("정의당 전국 소식", "justice_party", 4, "national"),
        _article("거제 조선소 소식", "other", 4, "gyeongnam"),
    ]
    sections = build_sections(articles, max_items=None)
    배치된_기사 = [a for s in sections for a in s.articles]

    assert len(배치된_기사) == len(articles)
    assert len(set(a.url for a in 배치된_기사)) == len(articles)


# 서로 다른 사건 제목 (같은 사건 묶기에 걸리지 않게)
CHANGWON_TITLES = [
    "시의회 예산 삭감 공방",
    "도시철도 재추진 발표",
    "마산해양신도시 개발 지연",
    "진해 군항제 준비 착수",
    "시내버스 준공영제 점검",
    "청사 리모델링 입찰 논란",
    "의창구 주민센터 이전",
]
GEOJE_TITLES = ["조선소 협력업체 지원책", "시장 신년 기자회견", "섬 관광 활성화 계획"]


def test_시군_지역별_최소_보장과_상한():
    """시군 섹션 안에서 지역마다 최소 보장(2)과 상한(4)이 지켜진다.

    창원 기사가 많고 중요도가 높아도 창원은 4건까지만,
    점수가 낮은 거제도 최소 2건은 들어간다.
    """
    articles = [
        _article(f"창원 {t}", "regional_politics", 5, "gyeongnam") for t in CHANGWON_TITLES
    ] + [
        _article(f"거제 {t}", "regional_politics", 4, "gyeongnam") for t in GEOJE_TITLES
    ]
    sections = build_sections(
        articles, max_items=40, sigun_min_per_region=2, sigun_max_per_region=4
    )
    titles = _sigun_titles(sections)

    assert len(titles["창원"]) == 4
    assert len(titles["거제"]) == 3  # 최소 2 + 남은 자리로 1 더 (상한 4 이내)


def test_시군_최소_보장이_좁은_예산에서도_돌아가며_채움():
    """전체 상한이 빡빡해도 지역마다 1건씩 먼저 받는다 (한 지역 독식 방지)."""
    articles = [
        _article(f"창원 {t}", "regional_politics", 5, "gyeongnam") for t in CHANGWON_TITLES[:5]
    ] + [
        _article("거제시 소식", "regional_politics", 4, "gyeongnam"),
        _article("김해시 소식", "regional_politics", 4, "gyeongnam"),
    ]
    sections = build_sections(articles, max_items=3)
    titles = _sigun_titles(sections)

    assert sorted(titles) == ["거제", "김해", "창원"]
    assert all(len(v) == 1 for v in titles.values())


def test_양산_세부_지명_판정():
    """물금·웅상·덕계 등 양산 세부 지명도 양산 기사로 판정된다."""
    for kw in ["물금", "웅상", "덕계", "평산", "사송", "양산시장", "웅상출장소"]:
        a = _article(f"{kw} 관련 소식", "regional_politics", 4, "gyeongnam")
        assert is_yangsan_article(a), f"{kw} 기사가 양산으로 판정되지 않음"
        assert find_region(a) == "양산"


def test_양산_기사_가산_후_노동_섹션_배치():
    """키워드 가산(+1점)으로 발송 기준(4점)을 넘은 양산 노동 기사는 노동 섹션으로 간다 (B안).

    지역명(물금) × 카테고리 키워드(노동) 교차 매칭으로 3점 → 4점이 되어 발송 대상에 오른다.
    """
    from src.keyword_boost import apply_keyword_boost

    a = _article("물금 지역 공장 노동자 파업", "labor", 3, "national")
    apply_keyword_boost([a])

    assert a.importance == 4, "교차 매칭 가산 후 4점이어야 함"
    sections = build_sections([a], min_importance=4)
    labor = next(s for s in sections if s.name == "노동·파업·산재")
    assert labor.articles[0].title == "물금 지역 공장 노동자 파업"


def test_시군_섹션이_꺼지면_지역_기사는_주제_섹션으로():
    """섹션 10이 꺼져 있으면 시군 판정을 하지 않고 기존 섹션 규칙만 쓴다."""
    articles = [_article("창원시의회, 예산안 심의", "regional_politics", 4, "gyeongnam")]
    sections = build_sections(articles, active_sections={6})

    assert [s.name for s in sections] == ["경남 지역 정치·선거"]


def test_중요도_기준_미달_기사는_섹션에서_제외():
    """min_importance보다 낮은 기사는 발송되지 않는다"""
    articles = [
        _article("중요한 노동 기사", "labor", 4),
        _article("덜 중요한 노동 기사", "labor", 3),
        _article("참고용 노동 기사", "labor", 2),
    ]
    sections = build_sections(articles, active_sections={1}, min_importance=4)

    assert len(sections) == 1
    assert [a.title for a in sections[0].articles] == ["중요한 노동 기사"]


def test_전부_기준_미달이면_빈_섹션_생략():
    """모든 기사가 기준 미달이면 섹션 자체가 만들어지지 않는다"""
    articles = [_article("참고용 기사", "labor", 2)]
    sections = build_sections(articles, active_sections={1}, min_importance=4)

    assert sections == []


def test_연대정당_섹션_활성화():
    """섹션 9(노동당·녹색당 동향)가 Phase 1 활성 목록에 포함되고 진보당은 제목에서 제외된다"""
    assert 9 in PHASE1_ACTIVE

    articles = [_article("노동당 경남도당 정책 발표", "allied_parties", 4)]
    sections = build_sections(articles, active_sections=PHASE1_ACTIVE, min_importance=4)

    assert len(sections) == 1
    assert sections[0].number == 9
    assert sections[0].name == "노동당·녹색당 동향"
    assert "노동당" in sections[0].name
    assert "녹색당" in sections[0].name
    assert "진보당" not in sections[0].name



def test_같은_사건_기사는_하나로_묶임():
    """여러 언론사가 같은 사건을 보도하면 제목이 닮아 한 묶음이 된다

    대표 기사 1건 + 관련 기사 나머지. 발송 건수는 묶음 수로 센다.
    """
    articles = [
        _article("창원 시내버스 사전조정에서 임금협상 타결", "labor", 5),
        _article("창원 시내버스 노사, 사전조정서 임금협상 타결 1.9% 인상", "labor", 4),
        _article("우체국 택배노동자 폭염 속 겸배 중단 촉구", "labor", 4),
    ]
    sections = build_sections(articles, active_sections={1}, min_importance=4)

    assert len(sections) == 1
    # 같은 사건 2건이 묶여 총 2묶음 (창원버스, 우체국택배)
    assert len(sections[0].groups) == 2
    assert len(sections[0].articles) == 3

    버스묶음 = sections[0].groups[0]
    assert "창원 시내버스" in 버스묶음.primary.title
    assert len(버스묶음.related) == 1


def test_다른_사건은_묶이지_않음():
    """주제가 비슷해도 사건이 다르면 따로 보낸다 (제목만으로 판단)"""
    articles = [
        _article("금속노조 현대차 원청 사용자성 인정 요구", "labor", 4),
        _article("폭염 속 고공농성 택시노동자 간주근로제 촉구", "labor", 4),
    ]
    sections = build_sections(articles, active_sections={1}, min_importance=4)

    assert len(sections[0].groups) == 2


# 서로 안 묶이는 실제 기사풍 제목 (서로 간 제목 유사도 최대 0.38 < 0.45)
_별개_사건 = [
    "금속노조 현대차 원청 사용자성 인정 요구",
    "폭염 속 고공농성 택시노동자 간주근로제 촉구",
    "우체국 택배노동자 겸배 중단 촉구 기자회견",
    "한화오션 중대재해 유가족 진상규명 요구",
    "쿠팡 물류센터 야간노동 실태조사 발표",
    "건설노조 임금체불 집단진정 접수",
]


def test_분량_상한을_넘지_않음():
    """max_items를 넘으면 중요도 높은 순으로 잘라낸다"""
    # 앞 3건은 5점, 뒤 3건은 4점
    articles = [
        _article(title, "labor", 5 if i < 3 else 4)
        for i, title in enumerate(_별개_사건)
    ]
    sections = build_sections(
        articles, active_sections={1}, min_importance=4, max_items=3
    )

    총묶음 = sum(len(s.groups) for s in sections)
    assert 총묶음 == 3
    # 중요도 5점짜리가 우선 남는다
    assert all(g.primary.importance == 5 for s in sections for g in s.groups)


def test_상한보다_적으면_그대로_발송():
    """묶음 수가 상한보다 적으면 아무것도 잘리지 않는다"""
    articles = [_article(t, "labor", 4) for t in _별개_사건[:2]]
    sections = build_sections(
        articles, active_sections={1}, min_importance=4, max_items=30
    )

    assert sum(len(s.groups) for s in sections) == 2


def test_섹션당_상한이_소량에도_적용됨():
    """전체가 max_items 이하여도 한 섹션이 max_per_section을 넘지 않는다"""
    # 노동 15건(전체 상한 30 이하) — max_per_section=5이면 5건만 남아야
    articles = [_article(t, "labor", 4) for t in _별개_사건[:6]]
    sections = build_sections(
        articles, active_sections={1}, min_importance=4,
        max_items=30, max_per_section=5,
    )

    총묶음 = sum(len(s.groups) for s in sections)
    assert 총묶음 == 5  # 6건 중 5건만


def test_최소보장이_상한초과_안하고_모든섹션_최소1건():
    """active_sections × min_per_section > max_items여도 총량은 max_items 이내이고,
    후보가 있는 모든 섹션이 최소 1건은 받는다 (순서 편향 없음)."""
    # 2섹션(노동·기후) × 최소 20 = 40 > max_items 3
    articles = (
        [_article(t, "labor", 4) for t in _별개_사건[:3]]
        + [_article("경남 폭염 가뭄 비상 대응 회의 소집", "climate", 4)]
    )
    sections = build_sections(
        articles, active_sections={1, 2}, min_importance=4,
        max_items=3, min_per_section=20,
    )

    총묶음 = sum(len(s.groups) for s in sections)
    assert 총묶음 <= 3
    # 후보가 있는 두 섹션 모두 최소 1건은 받아야 한다
    섹션이름 = {s.name for s in sections}
    assert "노동·파업·산재" in 섹션이름, "노동 섹션이 빠짐"
    assert "기후·환경" in 섹션이름, "기후 섹션이 빠짐"


def test_최소보장이_최대보다_크면_최대로_내림():
    """min_per_section > max_per_section이면 max_per_section으로 자른다"""
    articles = [_article(t, "labor", 4) for t in _별개_사건[:6]]
    sections = build_sections(
        articles, active_sections={1}, min_importance=4,
        max_items=30, min_per_section=10, max_per_section=2,
    )

    총묶음 = sum(len(s.groups) for s in sections)
    assert 총묶음 == 2  # max_per_section이 이김


def test_같은_점수_기사가_섹션간_균등_배분():
    """같은 중요도의 기사가 여러 섹션에 있으면 한쪽이 독식하지 않는다

    2단계(풀 채우기)에서 동점 편향을 방지하는 돌아가며 배분 검증.
    노동 5건 + 기후 5건 전부 4점이고 max_items=6이면 3:3이어야 한다.
    """
    articles = [
        _article("금속노조 현대차 원청 사용자성 인정 요구", "labor", 4),
        _article("폭염 속 고공농성 택시노동자 간주근로제 촉구", "labor", 4),
        _article("우체국 택배노동자 겸배 중단 촉구 기자회견", "labor", 4),
        _article("한화오션 중대재해 유가족 진상규명 요구", "labor", 4),
        _article("쿠팡 물류센터 야간노동 실태조사 발표", "labor", 4),
        _article("경남 폭염 가뭄 비상 대응 회의 소집", "climate", 4),
        _article("낙동강 녹조 발생 경남 취수원 비상 상황", "climate", 4),
        _article("기후보험 개발 운영 활성화 법안 의결 발표", "climate", 4),
        _article("경남 전 해역 고수온 특보 확대 발령 조치", "climate", 4),
        _article("태양광 발전 폐패널 처리 기준 마련 착수", "climate", 4),
    ]
    sections = build_sections(
        articles, active_sections={1, 2}, min_importance=4,
        max_items=6, min_per_section=1, max_per_section=99,
    )

    노동 = next((len(s.groups) for s in sections if "노동" in s.name), 0)
    기후 = next((len(s.groups) for s in sections if "기후" in s.name), 0)
    assert 노동 + 기후 == 6
    assert abs(노동 - 기후) <= 1, f"동점 편향: 노동 {노동} vs 기후 {기후}"

def test_텔레그램_시군_소식은_지역_소제목으로_나뉨():
    """시군 섹션은 텔레그램 HTML 메시지에서 굵은 📍 지역 소제목 아래로 나뉘어 보인다."""
    from src.telegram_push import _format_section

    articles = [
        _article("김해시, 버스 노선 개편", "other", 4, "gyeongnam"),
        _article("거제시의회 임시회", "regional_politics", 4, "gyeongnam"),
    ]
    sigun = _sigun(build_sections(articles))
    text = _format_section(sigun)

    assert text.startswith("<b>🏘 경남 시군 소식")
    assert "<b>📍 김해 (1건)</b>" in text
    assert "<b>📍 거제 (1건)</b>" in text
    assert text.index("📍 김해") < text.index("<b>김해시, 버스 노선 개편</b>") < text.index("📍 거제")


def test_같은_사건_묶기에서_본문_충분한_기사가_구글뉴스_짧은_기사보다_대표():
    """같은 사건·같은 중요도면 본문 있는 지역지 기사가 짧은 구글뉴스 기사보다 대표가 된다."""
    gnews = Article(
        title="경남도, 제조업 산재 예방 대책 추진 발표",
        url="https://news.google.com/rss/articles/CBMiSHORT?oc=5",
        source="구글뉴스-경남도",
        summary="경남도, 제조업 산재 예방 대책 추진 발표 부산일보",
    )
    gnews.category, gnews.importance, gnews.scope = "labor", 4, "gyeongnam"

    local = Article(
        title="경남도, 제조업 산재 예방 대책 추진 발표 — 현장 점검 강화",
        url="https://www.idomin.com/news/articleView.php?idxno=55555",
        source="경남도민일보",
        summary="경상남도가 도내 제조업 사업장의 산업재해 예방을 위해 안전 점검을 대폭 확대하고 지원책을 마련한다고 밝혔다. " * 2,
    )
    local.category, local.importance, local.scope = "labor", 4, "gyeongnam"

    # 구글뉴스 기사가 먼저 들어와도 본문이 충분한 지역지 기사가 대표가 되어야 한다
    sections = build_sections([gnews, local], active_sections={1}, min_importance=4)
    assert len(sections) == 1
    assert len(sections[0].groups) == 1
    group = sections[0].groups[0]
    assert group.primary.source == "경남도민일보"
    assert [a.source for a in group.related] == ["구글뉴스-경남도"]


def test_같은_사건_묶기에서_본문_없는_5점_유튜브보다_본문_있는_4점_기사가_대표():
    """본문 없는 5점 유튜브 기사보다 본문이 충분한 4점 기사가 대표로 선정된다."""
    yt = Article(
        title="창원 시내버스 노사 임금협상 극적 타결",
        url="https://www.youtube.com/watch?v=abc12345",
        source="KBS경남",
        summary="",
    )
    yt.category, yt.importance, yt.scope = "labor", 5, "gyeongnam"

    paper = Article(
        title="창원 시내버스 노사 임금협상 극적 타결… 첫차부터 정상 운행",
        url="https://www.idomin.com/news/articleView.php?idxno=77777",
        source="경남도민일보",
        summary="창원 시내버스 노사가 밤샘 교섭 끝에 임금협상에 합의해 파업을 철회하고 첫차부터 정상 운행에 들어갔다. " * 2,
    )
    paper.category, paper.importance, paper.scope = "labor", 4, "gyeongnam"

    sections = build_sections([yt, paper], active_sections={1}, min_importance=4)
    group = sections[0].groups[0]
    assert group.primary.source == "경남도민일보"
    assert [a.source for a in group.related] == ["KBS경남"]


def test_둘_다_본문이_충분하면_중요도_높은_기사가_대표():
    """본문이 둘 다 충분할 때는 기존처럼 중요도 높은 기사가 대표가 된다."""
    high = Article(
        title="경남도, 제조업 산재 예방 대책 발표",
        url="https://www.idomin.com/news/1",
        source="경남도민일보",
        summary="가" * 120,
    )
    high.category, high.importance, high.scope = "labor", 5, "gyeongnam"

    low = Article(
        title="경남도, 제조업 산재 예방 대책 발표 — 세부 계획",
        url="https://www.gnnews.co.kr/news/2",
        source="경남일보",
        summary="나" * 300,
    )
    low.category, low.importance, low.scope = "labor", 4, "gyeongnam"

    sections = build_sections([low, high], active_sections={1}, min_importance=4)
    group = sections[0].groups[0]
    assert group.primary.source == "경남도민일보"
    assert group.primary.importance == 5


def test_미해석_구글뉴스는_요약이_길어도_본문_있는_지역지보다_후순위():
    """원문 해석이 안 된 구글뉴스 중계 주소는 제목+언론사명이 80자를 넘어도 본문 기사에 양보한다."""
    gnews = Article(
        title="경남도, 제조업 산재 예방 대책 발표 및 하청 노동자 안전 지원 확대 방안 공개",
        url="https://news.google.com/rss/articles/CBMiUNRESOLVED?oc=5",
        source="구글뉴스-경남도",
        summary="경남도, 제조업 산재 예방 대책 발표 및 하청 노동자 안전 지원 확대 방안 공개 - 경남도민일보 · 지역뉴스",
    )
    gnews.category, gnews.importance, gnews.scope = "labor", 4, "gyeongnam"

    local = Article(
        title="경남도, 제조업 산재 예방 대책 발표 및 하청 노동자 안전 지원 확대",
        url="https://www.idomin.com/news/articleView.php?idxno=88888",
        source="경남도민일보",
        summary="경상남도가 도내 제조업 하청 노동자의 안전을 강화하기 위해 현장 점검과 장비 지원을 대폭 확대하기로 했다. " * 2,
    )
    local.category, local.importance, local.scope = "labor", 4, "gyeongnam"

    sections = build_sections([gnews, local], active_sections={1}, min_importance=4)
    group = sections[0].groups[0]
    assert group.primary.source == "경남도민일보"


def test_같은_사건_묶기에서_본문_넉넉한_일반매체가_짧은_구글알리미보다_대표():
    """본문이 넉넉한 일반 매체(200자 이상)는 중요도가 같거나 1점 낮아도 짧은 구글알리미 미리보기(80~110자)보다 대표가 된다."""
    alert = Article(
        title="부산은행·경남은행 통합 논의 본격화 - 한겨레",
        url="https://www.google.com/url?rct=j&sa=t&url=https://www.hani.co.kr/arti/1&ct=ga",
        source="구글알리미-경남노동",
        summary="부산은행과 경남은행 통합 논의가 본격화하면서 지역 노동계 반발이 커지고 있다. 짧은 미리보기 90자 수준.",
    )
    alert.category, alert.importance, alert.scope = "labor", 5, "gyeongnam"

    local = Article(
        title="부산은행·경남은행 통합 논의 본격화…지역 노동계 반발",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=99999",
        source="경남신문",
        summary="부산은행과 경남은행 통합 추진 움직임이 본격화되면서 경남 노동계와 정치권이 독립경영 보장을 요구하며 강하게 반발하고 있다. " * 4,
    )
    local.category, local.importance, local.scope = "labor", 4, "gyeongnam"

    sections = build_sections([alert, local], active_sections={1}, min_importance=4)
    assert len(sections) == 1
    assert len(sections[0].groups) == 1
    group = sections[0].groups[0]
    assert group.primary.source == "경남신문"
    assert [a.source for a in group.related] == ["구글알리미-경남노동"]


def test_비교용_정규화_제목은_매체꼬리표와_말머리_기호만_걷어내고_원본은_유지():
    """normalize_title_for_comparison이 매체명·말머리·기호를 정리하며, build_sections는 article.title을 바꾸지 않는다."""
    assert (
        normalize_title_for_comparison("부산은행·경남은행 통합 논의 본격화 - 한겨레")
        == "부산은행 경남은행 통합 논의 본격화"
    )
    assert (
        normalize_title_for_comparison("[노동부 개입했지만] 한화오션 원하청 교섭 여전히 공전 | 매일노동뉴스")
        == "한화오션 원하청 교섭 여전히 공전"
    )
    assert (
        normalize_title_for_comparison("[속보][단독] '경남·부산은행' 합병 중단…도의회 채택")
        == "경남은행 부산은행 합병 중단 도의회 채택"
    )

    alert = Article(
        title="부산은행·경남은행 통합 논의 본격화 - 한겨레",
        url="https://www.google.com/url?rct=j&sa=t&url=https://www.hani.co.kr/1&ct=ga",
        source="구글알리미-경남노동",
        summary="구글알리미 짧은 미리보기 " * 6,
    )
    alert.category, alert.importance, alert.scope = "labor", 5, "gyeongnam"
    sections = build_sections([alert], active_sections={1}, min_importance=4)
    # 화면 표시용 제목의 " - 한겨레"는 그대로 보존되어야 한다
    assert sections[0].groups[0].primary.title == "부산은행·경남은행 통합 논의 본격화 - 한겨레"


def test_12월4일_경남은행_합병_4건이_노동과_지역정치_섹션을_넘어_한묶음으로_병합():
    """12/4 아침 실사례: labor(2건) + regional_politics(2건)으로 흩어진 경남은행 합병 4건이 labor 1묶음으로 통합된다."""
    a_knnews = Article(
        title="경남은행 합병 반대 확산… 도의회·노동계 “독립경영 보장하라”",
        url="https://www.knnews.co.kr/news/1",
        source="경남신문",
        summary="경남은행과 부산은행 합병 추진에 맞서 도의회와 노동계가 독립경영 보장을 요구하고 나섰다. " * 6,
    )
    a_knnews.category, a_knnews.importance, a_knnews.scope = "labor", 5, "gyeongnam"

    a_hani_alert = Article(
        title="부산은행·경남은행 통합 논의 본격화 - 한겨레",
        url="https://www.google.com/url?rct=j&sa=t&url=https://www.hani.co.kr/1&ct=ga",
        source="구글알리미-경남노동",
        summary="부산은행과 경남은행 통합 논의가 본격화하면서 지역 노동계 반발이 이어지고 있다. 짧은 미리보기.",
    )
    a_hani_alert.category, a_hani_alert.importance, a_hani_alert.scope = "labor", 5, "gyeongnam"

    a_gnnews = Article(
        title="경남은행·부산은행 통합 움직임에 경남 정치권·노동계 반발 확산",
        url="https://www.gnnews.co.kr/news/2",
        source="경남일보",
        summary="경남은행과 부산은행 통합 움직임이 가시화하면서 경남 정치권과 노동계 반발이 확산하고 있다. " * 4,
    )
    a_gnnews.category, a_gnnews.importance, a_gnnews.scope = "regional_politics", 5, "gyeongnam"

    a_mbc = Article(
        title="도의회 '경남·부산은행 합병 추진 중단' 건의안 채택",
        url="https://www.youtube.com/watch?v=mbc123",
        source="MBC경남",
        summary="",
    )
    a_mbc.category, a_mbc.importance, a_mbc.scope = "regional_politics", 5, "gyeongnam"

    sections = build_sections(
        [a_knnews, a_hani_alert, a_gnnews, a_mbc],
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
    )

    # 노동 섹션 1곳에만 1개 묶음(대표 1건 + 관련 3건)으로 통합되고 지역정치 섹션에는 중복 노출되지 않는다
    assert len(sections) == 1
    assert sections[0].number == 1
    assert len(sections[0].groups) == 1
    group = sections[0].groups[0]
    assert group.primary.source == "경남신문"
    assert len(group.related) == 3
    # 구글알리미 원본 제목의 매체 꼬리표도 그대로 보존된다
    assert any(a.title == "부산은행·경남은행 통합 논의 본격화 - 한겨레" for a in group.related)


def test_12월4일_양산_아동급식카드_2건이_한묶음으로_병합되고_양산신문이_대표():
    """12/4 아침 실사례: 양산 아동급식카드 개편 2건(양산신문 + 구글알리미 부산일보)이 1묶음으로 합쳐진다."""
    ys = Article(
        title="내년부터 아동급식카드 이용체계 개편한다",
        url="http://www.yangsanilbo.com/news/1",
        source="양산신문",
        summary="양산시가 내년부터 결식아동 급식카드 이용체계를 대폭 개편해 배달앱 결제와 가맹점 확대를 추진한다. " * 4,
    )
    ys.category, ys.importance, ys.scope = "welfare_care", 5, "gyeongnam"

    busan_alert = Article(
        title="양산 아동급식카드 확 바뀐다…배달앱 결제도 가능 - 부산일보",
        url="https://www.google.com/url?rct=j&sa=t&url=https://www.busan.com/1&ct=ga",
        source="구글알리미-양산",
        summary="양산시가 아동급식카드 결제 시스템을 개편해 내년부터 배달앱 결제를 도입한다고 밝혔다. 짧은 미리보기.",
    )
    busan_alert.category, busan_alert.importance, busan_alert.scope = "welfare_care", 5, "gyeongnam"

    sections = build_sections([busan_alert, ys], active_sections={5}, min_importance=4)
    assert len(sections) == 1
    assert len(sections[0].groups) == 1
    group = sections[0].groups[0]
    assert group.primary.source == "양산신문"
    assert [a.source for a in group.related] == ["구글알리미-양산"]
    assert group.related[0].title == "양산 아동급식카드 확 바뀐다…배달앱 결제도 가능 - 부산일보"


def test_오병합_방지_서로_다른_도의회_시의회_교육청_기사는_묶이지_않는다():
    """서로 다른 의원·안건의 도의회/시의회 기사, 서로 다른 경남교육청 기사, 서로 다른 지자체 국비 기사는 분리 유지된다."""
    articles = [
        _article("경남도의회 A의원 예산 지적", "regional_politics", 5, "gyeongnam"),
        _article("경남도의회 B의원 조례 발의", "regional_politics", 5, "gyeongnam"),
        _article("유계현 도의원, 경남 대학지원체계 운영 근거 마련", "regional_politics", 5, "gyeongnam"),
        _article("진상락 경남도의원 “경남 산업발전 이끈 숙련기술인, 예우 받아야”", "regional_politics", 5, "gyeongnam"),
        _article("경남도,내년 국비 12조1826억 원 확보…역대 최대", "regional_politics", 5, "gyeongnam"),
        _article("거제, 내년 주요 사업 국비 2746억원 확보…교통·조선산업에 집중", "regional_politics", 4, "gyeongnam"),
        _article("‘학교용지부담금 갈등’ 일단락… 경남교육청 예산은 53억 삭감", "youth", 5, "gyeongnam"),
        _article("경남교육청, 학교운동부 투명성·안전 강화 연수 교육", "youth", 5, "gyeongnam"),
        _article("경남교육청, 이주배경 학생 맞춤형 진학 상담 운영 - 전국매일신문", "gender_minority", 5, "gyeongnam"),
    ]
    sections = build_sections(articles, active_sections=PHASE1_ACTIVE, min_importance=4, max_items=None)
    total_groups = sum(len(s.groups) for s in sections)
    assert total_groups == len(articles)


def test_분량제한과_섹션정렬에서_본문없는_영상기사는_같은중요도_일반기사보다_후순위():
    """같은 중요도에서는 본문 없는 유튜브 영상(MBC경남)이 본문 있는 일반 기사보다 뒤로 밀린다."""
    mbc_video = Article(
        title="강일 병원 휴업 장기화 주민 불편 가중",
        url="https://www.youtube.com/watch?v=mbc_no_body",
        source="MBC경남",
        summary="",
    )
    mbc_video.category, mbc_video.importance, mbc_video.scope = "welfare_care", 4, "gyeongnam"

    paper1 = Article(
        title="경남도, 겨울철 취약계층 난방비 긴급 지원 확대",
        url="https://www.idomin.com/news/101",
        source="경남도민일보",
        summary="경상남도가 겨울철 취약계층을 위해 긴급 난방비 지원을 확대하기로 했다. " * 4,
    )
    paper1.category, paper1.importance, paper1.scope = "welfare_care", 4, "gyeongnam"

    paper2 = Article(
        title="창원시 노인 돌봄 인력 처우 개선 대책 발표",
        url="https://www.gnnews.co.kr/news/102",
        source="경남일보",
        summary="창원시가 지역 노인 돌봄 종사자들의 임금과 근무환경 개선 대책을 내놓았다. " * 4,
    )
    paper2.category, paper2.importance, paper2.scope = "welfare_care", 4, "gyeongnam"

    # 분량 제한(max_items=2)에 걸리면 본문 없는 영상 기사가 먼저 밀리고 일반 기사 2건이 선택된다
    capped = build_sections([mbc_video, paper1, paper2], active_sections={5}, min_importance=4, max_items=2)
    assert {g.primary.source for g in capped[0].groups} == {"경남도민일보", "경남일보"}
    assert "MBC경남" not in {g.primary.source for g in capped[0].groups}

    # 분량 제한이 없어도 섹션 내 순서에서 본문 없는 영상 기사가 일반 기사 뒤에 배치된다
    uncapped = build_sections([mbc_video, paper1, paper2], active_sections={5}, min_importance=4, max_items=None)
    assert uncapped[0].groups[-1].primary.source == "MBC경남"

    # 단, 중요도가 더 높은(5점) 영상 기사는 중요도 4점 일반 기사보다 우선순위를 유지한다
    mbc_video.importance = 5
    higher_video = build_sections([mbc_video, paper1], active_sections={5}, min_importance=4, max_items=1)
    assert [g.primary.source for g in higher_video[0].groups] == ["MBC경남"]


def test_방송원고_추출된_KBS경남_영상은_본문충분_기사로_인정된다():
    """KBS경남 유튜브 기사라도 [앵커]·[리포트] 원고가 추출됐으면 본문 있는 기사로 정상 대우한다."""
    kbs_with_script = Article(
        title="BNK 경남·부산은행 합병 검토…지역 금융 흔들",
        url="https://www.youtube.com/watch?v=0EZblgogbCc",
        source="KBS경남",
        summary="[앵커] BNK금융지주가 경남은행과 부산은행 합병 가능성을 공식 검토하기로 했습니다. " * 4,
    )
    kbs_with_script.category, kbs_with_script.importance, kbs_with_script.scope = "labor", 5, "gyeongnam"

    mbc_empty = Article(
        title="도의회 경남·부산은행 합병 추진 중단 건의안 채택",
        url="https://www.youtube.com/watch?v=mbc_empty",
        source="MBC경남",
        summary="",
    )
    mbc_empty.category, mbc_empty.importance, mbc_empty.scope = "labor", 5, "gyeongnam"

    sections = build_sections([mbc_empty, kbs_with_script], active_sections={1}, min_importance=4)
    assert len(sections) == 1
    assert len(sections[0].groups) == 1
    assert sections[0].groups[0].primary.source == "KBS경남"


def test_비교용_정규화는_한글단위숫자_금액쉼표_별표기호를_정리한다():
    """7천8백억·7,866억·7866억 원 및 가운뎃점 대용 * 기호가 일관되게 정규화된다."""
    assert (
        normalize_title_for_comparison('경남도의회 "법정*의무경비 7천8백억원 미편성"')
        == "경남도의회 법정 의무경비 7800억원 미편성"
    )
    assert (
        normalize_title_for_comparison("필수경비 7,866억 원 미편성…경남도의회 질타")
        == "필수경비 7866억원 미편성 경남도의회 질타"
    )


def test_12월8일_회차내_같은사건_7개_사례가_각각_한묶음으로_통합된다():
    """12/7~12/8 중복 발송된 7개 사건은 한 회차 안에서 각각 1묶음으로 통합된다."""
    cases = [
        (
            "regional_politics",
            [
                "필수경비 7866억 원 미편성…경남도의회 ‘돌려막기 예산’ 질타",
                '경남도의회 "법정*의무경비 7천8백억원 미편성"',
                "“경남도, 돌려막기식 예산 편성… 재정 부담·사업 차질 우려”",
                "경남도의회, 내년 예산안 의무경비 부족 문제 집중 추궁 - 재경일보",
            ],
        ),
        (
            "regional_politics",
            [
                "사천공항, 국제공항으로 승격 할려나?",
                "사천공항 ‘제7차 공항 개발 종합계획’ 반영… 국제공항 기능 갖춘다",
                "사천공항 세관·출입국 시설 설치…‘지방공항 살리기’ 시동",
            ],
        ),
        (
            "welfare_care",
            [
                '경남도, 병원선 법적 지위 확보 개정안 추진…"의료 취약지 지원 강화"',
                "50년 섬 진료했지만 의료기관 아니다…경남도 공동 대응",
                "경남도 ‘병원선’ 운영, 전남광주·충남과 협의체 구성",
            ],
        ),
        (
            "labor",
            [
                "12월 8일부터 지방노동감독 본격 시행 “경남도가 노동권·현장 안전 직접 챙기겠습니다”",
                "내일부터 지방노동감독관 활동…서울 등 5개 지역서 332곳 감독 - 한겨레",
                "지방노동감독제, 경남서 첫발… 관리 사각지대 해소 기대",
            ],
        ),
        (
            "regional_politics",
            [
                "나동연 양산시장 사법리스크 해소, 민선 9기 시정 '박차'",
                "'선거법 무혐의’ 나동연 양산시장 “경제회복·시민통합 매진”",
            ],
        ),
        (
            "labor",
            [
                "경남도·창원시·진보당, 경남은행·부산은행 합병 반대…지역금융 독립성 보장 촉구",
                "경남도, BNK 은행 통합 검토에 '사회적 약속' 꺼냈다…금고 맡긴 지자체 2곳 한목소리",
            ],
        ),
        (
            "regional_politics",
            [
                "구단 쇄신·성적 부진 때마다 감독만 교체하는 경남FC",
                "“경남FC 개혁 방안 마련해 이달 공개하라”",
            ],
        ),
    ]

    for category, titles in cases:
        articles = [_article(t, category, 5, "gyeongnam") for t in titles]
        sections = build_sections(articles, active_sections=PHASE1_ACTIVE, min_importance=4, max_items=None)
        total_groups = sum(len(s.groups) for s in sections)
        assert total_groups == 1, f"1묶음으로 통합되어야 함: {titles}"


def test_오병합_방지_경남은행_개인정보보호_캠페인과_BNK_통합_검토는_분리된다():
    """같은 기관(경남은행)이라도 개인정보보호 캠페인과 BNK 은행 통합 검토는 절대 묶이지 않는다."""
    articles = [
        _article("경남은행, 전 임직원 대상 개인정보보호 실천 캠페인", "labor", 4, "gyeongnam"),
        _article(
            "경남도, BNK 은행 통합 검토에 '사회적 약속' 꺼냈다…금고 맡긴 지자체 2곳 한목소리",
            "labor",
            5,
            "gyeongnam",
        ),
        _article("경남도의회 교육위, 내년 교육청 예산안 심사", "regional_politics", 4, "gyeongnam"),
        _article("경남도의회 건설소방위, 내년 교통건설국 예산안 심사", "regional_politics", 4, "gyeongnam"),
    ]
    sections = build_sections(articles, active_sections=PHASE1_ACTIVE, min_importance=4, max_items=None)
    total_groups = sum(len(s.groups) for s in sections)
    assert total_groups == len(articles)


def test_시군_총량_상한이_5개_시군_합산을_8건으로_제한하고_노동_4점_기사를_보호한다():
    """시군 5곳에 5점 기사가 몰려도 전체 8건(지역당 1~3건)을 넘지 않고 핵심 노동 4점 기사를 지킨다."""
    from src.keyword_boost import load_keywords

    settings = load_keywords()
    assert settings["sigun_min_per_region"] == 1
    assert settings["sigun_max_per_region"] == 3
    assert settings["sigun_max_total"] == 8
    assert DEFAULT_SIGUN_MIN_PER_REGION == 1
    assert DEFAULT_SIGUN_MAX_PER_REGION == 3
    assert DEFAULT_SIGUN_MAX_TOTAL == 8

    # 5개 시군에 각 4건씩 5점 시군 기사(= 총 20건)
    sigun_topics = ["도로 확장", "주차장 신설", "도서관 개관", "청사 이전"]
    sigun_articles = [
        _article(f"{region} {topic}", "regional_politics", 5, "gyeongnam")
        for region in ("양산", "김해", "진주", "창원", "거제")
        for topic in sigun_topics
    ]
    # 매일노동뉴스 4점 핵심 노동 기사 7건
    labor_titles = [
        "철도노조 총파업 직전 교섭 중단…임금·안전 이견",
        "민주노총 위원장 후보, 한화오션 원청교섭 쟁취 공약",
        "업무상 질병 추정제 법안 국회 소위 통과",
        "고 임가현 방사선사 유족·병원 최종 합의",
        "택배 과로사 방지 사회적 합의 이행 점검",
        "조선업 하청 물량팀 임금체불 대책 촉구",
        "공공기관 비정규직 정규직 전환 평가 토론회",
    ]
    labor_articles = [_article(t, "labor", 4, "national") for t in labor_titles]

    sections = build_sections(
        sigun_articles + labor_articles,
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=15,
        min_per_section=3,
        max_per_section=10,
        sigun_min_per_region=settings["sigun_min_per_region"],
        sigun_max_per_region=settings["sigun_max_per_region"],
        sigun_max_total=settings["sigun_max_total"],
    )

    sigun = _sigun(sections)
    assert sigun is not None
    assert len(sigun.groups) == 8
    for _region, groups in sigun.subsections:
        assert 1 <= len(groups) <= 3

    labor = next(s for s in sections if s.number == 1)
    assert len(labor.groups) == 7

    # 1단계 최소 보장 중에도 sigun_max_total을 절대 넘지 않는다
    tight = build_sections(
        sigun_articles,
        active_sections=PHASE1_ACTIVE,
        max_items=40,
        sigun_min_per_region=1,
        sigun_max_per_region=3,
        sigun_max_total=3,
    )
    assert len(_sigun(tight).groups) == 3


def test_other_카테고리는_제목에_시군_키워드가_있을_때만_시군_소식에_배정한다():
    """other 카테고리는 요약에 시군 지명이 스쳐 지나가도 시군 소식에 넣지 않고, 제목에 직접 있을 때만 배정한다."""
    national_other = _article("조희대 대법원장 탄핵소추안 국회 논의", "other", 4, "national")
    national_other.summary = "전국 법원 가운데 창원지법과 진주지원 판사들도 의견을 냈다."
    assert find_sigun_section_region(national_other) is None

    title_other = _article("김해시 시내버스 노선 전면 개편", "other", 4, "gyeongnam")
    title_other.summary = "내달부터 시행된다."
    assert find_sigun_section_region(title_other) == "김해"

    # regional_politics는 기존대로 제목→요약 순서로 시군 판정 유지
    reg_pol = _article("시의회 임시회 개회…예산안 심사 착수", "regional_politics", 4, "gyeongnam")
    reg_pol.summary = "양산시의회가 10일부터 임시회를 열고 추경안을 심사한다."
    assert find_sigun_section_region(reg_pol) == "양산"

    sections = build_sections([national_other, title_other, reg_pol])
    assert _sigun_titles(sections) == {
        "양산": ["시의회 임시회 개회…예산안 심사 착수"],
        "김해": ["김해시 시내버스 노선 전면 개편"],
    }


def test_언론_한자_약어_정규화가_가운뎃점_축약과_맞물려_확장된다():
    """'부산·경남銀' 같은 언론 한자 약어가 비교 전용 정규화에서 '부산은행 경남은행'으로 확장된다."""
    norm = normalize_title_for_comparison("부산·경남銀 통합 논의 속도…부울경 메가뱅크 구상")
    assert "부산은행 경남은행" in norm
    assert "銀" not in norm
    assert normalize_title_for_comparison("창원市, 경남道와 협의…檢 수사 촉구") == "창원시 경남도와 협의 검찰 수사 촉구"


def test_12월10일_회차내_본문핵심어_띄어쓰기_중복_4개_사건이_한묶음으로_통합된다():
    """12/9~12/10 회차 내 동시 발송 4개 사건(한은 청년 보고서 4건[사설 포함], 344억 필수의료, 철도파업 띄어쓰기, 체육시설 454/912억)이 각각 1묶음으로 통합된다."""
    # 1. 한국은행 경남 청년 일자리 보고서 4건 (사설 1 + 스트레이트 3)
    bok_articles = [
        Article(
            title="경남 청년 일자리 질 개선 됐지만…학력별 엇갈림 뚜렷",
            url="https://example.com/bok/1",
            source="경남일보",
            summary=(
                "경남 청년층 취업자가 반등하고 일자리의 질도 개선됐지만 학력별 엇갈림이 뚜렷하다. "
                "한국은행 경남본부가 발표한 ‘경남 청년층의 일자리의 질 분석 및 시사점’ 보고서에 따르면 "
                "근로시간과 일자리 질 지수가 전문대와 4년제 졸업자 간 상반된 흐름을 보였다."
            ),
            category="youth",
            importance=5,
            scope="gyeongnam",
        ),
        Article(
            title="경남 청년 취업자 반등…전문대·4년제 ‘희비 교차’",
            url="https://example.com/bok/2",
            source="KBS경남",
            summary=(
                "[앵커] 조선과 방산 호황 속에 경남 청년 취업자 수가 반등했습니다. "
                "한국은행 경남본부가 고용형태와 근로시간 등을 토대로 일자리의 질을 분석했는데 "
                "학력별로 엇갈렸습니다. 전문대 졸업자 일자리 질 지수는 반등한 반면 4년제는 부진했습니다."
            ),
            category="youth",
            importance=5,
            scope="gyeongnam",
        ),
        Article(
            title="제조업 호황의 그늘… 고학력 청년 못 품는 경남",
            url="https://example.com/bok/3",
            source="경남신문",
            summary=(
                "조선·방위산업 호황 속에 경남 청년층 취업자는 30만4000명으로 늘었지만 "
                "4년제 대학 졸업 고학력 청년은 최근 3년간 3만8000명이 순유출됐다. "
                "한국은행 경남본부가 발표한 보고서에 따르면 학력별 일자리 질은 상반된 흐름을 보였다."
            ),
            category="youth",
            importance=5,
            scope="gyeongnam",
        ),
        Article(
            title="[사설] 청년 떠나는 경남, 근본 처방 서둘러야",
            url="https://example.com/bok/4",
            source="경남신문",
            summary=(
                "경남이 조선·방위산업 호황 속에 고학력 청년 순유출 규모가 전국 최대를 기록했다. "
                "한국은행 경남본부의 경남 청년층 일자리 보고서에 따르면 도내 청년층 취업자는 "
                "30만4000명으로 늘었지만 4년제 이상 고학력 청년은 최근 3년간 3만8000명이 순유출됐다."
            ),
            category="youth",
            importance=4,
            scope="gyeongnam",
        ),
    ]
    sec_bok = build_sections(bok_articles, active_sections=PHASE1_ACTIVE, min_importance=4, max_items=None)
    assert sum(len(s.groups) for s in sec_bok) == 1
    assert len(sec_bok[0].groups[0].all_articles) == 4

    # 2. 경남도 344억 필수의료·건강의료국 2건
    med_articles = [
        Article(
            title="경남도, 지역에 필요한 의료 직접 설계한다 “투자계획부터 조직개편까지 필수의료 체계 재정비”",
            url="https://example.com/med/1",
            source="구글뉴스-경남도",
            summary=(
                "경남도가 지역 의료공백 해소를 위해 344억 원 규모의 지역주도 의료공백 해소 지원사업 "
                "투자계획을 마련하고 내년 1월 건강의료국 신설 등 조직개편을 단행한다."
            ),
            category="welfare_care",
            importance=5,
            scope="gyeongnam",
        ),
        Article(
            title="경남도, '지역 주도' 의료공백 해소 본격화",
            url="https://example.com/med/2",
            source="구글뉴스-경남도",
            summary=(
                "경남도는 344억 원 규모의 지역주도 의료공백 해소 지원사업 투자계획을 수립하고 "
                "전담 행정조직을 건강의료국으로 개편한다고 밝혔다."
            ),
            category="welfare_care",
            importance=5,
            scope="gyeongnam",
        ),
    ]
    sec_med = build_sections(med_articles, active_sections=PHASE1_ACTIVE, min_importance=4, max_items=None)
    assert sum(len(s.groups) for s in sec_med) == 1

    # 3. 경남도 철도파업 비상수송대책상황실 vs 비상수송대책 상황실 (띄어쓰기 차이, 요약 없음)
    rail_articles = [
        Article(
            title="경남도, 철도파업 비상수송대책상황실 운영…예비차량 68대 준비",
            url="https://example.com/rail/1",
            source="구글뉴스-경남도",
            summary="",
            category="labor",
            importance=5,
            scope="both",
        ),
        Article(
            title="12월 10일 철도노조 파업예고…경남도 비상수송대책 상황실 운영",
            url="https://example.com/rail/2",
            source="구글뉴스-경남도",
            summary="",
            category="labor",
            importance=5,
            scope="both",
        ),
    ]
    sec_rail = build_sections(rail_articles, active_sections=PHASE1_ACTIVE, min_importance=4, max_items=None)
    assert sum(len(s.groups) for s in sec_rail) == 1

    # 4. 경남 생활체육시설 국비 454억(국민체육센터) vs 912억
    sports_articles = [
        Article(
            title="경남 내 국민체육센터 추가 건립·노후 체육시설 개선 탄력…내년 국비 454억 확보",
            url="https://example.com/sports/1",
            source="경남도민일보",
            summary=(
                "경남도는 문화체육관광부 주관 2027 국민체육센터 건립 지원 공모에 창원·거제·거창 3개소, "
                "공공체육시설 개보수 공모에 47개 시설이 각각 선정됐다고 밝혔다."
            ),
            category="regional_politics",
            importance=5,
            scope="gyeongnam",
        ),
        Article(
            title="경남 생활체육시설 확충에 912억 원 투입… 국비 역대 최대",
            url="https://example.com/sports/2",
            source="경남신문",
            summary=(
                "경상남도가 내년도 생활체육시설 확충사업에 국비 454억 원을 확보해 총 912억 원을 투입한다. "
                "국민체육센터 3곳을 건립하고 노후 공공체육시설 47곳을 개보수한다."
            ),
            category="regional_politics",
            importance=5,
            scope="gyeongnam",
        ),
    ]
    sec_sports = build_sections(sports_articles, active_sections=PHASE1_ACTIVE, min_importance=4, max_items=None)
    assert sum(len(s.groups) for s in sec_sports) == 1


def test_12월10일_오병합_방지_별개_교육청_보도자료와_철도파업_잠정합의는_분리된다():
    """별개 교육청 보도자료, 철도파업 예고 vs 잠정 합의, 저작권 고지만 같은 무관 기사는 절대 묶지 않는다."""
    footer = "< 경남신문의 콘텐츠는 저작권법의 보호를 받는 바, 무단전재·크롤링·복사·재배포를 금합니다. > 홍길동 기자의 다른기사 검색"
    articles = [
        Article(
            title="경남교육청, 미래 산업 변화에 대응하는 직업교육 역량 강화",
            url="https://example.com/guard/1",
            source="경남교육청",
            summary="경상남도교육청은 진주에서 직업계고 취업 담당자 역량 강화 연수와 직업교육 혁신지구 성과나눔회를 열어 우수 사례를 공유했다.",
            category="youth",
            importance=4,
            scope="gyeongnam",
        ),
        Article(
            title="경남교육청, 모두가 함께 성장하는 통합교육 지원 강화",
            url="https://example.com/guard/2",
            source="경남교육청",
            summary="경상남도교육청은 대회의실에서 특수교육 대상 학생을 위한 통합교육지원단 성과 나눔회를 열어 우수 사례를 공유했다.",
            category="youth",
            importance=4,
            scope="gyeongnam",
        ),
        Article(
            title="경남도, 철도파업 비상수송대책상황실 운영…예비차량 68대 준비",
            url="https://example.com/guard/3",
            source="구글뉴스-경남도",
            summary="전국철도노조 총파업 예고에 따라 경남도가 비상수송대책 상황실을 운영하고 예비차량 68대를 투입한다.",
            category="labor",
            importance=5,
            scope="both",
        ),
        Article(
            title="철도노사 총파업 9시간 앞두고 잠정 합의…10일 총파업 유보",
            url="https://example.com/guard/4",
            source="경남신문",
            summary="철도노조가 총파업 예고 9시간을 앞두고 한국철도공사와 안전인력 충원·승진제도 개선에 잠정 합의해 10일 총파업을 유보했다.",
            category="labor",
            importance=5,
            scope="both",
        ),
        Article(
            title="인제대, 마약류 중독자 사회복귀 지원 방안 논의",
            url="https://example.com/guard/5",
            source="경남신문",
            summary=f"인제대 사회복지학과가 마약류 중독자 사회복귀 지원 방안을 논의했다. {footer}",
            category="welfare_care",
            importance=4,
            scope="gyeongnam",
        ),
        Article(
            title="'여러 비위 의혹' 경남경찰청 간부… 경찰, 강제수사 착수",
            url="https://example.com/guard/6",
            source="경남신문",
            summary=f"대전경찰청이 여러 비위 의혹을 받는 경남경찰청 간부에 대해 강제수사에 착수했다. {footer}",
            category="welfare_care",
            importance=4,
            scope="gyeongnam",
        ),
    ]
    sections = build_sections(articles, active_sections=PHASE1_ACTIVE, min_importance=4, max_items=None)
    assert sum(len(s.groups) for s in sections) == len(articles)


def test_같은_중요도에서는_본문길이가_아니라_대응필요도_순서로_정렬되고_분량제한에서_우선한다():
    """같은 5점 내에서는 1,200자 보도자료(none)보다 83자 도의회 예산 삭감(medium)과 high 기사가 우선한다."""
    long_press_1 = Article(
        title="경남도, 지역 관광 축제 홍보 계획 수립",
        url="https://example.com/sort/press1",
        source="경남도청",
        summary="경상남도가 내년도 관광 축제 홍보 계획을 발표하며 다양한 체험 프로그램을 운영한다. " * 30,
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
        response_needed="none",
    )
    long_press_2 = Article(
        title="경남도, 공공청사 에너지 절감 캠페인 추진",
        url="https://example.com/sort/press2",
        source="경남도청",
        summary="경상남도가 도내 공공청사를 대상으로 에너지 절감 캠페인을 연중 추진한다고 밝혔다. " * 30,
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
        response_needed="none",
    )
    short_budget_cut = Article(
        title="경남도 내년 예산안 31개 사업 55억 삭감·4개 사업 17억 증액 - 연합뉴스",
        url="https://example.com/sort/budget",
        source="구글알리미-경남도의회",
        summary="(창원=연합뉴스) 이정훈 기자 = 경남도의회 도청 소관 예결위는 9일 경남도가 제출한 14조7368억원 규모 내년도 예산안 중 31개 사업 55억원을 삭감했다.",
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
        response_needed="medium",
    )
    high_urgent = Article(
        title="주외숙 경남도의원 2심서도 직 상실형 선고",
        url="https://example.com/sort/high",
        source="경남일보",
        summary="공직선거법 위반 혐의로 기소된 주외숙 경남도의원이 항소심에서도 당선무효형을 선고받았다. " * 2,
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
        response_needed="high",
    )

    # 분량 제한(max_items=2) 시 high → medium 순으로 살아남고 1,200자 none 보도자료는 밀린다
    capped = build_sections(
        [long_press_1, long_press_2, short_budget_cut, high_urgent],
        active_sections={6},
        min_importance=4,
        max_items=2,
    )
    assert [g.primary.url for g in capped[0].groups] == [
        "https://example.com/sort/high",
        "https://example.com/sort/budget",
    ]

    # 전체 정렬 순서도 high > medium > none 순이다
    uncapped = build_sections(
        [long_press_1, short_budget_cut, high_urgent],
        active_sections={6},
        min_importance=4,
        max_items=None,
    )
    assert [g.primary.url for g in uncapped[0].groups] == [
        "https://example.com/sort/high",
        "https://example.com/sort/budget",
        "https://example.com/sort/press1",
    ]

    # 같은 사건 묶음 내 대표 기사 선정(_primary_sort_key)은 기존대로 본문이 충실한 기사를 대표로 고른다
    same_short = Article(
        title="경남도 내년 예산안 31개 사업 55억 삭감 - 연합뉴스",
        url="https://example.com/same/short",
        source="구글알리미-경남도의회",
        summary="(창원=연합뉴스) 경남도의회 예결위가 31개 사업 55억원을 삭감했다. 짧은 미리보기 85자 수준.",
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
        response_needed="high",
    )
    same_rich = Article(
        title="경남도 내년 예산안 31개 사업 55억 삭감…도의회 예결위 수정 의결",
        url="https://example.com/same/rich",
        source="경남도민일보",
        summary="경남도의회 도청 소관 예산결산특별위원회가 내년도 경남도 예산안에서 31개 사업 55억 원을 삭감하고 4개 사업 17억 원을 증액했다. " * 4,
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
        response_needed="medium",
    )
    grouped = build_sections([same_short, same_rich], active_sections={6}, min_importance=4, max_items=None)
    assert len(grouped[0].groups) == 1
    assert grouped[0].groups[0].primary.source == "경남도민일보"


def test_본문보완_후_정의당_연대정당_섹션_재검증이_노동당녹색당_이동과_비연대정당_제외_빈섹션_정리를_수행한다():
    """Step 5-b 원문 보완 직후 정의당·연대정당 오분류 기사는 노동당·녹색당만 9번으로 유지/이동하고 진보당·타 정당은 제외된다."""
    # 1. Step 5 시점에는 요약이 비어 있어 정의당 전국(8)에 임시 배치된 3건 + 정의당 경남(7) 정상 1건 + 연대정당(9) 임시 1건
    labor_party_misplaced = Article(
        title="기후·노동 공동행동 제안 발표",
        url="https://example.com/jp/labor-party",
        source="구글알리미-정의당",
        summary="",
        category="justice_party",
        importance=4,
        scope="national",
    )
    sonsol = Article(
        title="손솔, 법관 집단행동 내막 공개…탄핵 반대 동참 40%뿐 - OBC 더원방송",
        url="https://example.com/jp/sonsol",
        source="구글알리미-정의당",
        summary="",
        category="justice_party",
        importance=4,
        scope="national",
    )
    unrelated = Article(
        title="Reform Party budget briefing",
        url="https://example.com/jp/reform",
        source="구글알리미-정의당",
        summary="",
        category="justice_party",
        importance=4,
        scope="national",
    )
    allied_misplaced_joguk = Article(
        title="국회 본회의 현안 입장 발표",
        url="https://example.com/allied/joguk",
        source="구글알리미",
        summary="",
        category="allied_parties",
        importance=4,
        scope="national",
    )
    real_jp_gn = Article(
        title="정의당 경남도당, 공공의료 확충 촉구 논평",
        url="https://example.com/jp/real",
        source="경남도민일보",
        summary="정의당 경남도당이 서부의료원 조속 착공을 촉구하는 논평을 발표했다. " * 3,
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )

    sections = build_sections(
        [labor_party_misplaced, sonsol, unrelated, allied_misplaced_joguk, real_jp_gn],
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=None,
    )
    assert [s.number for s in sections] == [7, 8, 9]

    # 2. Step 5-b 본문 보완 시뮬레이션
    labor_party_misplaced.summary = "노동당과 녹색당이 기후·노동 공동행동을 제안하는 공식 성명을 발표했다."
    labor_party_misplaced.body_fetched = True
    sonsol.summary = "손솔 진보당 의원은 8일 국회 법사위 긴급현안질의에서 법관 내부 표결 수치를 공개했다."
    sonsol.body_fetched = True
    unrelated.summary = "개혁신당 지도부가 국회에서 내년도 예산안 관련 기자회견을 열고 입장을 밝혔다."
    unrelated.body_fetched = True
    allied_misplaced_joguk.summary = "조국혁신당 원내대표가 국회 본회의 현안에 대한 공식 입장을 밝혔다."
    allied_misplaced_joguk.body_fetched = True

    # 3. 재검증 실행: 노동당→연대정당(9) 이동, 진보당·개혁신당·조국혁신당→제외(other), 빈 정의당 전국(8) 섹션 제거
    revalidated = revalidate_justice_party_sections(sections)
    assert [s.number for s in revalidated] == [7, 9]

    jp_gn = next(s for s in revalidated if s.number == 7)
    assert [g.primary.url for g in jp_gn.groups] == ["https://example.com/jp/real"]

    allied = next(s for s in revalidated if s.number == 9)
    assert [g.primary.url for g in allied.groups] == ["https://example.com/jp/labor-party"]
    assert labor_party_misplaced.category == "allied_parties"
    assert sonsol.category == "other"
    assert unrelated.category == "other"
    assert allied_misplaced_joguk.category == "other"


def test_대표기사_본문보완_실패시_묶음내_정상본문_기사로_대표를_자동_교체한다():
    """Step 5-b에서 대표 기사가 보안 차단 등으로 짧은 미리보기에 머무르면, 묶음 내 정상 본문 기사로 교체한다."""
    # 시나리오 1: 관련 기사에 이미 200자 이상 정상 본문이 있는 경우 → 즉시 교체
    blocked_primary = Article(
        title="경남도·교육청 예산 심사서 드러난 재정 민낯…인건비·기관 팽창 집중 추궁",
        url="https://www.kukinews.com/article/view/1",
        source="구글알리미-경남도의회",
        summary="예산 심사에서 인건비와 기관 팽창 문제가 제기됐다.",
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
    )
    healthy_related = Article(
        title="경남도의회 예결특위, 경남도·교육청 예산 심사서 인건비 팽창 추궁",
        url="https://www.idomin.com/news/articleView.html?idxno=1",
        source="경남도민일보",
        summary=(
            "경남도의회 예산결산특별위원회가 내년도 경남도 및 경남교육청 본예산안 종합심사에서 "
            "인건비 증가와 출자·출연기관 규모 확대에 따른 재정 부담을 집중 추궁했다. " * 3
        ),
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    group_ready = ArticleGroup(primary=blocked_primary, related=[healthy_related])

    # 시나리오 2: 관련 기사도 짧지만 enrich_fn 본문 보완에 성공하는 경우 → 보완 후 교체
    blocked_primary_2 = Article(
        title="창원 산단 노동자 안전대책 촉구 기자회견",
        url="https://www.kukinews.com/article/view/2",
        source="구글알리미-경남노동",
        summary="창원 산단 안전대책을 촉구했다.",
        category="labor",
        importance=5,
        scope="gyeongnam",
    )
    enrichable_related = Article(
        title="창원국가산단 노동계, 중대재해 안전대책 마련 촉구",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=2",
        source="경남신문",
        summary="창원 산단 안전대책 짧은 소개글",
        category="labor",
        importance=4,
        scope="gyeongnam",
    )
    untouched_related = Article(
        title="창원 산단 노조 안전 점검 요구",
        url="https://www.gnnews.co.kr/news/articleView.html?idxno=3",
        source="경남일보",
        summary="짧은 소개글",
        category="labor",
        importance=4,
        scope="gyeongnam",
    )
    group_enrich = ArticleGroup(
        primary=blocked_primary_2,
        related=[enrichable_related, untouched_related],
    )

    sections = [
        Section(
            number=6,
            name="경남 지역 정치·선거",
            emoji="🗳",
            articles=group_ready.all_articles,
            groups=[group_ready],
        ),
        Section(
            number=1,
            name="노동·파업·산재",
            emoji="💼",
            articles=group_enrich.all_articles,
            groups=[group_enrich],
        ),
    ]

    enriched_urls: list[str] = []

    def fake_enrich(cands: list[Article]) -> None:
        for cand in cands:
            enriched_urls.append(cand.url)
            if cand.url == enrichable_related.url:
                cand.summary = "창원국가산단 노동계가 중대재해 예방을 위한 현장 안전대책 강화를 촉구했다. " * 5
                cand.body_fetched = True

    replaced = replace_failed_primary_articles(sections, enrich_fn=fake_enrich)

    assert replaced == 2
    # 시나리오 1: 이미 본문이 충분한 경남도민일보가 대표로 승격되고 기존 쿠키뉴스는 related로 이동
    assert group_ready.primary is healthy_related
    assert group_ready.related == [blocked_primary]
    assert sections[0].articles[0] is healthy_related

    # 시나리오 2: 보완에 성공한 경남신문이 대표로 승격되고, 성공 즉시 나머지 관련 기사 보완을 멈춤
    assert group_enrich.primary is enrichable_related
    assert group_enrich.related == [blocked_primary_2, untouched_related]
    assert enriched_urls == [enrichable_related.url]
    assert sections[1].articles[0] is enrichable_related


def test_대표기사_본문이_이미_충분하면_교체하지_않는다():
    """대표 기사가 이미 충분한 본문(또는 보완 성공)을 가졌으면 관련 기사로 교체하거나 추가 보완하지 않는다."""
    ok_primary = Article(
        title="경남도, 내년도 복지 예산 확대",
        url="https://www.idomin.com/news/10",
        source="경남도민일보",
        summary="경남도가 내년도 복지 예산을 대폭 확대해 취약계층 돌봄을 강화한다. " * 6,
        category="welfare_care",
        importance=5,
        scope="gyeongnam",
    )
    other = Article(
        title="경남도 복지 예산안 편성",
        url="https://www.knnews.co.kr/news/11",
        source="경남신문",
        summary="경남도 복지 예산안이 편성됐다. " * 10,
        category="welfare_care",
        importance=4,
        scope="gyeongnam",
    )
    group = ArticleGroup(primary=ok_primary, related=[other])
    section = Section(number=5, name="복지·돌봄", emoji="🤝", articles=group.all_articles, groups=[group])

    called = []
    replaced = replace_failed_primary_articles([section], enrich_fn=lambda cands: called.extend(cands))
    assert replaced == 0
    assert group.primary is ok_primary
    assert called == []


def test_other_분류라도_중요도4점이상_대응높음_핵심사건은_안전망으로_발송섹션에_포함된다():
    """other 분류 중 importance>=4 & response_needed=='high'만 6번 섹션에 안전망 배치하고, medium/none 및 3점은 제외한다."""
    # 1. 12/14~15 실사례: 대법원 내란 첫 유죄 확정(5점·high·other·national) 2건 → 6번 섹션 1묶음으로 구제
    supreme_1 = Article(
        title="대법원, 이상민 전 장관 내란 혐의 징역 9년 확정…내란 첫 유죄 확정",
        url="https://www.hani.co.kr/news/1",
        source="한겨레",
        summary="대법원이 이상민 전 행정안전부 장관의 내란 중요임무 종사 혐의에 대해 징역 9년을 확정했다. " * 3,
        category="other",
        importance=5,
        scope="national",
        response_needed="high",
    )
    supreme_2 = Article(
        title="이상민 전 장관 내란 혐의 징역 9년 대법원 확정",
        url="https://www.pressian.com/pages/articles/2",
        source="프레시안",
        summary="이상민 전 장관에 대한 대법원의 징역 9년 확정 판결이 내려지며 내란 사건 첫 유죄가 확정됐다. " * 3,
        category="other",
        importance=5,
        scope="national",
        response_needed="high",
    )
    # 2. 12/22 실사례: importance=4 & response_needed='high' (other·both) → 6번 섹션으로 구제
    other_4_high_both = Article(
        title="정혜경 의원·시민사회단체 ‘초광역특구법 제정 중단하라’",
        url="https://www.idomin.com/news/3",
        source="경남도민일보",
        summary="정부가 추진하는 초광역특구 조성사업에 노동·농민·환경·시민사회단체들이 거듭 제동을 걸고 있다. " * 3,
        category="other",
        importance=4,
        scope="both",
        response_needed="high",
    )
    # 2-b. national 범위라도 4점·high 핵심 사건이면 6번 섹션으로 구제
    other_4_high_national = Article(
        title="헌재, 대법원장 탄핵심판 첫 변론준비기일 회의",
        url="https://www.hani.co.kr/news/3b",
        source="한겨레",
        summary="헌법재판소가 대법원장 탄핵심판 첫 회의를 열었다. " * 3,
        category="other",
        importance=4,
        scope="national",
        response_needed="high",
    )
    # 3. 제외 대상: importance=4 또는 5여도 response_needed='medium'/'none'이면 잡기사 유입 방지를 위해 미구제
    other_4_medium = Article(
        title="전국 법관대표회의 탄핵소추 유감 입장 발표",
        url="https://www.pressian.com/pages/articles/4a",
        source="프레시안",
        summary="전국 각급 법원 판사들이 회의를 열고 유감을 표명했다. " * 3,
        category="other",
        importance=4,
        scope="national",
        response_needed="medium",
    )
    other_4_none = Article(
        title="해외 무역 규제 강화와 국내 기업 영향 전망",
        url="https://www.hani.co.kr/news/4b",
        source="한겨레",
        summary="해외 무역 규제가 강화되면서 국내 제조업의 대응이 주목된다. " * 3,
        category="other",
        importance=4,
        scope="both",
        response_needed="none",
    )
    other_5_medium = Article(
        title="전국 주요 경제 지표 변동성 확대 분석",
        url="https://www.hani.co.kr/news/4",
        source="한겨레",
        summary="전국 주요 경제 지표의 변동성이 확대되고 있다. " * 3,
        category="other",
        importance=5,
        scope="national",
        response_needed="medium",
    )
    other_5_none = Article(
        title="수도권 대형 유통사 지분 변동 소식",
        url="https://www.hani.co.kr/news/5",
        source="한겨레",
        summary="수도권 대형 유통사의 지분 구조가 바뀌었다. " * 3,
        category="other",
        importance=5,
        scope="national",
        response_needed="none",
    )
    # 4. 제외 대상: importance=3 & response_needed='high' (min_importance를 낮춰도 4점 미만은 안전망 미구제)
    other_3_high = Article(
        title="지방 소규모 행사 운영 개선 건의",
        url="https://www.idomin.com/news/5b",
        source="경남도민일보",
        summary="지역 단체가 소규모 행사 운영 방식 개선을 건의했다. " * 3,
        category="other",
        importance=3,
        scope="gyeongnam",
        response_needed="high",
    )
    # 5. 기존 시군 소식 판정 유지: 제목에 시군 키워드가 있는 other 기사는 10번 시군 섹션으로만 배치(6번 중복 금지)
    sigun_other = Article(
        title="거제시 시내버스 노선 개편 전면 시행",
        url="https://www.geoje.com/news/6",
        source="거제신문",
        summary="거제시가 시내버스 노선을 전면 개편해 다음 달부터 시행한다. " * 3,
        category="other",
        importance=4,
        scope="gyeongnam",
        response_needed="high",
    )

    sections = build_sections(
        [
            supreme_1,
            supreme_2,
            other_4_high_both,
            other_4_high_national,
            other_4_medium,
            other_4_none,
            other_5_medium,
            other_5_none,
            other_3_high,
            sigun_other,
        ],
        active_sections=PHASE1_ACTIVE,
        min_importance=3,
        max_items=None,
    )

    by_num = {s.number: s for s in sections}
    assert set(by_num.keys()) == {6, 10}
    # 6번 섹션에는 대법원 내란 유죄 확정(1묶음) + 4점·high 2건 = 총 3묶음(4건)이 들어간다
    assert len(by_num[6].groups) == 3
    assert {a.url for a in by_num[6].articles} == {
        supreme_1.url,
        supreme_2.url,
        other_4_high_both.url,
        other_4_high_national.url,
    }
    # medium·none other 기사(4점·5점 모두)와 3점·high other 기사는 어느 섹션에도 들어가지 않는다
    all_urls = {a.url for s in sections for a in s.articles}
    assert other_4_medium.url not in all_urls
    assert other_4_none.url not in all_urls
    assert other_5_medium.url not in all_urls
    assert other_5_none.url not in all_urls
    assert other_3_high.url not in all_urls
    # 시군 제목 other 기사는 10번 시군 소식에만 존재한다
    assert [a.url for a in by_num[10].articles] == [sigun_other.url]
    # 기존 10개 섹션 정의 틀은 그대로 유지된다
    assert len(SECTION_DEFS) == 10


def test_other_4점_대응높음_구제는_min_importance5와_주제섹션_중복병합을_존중한다():
    """min_importance=5일 때는 4점·high를 제외하고, 주제 섹션과 같은 사건이면 주제 섹션으로 병합해 중복을 막는다."""
    rescued_other = Article(
        title="정혜경 의원·시민사회단체 ‘초광역특구법 제정 중단하라’",
        url="https://www.idomin.com/news/10",
        source="경남도민일보",
        summary="노동·농민·환경·시민사회단체들이 초광역특구법 제정 중단을 촉구했다. " * 3,
        category="other",
        importance=4,
        scope="both",
        response_needed="high",
    )
    topic_labor = Article(
        title="노동·시민사회단체 “초광역특구법 제정 중단하라”",
        url="https://www.labortoday.co.kr/news/11",
        source="매일노동뉴스",
        summary="노동계와 시민사회단체들이 초광역특구법 제정 중단을 촉구하며 기자회견을 열었다. " * 3,
        category="labor",
        importance=4,
        scope="both",
        response_needed="high",
    )

    # 1. min_importance=5(비용 상한 상향 등)에서는 4점 other도 발송 기준 미달로 제외된다
    high_threshold = build_sections(
        [rescued_other],
        active_sections=PHASE1_ACTIVE,
        min_importance=5,
        max_items=None,
    )
    assert high_threshold == []

    # 2. 같은 사건이 labor(1번)와 other·4점·high(6번 구제)에 함께 있으면 주제 섹션(1번)으로 합쳐진다
    merged = build_sections(
        [rescued_other, topic_labor],
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=None,
    )
    assert [s.number for s in merged] == [1]
    assert len(merged[0].groups) == 1
    assert {a.url for a in merged[0].articles} == {rescued_other.url, topic_labor.url}


def test_정의당_전용섹션은_비정당_섹션으로_흡수되지_않고_내부_중복만_병합된다():
    """12/14 저녁 실사례: 정의당 경남도당 경남은행 성명(7번)이 지역정치 일반 경남은행 기사(6번·5점)로 흡수되지 않는다."""
    # 6번(경남 지역 정치·선거) 일반 보도 5점
    reg_bnk = Article(
        title="경남도의회, BNK 경남은행·부산은행 강제 합병 반대 결의안 채택",
        url="https://www.knnews.co.kr/news/100",
        source="경남신문",
        summary="경남도의회가 BNK금융지주의 경남은행 합병 움직임에 반대하는 결의안을 채택했다. " * 4,
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
    )
    # 1번(노동) 일반 보도 5점 (기존 비정당 섹션 간 1↔6 병합은 그대로 유지돼야 함)
    labor_bnk = Article(
        title="경남은행 노조, BNK 경남·부산은행 합병 반대 총력 대응",
        url="https://www.idomin.com/news/101",
        source="경남도민일보",
        summary="경남은행 노조가 BNK금융지주의 경남은행 합병 시도에 맞서 총력 대응을 선언했다. " * 4,
        category="labor",
        importance=5,
        scope="gyeongnam",
    )
    # 7번(정의당 — 경남) 자당 성명 2건 (4점) → 6번·1번으로 흡수되지 않고 7번 안에서 1묶음으로 병합돼야 함
    jp_bnk_1 = Article(
        title='정의당 경남도당 "BNK, 경남은행 강제 합병 시도 중단하라"',
        url="https://www.idomin.com/news/102",
        source="경남도민일보",
        summary="정의당 경남도당은 성명을 내고 BNK금융지주의 경남은행 강제 합병 시도를 즉각 중단하라고 촉구했다. " * 3,
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )
    jp_bnk_2 = Article(
        title="정의당 경남도당 “지역금융 훼손하는 경남은행 합병 추진 철회하라” - 경남일보",
        url="https://www.gnnews.co.kr/news/103",
        source="구글알리미-정의당",
        summary="정의당 경남도당이 BNK의 경남은행 통합 추진 철회를 촉구하는 논평을 발표했다. " * 2,
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )

    sections = build_sections(
        [reg_bnk, labor_bnk, jp_bnk_1, jp_bnk_2],
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=None,
    )

    by_num = {s.number: s for s in sections}
    # 일반 보도(1번·6번)는 1번(노동)으로 정상 교차 병합되고, 정의당 성명 2건은 7번(정의당 — 경남)에 독립 유지된다
    assert set(by_num.keys()) == {1, 7}
    assert len(by_num[1].groups) == 1
    assert {a.url for a in by_num[1].articles} == {reg_bnk.url, labor_bnk.url}
    assert len(by_num[7].groups) == 1
    assert {a.url for a in by_num[7].articles} == {jp_bnk_1.url, jp_bnk_2.url}


def test_정의당_거제시위원회_조례개정_성명_타매체_중복이_묶이고_별개_성명은_분리된다():
    """12/14 실사례: 같은 거제시위원회 조례 개정 반대 성명 2건은 묶이고, 서로 다른 성명·지역·정당은 오병합하지 않는다."""
    # 1. 12/14 실사례 (제목만 또는 짧은 미리보기 상황에서도 한 묶음으로 통합)
    geoje_1 = Article(
        title="정의당 거제시위원회 “잘못된 인사에 짜맞추는 조례 개정…본회의서 부결하라” - 거제뉴스광장",
        url="https://www.geojenews.co.kr/news/1",
        source="구글알리미-정의당",
        summary="정의당 거제시위원회는 14일 성명을 내고 잘못된 인사에 짜맞추는 조례 개정안을 본회의에서 부결하라고 촉구했다.",
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )
    geoje_2 = Article(
        title="“도시재생인가, 행정 편의인가”…정의당, 거제시 조례 개정 반대",
        url="https://www.geojenews2.co.kr/news/2",
        source="거제신문",
        summary="정의당 거제시위원회가 거제시 도시재생 조례 개정 추진에 대해 행정 편의적 개정이라며 반대 입장을 밝혔다. " * 3,
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )
    assert _is_same_issue(geoje_1, geoje_2) is True

    # 요약문이 비어 있는 경우에도 제목의 같은 정당+같은 시군+공통 주제구('조례 개정')로 묶인다
    assert _is_same_issue(
        Article(title=geoje_1.title, url="https://a/1", source="a"),
        Article(title=geoje_2.title, url="https://b/2", source="b"),
    ) is True

    # 2. 오병합 방지: 같은 정의당 거제시위원회라도 다른 주제의 성명은 절대 묶이지 않는다
    geoje_other_topic = Article(
        title="정의당 거제시위원회 “조선소 하청노동자 임금체불 즉각 해결하라”",
        url="https://www.geojenews2.co.kr/news/3",
        source="거제신문",
        summary="정의당 거제시위원회가 거제 지역 조선소 하청노동자 임금체불 해결을 촉구하는 성명을 냈다. " * 3,
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )
    assert _is_same_issue(geoje_1, geoje_other_topic) is False
    assert _is_same_issue(geoje_2, geoje_other_topic) is False

    # 3. 오병합 방지: 다른 시군(창원)·광역(경남도당)·타 정당(진보당)·반대 논조(환영)는 묶이지 않는다
    changwon_ordinance = Article(
        title="정의당 창원시위원회, 창원시 조례 개정 반대 성명",
        url="https://www.idomin.com/news/4",
        source="경남도민일보",
        summary="정의당 창원시위원회가 창원시 조례 개정에 반대했다.",
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )
    provincial_ordinance = Article(
        title="정의당 경남도당, 경남도 조례 개정 반대 성명",
        url="https://www.idomin.com/news/5",
        source="경남도민일보",
        summary="정의당 경남도당이 경남도 조례 개정에 반대했다.",
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )
    jinbo_ordinance = Article(
        title="진보당 거제시위원회, 거제시 조례 개정 반대 성명",
        url="https://www.geojenews2.co.kr/news/6",
        source="거제신문",
        summary="진보당 거제시위원회가 거제시 조례 개정에 반대했다.",
        category="allied_parties",
        importance=4,
        scope="gyeongnam",
    )
    geoje_welcome = Article(
        title="정의당 거제시위원회, 거제시 조례 개정 환영 논평",
        url="https://www.geojenews2.co.kr/news/7",
        source="거제신문",
        summary="정의당 거제시위원회가 거제시 조례 개정을 환영했다.",
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )
    assert _is_same_issue(geoje_2, changwon_ordinance) is False
    assert _is_same_issue(geoje_2, provincial_ordinance) is False
    assert _is_same_issue(geoje_2, jinbo_ordinance) is False
    assert _is_same_issue(geoje_2, geoje_welcome) is False

    # 4. build_sections에서도 거제 조례 반대 2건은 1묶음, 별개 성명들은 각각 독립 묶음으로 유지된다
    sections = build_sections(
        [geoje_1, geoje_2, geoje_other_topic, changwon_ordinance, provincial_ordinance],
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=None,
    )
    assert len(sections) == 1
    assert sections[0].number == 7
    assert len(sections[0].groups) == 4
    merged_group = next(g for g in sections[0].groups if len(g.all_articles) == 2)
    assert {a.url for a in merged_group.all_articles} == {geoje_1.url, geoje_2.url}


def test_4점_동점_대응높음에서_경남_노동기사가_전국_노동기사보다_우선_정렬되고_생존한다():
    """같은 4점·대응 높음일 때 경남 사업장 기사(gyeongnam/both)가 전국 기사(national)보다 우선한다."""
    national_1 = Article(
        title="서울 모 물류센터 노동자 임금체불 항의 집회",
        url="https://example.com/labor/nat-1",
        source="매일노동뉴스",
        summary="수도권 택배 물류센터 조합원들이 야간 수당 미지급과 휴게시간 보장을 요구하며 본사 앞 집회를 열었다. " * 2,
        category="labor",
        importance=4,
        scope="national",
        response_needed="high",
    )
    national_2 = Article(
        title="인천 항만 하청노조 안전대책 마련 촉구",
        url="https://example.com/labor/nat-2",
        source="한겨레",
        summary="인천 신항 컨테이너 부두 협력업체 근로자들이 크레인 작업 안전 기준 강화를 촉구하며 공동 성명을 냈다. " * 2,
        category="labor",
        importance=4,
        scope="national",
        response_needed="high",
    )
    gyeongnam_art = Article(
        title="신화프리텍 노조 1인 시위 돌입…부당노동행위 규탄",
        url="https://example.com/labor/gn-1",
        source="경남도민일보",
        summary="경남 사업장 신화프리텍 노조가 사측의 단체교섭 해태와 조합원 징계 철회를 요구하며 1인 시위에 나섰다. " * 2,
        category="labor",
        importance=4,
        scope="gyeongnam",
        response_needed="high",
    )
    both_art = Article(
        title="전국 금속노조 경남지부 원하청 교섭 쟁점 공동 대응",
        url="https://example.com/labor/both-1",
        source="경향신문",
        summary="금속노조가 중앙 교섭과 함께 경남지부 소속 사업장의 원청 사용자성 인정 투쟁을 병행하기로 결의했다. " * 2,
        category="labor",
        importance=4,
        scope="both",
        response_needed="high",
    )

    uncapped = build_sections(
        [national_1, national_2, gyeongnam_art, both_art],
        active_sections={1},
        min_importance=4,
        max_items=None,
    )
    ordered_urls = [g.primary.url for g in uncapped[0].groups]
    assert set(ordered_urls[:2]) == {gyeongnam_art.url, both_art.url}
    assert set(ordered_urls[2:]) == {national_1.url, national_2.url}

    capped = build_sections(
        [national_1, national_2, gyeongnam_art],
        active_sections={1},
        min_importance=4,
        max_items=1,
    )
    assert [g.primary.url for g in capped[0].groups] == [gyeongnam_art.url]


def test_4점_동점_대응높음에서_일반취재보도가_사설과_기고보다_우선_정렬된다():
    """같은 4점·대응 높음일 때 일반 취재 보도가 [사설]·[기고]·[경남시론]보다 앞에 정렬된다."""
    editorial = Article(
        title="[사설] 경남 제조업 하청 노동 안전 대책 서둘러야",
        url="https://example.com/op/editorial",
        source="경남도민일보",
        summary="경남 지역 중소 제조업체에서 반복되는 끼임·추락 사고를 막기 위해 원청 책임 강화가 시급하다는 논설이다. " * 2,
        category="labor",
        importance=4,
        scope="gyeongnam",
        response_needed="high",
    )
    column = Article(
        title="[기고] 조선업 다단계 하도급 구조 개편이 해법이다",
        url="https://example.com/op/column",
        source="경남신문",
        summary="거제·통영 조선소 숙련 인력 이탈 문제를 풀려면 물량팀 위주의 다단계 도급 구조를 개선해야 한다는 기고문이다. " * 2,
        category="labor",
        importance=4,
        scope="gyeongnam",
        response_needed="high",
    )
    regular_nat = Article(
        title="고용노동부, 전국 건설현장 불법 재하도급 일제 점검 착수",
        url="https://example.com/op/regular-nat",
        source="한겨레",
        summary="고용노동부가 전국 대형 아파트 신축 공사장을 대상으로 불법 재하도급과 안전관리자 미배치 여부를 일제 단속한다. " * 2,
        category="labor",
        importance=4,
        scope="national",
        response_needed="high",
    )
    regular_gn = Article(
        title="창원산단 부품업체 노조 교섭 결렬…쟁의행위 찬반투표 가결",
        url="https://example.com/op/regular-gn",
        source="경남도민일보",
        summary="창원국가산단 자동차 부품업체 노조가 임단협 결렬 이후 조합원 찬반투표에서 82% 찬성으로 쟁의권을 확보했다. " * 2,
        category="labor",
        importance=4,
        scope="gyeongnam",
        response_needed="high",
    )

    sections = build_sections(
        [editorial, column, regular_nat, regular_gn],
        active_sections={1},
        min_importance=4,
        max_items=None,
    )
    assert [g.primary.url for g in sections[0].groups] == [
        regular_gn.url,
        regular_nat.url,
        editorial.url,
        column.url,
    ]


def test_사설_기고가_여러섹션에_5건이상_들어와도_max_opinion_items로_제한되고_일반보도가_채운다():
    """사설·기고가 여러 섹션에 걸쳐 5건 이상 들어와도 회당 2건 이내로 제한되고, 빠진 자리에 일반 취재 보도가 들어간다."""
    from src.keyword_boost import is_opinion_title, load_keywords

    settings = load_keywords()
    assert settings.get("max_opinion_items") == 2
    opinion_cfg = settings.get("opinion_boost_cap", {})

    # 6개 섹션에 사설·기고 각 1건(총 6건, response_needed='high')과 일반 취재 보도 각 1건(response_needed='none') 배치
    articles = [
        Article(
            title="[사설] 조선소 안전점검 실효성 높여야",
            url="https://example.com/cap/op-1",
            source="경남도민일보",
            summary="선박 건조 도크 현장의 형식적 안전점검 관행을 고쳐야 한다는 사설이다. 노사 공동 점검 체계가 요구된다. " * 2,
            category="labor",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        Article(
            title="[기고] 기후위기 시대 석탄화력 전환 과제",
            url="https://example.com/cap/op-2",
            source="경남신문",
            summary="삼천포·하동 석탄화력 발전소 단계적 폐쇄에 맞춰 정의로운 전환 기금을 확충해야 한다는 기고 글이다. " * 2,
            category="climate",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        Article(
            title="[칼럼] 성평등 일터 조성 위한 지역 의회 역할",
            url="https://example.com/cap/op-3",
            source="한겨레",
            summary="육아휴직 사용률 격차와 성별 임금 격차를 줄이기 위해 지방의회 조례 정비가 필요하다는 칼럼이다. " * 2,
            category="gender_minority",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        Article(
            title="[경남시론] 청년 주거 안정 대책 전면 재설계 필요",
            url="https://example.com/cap/op-4",
            source="경남일보",
            summary="전세사기 피해 예방과 공공임대주택 공급 확대를 중심으로 청년 주거 정책을 개편해야 한다는 시론이다. " * 2,
            category="youth",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        Article(
            title="[독자투고] 공공돌봄 인력 처우 개선 더 미룰 수 없다",
            url="https://example.com/cap/op-5",
            source="경남도민일보",
            summary="요양보호사와 아이돌보미의 고용 불안이 돌봄 공백으로 이어지고 있어 임금 체계 개편이 시급하다는 투고다. " * 2,
            category="welfare_care",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        Article(
            title="[사설] 지방의회 예산 심사 투명성 확보하라",
            url="https://example.com/cap/op-6",
            source="경남신문",
            summary="예산결산특별위원회 계수조정 회의록 공개와 주민 의견 청취 절차를 제도화해야 한다는 사설이다. " * 2,
            category="regional_politics",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        # 일반 취재 보도 6건 (사설·기고가 상한에 걸리면 이 기사들이 자리를 채워야 한다)
        Article(
            title="거제 조선소 원하청 노사 공동 안전점검 실시",
            url="https://example.com/cap/reg-1",
            source="경남도민일보",
            summary="거제 지역 대형 조선소 원청과 협력사 노조가 추락 위험 구역을 합동으로 점검하고 개선 명령을 내렸다. " * 2,
            category="labor",
            importance=4,
            scope="gyeongnam",
            response_needed="none",
        ),
        Article(
            title="하동 화력발전소 폐쇄 대비 재생에너지 단지 조성 착수",
            url="https://example.com/cap/reg-2",
            source="경남일보",
            summary="경남도가 하동군 일대 폐부지를 활용해 태양광·에너지저장장치 복합단지를 구축하는 기본계획을 확정했다. " * 2,
            category="climate",
            importance=4,
            scope="gyeongnam",
            response_needed="none",
        ),
        Article(
            title="경남 여성노동자 고용유지 지원사업 신청 접수 개시",
            url="https://example.com/cap/reg-3",
            source="한겨레",
            summary="경남여성가족재단이 경력단절 예방과 중소기업 출산휴가 대체인력 인건비 지원 신청을 받기 시작했다. " * 2,
            category="gender_minority",
            importance=4,
            scope="gyeongnam",
            response_needed="none",
        ),
        Article(
            title="경남도, 대학생·청년 월세 지원 대상 3천 명으로 확대",
            url="https://example.com/cap/reg-4",
            source="경남신문",
            summary="경상남도가 도내 무주택 청년 1인 가구에 월 20만원씩 12개월간 임차료를 지원하는 예산을 증액했다. " * 2,
            category="youth",
            importance=4,
            scope="gyeongnam",
            response_needed="none",
        ),
        Article(
            title="경남 공공산후조리원 2곳 내년 상반기 추가 개원",
            url="https://example.com/cap/reg-5",
            source="경남도민일보",
            summary="밀양과 거창 권역 산모들의 원정 출산 부담을 줄이기 위한 공공산후조리원이 내년 상반기 문을 연다. " * 2,
            category="welfare_care",
            importance=4,
            scope="gyeongnam",
            response_needed="none",
        ),
        Article(
            title="경남도의회 본회의, 내년 당초예산안 수정 의결",
            url="https://example.com/cap/reg-6",
            source="경남일보",
            summary="경남도의회가 제420회 정례회 본회의를 열고 14조원 규모의 내년도 도청 당초예산안을 최종 의결했다. " * 2,
            category="regional_politics",
            importance=4,
            scope="gyeongnam",
            response_needed="none",
        ),
    ]

    sections = build_sections(
        articles,
        active_sections={1, 2, 3, 4, 5, 6},
        min_importance=4,
        max_items=6,
        min_per_section=1,
        max_per_section=5,
        max_opinion_items=2,
        opinion_config=opinion_cfg,
    )

    selected_primaries = [g.primary for s in sections for g in s.groups]
    opinion_selected = [a for a in selected_primaries if is_opinion_title(a.title, opinion_cfg)]
    regular_selected = [a for a in selected_primaries if not is_opinion_title(a.title, opinion_cfg)]

    assert len(selected_primaries) == 6
    assert len(opinion_selected) == 2
    assert len(regular_selected) == 4


def test_묶음내_관련기사중_하나라도_경남이면_경남우선_정렬키를_받는다():
    """대표 기사가 national이라도 같은 묶음의 관련 기사에 gyeongnam이 있으면 경남 우선으로 정렬된다."""
    from src.section_builder import ArticleGroup, _group_sort_key

    body = "충분한 길이의 기사 본문 내용입니다. 노동 현안 관련 보도가 이어지고 있다. " * 4
    nat_primary = Article(
        title="전국 조선업 하청 임금체불 실태 공개",
        url="https://example.com/grp/nat-p",
        source="한겨레",
        summary=body,
        category="labor",
        importance=4,
        scope="national",
        response_needed="high",
    )
    gn_related = Article(
        title="거제 조선소 하청 임금체불 실태 공개",
        url="https://example.com/grp/gn-r",
        source="경남도민일보",
        summary=body,
        category="labor",
        importance=4,
        scope="gyeongnam",
        response_needed="high",
    )
    pure_nat_primary = Article(
        title="수도권 물류업체 임금체불 실태 공개",
        url="https://example.com/grp/nat-only",
        source="경향신문",
        summary=body,
        category="labor",
        importance=4,
        scope="national",
        response_needed="high",
    )
    pure_nat_related = Article(
        title="수도권 물류업체 임금체불 후속 보도",
        url="https://example.com/grp/nat-only-2",
        source="오마이뉴스",
        summary=body,
        category="labor",
        importance=4,
        scope="national",
        response_needed="high",
    )

    mixed_group = ArticleGroup(primary=nat_primary, related=[gn_related])
    pure_nat_group = ArticleGroup(primary=pure_nat_primary, related=[pure_nat_related])

    assert _group_sort_key(mixed_group) > _group_sort_key(pure_nat_group)


def test_12월19일_오병합_방지_다단꼬리표_정규화_및_AAV_약어_병합():
    """12/18~12/19 실사례: 일반 주제어·법안명·다단 꼬리표 오병합을 막고 미래항공기체↔AAV 약어 중복은 묶는다."""
    from src.section_builder import _is_same_issue, normalize_title_for_comparison

    # 1. 다단 경로·매체 꼬리표('- NEWS > 상세 | MBC경남') 제거 확인
    norm_mbc_1 = normalize_title_for_comparison(
        "더불어민주당 경남도당, 이해충돌 논란 정순욱 시의원 제명 - NEWS > 상세 | MBC경남"
    )
    norm_mbc_2 = normalize_title_for_comparison(
        "진주 상설 예결위 성과와 과제 - NEWS > 상세 | MBC경남"
    )
    assert "NEWS" not in norm_mbc_1 and "상세" not in norm_mbc_1
    assert "NEWS" not in norm_mbc_2 and "상세" not in norm_mbc_2

    # 2. 별개 사건 9쌍은 같은 회차에서도 절대 오병합되지 않는다
    distinct_pairs = [
        (
            "평택 창고 선반 붕괴로 노동자 2명 사망, 노동부 특별감독",
            "노동자 사망사고로 중처법 위반 기소된 건설사 대표 항소심서 집행유예",
        ),
        (
            "밀양 창고 신축 현장서 벌목하던 40대 노동자 나무에 맞아 숨져",
            "평택 위험물 보관 창고서 높이 20m 선반이 ‘쿵’ 노동자 2명 고립",
        ),
        (
            "손미영 의원, 기후 위기 대응 ‘장례식장 다회용기 전환’ 촉구",
            "[포토] 빙하 녹아 홍수 위기…페루 주민들, 독일 석탄발전 기업에 기후 소송",
        ),
        (
            "손미영 의원, 기후 위기 대응 ‘장례식장 다회용기 전환’ 촉구",
            "남동발전, 기후위기 대응체계 강화",
        ),
        (
            "15번 마주 앉았지만 양보 없는 경영계…초광역특구법 사회적 대화 해 넘길 듯",
            "[멈춰라 3대 메가] 초광역특구법에 맞서는 ‘초강력희망버스’…전국 노동·농민·시민, 1월 16일 국회로",
        ),
        (
            "새벽 1시 성사된 고려대 학생총회, '조희대 탄핵 규탄' 찬성률 98%로 가결",
            "진보당 손솔, 정의당 장혜영에 “탄핵 아니라면 조희대 책임 어떻게 묻겠나”",
        ),
        (
            "석탄발전 줄이는 당진에 AI 데이터센터 착공…환경단체 우려",
            "데이터센터·AI로 중소사업장 위험 요소 감지 체계 제안돼",
        ),
        (
            "하동*삼천포 석탄화력 폐지 2030년으로 늦춰져",
            "하동군, 석탄화력발전소 폐지 대응 정부 지원 촉구",
        ),
        (
            "“김해체육회장 직장내 괴롭힘 과태료”…“이의 제기”",
            "직장내 괴롭힘 신고 결과 알려주지 않아도 된다?",
        ),
        (
            "더불어민주당 경남도당, 이해충돌 논란 정순욱 시의원 제명 - NEWS > 상세 | MBC경남",
            "진주 상설 예결위 성과와 과제 - NEWS > 상세 | MBC경남",
        ),
    ]
    for title_a, title_b in distinct_pairs:
        art_a = Article(title=title_a, url="https://example.com/a", source="매체A")
        art_b = Article(title=title_b, url="https://example.com/b", source="매체B")
        assert not _is_same_issue(art_a, art_b), f"오병합 발생: {title_a!r} vs {title_b!r}"

    # 3. 미래항공기체 ↔ AAV 약어 표기 통일로 같은 회차 1묶음 병합
    aav_kor = Article(
        title="경남, 미래항공기체 실증센터 개소…기술 개발부터 실증까지 지원",
        url="https://example.com/aav-1",
        source="경남신문",
        summary="경상남도가 진주에 미래항공기체 실증센터를 개소하고 기업 기술 개발과 실증을 지원한다. " * 3,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    aav_eng = Article(
        title="고가 시험장비 공동 활용···진주 AAV 실증센터, 내년 1월 기업 지원",
        url="https://example.com/aav-2",
        source="단디뉴스",
        summary="진주 AAV 실증센터가 내년 1월부터 고가 시험장비 공동 활용을 지원한다. " * 3,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    assert _is_same_issue(aav_kor, aav_eng)
    sections = build_sections([aav_kor, aav_eng], active_sections={6, 10})
    all_groups = [g for s in sections for g in s.groups]
    assert len(all_groups) == 1
    assert len(all_groups[0].all_articles) == 2


def test_Step5b_빈요약_비신뢰구글기사와_구기사는_교체또는_제외하고_유튜브는_보호한다():
    """빈 요약 비신뢰 구글 기사와 옛날 원문 기사는 묶음 교체→단독 제외하고, 유튜브·신뢰 매체는 보호한다."""
    from datetime import datetime
    from src.section_builder import (
        ArticleGroup,
        Section,
        filter_unusable_groups,
        is_unreadable_untrusted_google_article,
    )

    # 1. 타임뉴스(구글알리미, 메뉴 조각뿐인 빈 요약, 본문 실패) → 단독 제외 대상
    timenews_fail = Article(
        title="“나선특구서 '중국산' 둔갑”…CSIS 보고서 “北 강제노동 제품” | 타임뉴스",
        url="https://www.google.com/url?url=https://www.timenews.co.kr/1",
        source="구글알리미-경상남도노동",
        summary="... 경상남도 전라북도 전남광주 세종 · 정치 · 사회 · 생활경제 · 자치· ...",
        category="labor",
        importance=4,
        scope="national",
    )
    assert is_unreadable_untrusted_google_article(timenews_fail, trusted_sources={"경남신문"}) is True

    # 2. 유튜브 영상(구글알리미, 빈 요약) → 2026-12-04 결정에 따라 보호
    yt_video = Article(
        title="창원 산단 노동자 집회 현장 - YouTube",
        url="https://www.google.com/url?url=https://www.youtube.com/watch?v=abc123",
        source="구글알리미-창원",
        summary="",
        category="labor",
        importance=4,
        scope="gyeongnam",
    )
    assert is_unreadable_untrusted_google_article(yt_video, trusted_sources={"경남신문"}) is False

    # 3. 2023년 옛날 원문 기사(단독) → 제외 대상
    stale_pr = Article(
        title="김문수 위원장, “MZ세대 노조, 노동운동의 새로운 변화의 바람”",
        url="https://example.com/old-pr",
        source="구글알리미-경상남도노동",
        summary="경사노위 김문수 위원장이 MZ세대 노조 관련 간담회를 열었다. " * 5,
        origin_published_at=datetime(2023, 2, 13),
        category="labor",
        importance=4,
        scope="national",
    )

    # 4. 실패한 구글뉴스 대표 + 정상 본문 관련 기사 → 관련 기사로 대표 교체 유지
    gnews_fail = Article(
        title="경남도 산업안전감독 실시",
        url="https://news.google.com/rss/articles/CBMiFailOnly",
        source="구글뉴스-경남도",
        summary="경남도 산업안전감독 실시 - 경남신문",
        category="labor",
        importance=4,
        scope="gyeongnam",
    )
    knnews_ok = Article(
        title="경남도 산업안전감독 실시",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=99",
        source="경남신문",
        summary="경상남도가 도내 사업장 산업안전감독을 본격적으로 실시하고 위반 사항을 점검했다. " * 5,
        category="labor",
        importance=4,
        scope="gyeongnam",
    )

    sec = Section(
        number=1,
        name="노동·파업·산재",
        emoji="💼",
        articles=[timenews_fail, yt_video, stale_pr, gnews_fail, knnews_ok],
        groups=[
            ArticleGroup(primary=timenews_fail),
            ArticleGroup(primary=yt_video),
            ArticleGroup(primary=stale_pr),
            ArticleGroup(primary=gnews_fail, related=[knnews_ok]),
        ],
    )

    updated, dropped = filter_unusable_groups(
        [sec],
        trusted_sources={"경남신문"},
        max_origin_age_days=14,
        now=datetime(2026, 12, 19),
    )
    assert len(updated) == 1
    kept_urls = [g.primary.url for g in updated[0].groups]
    assert kept_urls == [yt_video.url, knnews_ok.url]
    assert {a.url for a in dropped} == {timenews_fail.url, stale_pr.url}


def test_같은사건_묶기와_섹션간_병합시_사설칼럼보다_일반취재보도를_대표로_우선한다_1221():
    """12/21 실사례: 경남신문 폐교 본 취재보도와 [사설]이 묶일 때 일반 취재보도가 대표 기사·우선 섹션이 된다."""
    # 1. 같은 섹션 내 묶기: [사설]이 요약문이 더 길더라도 일반 취재보도가 대표(primary)로 선정된다
    editorial_same_sec = Article(
        title="[사설] 경남 폐교 활용, 지역 공동체와 함께 해법 찾아야",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=editorial1",
        source="경남신문",
        summary="경남 도내 폐교가 늘어나고 있어 지역 공동체 중심의 장기 활용 계획이 시급하다는 사설이다. " * 6,
        category="youth",
        importance=4,
        scope="gyeongnam",
    )
    straight_same_sec = Article(
        title="경남 폐교 활용 실태 점검…지역 공동체 공간 전환 추진",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=straight1",
        source="경남신문",
        summary="경남교육청이 도내 미활용 폐교 실태를 점검하고 지역 공동체 공간 전환을 추진한다. " * 3,
        category="youth",
        importance=4,
        scope="gyeongnam",
    )
    same_sec_result = build_sections(
        [editorial_same_sec, straight_same_sec],
        active_sections={4},
        min_importance=4,
        max_items=None,
    )
    assert len(same_sec_result) == 1
    assert len(same_sec_result[0].groups) == 1
    assert same_sec_result[0].groups[0].primary.url == straight_same_sec.url
    assert [a.url for a in same_sec_result[0].groups[0].related] == [editorial_same_sec.url]

    # 2. 섹션 간 중복 병합: [사설]은 청소년(4), 본 취재보도는 지역정치(6)에 배치된 경우
    #    사설이 본 취재보도를 밀어내지 않고, 일반 취재보도의 섹션(6)과 본 취재보도가 대표로 선택된다
    editorial_cross = Article(
        title="[사설] 경남 폐교 활용, 지역 공동체와 함께 해법 찾아야",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=editorial2",
        source="경남신문",
        summary="경남 도내 폐교가 늘어나고 있어 지역 공동체 중심의 장기 활용 계획이 시급하다는 사설이다. " * 6,
        category="youth",
        importance=4,
        scope="gyeongnam",
    )
    straight_cross = Article(
        title="경남 폐교 활용 실태 점검…지역 공동체 공간 전환 추진",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=straight2",
        source="경남신문",
        summary="경남교육청이 도내 미활용 폐교 실태를 점검하고 지역 공동체 공간 전환을 추진한다. " * 3,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    cross_result = build_sections(
        [editorial_cross, straight_cross],
        active_sections={4, 6},
        min_importance=4,
        max_items=None,
    )
    assert [s.number for s in cross_result] == [6]
    assert len(cross_result[0].groups) == 1
    assert cross_result[0].groups[0].primary.url == straight_cross.url
    assert [a.url for a in cross_result[0].groups[0].related] == [editorial_cross.url]

    # 3. [천왕봉]·[정정당담]·[기자의 시각] 등 지역지 고유 칼럼도 의견 기사 상한(max_opinion_items=2)에 걸린다
    regional_columns = [
        Article(
            title="[천왕봉] 지방소멸 시대 경남 교통망 재설계",
            url="https://example.com/col/1",
            source="경남신문",
            summary="경남 서부권 교통망 확충과 지방소멸 대응 방안을 짚은 칼럼이다. " * 3,
            category="regional_politics",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        Article(
            title="[정정당담] 도의회 예산 심사 투명성 높여야",
            url="https://example.com/col/2",
            source="경남도민일보",
            summary="예산결산특별위원회 계수조정 과정 공개를 촉구하는 칼럼이다. " * 3,
            category="labor",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        Article(
            title="[기자의 시각] 하청 노동자 안전대책 현장은 바뀌었나",
            url="https://example.com/col/3",
            source="경남일보",
            summary="조선소 하청 현장의 산업재해 예방 실태를 짚은 기자의 시각이다. " * 3,
            category="climate",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
    ]
    capped_cols = build_sections(
        regional_columns,
        active_sections={1, 2, 6},
        min_importance=4,
        max_items=5,
        min_per_section=1,
        max_per_section=5,
        max_opinion_items=2,
    )
    assert sum(len(s.groups) for s in capped_cols) == 2


def test_Step5b_본문보완_실패한_100자미만_구글알리미_기사는_교체또는_제외한다_1221():
    """12/21 실사례: 58자 KBS 구글알리미처럼 본문 보완 실패 후 100자 미만만 남으면 교체하거나 반쪽 요약 대신 제외한다."""
    from src.section_builder import (
        ArticleGroup,
        Section,
        filter_unusable_groups,
        is_unreadable_untrusted_google_article,
    )

    # 1. 58자 구글알리미 KBS 기사 (본문 보완 실패: body_fetched=False) → 제외 대상
    kbs_58 = Article(
        title="경남도의회 내년 예산안 본회의 통과…주요 쟁점은 - KBS",
        url="https://www.google.com/url?url=https://news.kbs.co.kr/news/pc/view/view.do?ncd=999",
        source="구글알리미-경남도의회",
        summary="경남도의회가 내년도 경상남도 본예산안을 본회의에서 최종 의결하며 주요 쟁점을 논의했다고 밝혔다.",
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    assert 50 <= len(kbs_58.summary) < 100
    assert is_unreadable_untrusted_google_article(kbs_58, trusted_sources={"경남신문", "경남도민일보"}) is True

    # 2. 같은 100자 미만이라도 본문 보완 실패한 비신뢰 기사 + 묶음 내 정상 기사 → 정상 기사로 대표 교체
    kbs_grouped = Article(
        title="경남도의회 도정질문서 공공의료 확충 논의 - KBS",
        url="https://www.google.com/url?url=https://news.kbs.co.kr/news/pc/view/view.do?ncd=1000",
        source="구글알리미-경남도의회",
        summary="경남도의회 도정질문에서 서부의료원 등 공공의료 확충 방안이 집중 논의됐다.",
        category="welfare_care",
        importance=4,
        scope="gyeongnam",
    )
    healthy_related = Article(
        title="경남도의회 도정질문, 서부의료원 등 공공의료 확충 촉구",
        url="https://www.idomin.com/news/articleView.html?idxno=5555",
        source="경남도민일보",
        summary="경남도의회 도정질문에서 서부경남 공공의료 공백 해소를 위한 서부의료원 조속 착공 요구가 이어졌다. " * 4,
        category="welfare_care",
        importance=4,
        scope="gyeongnam",
    )

    # 3. 100자 이상 정상 미리보기를 가진 구글알리미나 신뢰 매체 기사는 보호한다
    ok_google_120 = Article(
        title="창원 산단 노동자 안전 점검 확대 - 연합뉴스",
        url="https://www.google.com/url?url=https://www.yna.co.kr/view/AKR20261221",
        source="구글알리미-경남노동",
        summary=(
            "경상남도와 고용노동부가 창원 국가산단 사업장의 산업재해 예방을 위해 합동 안전 점검을 "
            "대폭 확대하고 노후 위험 설비 개선 비용을 지원하는 종합 대책을 내년부터 본격 시행하기로 했다."
        ),
        category="labor",
        importance=4,
        scope="gyeongnam",
    )
    assert len(ok_google_120.summary) >= 100
    assert is_unreadable_untrusted_google_article(ok_google_120, trusted_sources={"경남신문", "경남도민일보"}) is False

    trusted_short = Article(
        title="경남신문 짧은 단신",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=777",
        source="경남신문",
        summary="경남도의회가 내년도 예산안을 통과시켰다.",
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    assert is_unreadable_untrusted_google_article(trusted_short, trusted_sources={"경남신문", "경남도민일보"}) is False

    sec = Section(
        number=6,
        name="경남 지역 정치·선거",
        emoji="🗳",
        articles=[kbs_58, kbs_grouped, healthy_related, ok_google_120, trusted_short],
        groups=[
            ArticleGroup(primary=kbs_58),
            ArticleGroup(primary=kbs_grouped, related=[healthy_related]),
            ArticleGroup(primary=ok_google_120),
            ArticleGroup(primary=trusted_short),
        ],
    )
    updated, dropped = filter_unusable_groups(
        [sec],
        trusted_sources={"경남신문", "경남도민일보"},
    )
    assert len(updated) == 1
    assert [g.primary.url for g in updated[0].groups] == [
        healthy_related.url,
        ok_google_120.url,
        trusted_short.url,
    ]
    assert [a.url for a in dropped] == [kbs_58.url]


def test_1223_산업용전기요금_및_김해고용노동지청_중복묶기와_오병합방지():
    """12/22~23 실사례: 표기 변형·섹션 간 산업용 전기요금과 김해고용노동지청 3건을 묶고 별개 사건은 분리한다."""
    from src.section_builder import _is_same_issue

    # 1. 산업용 전기요금: '부산*경남', '산업용 전기요금' vs '산업전기요금', '인하' vs '↓' 섹션 간 병합
    elec_knn = Article(
        title="부산*경남, 산업용 전기요금 1kWh당 최대 16.4원 인하",
        url="https://knn.co.kr/news/1",
        source="KNN",
        summary=(
            "내년 4월부터 산업용 전기요금이 지역별로 차등 적용돼 부산과 경남은 1킬로와트당 "
            "요금이 12.4원에서 최대 16.4원 인하됩니다. 고성군과 하동군은 17.4원으로 확대됩니다."
        ),
        category="regional_politics",
        importance=4,
        scope="both",
    )
    elec_kn = Article(
        title="경남 산업전기요금 16.4원 ↓… 고성·하동은 17.4원까지 확대",
        url="https://knnews.co.kr/news/2",
        source="경남신문",
        summary=(
            "내년 4월부터 산업용 전기요금이 지역별로 차등 적용돼 경남을 포함한 남부권은 "
            "1kWh당 최대 16.4원 저렴해지고 고성과 하동군은 17.4원까지 확대된다."
        ),
        category="climate",
        importance=4,
        scope="gyeongnam",
    )
    # 제목만 있는 상태에서도 같은 사건으로 판정된다
    assert _is_same_issue(
        Article(title=elec_knn.title, url="https://t/1", source="KNN"),
        Article(title=elec_kn.title, url="https://t/2", source="경남신문"),
    ) is True
    # 서로 다른 섹션(기후 2번 vs 경남 지역 정치 6번)에 배치돼도 1묶음으로 통합된다
    elec_sections = build_sections(
        [elec_knn, elec_kn],
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=None,
    )
    assert sum(len(s.groups) for s in elec_sections) == 1
    assert len(elec_sections[0].groups[0].all_articles) == 2

    # 2. 김해고용노동지청: '김해고용노동지청' ↔ '고용노동 ... 전담 지청' ↔ '고용노동지청 없는 김해'
    gimhae_1 = Article(
        title="김해고용노동지청 신설, 내년엔 성사될까 - 국제신문",
        url="https://example.com/gh/1",
        source="구글알리미-경남노동",
        summary="",
        category="labor",
        importance=4,
        scope="gyeongnam",
    )
    gimhae_2 = Article(
        title="[경남 브리핑 모음(12월22일)] 김해시의회, 김해시 고용노동 행정 수요 절반 넘어…시의회, 전담 지청 ...",
        url="https://example.com/gh/2",
        source="구글알리미-경남노동",
        summary="",
        category="labor",
        importance=4,
        scope="gyeongnam",
    )
    gimhae_3 = Article(
        title="인구 53만인데… 고용노동지청 없는 김해 - 경남신문",
        url="https://example.com/gh/3",
        source="구글알리미-경남노동",
        summary="",
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    assert _is_same_issue(gimhae_1, gimhae_2) is True
    assert _is_same_issue(gimhae_1, gimhae_3) is True
    assert _is_same_issue(gimhae_2, gimhae_3) is True

    gimhae_sections = build_sections(
        [gimhae_1, gimhae_2, gimhae_3],
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=None,
    )
    assert sum(len(s.groups) for s in gimhae_sections) == 1
    assert len(gimhae_sections[0].groups[0].all_articles) == 3

    # 3. 오병합 방지: 지역이 다르거나 주제가 다른 기사는 절대 묶지 않는다
    assert _is_same_issue(
        gimhae_1,
        Article(title="양산고용노동지청 신설 촉구 결의안 채택", url="https://example.com/ys/1", source="양산신문"),
    ) is False
    assert _is_same_issue(
        elec_knn,
        Article(title="경남, 내년 가정용 수도요금 10% 인상 추진", url="https://example.com/w/1", source="경남신문"),
    ) is False
    assert _is_same_issue(
        Article(title="고용노동부 양산지청, 임금체불 사업장 특별감독 실시", url="https://example.com/ys/2", source="양산신문"),
        Article(title="고용노동부 양산지청, 한파 대비 옥외사업장 안전 점검", url="https://example.com/ys/3", source="양산신문"),
    ) is False


def test_Step5b_본문보완_후_울산단독_정치기사는_제외하고_경남광역현안은_유지한다_1223():
    """12/23 실사례: 수집 시점에 울산 언급이 가려졌던 구글알리미-경남정치 기사도 Step 5-b 본문 보완 후 제외한다."""
    from src.section_builder import ArticleGroup, Section, filter_unusable_groups

    ulsan_solo = Article(
        title="안효대 전 국회의원 ' 정치 재개 시동, 장동혁 국민의힘 대표와 회동' 이슈 - 전국구직노조신문",
        url="https://www.google.com/url?url=https://www.kjln.co.kr/news/articleView.html?idxno=13635",
        source="구글알리미-경남정치",
        summary=(
            "울산 동구에서 재선 국회의원을 지내고 울산광역시 경제부시장을 역임한 안효대 전 의원이 "
            "22일 장동혁 국민의힘 대표를 방문해 회동했다. 울산 지역에서는 동구 공천을 확신한다는 말이 나온다."
        ),
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
        body_fetched=True,
    )
    bnk_merge = Article(
        title="경남은행 노조, 독립 이사들에 '부산은행과 합병 반대 결단을' - 뉴시스",
        url="https://www.google.com/url?url=https://www.newsis.com/view/NISX20261222",
        source="구글알리미-경남정치",
        summary=(
            "경남은행 노동조합이 BNK금융지주 이사회의 경남은행·부산은행 합병 검토에 반대하는 "
            "공식 서한문을 발송하며 지역금융 독립성 보장을 촉구했다."
        ),
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
        body_fetched=True,
    )
    gwangyeok_airport = Article(
        title="부산시, 가덕도신공항 조기 개항 정부 건의 - 국제신문",
        url="https://www.google.com/url?url=https://www.kookje.co.kr/news2011/asp/newsbody.asp?key=1",
        source="구글알리미-경남정치",
        summary=(
            "부산시가 가덕도신공항 2029년 조기 개항과 동남권 관문공항 완성을 위해 "
            "정부에 행정 절차 단축을 공식 건의했다."
        ),
        category="regional_politics",
        importance=4,
        scope="both",
        body_fetched=True,
    )

    sec = Section(
        number=6,
        name="경남 지역 정치·선거",
        emoji="🗳",
        articles=[ulsan_solo, bnk_merge, gwangyeok_airport],
        groups=[
            ArticleGroup(primary=ulsan_solo),
            ArticleGroup(primary=bnk_merge),
            ArticleGroup(primary=gwangyeok_airport),
        ],
    )
    updated, dropped = filter_unusable_groups(
        [sec],
        trusted_sources={"경남신문", "경남도민일보"},
    )
    assert len(updated) == 1
    assert [g.primary.url for g in updated[0].groups] == [bnk_merge.url, gwangyeok_airport.url]
    assert [a.url for a in dropped] == [ulsan_solo.url]


def test_대표기사_선정에서_본문확보_5점_경남기사가_4점_전국기사보다_우선하고_본문없음은_후순위():
    """68번 개선: 본문이 확보된 기사 간에는 중요도와 경남 범위가 본문 충실도(일반매체 vs 짧은 구글알리미)보다 우선한다."""
    # 1. 12/25 아침 실사례: 5점·경남·high(짧은 구글알리미 100자 tier=1) vs 4점·both·medium(한겨레 tier=2)
    park_protest = Article(
        title="박완수 지사 청와대 앞 1인 시위…“330만 경남도민의 염원 담았다”",
        url="https://www.google.com/url?rct=j&sa=t&url=https://example.com/park-protest&ct=ga",
        source="구글알리미-경남도의회",
        summary=(
            "박완수 경남도지사가 24일 청와대 앞에서 정부의 제2차 공공기관 지방이전 계획 전면 재검토를 "
            "촉구하며 1인 시위를 벌였다고 경남도가 밝혔으며 330만 도민의 뜻을 전달했다."
        ),
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
        response_needed="high",
    )
    president_hani = Article(
        title="이 대통령 “공공기관, 국가발전 동참을”…당·정, 후속조처 속도",
        url="https://www.hani.co.kr/arti/politics/12345.html",
        source="한겨레",
        summary="이재명 대통령이 청와대 회의에서 공공기관 지방이전 계획 추진 의지를 거듭 밝히며 국가균형발전에 동참을 당부했다. " * 4,
        category="regional_politics",
        importance=4,
        scope="both",
        response_needed="medium",
        body_fetched=True,
    )
    # 같은 사건 묶음에 직접 넣고 대표 선정을 검증
    assert _primary_sort_key(park_protest) > _primary_sort_key(president_hani)

    # 2. 같은 4점이더라도 경남 전용(gyeongnam·tier=1)이 both/national(tier=2)보다 대표로 우선한다
    gn_alert_4 = Article(
        title="박완수 지사, 청와대 앞 '공공기관 이전 재검토' 촉구 1인 시위(종합) - 연합뉴스",
        url="https://www.google.com/url?rct=j&sa=t&url=https://example.com/gn-4&ct=ga",
        source="구글알리미-경남도의회",
        summary=(
            "박완수 경남도지사가 24일 청와대 앞에서 제2차 공공기관 지방이전 계획 전면 재검토를 촉구하는 "
            "1인 시위를 벌이며 정부의 균형발전 원칙과 경남 홀대 배경에 대한 설명을 요구했다."
        ),
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
        response_needed="high",
    )
    assert _primary_sort_key(gn_alert_4) > _primary_sort_key(president_hani)

    # 3. 단, 본문이 전혀 없는 기사(tier=0)는 5점·경남이더라도 본문 확보 기사(tier>=1)보다 뒤로 둔다
    no_body_5 = Article(
        title="“이전 계획 전면 재검토” 청와대 1인 시위 나선 경남도지사",
        url="https://news.google.com/rss/articles/CBMiNoBodyTest",
        source="구글뉴스-경남도",
        summary="",
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
        response_needed="high",
    )
    assert _primary_sort_key(president_hani) > _primary_sort_key(no_body_5)
    assert _primary_sort_key(park_protest) > _primary_sort_key(no_body_5)

    # 4. 같은 중요도·같은 경남 범위 안에서는 본문 충실도 높은 일반 매체(tier=2)가 짧은 구글알리미(tier=1)보다 우선한다
    gn_paper_4 = Article(
        title="박완수 도지사 청와대 앞 1인 시위…공공기관 이전 재검토 촉구",
        url="https://www.idomin.com/news/999",
        source="경남도민일보",
        summary="박완수 경남도지사가 청와대 앞에서 정부의 제2차 공공기관 지방이전 계획 전면 재검토를 촉구하며 1인 시위를 벌였다. " * 4,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
        response_needed="medium",
    )
    assert _primary_sort_key(gn_paper_4) > _primary_sort_key(gn_alert_4)


def test_섹션간_병합에서_노동섹션_노조반발_기사는_일반_지역정치_묶음에_흡수되지_않는다():
    """68번 개선: 12/24 저녁 실사례 — 문체부 산하 공공기관 노조 반발(labor)이 경남 지역정치 묶음과 분리 유지된다."""
    union_labor = Article(
        title="문체부 산하 공공기관 노조들 “졸속·일방적 이전 전면 재검토하라”",
        url="https://www.khan.co.kr/national/labor/article/20261224",
        source="경향신문",
        summary="문화체육관광부 산하 공공기관 노동조합들이 정부의 공공기관 2차 지방이전 계획에 반대하며 전면 재검토를 촉구했다. " * 3,
        category="labor",
        importance=4,
        scope="national",
        response_needed="medium",
    )
    changwon_council = Article(
        title="창원시의회 “정부, 공공기관 2차 지방이전 전면 재검토해야”",
        url="https://www.idomin.com/news/articleView.html?idxno=999001",
        source="경남도민일보",
        summary="정부가 발표한 공공기관 2차 지방이전 결과를 두고 지역 정치권 반발이 커지는 가운데 창원시의회도 전면 재검토를 촉구했다. " * 3,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
        response_needed="high",
    )
    park_protest = Article(
        title="박완수 경남지사 “공공기관 이전, 원점서 재검토해야” - 매일경제",
        url="https://www.mk.co.kr/news/999002",
        source="구글알리미-경남도의회",
        summary="박완수 경남도지사가 경남 6곳 배정 결과에 반발해 청와대 앞에서 제2차 공공기관 지방이전 계획 전면 재검토 1인 시위를 벌였다. " * 3,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
        response_needed="medium",
    )
    gn_assembly = Article(
        title="경남도의회, 공공기관 2차 이전 '경남 6곳'에 규탄 결의안 의결",
        url="https://www.knnews.co.kr/news/999003",
        source="경남신문",
        summary="경남도의회가 정부의 제2차 공공기관 지방이전 경남 6곳 배정을 규탄하며 전면 재검토 결의안을 의결했다. " * 3,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
        response_needed="medium",
    )

    sections = build_sections(
        [union_labor, changwon_council, park_protest, gn_assembly],
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=None,
    )
    by_num = {s.number: s for s in sections}

    # 노동(1번) 섹션에 문체부 노조 기사가 독립 유지되고, 지역정치/시군 묶음은 노동 섹션으로 끌려가지 않는다
    assert 1 in by_num
    assert [g.primary.url for g in by_num[1].groups] == [union_labor.url]
    # 경남 지역정치 3건은 노조 기사와 분리된 채 6번 섹션 1개 묶음으로 모여 흩어지지 않는다
    assert 6 in by_num
    assert len(by_num[6].groups) == 1
    assert {a.url for a in by_num[6].groups[0].all_articles} == {
        changwon_council.url,
        park_protest.url,
        gn_assembly.url,
    }


def test_경남관련_other_4점이상_대응보통_기사는_6번섹션으로_구제하고_전국보통과_없음은_제외한다():
    """69번 개선: 12/24 저녁 실사례 — 통영 출신 윤이상 재심 무죄(other·4점·both·medium) 등이 6번 섹션으로 구제된다."""
    yun_both_medium = Article(
        title="통영 출신 故 윤이상 작곡가 '동백림 사건' 59년 만에 재심서 무죄",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=1500001",
        source="경남신문",
        summary="통영 출신 고 윤이상 작곡가가 동백림 사건 발생 59년 만에 재심에서 무죄를 선고받았다. " * 3,
        category="other",
        importance=4,
        scope="both",
        response_needed="medium",
    )
    gn_medium = Article(
        title="통영 해양수산 물류 거점 지정…남해안 어업권 갈등 해법 주목",
        url="https://www.idomin.com/news/articleView.html?idxno=1500002",
        source="경남도민일보",
        summary="통영 지역 해양수산 물류 거점 지정과 맞물려 어업권 조정 논의가 본격화되고 있다. " * 3,
        category="other",
        importance=4,
        scope="gyeongnam",
        response_needed="medium",
    )
    # 제외 대상 1: 전국(national) medium
    nat_medium = Article(
        title="검찰미래위 “공소취소 기준, 모든 사건에 적용할 수 있게 만들라는 것”",
        url="https://www.hani.co.kr/arti/society/1500003.html",
        source="한겨레",
        summary="검찰미래위원회가 공소취소 기준 적용 범위에 대한 의견을 밝혔다. " * 3,
        category="other",
        importance=4,
        scope="national",
        response_needed="medium",
    )
    # 제외 대상 2: 경남·both라도 response_needed == 'none'
    gn_none = Article(
        title="합천 문화축제 방문객 10만 명 돌파",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=1500004",
        source="경남신문",
        summary="합천 지역 문화축제에 방문객 10만 명이 다녀갔다. " * 3,
        category="other",
        importance=4,
        scope="gyeongnam",
        response_needed="none",
    )
    both_none = Article(
        title="남해안 관광 도로 개통 기념 행사 열려",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=1500005",
        source="경남신문",
        summary="남해안 관광 도로 개통을 기념하는 행사가 열렸다. " * 3,
        category="other",
        importance=4,
        scope="both",
        response_needed="none",
    )
    # 제외 대상 3: 경남·medium이라도 3점 이하
    gn_3_medium = Article(
        title="고성군, 소규모 어촌 체험 프로그램 확대 운영",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=1500006",
        source="경남신문",
        summary="고성군이 어촌 체험 프로그램을 확대 운영하기로 했다. " * 3,
        category="other",
        importance=3,
        scope="gyeongnam",
        response_needed="medium",
    )

    sections = build_sections(
        [yun_both_medium, gn_medium, nat_medium, gn_none, both_none, gn_3_medium],
        active_sections=PHASE1_ACTIVE,
        min_importance=3,
        max_items=None,
    )
    by_num = {s.number: s for s in sections}
    assert set(by_num.keys()) == {6}
    assert {g.primary.url for g in by_num[6].groups} == {
        yun_both_medium.url,
        gn_medium.url,
    }


def test_방송_코너_머리말과_전각파이프_꼬리표가_비교용_정규화에서_제거된다():
    """70번 개선: [핫라인]·【핫라인】·'핫라인 | '·[LIVE] 및 전각 '｜생중계' 꼬리표를 걷어내고 비교한다."""
    assert (
        normalize_title_for_comparison(
            '[핫라인] 정의당 "대법원장 탄핵 당장 철회"···與 김용남 "전남대 탄핵 규탄 91%면 끝난 것"'
        )
        == "정의당 대법원장 탄핵 당장 철회 與 김용남 전남대 탄핵 규탄 91%면 끝난 것"
    )
    assert (
        normalize_title_for_comparison("【핫라인】 정의당 대법원장 탄핵 철회 촉구")
        == "정의당 대법원장 탄핵 철회 촉구"
    )
    assert (
        normalize_title_for_comparison("핫라인 | 정의당 대법원장 탄핵 철회 촉구")
        == "정의당 대법원장 탄핵 철회 촉구"
    )
    assert (
        normalize_title_for_comparison(
            "[LIVE] 경남엔 공공기관 6곳뿐…정부 배치 결과에 경남도 유감 입장 발표｜오후 4시 생중계"
        )
        == "경남엔 공공기관 6곳뿐 정부 배치 결과에 경남도 유감 입장 발표"
    )


def test_대괄호_없는_현장칼럼_사설_기자수첩도_의견기사_상한과_후순위정렬에_포함된다():
    """12/27 실사례: '현장칼럼-...' 등 대괄호 없는 의견 말머리도 max_opinion_items=2 제한과 일반 보도 우선 정렬 대상이 된다."""
    from src.keyword_boost import is_opinion_title, load_keywords
    from src.section_builder import _is_editorial_title

    opinion_cfg = load_keywords()["opinion_boost_cap"]

    bracketless_opinions = [
        Article(
            title="현장칼럼-차트는 침묵하고 환자는 홀로 싸운다… 거대 병원의 오만, 무너지는 의료 신뢰",
            url="https://example.com/no-bracket/op-1",
            source="구글알리미-창원",
            summary="대형 병원의 진료 기록 관리와 환자 권리 문제를 짚은 현장칼럼이다. 의료 신뢰 회복이 시급하다. " * 2,
            category="welfare_care",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        Article(
            title="데스크칼럼-경남 제조업 하청 노동 안전망 재정비 시급",
            url="https://example.com/no-bracket/op-2",
            source="경남신문",
            summary="창원·거제 제조업 현장의 하청 노동자 안전관리 실태를 점검한 데스크칼럼이다. " * 2,
            category="labor",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        Article(
            title="기자수첩-공공기관 2차 이전 반발 정국의 진짜 쟁점",
            url="https://example.com/no-bracket/op-3",
            source="경남도민일보",
            summary="공공기관 2차 지방이전 배치를 둘러싼 지역 반발과 중앙정부 대응을 짚은 기자수첩이다. " * 2,
            category="regional_politics",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
        Article(
            title="경남시론: 기후위기 시대 석탄화력 폐쇄와 정의로운 전환",
            url="https://example.com/no-bracket/op-4",
            source="경남일보",
            summary="하동·삼천포 석탄화력발전소 폐쇄에 따른 노동자 전환 대책을 논한 시론이다. " * 2,
            category="climate",
            importance=4,
            scope="gyeongnam",
            response_needed="high",
        ),
    ]
    regular_articles = [
        Article(
            title="사설 구급차 불법 운행 적발…경남경찰 집중 단속",
            url="https://example.com/no-bracket/reg-1",
            source="경남도민일보",
            summary="경남경찰청이 무자격 사설 구급차 불법 운행 업체를 적발해 관계자들을 입건했다. " * 2,
            category="welfare_care",
            importance=4,
            scope="gyeongnam",
            response_needed="none",
        ),
        Article(
            title="창원 국가산단 하청 노동자 임금체불 해결 촉구 집회",
            url="https://example.com/no-bracket/reg-2",
            source="경남도민일보",
            summary="창원 국가산단 협력업체 노동자들이 임금체불 대책 마련을 촉구하며 시청 앞에서 집회를 열었다. " * 2,
            category="labor",
            importance=4,
            scope="gyeongnam",
            response_needed="none",
        ),
        Article(
            title="경남도의회, 공공기관 2차 이전 계획 전면 재검토 결의안 채택",
            url="https://example.com/no-bracket/reg-3",
            source="경남신문",
            summary="경남도의회가 제2차 공공기관 지방이전 계획의 재검토를 촉구하는 결의안을 본회의에서 의결했다. " * 2,
            category="regional_politics",
            importance=4,
            scope="gyeongnam",
            response_needed="none",
        ),
        Article(
            title="쉬운 우리말 내세운 2027년 기자수첩, 넘기다 실망한 이유",
            url="https://example.com/no-bracket/reg-4",
            source="오마이뉴스",
            summary="올해 발간된 우리말 안내 수첩의 표기 오류와 개선 과제를 취재한 기획 기사다. " * 2,
            category="climate",
            importance=4,
            scope="gyeongnam",
            response_needed="none",
        ),
    ]

    for op in bracketless_opinions:
        assert _is_editorial_title(op.title), f"사설·칼럼 말머리로 판별되어야 함: {op.title}"
    for reg in regular_articles:
        assert not _is_editorial_title(reg.title), f"일반 보도를 사설·칼럼으로 오탐하면 안 됨: {reg.title}"

    sections = build_sections(
        bracketless_opinions + regular_articles,
        active_sections={1, 2, 5, 6},
        min_importance=4,
        max_items=6,
        min_per_section=1,
        max_per_section=5,
        max_opinion_items=2,
        opinion_config=opinion_cfg,
    )

    selected_primaries = [g.primary for s in sections for g in s.groups]
    opinion_selected = [a for a in selected_primaries if is_opinion_title(a.title, opinion_cfg)]
    regular_selected = [a for a in selected_primaries if not is_opinion_title(a.title, opinion_cfg)]

    assert len(selected_primaries) == 6
    assert len(opinion_selected) == 2
    assert len(regular_selected) == 4
    assert {a.url for a in regular_selected} == {a.url for a in regular_articles}


def test_filter_unusable_groups_blocks_14d_stale_untrusted_swaps_group_and_protects_trusted():
    """2026-12-28 실사례: 14일 이상 지난 비신뢰 원문 대표는 묶음 내 정상 기사로 교체·단독 제외하고, 13일 이내와 신뢰 매체는 보호한다."""
    from datetime import datetime
    from src.section_builder import ArticleGroup, Section, filter_unusable_groups

    now = datetime(2026, 12, 28, 7, 0, 0)
    trusted = {"경남도민일보", "경남신문"}

    # 1. KBS 2026-04-03(269일 전) 비신뢰 대표 + 같은 묶음 정상 기사 → 정상 기사로 대표 교체
    kbs_stale = Article(
        title="'창원 준공영제 5년'…“예산 늘고 파업 반복” 대안은? - KBS 뉴스",
        url="https://news.kbs.co.kr/news/pc/view/view.do?ncd=8526579",
        source="구글알리미-창원",
        summary="창원 준공영제 5년 본문 보완 완료. " * 10,
        body_fetched=True,
        published_at=datetime(2026, 12, 27, 21, 15, 33),
        origin_published_at=datetime(2026, 4, 3),
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    fresh_related = Article(
        title="창원 시내버스 준공영제 개편 논의 본격화",
        url="https://www.idomin.com/news/articleView.html?idxno=20261228",
        source="경남도민일보",
        summary="창원시가 시내버스 준공영제 개편안을 두고 시민 공청회를 열었다. " * 6,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )

    # 2. 단독 15일 전 비신뢰 기사 → 제외
    stale_15d = Article(
        title="창원시 노사 갈등 대안 논의 - 지역뉴스",
        url="https://example.com/stale-15d",
        source="구글알리미-창원",
        summary="창원시 노사 갈등 대안을 논의하는 간담회가 열렸다. " * 6,
        body_fetched=True,
        origin_published_at=datetime(2026, 12, 13),
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )

    # 3. 13일 이내 비신뢰 기사 → 정상 통과
    fresh_13d = Article(
        title="창원 시내버스 노사 임단협 잠정 합의 - 지역뉴스",
        url="https://example.com/fresh-13d",
        source="구글알리미-창원",
        summary="창원 시내버스 노사가 임금단체협약에 잠정 합의했다. " * 6,
        body_fetched=True,
        origin_published_at=datetime(2026, 12, 15),
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )

    # 4. 신뢰 매체 기사는 원문 작성일이 20일 전이어도 오차단하지 않는다
    trusted_old = Article(
        title="경남 시내버스 준공영제 기획 특집",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=20261208",
        source="경남신문",
        summary="경남 시내버스 준공영제의 구조적 과제를 짚은 기획 보도다. " * 6,
        body_fetched=True,
        origin_published_at=datetime(2026, 12, 8),
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )

    sec = Section(
        number=6,
        name="경남 지역 정치·선거",
        emoji="🗳",
        articles=[kbs_stale, fresh_related, stale_15d, fresh_13d, trusted_old],
        groups=[
            ArticleGroup(primary=kbs_stale, related=[fresh_related]),
            ArticleGroup(primary=stale_15d),
            ArticleGroup(primary=fresh_13d),
            ArticleGroup(primary=trusted_old),
        ],
    )

    updated, dropped = filter_unusable_groups(
        [sec],
        trusted_sources=trusted,
        max_origin_age_days=14,
        now=now,
    )
    assert len(updated) == 1
    assert [g.primary.url for g in updated[0].groups] == [
        fresh_related.url,
        fresh_13d.url,
        trusted_old.url,
    ]
    assert [a.url for a in dropped] == [stale_15d.url]


def test_12월14일_BNK_경남은행_정의당_경남도당_성명은_5점_승격되고_창원시의원_기사와_병합탈락없이_발송된다():
    """12/14 저녁 실사례: 창원시의원 BNK 기사(4점)와 함께 들어온 정의당 경남도당 성명이 5점 승격·독립 유지·분량 제한에서도 보호된다."""
    from src.dedupe import deduplicate_similar
    from src.keyword_boost import apply_keyword_boost

    changwon_council = Article(
        title="창원시의원 일동 경남은행 통합 논의 중단 촉구 집단행동",
        url="https://www.knnews.co.kr/news/20261214-changwon",
        source="경남신문",
        summary="창원시의원 일동이 BNK금융지주의 경남은행 통합 논의 중단을 촉구하며 집단행동에 나섰다. " * 3,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
        response_needed="high",
    )
    jp_statement = Article(
        title='정의당 경남도당 "BNK, 경남은행 강제 합병 시도 중단하라"',
        url="https://www.knnews.co.kr/news/20261214-jp",
        source="경남신문",
        summary="정의당 경남도당은 성명을 내고 BNK금융지주의 경남은행 강제 합병 시도를 즉각 중단하라고 촉구했다. " * 3,
        category="justice_party",
        importance=4,
        scope="gyeongnam",
        response_needed="none",
    )
    # 다른 섹션의 5점·high 기사들을 다수 넣어 빡빡한 max_items 분량 제한에서도 밀리지 않는지 함께 검증
    competing_articles = [
        Article(
            title=f"경남 조선소 중대재해 긴급 대책 {i}",
            url=f"https://www.idomin.com/news/labor-{i}",
            source="경남도민일보",
            summary="경남 조선소 중대재해 관련 긴급 노사정 대책이 발표됐다. " * 3,
            category="labor",
            importance=5,
            scope="gyeongnam",
            response_needed="high",
        )
        for i in range(1, 5)
    ]

    # 1. 동일 회차 유사 제목 중복 제거 + 키워드 가산(정의당 경남도당 자동 5점 승격)
    deduped = deduplicate_similar([changwon_council, jp_statement, *competing_articles])
    assert {a.url for a in deduped} >= {changwon_council.url, jp_statement.url}

    boosted = apply_keyword_boost(deduped)
    assert jp_statement.importance == 5
    assert jp_statement.category == "justice_party"
    assert jp_statement.scope == "gyeongnam"
    assert changwon_council.importance == 4

    # 2. 일반 브리핑 분량(max_items=40)에서 창원시의원 기사와 병합되지 않고 섹션 7(정의당 — 경남)에 독립 포함된다
    sections = build_sections(
        boosted,
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=40,
    )
    by_num = {s.number: s for s in sections}
    assert 7 in by_num
    jp_urls = {a.url for a in by_num[7].articles}
    assert jp_statement.url in jp_urls
    assert changwon_council.url not in jp_urls

    # 창원시의원 기사도 병합·소실되지 않고 시군/지역정치 섹션에 독립 유지된다
    all_urls = {a.url for s in sections for a in s.articles}
    assert changwon_council.url in all_urls

    # 3. 빡빡한 분량 제한(max_items=3, 타 섹션 5점·high 다수)에서도 5점 정의당 경남도당 성명은 밀리지 않고 발송에 포함된다
    tight_sections = build_sections(
        boosted,
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=3,
        min_per_section=3,
    )
    tight_urls = {g.primary.url for s in tight_sections for g in s.groups}
    assert jp_statement.url in tight_urls


def test_정의당_경남도당_같은_성명_다매체_보도는_1건_묶음으로_정리되고_타기관과_분리된다():
    """경남신문과 경남도민일보가 같은 '정의당 경남도당 BNK 합병 중단 성명'을 보도하면 1건 묶음으로 합쳐지고 타 기관 기사와는 분리된다."""
    from src.keyword_boost import apply_keyword_boost

    knnews_jp = Article(
        title='정의당 경남도당 "BNK, 경남은행 강제 합병 시도 중단하라"',
        url="https://www.knnews.co.kr/news/jp-1",
        source="경남신문",
        summary="정의당 경남도당은 성명을 내고 BNK금융지주의 경남은행 강제 합병 시도를 즉각 중단하라고 촉구했다. " * 3,
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )
    idomin_jp = Article(
        title='정의당 경남도당 “지역금융 훼손하는 BNK 경남은행 합병 추진 즉각 철회하라”',
        url="https://www.idomin.com/news/jp-2",
        source="경남도민일보",
        summary="정의당 경남도당이 BNK금융지주의 경남은행 통합 추진을 강제 합병 시도라 비판하며 즉각 철회를 촉구했다. " * 3,
        category="justice_party",
        importance=4,
        scope="gyeongnam",
    )
    changwon_council = Article(
        title="창원시의원 일동 경남은행 통합 논의 중단 촉구 집단행동",
        url="https://www.knnews.co.kr/news/cw-1",
        source="경남신문",
        summary="창원시의원 일동이 경남은행 통합 논의 중단을 촉구했다. " * 3,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )

    articles = apply_keyword_boost([knnews_jp, idomin_jp, changwon_council])
    assert knnews_jp.importance == 5
    assert idomin_jp.importance == 5
    assert _is_same_issue(knnews_jp, idomin_jp) is True
    assert _is_same_issue(knnews_jp, changwon_council) is False
    assert _is_same_issue(idomin_jp, changwon_council) is False

    sections = build_sections(
        articles,
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=40,
    )
    by_num = {s.number: s for s in sections}
    assert 7 in by_num
    assert len(by_num[7].groups) == 1
    assert {a.url for a in by_num[7].groups[0].all_articles} == {knnews_jp.url, idomin_jp.url}
    assert len(by_num[7].groups[0].related) == 1


def test_연대정당_노동당_녹색당_성명은_노동_지역정치_시군_섹션으로_흡수되지_않고_보호된다():
    """섹션 간 중복 병합에서 노동당·녹색당(섹션 9) 공식 성명·논평은 노동·지역정치 등 타 섹션 묶음에 흡수되지 않고 독립 유지된다."""
    # 6번(경남 지역 정치·선거) 일반 보도 5점
    reg_bnk = Article(
        title="경남도의회, BNK 경남은행·부산은행 강제 합병 반대 결의안 채택",
        url="https://www.knnews.co.kr/news/allied-prot-100",
        source="경남신문",
        summary="경남도의회가 BNK금융지주의 경남은행 합병 움직임에 반대하는 결의안을 채택했다. " * 4,
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
    )
    # 1번(노동) 일반 보도 5점 (기존 비정당 섹션 간 1↔6 병합은 그대로 유지돼야 함)
    labor_bnk = Article(
        title="경남은행 노조, BNK 경남·부산은행 합병 반대 총력 대응",
        url="https://www.idomin.com/news/allied-prot-101",
        source="경남도민일보",
        summary="경남은행 노조가 BNK금융지주의 경남은행 합병 시도에 맞서 총력 대응을 선언했다. " * 4,
        category="labor",
        importance=5,
        scope="gyeongnam",
    )
    # 9번(노동당·녹색당 동향) 공식 성명 2건 (4점) → 1번·6번에 흡수되지 않고 9번 안에서 같은 성명 2건이 1묶음으로 유지돼야 함
    labor_party_1 = Article(
        title='노동당 경남도당 "BNK, 경남은행 강제 합병 시도 즉각 중단하라"',
        url="https://www.idomin.com/news/allied-prot-102",
        source="경남도민일보",
        summary="노동당 경남도당은 성명을 내고 BNK금융지주의 경남은행 강제 합병 시도를 즉각 중단하라고 촉구했다. " * 3,
        category="allied_parties",
        importance=4,
        scope="gyeongnam",
    )
    labor_party_2 = Article(
        title="노동당 경남도당 “지역금융 훼손하는 경남은행 합병 추진 철회하라” - 경남일보",
        url="https://www.gnnews.co.kr/news/allied-prot-103",
        source="구글알리미",
        summary="노동당 경남도당이 BNK의 경남은행 통합 추진 철회를 촉구하는 논평을 발표했다. " * 2,
        category="allied_parties",
        importance=4,
        scope="gyeongnam",
    )
    # 2번(기후)에 배치된 녹색당 공식 논평(4점)도 6번(지역정치) 일반 보도(5점)에 흡수되지 않도록 보호
    reg_coal = Article(
        title="하동군, 석탄화력발전소 폐쇄 대응 정부 지원 촉구",
        url="https://www.knnews.co.kr/news/allied-prot-200",
        source="경남신문",
        summary="하동군이 하동 석탄화력발전소 폐쇄에 따른 지역경제 지원 대책을 정부에 촉구했다. " * 4,
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
    )
    green_coal = Article(
        title='녹색당, "하동 석탄화력발전소 폐쇄, 정의로운 전환 대책 마련하라" 논평',
        url="https://www.idomin.com/news/allied-prot-201",
        source="경남도민일보",
        summary="녹색당이 하동 석탄화력발전소 폐쇄에 따른 노동자·지역사회 정의로운 전환 대책을 촉구하는 논평을 냈다. " * 4,
        category="climate",
        importance=4,
        scope="gyeongnam",
    )

    sections = build_sections(
        [reg_bnk, labor_bnk, labor_party_1, labor_party_2, reg_coal, green_coal],
        active_sections=PHASE1_ACTIVE,
        min_importance=4,
        max_items=None,
    )

    by_num = {s.number: s for s in sections}
    # 1. 일반 보도(1번·6번 BNK)는 1번으로 정상 교차 병합, 노동당 성명 2건은 9번에 독립 1묶음으로 보호
    assert {1, 2, 6, 9}.issubset(by_num.keys())
    assert {a.url for a in by_num[1].articles} == {reg_bnk.url, labor_bnk.url}
    assert len(by_num[9].groups) == 1
    assert {a.url for a in by_num[9].articles} == {labor_party_1.url, labor_party_2.url}
    # 2. 녹색당 논평(2번)도 하동 지역정치 보도(6번)에 흡수되지 않고 2번에 독립 유지
    assert {a.url for a in by_num[2].articles} == {green_coal.url}
    assert {a.url for a in by_num[6].articles} == {reg_coal.url}


def test_is_stale_no_body_video_article_blocks_24h_old_empty_video_and_keeps_kbs_script_and_fresh():
    """2026-12-25 KBS경남 실사례: 하루(24시간) 넘은 본문 없는 영상은 차단하고, 원고 추출 KBS경남 영상과 최신 영상은 유지한다."""
    from datetime import datetime, timedelta, timezone
    from src.collect import extract_video_title_date
    from src.section_builder import (
        ArticleGroup,
        Section,
        filter_unusable_groups,
        is_stale_no_body_video_article,
    )

    kst = timezone(timedelta(hours=9))
    now_1228_eve = datetime(2026, 12, 28, 18, 14, tzinfo=kst)
    now_1229_am = datetime(2026, 12, 29, 7, 0, tzinfo=kst)

    # 1. 제목 날짜 추출 검증 (방송 날짜 태그 vs 통계·회고 문구)
    assert extract_video_title_date("2026.12.25 (금) | 박완수·조규일, 국토부·청와대 찾아 전면 재검토 촉구") == datetime(2026, 12, 25)
    assert extract_video_title_date("박완수 지사 기자회견 (2026.12.25/뉴스데스크/MBC경남)") == datetime(2026, 12, 25)
    assert extract_video_title_date("박완수 지사 기자회견 / KBS 2026.12.25.") == datetime(2026, 12, 25)
    assert extract_video_title_date("박완수 지사 기자회견 ㅣ26년 12월 25일 MBC경남") == datetime(2026, 12, 25)
    assert extract_video_title_date("2024년 12월 3일 이후 2년, 시민사회 평가") is None
    assert extract_video_title_date("2020.01.01 대비 수출 실적 변화") is None

    # 2. 실사례: 12/25 KBS경남 본문 없는 영상 (유튜브 업로드 12/28이지만 제목 날짜 2026.12.25) → 차단
    kbs_1225_empty = Article(
        title="2026.12.25 (금) | 박완수·조규일, 국토부·청와대 찾아 전면 재검토 촉구",
        url="https://www.youtube.com/watch?v=2iOFHOirGMA",
        source="KBS경남",
        summary="",
        published_at=datetime(2026, 12, 28, 6, 39, 52),
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
    )
    assert is_stale_no_body_video_article(kbs_1225_empty, now=now_1228_eve) is True

    # 3. 예외: 방송 원고(80자 이상)가 정상 추출된 KBS경남 영상은 과거 날짜·24시간 초과여도 유지
    kbs_1225_with_script = Article(
        title="2026.12.25 (금) | 박완수·조규일, 국토부·청와대 찾아 전면 재검토 촉구",
        url="https://www.youtube.com/watch?v=kbsScriptOK",
        source="KBS경남",
        summary=(
            "[앵커] 박완수 경남도지사와 조규일 진주시장이 국토부와 청와대를 찾아 "
            "2차 공공기관 지방이전 계획의 전면 재검토를 촉구했습니다. [리포트] 경남 홀대 논란이 커지고 있습니다."
        ),
        published_at=datetime(2026, 12, 25, 10, 0, 0),
        category="regional_politics",
        importance=5,
        scope="gyeongnam",
    )
    assert is_stale_no_body_video_article(kbs_1225_with_script, now=now_1228_eve) is False

    # 4. 제목 날짜는 없지만 published_at이 24시간 이상 지난 본문 없는 영상 → 차단
    old_published_video = Article(
        title="창원 산단 노동자 집회 현장 - YouTube",
        url="https://www.google.com/url?url=https://www.youtube.com/watch?v=oldPub25h",
        source="구글알리미-창원",
        summary="짧은 설명",
        published_at=datetime(2026, 12, 27, 8, 0, 0),  # 12/28 09:14 UTC 대비 25시간 전
        category="labor",
        importance=4,
        scope="gyeongnam",
    )
    assert is_stale_no_body_video_article(old_published_video, now=now_1228_eve) is True

    # 5. 어제(12/28) 방송·업로드된 본문 없는 영상은 다음 날 아침(12/29 07:00 KST) 기준 24시간 이내 → 유지
    fresh_yesterday_video = Article(
        title='2026.12.28 (월) | 창녕군, 상하수도 요금 인상…"시설 유지 불가피"',
        url="https://www.youtube.com/watch?v=ruQrSyUhO6c",
        source="KBS경남",
        summary="",
        published_at=datetime(2026, 12, 28, 1, 10, 4),  # 12/28 22:00 UTC 대비 20시간 50분 전
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    assert is_stale_no_body_video_article(fresh_yesterday_video, now=now_1229_am) is False

    # 6. collect_from_feed에서 꼬리 날짜가 제거돼 origin_published_at에 보존된 MBC경남 12/25 빈 영상 → 차단
    mbc_1225_stripped = Article(
        title="박완수 지사 기자회견",
        url="https://www.youtube.com/watch?v=mbcStripped1225",
        source="MBC경남",
        summary="",
        published_at=datetime(2026, 12, 28, 7, 0, 0),
        origin_published_at=datetime(2026, 12, 25),
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    assert is_stale_no_body_video_article(mbc_1225_stripped, now=now_1228_eve) is True

    # 7. filter_unusable_groups 통합: 단독 노후 빈 영상은 제외, 관련 정상 기사가 있으면 대표 교체 유지
    normal_article = Article(
        title="박완수 지사 기자회견 전문 보도",
        url="https://www.idomin.com/news/articleView.html?idxno=99999",
        source="경남도민일보",
        summary="박완수 경남도지사가 기자회견을 열고 2차 공공기관 이전 계획 전면 재검토를 촉구했다. " * 4,
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )
    sec = Section(
        number=6,
        name="경남 지역 정치·선거",
        emoji="🗳",
        articles=[kbs_1225_empty, kbs_1225_with_script, old_published_video, mbc_1225_stripped, normal_article],
        groups=[
            ArticleGroup(primary=kbs_1225_empty),
            ArticleGroup(primary=kbs_1225_with_script),
            ArticleGroup(primary=old_published_video),
            ArticleGroup(primary=mbc_1225_stripped, related=[normal_article]),
        ],
    )
    updated, dropped = filter_unusable_groups(
        [sec],
        trusted_sources={"KBS경남", "MBC경남", "경남도민일보"},
        no_body_video_max_age_hours=24,
        now=now_1228_eve,
    )
    assert len(updated) == 1
    assert [g.primary.url for g in updated[0].groups] == [
        kbs_1225_with_script.url,
        normal_article.url,
    ]
    assert {a.url for a in dropped} == {kbs_1225_empty.url, old_published_video.url}
