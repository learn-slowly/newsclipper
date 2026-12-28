"""키워드 가산 테스트 — 의회 핵심 일정 가산·기부/봉사 소식 가산 제외 (2026-11-30)

실제 config/keywords.yaml을 그대로 읽어서, 설정과 코드가 함께 의도대로 동작하는지 확인한다.
AI 호출은 없다 (분류 점수는 테스트에서 직접 넣는다).
"""

from pathlib import Path

from src.collect import Article
from src.keyword_boost import (
    apply_keyword_boost,
    calc_keyword_boost,
    find_council_agenda_match,
    is_boost_excluded,
    is_gyeongnam_justice_party_article,
    is_opinion_title,
    load_keywords,
)

PROMPT_PATH = Path(__file__).parent.parent / "src" / "prompts" / "classify.txt"


def _article(title: str, importance: int, scope: str, summary: str = "") -> Article:
    a = Article(title=title, url=f"http://example.com/{title}", source="테스트", summary=summary)
    a.importance = importance
    a.scope = scope
    return a


# ── 1. 의회 핵심 일정 가산 ─────────────────────────


def test_지역명_없는_도의회_예산심사_기사가_가산된다():
    """MBC경남 '도의회, 내일부터 새해 예산안 심사 돌입'(3점 탈락) 같은 기사가 4점이 된다."""
    a = _article("도의회, 내일부터 새해 예산안 심사 돌입", 3, "gyeongnam")
    apply_keyword_boost([a])
    assert a.importance == 4


def test_교차매칭과_의회일정이_둘다_맞으면_최대_2점():
    """'경남'+'도의회'(교차 매칭)와 '도의회'+'예산'(의회 일정)이 둘 다 맞으면 +2 (레고님 결정 2026-11-30)."""
    a = _article("경남도의회, 2027년도 예산안 심사 착수", 2, "gyeongnam")
    apply_keyword_boost([a])
    assert a.importance == 4


def test_교차매칭끼리는_여러개_맞아도_1점():
    """지역명×주제어가 여러 개 맞아도(창원+노동, 창원+파업, 창원+해고) 교차 매칭은 +1만."""
    a = _article("창원 노동자 파업, 해고 철회 요구", 2, "gyeongnam")
    apply_keyword_boost([a])
    assert a.importance == 3


def test_합계_상한은_설정으로_조절된다():
    """max_total_boost를 1로 두면 둘 다 맞아도 +1 (예전 방식)."""
    assert calc_keyword_boost(True, True, 1, 1, 2) == 2
    assert calc_keyword_boost(True, True, 1, 1, 1) == 1
    assert calc_keyword_boost(True, False, 1, 1, 2) == 1
    assert calc_keyword_boost(False, True, 1, 1, 2) == 1
    assert calc_keyword_boost(False, False, 1, 1, 2) == 0


def test_설정파일의_상한을_1로_바꾸면_예전처럼_1점(tmp_path):
    import yaml

    config = load_keywords()
    config["council_agenda"]["max_total_boost"] = 1
    path = tmp_path / "keywords.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")

    a = _article("경남도의회, 2027년도 예산안 심사 착수", 2, "gyeongnam")
    apply_keyword_boost([a], keywords_path=path)
    assert a.importance == 3


def test_타지역_의회는_의회일정_가산_없음():
    """'경북도의회'에도 '도의회' 글자가 있지만 경남이 아니므로 가산하지 않는다 (AI가 scope를 잘못 줘도)."""
    a = _article("김진욱 경북도의회 예결위원장 “예산 철저히 심사”", 2, "both")
    apply_keyword_boost([a])
    assert a.importance == 2


def test_전국기사로_판정되면_의회일정_가산_없음():
    a = _article("시의회, 내년 예산안 심의 돌입", 3, "national")
    apply_keyword_boost([a])
    assert a.importance == 3


def test_의회말만_있고_일정말이_없으면_가산_없음():
    config = load_keywords()["council_agenda"]
    assert find_council_agenda_match("도의회 의장 동정", config) is None
    assert find_council_agenda_match("시의회 행정사무감사 돌입", config) == "시의회+행정사무감사"


def test_가산후에도_5점을_넘지_않는다():
    a = _article("도의회, 조례안 심사", 5, "gyeongnam")
    apply_keyword_boost([a])
    assert a.importance == 5


# ── 2. 기부·봉사·나눔·행사 소식은 가산 제외 ──────────


def test_기부_기탁_기사는_지역_가산을_받지_않는다():
    """'웅상'(지역)+'노인'(복지)으로 +1 되던 쌀 기탁 기사가 그대로 2점에 머문다."""
    a = _article("웅상라이온스클럽, 웅상노인복지관에 쌀 340kg 기탁", 2, "gyeongnam")
    apply_keyword_boost([a])
    assert a.importance == 2


def test_김장_나눔_행사_기사도_가산_제외():
    titles = [
        "상북면 새마을남녀지도자협, 사랑의 김장김치 나눔",
        "양산시청소년회관, 청소년문화예술단 버스킹 성료",
        "양산시 청년정책단, 웅상종합사회복지관에 50만원 기탁",
    ]
    articles = [_article(t, 2, "gyeongnam") for t in titles]
    apply_keyword_boost(articles)
    assert [a.importance for a in articles] == [2, 2, 2]


def test_쟁점이_함께_있으면_가산_제외의_예외():
    """제목에 노동·예산 같은 쟁점 말이 있으면 기부 단어가 있어도 가산을 준다."""
    a = _article("양산 노조, 해고 노동자 돕기 성금 모아", 3, "gyeongnam")
    apply_keyword_boost([a])
    assert a.importance == 4


def test_정책_사설은_가산_제외_대상이_아니다():
    """학교급식실 인력 사설처럼 기부·행사 말이 없는 기사는 평소대로 가산."""
    config = load_keywords()["boost_exclude"]
    assert not is_boost_excluded("[사설] 양산 학교급식실 조리 인력 부족, 교육청이 나서야", config)
    a = _article("[사설] 양산 학교급식실 조리 인력 부족, 교육청이 나서야", 3, "gyeongnam")
    apply_keyword_boost([a])
    assert a.importance == 4


def test_기존_교차매칭_가산은_그대로():
    """바뀐 규칙이 기존 지역명×주제어 가산을 깨지 않는다."""
    a = _article("물금 지역 공장 노동자 파업", 3, "national")
    apply_keyword_boost([a])
    assert a.importance == 4
    assert a.scope == "both"


# ── 3. 분류 프롬프트에 새 기준이 들어 있는지 ─────────


def test_분류_프롬프트에_기부_봉사_기준이_있다():
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "기부·봉사·나눔" in prompt
    assert "2점 이하" in prompt
    assert "정책·예산·노동 쟁점" in prompt
    # 고정 system 프롬프트에 기사별 자리표시자가 섞이지 않아야 한다
    assert "{title}" not in prompt


def test_유튜브_SNS_홍보_매매_맛집은_가산_제외하고_실질_지역뉴스는_유지():
    """맛집·부동산 매매·임플란트·라이브 스트리밍은 가산 제외, 실질 지역 현안 SNS와 인권 복합어(성매매)는 보호."""
    promo_articles = [
        _article("[건-175] 거제 촌집 매매 집 옆 텃밭만 188평 - YouTube", 3, "gyeongnam", summary="거제 주거 공간"),
        _article("마산역 40년 맛집 잉어회 소개 - YouTube", 3, "gyeongnam", summary="마산 지역 음식"),
        _article("마산 치과 내비게이션 임플란트 비용 - YouTube", 3, "gyeongnam", summary="마산 의료 안내"),
        _article("창원 병원 홍보 라이브 스트리밍 - YouTube", 3, "gyeongnam", summary="창원 의료 방송"),
    ]
    apply_keyword_boost(promo_articles)
    assert [a.importance for a in promo_articles] == [3, 3, 3, 3]

    # 실질적 지역 현안을 담은 SNS 글과 성매매/인신매매 사회 기사는 정상 가산
    real_sns = _article(
        "경남 김해 고등학교 학교폭력 피해자 보호 조치 미흡 - Instagram",
        3,
        "gyeongnam",
    )
    rights_news = _article(
        "[사설] 창원 성매매 집결지 폐쇄 후 여성 인권 대책 서둘러야",
        3,
        "gyeongnam",
    )
    apply_keyword_boost([real_sns, rights_news])
    assert real_sns.importance == 4
    assert rights_news.importance == 4


def test_분류_프롬프트에_타정당_정의당언급_및_유튜브SNS_내용판정_기준이_있다():
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "다른 정당" in prompt
    assert "유튜브·SNS" in prompt
    assert "실질적 지역 현안" in prompt
    assert "{title}" not in prompt


def test_행사_시상_표창_예방교육_보도자료는_가산_제외하고_실제_사고_쟁점은_보호():
    """기념식·시상식·표창·예방교육·안전교육·수료식은 가산 제외 (산재 예방교육 포함), 사고·예산·민주항쟁은 보호."""
    ceremonial_articles = [
        _article("마산자유무역지역 기업협회, 산업재해·안전사고 예방교육 열어", 4, "gyeongnam", summary="마산 산재 예방"),
        _article("창원공단, 산재 예방교육 실시", 3, "gyeongnam"),
        _article("경남경영인의 날 기념식…노동 유공자 표창", 4, "gyeongnam"),
        _article("국립마산병원, 대통령 표창 수상 - YouTube", 3, "gyeongnam", summary="마산 의료 기관"),
        _article("거제시 청년 서포터즈 수료식 개최", 3, "gyeongnam"),
        _article("거제시장애인체육상 시상식 개최", 3, "gyeongnam"),
        _article("양산시 노동자 안전교육 실시", 3, "gyeongnam"),
    ]
    before = [a.importance for a in ceremonial_articles]
    apply_keyword_boost(ceremonial_articles)
    assert [a.importance for a in ceremonial_articles] == before

    # 실제 사고·예산 삭감·민주항쟁 기념식은 예외로 가산 보호
    protected = [
        _article("부마민주항쟁 기념식에 창원 시장 참석", 3, "gyeongnam"),
        _article("거제 조선소 산재 사망 사고…유족, 안전교육 부실 고발", 3, "gyeongnam"),
        _article("경남도의회, 안전교육 예산 삭감 논란", 3, "gyeongnam"),
    ]
    apply_keyword_boost(protected)
    assert all(a.importance >= 4 for a in protected)


def test_분류_프롬프트에_중대재해_4점이상_및_행사성_3점이하_기준이_있다():
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "중대재해·산업재해 사고 발생" in prompt
    assert "4점 이상" in prompt
    assert "행사성 보도자료" in prompt
    assert "3점 이하" in prompt
    assert "{title}" not in prompt


def test_일반_건강_생활상식_칼럼은_가산_제외된다():
    """12/3 실사례 '[거제 건강 톡톡] 아픈 근로자, 업무에 복귀해도 괜찮을까?' 등 건강 칼럼은 가산을 받지 않는다."""
    health_columns = [
        _article(
            "[거제 건강 톡톡] 아픈 근로자, 업무에 복귀해도 괜찮을까?",
            4,
            "gyeongnam",
            summary="근로자의 건강 상태와 업무 환경을 함께 살펴보는 직업환경의학은 산업현장의 안전을 위한 접근이다.",
        ),
        _article("[거제 건강톡톡] 노동자 허리 디스크 예방법", 3, "gyeongnam", summary="거제 노동자 건강"),
        _article("[건강칼럼] 산재 이후 재활 운동과 생활 습관", 3, "gyeongnam", summary="창원 산재 의료"),
        _article("[건강상식] 겨울철 경남 어르신 낙상 예방", 3, "gyeongnam", summary="경남 노인 복지"),
        _article("[의료상식] 양산 직장인 만성 피로 관리법", 3, "gyeongnam", summary="양산 의료"),
    ]
    before = [a.importance for a in health_columns]
    apply_keyword_boost(health_columns)
    assert [a.importance for a in health_columns] == before


def test_분류_프롬프트에_건강칼럼_3점이하_및_주요노조_전면파업예고_4점이상_기준이_있다():
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "일반 건강·생활 상식·교양 칼럼" in prompt
    assert "전면파업 예고" in prompt
    assert "총파업 예고" in prompt
    assert "단식농성 돌입" in prompt
    assert "근로복지공단" in prompt
    assert "{title}" not in prompt


def test_의전성_명예조합원_위촉식과_포토뉴스는_가산_제외된다():
    """명예조합원 가입·위촉식·감사패·[포토뉴스]는 '노조'·지역명이 있어도 가산되지 않는다."""
    articles = [
        _article("강기윤 창원시장, 공무원노조 명예조합원 가입", 4, "gyeongnam", summary="창원 노조 가입"),
        _article("[포토뉴스] 창원시 청년 정책 간담회 현장", 4, "gyeongnam", summary="창원 청년"),
        _article("양산시 노인 돌봄 위원 위촉식 개최", 3, "gyeongnam", summary="양산 돌봄"),
        _article("김해시 노동 유공자 감사패 전달", 3, "gyeongnam", summary="김해 노동"),
    ]
    before = [a.importance for a in articles]
    apply_keyword_boost(articles)
    assert [a.importance for a in articles] == before


def test_사설_칼럼_기고는_가산이_붙어도_최대_4점을_넘지_않는다():
    """사설·칼럼·기고·[촉석루]·[세상을 보며]는 3→4점 가산은 허용하되 5점으로는 올리지 않는다."""
    from_four = [
        _article("[사설] 경남도의회 내년 예산안 심사 철저해야", 4, "gyeongnam"),
        _article("[기고] 창원 제조업 노동자 안전 대책 시급하다", 4, "gyeongnam"),
        _article("[칼럼] 경남 기후위기 대응과 재생에너지 전환", 4, "gyeongnam"),
        _article("[촉석루] 진주 지역 정치의 새 과제", 4, "gyeongnam"),
        _article("[세상을 보며] 경남 청년 주거 복지 해법", 4, "gyeongnam"),
    ]
    apply_keyword_boost(from_four)
    assert [a.importance for a in from_four] == [4, 4, 4, 4, 4]

    # 3점짜리 사설에 교차매칭(+1) + 의회일정(+1)이 겹쳐도 5점이 아닌 4점 상한에 머문다
    editorial_three = _article("[사설] 경남도의회 2027년 예산안 심사 돌입", 3, "gyeongnam")
    apply_keyword_boost([editorial_three])
    assert editorial_three.importance == 4

    # 일반 스트레이트 보도는 기존대로 5점 가산이 정상 작동한다
    straight_news = _article("경남도의회, 내년 예산안 심사 돌입", 4, "gyeongnam")
    apply_keyword_boost([straight_news])
    assert straight_news.importance == 5


def test_변형_칼럼_시론_사설_포토_발언대는_가산여부_무관하게_4점_상한이_강제된다():
    """변형 의견·포토 말머리는 AI가 이미 5점을 준 경우와 비가산 기사까지 모두 4점으로 제한한다."""
    config = load_keywords()
    opinion_cfg = config["opinion_boost_cap"]
    exclude_cfg = config["boost_exclude"]

    # 1. 변형 말머리 및 지역지 고유 칼럼 머리말 인식 확인
    variant_titles = [
        "[의원칼럼] 지방자치와 예산 감시",
        "[경제인칼럼] 지역 제조업 위기 해법",
        "[경남시론] 부울경 메가시티 재논의",
        "[열린시론] 지방소멸 대책",
        "[천왕봉] 폐교 활용, 지역 공동체와 함께 풀어야",
        "[촉석루] 진주 원도심 활성화 과제",
        "[정정당담] 지방의회 예산 심사의 원칙",
        "[기자의 시각] 하청 노동자 안전망 왜 비어 있나",
        "[기자의시각] 지역 돌봄 인력 처우 개선 시급",
        "[경남사설] 도의회 예산 심사 철저해야",
        "[독자기고] 시내버스 준공영제 개선",
        "[오마이포토] 철도노조 기자회견 현장",
        "[포토누스] 김해시 간담회 현장",
        "[기자 발언대] 지방의회 감시 기능",
        "[5분발언] 창원시 교통 대책 촉구",
    ]
    for t in variant_titles:
        assert is_opinion_title(t, opinion_cfg), f"의견·포토 말머리로 인식되어야 함: {t}"

    # 2. 키워드 가산이 아예 안 걸리는 전국 5점 기사도 4점 상한이 강제된다
    ai_five_no_boost = [_article(t, 5, "national") for t in variant_titles]
    apply_keyword_boost(ai_five_no_boost)
    assert [a.importance for a in ai_five_no_boost] == [4] * len(variant_titles)

    # 3. 포토누스·오마이포토는 boost_exclude 및 strict_event_keywords로 가산 제외된다
    assert "포토누스" in exclude_cfg["keywords"]
    assert "오마이포토" in exclude_cfg["keywords"]
    assert "포토누스" in exclude_cfg["strict_event_keywords"]
    assert "오마이포토" in exclude_cfg["strict_event_keywords"]

    photo_three = [
        _article("[포토누스] 창원 노동자 집회 현장", 3, "gyeongnam"),
        _article("[오마이포토] 경남 노조 기자회견", 3, "gyeongnam"),
    ]
    apply_keyword_boost(photo_three)
    assert [a.importance for a in photo_three] == [3, 3]

    # 4. 대괄호 말머리가 없는 일반 스트레이트 보도는 상한 오탐 없이 5점을 유지한다
    straight = _article("창원시의원, 5분 자유발언서 복지 예산 삭감 지적", 5, "gyeongnam")
    assert not is_opinion_title(straight.title, opinion_cfg)
    apply_keyword_boost([straight])
    assert straight.importance == 5


def test_교차매칭_단독가산은_4점_상한이_적용되고_AI_5점과_의회일정은_5점이_허용된다(tmp_path):
    """일반 교차 매칭은 3→4점 승격만 허용하고 4→5점 과밀을 막으며, AI 5점과 의회 일정은 5점을 허용한다."""
    import yaml

    config = load_keywords()
    assert config["cross_boost_max_importance"] == 4

    # 1. 3점 + 일반 교차 매칭 → 4점 승격 유지
    three_cross = _article("창원 공장 노동자 파업 돌입", 3, "gyeongnam")
    # 2. 4점 + 일반 교차 매칭(의회 일정 없음) → 5점으로 올리지 않고 4점 유지
    four_cross = _article("경남 청년 일자리 질 분석 보고서 발표", 4, "gyeongnam")
    # 3. AI가 직접 5점을 준 기사 + 교차 매칭 → 5점 그대로 유지 (4점으로 깎지 않음)
    five_ai = _article("창원 조선소 중대재해 사망 사고 발생", 5, "gyeongnam")
    # 4. 4점 + 의회 핵심 일정 가산 → 5점 허용
    four_council = _article("경남도의회, 내년도 예산안 심사 돌입", 4, "gyeongnam")
    # 5. 4점 + 의회 핵심 일정이지만 [사설] → 기존 사설 4점 상한 유지
    four_editorial_council = _article("[사설] 경남도의회 내년도 예산안 심사 철저해야", 4, "gyeongnam")

    apply_keyword_boost([three_cross, four_cross, five_ai, four_council, four_editorial_council])

    assert three_cross.importance == 4
    assert four_cross.importance == 4
    assert five_ai.importance == 5
    assert four_council.importance == 5
    assert four_editorial_council.importance == 4

    # 6. 설정 파일에서 cross_boost_max_importance를 5로 바꾸면 교차 매칭 단독도 5점이 가능하다
    config["cross_boost_max_importance"] = 5
    custom_path = tmp_path / "keywords_cap5.yaml"
    custom_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    custom_four = _article("경남 청년 일자리 질 분석 보고서 발표", 4, "gyeongnam")
    apply_keyword_boost([custom_four], keywords_path=custom_path)
    assert custom_four.importance == 5


def test_공공기관_홍보성_행사_키워드는_가산_제외되고_쟁점_예외는_유지된다():
    """12/9 경남교육청 보도자료 등 홍보성 행사 키워드 10종은 가산 제외, 예산·삭감 등 쟁점 예외는 보호한다."""
    promo_titles = [
        "경남교육청, ‘초등 기초학력 이음-성장 성과 공유회’ 개최",
        "경남교육청, 직업계고 혁신지구 성과공유회 열어",
        "경남교육청, 통합교육지원단 성과 나눔회 개최",
        "경남교육청, 학교 현장 지원 성과나눔회 성황",
        "경남교육청, 대구교육청과 국제 바칼로레아(IB) 도입 업무 협약 체결",
        "창원시, 대학과 청년 일자리 업무협약 체결",
        "김해시, 지역 의료기관과 돌봄 MOU 체결",
        "경상남도 교육정책협의회 출범, 각계 전문가 25명 위촉",
        "경남교육청, 직업계고 취업 담당자 역량 강화 연수 실시",
        "양산시 청년 서포터즈 발대식 개최",
    ]
    promo_articles = [_article(t, 3, "gyeongnam") for t in promo_titles]
    apply_keyword_boost(promo_articles)
    assert [a.importance for a in promo_articles] == [3] * len(promo_titles)

    # 기존 exception_keywords(예산·삭감·비리·파업 등)가 제목에 있으면 예외로 정상 가산
    issue_articles = [
        _article("경남도의회, 교육청 연수 예산 삭감 논란", 3, "gyeongnam"),
        _article("창원시 청년 일자리 업무협약 특혜 의혹·비리 감사 착수", 3, "gyeongnam"),
    ]
    apply_keyword_boost(issue_articles)
    assert all(a.importance >= 4 for a in issue_articles)


def test_other_카테고리와_짧은_유튜브SNS_기사는_교차가산과_both승격을_막고_의회일정은_유지한다():
    """12/13 실사례: category=other 기사나 200자 미만 SNS 릴스는 교차 가산·both 승격을 막고 정상 뉴스·의회 일정은 유지한다."""
    # 1. 12/13 실사례: 1946년 역사 설명 인스타그램 릴스 (구글 리다이렉트, 90자 미리보기, category=other)
    insta_reel = Article(
        title="1946년 마산 노동 역사 설명 릴스 - Instagram",
        url="https://www.google.com/url?rct=j&sa=t&url=https://www.instagram.com/reel/abc123/&ct=ga",
        source="구글알리미-마산",
        summary="1946년 마산 지역 노동자들의 역사적 배경과 당시 생활상을 짧게 소개하는 릴스 영상입니다...",
    )
    insta_reel.category = "other"
    insta_reel.importance = 3
    insta_reel.scope = "national"

    # 2. category가 labor로 분류됐더라도 200자 미만 짧은 SNS 주소 기사면 교차 가산·both 승격 제외
    short_sns_labor = Article(
        title="마산 노동 현안 짧은 클립 - Instagram",
        url="https://www.instagram.com/reel/xyz999/",
        source="구글알리미-마산",
        summary="마산 노동 현안 짧은 소개글입니다.",
    )
    short_sns_labor.category = "labor"
    short_sns_labor.importance = 3
    short_sns_labor.scope = "national"

    # 3. 일반 매체라도 AI가 category=other로 분류한 기사는 교차 가산·both 승격 제외
    other_news = Article(
        title="창원 전통시장 주말 플리마켓 개장",
        url="https://www.idomin.com/news/999",
        source="경남도민일보",
        summary="창원 전통시장에서 주말 문화 체험 행사가 열립니다. " * 10,
    )
    other_news.category = "other"
    other_news.importance = 3
    other_news.scope = "national"

    # 4. 200자 이상 충분한 방송 원고가 있는 유튜브(KBS경남 등) + 정상 카테고리는 교차 가산 정상 허용
    long_yt = Article(
        title="창원 산단 하청 노동자 파업 돌입",
        url="https://www.youtube.com/watch?v=kbs12345",
        source="KBS경남",
        summary="[앵커] 창원 국가산단 하청 노동자들이 임금 체불 해소를 촉구하며 전면 파업에 돌입했습니다. " * 5,
    )
    long_yt.category = "labor"
    long_yt.importance = 3
    long_yt.scope = "gyeongnam"

    # 5. 본문이 짧은 유튜브(MBC경남 등)라도 경남 의회 핵심 일정 가산은 기존대로 유지
    yt_council = Article(
        title="도의회, 내일부터 새해 예산안 심사 돌입",
        url="https://www.youtube.com/watch?v=mbc12345",
        source="MBC경남",
        summary="",
    )
    yt_council.category = "regional_politics"
    yt_council.importance = 3
    yt_council.scope = "gyeongnam"

    apply_keyword_boost([insta_reel, short_sns_labor, other_news, long_yt, yt_council])

    assert insta_reel.importance == 3
    assert insta_reel.scope == "national"
    assert short_sns_labor.importance == 3
    assert short_sns_labor.scope == "national"
    assert other_news.importance == 3
    assert other_news.scope == "national"
    assert long_yt.importance == 4
    assert yt_council.importance == 4


def test_분류_프롬프트에_과거역사_교양_비시사_콘텐츠_1_2점_기준이_있다():
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "과거 역사 해설" in prompt
    assert "오늘의 시사·현안" in prompt
    assert "1~2점" in prompt
    assert "{title}" not in prompt


def test_제목에_타시도_지자체명이_있고_확실한_경남근거가_없으면_교차가산과_both승격을_막는다():
    """12/13 실사례: '오산시, 양산1초...시장'처럼 동명이인 지명이 섞인 타 시도 기사는 교차 가산·both 승격·의회 가산을 막는다."""
    # 1. '오산시' + '양산1초' + '시장' — 과거에는 '양산'+'시장' 교차 매칭으로 +1 및 scope=both로 오승격됐다
    osan_school = _article(
        "오산시, 양산1초 통학로 안전점검…이권재 시장 현장 방문",
        3,
        "national",
        summary="경기도 오산시 양산동 양산1초 개교를 앞두고 이권재 오산시장이 현장을 점검했다.",
    )
    osan_school.category = "youth"

    # 2. AI가 scope=gyeongnam으로 오판했더라도 제목에 '오산시의회'가 있고 확실한 경남 근거가 없으면 의회·교차 가산 모두 차단
    osan_council = _article(
        "오산시의회, 양산1초 통학로 예산안 심사 돌입",
        3,
        "gyeongnam",
        summary="오산시의회가 양산동 통학로 예산을 심사했다.",
    )
    osan_council.category = "regional_politics"

    # 3. 확실한 경남 근거('양산시'·'경남')가 제목에 함께 있으면 정상 교차 가산 및 both 승격 허용
    joint_city = _article(
        "오산시·양산시, 아동 돌봄 정책 교류 협약 체결",
        3,
        "national",
        summary="경기도 오산시와 경남 양산시가 돌봄 정책을 교류한다.",
    )
    joint_city.category = "welfare_care"

    # 4. 타 시도 지자체명이 없는 정상 경남 양산 기사는 기존대로 교차 가산 및 both 승격 작동
    real_yangsan = _article(
        "양산 물금읍 노동자 파업 돌입",
        3,
        "national",
    )
    real_yangsan.category = "labor"

    apply_keyword_boost([osan_school, osan_council, joint_city, real_yangsan])

    assert osan_school.importance == 3
    assert osan_school.scope == "national"
    assert osan_council.importance == 3
    assert joint_city.importance == 4
    assert joint_city.scope == "both"
    assert real_yangsan.importance == 4
    assert real_yangsan.scope == "both"


def test_구글알리미_상단지역메뉴_조각과_경남근거없는_경남알리미는_교차가산과_both승격을_막는다():
    """12/19 실사례: 사이트 상단 지역 메뉴 조각이 섞이거나 경남 근거가 없는 경남 비신뢰 알리미는 가산·both 승격을 막는다."""
    # 1. 타임뉴스: 상단 메뉴('경상남도 전라북도 전남광주 세종 · 정치 · 사회...')만 있고 실제 경남 근거 없음
    timenews = Article(
        title="“나선특구서 '중국산' 둔갑”…CSIS 보고서 “北 강제노동 제품, 글로벌 공급망 유입” | 타임뉴스",
        url="https://www.google.com/url?url=https://www.timenews.co.kr/news/1",
        source="구글알리미-경상남도노동",
        summary="... 경상남도 전라북도 전남광주 세종 · 정치 · 사회 · 생활경제 · 자치· ...",
    )
    timenews.category = "labor"
    timenews.importance = 3
    timenews.scope = "national"

    # 2. 서울Pn: 경남 비신뢰 알리미 유입이지만 제목·요약에 경남 근거 전혀 없음
    seoulpn = Article(
        title="김문수 위원장, “MZ세대 노조, 노동운동의 새로운 변화의 바람” - 서울Pn",
        url="https://go.seoul.co.kr/news/prnewsView.php?id=301729&section=&page=3571",
        source="구글알리미-경상남도노동",
        summary="경제사회노동위원회가 MZ세대 노조와 간담회를 열고 노동운동의 변화를 논의했다.",
    )
    seoulpn.category = "labor"
    seoulpn.importance = 3
    seoulpn.scope = "national"

    # 3. 같은 경남 비신뢰 알리미라도 제목·요약에 실제 경남 근거가 있으면 정상 교차 가산 및 both 승격 허용
    real_gn_alert = Article(
        title="창원 국가산단 하청 노동자 임금체불 해결 촉구",
        url="https://www.google.com/url?url=https://www.idomin.com/news/99",
        source="구글알리미-경상남도노동",
        summary="창원 국가산단 사업장 하청 노동자들이 임금체불 대책 마련을 촉구했다.",
    )
    real_gn_alert.category = "labor"
    real_gn_alert.importance = 3
    real_gn_alert.scope = "national"

    apply_keyword_boost([timenews, seoulpn, real_gn_alert])

    assert timenews.importance == 3
    assert timenews.scope == "national"
    assert seoulpn.importance == 3
    assert seoulpn.scope == "national"
    assert real_gn_alert.importance == 4
    assert real_gn_alert.scope == "both"


def test_대괄호_없는_칼럼_사설_기자수첩_말머리도_의견기사_상한에_걸리고_일반보도는_오탐하지_않는다():
    """12/27 실사례: '현장칼럼-...' 등 대괄호 없는 시작 말머리도 4점 상한을 강제하고 일반 취재 보도는 오탐하지 않는다."""
    config = load_keywords()
    opinion_cfg = config["opinion_boost_cap"]

    bracketless_opinion_titles = [
        "현장칼럼-차트는 침묵하고 환자는 홀로 싸운다… 거대 병원의 오만, 무너지는 의료 신뢰",
        "사설-경남소방과 창원소방 통합 전향적 검토를 - 경남도민신문",
        "경남사설-공공기관 2차 이전 원칙 바로 세워야",
        "데스크칼럼-지역 공공의료 확충 더 미룰 수 없다",
        "데스크 칼럼: 경남 제조업 하청 노동 안전망 점검",
        "의원칼럼: 지방의회 예산 심사의 책무",
        "경남시론-부울경 광역교통망 어디로 가나",
        "열린시론 | 지방소멸 시대 청년 정착 해법",
        "시사칼럼 ㅣ 창원 산단 재생에너지 전환",
        "경제인칼럼｜경남 조선업 인력난 해법",
        "기자수첩-공공기관 이전 반발 정국의 본질",
        "기자수첩 12·3 내란 첫 대법원 판결, 1997년보다 후퇴했다 권종술 기자",
        "현장칼럼 차트는 침묵하고 환자는 홀로 싸운다",
        "특별기고-기후위기 시대 석탄화력 정의로운 전환",
        "독자투고: 시내버스 준공영제 개선 시급",
        "기자의 시각-하청 노동자 안전망 왜 비어 있나",
        "【기자칼럼/(주)코리아이글뉴스】지역 정치 혁신 과제",
        "《칼럼》62년 희생도 모자라 또 주민들 울리는 한전 '고압선 족쇄'",
        "[기자수첩] 174개 중 고작 6개… 공공기관 지방이전 논란",
    ]
    for title in bracketless_opinion_titles:
        assert is_opinion_title(title, opinion_cfg), f"의견 말머리로 인식되어야 함: {title}"

    # AI가 5점을 준 대괄호 없는 칼럼·사설도 모두 4점 상한이 강제된다
    five_point_opinions = [_article(t, 5, "gyeongnam") for t in bracketless_opinion_titles]
    apply_keyword_boost(five_point_opinions)
    assert [a.importance for a in five_point_opinions] == [4] * len(bracketless_opinion_titles)

    # 일반 취재 보도 제목은 오탐하지 않고 5점을 그대로 유지한다
    straight_news_titles = [
        "사설 구급차 불법 운행 적발…경남경찰 수사 착수",
        "사설학원 강사 임금 체불 논란 확산",
        "사설·공영 주차장 요금 체계 개편 논의",
        "쉬운 우리말 내세운 2027년 기자수첩, 넘기다 실망한 이유",
        "“독재 정권 농촌 수탈” 기고로 옥살이…고 김준기 교수 재심서 무죄",
        "자위대원 사망 부른 ‘폭력 사설훈련’, 방위상만 몰랐나",
        "‘알박기’로 100억 챙기고 ‘골목길 쪼개기’로 폭리…84명 세무조사",
        "경남일보 칼럼 논란에 시의회 해명 발표",
        "창원시의원, 5분 자유발언서 복지 예산 삭감 지적",
    ]
    for title in straight_news_titles:
        assert not is_opinion_title(title, opinion_cfg), f"일반 보도를 오탐하면 안 됨: {title}"

    five_point_straight = [_article(t, 5, "gyeongnam") for t in straight_news_titles]
    apply_keyword_boost(five_point_straight)
    assert [a.importance for a in five_point_straight] == [5] * len(straight_news_titles)


# ── 4. 정의당 경남도당(경남 지역위) 성명·논평 최우선(5점) 보호 ──────────


def test_정의당_경남도당_및_경남지역위_성명은_5점_justice_party_gyeongnam으로_자동승격된다():
    """정의당 경남도당·경남 지역위 직접 성명·논평은 AI 분류 결과와 무관하게 5점·justice_party·gyeongnam(both 유지)으로 승격된다."""
    cases = [
        # 12/14 실사례: AI가 4점만 줬더라도 5점으로 승격
        _article('정의당 경남도당 "BNK, 경남은행 강제 합병 시도 중단하라"', 4, "gyeongnam"),
        # AI가 카테고리를 regional_politics·3점·national로 오분류한 경우에도 강제 보호
        _article("정의당 경남, 도의회 민생 예산 삭감 규탄 성명", 3, "national"),
        # 경남 시·군 지역위원회/시당
        _article("정의당 창원시위원회, 창원시 조례 개정 반대 성명", 3, "gyeongnam"),
        _article("정의당 거제시위원회 “잘못된 인사에 짜맞추는 조례 개정…본회의서 부결하라” - 거제뉴스광장", 4, "gyeongnam"),
        _article("정의당 양산시위원회, 물금 산단 안전대책 촉구", 3, "national"),
        _article("정의당 진주시당, 서부의료원 조속 착공 기자회견", 3, "gyeongnam"),
        _article("정의당 김해지역위원회, 산재 사망 진상규명 요구", 3, "gyeongnam"),
        _article("정의당 통영·고성지역위원회, 어민 생존권 보장 성명", 3, "gyeongnam"),
        _article("정의당 사천·남해·하동지역위원회, 우주항공청 노동대책 촉구", 3, "gyeongnam"),
        _article("정의당 밀양·의령·함안·창녕지역위원회, 농민 지원 요구", 3, "gyeongnam"),
        _article("정의당 산청·함양·거창·합천지역위원회, 공공의료 확충 촉구", 3, "gyeongnam"),
        # 제목에 '정의당'이 직접 주어로 등장하는 경남 지역 보도
        _article("“도시재생인가, 행정 편의인가”…정의당, 거제시 조례 개정 반대", 4, "gyeongnam"),
        _article('정의당 "BNK, 경남은행 강제 합병 시도 중단하라"', 3, "national"),
        # 정의당 경남도당이 타 정당·도지사를 비판하는 성명
        _article('정의당 경남도당 "국민의힘 경남도당, 민생 예산 삭감 책임져라"', 3, "gyeongnam"),
        _article("“박완수 지사 각성하라”…정의당 경남도당 규탄 성명", 3, "gyeongnam"),
        # 제목이 순수 인용문이고 요약 첫머리에서 정의당 경남도당이 직접 주체로 확인되는 경우
        _article(
            "“BNK, 경남은행 강제 합병 시도 중단하라”",
            3,
            "national",
            summary="정의당 경남도당은 14일 성명을 내고 BNK금융지주의 경남은행 강제 합병 시도를 즉각 중단하라고 촉구했다.",
        ),
    ]
    # AI가 regional_politics / other 등으로 오분류한 상황 재현
    cases[0].category = "justice_party"
    cases[1].category = "regional_politics"
    cases[2].category = "other"
    # 기존 scope='both'인 기사는 both를 유지한다
    both_case = _article("정의당 경남도당, 공공기관 2차 이전 전면 재검토 촉구", 4, "both")
    both_case.category = "regional_politics"

    all_cases = cases + [both_case]
    for art in all_cases:
        assert is_gyeongnam_justice_party_article(art), f"보호 대상 누락: {art.title}"

    apply_keyword_boost(all_cases)

    for art in cases:
        assert art.importance == 5, f"5점 승격 누락: {art.title}"
        assert art.category == "justice_party", f"카테고리 보장 누락: {art.title}"
        assert art.scope == "gyeongnam", f"scope 보장 누락: {art.title}"

    assert both_case.importance == 5
    assert both_case.category == "justice_party"
    assert both_case.scope == "both"


def test_타시도당_및_비직접_정의당_기사는_경남도당_최우선_보호에_걸리지_않는다():
    """정의당 제주도당·강원도당·대전시당·서산태안위 등 타 시도당과 여야 종합·과거 논평 소환·사설은 5점 보호 대상에서 제외된다."""
    non_target_cases = [
        # 타 시도당·타 지역위
        _article('정의당 제주도당 "지방선거 비례대표 후보 미출마·진보진영 연대 집중"', 4, "national"),
        _article("정의당 강원도당, 강원특별자치도 예산안 비판 논평", 4, "national"),
        _article('정의당 대전시당 "노동정책 후퇴 중단하라"', 4, "national"),
        _article('정의당 서산태안위 "경비노동자 휴게실 전수조사 결과·대책 발표 촉구"', 4, "national"),
        _article('정의당 대구시당 "대구시 노동감독과 신설, 노동계 목소리부터 들어야"', 4, "national"),
        _article("정의당 강원 고성지역위원회, 산불 대책 촉구", 4, "national"),
        # 중앙당 전국 보도
        _article('정의당 "시민 반응 혹독…與, 당장 조희대 탄핵 중단·철회해야"', 4, "national"),
        _article("정의당 중앙당, 경남 수해 현장 방문 및 성명", 4, "national"),
        # 타 정당의 과거 논평 소환·비판
        _article('국민의힘 경남도당 "정의당 경남도당 과거 논평 소환…정치 공세 중단하라"', 4, "gyeongnam"),
        _article("정의당 경남도당 과거 논평 소환한 국민의힘 경남도당", 4, "gyeongnam"),
        _article("진보당 손솔, 정의당 장혜영에 “탄핵 아니라면 조희대 책임 어떻게 묻겠나”", 4, "national"),
        # 여야 여러 정당 나열 종합 기사
        _article("민주당·국민의힘·정의당 경남도당, 지방선거 앞두고 행보 분주", 4, "gyeongnam"),
        _article(
            "여야 경남도당, 공공기관 2차 이전 두고 엇갈린 반응",
            4,
            "gyeongnam",
            summary="국민의힘 경남도당은 환영했고 민주당과 정의당 경남도당은 비판했다.",
        ),
        # 타 기관 기사 요약에 배경으로 스쳐 지나간 경우
        _article(
            "창원시의원 일동 경남은행 통합 논의 중단 촉구 집단행동",
            4,
            "gyeongnam",
            summary="창원시의원들이 집단행동에 나섰다. 앞서 정의당 경남도당도 성명을 냈다.",
        ),
        # 신문 사설·칼럼
        _article("[사설] 정의당 경남도당의 BNK 합병 반대 주장을 보며", 4, "gyeongnam"),
        _article("[칼럼] 정의당 경남도당이 걸어가야 할 길", 4, "gyeongnam"),
        # 대량생산 '양산' 동음이의어
        _article("정의당, 반도체 양산 체제 확대 비판", 4, "national"),
    ]
    for art in non_target_cases:
        art.category = "justice_party" if art.title.startswith("정의당") else "regional_politics"
        assert not is_gyeongnam_justice_party_article(art), f"비대상 오탐: {art.title}"

    apply_keyword_boost(non_target_cases)

    for art in non_target_cases:
        assert art.importance == 4, f"타 시도당·비대상 오승격: {art.title} → {art.importance}점"
