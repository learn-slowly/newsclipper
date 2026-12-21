"""
RSS 매체 본문 가져오기 (feeds.yaml의 fetch_body 스위치) 테스트

한겨레처럼 RSS 소개글이 사진뿐이라 제목만 들어오는 매체와 구글뉴스 중계 기사를 위해,
제목 키워드 일치 여부와 무관하게 소개글이 비었거나 짧은 새 기사 전체의 본문 앞부분을 가져온다.
가져온 본문은 분류·요약에만 쓰고 DB에는 남기지 않는다 (저작권).
실제 네트워크 접속은 하지 않는다.
"""

import asyncio
import base64
import json
import sqlite3
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import httpx
import yaml

import src.main as main_module
from src.collect import (
    FEEDS_PATH,
    Article,
    collect_from_feed,
    is_google_news_article_url,
    resolve_google_news_url,
)
from src.scrape import (
    JinaFetchStats,
    SHORT_SUMMARY_ENRICH_THRESHOLD,
    enrich_primary_articles_for_summary,
    enrich_rss_articles_with_body,
    is_non_article_body_url,
    select_rss_body_targets,
    select_short_summary_targets,
)
from src.storage import Storage

NOW = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S +0000")
KEYWORDS = ["노동", "정의당"]
JINA_BODY = "Title: x\nMarkdown Content:\n" + "가" * 300


def _rss_one(title: str, description: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>t</title>'
        f"<item><title>{title}</title><link>https://example.com/1</link>"
        f"<description>{description}</description><pubDate>{NOW}</pubDate></item>"
        "</channel></rss>"
    ).encode()


def _collect(feed_config: dict, content: bytes) -> list[Article]:
    client = MagicMock()
    client.get.return_value = MagicMock(content=content)
    return collect_from_feed(feed_config, client=client)


def _hani(title: str, n: int = 1, summary: str = "") -> Article:
    return Article(
        title=title,
        url=f"https://example.com/arti/{n}",
        source="한겨레",
        summary=summary,
        fetch_body=True,
    )


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


# ── 수집: 스위치 읽기 ─────────────────────────────

def test_fetch_body_스위치를_기사에_옮긴다():
    feed = {"name": "한겨레", "url": "https://example.com/rss", "fetch_body": True}
    articles = _collect(feed, _rss_one("노동 기사", ""))
    assert articles[0].fetch_body is True
    assert articles[0].body_fetched is False


def test_스위치가_없으면_꺼져_있다():
    feed = {"name": "경향신문", "url": "https://example.com/rss"}
    articles = _collect(feed, _rss_one("노동 기사", "설명문"))
    assert articles[0].fetch_body is False


def test_실제_설정은_한겨레와_구글뉴스경남도만_켜져_있다():
    with open(FEEDS_PATH, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    on = [
        feed["name"]
        for feeds in config.values() if isinstance(feeds, list)
        for feed in feeds if feed.get("fetch_body")
    ]
    assert set(on) == {"한겨레", "구글뉴스-경남도"}


# ── 대상 고르기 ─────────────────────────────────

def test_소개글_빈_fetch_body_기사는_제목_키워드_유무와_무관하게_모두_대상():
    with_keyword = _hani("노동부 장관 발언", 1)
    without_keyword = _hani("임신중지약 먹으려면 병원에 최소 세 번…건강보험도 안 돼", 2)
    short_summary = _hani("지역 현안 짧은 소개", 3, summary="짧은 요약")
    has_summary = _hani("노동 기사", 4, summary="가" * 100)
    other_source = Article(title="노동 기사", url="https://example.com/x", source="경향신문")
    gnews_no_keyword = Article(
        title="경남도는 도민 생활 밀착 지원 확대 추진",
        url="https://news.google.com/rss/articles/CBMiTEST?oc=5",
        source="구글뉴스-경남도",
        summary="경남도는 도민 생활 밀착 지원 확대 추진 경남도민일보 " * 3,
        fetch_body=True,
    )

    result = select_rss_body_targets(
        [with_keyword, without_keyword, short_summary, has_summary, other_source, gnews_no_keyword],
        KEYWORDS,
    )
    assert result == [with_keyword, without_keyword, short_summary, gnews_no_keyword]


def test_키워드_인자를_생략하거나_비워도_fetch_body_기사를_선별한다():
    art = _hani("임신중지약 먹으려면 병원에 최소 세 번…건강보험도 안 돼")
    assert select_rss_body_targets([art]) == [art]
    assert select_rss_body_targets([art], []) == [art]


# ── 본문 가져오기 ───────────────────────────────

def test_본문을_채우고_가져왔다고_표시한다(monkeypatch):
    monkeypatch.setattr("src.scrape.time.sleep", lambda s: None)
    article = _hani("임신중지약 먹으려면 병원에 최소 세 번…건강보험도 안 돼")
    calls = []
    ok_html = "<html><body><article><p>" + "가" * 300 + "</p></article></body></html>"

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(
            200,
            text=ok_html,
            headers={"content-type": "text/html; charset=utf-8"},
        )

    stats = enrich_rss_articles_with_body([article], client=_client(handler))

    assert len(calls) == 1
    assert calls[0] == article.url
    assert article.summary == ("가" * 300)[:500]
    assert article.body_fetched is True
    assert stats.attempted == 1 and stats.succeeded == 1 and stats.failed == 0


def test_가져오기_실패하면_빈칸_그대로이고_실패로_센다(monkeypatch):
    monkeypatch.setattr("src.scrape.time.sleep", lambda s: None)
    article = _hani("노동 기사")
    stats = enrich_rss_articles_with_body(
        [article], KEYWORDS, _client(lambda req: httpx.Response(403, text="차단"))
    )
    assert article.summary == ""
    assert article.body_fetched is False
    assert stats.failed == 1
    assert stats.failed_by_source["한겨레"] == 1


def test_대상이_없으면_요청하지_않는다():
    def handler(req):
        raise AssertionError("요청하면 안 됨")

    already_long = _hani("이미 소개글 충분한 기사", summary="가" * 100)
    non_fetch_body = Article(title="일반 매체 기사", url="https://example.com/k", source="경향신문")
    stats = enrich_rss_articles_with_body(
        [already_long, non_fetch_body], KEYWORDS, _client(handler)
    )
    assert stats.attempted == 0


def test_집계_합치기():
    a = JinaFetchStats(attempted=2, succeeded=1, failed=1)
    a.reasons["HTTP 403"] += 1
    b = JinaFetchStats(attempted=3, succeeded=3)
    a.add(b)
    assert (a.attempted, a.succeeded, a.failed) == (5, 4, 1)
    assert a.reasons["HTTP 403"] == 1


# ── 저작권: DB에는 가져온 본문을 남기지 않는다 ─────────────

def test_가져온_본문은_DB에_남기지_않는다(tmp_path):
    db_path = tmp_path / "seen.db"
    storage = Storage(db_path)

    fetched = _hani("노동 기사", 1, summary="가져온 본문 " * 20)
    fetched.body_fetched = True
    normal = Article(
        title="경향 기사", url="https://example.com/k", source="경향신문",
        summary="RSS 소개글",
    )

    storage.save_articles([fetched, normal], briefing_date="2026-11-30")
    storage.save_article(_hani_fetched_single(), briefing_date="2026-11-30")

    with sqlite3.connect(db_path) as conn:
        rows = dict(conn.execute("SELECT url, summary FROM articles").fetchall())
    assert rows["https://example.com/arti/1"] == ""
    assert rows["https://example.com/arti/2"] == ""
    assert rows["https://example.com/k"] == "RSS 소개글"
    # 분류·요약에 쓰도록 메모리 속 기사에는 본문이 남아 있다
    assert fetched.summary.startswith("가져온 본문")


def _hani_fetched_single() -> Article:
    a = _hani("노동 기사 2", 2, summary="가져온 본문 " * 20)
    a.body_fetched = True
    return a


# ── 대량 실패 알림 재사용 ──────────────────────────

def test_대량_실패면_관리자에게_알린다(monkeypatch):
    sent = AsyncMock()
    monkeypatch.setattr(main_module, "send_error_alert", sent)
    stats = JinaFetchStats(attempted=20, succeeded=2, failed=18)
    stats.reasons["HTTP 403"] += 18
    stats.failed_by_source["한겨레"] += 18

    asyncio.run(main_module.notify_jina_failures(stats, "token", "admin"))

    sent.assert_awaited_once()
    assert "한겨레" in sent.await_args.args[0]


def test_실패가_적으면_알리지_않는다(monkeypatch):
    sent = AsyncMock()
    monkeypatch.setattr(main_module, "send_error_alert", sent)
    stats = JinaFetchStats(attempted=20, succeeded=19, failed=1)

    asyncio.run(main_module.notify_jina_failures(stats, "token", "admin"))

    sent.assert_not_awaited()


# ── 구글 뉴스 중계 주소 해석 + 본문 가져오기 ──────────────────


def _encode_legacy_gnews_token(target_url: str) -> str:
    raw = target_url.encode("utf-8")
    if len(raw) < 0x80:
        length_bytes = bytes([len(raw)])
    else:
        length_bytes = bytes([(len(raw) & 0x7F) | 0x80, len(raw) >> 7])
    payload = b"\x08\x13\x22" + length_bytes + raw + b"\xd2\x01\x00"
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def test_구글뉴스_중계주소_판별():
    assert is_google_news_article_url("https://news.google.com/rss/articles/CBMiTEST?oc=5") is True
    assert is_google_news_article_url("https://news.google.com/articles/CBMiTEST") is True
    assert is_google_news_article_url("https://news.google.com/read/CBMiTEST") is True
    assert is_google_news_article_url("https://news.google.com/rss/search?q=test") is False
    assert is_google_news_article_url("https://www.idomin.com/news/12345") is False


def test_구글뉴스_구형_base64_주소는_네트워크_없이_해석():
    real_url = "https://www.idomin.com/news/articleView.php?idxno=999999"
    token = _encode_legacy_gnews_token(real_url)
    gnews_url = f"https://news.google.com/rss/articles/{token}?oc=5"

    def fail_if_called(req):
        raise AssertionError("구형 토큰은 네트워크 요청 없이 해석되어야 함")

    resolved = resolve_google_news_url(gnews_url, client=_client(fail_if_called))
    assert resolved == real_url


def test_구글뉴스_최신_batchexecute_해석_및_본문_추출(monkeypatch):
    monkeypatch.setattr("src.scrape.time.sleep", lambda s: None)
    gnews_url = "https://news.google.com/rss/articles/CBMiX0FVX3lxTE9uTestToken?oc=5"
    real_url = "https://www.idomin.com/news/articleView.php?idxno=123456"
    article = Article(
        title="경남도, 노동자 산재 예방 종합대책 발표",
        url=gnews_url,
        source="구글뉴스-경남도",
        summary="경남도, 노동자 산재 예방 종합대책 발표 경남도민일보",
        fetch_body=True,
    )
    original_hash = article.url_hash
    calls = []

    def handler(req: httpx.Request):
        url_str = str(req.url)
        calls.append((req.method, url_str))
        if "news.google.com/rss/articles/" in url_str:
            html_page = (
                '<c-wiz data-n-a-sg="TEST_SIG_123" data-n-a-ts="1796190000"></c-wiz>'
            )
            return httpx.Response(200, text=html_page)
        if "news.google.com/_/DotsSplashUi/data/batchexecute" in url_str:
            inner = json.dumps(["garturlres", real_url, 1])
            line = json.dumps([["wrb.fr", "Fbv4je", inner, None, None, None, "generic"]])
            return httpx.Response(200, text=f")]}}'\n\n123\n{line}\n")
        if url_str.startswith("https://r.jina.ai/"):
            # Jina 실패 → 직접 읽기 대체 경로까지 함께 검증
            return httpx.Response(403, text="blocked")
        if url_str == real_url:
            body_html = (
                "<html><body><article><p>"
                + "경상남도가 도내 제조업 사업장의 산업재해 예방을 위해 안전 점검을 대폭 확대한다고 밝혔다. " * 6
                + "</p></article></body></html>"
            )
            return httpx.Response(
                200,
                content=body_html.encode("utf-8"),
                headers={"content-type": "text/html; charset=utf-8"},
            )
        raise AssertionError(f"예상치 못한 요청: {url_str}")

    stats = enrich_rss_articles_with_body([article], KEYWORDS, _client(handler))

    assert article.url == real_url
    # 기존 중계 주소 기준 url_hash가 유지되어야 다음 실행에서 seen 중복 제거가 작동한다
    assert article.url_hash == original_hash
    assert len(article.summary) >= 80
    assert len(article.summary) <= 500
    assert article.body_fetched is True
    assert stats.attempted == 1
    assert stats.succeeded == 1
    assert stats.direct_succeeded == 1
    assert stats.failed == 0


def test_구글뉴스_원문_해석_실패해도_예외없이_안전_통과(monkeypatch):
    monkeypatch.setattr("src.scrape.time.sleep", lambda s: None)
    gnews_url = "https://news.google.com/rss/articles/CBMiX0FVX3lxTE9uBroken?oc=5"
    article = Article(
        title="경남도, 노동 정책 브리핑",
        url=gnews_url,
        source="구글뉴스-경남도",
        summary="경남도, 노동 정책 브리핑 부산일보",
        fetch_body=True,
    )

    def handler(req: httpx.Request):
        return httpx.Response(503, text="service unavailable")

    stats = enrich_rss_articles_with_body([article], KEYWORDS, _client(handler))

    # 예외 없이 넘어가며 원래 URL·요약 유지, body_fetched=False
    assert article.url == gnews_url
    assert article.summary == "경남도, 노동 정책 브리핑 부산일보"
    assert article.body_fetched is False
    assert stats.attempted == 1
    assert stats.failed == 1
    assert stats.reasons["구글뉴스 주소 해석 실패"] == 1
    assert stats.failed_by_source["구글뉴스-경남도"] == 1


def test_구글뉴스_본문_가져온_기사는_DB에_summary를_저장하지_않는다(tmp_path):
    db_path = tmp_path / "seen.db"
    storage = Storage(db_path)

    gnews_article = Article(
        title="경남도, 노동 대책 발표",
        url="https://www.idomin.com/news/articleView.php?idxno=123456",
        source="구글뉴스-경남도",
        summary="가져온 본문 앞부분 " * 20,
        fetch_body=True,
        body_fetched=True,
    )
    storage.save_articles([gnews_article], briefing_date="2026-12-02")

    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT summary FROM articles").fetchone()
    assert row == ("",)


# ── 요약 직전 짧은 대표 기사(구글알리미 등) 본문 보완 ──────────


def test_유튜브_SNS_주소_판별은_구글리다이렉트까지_풀어서_검사():
    assert is_non_article_body_url("https://www.youtube.com/watch?v=abc") is True
    assert is_non_article_body_url("https://youtu.be/abc") is True
    assert is_non_article_body_url("https://www.instagram.com/p/xyz/") is True
    assert is_non_article_body_url("https://m.facebook.com/story.php?id=1") is True
    assert is_non_article_body_url("https://x.com/user/status/123") is True
    assert is_non_article_body_url("https://twitter.com/user/status/123") is True
    assert (
        is_non_article_body_url(
            "https://www.google.com/url?rct=j&sa=t&url=https://www.instagram.com/reel/abc/&ct=ga"
        )
        is True
    )
    assert (
        is_non_article_body_url(
            "https://www.google.com/url?rct=j&sa=t&url=https://www.idomin.com/news/123&ct=ga"
        )
        is False
    )


def test_요약직전_본문보완_대상은_400자미만_비SNS_대표기사만_선별():
    assert SHORT_SUMMARY_ENRICH_THRESHOLD == 400
    short_alert = Article(
        title="경남교육청, 이주배경 학생 진학 상담 - 전국매일신문",
        url="https://www.google.com/url?rct=j&sa=t&url=https://www.jeonmae.co.kr/news/1318819&ct=ga",
        source="구글알리미-경남정치",
        summary="정치일반곽상언 국회의원, 종로 주얼리산업 육성 국비 20억 확보 등 타 기사 미리보기 " * 2,
    )
    assert len(short_alert.summary) < SHORT_SUMMARY_ENRICH_THRESHOLD

    # 경남도민일보·경남일보·양산신문·매일노동뉴스 등 300자 잘린 RSS도 400자 미만 보완 대상에 포함된다
    truncated_rss_300 = Article(
        title="경남도민일보 300자 RSS 기사",
        url="https://www.idomin.com/news/1",
        source="경남도민일보",
        summary="가" * 300,
    )
    long_article = Article(
        title="충분한 본문 일반 기사",
        url="https://www.idomin.com/news/2",
        source="경남도민일보",
        summary="가" * 420,
    )
    already_fetched = Article(
        title="한겨레 이미 본문 읽은 기사",
        url="https://www.hani.co.kr/arti/1",
        source="한겨레",
        summary="나" * 120,
        body_fetched=True,
    )
    yt_alert = Article(
        title="유튜브 영상 - YouTube",
        url="https://www.google.com/url?rct=j&sa=t&url=https://www.youtube.com/watch?v=xyz&ct=ga",
        source="구글알리미-거제",
        summary="짧은 유튜브 설명",
    )
    insta_alert = Article(
        title="인스타그램 게시물 - Instagram",
        url="https://www.google.com/url?rct=j&sa=t&url=https://www.instagram.com/p/abc/&ct=ga",
        source="구글알리미-김해",
        summary="짧은 인스타 설명",
    )

    targets = select_short_summary_targets(
        [short_alert, truncated_rss_300, long_article, already_fetched, yt_alert, insta_alert]
    )
    assert targets == [short_alert, truncated_rss_300]


def test_요약직전_300자_잘린_RSS_기사는_원문으로_보완하고_DB에_저장하지_않는다(monkeypatch, tmp_path):
    """300자 RSS 기사를 요약 직전 500자로 보완하되 body_fetched=True로 표시해 DB에 원문을 남기지 않는다."""
    monkeypatch.setattr("src.scrape.time.sleep", lambda s: None)
    article = Article(
        title="경남도의회, 도정질문서 지역 노동현안 점검",
        url="https://www.idomin.com/news/articleView.html?idxno=999888",
        source="경남도민일보",
        summary="가" * 300,
    )
    full_body = "경남도의회 본회의에서 도내 조선·제조업 하청 노동자 임금체불과 안전대책이 집중 점검됐다. " * 12
    ok_html = f"<html><body><article><p>{full_body}</p></article></body></html>"

    stats = enrich_primary_articles_for_summary(
        [article],
        client=_client(
            lambda req: httpx.Response(
                200,
                content=ok_html.encode("utf-8"),
                headers={"content-type": "text/html; charset=utf-8"},
            )
        ),
    )

    assert stats.attempted == 1
    assert stats.succeeded == 1
    assert len(article.summary) == 500
    assert article.summary.startswith("경남도의회 본회의에서")
    assert article.body_fetched is True

    db_path = tmp_path / "seen.db"
    storage = Storage(db_path)
    storage.save_articles([article], briefing_date="2026-12-21")
    with sqlite3.connect(db_path) as conn:
        saved_summary = conn.execute("SELECT summary FROM articles").fetchone()[0]
    assert saved_summary == ""


def test_요약직전_구글알리미_원문URL_추출후_직접읽기_및_DB미저장(monkeypatch, tmp_path):
    monkeypatch.setattr("src.scrape.time.sleep", lambda s: None)
    real_url = "https://www.jeonmae.co.kr/news/articleView.html?idxno=1318819"
    google_url = f"https://www.google.com/url?rct=j&sa=t&url={real_url}&ct=ga&usg=TEST"
    article = Article(
        title="경남교육청, 이주배경 학생 맞춤형 진학 상담 운영 - 전국매일신문",
        url=google_url,
        source="구글알리미-경남정치",
        summary="짧은 구글알리미 미리보기 90자 " * 3,
        low_content=True,
    )
    original_hash = article.url_hash
    requested_urls = []
    body_text = "경상남도교육청은 도내 이주배경 학생의 진학 격차를 해소하기 위해 맞춤형 진학 상담 프로그램을 본격 운영한다고 밝혔다. " * 10
    ok_html = f"<html><body><article><p>{body_text}</p></article></body></html>"

    def handler(req: httpx.Request):
        requested_urls.append(str(req.url))
        assert str(req.url) == real_url
        return httpx.Response(
            200,
            content=ok_html.encode("utf-8"),
            headers={"content-type": "text/html; charset=utf-8"},
        )

    stats = enrich_primary_articles_for_summary([article], client=_client(handler))

    assert requested_urls == [real_url]
    assert article.url == google_url
    assert article.url_hash == original_hash
    assert len(article.summary) == 500
    assert article.summary.startswith("경상남도교육청은 도내 이주배경 학생")
    assert article.body_fetched is True
    assert article.low_content is False
    assert stats.attempted == 1 and stats.direct_succeeded == 1 and stats.failed == 0

    # 저작권 준수: 새로 읽어온 원문은 seen.db에 저장하지 않는다
    db_path = tmp_path / "seen.db"
    storage = Storage(db_path)
    storage.save_articles([article], briefing_date="2026-12-04")
    with sqlite3.connect(db_path) as conn:
        saved_summary = conn.execute("SELECT summary FROM articles").fetchone()[0]
    assert saved_summary == ""


def test_요약직전_본문보완_실패_시간초과시_기존_소개글_유지(monkeypatch):
    monkeypatch.setattr("src.scrape.time.sleep", lambda s: None)
    original_snippet = "양산시가 내년부터 아동급식카드 결제 시스템을 개편해 배달앱 결제도 지원하기로 했다. 기존 소개글 유지 테스트."
    article = Article(
        title="양산 아동급식카드 확 바뀐다…배달앱 결제도 가능 - 부산일보",
        url="https://www.google.com/url?rct=j&sa=t&url=https://www.busan.com/view/123&ct=ga",
        source="구글알리미-양산",
        summary=original_snippet,
    )

    def timeout_handler(req: httpx.Request):
        raise httpx.ReadTimeout("timed out", request=req)

    stats = enrich_primary_articles_for_summary(
        [article], client=_client(timeout_handler), skip_jina=True
    )

    assert article.summary == original_snippet
    assert article.body_fetched is False
    assert stats.attempted == 1 and stats.failed == 1


def test_요약직전_직접읽기가_100자미만_87자면_실패처리후_Jina_보조로_폴백한다(monkeypatch):
    """가야일보 87자 사례처럼 직접읽기 결과가 100자 미만이면 본문 부족으로 보고 Jina 보조 읽기를 시도한다."""
    monkeypatch.setattr("src.scrape.time.sleep", lambda s: None)
    real_url = "https://www.gayailbo.com/news/articleView.html?idxno=99999"
    article = Article(
        title="부산시의회 청년예산 삭감 논란 - 가야일보",
        url=real_url,
        source="구글알리미-경남정치",
        summary="",
        low_content=True,
    )
    short_87 = "가" * 87
    assert len(short_87) == 87
    short_html = f"<html><body><div class='article_body'><p>{short_87}</p></div></body></html>"
    jina_full = "부산시의회 예산결산특별위원회에서 청년 지원 예산 삭감을 둘러싼 공방이 이어졌다. " * 4
    jina_md = f"Title: 테스트\nURL Source: {real_url}\nMarkdown Content:\n{jina_full}\n"

    calls: list[str] = []

    def handler(req: httpx.Request):
        url_str = str(req.url)
        calls.append(url_str)
        if url_str.startswith("https://r.jina.ai/"):
            return httpx.Response(200, text=jina_md)
        return httpx.Response(
            200,
            content=short_html.encode("utf-8"),
            headers={"content-type": "text/html; charset=utf-8"},
        )

    stats = enrich_primary_articles_for_summary([article], client=_client(handler))

    assert len(calls) == 2
    assert calls[0] == real_url
    assert calls[1] == f"https://r.jina.ai/{real_url}"
    assert stats.attempted == 1
    assert stats.direct_failed == 1
    assert stats.direct_succeeded == 0
    assert stats.jina_succeeded == 1
    assert stats.succeeded == 1
    assert stats.failed == 0
    assert article.body_fetched is True
    assert article.low_content is False
    assert len(article.summary) >= 100
    assert "부산시의회 예산결산특별위원회" in article.summary
