"""
RSS 매체 본문 가져오기 (feeds.yaml의 fetch_body 스위치) 테스트

한겨레처럼 RSS 소개글이 사진뿐이라 제목만 들어오는 매체를 위해,
소개글이 빈 기사 중 제목에 사전 필터 키워드가 있는 것만 본문 앞부분을 가져온다.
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
    enrich_rss_articles_with_body,
    select_rss_body_targets,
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

def test_소개글_비고_키워드_있는_fetch_body_기사만_대상():
    target = _hani("노동부 장관 발언", 1)
    no_keyword = _hani("프로야구 결과", 2)
    has_summary = _hani("노동 기사", 3, summary="가" * 100)
    other_source = Article(title="노동 기사", url="https://example.com/x", source="경향신문")

    result = select_rss_body_targets(
        [target, no_keyword, has_summary, other_source], KEYWORDS
    )
    assert result == [target]


def test_키워드_목록이_없으면_아무것도_안_가져온다():
    assert select_rss_body_targets([_hani("노동 기사")], []) == []


# ── 본문 가져오기 ───────────────────────────────

def test_본문을_채우고_가져왔다고_표시한다(monkeypatch):
    monkeypatch.setattr("src.scrape.time.sleep", lambda s: None)
    article = _hani("노동 기사")
    calls = []
    ok_html = "<html><body><article><p>" + "가" * 300 + "</p></article></body></html>"

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(
            200,
            text=ok_html,
            headers={"content-type": "text/html; charset=utf-8"},
        )

    stats = enrich_rss_articles_with_body([article], KEYWORDS, _client(handler))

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

    stats = enrich_rss_articles_with_body([_hani("프로야구")], KEYWORDS, _client(handler))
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
