"""
collect.py 비신뢰 수집처 제외 필터 테스트

구글 알리미(trusted: false)나 google.com/url 리다이렉트 주소에서
온라인 커뮤니티·SNS·개인 블로그·기사 목록/태그 페이지·비정상 짧은 제목 페이지를
정상 기사 오탐 없이 걸러내는지 확인한다. 실제 네트워크 접속은 하지 않는다.
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock
from urllib.parse import quote

from loguru import logger

from src.collect import (
    collect_from_feed,
    extract_real_url,
    get_collect_exclude_reason,
    load_collect_exclude_rules,
)

NOW = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S +0000")


def _google_redirect(target_url: str) -> str:
    """구글 알리미 형식의 리다이렉트 주소 생성"""
    return (
        f"https://www.google.com/url?rct=j&sa=t"
        f"&url={quote(target_url, safe='')}&ct=ga&usg=AOvVawTEST"
    )


def _rss_with_links(items: list[tuple[str, str]]) -> bytes:
    """(제목, 링크) 목록으로 최근 날짜의 샘플 RSS를 만든다"""
    body = "".join(
        f"<item><title>{title}</title>"
        f"<link>{link.replace('&', '&amp;')}</link>"
        f"<description>설명문</description><pubDate>{NOW}</pubDate></item>"
        for title, link in items
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        f"<title>t</title>{body}</channel></rss>"
    ).encode()


def _collect(feed_config: dict, content: bytes, rules: dict | None = None):
    """가짜 client로 collect_from_feed 실행"""
    client = MagicMock()
    client.get.return_value = MagicMock(content=content)
    return collect_from_feed(feed_config, client=client, exclude_rules=rules)


def test_extract_real_url_decodes_google_redirect():
    """google.com/url 의 url= 파라미터를 실제 기사 주소로 디코딩한다"""
    real = "https://www.idomin.com/news/articleView.html?idxno=2021025"
    redirect = _google_redirect(real)
    assert extract_real_url(redirect) == real

    # 이중 인코딩된 경우도 복원
    double_encoded = (
        "https://www.google.com/url?url="
        + quote(quote(real, safe=""), safe="")
    )
    assert extract_real_url(double_encoded) == real

    # 일반 언론사 주소는 그대로 반환
    assert extract_real_url(real) == real


def test_excluded_domains_and_subdomains():
    """제외 도메인과 하위 도메인은 걸러내고, 이름만 비슷한 정상 도메인은 통과시킨다"""
    rules = load_collect_exclude_rules()

    assert get_collect_exclude_reason(
        _google_redirect("https://m.fmkorea.com/10612633819"),
        "박완수 지사 경남FC 발언 - 에펨코리아",
        rules,
    )
    assert get_collect_exclude_reason(
        _google_redirect("https://damoang.net/free/7827974"),
        "김해 고등학생 사건 - 다모앙",
        rules,
    )
    assert get_collect_exclude_reason(
        _google_redirect("https://gall.dcinside.com/board/view/?id=khgames&no=12802"),
        "휴머노이드 양산 - 디시인사이드",
        rules,
    )
    assert get_collect_exclude_reason(
        _google_redirect("https://www.clien.net/service/board/park/19299185"),
        "김경수 전 지사 출마 - 클리앙",
        rules,
    )
    assert get_collect_exclude_reason(
        _google_redirect("https://x.com/user/status/12345"),
        "경남 현안 트윗",
        rules,
    )
    assert get_collect_exclude_reason(
        _google_redirect("https://someone.tistory.com/123"),
        "개인 블로그 글 제목입니다",
        rules,
    )
    assert get_collect_exclude_reason(
        _google_redirect("https://m.blog.naver.com/post/123"),
        "네이버 블로그 글 제목입니다",
        rules,
    )

    # 정상 언론사·비슷한 이름 도메인은 오탐 없이 통과
    assert get_collect_exclude_reason(
        _google_redirect("https://news.naver.com/article/001/0012345"),
        "경남도의회 내년도 예산안 심사 돌입",
        rules,
    ) is None
    assert get_collect_exclude_reason(
        _google_redirect("https://www.max.com/news/12345"),
        "정상 기사 제목입니다",
        rules,
    ) is None
    assert get_collect_exclude_reason(
        _google_redirect("https://fakefmkorea.com/news/12345"),
        "정상 기사 제목입니다",
        rules,
    ) is None


def test_excluded_url_path_patterns_and_short_titles():
    """목록·태그 페이지 경로와 5자 미만 짧은 제목을 걸러내고 정상 기사는 통과시킨다"""
    rules = load_collect_exclude_rules()

    assert get_collect_exclude_reason(
        _google_redirect("https://amp.seoul.co.kr/newsList/localnews/local_jj/?page=11"),
        "서울신문 지역뉴스 목록",
        rules,
    )
    assert get_collect_exclude_reason(
        _google_redirect("https://kilsh.or.kr/tag/%EA%B9%80%ED%95%B4%EA%B5%AD%EC%A0%9C%EA%B3%B5%ED%95%AD/"),
        "김해국제공항 - 한국노동안전보건연구소",
        rules,
    )
    assert get_collect_exclude_reason(
        _google_redirect("https://www.geojenews.co.kr/news/articleList.html?page=1"),
        "전체 < 기사목록 - 거제신문",
        rules,
    )
    assert get_collect_exclude_reason(
        _google_redirect("http://www.morningnews.co.kr/sections.php?section=7&page=2"),
        "4 - 모닝뉴스",
        rules,
    )
    # 5자 미만 제목 (언론사 이름 단독 페이지)
    assert get_collect_exclude_reason(
        _google_redirect("https://www.example-news.co.kr/main"),
        "서울신문",
        rules,
    )

    # 정상 기사 경로는 오탐 없음 (/stage/ 등은 /tag/와 혼동하지 않음)
    assert get_collect_exclude_reason(
        _google_redirect("https://www.idomin.com/news/articleView.html?idxno=2021025"),
        "창원 산단 노동자 안전 점검 강화",
        rules,
    ) is None
    assert get_collect_exclude_reason(
        _google_redirect("https://www.example-news.co.kr/stage/12345"),
        "경남 문화예술 무대 개막",
        rules,
    ) is None


def test_collect_from_untrusted_feed_filters_and_logs_count():
    """비신뢰 피드(trusted: false) 수집 시 제외 대상을 빼고 제외 건수를 로그로 남긴다"""
    normal_link = _google_redirect("https://www.idomin.com/news/articleView.html?idxno=999")
    content = _rss_with_links([
        ("경남도, 하청 노동자 산재 예방 대책 발표", normal_link),
        ("박완수 지사 발언 - 에펨코리아", _google_redirect("https://m.fmkorea.com/10612633819")),
        ("서울신문", _google_redirect("https://amp.seoul.co.kr/newsList/localnews/local_jj/")),
        ("김해국제공항 - 연구소", _google_redirect("https://kilsh.or.kr/tag/김해국제공항/")),
    ])
    feed = {
        "name": "구글알리미-경남도의회",
        "url": "https://www.google.com/alerts/feeds/test",
        "trusted": False,
    }

    logs: list[str] = []
    sink_id = logger.add(logs.append, level="INFO")
    try:
        articles = _collect(feed, content)
    finally:
        logger.remove(sink_id)

    assert len(articles) == 1
    assert articles[0].title == "경남도, 하청 노동자 산재 예방 대책 발표"
    # 기존 seen.db URL 해시 호환을 위해 원본 링크를 유지한다
    assert articles[0].url == normal_link
    assert any("3건 제외" in msg for msg in logs)


def test_trusted_feed_is_not_filtered_by_short_title():
    """신뢰 매체(trusted: true)는 일반 URL인 경우 비신뢰 제외 규칙을 적용하지 않는다"""
    content = _rss_with_links([
        ("알립니다", "https://www.labortoday.co.kr/news/articleView.html?idxno=237963"),
    ])
    feed = {
        "name": "매일노동뉴스",
        "url": "https://www.labortoday.co.kr/rss/allArticle.xml",
    }
    articles = _collect(feed, content)
    assert len(articles) == 1
    assert articles[0].title == "알립니다"


def test_keywords_yaml_has_required_collect_exclude_domains():
    """실제 config/keywords.yaml에 필수 제외 도메인과 패턴이 들어 있는지 확인"""
    rules = load_collect_exclude_rules()
    domains = set(rules.get("domains", []))
    expected = {
        "fmkorea.com", "damoang.net", "clien.net", "dcinside.com",
        "theqoo.net", "bobaedream.co.kr", "ruliweb.com", "ppomppu.co.kr",
        "instiz.net", "teamblind.com", "ddanzi.com", "x.com",
        "twitter.com", "brunch.co.kr", "tistory.com", "blog.naver.com",
    }
    assert expected.issubset(domains)
    # 소유자 결정(2026-12-03): 유튜브·인스타그램·페이스북은 도메인으로 통째 차단하지 않고 내용으로 거른다
    for kept in ("youtube.com", "youtu.be", "instagram.com", "facebook.com"):
        assert kept not in domains
    assert "/tag/" in rules.get("url_path_patterns", [])
    assert "/newsList" in rules.get("url_path_patterns", [])
    assert rules.get("min_title_length") == 5
    # 구인·채용 도메인 및 타 시도 제외 키워드 포함 확인
    job_domains = {
        "albamon.com", "alba.co.kr", "carepartner.kr", "jobkorea.co.kr",
        "saramin.co.kr", "incruit.com", "work.go.kr", "wanted.co.kr",
        "nurse-link.co.kr", "catch.co.kr", "jobplanet.co.kr",
    }
    assert job_domains.issubset(domains)
    assert "충북" in rules.get("other_region_exclude_keywords", [])
    assert "경기도의회" in rules.get("other_region_exclude_keywords", [])


def test_job_recruiting_domains_are_excluded():
    """구인·채용 사이트 도메인은 구글 알리미 수집 단계에서 차단된다"""
    rules = load_collect_exclude_rules()
    job_cases = [
        ("https://www.albamon.com/jobs/detail/12345", "KFC 김해장유점에서 정직원을 모집합니다. - 알바몬"),
        ("https://www.carepartner.kr/jobs/999", "김해시 진영읍 요양보호사 구합니다. | 케어파트너"),
        ("https://www.jobkorea.co.kr/Recruit/GI_Read/1", "김해보훈요양원 요양보호직 채용 | 잡코리아"),
        ("https://www.saramin.co.kr/zf_user/company-info/view", "(주)마산 기업리뷰 - 사람인"),
        ("https://m.incruit.com/job/12345", "창원캠퍼스 교육생 모집 - 인크루트"),
        ("https://nurse-link.co.kr/jobs/77", "김해더큰병원 간호사 채용공고 - 널스링크"),
        ("https://matchingbank.career.co.kr/job/1", "마산 어린이집 대체교사 채용"),
    ]
    for target, title in job_cases:
        reason = get_collect_exclude_reason(_google_redirect(target), title, rules)
        assert reason is not None and "제외 도메인" in reason


def test_other_region_articles_excluded_only_for_untrusted_gyeongnam_feeds():
    """경남 전용 비신뢰 피드에서 타 시도 기사는 제외하고, 경남 동시 언급 기사·전국 피드는 통과시킨다"""
    rules = load_collect_exclude_rules()
    news_url = _google_redirect("https://www.yna.co.kr/view/AKR202612040001")

    # 1. 경남 비신뢰 피드 + 타 시도 단독 기사 → 제외
    assert get_collect_exclude_reason(
        news_url,
        "충북도 '일하는 밥퍼' 중단 위기…도의회 예비심사서 칼질 - 연합뉴스",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
    ) == "타 시도 기사(충북)"
    assert get_collect_exclude_reason(
        news_url,
        "경기도의회 이영봉 의원, 노동복지사업 실효성 점검",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
    ) == "타 시도 기사(경기도의회)"
    assert get_collect_exclude_reason(
        news_url,
        "경북도의회 교육위, 2027년도 교육예산 5조 8447억 원 수정 가결 - 열린뉴스통신",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
    ) == "타 시도 기사(경북)"

    # 2. 타 시도 + 경남 지역명이 함께 있으면 경남 관련 기사로 보호
    assert get_collect_exclude_reason(
        news_url,
        "경남·전북, 선택과목 강사비 지원…작은 고교는 공동수업 모색",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
    ) is None
    assert get_collect_exclude_reason(
        news_url,
        "서울·제주 고위험 산모 잇단 수용…양산부산대병원, 동남권 중증진료 이끈다",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
    ) is None

    # 3. 전국 비신뢰 피드(구글알리미-정의당 등)나 신뢰 매체는 타 시도 필터 대상이 아님
    assert get_collect_exclude_reason(
        news_url,
        "충북도의회, 정의당 요구 노동 조례안 통과",
        rules,
        scope="national",
        is_untrusted=True,
    ) is None
    assert get_collect_exclude_reason(
        news_url,
        "충북도 '일하는 밥퍼' 중단 위기",
        rules,
        scope="gyeongnam",
        is_untrusted=False,
    ) is None


def test_collect_from_gyeongnam_untrusted_feed_drops_other_region_council_news():
    """collect_from_feed가 scope=gyeongnam, trusted=False 피드의 타 시도 의회 기사를 실제 수집에서 제외한다"""
    content = _rss_with_links([
        ("충북도 '일하는 밥퍼' 중단 위기…도의회 예비심사서 칼질 - 연합뉴스", _google_redirect("https://www.yna.co.kr/1")),
        ("경북도의회, 내년 예산안 심사 돌입 - 매일신문", _google_redirect("https://www.imaeil.com/2")),
        ("경남도의회, 내년도 본예산안 심사 돌입 - 경남도민일보", _google_redirect("https://www.idomin.com/3")),
        ("경남·전북, 작은 고교 공동수업 모색 - 연합뉴스", _google_redirect("https://www.yna.co.kr/4")),
    ])
    feed = {
        "name": "구글알리미-경남도의회",
        "url": "https://www.google.com/alerts/feeds/test",
        "scope": "gyeongnam",
        "trusted": False,
    }
    articles = _collect(feed, content)
    assert [a.title for a in articles] == [
        "경남도의회, 내년도 본예산안 심사 돌입 - 경남도민일보",
        "경남·전북, 작은 고교 공동수업 모색 - 연합뉴스",
    ]


def test_yangsan_mass_production_homonym_is_excluded_without_affecting_real_yangsan():
    """구글알리미-양산에서 대량생산(量産) 기사는 제외하고 실제 경남 양산시 기사는 통과시킨다"""
    rules = load_collect_exclude_rules()
    news_url = _google_redirect("https://newsfield.net/article/1")

    # 1. 대량생산(量産) 맥락 + 양산 지명 근거 없음 → 제외
    assert get_collect_exclude_reason(
        news_url,
        '삼성전자 1조6000억 들인 D램 기술 중국 유출 혐의…공소청 “피해만 10조원” - 뉴스필드',
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary="",
        source="구글알리미-양산",
    ) is not None
    assert get_collect_exclude_reason(
        news_url,
        "현대모비스, 로봇 부품 양산 채비···본업 개선에 주가 반등 기대 - 뉴스웨이",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary="액추에이터와 핸드그리퍼 양산 수주 전략 공개",
        source="구글알리미-양산",
    ) is not None
    assert get_collect_exclude_reason(
        news_url,
        "대한항공 방산 날개다나…항공우주 매출 1조원 돌파 눈앞 - 연합뉴스",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary="중고도 정찰용 무인항공기 양산 1호기 출고식",
        source="구글알리미-양산",
    ) is not None

    # 2. 실제 경남 양산시 지명 근거가 있으면 반도체·로봇·공장 단어가 나와도 통과
    assert get_collect_exclude_reason(
        news_url,
        "양산시, 미래 모빌리티·로봇 부품 산단 기업 지원 확대 - 양산신문",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary="양산일반산단 입주 기업 대상 기술 지원",
        source="구글알리미-양산",
    ) is None
    assert get_collect_exclude_reason(
        news_url,
        "어린이집 학예회 연습 뒤 머리 빠진 아들…40대 교사 학대 수사 - 네이트 뉴스",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary="",
        source="구글알리미-양산",
    ) is None
    assert get_collect_exclude_reason(
        news_url,
        "“성평등이 성장 이끄는 여성친화도시 양산” - 경남포스트",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary="양산경찰서와 협력해 시민주도형 안전사업 추진",
        source="구글알리미-양산",
    ) is None


def test_other_region_check_inspects_summary_and_protects_gyeongnam_and_buulgyeong():
    """제목에 타 시도명이 없어도 미리보기(summary)에 경상북도의회 등이 있으면 제외하고, 경남·부울경은 보호한다"""
    rules = load_collect_exclude_rules()
    news_url = _google_redirect("https://www.c1news.kr/news/1")

    # 제목에는 '고령'만 있으나 요약에 경상북도의회·경북도교육청 → 제외
    reason = get_collect_exclude_reason(
        news_url,
        "교육 때문에 떠나는 고령에서 교육 때문에 찾아오는 고령으로 - 씨원뉴스(c1news)",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary="경상북도의회는 고령군 공교육 경쟁력 강화를 위한 정책토론회를 열고 경북도교육청 지원 방안을 논의했다.",
        source="구글알리미-경남도의회",
    )
    assert reason is not None and "타 시도 기사" in reason

    # 제목 끝 매체명이 '- 경남포스트'여도 본문이 경기도의회 단독 기사면 제외
    reason_gg = get_collect_exclude_reason(
        news_url,
        "유수연 의원, 중소기업 현장 목소리 듣고 경기북부 균형발전 방안 모색 - 경남포스트",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary="경기도의회 경제노동위원회 유수연 의원은 의정부상담소에서 현안을 논의했다.",
        source="구글알리미-경남노동",
    )
    assert reason_gg == "타 시도 기사(경기도의회)"

    # 제목·요약에 경남 지역명이 함께 있으면 제외하지 않음
    assert get_collect_exclude_reason(
        news_url,
        "고령·밀양 지역특화발전특구 동시 지정",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary="경북 고령 대가야 특구와 경남 밀양 스마트농업 특구가 함께 지정됐다.",
        source="구글알리미-경남정치",
    ) is None

    # 부산·울산은 기존 부울경 정책상 제외 키워드에 포함하지 않음
    other_kws = set(rules.get("other_region_exclude_keywords", []))
    assert "부산" not in other_kws
    assert "울산" not in other_kws
    assert "경상북도의회" in other_kws
    assert "경북도교육청" in other_kws
    assert "경북도" in other_kws


def test_recruitment_notices_list_pages_and_stale_years_are_excluded():
    """비신뢰 피드의 공공기관 채용 공고·지역 목록 페이지·수년 전 옛날 글을 차단하고 정상 뉴스는 통과시킨다"""
    rules = load_collect_exclude_rules()
    now_2026 = datetime(2026, 12, 6, 9, 0, 0)

    # 1. 공공기관 채용·모집 공고·게시판 공지 차단
    assert get_collect_exclude_reason(
        _google_redirect("https://www.nts.go.kr/gimhae/na/ntt/selectNttInfo.do?nttSn=1355322"),
        "김해세무서 공무직 근로자 채용 공고 - 국세청",
        rules,
        is_untrusted=True,
        now=now_2026,
    ) is not None
    assert get_collect_exclude_reason(
        _google_redirect("https://example.com/notice/18"),
        "2023년 김해 진로교육 및 진로체험 전문 강사(멘토) 모집 안내 > 공지사항",
        rules,
        is_untrusted=True,
        now=now_2026,
    ) is not None
    assert get_collect_exclude_reason(
        _google_redirect("https://www.gne.go.kr/works/user/recruitment/BD_recruitmentDetail.do?regSn=1816038"),
        "2026. 계약제교원(시간강사-한문) 채용 공고(마산제일여자고등학교) - 경상남도교육청",
        rules,
        is_untrusted=True,
        now=now_2026,
    ) is not None

    # 실제 채용 관련 뉴스 보도는 절대 오차단하지 않음
    news_url = _google_redirect("https://www.idomin.com/news/articleView.html?idxno=100")
    for real_news in (
        "춘천시 산하 공공기관 채용 비리 의혹 감사 착수",
        "공공기관 채용 공고 특혜 논란…노조 진상조사 촉구",
        "경남도 산하 기관 신규 채용 확대 발표",
        "양산시, 2027년 노인일자리 6190명 모집 - 울산매일",
        "거제 채용박람회에 기업 56곳 참여…280명 채용 예정 - 미디어이슈",
    ):
        assert get_collect_exclude_reason(
            news_url,
            real_news,
            rules,
            is_untrusted=True,
            now=now_2026,
        ) is None, f"실제 뉴스가 오차단됨: {real_news}"

    # 2. 지역 기사 목록 페이지(/news/local/) 차단 + 뉴스미터 정상 기사는 통과
    assert get_collect_exclude_reason(
        _google_redirect("https://newsmeter.co.kr/news/local/r022"),
        "진주시 - 뉴스미터",
        rules,
        is_untrusted=True,
        now=now_2026,
    ) == "제외 URL 경로(/news/local/)"
    assert get_collect_exclude_reason(
        _google_redirect("https://newsmeter.co.kr/article/1001676"),
        "진주시, '정원 문화도시 구상' 실행계획 구체화 - 뉴스미터",
        rules,
        is_untrusted=True,
        now=now_2026,
    ) is None

    # 3. 수년 전 옛날 공지·구기사 및 매우 오래된 발행일 차단
    assert get_collect_exclude_reason(
        news_url,
        "양산, 2016. 학교운영위원장 협의회 개최 - 데일리뉴스",
        rules,
        is_untrusted=True,
        now=now_2026,
    ) == "과거 연도 게시물(2016년)"
    assert get_collect_exclude_reason(
        news_url,
        "2022.12.06 진주 J 초등학교 교사교육 - 홈페이지",
        rules,
        is_untrusted=True,
        now=now_2026,
    ) == "과거 연도 게시물(2022년)"
    assert get_collect_exclude_reason(
        news_url,
        "경남 세무서 근로자 안내",
        rules,
        is_untrusted=True,
        published_at=datetime(2026, 10, 1, 9, 0, 0),
        now=now_2026,
    ) is not None

    # 통계 비교·역사 회고·최근 기사 제목은 절대 오차단하지 않음
    for safe_title in (
        "2020년 대비 경남 청년 고용률 3.2%p 하락",
        "2024년 기준 창원 산단 산재 통계 발표",
        "2023년 전세 5억, 내년엔 7억? '전세 급등 청구서' 날아온다",
        "1923년 백정 차별 철폐 형평운동 103주년 기념",
        "비례 없애면 군소정당은 죽는다?…2024 총선 표 다시 대입해보니",
        "경남 창원지법, 음주운전 공무원 벌금 2000만 원 선고",
    ):
        assert get_collect_exclude_reason(
            news_url,
            safe_title,
            rules,
            is_untrusted=True,
            now=now_2026,
        ) is None, f"정상 기사가 오차단됨: {safe_title}"


def test_print_reply_broken_title_and_foreign_scraper_are_excluded():
    """인쇄·댓글 페이지, 해외 복사 사이트, 매체 소개 문구 깨진 제목을 차단하고 정상 기사는 통과시킨다"""
    rules = load_collect_exclude_rules()

    # 1. 해외 자동 복사 사이트 차단 (하위 도메인 포함)
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://dosyahaber.com/post/gyeongnam-labor-123"),
            "경남 노동자 임금 체불 논란",
            rules,
            is_untrusted=True,
        )
        == "제외 도메인(dosyahaber.com)"
    )
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://www.dosyahaber.com/post/456"),
            "경남도의회 예산 심사",
            rules,
            is_untrusted=True,
        )
        == "제외 도메인(dosyahaber.com)"
    )

    # 2. 쿠키뉴스 인쇄 페이지 및 대소문자 변형 차단
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://www.kukinews.com/article/print/kuk202610080084"),
            "경남 산단 안전점검 강화",
            rules,
            is_untrusted=True,
        )
        == "제외 URL 경로(/article/print/)"
    )
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://www.kukinews.com/ARTICLE/PRINT/kuk202610080084"),
            "경남 산단 안전점검 강화",
            rules,
            is_untrusted=True,
        )
        == "제외 URL 경로(/article/print/)"
    )

    # 3. 댓글 페이지(replyView, 대소문자 무시) 차단
    assert (
        get_collect_exclude_reason(
            _google_redirect("http://m.koreajn.co.kr/news/replyView.html?idxno=161547"),
            "창원시 현안 기사 댓글",
            rules,
            is_untrusted=True,
        )
        == "제외 URL 경로(replyView)"
    )
    assert (
        get_collect_exclude_reason(
            _google_redirect("http://m.koreajn.co.kr/news/REPLYVIEW.HTML?idxno=161547"),
            "창원시 현안 기사 댓글",
            rules,
            is_untrusted=True,
        )
        == "제외 URL 경로(replyView)"
    )

    # 4. 비신뢰 수집처에서 매체 소개 문구로 깨진 제목 차단 (일반 기사 경로여도 제목으로 걸러냄)
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://www.kukinews.com/article/view/kuk202612070099"),
            "쿠키뉴스 - 정치, 경제, 사회, 건강, 의학, 연예, 스포츠 등 정보 제공.",
            rules,
            is_untrusted=True,
        )
        == "깨진 제목(쿠키뉴스 - 정치, 경제, 사회)"
    )

    # 5. 정상 쿠키뉴스 기사 및 일반 지역 매체 기사는 통과
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://www.kukinews.com/article/view/kuk202612070001"),
            "경남 조선업 하청 노동자 처우 개선 협약 체결 - 쿠키뉴스",
            rules,
            is_untrusted=True,
        )
        is None
    )
    assert (
        get_collect_exclude_reason(
            _google_redirect("http://m.koreajn.co.kr/news/articleView.html?idxno=161547"),
            "경남도의회, 내년도 복지 예산안 심사 착수 - 코리아저널",
            rules,
            is_untrusted=True,
        )
        is None
    )
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://www.idomin.com/news/articleView.html?idxno=20261207"),
            "창원 산단 노동자 안전 점검 확대",
            rules,
            is_untrusted=True,
        )
        is None
    )


def test_collect_from_untrusted_feed_excludes_print_reply_broken_title_and_dosyahaber():
    """collect_from_feed가 비신뢰 피드의 인쇄·댓글·해외 복사·깨진 제목을 제외하고 정상 기사만 수집한다"""
    normal_kuki = _google_redirect("https://www.kukinews.com/article/view/kuk202612070001")
    normal_local = _google_redirect("http://m.koreajn.co.kr/news/articleView.html?idxno=161547")
    content = _rss_with_links([
        ("경남 조선업 하청 노동자 처우 개선 논의", normal_kuki),
        ("경남도의회 내년도 복지 예산 심사 착수", normal_local),
        (
            "쿠키뉴스 - 정치, 경제, 사회, 건강, 의학, 연예, 스포츠 등 정보 제공.",
            _google_redirect("https://www.kukinews.com/article/view/kuk202610080084"),
        ),
        (
            "쿠키뉴스 인쇄 페이지 기사",
            _google_redirect("https://www.kukinews.com/article/print/kuk202610080084"),
        ),
        (
            "창원 현안 댓글 페이지",
            _google_redirect("http://m.koreajn.co.kr/news/replyView.html?idxno=161547"),
        ),
        (
            "해외 복사 사이트 옛날 기사",
            _google_redirect("https://dosyahaber.com/post/old-article"),
        ),
    ])
    feed = {
        "name": "구글알리미-경남노동",
        "url": "https://www.google.com/alerts/feeds/test",
        "scope": "gyeongnam",
        "trusted": False,
    }

    articles = _collect(feed, content)
    assert [a.title for a in articles] == [
        "경남 조선업 하청 노동자 처우 개선 논의",
        "경남도의회 내년도 복지 예산 심사 착수",
    ]


def test_pdf_newspaper_urls_excluded_case_insensitively():
    """지면 PDF 주소(신아일보 check.php, 동방일보 .pdf 등)를 구글알리미 중계 URL 포함 대소문자 무관하게 차단한다."""
    rules = load_collect_exclude_rules()
    patterns = rules.get("url_path_patterns", [])
    assert "/pdf/" in patterns
    assert ".pdf" in patterns
    assert "pdf/php/check.php" in patterns

    blocked_urls = [
        # 12/8 실제 오발송 신아일보 지면 PDF 구글알리미 중계 주소
        _google_redirect("https://www.shinailbo.co.kr/pdf/php/check.php?file=20261208_12.pdf&idxno=12345"),
        # 대문자 경로 변형
        _google_redirect("https://www.shinailbo.co.kr/PDF/PHP/CHECK.PHP?file=20261208.PDF"),
        # 동방일보 지면 PDF (/pdf/ 경로 및 쿼리 붙은 대문자 .PDF)
        _google_redirect("https://www.dongbangilbo.co.kr/pdf/20261208/page04.pdf"),
        _google_redirect("https://www.dongbangilbo.co.kr/upload/20261208_paper.PDF?download=1"),
    ]
    for url in blocked_urls:
        reason = get_collect_exclude_reason(url, "경남 산청군 농어촌 기본소득 추진 - 신아일보", rules)
        assert reason is not None, f"지면 PDF 주소가 차단되어야 함: {url}"

    # 정상 신아일보 기사 및 경로에 'pdf' 단어가 들어간 일반 기사는 오탐 없이 통과한다
    normal_urls = [
        _google_redirect("https://www.shinailbo.co.kr/news/articleView.html?idxno=1987654"),
        _google_redirect("https://www.dongbangilbo.co.kr/news/articleView.html?idxno=55555"),
        _google_redirect("https://www.example.com/news/pdf-report-summary"),
    ]
    for url in normal_urls:
        assert get_collect_exclude_reason(url, "경남 노동계 기자회견", rules) is None

    # collect_from_feed 종단 검증
    normal_link = _google_redirect("https://www.shinailbo.co.kr/news/articleView.html?idxno=1987654")
    content = _rss_with_links([
        ("경남 산단 노동자 안전대책 촉구", normal_link),
        ("신아일보 지면 PDF 오발송 사례", blocked_urls[0]),
        ("동방일보 지면 PDF 사례", blocked_urls[3]),
    ])
    feed = {
        "name": "구글알리미-경남노동",
        "url": "https://www.google.com/alerts/feeds/test",
        "scope": "gyeongnam",
        "trusted": False,
    }
    articles = _collect(feed, content)
    assert [a.title for a in articles] == ["경남 산단 노동자 안전대책 촉구"]


def test_metro_and_capital_region_articles_excluded_from_gyeongnam_alerts_1211():
    """12/11 보강: 구글알리미-경남도의회로 유입된 수도권·광역시 기사는 차단하고 경남 지명 동반 시 통과한다."""
    rules = load_collect_exclude_rules()
    other_kws = set(rules.get("other_region_exclude_keywords", []))
    # 부산·울산 단독 키워드는 부울경 광역 기사 오차단 방지를 위해 넣지 않는다
    assert "부산" not in other_kws
    assert "울산" not in other_kws
    for kw in ("인천경찰청", "성남시의회", "경기도", "서울시", "광주시", "부천시", "용인시"):
        assert kw in other_kws

    news_url = _google_redirect("https://www.yna.co.kr/view/AKR202612110001")

    # 1. 수도권·광역시 단독 기사(인천경찰청, 성남시의회, 경기도 용인, 광주시, 서울시) → 차단
    blocked_cases = [
        (
            "현직 경찰 간부 성매매 혐의 입건…인천경찰청, 직위해제 - 연합뉴스",
            "인천경찰청은 부천시 일대에서 적발된 현직 경찰 간부를 직위해제했다.",
        ),
        (
            "성남시의회, 내년도 예산안 심사 돌입 - 중부일보",
            "성남시의회가 내년도 본예산안 심사에 들어갔다.",
        ),
        (
            "경기도 용인 반도체 산단 전력망 구축 논의 - 경기일보",
            "경기도와 용인시가 산단 기반시설 협의를 진행했다.",
        ),
        (
            "광주시, 공공돌봄 통합지원 확대 발표 - 광주일보",
            "광주시청이 내년 돌봄 예산을 늘리기로 했다.",
        ),
        (
            "서울시, 청년 주거지원 사업 개편 - 서울신문",
            "서울시청이 청년 월세 지원 기준을 손본다.",
        ),
    ]
    for title, summary in blocked_cases:
        reason = get_collect_exclude_reason(
            news_url,
            title,
            rules,
            scope="gyeongnam",
            is_untrusted=True,
            summary=summary,
            source="구글알리미-경남도의회",
        )
        assert reason is not None and "타 시도 기사" in reason, f"차단되어야 함: {title}"

    # 2. 경남 지명이 함께 등장하는 기사 → 예외로 통과
    allowed_cases = [
        (
            "인천경찰청·경남경찰청, 광역 사이버범죄 합동수사 성과 발표",
            "양 기관이 창원·인천 공조 수사로 피의자를 검거했다.",
        ),
        (
            "경기도·경남도, 지방의회 정책지원관 제도 공동 건의",
            "경남도의회와 경기도가 국회에 공동 건의문을 전달했다.",
        ),
        (
            "광주시·진주시, 남부권 문화관광 교류 협약",
            "경남 진주시와 광주시가 상생 협력을 추진한다.",
        ),
    ]
    for title, summary in allowed_cases:
        reason = get_collect_exclude_reason(
            news_url,
            title,
            rules,
            scope="gyeongnam",
            is_untrusted=True,
            summary=summary,
            source="구글알리미-경남도의회",
        )
        assert reason is None, f"경남 지명 동반 기사가 오차단됨: {title} ({reason})"

    # 3. collect_from_feed 종단 검증 (구글알리미-경남도의회)
    content = _rss_with_links([
        ("현직 경찰 간부 성매매 혐의 입건…인천경찰청, 직위해제", _google_redirect("https://example.com/incheon")),
        ("성남시의회, 내년도 예산안 심사 돌입", _google_redirect("https://example.com/seongnam")),
        ("경기도 용인 반도체 산단 전력망 협의", _google_redirect("https://example.com/yongin")),
        ("광주시, 청년 일자리 대책 발표", _google_redirect("https://example.com/gwangju")),
        ("경남도의회·경기도, 지방재정 분권 공동 촉구", _google_redirect("https://example.com/gn-gg")),
    ])
    feed_council = {
        "name": "구글알리미-경남도의회",
        "url": "https://www.google.com/alerts/feeds/test",
        "scope": "gyeongnam",
        "trusted": False,
    }
    collected = _collect(feed_council, content)
    assert [a.title for a in collected] == ["경남도의회·경기도, 지방재정 분권 공동 촉구"]


def test_osan_yangsan1cho_and_homonym_places_are_excluded_without_affecting_real_yangsan():
    """12/13 보강: 경기 오산시 양산1초·양산동 등 동명이인 타 시도 지명은 차단하고, 확실한 경남·정상 양산 기사는 통과한다."""
    rules = load_collect_exclude_rules()
    other_kws = set(rules.get("other_region_exclude_keywords", []))

    # 보강된 경기·타 시도 시군명 포함 및 부산·울산·모호한 단독어 미포함 검증
    for kw in (
        "오산시", "오산시장", "오산시의회",
        "군포시", "의왕시", "구리시", "이천시", "안성시",
        "양주시", "포천시", "여주시", "과천시", "동두천시",
    ):
        assert kw in other_kws
    assert "오산" not in other_kws
    assert "부산" not in other_kws
    assert "울산" not in other_kws

    news_url = _google_redirect("https://www.kyeonggi.com/article/202612130001")

    # 1. 오산시 양산1초·양산초·양산중·양산고·양산동·양산지구·양산면·양산리 및 단순 '양산' 동반 타 시도 기사 → 모두 차단
    blocked_cases = [
        (
            "오산시, 양산1초 통학로 안전점검…이권재 시장 현장 방문 - 경기일보",
            "오산시가 양산동 양산1초 신설 개교를 앞두고 통학로 안전을 점검했다.",
        ),
        (
            "이권재 오산시장, 양산초·양산중·양산고 통학 안전 대책 논의 - 중부일보",
            "오산시 양산지구 일대 어린이보호구역 정비 사업을 추진한다.",
        ),
        (
            "오산시의회, 양산동 통학로 예산안 심사 돌입 - 기호일보",
            "오산시의회가 양산1초 통학로 확보 예산을 심의했다.",
        ),
        (
            "양산1초 개교 앞두고 통학로 안전점검 실시 - 경기신문",
            "경기 오산시 양산동에 들어서는 양산1초 주변 보행로 개선 공사가 진행된다.",
        ),
        (
            "충북 영동군 양산면 주민자치회 축제 개최 - 충청일보",
            "충북도 영동군 양산면에서 지역 행사가 열렸다.",
        ),
        (
            "전남 담양군 양산리 마을도로 정비 완료 - 남도일보",
            "전라남도 담양군 양산리 일대 도로를 정비했다.",
        ),
        (
            "광주시, 양산지구 교통 대책 마련 - 광주일보",
            "광주시 북구 양산동 일대 교통 혼잡 개선 방안을 발표했다.",
        ),
        (
            "오산시, 양산 통학로 개선 추진 - 경기일보",
            "경기도 오산시가 통학로 안전을 강화한다.",
        ),
        (
            "양주시 덕계동 복합문화센터 착공 - 경기일보",
            "경기도 양주시가 덕계 지역 생활 SOC를 확충한다.",
        ),
        (
            "군포시, 청년 주거 지원 확대 발표 - 중부일보",
            "군포시청이 내년 청년 월세 지원을 늘린다.",
        ),
    ]
    for title, summary in blocked_cases:
        reason = get_collect_exclude_reason(
            news_url,
            title,
            rules,
            scope="gyeongnam",
            is_untrusted=True,
            summary=summary,
            source="구글알리미-양산",
        )
        assert reason is not None and "타 시도 기사" in reason, f"차단되어야 함: {title}"

    # 2. 정상 경남 양산 기사(타 시도 키워드 없음)와 확실한 경남 근거(경남·양산시·양산시의회·양산부산대 등) 동반 기사 → 통과
    allowed_cases = [
        (
            "양산 통학로 안전점검 강화…학부모 간담회 개최 - 양산신문",
            "양산 지역 초등학교 통학로 안전 개선을 요구하는 목소리가 높다.",
        ),
        (
            "물금읍 아파트 하자 갈등…입주민 대책위 기자회견 - 경남도민일보",
            "물금 신도시 입주민들이 시공사에 전면 보수를 촉구했다.",
        ),
        (
            "양산초 앞 어린이보호구역 정비 완료 - 양산뉴스파크",
            "지역 학부모와 주민이 함께 점검에 나섰다.",
        ),
        (
            "오산시·양산시, 아동친화도시 정책 교류 협약 - 연합뉴스",
            "경기도 오산시와 경남 양산시가 아동 복지 정책을 공유한다.",
        ),
        (
            "경기도 오산시의회, 양산시의회 방문해 지방의회 교류 간담회 - 연합뉴스",
            "양산시의회 본회의장에서 의정 교류가 진행됐다.",
        ),
        (
            "서울시·경남 양산시청, 공공돌봄 협력 모델 논의 - 한겨레",
            "경상남도 양산시와 서울시가 돌봄 연계 방안을 검토했다.",
        ),
        (
            "서울·제주 고위험 산모 잇단 수용…양산부산대병원, 동남권 중증진료 이끈다",
            "양산부산대병원이 권역 중증진료 거점 역할을 맡고 있다.",
        ),
    ]
    for title, summary in allowed_cases:
        reason = get_collect_exclude_reason(
            news_url,
            title,
            rules,
            scope="gyeongnam",
            is_untrusted=True,
            summary=summary,
            source="구글알리미-양산",
        )
        assert reason is None, f"정상 경남 기사가 오차단됨: {title} ({reason})"


def test_navigation_region_menu_stripped_and_old_press_release_blocked_1219():
    """12/19 실사례: 사이트 상단 지역 메뉴 조각 오판을 막고 prnewsView.php·과거 작성일 기사를 차단한다."""
    from src.collect import (
        extract_explicit_date_from_text,
        has_strong_gyeongnam_evidence,
        strip_navigation_region_menu,
    )

    # 1. 타임뉴스 상단 지역·섹션 메뉴 조각 제거 및 경남 근거 오판 차단
    nav_summary = "... 경상남도 전라북도 전남광주 세종 · 정치 · 사회 · 생활경제 · 자치· ..."
    cleaned = strip_navigation_region_menu(nav_summary)
    assert "경상남도" not in cleaned
    assert has_strong_gyeongnam_evidence(nav_summary) is False

    # 다른 시도 기사에 상단 지역 메뉴('경상남도 ...')가 함께 붙어 있어도 타 시도 기사로 정상 차단
    rules = load_collect_exclude_rules()
    mixed_other_reason = get_collect_exclude_reason(
        _google_redirect("https://www.timenews.co.kr/news/12345"),
        "경기도의회 노동위원회, 도내 사업장 점검 촉구 - 타임뉴스",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary=f"경기도의회가 점검을 촉구했다. {nav_summary}",
        source="구글알리미-경상남도노동",
    )
    assert mixed_other_reason is not None and "타 시도 기사" in mixed_other_reason

    # 정상 다지역 기사 문장은 훼손하지 않는다
    assert strip_navigation_region_menu("부산·울산·경남 행정통합 추진") == "부산·울산·경남 행정통합 추진"
    assert strip_navigation_region_menu("경남·전북, 선택과목 강사비 지원") == "경남·전북, 선택과목 강사비 지원"
    assert (
        strip_navigation_region_menu("경남도 병원선 운영, 전남광주·충남과 협의체 구성")
        == "경남도 병원선 운영, 전남광주·충남과 협의체 구성"
    )
    assert (
        strip_navigation_region_menu("서울·경기·인천·경남 4개 시도 공동 건의")
        == "서울·경기·인천·경남 4개 시도 공동 건의"
    )

    # 2. 서울Pn 2023년 보도자료 재색인 주소(prnewsView.php) 차단
    prnews_url = _google_redirect(
        "https://go.seoul.co.kr/news/prnewsView.php?id=301729&section=&page=3571"
    )
    pr_reason = get_collect_exclude_reason(
        prnews_url,
        "김문수 위원장, “MZ세대 노조, 노동운동의 새로운 변화의 바람” - 서울Pn",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        now=datetime(2026, 12, 19),
    )
    assert pr_reason is not None and "prnewsView.php" in pr_reason

    # 3. 미리보기에 명시적 과거 작성일(2023년)이 확인되는 비신뢰 게시물 차단
    stale_snippet_reason = get_collect_exclude_reason(
        _google_redirect("https://www.example-news.co.kr/article/999"),
        "김문수 위원장, MZ세대 노조 간담회 개최",
        rules,
        scope="gyeongnam",
        is_untrusted=True,
        summary="2023. 2. 13. — 경제사회노동위원회가 MZ세대 노조와 간담회를 열었다.",
        now=datetime(2026, 12, 19),
    )
    assert stale_snippet_reason == "과거 작성 게시물(2023-02-13)"

    # 1900년대 역사 회고 기사나 통계 비교 문구('2020년 대비', '2023년 기준')는 오차단하지 않는다
    assert extract_explicit_date_from_text("1980. 5. 18. — 광주민주화운동 역사 회고") is None
    assert extract_explicit_date_from_text("2020년 대비 산재 사망이 2023년 기준 15% 줄었다.") is None
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://www.example-news.co.kr/article/1000"),
            "경남도, 2020년 대비 청년 고용률 변화 발표",
            rules,
            scope="gyeongnam",
            is_untrusted=True,
            summary="2020년 대비 2026년 경남 청년 고용률이 3.2%p 상승했다.",
            now=datetime(2026, 12, 19),
        )
        is None
    )


def test_embedVideo_경로는_차단하고_유튜브와_SNS_도메인은_차단하지_않는다_1221():
    """12/21 실사례: 채널A 옛날 임베드 영상(embedVideo.do)은 경로로 차단하고 유튜브·SNS는 통째 차단하지 않는다."""
    rules = load_collect_exclude_rules()
    assert "embedVideo.do" in rules.get("url_path_patterns", [])

    # 1. 채널A 2019년 embedVideo.do 구글알리미 유입 차단 (대소문자 무관)
    channel_a_url = _google_redirect(
        "https://www.ichannela.com/news/main/embedVideo.do?cateCode=0004&articleId=201901010001"
    )
    reason = get_collect_exclude_reason(
        channel_a_url,
        "정의당 심상정 대표 관련 뉴스 영상 - 채널A",
        rules,
        scope="national",
        is_untrusted=True,
    )
    assert reason is not None and "embedVideo.do" in reason

    # 2. 유튜브·인스타그램·페이스북 도메인은 통째 차단하지 않음
    domains = set(rules.get("domains", []))
    for kept in ("youtube.com", "youtu.be", "instagram.com", "facebook.com"):
        assert kept not in domains
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://www.youtube.com/watch?v=validNews123"),
            "경남도의회 본회의 노동 조례안 통과 현장 - YouTube",
            rules,
            scope="gyeongnam",
            is_untrusted=True,
        )
        is None
    )


def test_busan_ulsan_solo_politics_excluded_while_wide_area_and_gyeongnam_protected_1223():
    """12/23 실사례: 경남 전용 구글알리미의 울산·부산 단독 정치·시정 기사는 차단하고 경남·부울경 광역 현안은 보호한다."""
    rules = load_collect_exclude_rules()
    news_url = _google_redirect("https://www.kjln.co.kr/news/articleView.html?idxno=13635")

    # 기존 정책 유지: other_region_exclude_keywords에는 단독 '부산'·'울산'을 넣지 않는다
    other_kws = set(rules.get("other_region_exclude_keywords", []))
    assert "부산" not in other_kws
    assert "울산" not in other_kws
    assert isinstance(rules.get("busan_ulsan_solo_exclude"), dict)

    # 1. 차단 대상: 경남 언급 없는 울산·부산 단독 정치·시정 기사 (구글알리미-경남정치 등)
    blocked_cases = [
        (
            "안효대 전 국회의원 ' 정치 재개 시동, 장동혁 국민의힘 대표와 회동' 이슈 - 전국구직노조신문",
            "울산 동구에서 재선 국회의원을 지내고 울산광역시 경제부시장을 역임한 안효대 전 의원이 22일 장동혁 국민의힘 대표를 방문해 회동했다.",
        ),
        (
            "박형준 부산시장, 국민의힘 지도부와 시정 현안 회동 - 국제신문",
            "박형준 부산시장이 부산시청에서 지역 국회의원들과 만나 부산 지역 공천·예산 현안을 논의했다.",
        ),
        (
            "부산시의회, 2027년도 본예산안 본회의 통과 - 부산일보",
            "부산광역시의회가 내년도 부산시 예산안을 수정 의결했다.",
        ),
        (
            "울산시의회, 행정사무감사서 시정 현안 집중 질의 - 울산매일",
            "울산광역시의회가 울산시청 주요 사업 추진 실태를 점검했다.",
        ),
        (
            "울산시, '지방노동감독 인건비 국고 지원' 건의 - 경남포스트",
            "김두겸 울산시장이 중앙정부에 울산시 지방노동감독 인건비 지원을 요청했다.",
        ),
    ]
    for title, summary in blocked_cases:
        reason = get_collect_exclude_reason(
            news_url,
            title,
            rules,
            scope="gyeongnam",
            is_untrusted=True,
            summary=summary,
            source="구글알리미-경남정치",
        )
        assert reason is not None and "울산·부산 단독" in reason, f"차단되어야 함: {title}"

    # 2. 보호 대상: 경남 동시 언급 기사, 경남은행·부산은행 합병(BNK), 가덕도신공항, 부울경 광역교통, 매체명 꼬리표, 진보정당 동향
    allowed_cases = [
        (
            '경남은행 노조, 독립 이사들에 "부산은행과 합병 반대 결단을" - 뉴시스',
            "BNK금융지주 이사회가 경남은행·부산은행 합병 검토를 제안한 이후 노조가 반대 서한을 발송했다.",
        ),
        (
            "“울산 자금 유출 우려”…경남은행 통합 반대 확산 - KBS 뉴스",
            "울산시와 지역 경제계가 경남은행과 부산은행 합병 논의에 반대 목소리를 높이고 있다.",
        ),
        (
            "BNK금융지주, 부산은행 통합 검토에 정치권 반발 - 국제신문",
            "부산시와 지역 정치권이 BNK금융지주 은행 합병 논의에 입장을 밝혔다.",
        ),
        (
            "부산시, 가덕도신공항 조기 개항 정부 건의 - 부산일보",
            "부산시청이 가덕도신공항 2029년 조기 개항과 행정 절차 단축을 촉구했다.",
        ),
        (
            "울산시, 부울경 광역교통망 확충 협의 - 연합뉴스",
            "울산시장과 부산시장이 부울경 광역철도 노선 조기 착공을 논의했다.",
        ),
        (
            '"김해-부산경전철 국비 지원, 이제는 결실 맺어야" - 프레시안',
            "김해시의회 본회의에서 부산-김해경전철 운영 부담 국비 지원이 촉구됐다.",
        ),
        (
            "박완수 지사, 도내 공공기관 재배치 검토 지시 - 부산경제방송",
            "박완수 지사가 경남도청 실국장 회의에서 도내 공공기관 재배치를 검토하라고 지시했다.",
        ),
        (
            "정의당 부산시당, 공공의료 확충 예산 증액 촉구 논평 - 오마이뉴스",
            "정의당 부산시당이 부산시의회에 공공의료 예산 복원을 촉구했다.",
        ),
    ]
    for title, summary in allowed_cases:
        reason = get_collect_exclude_reason(
            news_url,
            title,
            rules,
            scope="gyeongnam",
            is_untrusted=True,
            summary=summary,
            source="구글알리미-경남정치",
        )
        assert reason is None, f"보호 대상 기사가 오차단됨: {title} ({reason})"

    # 3. 전국 피드(scope='national') 및 신뢰 매체(is_untrusted=False)는 이 필터 대상이 아니다
    assert (
        get_collect_exclude_reason(
            news_url,
            "안효대 전 국회의원 ' 정치 재개 시동, 장동혁 국민의힘 대표와 회동' 이슈 - 전국구직노조신문",
            rules,
            scope="national",
            is_untrusted=True,
            summary="울산 동구 재선 의원 출신 안효대 전 울산광역시 경제부시장이 회동했다.",
            source="구글알리미-정의당",
        )
        is None
    )
    assert (
        get_collect_exclude_reason(
            news_url,
            "부산시의회, 2027년도 본예산안 본회의 통과",
            rules,
            scope="gyeongnam",
            is_untrusted=False,
            summary="부산광역시의회가 내년도 예산안을 통과시켰다.",
            source="KNN",
        )
        is None
    )


def test_ai_rewriter_domain_moneytoring_is_excluded():
    """12/26 실사례: AI 뉴스 재가공 사이트 moneytoring.ai(하위 도메인·구글 리다이렉트 포함)는 수집에서 제외된다."""
    rules = load_collect_exclude_rules()
    assert "moneytoring.ai" in set(rules.get("domains", []))

    for url in (
        "https://moneytoring.ai/news/hanwha-ocean-fall",
        "https://www.moneytoring.ai/article/12345",
        _google_redirect("https://moneytoring.ai/news/hanwha-ocean-fall"),
    ):
        reason = get_collect_exclude_reason(
            url,
            "한화오션 거제사업장 추락사고 조사와 사망 - 머니터링",
            rules,
            scope="gyeongnam",
            is_untrusted=True,
        )
        assert reason is not None, f"제외되어야 함: {url}"


def test_untrusted_origin_age_limit_14_days_and_safe_exceptions():
    """2026-12-28 실사례: 비신뢰 수집처 원문 작성일 14일 기준 차단, 13일 이내·신뢰 매체·역사/통계 언급은 통과한다."""
    from src.collect import Article, DEFAULT_MAX_ORIGIN_AGE_DAYS, is_stale_origin_article

    rules = load_collect_exclude_rules()
    assert DEFAULT_MAX_ORIGIN_AGE_DAYS == 14
    assert rules.get("max_origin_age_days") == 14

    now = datetime(2026, 12, 28, 7, 0, 0)
    trusted = {"경남신문", "경남도민일보", "한겨레"}

    # 1. 2026-12-28 시점에 2026-04-03(269일 전) KBS 기사 재현 → 차단
    kbs_old = Article(
        title="'창원 준공영제 5년'…“예산 늘고 파업 반복” 대안은? - KBS 뉴스",
        url=_google_redirect("https://news.kbs.co.kr/news/pc/view/view.do?ncd=8526579"),
        source="구글알리미-창원",
        summary="창원시 시내버스 준공영제 시행 5년을 맞아 예산 증가와 파업 반복 문제를 짚는다.",
        published_at=datetime(2026, 12, 27, 21, 15, 33),
        origin_published_at=datetime(2026, 4, 3),
    )
    assert is_stale_origin_article(kbs_old, now=now, trusted_sources=trusted) is True

    # 2. 15일 전·14일 전 비신뢰 원문 기사 → 차단
    age_15 = Article(
        title="창원 시내버스 노사 갈등 격화 - 지역뉴스",
        url=_google_redirect("https://example.com/news/15d"),
        source="구글알리미-창원",
        summary="창원 시내버스 노사 교섭 관련 보도입니다.",
        published_at=datetime(2026, 12, 27, 18, 0),
        origin_published_at=datetime(2026, 12, 13),
    )
    age_14 = Article(
        title="창원 시내버스 노사 교섭 결렬 - 지역뉴스",
        url=_google_redirect("https://example.com/news/14d"),
        source="구글알리미-창원",
        summary="창원 시내버스 노사 교섭 관련 보도입니다.",
        published_at=datetime(2026, 12, 27, 18, 0),
        origin_published_at=datetime(2026, 12, 14),
    )
    assert is_stale_origin_article(age_15, now=now, trusted_sources=trusted) is True
    assert is_stale_origin_article(age_14, now=now, trusted_sources=trusted) is True

    # 3. 13일 이내 최근 비신뢰 기사 → 정상 통과
    age_13 = Article(
        title="창원 준공영제 개편안 발표 - 지역뉴스",
        url=_google_redirect("https://example.com/news/13d"),
        source="구글알리미-창원",
        summary="창원시가 준공영제 개편안을 발표했다.",
        published_at=datetime(2026, 12, 27, 18, 0),
        origin_published_at=datetime(2026, 12, 15),
    )
    assert is_stale_origin_article(age_13, now=now, trusted_sources=trusted) is False

    # 4. 신뢰 매체는 원문 작성일이 15일 이상 지나도 비신뢰 14일 규칙에 오차단되지 않는다
    trusted_article = Article(
        title="창원 준공영제 5년 기획 시리즈 종합",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=9999",
        source="경남신문",
        summary="창원 시내버스 준공영제 5년 기획 보도를 정리했다.",
        published_at=datetime(2026, 12, 27, 18, 0),
        origin_published_at=datetime(2026, 12, 10),
    )
    assert is_stale_origin_article(trusted_article, now=now, trusted_sources=trusted) is False

    # 5. 역사 회고 연도("1979년 부마항쟁") 및 통계 비교("2023년 대비") 언급 최근 기사는 오차단 안 됨
    history_article = Article(
        title="1979년 부마항쟁 정신 계승…창원 시민사회 2023년 대비 참여 확대",
        url=_google_redirect("https://example.com/news/buma-2026"),
        source="구글알리미-창원",
        summary="1979년 부마항쟁을 기리는 시민 문화제가 열렸으며 2023년 대비 참여 시민이 늘었다.",
        published_at=datetime(2026, 12, 27, 18, 0),
    )
    assert is_stale_origin_article(history_article, now=now, trusted_sources=trusted) is False
    assert (
        get_collect_exclude_reason(
            history_article.url,
            history_article.title,
            rules,
            scope="gyeongnam",
            is_untrusted=True,
            summary=history_article.summary,
            published_at=history_article.published_at,
            now=now,
        )
        is None
    )

    # 6. 수집 단계 미리보기에 15일 전 명시적 입력일이 있으면 즉시 제외, 13일 이내는 통과
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://example.com/news/snippet-15d"),
            "창원 시내버스 준공영제 점검 - KBS",
            rules,
            scope="gyeongnam",
            is_untrusted=True,
            summary="입력 2026.12.13 창원 시내버스 준공영제 관련 보도입니다.",
            published_at=datetime(2026, 12, 27, 21, 0),
            now=now,
        )
        == "과거 작성 게시물(2026-12-13)"
    )
    assert (
        get_collect_exclude_reason(
            _google_redirect("https://example.com/news/snippet-13d"),
            "창원 시내버스 준공영제 점검 - KBS",
            rules,
            scope="gyeongnam",
            is_untrusted=True,
            summary="입력 2026.12.15 창원 시내버스 준공영제 관련 보도입니다.",
            published_at=datetime(2026, 12, 27, 21, 0),
            now=now,
        )
        is None
    )


def test_연대정당_키워드설정이_노동당_녹색당만_포함하고_진보당을_제외한다():
    """keywords.yaml의 allied_parties와 부울경 보호 정당 목록이 오직 노동당·녹색당 기준으로 정비돼 있다."""
    from src.keyword_boost import load_keywords

    cfg = load_keywords()
    assert cfg["categories"]["allied_parties"] == ["노동당", "녹색당"]

    busan_ulsan = cfg["collect_exclude"]["busan_ulsan_solo_exclude"]
    assert "진보당" not in busan_ulsan["protect_keywords"]
    assert {"정의당", "노동당", "녹색당"}.issubset(set(busan_ulsan["protect_keywords"]))
    assert {"진보당", "조국혁신당", "기본소득당", "사회민주당"}.issubset(
        set(busan_ulsan["context_keywords"])
    )
