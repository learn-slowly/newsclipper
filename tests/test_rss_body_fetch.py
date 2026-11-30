"""
RSS 매체 본문 가져오기 (feeds.yaml의 fetch_body 스위치) 테스트

한겨레처럼 RSS 소개글이 사진뿐이라 제목만 들어오는 매체를 위해,
소개글이 빈 기사 중 제목에 사전 필터 키워드가 있는 것만 본문 앞부분을 가져온다.
가져온 본문은 분류·요약에만 쓰고 DB에는 남기지 않는다 (저작권).
실제 네트워크 접속은 하지 않는다.
"""

import asyncio
import sqlite3
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import httpx
import yaml

import src.main as main_module
from src.collect import FEEDS_PATH, Article, collect_from_feed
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


def test_실제_설정은_한겨레만_켜져_있다():
    with open(FEEDS_PATH, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    on = [
        feed["name"]
        for feeds in config.values() if isinstance(feeds, list)
        for feed in feeds if feed.get("fetch_body")
    ]
    assert on == ["한겨레"]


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

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, text=JINA_BODY)

    stats = enrich_rss_articles_with_body([article], KEYWORDS, _client(handler))

    assert len(calls) == 1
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
