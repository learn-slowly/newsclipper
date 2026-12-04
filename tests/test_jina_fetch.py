"""Jina Reader 본문 가져오기 — 실패 이유 기록·대량 실패 알림 테스트

2026-11-29: Daily Briefing 실행(2026-11-28 23:00 UTC)에서 본문 가져오기가 198건 전부
실패했는데 로그에 이유가 없어 원인을 알 수 없었던 문제 대응. 실제 네트워크 호출은 하지 않는다.
"""

import httpx
from loguru import logger

from src import scrape
from src.collect import Article
from src.scrape import (
    JinaFetchStats,
    build_jina_failure_alert,
    enrich_articles_with_body,
    fetch_body_via_jina,
    load_jina_alert_config,
)


def _client(handler) -> httpx.Client:
    """가짜 응답을 돌려주는 httpx 클라이언트"""
    return httpx.Client(transport=httpx.MockTransport(handler))


def _article(source: str, n: int, path: str = "ok") -> Article:
    return Article(
        title=f"{source} 기사 {n}",
        url=f"https://example.com/{path}/{n}",
        source=source,
    )


def test_성공하면_본문과_ok():
    body = "Title: x\nMarkdown Content:\n" + "가" * 100
    client = _client(lambda req: httpx.Response(200, text=body))
    text, status, reason = fetch_body_via_jina("https://example.com/a", client)
    assert status == "ok"
    assert reason == ""
    assert text == "가" * 100


def test_HTTP_오류는_응답코드와_안내문을_이유로_남긴다():
    client = _client(
        lambda req: httpx.Response(451, text='{"code":451,\n "message":"blocked"}')
    )
    text, status, reason = fetch_body_via_jina("https://example.com/a", client)
    assert text == ""
    assert status == "error"
    assert reason.startswith("HTTP 451")
    assert "blocked" in reason
    assert "\n" not in reason


def test_429는_rate_limit으로_구분():
    client = _client(lambda req: httpx.Response(429, text="too many"))
    _, status, reason = fetch_body_via_jina("https://example.com/a", client)
    assert status == "rate_limit"
    assert reason.startswith("HTTP 429")


def test_시간초과는_시간초과로_남긴다():
    def handler(req):
        raise httpx.ReadTimeout("timeout", request=req)

    _, status, reason = fetch_body_via_jina("https://example.com/a", _client(handler))
    assert status == "error"
    assert reason.startswith("시간초과")


def test_연결_실패는_오류_종류를_남긴다():
    def handler(req):
        raise httpx.ConnectError("refused", request=req)

    _, status, reason = fetch_body_via_jina("https://example.com/a", _client(handler))
    assert status == "error"
    assert reason == "연결 오류(ConnectError)"


def test_집계와_로그에_실패_이유가_남는다(monkeypatch):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(scrape, "DIRECT_FETCH_SLEEP", 0)
    ok_html = "<html><body><article><p>" + "나" * 100 + "</p></article></body></html>"

    def handler(req):
        if "/bad/" in str(req.url):
            return httpx.Response(403, text="forbidden")
        return httpx.Response(
            200,
            text=ok_html,
            headers={"content-type": "text/html; charset=utf-8"},
        )

    articles = [_article("프레시안", i, "bad") for i in range(3)] + [_article("KNN", 0)]
    messages: list[str] = []
    sink_id = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        stats = enrich_articles_with_body(articles, _client(handler))
    finally:
        logger.remove(sink_id)

    assert stats.attempted == 4
    assert stats.failed == 3
    assert stats.succeeded == 1
    assert stats.reasons["HTTP 403"] == 3
    assert stats.failed_by_source["프레시안"] == 3
    assert any("이유: HTTP 403" in m for m in messages)
    assert articles[3].summary.startswith("나")


def test_요약문_있거나_유튜브면_시도에_세지_않는다(monkeypatch):
    monkeypatch.setattr(scrape, "JINA_RATE_LIMIT_SLEEP", 0)
    has_summary = _article("창원시청", 0)
    has_summary.summary = "다" * 100
    youtube = _article("KBS경남", 0)
    youtube.url = "https://www.youtube.com/watch?v=abc"

    def handler(req):
        raise AssertionError("호출되면 안 됨")

    stats = enrich_articles_with_body([has_summary, youtube], _client(handler))
    assert stats.attempted == 0


def test_절반_이상_실패하면_알림_문구를_만든다():
    stats = JinaFetchStats(attempted=200, succeeded=2, failed=198)
    stats.reasons.update({"HTTP 451": 190, "시간초과(15초)": 8})
    stats.failed_by_source.update({"프레시안": 60, "경남신문": 60})
    alert = build_jina_failure_alert(stats, failure_ratio=0.5, min_attempts=10)
    assert alert is not None
    assert "198" in alert
    assert "HTTP 451 190건" in alert
    assert "프레시안 60건" in alert


def test_실패가_기준_미만이면_알림_없음():
    stats = JinaFetchStats(attempted=200, succeeded=165, failed=35)
    assert build_jina_failure_alert(stats, failure_ratio=0.5, min_attempts=10) is None


def test_시도가_적으면_전부_실패해도_알림_없음():
    stats = JinaFetchStats(attempted=3, succeeded=0, failed=3)
    assert build_jina_failure_alert(stats, failure_ratio=0.5, min_attempts=10) is None


def test_알림_기준은_설정_파일에서_읽는다(tmp_path):
    cfg = tmp_path / "scrape.yaml"
    cfg.write_text(
        "jina_alert:\n  failure_ratio: 0.7\n  min_attempts: 5\nsources: []\n",
        encoding="utf-8",
    )
    assert load_jina_alert_config(cfg) == (0.7, 5)


def test_설정이_없으면_기본값(tmp_path):
    cfg = tmp_path / "scrape.yaml"
    cfg.write_text("sources: []\n", encoding="utf-8")
    assert load_jina_alert_config(cfg) == (
        scrape.DEFAULT_JINA_ALERT_FAILURE_RATIO,
        scrape.DEFAULT_JINA_ALERT_MIN_ATTEMPTS,
    )


def test_실제_설정_파일의_기준값():
    ratio, min_attempts = load_jina_alert_config()
    assert ratio == 0.5
    assert min_attempts == 10
