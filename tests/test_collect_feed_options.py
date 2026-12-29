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

import httpx
from loguru import logger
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
    assert feeds["KBS경남"].get("use_summary", True) is True
    assert feeds["MBC경남"].get("use_summary") is False


def test_kbs_youtube_atom_extracts_broadcast_script_and_strips_boilerplate():
    """KBS경남 유튜브 Atom RSS에서 [앵커]·[리포트] 원고는 추출하고 안내문만 있는 항목은 비운다"""
    with open(FEEDS_PATH, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    kbs_feed = next(
        feed
        for group in config.values() if isinstance(group, list)
        for feed in group
        if feed.get("name") == "KBS경남"
    )

    iso_now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    long_script = (
        "[앵커]\n\n"
        "BNK금융지주가 경남은행과 부산은행의 합병 가능성을 공식적으로 검토하기로 했습니다.\n\n"
        "[리포트]\n\n"
        + ("경남 노동계와 지역 정치권이 독립경영 보장을 요구하며 반발하고 있습니다. " * 15)
        + "\n\n촬영기자:박종권/영상편집:김태훈\n"
        "Copyright ⓒ KBS. All rights reserved. 무단 전재, 재배포 및 이용(AI 학습 포함) 금지\n\n"
        "#경남은행 #BNK금융지주 #합병"
    )
    boilerplate_only = (
        "☞ KBS창원 홈페이지 : http://changwon.kbs.co.kr\n"
        "☞ [KBS뉴스 경남] 공식 유튜브 : http://bit.ly/2MEkvUe\n"
        "☞ [KBS뉴스 경남] 공식 페이스북 : http://bit.ly/2ojnO4u\n\n"
        "#KBS창원\u200b\u200b #KBS뉴스9 #경남뉴스"
    )

    atom_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
  <title>KBS뉴스 경남</title>
  <entry>
    <title>BNK “경남-부산은행 합병 검토”…“지역 금융 흔들” / KBS 2026.12.03.</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=0EZblgogbCc"/>
    <published>{iso_now}</published>
    <media:group>
      <media:description>{long_script}</media:description>
    </media:group>
  </entry>
  <entry>
    <title>2026.12.04 (금) | 경남도의회 합병 반대 건의안 송부</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=9Ez1iKw1OHM"/>
    <published>{iso_now}</published>
    <media:group>
      <media:description>{boilerplate_only}</media:description>
    </media:group>
  </entry>
</feed>""".encode("utf-8")

    articles = _collect(kbs_feed, atom_xml)
    assert len(articles) == 2

    # 방송 원고가 있는 항목: [앵커]·[리포트] 원고 추출 + 500자 제한 준수 + 저작권·해시태그 제거
    script_art = articles[0]
    assert script_art.title == "BNK “경남-부산은행 합병 검토”…“지역 금융 흔들”"
    assert "[앵커]" in script_art.summary
    assert "[리포트]" in script_art.summary
    assert "Copyright" not in script_art.summary
    assert "#경남은행" not in script_art.summary
    assert 80 <= len(script_art.summary) <= 500

    # ☞ 홈페이지 안내문 + 해시태그만 있는 항목: 빈 문자열로 정리
    promo_art = articles[1]
    assert promo_art.summary == ""


def test_collect_from_feed_retries_once_on_429_and_5xx_then_succeeds():
    """HTTP 429·5xx 일시 오류 시 WARNING 로그를 남기고 1회 재시도해 성공하면 정상 수집한다."""
    ok_resp = MagicMock(status_code=200, content=_rss([("경남도 보도자료", "정상 내용")]))
    feed = {"name": "구글뉴스-경남도", "url": "https://news.google.com/rss/search?q=test"}

    for transient_status in (429, 503):
        err_resp = MagicMock(status_code=transient_status, content=b"Service Unavailable")
        client = MagicMock()
        client.get.side_effect = [err_resp, ok_resp]

        warnings: list[str] = []
        sink_id = logger.add(warnings.append, level="WARNING")
        try:
            articles = collect_from_feed(feed, client=client, retry_delay=0)
        finally:
            logger.remove(sink_id)

        assert client.get.call_count == 2
        assert [a.title for a in articles] == ["경남도 보도자료"]
        assert any("구글뉴스-경남도" in msg and str(transient_status) in msg for msg in warnings)


def test_collect_from_feed_warns_on_4xx_without_retry_and_on_persistent_5xx():
    """HTTP 404 등 비재시도 4xx는 재시도 없이, 5xx 연속 실패는 1회 재시도 후 WARNING을 남기고 빈 목록을 반환한다."""
    feed = {"name": "구글뉴스-경남도", "url": "https://news.google.com/rss/search?q=test"}

    # 404: 재시도 없이 즉시 WARNING
    client_404 = MagicMock()
    client_404.get.return_value = MagicMock(status_code=404, content=b"Not Found")
    warnings_404: list[str] = []
    sink_id = logger.add(warnings_404.append, level="WARNING")
    try:
        res_404 = collect_from_feed(feed, client=client_404, retry_delay=0)
    finally:
        logger.remove(sink_id)

    assert res_404 == []
    assert client_404.get.call_count == 1
    assert any("구글뉴스-경남도" in msg and "404" in msg for msg in warnings_404)

    # 500 연속: 1회 재시도(총 2회 호출) 후 WARNING
    client_500 = MagicMock()
    client_500.get.return_value = MagicMock(status_code=500, content=b"Internal Server Error")
    warnings_500: list[str] = []
    sink_id = logger.add(warnings_500.append, level="WARNING")
    try:
        res_500 = collect_from_feed(feed, client=client_500, retry_delay=0)
    finally:
        logger.remove(sink_id)

    assert res_500 == []
    assert client_500.get.call_count == 2
    assert any("구글뉴스-경남도" in msg and "500" in msg for msg in warnings_500)


def test_collect_from_feed_retries_once_on_network_or_timeout_error():
    """타임아웃·네트워크 오류 시 1회 재시도하고, 연속 실패 시 매체명·원인을 WARNING으로 남긴다."""
    feed = {"name": "구글뉴스-경남도", "url": "https://news.google.com/rss/search?q=test"}
    ok_resp = MagicMock(status_code=200, content=_rss([("재시도 성공 기사", "요약")]))

    # 1차 타임아웃 → 2차 성공
    client_recover = MagicMock()
    client_recover.get.side_effect = [httpx.ReadTimeout("read timed out"), ok_resp]
    warnings_recover: list[str] = []
    sink_id = logger.add(warnings_recover.append, level="WARNING")
    try:
        articles = collect_from_feed(feed, client=client_recover, retry_delay=0)
    finally:
        logger.remove(sink_id)

    assert client_recover.get.call_count == 2
    assert [a.title for a in articles] == ["재시도 성공 기사"]
    assert any("구글뉴스-경남도" in msg and "read timed out" in msg for msg in warnings_recover)

    # 2회 연속 연결 오류 → WARNING + 빈 목록
    client_fail = MagicMock()
    client_fail.get.side_effect = [
        httpx.ConnectError("connection reset"),
        httpx.ConnectError("connection reset"),
    ]
    warnings_fail: list[str] = []
    sink_id = logger.add(warnings_fail.append, level="WARNING")
    try:
        articles_fail = collect_from_feed(feed, client=client_fail, retry_delay=0)
    finally:
        logger.remove(sink_id)

    assert client_fail.get.call_count == 2
    assert articles_fail == []
    assert any("구글뉴스-경남도" in msg and "connection reset" in msg for msg in warnings_fail)


def test_collect_from_feed_warns_on_bozo_with_zero_entries():
    """HTTP 200이어도 깨진 XML/HTML(feed.bozo=True)이나 비피드 HTML로 entries가 0건이면 WARNING 로그를 남긴다."""
    feed = {"name": "구글뉴스-경남도", "url": "https://news.google.com/rss/search?q=test"}

    # 1. 깨진 HTML/XML (feed.bozo=True, entries=0) → 파싱 오류 WARNING
    client_bozo = MagicMock()
    client_bozo.get.return_value = MagicMock(
        status_code=200,
        content=b"<!DOCTYPE html><html><body><br>Sorry, unusual traffic detected</body></html>",
    )
    warnings_bozo: list[str] = []
    sink_id = logger.add(warnings_bozo.append, level="WARNING")
    try:
        articles = collect_from_feed(feed, client=client_bozo, retry_delay=0)
    finally:
        logger.remove(sink_id)

    assert articles == []
    assert any("구글뉴스-경남도" in msg and "파싱 오류" in msg for msg in warnings_bozo)

    # 2. 문법 오류는 없지만 RSS/Atom이 아닌 HTML 응답 (version='', entries=0) → WARNING
    client_html = MagicMock()
    client_html.get.return_value = MagicMock(
        status_code=200,
        content=b"<html><body>Access Denied</body></html>",
    )
    warnings_html: list[str] = []
    sink_id = logger.add(warnings_html.append, level="WARNING")
    try:
        articles_html = collect_from_feed(feed, client=client_html, retry_delay=0)
    finally:
        logger.remove(sink_id)

    assert articles_html == []
    assert any("구글뉴스-경남도" in msg and "피드 형식이 아닌 응답" in msg for msg in warnings_html)

    # 3. 정상 빈 RSS 피드는 WARNING을 남기지 않는다
    client_empty_rss = MagicMock()
    client_empty_rss.get.return_value = MagicMock(status_code=200, content=_rss([]))
    warnings_empty: list[str] = []
    sink_id = logger.add(warnings_empty.append, level="WARNING")
    try:
        articles_empty = collect_from_feed(feed, client=client_empty_rss, retry_delay=0)
    finally:
        logger.remove(sink_id)

    assert articles_empty == []
    assert warnings_empty == []


def test_video_feed_preserves_stripped_trailing_broadcast_date_in_origin_published_at():
    """MBC경남·KBS경남 유튜브 피드에서 title_remove_pattern이 꼬리 날짜를 지워도 origin_published_at에 보존한다."""
    with open(FEEDS_PATH, encoding="utf-8") as f:
        config = yaml.safe_load(f)
    mbc_feed = next(
        feed
        for group in config.values() if isinstance(group, list)
        for feed in group
        if feed.get("name") == "MBC경남"
    )
    iso_now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    atom_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>MBC경남</title>
  <entry>
    <title>박완수 지사 기자회견 (2026.12.25/뉴스데스크/MBC경남)</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=mbcDateTest1"/>
    <published>{iso_now}</published>
  </entry>
</feed>""".encode("utf-8")

    articles = _collect(mbc_feed, atom_xml)
    assert len(articles) == 1
    assert articles[0].title == "박완수 지사 기자회견"
    assert articles[0].origin_published_at == datetime(2026, 12, 25)
