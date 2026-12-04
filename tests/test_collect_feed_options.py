"""
collect.py 피드별 선택 설정 테스트

유튜브 공식 RSS(KBS경남·MBC경남)와 구글 뉴스 검색 RSS(경남도 보도자료)를 쓰려고
feeds.yaml에 넣을 수 있게 한 세 가지 설정을 확인한다. 실제 네트워크 접속은 하지 않는다.

- title_remove_pattern: 제목에서 지울 꼬리 (예: " / KBS 2026.11.27.")
- skip_title_pattern: 이 패턴이 제목에 있으면 기사에서 뺀다 (예: 통째 뉴스 방송본)
- use_summary: false 면 피드의 설명문을 요약으로 쓰지 않는다 (유튜브 구독 안내문 방지)
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import yaml

from src.collect import FEEDS_PATH, collect_from_feed

NOW = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S +0000")


def _rss(items: list[tuple[str, str]]) -> bytes:
    """(제목, 설명) 목록으로 최근 날짜의 샘플 RSS를 만든다"""
    body = "".join(
        f"<item><title>{t}</title><link>https://example.com/{i}</link>"
        f"<description>{d}</description><pubDate>{NOW}</pubDate></item>"
        for i, (t, d) in enumerate(items)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
        f"<title>t</title>{body}</channel></rss>"
    ).encode()


def _collect(feed_config: dict, content: bytes):
    """가짜 client로 collect_from_feed 실행"""
    client = MagicMock()
    client.get.return_value = MagicMock(content=content)
    return collect_from_feed(feed_config, client=client)


def test_without_options_keeps_title_and_summary():
    """설정이 없으면 예전과 똑같이 동작한다"""
    content = _rss([("기사 제목 / KBS 2026.11.27.", "설명문")])
    articles = _collect({"name": "샘플", "url": "https://example.com/rss"}, content)
    assert len(articles) == 1
    assert articles[0].title == "기사 제목 / KBS 2026.11.27."
    assert articles[0].summary == "설명문"


def test_title_remove_pattern_strips_suffix():
    """제목 꼬리 지우기"""
    content = _rss([("제적 도서 대부분 폐기…다시 읽을 방법은? / KBS 2026.11.27.", "")])
    feed = {
        "name": "KBS경남",
        "url": "https://example.com/rss",
        "title_remove_pattern": r"\s*/\s*KBS\s*\d{4}\.\d{2}\.\d{2}\.?\s*$",
    }
    articles = _collect(feed, content)
    assert articles[0].title == "제적 도서 대부분 폐기…다시 읽을 방법은?"


def test_skip_title_pattern_drops_matching_entries():
    """통째 방송본 같은 항목은 빼고 나머지만 남긴다"""
    content = _rss([
        ("2026.11.28 (토) | 뉴스9", ""),
        ("딥페이크·관권선거 12명 무더기 ‘송치’", ""),
    ])
    feed = {
        "name": "KBS경남",
        "url": "https://example.com/rss",
        "skip_title_pattern": r"\|\s*뉴스",
    }
    articles = _collect(feed, content)
    assert [a.title for a in articles] == ["딥페이크·관권선거 12명 무더기 ‘송치’"]


def test_title_that_becomes_empty_is_skipped():
    """꼬리를 지웠더니 제목이 비면 뺀다"""
    content = _rss([(" / KBS 2026.11.27.", "")])
    feed = {
        "name": "KBS경남",
        "url": "https://example.com/rss",
        "title_remove_pattern": r"\s*/\s*KBS\s*\d{4}\.\d{2}\.\d{2}\.?\s*$",
    }
    assert _collect(feed, content) == []


def test_use_summary_false_drops_description():
    """use_summary: false 면 설명문(구독 안내문 등)을 요약으로 쓰지 않는다"""
    content = _rss([("경남지사 선거 의혹 12명 송치", "[ MBC경남 NEWS 구독하기 ]")])
    feed = {"name": "MBC경남", "url": "https://example.com/rss", "use_summary": False}
    articles = _collect(feed, content)
    assert articles[0].summary == ""


def test_real_feeds_yaml_patterns_work():
    """실제 feeds.yaml에 적힌 KBS경남·MBC경남·구글뉴스 패턴이 의도대로 걸러내는지"""
    with open(FEEDS_PATH, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    feeds = {
        feed["name"]: feed
        for group in config.values() if isinstance(group, list)
        for feed in group
    }

    kbs = _collect(feeds["KBS경남"], _rss([
        ("2026.11.28 (토) | 뉴스9", ""),
        ("‘바다가 미래’…해양수도권 새로운 성장의 길 / KBS 2026.11.27.", ""),
    ]))
    assert [a.title for a in kbs] == ["‘바다가 미래’…해양수도권 새로운 성장의 길"]
    assert kbs[0].summary == ""

    mbc = _collect(feeds["MBC경남"], _rss([
        ("뉴스데스크 경남 1129 Full ver | 멸종위기종 '보금자리' 덮친 위기", ""),
        ("[뉴스포착] 관중석 덮친 ‘불꽃비’…미얀마 열기구 축제서 대피 소동", ""),
        ("[뉴스 포착] 규모 5.0 강진에 착륙 중단", ""),
        ("[뉴스G] 버스 안에서 70대 멱살 잡은 10대들", ""),
        ("이번 주 PICKㅣ강원도 간 김에 주문진시장까지...", ""),
        ("통영 서호시장 노점상 112명, 수해 재난 지원(2026.11.27/뉴스데스크/MBC경남)", ""),
        ("도의회 '경남·부산은행 합병 추진 중단' 건의안 채택 (2026.12.3/뉴스데스크/MBC경남)", ""),
        ("더불어민주당 2027 예산안 기자회견ㅣ2026년 12월 3일 MBC경남", ""),
        ("경상남도의회 정례회 제4차 경제환경위원회ㅣ26년 12월 1일 MBC경남", ""),
        ("창원특례시의회 문화환경도시위원회 회의 | 2026년 12월 1일 MBC경남", ""),
        ("경남지사 선거 의혹 12명 송치·박완수 불송치", ""),
    ]))
    assert [a.title for a in mbc] == [
        "통영 서호시장 노점상 112명, 수해 재난 지원",
        "도의회 '경남·부산은행 합병 추진 중단' 건의안 채택",
        "더불어민주당 2027 예산안 기자회견",
        "경상남도의회 정례회 제4차 경제환경위원회",
        "창원특례시의회 문화환경도시위원회 회의",
        "경남지사 선거 의혹 12명 송치·박완수 불송치",
    ]

    gn = _collect(feeds["구글뉴스-경남도"], _rss([
        ("경남도 시설원예 ‘A등급’ 국비 46억원 확보 전망 - 경남도민신문", "설명"),
    ]))
    assert gn[0].title == "경남도 시설원예 ‘A등급’ 국비 46억원 확보 전망"
