"""main 모듈 단위 테스트

분류 전멸(성공 0건) 감지 로직을 검증한다.
크레딧 소진·API 장애로 분류가 전부 실패하면 브리핑이 조용히 누락되므로,
관리자 경고 메시지가 만들어지는지가 핵심이다 (2026-07-02 크레딧 소진 사고 재발 방지).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.main import build_classify_failure_alert, main, run_weekly_pipeline


def test_분류_전멸시_경고_메시지_생성():
    """기사가 있는데 분류 성공이 0건이면 경고 메시지를 만든다"""
    alert = build_classify_failure_alert(total=332, ok=0)

    assert alert is not None
    assert "332" in alert  # 몇 건이 실패했는지 알려준다
    assert "크레딧" in alert  # 가장 흔한 원인을 안내한다


def test_분류_일부_성공시_경고_없음():
    """한 건이라도 분류에 성공했으면 정상 동작 — 경고하지 않는다"""
    assert build_classify_failure_alert(total=300, ok=150) is None
    assert build_classify_failure_alert(total=300, ok=1) is None


def test_기사_0건이면_경고_없음():
    """수집된 기사 자체가 없으면 API 장애가 아니므로 경고하지 않는다"""
    assert build_classify_failure_alert(total=0, ok=0) is None


@patch("src.main.run_pipeline")
def test_main_cli_default_mode(mock_run):
    """기본 실행 모드는 briefing 파이프라인 호출"""
    with patch("sys.argv", ["main.py"]):
        main()
    mock_run.assert_called_once()


@patch("src.main.run_alert_pipeline")
def test_main_cli_alert_mode(mock_run_alert):
    """--mode alert 실행 시 속보 파이프라인 호출"""
    with patch("sys.argv", ["main.py", "--mode", "alert"]):
        main()
    mock_run_alert.assert_called_once()


@patch("src.main.run_weekly_pipeline")
def test_main_cli_weekly_mode(mock_run_weekly):
    """--mode weekly 실행 시 주간 요약 파이프라인 호출"""
    with patch("sys.argv", ["main.py", "--mode", "weekly"]):
        main()
    mock_run_weekly.assert_called_once()


def _set_weekly_env(monkeypatch, admin_id: str = "admin-123") -> None:
    """주간 요약 파이프라인 테스트용 가짜 환경변수 설정"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic-key")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot-token")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "fake-channel-id")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", admin_id)


@pytest.mark.asyncio
async def test_주간요약_생성실패시_관리자_오류알림_발송(monkeypatch):
    """대상 기사가 있는데(total_cnt > 0) 요약 텍스트가 비면 관리자 오류 알림을 보낸다"""
    _set_weekly_env(monkeypatch)
    mock_storage = MagicMock()
    mock_send_telegram = AsyncMock(return_value=True)
    mock_send_alert = AsyncMock(return_value=True)

    with (
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.Storage", return_value=mock_storage),
        patch(
            "src.main.generate_weekly_summary",
            return_value=("", "2026-12-01", "2026-12-07", 42, 0, 0),
        ),
        patch("src.main.send_telegram", mock_send_telegram),
        patch("src.main.send_error_alert", mock_send_alert),
    ):
        await run_weekly_pipeline()

    mock_send_telegram.assert_not_awaited()
    mock_send_alert.assert_awaited_once()
    alert_msg, bot_token, admin_id = mock_send_alert.await_args.args
    assert "주간 요약 생성 실패" in alert_msg
    assert "42" in alert_msg
    assert bot_token == "fake-bot-token"
    assert admin_id == "admin-123"
    mock_storage.prune.assert_called_once()


@pytest.mark.asyncio
async def test_주간요약_대상기사_0건이면_오류알림_미발송(monkeypatch):
    """대상 기사가 정말 0건인 경우는 장애가 아니므로 오류 알림을 보내지 않는다"""
    _set_weekly_env(monkeypatch)
    mock_storage = MagicMock()
    mock_send_telegram = AsyncMock(return_value=True)
    mock_send_alert = AsyncMock(return_value=True)

    with (
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.Storage", return_value=mock_storage),
        patch(
            "src.main.generate_weekly_summary",
            return_value=("", "", "", 0, 0, 0),
        ),
        patch("src.main.send_telegram", mock_send_telegram),
        patch("src.main.send_error_alert", mock_send_alert),
    ):
        await run_weekly_pipeline()

    mock_send_telegram.assert_not_awaited()
    mock_send_alert.assert_not_awaited()
    mock_storage.prune.assert_called_once()


@pytest.mark.asyncio
async def test_주간요약_텔레그램_발송실패시_관리자_오류알림_발송(monkeypatch):
    """주간 요약 텔레그램 발송이 실패(False)하면 관리자에게 오류 알림을 보낸다"""
    _set_weekly_env(monkeypatch)
    mock_storage = MagicMock()
    mock_send_telegram = AsyncMock(return_value=False)
    mock_send_alert = AsyncMock(return_value=True)

    with (
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.Storage", return_value=mock_storage),
        patch(
            "src.main.generate_weekly_summary",
            return_value=("주간 요약 본문", "2026-12-01", "2026-12-07", 15, 500, 300),
        ),
        patch("src.main.send_telegram", mock_send_telegram),
        patch("src.main.send_error_alert", mock_send_alert),
    ):
        await run_weekly_pipeline()

    mock_send_telegram.assert_awaited_once()
    assert mock_send_telegram.await_args.kwargs.get("parse_mode") == "HTML"
    mock_send_alert.assert_awaited_once()
    alert_msg, bot_token, admin_id = mock_send_alert.await_args.args
    assert "주간 요약 텔레그램 발송 실패" in alert_msg
    assert bot_token == "fake-bot-token"
    assert admin_id == "admin-123"
    mock_storage.save_briefing.assert_not_called()
    mock_storage.prune.assert_called_once()


@pytest.mark.asyncio
async def test_주간요약_예외발생시_관리자_오류알림_발송(monkeypatch):
    """주간 요약 실행 중 예외가 발생하면 관리자에게 오류 알림을 보낸다"""
    _set_weekly_env(monkeypatch)
    mock_storage = MagicMock()
    mock_send_alert = AsyncMock(return_value=True)

    with (
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.Storage", return_value=mock_storage),
        patch(
            "src.main.generate_weekly_summary",
            side_effect=RuntimeError("예상치 못한 장애"),
        ),
        patch("src.main.send_error_alert", mock_send_alert),
    ):
        await run_weekly_pipeline()

    mock_send_alert.assert_awaited_once()
    alert_msg, bot_token, admin_id = mock_send_alert.await_args.args
    assert "주간 요약 파이프라인 오류" in alert_msg
    assert "예상치 못한 장애" in alert_msg
    assert bot_token == "fake-bot-token"
    assert admin_id == "admin-123"
    mock_storage.prune.assert_called_once()


@pytest.mark.asyncio
async def test_브리핑_파이프라인이_본문보완후_정의당_오분류를_재검증하고_48시간_AI요약_중복제거를_연동한다(monkeypatch):
    """Step 3에서 (제목, AI 요약) 기반 중복 제거를 호출하고 Step 5-b 직후 정의당 오분류를 재검증·재배치한다."""
    from src.collect import Article
    from src.main import run_pipeline

    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-openai")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "fake-chan")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "fake-admin")

    labor_party = Article(
        title="기후·노동 공동행동 제안 발표",
        url="https://example.com/labor-party",
        source="구글알리미-정의당",
        summary="",
    )
    sonsol = Article(
        title="손솔, 법관 집단행동 내막 공개…탄핵 반대 동참 40%뿐 - OBC 더원방송",
        url="https://example.com/sonsol",
        source="구글알리미-정의당",
        summary="",
    )
    unrelated = Article(
        title="Reform Party holds press conference",
        url="https://example.com/reform",
        source="구글알리미-정의당",
        summary="",
    )

    mock_storage = MagicMock()
    mock_storage.get_seen_hashes.return_value = set()
    mock_storage.get_recent_sent_articles.return_value = [
        ("기발송 기사", "기발송 AI 요약")
    ]
    mock_storage.get_monthly_cost.return_value = 0.0

    def fake_classify(arts, _key):
        for a in arts:
            a.category = "justice_party"
            a.importance = 4
            a.scope = "national"
            a.classified_ok = True
        return arts, 10, 5

    def fake_enrich(arts, skip_jina=False):
        for a in arts:
            if "공동행동" in a.title:
                a.summary = "노동당과 녹색당이 기후·노동 공동행동을 제안하는 공식 성명을 발표했다."
                a.body_fetched = True
            elif "손솔" in a.title:
                a.summary = "손솔 진보당 의원은 국회 법사위 긴급현안질의에서 표결 수치를 공개했다."
                a.body_fetched = True
            elif "Reform" in a.title:
                a.summary = "개혁신당 지도부가 국회에서 기자회견을 열고 입장을 밝혔다."
                a.body_fetched = True

    summarized_urls: list[str] = []

    def fake_summarize(arts, _key, _monthly):
        summarized_urls.extend(a.url for a in arts)
        for a in arts:
            a.ai_summary = "요약 완료"
        return arts, 20, 10

    captured_sections: list = []

    def fake_format(sections, _total, _stmt_map):
        captured_sections.extend(sections)
        return "브리핑 본문"

    dedupe_spy = MagicMock(side_effect=lambda arts, **kwargs: arts)

    from contextlib import ExitStack

    patches = [
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.Storage", return_value=mock_storage),
        patch("src.main.load_feeds", return_value=[]),
        patch("src.scrape.load_scrape_config", return_value=[]),
        patch("src.main.collect_all", return_value=[labor_party, sonsol, unrelated]),
        patch("src.main.scrape_all", return_value=[]),
        patch("src.main.filter_seen", side_effect=lambda arts, _s: arts),
        patch("src.main.deduplicate_similar", dedupe_spy),
        patch("src.main.prefilter_articles", side_effect=lambda arts, _t: (arts, 0)),
        patch("src.main.enrich_rss_articles_with_body", return_value=MagicMock(attempts=0, failures=0, reasons={})),
        patch("src.main.notify_jina_failures", AsyncMock()),
        patch("src.main.classify_articles", side_effect=fake_classify),
        patch("src.main.apply_keyword_boost", side_effect=lambda arts: arts),
        patch("src.main.apply_trusted_boost", side_effect=lambda arts, _t: arts),
        patch("src.main.attach_issue_context", side_effect=lambda arts, _s: arts),
        patch("src.main.enrich_primary_articles_for_summary", side_effect=fake_enrich),
        patch("src.main.summarize_articles", side_effect=fake_summarize),
        patch("src.main.format_briefing", side_effect=fake_format),
        patch("src.main.send_telegram", AsyncMock(return_value=True)),
        patch("src.main.send_error_alert", AsyncMock(return_value=True)),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        await run_pipeline()

    # Step 3: get_recent_sent_articles 결과가 recent_articles 인자로 전달된다
    mock_storage.get_recent_sent_articles.assert_called_once()
    assert dedupe_spy.call_args.kwargs["recent_articles"] == [("기발송 기사", "기발송 AI 요약")]

    # Step 5-b 직후 재검증: 진보당·개혁신당 기사는 요약·발송에서 제외, 노동당 기사는 연대정당(9번)으로 이동
    assert summarized_urls == ["https://example.com/labor-party"]
    assert [s.number for s in captured_sections] == [9]
    assert captured_sections[0].groups[0].primary.category == "allied_parties"


@pytest.mark.asyncio
async def test_브리핑_파이프라인이_Step5b_대표기사_본문실패시_묶음내_정상기사로_교체후_요약한다(monkeypatch):
    """Step 5-b에서 대표 기사가 보안 차단으로 본문 확보에 실패하면 관련 기사로 대표를 교체해 Sonnet 요약에 넘긴다."""
    from contextlib import ExitStack
    from src.collect import Article
    from src.main import run_pipeline

    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-openai")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "fake-chan")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "fake-admin")

    # 같은 사건 2건: 쿠키뉴스(5점, 짧은 미리보기·보안 차단 가정) + 경남도민일보(4점, 본문 보완 성공)
    blocked_kuki = Article(
        title="경남도·교육청 예산 심사서 드러난 재정 민낯…인건비·기관 팽창 집중 추궁",
        url="https://www.kukinews.com/article/view/kuk202612110001",
        source="쿠키뉴스",
        summary="경남도·교육청 예산 심사서 인건비·기관 팽창이 집중 추궁됐다. " * 2,
    )
    fallback_idomin = Article(
        title="경남도·교육청 예산 심사서 드러난 재정 민낯…인건비·기관 팽창 추궁",
        url="https://www.idomin.com/news/articleView.html?idxno=20261211",
        source="경남도민일보",
        summary="경남도의회 예결위 예산 심사 기사 요약문입니다.",
    )

    mock_storage = MagicMock()
    mock_storage.get_seen_hashes.return_value = set()
    mock_storage.get_recent_sent_articles.return_value = []
    mock_storage.get_monthly_cost.return_value = 0.0

    def fake_classify(arts, _key):
        for a in arts:
            a.category = "regional_politics"
            a.scope = "gyeongnam"
            a.importance = 5 if a.source == "쿠키뉴스" else 4
            a.classified_ok = True
        return arts, 10, 5

    def fake_enrich(arts, skip_jina=False):
        for a in arts:
            if a.source == "경남도민일보":
                a.summary = "경남도의회 예산 심사에서 인건비와 출자출연기관 팽창 문제가 집중 추궁됐다. " * 6
                a.body_fetched = True
            # 쿠키뉴스는 보안 차단으로 보완 실패 (summary 그대로 유지, body_fetched=False)

    summarized_urls: list[str] = []

    def fake_summarize(arts, _key, _monthly):
        summarized_urls.extend(a.url for a in arts)
        for a in arts:
            a.ai_summary = "정상 본문 요약 완료"
        return arts, 20, 10

    captured_sections: list = []

    def fake_format(sections, _total, _stmt_map):
        captured_sections.extend(sections)
        return "브리핑 본문"

    patches = [
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.Storage", return_value=mock_storage),
        patch("src.main.load_feeds", return_value=[]),
        patch("src.scrape.load_scrape_config", return_value=[]),
        patch("src.main.collect_all", return_value=[blocked_kuki, fallback_idomin]),
        patch("src.main.scrape_all", return_value=[]),
        patch("src.main.filter_seen", side_effect=lambda arts, _s: arts),
        patch("src.main.deduplicate_similar", side_effect=lambda arts, **kwargs: arts),
        patch("src.main.prefilter_articles", side_effect=lambda arts, _t: (arts, 0)),
        patch("src.main.enrich_rss_articles_with_body", return_value=MagicMock(attempts=0, failures=0, reasons={})),
        patch("src.main.notify_jina_failures", AsyncMock()),
        patch("src.main.classify_articles", side_effect=fake_classify),
        patch("src.main.apply_keyword_boost", side_effect=lambda arts: arts),
        patch("src.main.apply_trusted_boost", side_effect=lambda arts, _t: arts),
        patch("src.main.attach_issue_context", side_effect=lambda arts, _s: arts),
        patch("src.main.enrich_primary_articles_for_summary", side_effect=fake_enrich),
        patch("src.main.summarize_articles", side_effect=fake_summarize),
        patch("src.main.format_briefing", side_effect=fake_format),
        patch("src.main.send_telegram", AsyncMock(return_value=True)),
        patch("src.main.send_error_alert", AsyncMock(return_value=True)),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        await run_pipeline()

    # 쿠키뉴스 본문 실패 후 묶음 내 정상 본문 확보에 성공한 경남도민일보가 대표로 승격돼 요약된다
    assert summarized_urls == [fallback_idomin.url]
    assert captured_sections[0].groups[0].primary.url == fallback_idomin.url
    assert [a.url for a in captured_sections[0].groups[0].related] == [blocked_kuki.url]


@pytest.mark.asyncio
async def test_브리핑_파이프라인이_Step5b_단독_빈요약_비신뢰구글기사를_제외하고_다음순위_정상기사로_보충한다(monkeypatch):
    """Step 5-b 이후에도 본문 확보에 실패한 단독 구글알리미 기사는 빈 요약으로 보내지 않고 다음 순위 4점 정상 기사로 보충한다."""
    from contextlib import ExitStack
    from src.collect import Article
    from src.main import run_pipeline

    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "fake-chan")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "fake-admin")

    # max_items=1 상황에서 5점 단독 구글알리미(본문 실패·메뉴 조각뿐)가 1순위로 뽑히고,
    # 4점 정상 지역지 기사가 대기 중일 때, 빈 요약 기사는 제외되고 4점 정상 기사가 보충돼 요약·발송된다.
    failed_alert = Article(
        title="“나선특구서 '중국산' 둔갑”…CSIS 보고서 “北 강제노동 제품” | 타임뉴스",
        url="https://www.google.com/url?url=https://www.timenews.co.kr/news/1",
        source="구글알리미-경상남도노동",
        summary="... 경상남도 전라북도 전남광주 세종 · 정치 · 사회 · 생활경제 · 자치· ...",
    )
    backup_normal = Article(
        title="경남도, 지방노동감독제 시행 이후 첫 산업안전감독 착수",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=20261219",
        source="경남신문",
        summary="경상남도가 지방노동감독제 시행 이후 도내 제조업 사업장을 대상으로 첫 산업안전감독을 실시했다. " * 6,
    )

    mock_storage = MagicMock()
    mock_storage.get_seen_hashes.return_value = set()
    mock_storage.get_recent_sent_articles.return_value = []
    mock_storage.get_monthly_cost.return_value = 0.0

    def fake_classify(arts, _key):
        for a in arts:
            a.category = "labor"
            a.scope = "gyeongnam"
            a.importance = 5 if a is failed_alert else 4
            a.classified_ok = True
        return arts, 10, 5

    def fake_enrich(_arts, skip_jina=False):
        # failed_alert는 연결 오류로 보완 실패(summary 그대로, body_fetched=False)
        return None

    summarized_urls: list[str] = []

    def fake_summarize(arts, _key, _monthly):
        summarized_urls.extend(a.url for a in arts)
        for a in arts:
            a.ai_summary = "정상 요약"
        return arts, 20, 10

    captured_sections: list = []

    def fake_format(sections, _total, _stmt_map):
        captured_sections.extend(sections)
        return "브리핑 본문"

    tiny_settings = {
        "min_importance": 4,
        "max_items": 1,
        "min_per_section": 1,
        "max_per_section": 1,
        "max_opinion_items": 2,
        "collect_exclude": {"max_origin_age_days": 14},
    }

    patches = [
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.Storage", return_value=mock_storage),
        patch("src.main.load_feeds", return_value=[{"name": "경남신문", "url": "https://knnews.co.kr/rss", "trusted": True}]),
        patch("src.scrape.load_scrape_config", return_value=[]),
        patch("src.main.collect_all", return_value=[failed_alert, backup_normal]),
        patch("src.main.scrape_all", return_value=[]),
        patch("src.main.filter_seen", side_effect=lambda arts, _s: arts),
        patch("src.main.deduplicate_similar", side_effect=lambda arts, **kwargs: arts),
        patch("src.main.prefilter_articles", side_effect=lambda arts, _t: (arts, 0)),
        patch("src.main.enrich_rss_articles_with_body", return_value=MagicMock(attempts=0, failures=0, reasons={})),
        patch("src.main.notify_jina_failures", AsyncMock()),
        patch("src.main.classify_articles", side_effect=fake_classify),
        patch("src.main.apply_keyword_boost", side_effect=lambda arts: arts),
        patch("src.main.apply_trusted_boost", side_effect=lambda arts, _t: arts),
        patch("src.main.attach_issue_context", side_effect=lambda arts, _s: arts),
        patch("src.main.load_keywords", return_value=tiny_settings),
        patch("src.main.enrich_primary_articles_for_summary", side_effect=fake_enrich),
        patch("src.main.summarize_articles", side_effect=fake_summarize),
        patch("src.main.format_briefing", side_effect=fake_format),
        patch("src.main.send_telegram", AsyncMock(return_value=True)),
        patch("src.main.send_error_alert", AsyncMock(return_value=True)),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        await run_pipeline()

    # 빈 요약 타임뉴스는 제외되고 대기하던 4점 경남신문 기사가 보충돼 요약·발송된다
    assert summarized_urls == [backup_normal.url]
    assert len(captured_sections) == 1
    assert [g.primary.url for g in captured_sections[0].groups] == [backup_normal.url]


@pytest.mark.asyncio
async def test_브리핑_파이프라인이_Step5b_58자_실패_구글알리미는_제외하고_다음순위_300자_RSS를_보완후_요약한다(monkeypatch):
    """12/21 실사례: 본문 보완 실패로 58자만 남은 단독 구글알리미 KBS 기사는 제외하고 다음 순위 300자 RSS 기사를 보완해 요약한다."""
    from contextlib import ExitStack
    from src.collect import Article
    from src.main import run_pipeline

    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "fake-chan")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "fake-admin")

    kbs_58_fail = Article(
        title="경남도의회 내년 예산안 본회의 통과…주요 쟁점은 - KBS",
        url="https://www.google.com/url?url=https://news.kbs.co.kr/news/pc/view/view.do?ncd=20261221",
        source="구글알리미-경남도의회",
        summary="경남도의회가 내년도 본예산안을 본회의에서 최종 의결하며 주요 쟁점을 논의했다고 밝혔다.",
    )
    assert 40 <= len(kbs_58_fail.summary) < 100

    rss_300_backup = Article(
        title="경남도, 창원산단 하청 노동자 안전관리 강화 대책 발표",
        url="https://www.idomin.com/news/articleView.html?idxno=20261221",
        source="경남도민일보",
        summary="가" * 300,
    )

    mock_storage = MagicMock()
    mock_storage.get_seen_hashes.return_value = set()
    mock_storage.get_recent_sent_articles.return_value = []
    mock_storage.get_monthly_cost.return_value = 0.0

    def fake_classify(arts, _key):
        for a in arts:
            a.category = "regional_politics"
            a.scope = "gyeongnam"
            a.importance = 5 if a is kbs_58_fail else 4
            a.classified_ok = True
        return arts, 10, 5

    enriched_urls: list[str] = []

    def fake_enrich(arts, skip_jina=False):
        for a in arts:
            enriched_urls.append(a.url)
            if a is rss_300_backup:
                a.summary = "나" * 500
                a.body_fetched = True
            # kbs_58_fail은 본문 보완 실패 (58자 그대로, body_fetched=False)

    summarized_articles: list[Article] = []

    def fake_summarize(arts, _key, _monthly):
        summarized_articles.extend(arts)
        for a in arts:
            a.ai_summary = "정상 요약"
        return arts, 20, 10

    captured_sections: list = []

    def fake_format(sections, _total, _stmt_map):
        captured_sections.extend(sections)
        return "브리핑 본문"

    tiny_settings = {
        "min_importance": 4,
        "max_items": 1,
        "min_per_section": 1,
        "max_per_section": 1,
        "max_opinion_items": 2,
        "collect_exclude": {"max_origin_age_days": 14},
    }

    patches = [
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.Storage", return_value=mock_storage),
        patch("src.main.load_feeds", return_value=[{"name": "경남도민일보", "url": "https://idomin.com/rss", "trusted": True}]),
        patch("src.scrape.load_scrape_config", return_value=[]),
        patch("src.main.collect_all", return_value=[kbs_58_fail, rss_300_backup]),
        patch("src.main.scrape_all", return_value=[]),
        patch("src.main.filter_seen", side_effect=lambda arts, _s: arts),
        patch("src.main.deduplicate_similar", side_effect=lambda arts, **kwargs: arts),
        patch("src.main.prefilter_articles", side_effect=lambda arts, _t: (arts, 0)),
        patch("src.main.enrich_rss_articles_with_body", return_value=MagicMock(attempts=0, failures=0, reasons={})),
        patch("src.main.notify_jina_failures", AsyncMock()),
        patch("src.main.classify_articles", side_effect=fake_classify),
        patch("src.main.apply_keyword_boost", side_effect=lambda arts: arts),
        patch("src.main.apply_trusted_boost", side_effect=lambda arts, _t: arts),
        patch("src.main.attach_issue_context", side_effect=lambda arts, _s: arts),
        patch("src.main.load_keywords", return_value=tiny_settings),
        patch("src.main.enrich_primary_articles_for_summary", side_effect=fake_enrich),
        patch("src.main.summarize_articles", side_effect=fake_summarize),
        patch("src.main.format_briefing", side_effect=fake_format),
        patch("src.main.send_telegram", AsyncMock(return_value=True)),
        patch("src.main.send_error_alert", AsyncMock(return_value=True)),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        await run_pipeline()

    # 58자 실패 구글알리미는 제외되고 300자 RSS 기사가 보충·500자 보완 후 요약된다
    assert [a.url for a in summarized_articles] == [rss_300_backup.url]
    assert len(summarized_articles[0].summary) == 500
    assert summarized_articles[0].body_fetched is True
    assert rss_300_backup.url in enriched_urls
    assert len(captured_sections) == 1
    assert [g.primary.url for g in captured_sections[0].groups] == [rss_300_backup.url]


@pytest.mark.asyncio
async def test_브리핑_파이프라인이_Step5b_KBS_2026_04_03_구기사를_제외하고_다음순위_정상기사로_보충한다(monkeypatch):
    """2026-12-28 실사례: 구글알리미-창원 KBS 2026-04-03(269일 전) 기사를 Step 5-b에서 제외하고 다음 순위 정상 기사로 보충한다."""
    from contextlib import ExitStack
    from datetime import datetime
    from src.collect import Article
    from src.main import KST, run_pipeline

    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "fake-chan")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "fake-admin")

    kbs_stale = Article(
        title="'창원 준공영제 5년'…“예산 늘고 파업 반복” 대안은? - KBS 뉴스",
        url="https://www.google.com/url?url=https://news.kbs.co.kr/news/pc/view/view.do?ncd=8526579",
        source="구글알리미-창원",
        summary="창원 준공영제 5년 예산 늘고 파업 반복 대안은...",
        published_at=datetime(2026, 12, 27, 21, 15, 33),
    )
    backup_fresh = Article(
        title="경남도, 창원산단 하청 노동자 안전관리 종합대책 발표",
        url="https://www.idomin.com/news/articleView.html?idxno=20261228",
        source="경남도민일보",
        summary="경상남도가 창원 국가산단 하청 노동자 산재 예방을 위한 종합대책을 발표했다. " * 6,
        published_at=datetime(2026, 12, 28, 6, 30, 0),
    )

    mock_storage = MagicMock()
    mock_storage.get_seen_hashes.return_value = set()
    mock_storage.get_recent_sent_articles.return_value = []
    mock_storage.get_monthly_cost.return_value = 0.0

    def fake_classify(arts, _key):
        for a in arts:
            a.category = "labor"
            a.scope = "gyeongnam"
            a.importance = 5 if a is kbs_stale else 4
            a.classified_ok = True
        return arts, 10, 5

    def fake_enrich(arts, skip_jina=False):
        for a in arts:
            if a is kbs_stale:
                a.summary = "창원 시내버스 준공영제 시행 5년 예산 증가와 파업 반복 문제 점검 기사 본문. " * 8
                a.origin_published_at = datetime(2026, 4, 3)
                a.body_fetched = True

    summarized_urls: list[str] = []

    def fake_summarize(arts, _key, _monthly):
        summarized_urls.extend(a.url for a in arts)
        for a in arts:
            a.ai_summary = "정상 요약"
        return arts, 20, 10

    captured_sections: list = []

    def fake_format(sections, _total, _stmt_map):
        captured_sections.extend(sections)
        return "브리핑 본문"

    tiny_settings = {
        "min_importance": 4,
        "max_items": 1,
        "min_per_section": 1,
        "max_per_section": 1,
        "max_opinion_items": 2,
        "collect_exclude": {"max_origin_age_days": 14},
    }

    patches = [
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.get_now_kst", return_value=datetime(2026, 12, 28, 7, 0, tzinfo=KST)),
        patch("src.main.Storage", return_value=mock_storage),
        patch("src.main.load_feeds", return_value=[{"name": "경남도민일보", "url": "https://idomin.com/rss", "trusted": True}]),
        patch("src.scrape.load_scrape_config", return_value=[]),
        patch("src.main.collect_all", return_value=[kbs_stale, backup_fresh]),
        patch("src.main.scrape_all", return_value=[]),
        patch("src.main.filter_seen", side_effect=lambda arts, _s: arts),
        patch("src.main.deduplicate_similar", side_effect=lambda arts, **kwargs: arts),
        patch("src.main.prefilter_articles", side_effect=lambda arts, _t: (arts, 0)),
        patch("src.main.enrich_rss_articles_with_body", return_value=MagicMock(attempts=0, failures=0, reasons={})),
        patch("src.main.notify_jina_failures", AsyncMock()),
        patch("src.main.classify_articles", side_effect=fake_classify),
        patch("src.main.apply_keyword_boost", side_effect=lambda arts: arts),
        patch("src.main.apply_trusted_boost", side_effect=lambda arts, _t: arts),
        patch("src.main.attach_issue_context", side_effect=lambda arts, _s: arts),
        patch("src.main.load_keywords", return_value=tiny_settings),
        patch("src.main.enrich_primary_articles_for_summary", side_effect=fake_enrich),
        patch("src.main.summarize_articles", side_effect=fake_summarize),
        patch("src.main.format_briefing", side_effect=fake_format),
        patch("src.main.send_telegram", AsyncMock(return_value=True)),
        patch("src.main.send_error_alert", AsyncMock(return_value=True)),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        await run_pipeline()

    # 2026-04-03 KBS 구기사는 제외되고 대기하던 정상 경남도민일보 기사가 보충돼 요약·발송된다
    assert summarized_urls == [backup_fresh.url]
    assert len(captured_sections) == 1
    assert [g.primary.url for g in captured_sections[0].groups] == [backup_fresh.url]


@pytest.mark.asyncio
async def test_정기브리핑_발송시_send_telegram에_HTML_parse_mode를_전달한다(monkeypatch):
    """정기 브리핑 파이프라인은 텔레그램 발송 시 parse_mode='HTML'을 전달한다"""
    from contextlib import ExitStack
    from src.collect import Article
    from src.main import run_pipeline

    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "fake-chan")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "fake-admin")

    article = Article(
        title="경남도, 산업안전 종합대책 발표",
        url="https://www.idomin.com/news/articleView.php?idxno=999&sc_code=S1N1",
        source="경남도민일보",
        summary="경상남도가 도내 제조업 사업장 안전 점검을 대폭 확대한다고 밝혔다. " * 6,
    )

    mock_storage = MagicMock()
    mock_storage.get_seen_hashes.return_value = set()
    mock_storage.get_recent_sent_articles.return_value = []
    mock_storage.get_monthly_cost.return_value = 0.0

    def fake_classify(arts, _key):
        for a in arts:
            a.category = "labor"
            a.scope = "gyeongnam"
            a.importance = 4
            a.classified_ok = True
        return arts, 10, 5

    def fake_summarize(arts, _key, _monthly):
        for a in arts:
            a.ai_summary = "요약 완료"
            a.ai_comment = "**도당 차원** 현장 점검 필요"
        return arts, 20, 10

    mock_send_telegram = AsyncMock(return_value=True)

    patches = [
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.Storage", return_value=mock_storage),
        patch("src.main.load_feeds", return_value=[{"name": "경남도민일보", "url": "https://idomin.com/rss", "trusted": True}]),
        patch("src.scrape.load_scrape_config", return_value=[]),
        patch("src.main.collect_all", return_value=[article]),
        patch("src.main.scrape_all", return_value=[]),
        patch("src.main.filter_seen", side_effect=lambda arts, _s: arts),
        patch("src.main.deduplicate_similar", side_effect=lambda arts, **kwargs: arts),
        patch("src.main.prefilter_articles", side_effect=lambda arts, _t: (arts, 0)),
        patch("src.main.enrich_rss_articles_with_body", return_value=MagicMock(attempts=0, failures=0, reasons={})),
        patch("src.main.notify_jina_failures", AsyncMock()),
        patch("src.main.classify_articles", side_effect=fake_classify),
        patch("src.main.apply_keyword_boost", side_effect=lambda arts: arts),
        patch("src.main.apply_trusted_boost", side_effect=lambda arts, _t: arts),
        patch("src.main.attach_issue_context", side_effect=lambda arts, _s: arts),
        patch("src.main.enrich_primary_articles_for_summary", return_value=None),
        patch("src.main.summarize_articles", side_effect=fake_summarize),
        patch("src.main.send_telegram", mock_send_telegram),
        patch("src.main.send_error_alert", AsyncMock(return_value=True)),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        await run_pipeline()

    mock_send_telegram.assert_awaited_once()
    sent_text, sent_token, sent_channel = mock_send_telegram.await_args.args
    assert sent_token == "fake-bot"
    assert sent_channel == "fake-chan"
    assert mock_send_telegram.await_args.kwargs.get("parse_mode") == "HTML"
    assert "<b>경남도, 산업안전 종합대책 발표</b>" in sent_text
    assert "<b>도당 차원</b> 현장 점검 필요" in sent_text
    assert "**" not in sent_text
    assert "idxno=999&amp;sc_code=S1N1" in sent_text


@pytest.mark.asyncio
async def test_브리핑_파이프라인이_7일_단발사고_지연재보도와_24시간초과_빈영상을_차단하고_KBS원고영상은_유지한다(monkeypatch):
    """2026-12-28~29 실사례 통합: 48시간 지난 한화오션 추락사 지연 보도와 12/25 빈 KBS경남 영상은 차단하고 원고 추출 영상·정상 기사는 발송한다."""
    from contextlib import ExitStack
    from datetime import datetime
    from src.collect import Article
    from src.main import KST, run_pipeline

    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-anthropic")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "fake-chan")
    monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "fake-admin")

    # 1. 72시간 전 기발송 한화오션 추락사의 12/29 지연 재보도 → 7일 단발 사고 중복으로 Step 3에서 차단
    delayed_hanwha = Article(
        title="거제 조선소 40대 노동자 추락해 숨져…작업 중단 - NEWS > 상세 | MBC경남",
        url="https://www.google.com/url?url=https://mbcgn.kr/01_new/new01_view.asp?idx=413199",
        source="구글알리미-경남노동",
        summary="한화오션 거제조선소에서 40대 노동자가 추락해 숨져 작업이 중단됐다.",
    )
    # 2. 12/25 KBS경남 본문 없는 빈 영상 → 24시간 초과 본문 없는 영상으로 차단
    stale_empty_kbs = Article(
        title="2026.12.25 (금) | 박완수·조규일, 국토부·청와대 찾아 전면 재검토 촉구",
        url="https://www.youtube.com/watch?v=2iOFHOirGMA",
        source="KBS경남",
        summary="",
        published_at=datetime(2026, 12, 28, 6, 39, 52),
    )
    # 3. 12/25 KBS경남 방송 원고 정상 추출 영상 → 예외로 통과
    kbs_with_script = Article(
        title="2026.12.25 (금) | 강력 반발 ‘후폭풍’…통합본사 유치도 ‘촉각’",
        url="https://www.youtube.com/watch?v=OCTbZTmDuHQ",
        source="KBS경남",
        summary=(
            "[앵커] 정부의 2차 공공기관 이전 계획에 대한 경남 지역 반발이 거세지고 있습니다. "
            "[리포트] 자치단체와 도의회가 공동 대응에 나섰습니다. " * 3
        ),
        published_at=datetime(2026, 12, 28, 10, 34, 15),
    )
    # 4. 정상 최신 기사 → 통과
    fresh_news = Article(
        title="경남도, 창원산단 하청 노동자 안전관리 대책 발표",
        url="https://www.idomin.com/news/articleView.html?idxno=20261229",
        source="경남도민일보",
        summary="경상남도가 창원 국가산단 하청 노동자 산재 예방 종합대책을 발표했다. " * 5,
        published_at=datetime(2026, 12, 28, 21, 0, 0),
    )

    mock_storage = MagicMock()
    mock_storage.get_seen_hashes.return_value = set()
    # 48시간 이내 기록은 비어 있고, 7일 단발 사고 기록에만 12/26 한화오션 추락사가 존재
    mock_storage.get_recent_sent_articles.return_value = []
    mock_storage.get_recent_sent_incident_articles.return_value = [
        (
            "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
            "성탄절인 12월 25일 경남 거제시 한화오션 거제사업장에서 40대 노동자가 추락해 숨졌다.",
        ),
        ("거제 조선소서 40대 노동자 추락해 숨져", ""),
    ]
    mock_storage.get_monthly_cost.return_value = 0.0

    classified_urls: list[str] = []

    def fake_classify(arts, _key):
        for a in arts:
            classified_urls.append(a.url)
            a.category = "regional_politics" if a.source == "KBS경남" else "labor"
            a.scope = "gyeongnam"
            a.importance = 5
            a.classified_ok = True
        return arts, 10, 5

    summarized_urls: list[str] = []

    def fake_summarize(arts, _key, _monthly):
        for a in arts:
            summarized_urls.append(a.url)
            a.ai_summary = "정상 요약 완료"
        return arts, 20, 10

    patches = [
        patch("src.main.setup_logger"),
        patch("src.main.load_dotenv"),
        patch("src.main.get_now_kst", return_value=datetime(2026, 12, 29, 7, 0, tzinfo=KST)),
        patch("src.main.Storage", return_value=mock_storage),
        patch(
            "src.main.load_feeds",
            return_value=[
                {"name": "KBS경남", "url": "https://youtube.com/feeds", "trusted": True},
                {"name": "경남도민일보", "url": "https://idomin.com/rss", "trusted": True},
            ],
        ),
        patch("src.scrape.load_scrape_config", return_value=[]),
        patch(
            "src.main.collect_all",
            return_value=[delayed_hanwha, stale_empty_kbs, kbs_with_script, fresh_news],
        ),
        patch("src.main.scrape_all", return_value=[]),
        patch("src.main.filter_seen", side_effect=lambda arts, _s: arts),
        patch("src.main.prefilter_articles", side_effect=lambda arts, _t: (arts, 0)),
        patch(
            "src.main.enrich_rss_articles_with_body",
            return_value=MagicMock(attempts=0, failures=0, reasons={}),
        ),
        patch("src.main.notify_jina_failures", AsyncMock()),
        patch("src.main.classify_articles", side_effect=fake_classify),
        patch("src.main.apply_keyword_boost", side_effect=lambda arts: arts),
        patch("src.main.apply_trusted_boost", side_effect=lambda arts, _t: arts),
        patch("src.main.attach_issue_context", side_effect=lambda arts, _s: arts),
        patch("src.main.enrich_primary_articles_for_summary", return_value=None),
        patch("src.main.summarize_articles", side_effect=fake_summarize),
        patch("src.main.send_telegram", AsyncMock(return_value=True)),
        patch("src.main.send_error_alert", AsyncMock(return_value=True)),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        await run_pipeline()

    # 지연 재보도(delayed_hanwha)와 24시간 초과 빈 영상(stale_empty_kbs)은 AI 분류·요약에 넘어가지 않는다
    assert set(classified_urls) == {kbs_with_script.url, fresh_news.url}
    assert set(summarized_urls) == {kbs_with_script.url, fresh_news.url}
    mock_storage.get_recent_sent_incident_articles.assert_called_once_with(days=7)
