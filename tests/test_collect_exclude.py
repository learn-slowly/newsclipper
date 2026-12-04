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
