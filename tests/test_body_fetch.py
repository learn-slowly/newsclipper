"""
기사 웹페이지 직접 읽기·본문 추출 및 Jina 대체(fallback)·빠른 전환(circuit breaker) 테스트

실제 네트워크 요청 없이 가짜 HTTP 응답(MockTransport)으로만 검증한다.
테스트 문구는 실제 기사 원문이 아닌 합성 문구만 사용한다.
"""

import sqlite3

import httpx
from loguru import logger

from src import scrape
from src.body_fetch import (
    CODE_OR_ERROR_BODY_REASON,
    EMPTY_SHELL_BODY_REASON,
    decode_html_bytes,
    extract_body_from_html,
    fetch_body_directly,
    is_code_or_error_body,
    is_empty_shell_body,
)
from src.collect import Article
from src.scrape import (
    BODY_TRUNCATE_LENGTH,
    JINA_BASE_URL,
    JINA_BLOCK_CIRCUIT_THRESHOLD,
    JINA_ERROR_CIRCUIT_THRESHOLD,
    _clean_jina_markdown,
    build_jina_failure_alert,
    detect_invalid_body_reason,
    enrich_articles_with_body,
    enrich_primary_articles_for_summary,
    enrich_rss_articles_with_body,
    fetch_body_via_jina,
    is_security_block_page,
    scrape_all,
)
from src.storage import Storage


SYNTHETIC_PARAGRAPH = "경남 지역 노동 현안과 공공 정책 점검을 위한 합성 테스트 문장입니다. " * 6


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _article(source: str, n: int, domain: str = "news.example.com") -> Article:
    return Article(
        title=f"{source} 테스트 기사 {n}",
        url=f"https://{domain}/article/{n}",
        source=source,
    )


def _html_page(body_html: str, charset: str = "utf-8") -> str:
    return (
        f"<!doctype html><html><head><meta charset='{charset}'></head>"
        "<body>"
        "<header><nav><a href='/a'>정치</a><a href='/b'>사회</a><a href='/c'>경제</a></nav></header>"
        "<script>var secretMenu = '메뉴 스크립트 노이즈';</script>"
        "<style>.hidden { display: none; }</style>"
        f"{body_html}"
        "<aside class='related_news'><a href='/r1'>관련기사1</a><a href='/r2'>관련기사2</a></aside>"
        "<footer>저작권 안내 푸터</footer>"
        "</body></html>"
    )


# ── 인코딩 디코딩 (UTF-8 / EUC-KR / CP949) ─────────────

def test_UTF8_바이트를_정상_디코딩한다():
    raw = "<html><body>가나다라 테스트 본문입니다.</body></html>".encode("utf-8")
    assert "가나다라 테스트 본문입니다." in decode_html_bytes(raw, "text/html; charset=utf-8")


def test_EUC_KR_헤더를_CP949로_깨짐없이_디코딩한다():
    # '믜', '똠'은 표준 euc_kr에는 없지만 cp949(확장 완성형)에는 있는 한글이다
    text = "<html><body>경남 지역 테스트 문장 믜 똠 확인합니다.</body></html>"
    raw = text.encode("cp949")
    decoded = decode_html_bytes(raw, "text/html; charset=euc-kr")
    assert "경남 지역 테스트 문장 믜 똠 확인합니다." in decoded


def test_헤더에_인코딩_없거나_latin1이어도_meta_EUC_KR을_우선한다():
    text = "<html><head><meta charset='euc-kr'></head><body>한국어 본문 테스트입니다.</body></html>"
    raw = text.encode("cp949")
    assert "한국어 본문 테스트입니다." in decode_html_bytes(raw, "text/html")
    assert "한국어 본문 테스트입니다." in decode_html_bytes(raw, "text/html; charset=ISO-8859-1")


def test_인코딩_선언이_전혀_없는_EUC_KR도_자동_복구한다():
    text = "<html><body>선언 없는 구형 인코딩 테스트 문장입니다.</body></html>"
    raw = text.encode("cp949")
    assert "선언 없는 구형 인코딩 테스트 문장입니다." in decode_html_bytes(raw, "")


# ── HTML 본문 추출 ─────────────────────────────────

def test_메뉴_스크립트_푸터를_제거하고_article_body만_추출한다():
    html = _html_page(f"<div class='article_body'><p>{SYNTHETIC_PARAGRAPH}</p></div>")
    extracted = extract_body_from_html(html)
    assert "합성 테스트 문장입니다." in extracted
    assert "메뉴 스크립트 노이즈" not in extracted
    assert "저작권 안내 푸터" not in extracted
    assert "관련기사1" not in extracted


def test_p태그_없이_br로만_이뤄진_본문도_추출한다():
    # 민중의소리·KNN·양산웅상신문처럼 <div> 안에 <br>로만 문단을 나누는 구조
    html = _html_page(
        "<div class='view_con_left'>"
        "첫 번째 문장 테스트입니다.<br><br>"
        "두 번째 문장 테스트입니다.<br>"
        + SYNTHETIC_PARAGRAPH
        + "</div>"
    )
    extracted = extract_body_from_html(html)
    assert "첫 번째 문장 테스트입니다." in extracted
    assert "두 번째 문장 테스트입니다." in extracted


def test_form으로_감싼_지자체_보도자료_본문도_추출한다():
    # 양산시청처럼 <form id="detailForm"> 안에 본문이 들어 있는 eGovFramework 구조
    html = _html_page(
        "<form id='detailForm'><div class='bod_view'>"
        f"<div class='view_cont'>{SYNTHETIC_PARAGRAPH}</div>"
        "</div></form>"
    )
    extracted = extract_body_from_html(html)
    assert "합성 테스트 문장입니다." in extracted


def test_바깥_래퍼보다_안쪽_본문_컨테이너를_우선한다():
    html = _html_page(
        "<div id='container' class='article_view'>"
        "<div class='meta_bar'>입력 2026-12-01</div>"
        f"<div class='article-text'><p>{SYNTHETIC_PARAGRAPH}</p></div>"
        "</div>"
    )
    extracted = extract_body_from_html(html)
    assert "합성 테스트 문장입니다." in extracted
    assert "입력 2026-12-01" not in extracted


def test_본문_클래스_없으면_article_태그에서_추출한다():
    html = _html_page(f"<article><p>{SYNTHETIC_PARAGRAPH}</p></article>")
    extracted = extract_body_from_html(html)
    assert "합성 테스트 문장입니다." in extracted


def test_JSON_LD_articleBody_대체_추출():
    html = (
        "<html><head>"
        '<script type="application/ld+json">'
        f'{{"@type": "NewsArticle", "articleBody": "{SYNTHETIC_PARAGRAPH}"}}'
        "</script></head><body><div id='app'></div></body></html>"
    )
    extracted = extract_body_from_html(html)
    assert "합성 테스트 문장입니다." in extracted


def test_본문이_없으면_긴_og_description으로_대체한다():
    html = (
        "<html><head>"
        f"<meta property='og:description' content='&quot;정책&quot; &amp; {SYNTHETIC_PARAGRAPH}'>"
        "</head><body><div>로딩 중</div></body></html>"
    )
    extracted = extract_body_from_html(html)
    assert '"정책" &' in extracted
    assert "합성 테스트 문장입니다." in extracted


# ── 직접 읽기 HTTP 응답 처리 ─────────────────────────

def test_직접_읽기_HTTP_오류와_비HTML_응답_처리():
    _, status_404, reason_404 = fetch_body_directly(
        "https://news.example.com/1",
        _client(lambda req: httpx.Response(404, text="not found")),
    )
    assert status_404 == "error"
    assert reason_404.startswith("HTTP 404")

    _, status_pdf, reason_pdf = fetch_body_directly(
        "https://news.example.com/file.pdf",
        _client(
            lambda req: httpx.Response(
                200,
                content=b"%PDF-1.4",
                headers={"content-type": "application/pdf"},
            )
        ),
    )
    assert status_pdf == "error"
    assert "HTML 아님" in reason_pdf


def test_직접_읽기_시간초과와_연결오류():
    def timeout_handler(req):
        raise httpx.ReadTimeout("timeout", request=req)

    _, status_t, reason_t = fetch_body_directly(
        "https://news.example.com/1", _client(timeout_handler)
    )
    assert status_t == "error"
    assert reason_t.startswith("시간초과")

    def conn_handler(req):
        raise httpx.ConnectError("refused", request=req)

    _, status_c, reason_c = fetch_body_directly(
        "https://news.example.com/1", _client(conn_handler)
    )
    assert status_c == "error"
    assert reason_c == "연결 오류(ConnectError)"


def test_legacy_ssl_매체는_전용_클라이언트를_사용한다():
    called_legacy = []
    html = _html_page(f"<div class='view_con_left'>{SYNTHETIC_PARAGRAPH}</div>")

    def normal_handler(req):
        raise AssertionError("기본 클라이언트로 호출되면 안 됨")

    def legacy_handler(req):
        called_legacy.append(str(req.url))
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    body, status, _ = fetch_body_directly(
        "https://www.vop.co.kr/A00001.html",
        _client(normal_handler),
        legacy_ssl=True,
        legacy_client=_client(legacy_handler),
    )
    assert status == "ok"
    assert len(called_legacy) == 1
    assert "합성 테스트 문장입니다." in body


# ── 직접 읽기 우선 → Jina 보조 + 마크다운 정제 + 회로 차단기 ──

def test_직접_읽기가_성공하면_Jina를_호출하지_않고_500자로_자른다(monkeypatch):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    long_body = "가" * 800
    html = _html_page(f"<div class='article_body'><p>{long_body}</p></div>")
    calls = []

    def handler(req):
        url = str(req.url)
        calls.append(url)
        if url.startswith(JINA_BASE_URL):
            raise AssertionError("직접 읽기 성공 시 Jina를 호출하면 안 됨")
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    art = _article("경남신문", 1)
    stats = enrich_articles_with_body([art], _client(handler))

    assert calls == [art.url]
    assert len(art.summary) == BODY_TRUNCATE_LENGTH
    assert art.summary == "가" * BODY_TRUNCATE_LENGTH
    assert stats.attempted == 1
    assert stats.succeeded == 1
    assert stats.failed == 0
    assert stats.direct_succeeded == 1
    assert stats.direct_failed == 0
    assert stats.jina_succeeded == 0
    assert stats.jina_failed == 0


def test_직접_읽기_실패_또는_본문부족이면_Jina_보조로_정제된_본문을_채운다(monkeypatch):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    jina_md = (
        "Title: 테스트 기사\n"
        "URL Source: https://news.example.com/article/1\n"
        "Markdown Content:\n"
        "[본문바로가기](https://news.example.com/#content)\n"
        "[![Image 1: 로고](https://news.example.com/logo.png)](https://news.example.com/)\n"
        "*   [정치](https://news.example.com/politics)\n"
        "*   [사회](https://news.example.com/society)\n"
        "[](https://youtube.com/c/test)[모바일](https://news.example.com/m)\n"
        f"{SYNTHETIC_PARAGRAPH}\n"
    )
    calls = []

    def handler(req):
        url = str(req.url)
        calls.append(url)
        if url.startswith(JINA_BASE_URL):
            return httpx.Response(200, text=jina_md)
        return httpx.Response(403, text="forbidden")

    art = _article("프레시안", 1)
    stats = enrich_articles_with_body([art], _client(handler))

    assert len(calls) == 2
    assert calls[0] == art.url
    assert calls[1].startswith(JINA_BASE_URL)
    assert "합성 테스트 문장입니다." in art.summary
    assert "본문바로가기" not in art.summary
    assert "Image 1" not in art.summary
    assert "youtube.com" not in art.summary
    assert stats.attempted == 1
    assert stats.succeeded == 1
    assert stats.failed == 0
    assert stats.direct_failed == 1
    assert stats.jina_succeeded == 1


def test_Jina_정제후_메뉴뿐이라_본문부족이면_실패로_처리한다(monkeypatch):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    menu_only = (
        "Title: 메뉴 페이지\n"
        "URL Source: https://news.example.com/article/1\n"
        "Markdown Content:\n"
        "[](https://youtube.com/a)[](https://facebook.com/b)[모바일](https://example.com/m)\n"
        "![Image 1: 아이콘](https://example.com/icon.png)\n"
        "* [정치](https://example.com/p) |\n"
        "* [경제](https://example.com/e) |\n"
    )

    def handler(req):
        if str(req.url).startswith(JINA_BASE_URL):
            return httpx.Response(200, text=menu_only)
        return httpx.Response(403, text="blocked")

    art = _article("경남신문", 1)
    stats = enrich_articles_with_body([art], _client(handler))

    assert _clean_jina_markdown(menu_only) == ""
    assert art.summary == ""
    assert stats.attempted == 1
    assert stats.succeeded == 0
    assert stats.failed == 1
    assert stats.direct_failed == 1
    assert stats.jina_failed == 1


def test_Jina_보조에서_401이_연속되면_남은_기사는_Jina_보조를_생략한다(monkeypatch):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    jina_calls = []
    direct_calls = []

    def handler(req):
        url = str(req.url)
        if url.startswith(JINA_BASE_URL):
            jina_calls.append(url)
            return httpx.Response(401, text="You have been blocked")
        direct_calls.append(url)
        # 앞 5건은 직접 읽기 실패(Jina 보조 유도), 뒤 5건은 직접 읽기 성공
        idx = int(url.rsplit("/", 1)[-1])
        if idx < 5:
            return httpx.Response(403, text="direct blocked")
        html = _html_page(f"<div class='article_body'><p>{SYNTHETIC_PARAGRAPH}</p></div>")
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    articles = [_article("프레시안", i) for i in range(10)]
    logs: list[str] = []
    sink_id = logger.add(lambda m: logs.append(str(m)), level="INFO")
    try:
        stats = enrich_articles_with_body(articles, _client(handler))
    finally:
        logger.remove(sink_id)

    # 직접 읽기 실패 5건 중 앞 3건만 Jina를 시도하고, 3회 연속 401 감지 후 4·5번은 Jina 생략
    # 403 + Jina 차단(또는 차단 전환 후)인 5건은 각각 브라우저 헤더 1회 재시도만 수행한다 (10 + 5 = 15)
    assert len(jina_calls) == JINA_BLOCK_CIRCUIT_THRESHOLD
    assert len(set(direct_calls)) == 10
    assert len(direct_calls) == 15
    assert stats.circuit_opened is True
    assert stats.attempted == 10
    assert stats.succeeded == 5
    assert stats.failed == 5
    assert stats.jina_succeeded == 0
    assert stats.jina_failed == JINA_BLOCK_CIRCUIT_THRESHOLD
    assert stats.direct_succeeded == 5
    assert stats.direct_failed == 5
    assert any("Jina 보조를 생략" in m for m in logs)
    assert any("직접읽기 5건" in m for m in logs)


def test_Jina_일반_오류가_연속_5회이면_Jina_보조를_중단한다(monkeypatch):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    jina_calls = 0

    def handler(req):
        nonlocal jina_calls
        if str(req.url).startswith(JINA_BASE_URL):
            jina_calls += 1
            raise httpx.ReadTimeout("timeout", request=req)
        return httpx.Response(503, text="direct fail")

    articles = [_article("KNN", i) for i in range(8)]
    stats = enrich_articles_with_body(articles, _client(handler))

    assert jina_calls == JINA_ERROR_CIRCUIT_THRESHOLD
    assert stats.circuit_opened is True
    assert stats.succeeded == 0
    assert stats.failed == 8


def test_scrape_all이_skip_url_hashes에_있는_기사는_본문_읽기를_건너뛴다(monkeypatch, tmp_path):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    cfg = tmp_path / "scrape.yaml"
    cfg.write_text(
        "sources:\n"
        "  - name: 프레시안\n"
        "    url: https://www.pressian.com/pages/news-politics\n"
        "    scope: national\n"
        "    base_url: https://www.pressian.com\n",
        encoding="utf-8",
    )

    seen_art = Article(
        title="이미 본 기사 제목입니다",
        url="https://www.pressian.com/pages/articles/111111",
        source="프레시안",
    )
    new_art = Article(
        title="새로 들어온 기사 제목입니다",
        url="https://www.pressian.com/pages/articles/222222",
        source="프레시안",
    )

    monkeypatch.setattr(scrape, "scrape_source", lambda cfg, client: [seen_art, new_art])

    fetched_urls = []

    def fake_enrich(targets, client, **kwargs):
        fetched_urls.extend(a.url for a in targets)
        for a in targets:
            a.summary = SYNTHETIC_PARAGRAPH[:BODY_TRUNCATE_LENGTH]
        return scrape.JinaFetchStats(attempted=len(targets), succeeded=len(targets), direct_succeeded=len(targets))

    monkeypatch.setattr(scrape, "enrich_articles_with_body", fake_enrich)

    stats = scrape.JinaFetchStats()
    result = scrape_all(
        config_path=cfg,
        jina_stats=stats,
        skip_url_hashes={seen_art.url_hash},
    )

    # 전체 수집 목록은 유지하되, 이미 본 기사는 본문 읽기를 건너뛴다
    assert len(result) == 2
    assert fetched_urls == [new_art.url]
    assert seen_art.summary == ""
    assert "합성 테스트 문장입니다." in new_art.summary
    assert stats.attempted == 1
    assert stats.succeeded == 1


def test_Jina와_직접읽기_모두_실패해야_최종_실패로_집계하고_알림을_보낸다(monkeypatch):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    def handler(req):
        url = str(req.url)
        if url.startswith(JINA_BASE_URL):
            return httpx.Response(401, text="blocked")
        # 절반 이상(6건) 직접 읽기 실패, 4건 성공
        idx = int(url.rsplit("/", 1)[-1])
        if idx < 6:
            return httpx.Response(503, text="service unavailable")
        html = _html_page(f"<div class='article_body'><p>{SYNTHETIC_PARAGRAPH}</p></div>")
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    articles = [_article("경남신문", i) for i in range(10)]
    stats = enrich_articles_with_body(articles, _client(handler))

    assert stats.attempted == 10
    assert stats.succeeded == 4
    assert stats.failed == 6
    assert stats.direct_succeeded == 4
    assert stats.direct_failed == 6
    assert stats.reasons["HTTP 503"] == 6
    assert stats.failed_by_source["경남신문"] == 6

    alert = build_jina_failure_alert(stats, failure_ratio=0.5, min_attempts=10)
    assert alert is not None
    assert "6건" in alert
    assert "HTTP 503 6건" in alert
    assert "경남신문 6건" in alert


def test_직접읽기_200이지만_본문이_비어있으면_최종_실패로_센다(monkeypatch):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    def handler(req):
        if str(req.url).startswith(JINA_BASE_URL):
            return httpx.Response(401, text="blocked")
        return httpx.Response(
            200,
            text="<html><body><div>짧은 안내문</div></body></html>",
            headers={"content-type": "text/html; charset=utf-8"},
        )

    art = _article("경남신문", 1)
    stats = enrich_articles_with_body([art], _client(handler))
    assert art.summary == ""
    assert stats.failed == 1
    assert stats.succeeded == 0
    assert stats.reasons["본문 부족"] == 1


# ── 한겨레(fetch_body) 저작권 정책 & skip_jina 연동 ────────

def test_한겨레_직접읽기_대체_성공시_DB에는_본문을_남기지_않는다(monkeypatch, tmp_path):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    html = _html_page(f"<div class='article-text'><p>{SYNTHETIC_PARAGRAPH}</p></div>")

    def handler(req):
        if str(req.url).startswith(JINA_BASE_URL):
            return httpx.Response(401, text="blocked")
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    hani = Article(
        title="노동 현안 점검 기사",
        url="https://www.hani.co.kr/arti/society/100.html",
        source="한겨레",
        fetch_body=True,
    )
    stats = enrich_rss_articles_with_body([hani], ["노동"], _client(handler))

    assert stats.succeeded == 1
    assert stats.direct_succeeded == 1
    assert stats.failed == 0
    assert "합성 테스트 문장입니다." in hani.summary
    assert hani.body_fetched is True

    # 저작권 정책: 메모리에서는 분류·요약에 쓰되 DB(seen.db)에는 저장하지 않는다
    db_path = tmp_path / "seen.db"
    storage = Storage(db_path)
    storage.save_articles([hani], briefing_date="2026-12-01")
    with sqlite3.connect(db_path) as conn:
        saved = conn.execute(
            "SELECT summary FROM articles WHERE url = ?", (hani.url,)
        ).fetchone()[0]
    assert saved == ""


def test_이전단계_차단_전달시_RSS_본문은_Jina를_건너뛰고_직접_읽는다(monkeypatch):
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    html = _html_page(f"<div class='article-text'><p>{SYNTHETIC_PARAGRAPH}</p></div>")
    called_urls = []

    def handler(req):
        url = str(req.url)
        called_urls.append(url)
        if url.startswith(JINA_BASE_URL):
            raise AssertionError("skip_jina=True일 때 Jina를 호출하면 안 됨")
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    hani = Article(
        title="정의당 정책 발표 기사",
        url="https://www.hani.co.kr/arti/politics/200.html",
        source="한겨레",
        fetch_body=True,
    )
    stats = enrich_rss_articles_with_body(
        [hani], ["정의당"], _client(handler), skip_jina=True
    )

    assert called_urls == [hani.url]
    assert stats.circuit_opened is True
    assert stats.direct_succeeded == 1
    assert stats.jina_failed == 0
    assert hani.body_fetched is True
    assert "합성 테스트 문장입니다." in hani.summary


# ── 보안 차단 화면(Cloudflare 등) 오인 방지 ───────────────

def test_Cloudflare_및_보안차단_화면을_판별하고_정상_기사는_오차단하지_않는다():
    """500자 이상의 Cloudflare·WAF·CAPTCHA 차단 페이지는 차단하고, Cloudflare를 언급한 정상 한국어 기사는 통과한다."""
    cloudflare_516 = (
        "Attention Required! | Cloudflare "
        "Sorry, you have been blocked. You are unable to access kukinews.com. "
        "Why have I been blocked? This website is using a security service to protect itself "
        "from online attacks. The action you just performed triggered the security solution. "
        "There are several actions that could trigger this block including submitting a certain word "
        "or phrase, a SQL command or malformed data. "
        "What can I do to resolve this? You can email the site owner to let them know you were blocked. "
        "Cloudflare Ray ID: 9a1b2c3d4e5f6789 • Performance & security by Cloudflare"
    )
    assert len(cloudflare_516) >= 500
    assert is_security_block_page(cloudflare_516) is True

    turnstile_page = (
        "Just a moment... www.kukinews.com needs to review the security of your connection "
        "before proceeding. Verify you are human by completing the action below. "
        "Enable JavaScript and cookies to continue. Ray ID: 8f1234567890abcd"
    )
    assert is_security_block_page(turnstile_page) is True

    korean_block = (
        "보안 확인이 필요합니다. 자동화된 접근이 감지되어 일시적으로 접근이 차단되었습니다. "
        "계속하려면 로봇이 아닙니다 확인을 완료해 주세요."
    )
    assert is_security_block_page(korean_block) is True

    # 정상 한국어 기사가 본문에서 Cloudflare나 보안 확인을 언급하는 경우는 오차단 금지
    normal_cloudflare_news = (
        "글로벌 네트워크 기업 Cloudflare 장애로 국내외 주요 공공기관과 언론사 웹사이트 접속이 "
        "한때 지연됐다. 11일 과학기술정보통신부에 따르면 이날 오전 발생한 접속 오류는 라우팅 설정 "
        "변경 과정에서 비롯된 것으로 파악됐다. 전문가들은 단일 서비스 의존도를 낮추고 이중화 대책을 "
        "강화해야 한다고 지적했다."
    )
    assert is_security_block_page(normal_cloudflare_news) is False

    normal_security_news = (
        "경남도청은 내년도 행정망 고도화 사업에 맞춰 민원 시스템 보안 확인 절차를 개편한다고 밝혔다. "
        "이번 개편으로 외부 침입 대응력을 높이면서도 도민 이용 불편을 줄일 계획이다."
    )
    assert is_security_block_page(normal_security_news) is False


def test_Jina와_직접읽기가_Cloudflare_차단화면을_반환하면_실패처리하고_기존_미리보기를_보존한다(monkeypatch):
    """쿠키뉴스 사례처럼 Jina가 500자+ Cloudflare 차단 화면을 200 OK로 돌려줘도 기존 미리보기를 덮어쓰지 않는다."""
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    cloudflare_jina = (
        "Title: Just a moment...\n"
        "URL Source: https://www.kukinews.com/article/view/kuk202612110001\n"
        "Markdown Content:\n"
        "Sorry, you have been blocked. You are unable to access kukinews.com.\n"
        "Why have I been blocked? This website is using a security service to protect itself "
        "from online attacks. The action you just performed triggered the security solution. "
        "There are several actions that could trigger this block including submitting a certain word "
        "or phrase, a SQL command or malformed data.\n"
        "Cloudflare Ray ID: 9a1b2c3d4e5f6789 Performance & security by Cloudflare\n"
    )
    cloudflare_html = (
        "<html><head><title>Just a moment...</title></head>"
        "<body><div class='article_body'>"
        "Checking your browser before accessing www.kukinews.com. "
        "Enable JavaScript and cookies to continue. "
        "Verify you are human by completing the action below. "
        "Performance & security by Cloudflare. Ray ID: 8f1234567890abcd."
        "</div></body></html>"
    )

    def handler(req):
        url = str(req.url)
        if url.startswith(JINA_BASE_URL):
            return httpx.Response(200, text=cloudflare_jina)
        return httpx.Response(
            200,
            text=cloudflare_html,
            headers={"content-type": "text/html; charset=utf-8"},
        )

    client = _client(handler)

    # fetch_body_via_jina 직접 호출 시에도 실패 처리
    body, status, reason = fetch_body_via_jina(
        "https://www.kukinews.com/article/view/kuk202612110001", client
    )
    assert body == ""
    assert status == "error"
    assert reason == scrape.SECURITY_BLOCK_REASON

    # enrich_articles_with_body에서 직접읽기·Jina 모두 보안 차단 시 기존 미리보기 보존
    original_preview = "경남도의회 예산 심사에서 인건비와 출연기관 팽창 문제가 집중 추궁됐다."
    art = Article(
        title="경남도·교육청 예산 심사서 드러난 재정 민낯…인건비·기관 팽창 집중 추궁",
        url="https://www.kukinews.com/article/view/kuk202612110001",
        source="구글알리미-경남도의회",
        summary=original_preview,
    )
    stats = enrich_articles_with_body([art], client, min_summary_length=200)

    assert stats.attempted == 1
    assert stats.succeeded == 0
    assert stats.failed == 1
    assert stats.direct_failed == 1
    assert stats.jina_failed == 1
    assert stats.circuit_opened is False
    assert art.summary == original_preview
    assert "Cloudflare" not in art.summary


def test_도메인별_직접읽기_연속_3회_타임아웃시_남은_같은_도메인은_바로_Jina로_넘긴다(monkeypatch):
    """같은 도메인이 연속 3회 시간초과하면 남은 같은 도메인 기사는 직접 읽기를 건너뛰고 Jina 보조로 넘기며, 타 도메인은 정상 직접 읽기한다."""
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    direct_calls: list[str] = []
    jina_calls: list[str] = []
    ok_html = _html_page(f"<div class='article_body'><p>{SYNTHETIC_PARAGRAPH}</p></div>")
    jina_ok = f"Title: 정상 기사\nMarkdown Content:\n{SYNTHETIC_PARAGRAPH}\n"

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.startswith(JINA_BASE_URL):
            jina_calls.append(url)
            return httpx.Response(200, text=jina_ok)
        direct_calls.append(url)
        if "www.knnews.co.kr" in url:
            raise httpx.ReadTimeout("timeout", request=req)
        return httpx.Response(200, text=ok_html, headers={"content-type": "text/html; charset=utf-8"})

    knnews_articles = [_article("경남신문", i, domain="www.knnews.co.kr") for i in range(5)]
    other_articles = [_article("경남도민일보", i, domain="www.idomin.com") for i in range(2)]
    all_articles = knnews_articles + other_articles

    logs: list[str] = []
    sink_id = logger.add(lambda m: logs.append(str(m)), level="WARNING")
    try:
        stats = enrich_articles_with_body(all_articles, _client(handler))
    finally:
        logger.remove(sink_id)

    # 경남신문은 연속 3회 타임아웃까지만 직접 읽고, 4·5번 기사는 직접 읽기를 건너뛰어 바로 Jina로 보낸다
    knnews_direct = [u for u in direct_calls if "www.knnews.co.kr" in u]
    idomin_direct = [u for u in direct_calls if "www.idomin.com" in u]
    assert len(knnews_direct) == scrape.DIRECT_DOMAIN_TIMEOUT_THRESHOLD
    assert len(idomin_direct) == 2
    assert len(jina_calls) == 5
    assert stats.attempted == 7
    assert stats.succeeded == 7
    assert stats.failed == 0
    assert stats.direct_succeeded == 2
    assert stats.direct_failed == scrape.DIRECT_DOMAIN_TIMEOUT_THRESHOLD
    assert stats.jina_succeeded == 5
    assert stats.circuit_opened is False
    assert all(len(a.summary) >= 100 for a in all_articles)
    assert any("도메인 직접읽기 연속 시간초과 감지(www.knnews.co.kr 3회)" in m for m in logs)


def test_도메인_타임아웃_연속이_끊기면_초기화되고_Jina_차단과도_충돌없이_동작한다(monkeypatch):
    """2회 타임아웃 뒤 1회 비타임아웃(HTTP 403)이 오면 연속 횟수가 초기화되며, Jina circuit breaker가 열려도 안전하게 처리된다."""
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    # 1) 연속 2회 타임아웃 + 1회 HTTP 403 + 2회 타임아웃 → 총 4회 타임아웃이지만 연속 3회 미만이므로 모두 직접 읽기 시도
    direct_calls_1: list[str] = []

    def handler_non_consecutive(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.startswith(JINA_BASE_URL):
            return httpx.Response(200, text=f"Title: x\nMarkdown Content:\n{SYNTHETIC_PARAGRAPH}")
        direct_calls_1.append(url)
        idx = int(url.rsplit("/", 1)[-1])
        if idx == 2:
            return httpx.Response(403, text="forbidden")
        raise httpx.ReadTimeout("timeout", request=req)

    arts_1 = [_article("경남신문", i, domain="www.knnews.co.kr") for i in range(5)]
    stats_1 = enrich_articles_with_body(arts_1, _client(handler_non_consecutive))
    assert len(direct_calls_1) == 5
    assert stats_1.direct_failed == 5
    assert stats_1.jina_succeeded == 5

    # 2) 도메인 타임아웃 차단과 Jina 401 차단이 동시에 열려도 충돌 없이 나머지 기사를 빠르게 실패 처리하고 타 도메인은 정상 처리
    direct_calls_2: list[str] = []
    jina_calls_2: list[str] = []
    ok_html = _html_page(f"<div class='article_body'><p>{SYNTHETIC_PARAGRAPH}</p></div>")

    def handler_both_breakers(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.startswith(JINA_BASE_URL):
            jina_calls_2.append(url)
            return httpx.Response(401, text="blocked")
        direct_calls_2.append(url)
        if "www.knnews.co.kr" in url:
            raise httpx.ReadTimeout("timeout", request=req)
        return httpx.Response(200, text=ok_html, headers={"content-type": "text/html; charset=utf-8"})

    arts_2 = [_article("경남신문", i, domain="www.knnews.co.kr") for i in range(5)] + [
        _article("경남도민일보", 1, domain="www.idomin.com")
    ]
    stats_2 = enrich_articles_with_body(arts_2, _client(handler_both_breakers))

    assert len([u for u in direct_calls_2 if "www.knnews.co.kr" in u]) == scrape.DIRECT_DOMAIN_TIMEOUT_THRESHOLD
    assert len([u for u in direct_calls_2 if "www.idomin.com" in u]) == 1
    assert len(jina_calls_2) == JINA_BLOCK_CIRCUIT_THRESHOLD
    assert stats_2.circuit_opened is True
    assert stats_2.succeeded == 1
    assert stats_2.failed == 5
    assert stats_2.reasons[scrape.DIRECT_TIMEOUT_SKIP_REASON] == 2


# ── 연합뉴스 모바일/AMP 정규화 & 403/연결오류 + Jina 차단 시 1회 브라우저 헤더 재시도 ──

def test_연합뉴스_AMP_및_모바일_주소를_일반_웹주소로_정규화해_본문을_읽는다(monkeypatch):
    """연합뉴스 /amp/view/ 및 m.yna.co.kr/view/ 주소는 /view/로 변환해 본문을 읽고 원본 article.url·해시는 보존한다."""
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    from src.scrape import normalize_article_fetch_url

    assert (
        normalize_article_fetch_url("https://www.yna.co.kr/amp/view/AKR20261216089100051")
        == "https://www.yna.co.kr/view/AKR20261216089100051"
    )
    assert (
        normalize_article_fetch_url("https://m.yna.co.kr/view/AKR20261216089100051?site=topnews")
        == "https://www.yna.co.kr/view/AKR20261216089100051?site=topnews"
    )
    assert (
        normalize_article_fetch_url("https://m.yna.co.kr/amp/view/AKR20261216089100051")
        == "https://www.yna.co.kr/view/AKR20261216089100051"
    )
    assert (
        normalize_article_fetch_url("https://www.idomin.com/news/articleView.html?idxno=123")
        == "https://www.idomin.com/news/articleView.html?idxno=123"
    )

    requested_urls: list[str] = []
    ok_html = _html_page(f"<div class='article_body'><p>{SYNTHETIC_PARAGRAPH}</p></div>")

    def handler(req: httpx.Request) -> httpx.Response:
        requested_urls.append(str(req.url))
        if "/amp/" in str(req.url):
            raise httpx.RemoteProtocolError("amp disconnected", request=req)
        return httpx.Response(200, text=ok_html, headers={"content-type": "text/html; charset=utf-8"})

    amp_url = "https://www.yna.co.kr/amp/view/AKR20261216089100051"
    art = Article(
        title="밀양 창고 신축 현장서 벌목하던 40대 노동자 숨져 - 연합뉴스",
        url=amp_url,
        source="구글알리미-경남노동",
        summary="",
    )
    original_hash = art.url_hash

    stats = enrich_articles_with_body([art], _client(handler))

    assert requested_urls == ["https://www.yna.co.kr/view/AKR20261216089100051"]
    assert art.url == amp_url
    assert art.url_hash == original_hash
    assert stats.succeeded == 1
    assert stats.direct_succeeded == 1
    assert stats.failed == 0
    assert "합성 테스트 문장입니다." in art.summary


def test_직접읽기_403과_Jina_401시_브라우저헤더_1회_재시도로_성공과_실패를_처리한다(monkeypatch):
    """직접 읽기 403 + Jina 401(및 연결오류 + Jina 422)에서 브라우저 헤더·HTTP/1.1 재시도 1회가 정확히 동작한다."""
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    ok_html = _html_page(f"<div class='article_body'><p>{SYNTHETIC_PARAGRAPH}</p></div>")
    seen_requests: list[tuple[str, dict]] = []

    # 1. 성공 사례: 1차 직접 403 → Jina 401 → Referer 포함된 브라우저 헤더 재시도 1회 성공
    def handler_retry_success(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        headers = {k.lower(): v for k, v in req.headers.items()}
        seen_requests.append((url, headers))
        if url.startswith(JINA_BASE_URL):
            return httpx.Response(401, text="Unauthorized")
        if "referer" in headers:
            return httpx.Response(200, text=ok_html, headers={"content-type": "text/html; charset=utf-8"})
        return httpx.Response(403, text="Forbidden")

    art_ok = _article("현대건강신문", 1, domain="www.hnews.kr")
    stats_ok = enrich_articles_with_body([art_ok], _client(handler_retry_success))

    assert len(seen_requests) == 3
    assert seen_requests[0][0] == art_ok.url
    assert seen_requests[1][0].startswith(JINA_BASE_URL)
    assert seen_requests[2][0] == art_ok.url
    retry_headers = seen_requests[2][1]
    assert retry_headers["referer"] == "https://www.hnews.kr/"
    assert "ko-kr" in retry_headers["accept-language"].lower()
    assert "text/html" in retry_headers["accept"].lower()
    assert stats_ok.attempted == 1
    assert stats_ok.succeeded == 1
    assert stats_ok.failed == 0
    assert stats_ok.direct_succeeded == 1
    assert stats_ok.direct_failed == 0
    assert stats_ok.jina_failed == 1
    assert "합성 테스트 문장입니다." in art_ok.summary

    # 2. 실패 사례: 1차 RemoteProtocolError → Jina 422 → 브라우저 헤더 재시도 1회도 403 실패 → 최종 1건 실패(총 3회 요청 제한)
    fail_requests: list[str] = []

    def handler_retry_fail(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        fail_requests.append(url)
        if url.startswith(JINA_BASE_URL):
            return httpx.Response(422, text="Unprocessable Entity")
        if "referer" in {k.lower() for k in req.headers}:
            return httpx.Response(403, text="still forbidden")
        raise httpx.RemoteProtocolError("server closed connection", request=req)

    art_fail = _article("현대건강신문", 2, domain="www.hnews.kr")
    stats_fail = enrich_articles_with_body([art_fail], _client(handler_retry_fail))

    assert len(fail_requests) == 3
    assert stats_fail.attempted == 1
    assert stats_fail.succeeded == 0
    assert stats_fail.failed == 1
    assert stats_fail.direct_failed == 1
    assert stats_fail.jina_failed == 1
    assert art_fail.summary == ""


def test_원문_HTML_작성일_추출_및_구기사_메타_기록():
    """원문 HTML의 meta·JSON-LD·명시적 입력일에서 최초 작성일을 추출하고 1900년대·통계 문구는 오탐하지 않는다."""
    from datetime import datetime
    from src.body_fetch import extract_published_date_from_html
    from src.collect import is_stale_origin_article

    # 1. meta article:published_time (2023년 보도자료)
    meta_html = (
        "<html><head>"
        '<meta property="article:published_time" content="2023-02-13T11:20:00+09:00">'
        f"</head><body><div class='article_body'><p>{SYNTHETIC_PARAGRAPH}</p></div></body></html>"
    )
    assert extract_published_date_from_html(meta_html) == datetime(2023, 2, 13)

    # 2. JSON-LD datePublished
    jsonld_html = (
        "<html><head>"
        '<script type="application/ld+json">{"@type":"NewsArticle","datePublished":"2022-11-05"}</script>'
        f"</head><body><p>{SYNTHETIC_PARAGRAPH}</p></body></html>"
    )
    assert extract_published_date_from_html(jsonld_html) == datetime(2022, 11, 5)

    # 3. 본문 명시적 입력일
    dateline_html = (
        f"<html><body><div class='article_body'><span>입력 2023.02.13 09:30</span><p>{SYNTHETIC_PARAGRAPH}</p></div></body></html>"
    )
    assert extract_published_date_from_html(dateline_html) == datetime(2023, 2, 13)

    # 4. 1900년대 역사 회고·통계 비교 문구만 있는 HTML은 None 반환
    history_html = (
        "<html><body><div class='article_body'>"
        "<p>1980년 5월과 2020년 대비 산재 통계 변화를 비교 분석한 최신 기획 기사입니다.</p>"
        "</div></body></html>"
    )
    assert extract_published_date_from_html(history_html) is None

    # 5. enrich_articles_with_body가 원문 HTML에서 추출한 작성일을 origin_published_at에 기록한다
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=meta_html, headers={"content-type": "text/html; charset=utf-8"})

    old_art = Article(
        title="김문수 위원장, MZ세대 노조 간담회",
        url="https://www.example.com/news/old-2023",
        source="구글알리미-경상남도노동",
        summary="",
    )
    enrich_articles_with_body([old_art], _client(handler))
    assert old_art.origin_published_at == datetime(2023, 2, 13)
    assert is_stale_origin_article(old_art, max_age_days=14, now=datetime(2026, 12, 19)) is True


# ── SQL·로그인 스크립트·서버 오류 및 빈 껍데기 본문 차단 ──────

def test_로그인_스크립트_SQL_PHP_JSP_오류_본문을_판별하고_IT_기술기사는_오탐하지_않는다():
    """urnews 사례 같은 로그인 JS·SQL 조각 및 PHP/JSP 오류는 차단하고, 일반 IT·보안 기사는 통과한다."""
    # 1. 실제 발생 패턴(urnews): 로그인 API 스크립트 + document.location.href + SQL SELECT 조각
    urnews_fragment = (
        '<script type="text/javascript" src="http://m.urnews.co.kr/login_api.php"></script>\n'
        '<script type="text/javascript">\n'
        "  if(userid!='' && \"token123\"!=userid){\n"
        '    document.location.href = "login_ok2.php?userid="+userid+"&login_go=%2Fdefault%2Fview.php";\n'
        "  }\n"
        "</script>\n"
        "Select * from kb_part where idx="
    )
    # HTML 파서 단계에서도 <script> 블록을 제거해 정상 본문으로 통과시키지 않는다
    assert extract_body_from_html(urnews_fragment) == ""
    # 원시 문자열 자체가 본문으로 넘어온 경우에도 코드·오류 본문으로 판정한다
    assert is_code_or_error_body(urnews_fragment) is True
    assert detect_invalid_body_reason(urnews_fragment) == CODE_OR_ERROR_BODY_REASON

    # 2. 다양한 SQL·JS·PHP·JSP·서버 오류 조각
    assert is_code_or_error_body(
        "SELECT id, title FROM news_board WHERE idx = 105093 ORDER BY idx DESC"
    ) is True
    assert is_code_or_error_body(
        "You have an error in your SQL syntax; check the manual near "
        "'INSERT INTO access_log (uid) VALUES (1)'"
    ) is True
    assert is_code_or_error_body(
        "UPDATE board_news SET hit = hit + 1 WHERE idx = 10; DELETE FROM temp_sess WHERE id = 1;"
    ) is True
    assert is_code_or_error_body(
        "function checkLogin(id) { var token = document.cookie; "
        "if(token == '') { alert('로그인이 필요합니다'); window.location.href = '/login.php'; } }"
    ) is True
    assert is_code_or_error_body(
        "alert('회원 전용 서비스입니다. 로그인 후 이용해 주세요.'); history.back(); location.href='/member/login.php';"
    ) is True
    assert is_code_or_error_body(
        "Fatal error: Uncaught Error: Call to undefined function mysqli_query() "
        "in /var/www/html/news/view.php on line 42 Stack trace: #0 /var/www/html/index.php(10): include()"
    ) is True
    assert is_code_or_error_body(
        "HTTP Status 500 – Internal Server Error java.lang.NullPointerException "
        "at org.apache.jsp.news.view_jsp._jspService(view_jsp.java:148)"
    ) is True
    assert is_code_or_error_body("502 Bad Gateway nginx/1.24.0") is True

    # 3. 일반 IT·보안·개발 기사는 단어가 1~2회 스쳐 지나가도 오탐하지 않는다
    it_sql_news = (
        "최근 국내 지역 언론사 누리집에서 SQL 인젝션 보안 취약점이 잇따라 확인됐다. "
        "보안 전문가들은 입력창에 SELECT * FROM users WHERE id=1 같은 구문을 넣어 "
        "회원 정보를 빼내는 공격에 대비해 입력값 검증을 강화해야 한다고 조언했다. "
        "관계 당국도 영세 매체를 대상으로 긴급 보안 점검을 지원할 계획이다."
    )
    assert is_code_or_error_body(it_sql_news) is False

    it_js_news = (
        "웹 표준화 기구가 자바스크립트 엔진의 브라우저 보안 정책을 강화한다. "
        "기존 웹페이지에서 쓰이던 window 접근과 alert 알림창 남용을 줄이고 "
        "function 선언 구조와 비동기 실행 효율을 개선하는 것이 핵심이다. "
        "국내 개발 업계는 공공 포털 호환성 점검이 필요하다고 밝혔다."
    )
    assert is_code_or_error_body(it_js_news) is False

    it_java_exception_news = (
        "공공기관 차세대 행정망 접속 장애의 원인이 java.lang.NullPointerException 예외 처리 누락으로 밝혀졌다. "
        "담당 부처는 장애 발생 두 시간 만에 긴급 패치를 적용해 서비스를 정상화했다. "
        "감사 부서는 배포 전 자동 검증 절차를 강화하겠다고 설명했다."
    )
    assert is_code_or_error_body(it_java_exception_news) is False


def test_KBS_빈_본문_껍데기_HTML과_메타_위젯_본문을_차단하고_정상_KBS_기사는_추출한다():
    """KBS 뉴스 빈 본문 껍데기는 추출·검증 단계 모두에서 걸러내고, 실제 본문이 있는 KBS 기사는 정상 추출한다."""
    title = "거제 조선소 노동자 작업 중 추락 사망"

    def _kbs_shell_html(inner_body_html: str) -> str:
        return (
            "<!doctype html><html><head><meta charset='utf-8'></head><body>"
            "<main id='contents'><div class='contents-layout'>"
            "<div class='contents-main'>"
            "<h2 class='blind'>기사 본문 영역</h2>"
            "<div class='view-headline view-box'>"
            f"<h4 class='headline-title'>{title}</h4>"
            "<div class='dates'><em class='input-date'>입력 2026.12.25 (21:49)</em>"
            "<em class='edit-date'>수정 2026.12.25 (22:03)</em></div></div>"
            "<div class='view-article view-box'>"
            "<div class='prev-next-links'>"
            "<a class='prev-link' href='/1'>이전 경남 전역 한파주의보</a>"
            "<a class='next-link' href='/2'>다음 공공기관 이전 재검토 촉구</a></div>"
            f"<div class='detail-body font-size' id='cont_newstext'>{inner_body_html}</div>"
            "<div class='artical-btm'>■ 제보하기 ▷ 카카오톡 : 'KBS제보' 검색, 채널 추가 "
            "▷ 전화 : 02-781-1234 ▷ 이메일 : kbs1234@kbs.co.kr "
            "▷ 유튜브, 네이버, 다음에서도 KBS뉴스를 구독해주세요!</div></div>"
            "<div id='mailHtmlContentsTop' style='display: none'>"
            f"<ul class='subjectArea_print'><li>{title} 입력 2026-12-25 21:49:19</li></ul></div>"
            "<div class='view-article-like view-box'>"
            "<h4 class='title'>이 기사가 좋으셨다면</h4>"
            "<ul class='like-btns'><li>좋아요 0</li><li>응원해요 0</li><li>후속 원해요 0</li></ul></div>"
            "<div class='view-hot-click view-box'><h4>오늘의 핫 클릭</h4>"
            "<p class='sub-title'>실시간 뜨거운 관심을 받고 있는 뉴스</p></div>"
            "</div>"
            "<div class='contents-side'>"
            "<div class='side-headline view-box'><h4>헤드라인</h4>"
            "<a href='/h1'>타 지역 헤드라인 뉴스 제목 하나</a>"
            "<a href='/h2'>타 지역 헤드라인 뉴스 제목 둘</a></div>"
            "<div class='side-most-viewed view-box'><h4>많이 본 뉴스</h4>"
            "<div>각 플랫폼에서 최근 1시간 동안 많이 본 KBS 기사를 제공합니다. "
            "준비중입니다. 준비중입니다. 준비중입니다.</div></div>"
            "</div></div></main></body></html>"
        )

    # 1. 본문 컨테이너가 비어 있는 KBS 기사 페이지 → HTML 추출 결과가 빈 문자열
    empty_kbs_html = _kbs_shell_html("<!-- 서비스 기사 -->\n\n")
    assert extract_body_from_html(empty_kbs_html) == ""

    # 2. 본문 컨테이너에 실제 기사 문장이 있는 정상 KBS 페이지 → 잡글 없이 본문만 추출
    real_kbs_html = _kbs_shell_html(
        "25일 오후 거제 한 조선소 현장에서 협력업체 소속 50대 노동자가 작업 중 추락해 병원으로 옮겨졌으나 숨졌습니다."
        "<br /><br />경찰과 고용노동부는 현장 안전 수칙 준수 여부와 정확한 사고 경위를 조사하고 있습니다."
    )
    extracted_real = extract_body_from_html(real_kbs_html)
    assert "협력업체 소속 50대 노동자" in extracted_real
    assert "제보하기" not in extracted_real
    assert "준비중입니다" not in extracted_real
    assert is_empty_shell_body(extracted_real, title=title) is False

    # 3. 다른 포털이나 Jina를 통해 600자+ 빈 껍데기 텍스트가 그대로 넘어와도 실패 판정
    raw_shell_text = (
        f"기사 본문 영역 뉴스9(창원) {title} 입력 2026.12.25 (21:49) 수정 2026.12.25 (22:03) "
        "이전 경남 전역 한파주의보…강풍 주의 공공기관 이전 재검토 촉구 다음 "
        "■ 제보하기 ▷ 카카오톡 : 'KBS제보' 검색, 채널 추가 ▷ 전화 : 02-781-1234 "
        "▷ 이메일 : kbs1234@kbs.co.kr ▷ 유튜브, 네이버, 다음에서도 KBS뉴스를 구독해주세요! "
        f"{title} 입력 2026-12-25 21:49:19 수정 2026-12-25 22:03:34 뉴스9(창원) "
        "이 기사가 좋으셨다면 좋아요 0 응원해요 0 후속 원해요 0 창원-주요뉴스 더보기 "
        "오늘의 핫 클릭 실시간 뜨거운 관심을 받고 있는 뉴스 헤드라인 "
        "수도권 눈 예보 제설 비상근무 암 사망률 최저 수준 "
        "많이 본 뉴스 각 플랫폼에서 최근 1시간 동안 많이 본 KBS 기사를 제공합니다. "
        "준비중입니다. 준비중입니다. 준비중입니다."
    )
    assert is_empty_shell_body(raw_shell_text, title=title) is True
    assert detect_invalid_body_reason(raw_shell_text, title=title) == EMPTY_SHELL_BODY_REASON

    # 4. 삭제·회원전용 안내 페이지는 차단하고, 정상 기사 본문+하단 제보 문구는 허용
    assert is_empty_shell_body(
        "삭제되었거나 존재하지 않는 기사입니다. 많이 본 뉴스 실시간 주요뉴스",
        title="삭제된 기사",
    ) is True
    normal_with_footer = (
        f"{SYNTHETIC_PARAGRAPH} "
        "■ 제보하기 ▷ 카카오톡 : 'KBS제보' 검색, 채널 추가 ▷ 전화 : 02-781-1234 "
        "▷ 유튜브, 네이버, 다음에서도 KBS뉴스를 구독해주세요!"
    )
    assert is_empty_shell_body(normal_with_footer, title="정상 기사 제목") is False


def test_직접읽기_코드오류_및_빈껍데기시_Jina_보조시도후_실패하면_회로차단없이_미리보기를_보존한다(monkeypatch):
    """직접 읽기가 코드·오류/빈 껍데기이면 Jina 보조를 시도하고, Jina도 동일하면 실패 처리하되 Jina 회로 차단기는 열지 않는다."""
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    # 1. 직접 읽기 SQL/로그인 스크립트(div 안에 감싸진 형태) → Jina 보조가 정상 본문을 반환하면 성공
    sql_wrapped_html = (
        "<html><body><div class='article_body'>"
        "if(userid!='') { document.location.href = 'login_ok2.php?userid='+userid; } "
        "Select * from kb_part where idx=105093 and status='Y' order by idx desc"
        "</div></body></html>"
    )
    jina_ok_md = f"Title: 정상 복구 기사\nMarkdown Content:\n{SYNTHETIC_PARAGRAPH}\n"
    calls_1: list[str] = []

    def handler_jina_recovers(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        calls_1.append(url)
        if url.startswith(JINA_BASE_URL):
            return httpx.Response(200, text=jina_ok_md)
        return httpx.Response(200, text=sql_wrapped_html, headers={"content-type": "text/html; charset=utf-8"})

    art_recover = _article("지역신문", 1, domain="www.urnews.co.kr")
    stats_1 = enrich_articles_with_body([art_recover], _client(handler_jina_recovers))

    assert len(calls_1) == 2
    assert calls_1[1].startswith(JINA_BASE_URL)
    assert stats_1.succeeded == 1
    assert stats_1.direct_failed == 1
    assert stats_1.jina_succeeded == 1
    assert "합성 테스트 문장입니다." in art_recover.summary

    # 2. 직접 읽기와 Jina 보조가 모두 코드·오류/빈 껍데기이면 최종 실패 + 기존 미리보기 보존 + Jina 회로 차단기 미작동
    shell_jina_md = (
        "Title: 거제 조선소 노동자 작업 중 추락 사망\n"
        "URL Source: https://news.kbs.co.kr/news/view.do?ncd=8748636\n"
        "Markdown Content:\n"
        "기사 본문 영역 뉴스9(창원) 거제 조선소 노동자 작업 중 추락 사망 "
        "입력 2026.12.25 (21:49) 수정 2026.12.25 (22:03)\n"
        "■ 제보하기 ▷ 카카오톡 : 'KBS제보' 검색, 채널 추가 ▷ 전화 : 02-781-1234 "
        "▷ 유튜브, 네이버, 다음에서도 KBS뉴스를 구독해주세요!\n"
        "이 기사가 좋으셨다면 좋아요 0 응원해요 0 후속 원해요 0\n"
        "많이 본 뉴스 각 플랫폼에서 최근 1시간 동안 많이 본 KBS 기사를 제공합니다. "
        "준비중입니다. 준비중입니다. 준비중입니다.\n"
    )
    shell_html = f"<html><body><div class='article_body'>{shell_jina_md}</div></body></html>"

    def handler_both_invalid(req: httpx.Request) -> httpx.Response:
        if str(req.url).startswith(JINA_BASE_URL):
            return httpx.Response(200, text=shell_jina_md)
        return httpx.Response(200, text=shell_html, headers={"content-type": "text/html; charset=utf-8"})

    client_invalid = _client(handler_both_invalid)
    # fetch_body_via_jina 단독 호출도 빈 껍데기 본문으로 실패 반환
    j_body, j_status, j_reason = fetch_body_via_jina(
        "https://news.kbs.co.kr/news/view.do?ncd=8748636", client_invalid
    )
    assert j_body == ""
    assert j_status == "error"
    assert j_reason == EMPTY_SHELL_BODY_REASON

    # 연속 6건이 대상 사이트 빈 껍데기여도 Jina 회로 차단기는 열리지 않는다
    original_preview = "거제 조선소 노동자 추락 사고 속보..."
    articles = [
        Article(
            title="거제 조선소 노동자 작업 중 추락 사망",
            url=f"https://news.kbs.co.kr/news/view.do?ncd=874863{i}",
            source="구글알리미-경남노동",
            summary=original_preview,
        )
        for i in range(6)
    ]
    stats_2 = enrich_articles_with_body(articles, client_invalid, min_summary_length=400)
    assert stats_2.attempted == 6
    assert stats_2.failed == 6
    assert stats_2.direct_failed == 6
    assert stats_2.jina_failed == 6
    assert stats_2.circuit_opened is False
    assert stats_2.reasons[EMPTY_SHELL_BODY_REASON] == 6
    assert all(a.summary == original_preview for a in articles)


def test_본문_오류_및_빈껍데기_실패시_묶음_대표교체와_단독기사_발송제외가_연동된다(monkeypatch):
    """Step 5-b 파이프라인에서 KBS 빈 껍데기는 묶음 내 정상 기사로 교체되고, urnews 오류 단독 기사는 제외된다."""
    from src.section_builder import (
        ArticleGroup,
        Section,
        filter_unusable_groups,
        replace_failed_primary_articles,
    )

    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)

    urnews_raw = (
        '<script type="text/javascript" src="http://m.urnews.co.kr/login_api.php"></script>'
        '<script type="text/javascript">if(userid!=""){document.location.href="login_ok2.php?userid="+userid;}</script>'
        "Select * from kb_part where idx="
    )
    kbs_empty_html = (
        "<html><body><main id='contents'>"
        "<div class='detail-body' id='cont_newstext'></div>"
        "<div class='artical-btm'>■ 제보하기 ▷ 카카오톡 : 'KBS제보' 검색, 채널 추가 "
        "▷ 유튜브, 네이버, 다음에서도 KBS뉴스를 구독해주세요!</div>"
        "<div class='side-most-viewed'>많이 본 뉴스 준비중입니다. 준비중입니다.</div>"
        "</main></body></html>"
    )

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.startswith(JINA_BASE_URL):
            return httpx.Response(401, text="blocked")
        if "urnews.co.kr" in url:
            return httpx.Response(200, text=urnews_raw, headers={"content-type": "text/html; charset=utf-8"})
        if "news.kbs.co.kr" in url:
            return httpx.Response(200, text=kbs_empty_html, headers={"content-type": "text/html; charset=utf-8"})
        return httpx.Response(
            200,
            text=_html_page(f"<div class='article_body'><p>{SYNTHETIC_PARAGRAPH}</p></div>"),
            headers={"content-type": "text/html; charset=utf-8"},
        )

    client = _client(handler)

    # 사례 1: KBS 빈 껍데기 대표 기사 + 같은 사건 정상 본문 관련 기사 묶음
    kbs_primary = Article(
        title="거제 조선소 노동자 작업 중 추락 사망",
        url="https://news.kbs.co.kr/news/view.do?ncd=8748636",
        source="구글알리미-경남노동",
        summary="거제 조선소 노동자 작업 중 추락 사망...",
        category="labor",
        importance=5,
        scope="gyeongnam",
    )
    good_related = Article(
        title="거제 조선소서 하청 노동자 추락 숨져…노동부 조사 착수",
        url="https://www.idomin.com/news/articleView.html?idxno=999001",
        source="경남도민일보",
        summary=SYNTHETIC_PARAGRAPH,
        category="labor",
        importance=4,
        scope="gyeongnam",
    )

    # 사례 2: urnews 로그인/SQL 오류 단독 비신뢰 구글알리미 기사
    urnews_solo = Article(
        title="경남도의원 의정활동 보고",
        url="http://www.urnews.co.kr/default/index_view_page.php?idx=105093",
        source="구글알리미-경남도의회",
        summary="경남도의원 의정활동 보고...",
        category="regional_politics",
        importance=4,
        scope="gyeongnam",
    )

    group_kbs = ArticleGroup(primary=kbs_primary, related=[good_related])
    group_urnews = ArticleGroup(primary=urnews_solo, related=[])
    sections = [
        Section(
            number=1,
            emoji="💼",
            name="노동·파업·산재",
            groups=[group_kbs],
            articles=[kbs_primary, good_related],
        ),
        Section(
            number=6,
            emoji="🗳",
            name="경남 지역 정치·선거",
            groups=[group_urnews],
            articles=[urnews_solo],
        ),
    ]

    enrich_fn = lambda cands: enrich_primary_articles_for_summary(cands, client=client)
    enrich_fn([g.primary for s in sections for g in s.groups])

    # 둘 다 본문 보완 실패로 원문을 덮어쓰지 않음
    assert kbs_primary.body_fetched is False
    assert urnews_solo.body_fetched is False
    assert "Select * from" not in urnews_solo.summary
    assert "제보하기" not in kbs_primary.summary

    # 묶음 내 정상 기사로 대표 교체
    replaced = replace_failed_primary_articles(sections, enrich_fn=enrich_fn)
    assert replaced == 1
    assert group_kbs.primary is good_related

    # 단독 본문 실패 비신뢰 구글 기사(urnews)는 발송 제외
    updated_sections, dropped = filter_unusable_groups(sections, trusted_sources={"경남도민일보"})
    assert len(updated_sections) == 1
    assert updated_sections[0].groups[0].primary is good_related
    assert urnews_solo in dropped


def test_KBS_2026_04_03_원문_작성일_추출_및_14일_기준_차단():
    """2026-12-28 실사례: KBS JSON-LD(datePublished)·본문 입력일·Jina 보조에서 2026-04-03을 정확히 추출하고 차단한다."""
    from datetime import datetime
    from src.body_fetch import extract_published_date_from_html
    from src.collect import is_stale_origin_article
    from src.scrape import enrich_primary_articles_for_summary

    now = datetime(2026, 12, 28, 7, 0, 0)
    kbs_body = (
        "창원시가 시내버스 준공영제를 시행한 지 5년이 지났지만 재정 지원 예산은 매년 늘어나고 "
        "노사 갈등에 따른 파업도 반복되고 있어 근본적인 대안 마련이 필요하다는 지적이 나오고 있다. " * 3
    )

    # 1. KBS JSON-LD datePublished: "2026-04-03 19:43:22" (정상 JSON-LD 및 깨진 따옴표 포함 비정형 JSON-LD)
    kbs_jsonld_html = (
        "<html><head>"
        '<script type="application/ld+json">'
        '{"@type":"NewsArticle","headline":"\'창원 준공영제 5년\'…\\"예산 늘고 파업 반복\\" 대안은?",'
        '"datePublished":"2026-04-03 19:43:22"}'
        "</script>"
        f"</head><body><div class='detail-body'><p>{kbs_body}</p></div></body></html>"
    )
    assert extract_published_date_from_html(kbs_jsonld_html) == datetime(2026, 4, 3)

    malformed_jsonld_html = (
        "<html><head>"
        '<script type="application/ld+json">'
        '{"@type":"NewsArticle","headline":"\'창원 준공영제 5년\'…"예산 늘고 파업 반복" 대안은?",\n'
        '"datePublished": "2026-04-03 19:43:22"}'
        "</script>"
        f"</head><body><div class='detail-body'><p>{kbs_body}</p></div></body></html>"
    )
    assert extract_published_date_from_html(malformed_jsonld_html) == datetime(2026, 4, 3)

    # 2. 큰 <head>/<script>/<nav> 뒤에 본문 '입력 2026.04.03'이 위치한 KBS HTML에서도 정확히 추출한다
    kbs_dateline_html = (
        "<html><head>"
        f"<style>{'.nav{color:black;}' * 60}</style>"
        f"<script>{'var kbsConfig = true;' * 60}</script>"
        "</head><body>"
        f"<nav>{'정치 사회 경제 국제 지역 ' * 50}</nav>"
        "<div class='detail-header'><h1>'창원 준공영제 5년'…“예산 늘고 파업 반복” 대안은?</h1>"
        "<em class='date'>입력 2026.04.03 (19:43)</em>"
        "<em class='date'>수정 2026.12.27 (21:15)</em></div>"
        f"<div class='detail-body'><p>{kbs_body}</p></div></body></html>"
    )
    assert extract_published_date_from_html(kbs_dateline_html) == datetime(2026, 4, 3)

    # 3. 역사 회고("1979년 부마항쟁")·통계 비교("2023년 대비") 언급만 있는 최근 기사 HTML은 None 반환
    history_html = (
        "<html><body><div class='detail-body'>"
        "<p>1979년 부마항쟁 이후 이어진 창원 시민운동은 2023년 대비 청년 참여가 크게 늘었다.</p>"
        "</div></body></html>"
    )
    assert extract_published_date_from_html(history_html) is None

    # 4. Step 5-b enrich_primary_articles_for_summary로 구글알리미 KBS 기사 보완 시 origin_published_at 기록 및 차단
    kbs_url = "https://news.kbs.co.kr/news/pc/view/view.do?ncd=8526579"
    google_alert_kbs = Article(
        title="'창원 준공영제 5년'…“예산 늘고 파업 반복” 대안은? - KBS 뉴스",
        url=f"https://www.google.com/url?rct=j&sa=t&url={kbs_url}",
        source="구글알리미-창원",
        summary="창원 준공영제 5년 예산 늘고 파업 반복 대안은...",
        published_at=datetime(2026, 12, 27, 21, 15, 33),
    )

    def direct_handler(req: httpx.Request) -> httpx.Response:
        assert "news.kbs.co.kr" in str(req.url)
        return httpx.Response(200, text=kbs_jsonld_html, headers={"content-type": "text/html; charset=utf-8"})

    enrich_primary_articles_for_summary([google_alert_kbs], client=_client(direct_handler))
    assert google_alert_kbs.body_fetched is True
    assert google_alert_kbs.origin_published_at == datetime(2026, 4, 3)
    assert (
        is_stale_origin_article(
            google_alert_kbs,
            max_age_days=14,
            now=now,
            trusted_sources={"경남신문", "경남도민일보"},
        )
        is True
    )

    # 5. 직접 읽기 실패 후 Jina 보조로 본문을 가져와도 Published Time / 입력일에서 origin_published_at을 추출한다
    google_alert_jina = Article(
        title="'창원 준공영제 5년'…“예산 늘고 파업 반복” 대안은? - KBS 뉴스",
        url=f"https://www.google.com/url?rct=j&sa=t&url={kbs_url}",
        source="구글알리미-창원",
        summary="창원 준공영제 5년 짧은 미리보기...",
        published_at=datetime(2026, 12, 27, 21, 15, 33),
    )
    jina_markdown = (
        "Title: '창원 준공영제 5년'…“예산 늘고 파업 반복” 대안은?\n"
        "URL Source: https://news.kbs.co.kr/news/pc/view/view.do?ncd=8526579\n"
        "Published Time: 2026-04-03 19:43:22\n"
        "Markdown Content:\n"
        "입력 2026.04.03 (19:43)\n\n"
        f"{kbs_body}\n"
    )

    def jina_fallback_handler(req: httpx.Request) -> httpx.Response:
        if "r.jina.ai" in str(req.url):
            return httpx.Response(200, text=jina_markdown, headers={"content-type": "text/plain; charset=utf-8"})
        return httpx.Response(503, text="Service Unavailable", headers={"content-type": "text/html"})

    enrich_primary_articles_for_summary([google_alert_jina], client=_client(jina_fallback_handler))
    assert google_alert_jina.body_fetched is True
    assert google_alert_jina.origin_published_at == datetime(2026, 4, 3)
    assert is_stale_origin_article(google_alert_jina, max_age_days=14, now=now) is True
