"""
속보 모드 및 관련 포맷/Storage 함수 단위 테스트
"""

import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from src.collect import Article
from src.storage import Storage
from src.telegram_push import format_alert_message


def test_format_alert_message():
    """속보 메시지 포맷팅 검증"""
    articles = [
        Article(
            title="STX 조선 대형 산재 발생",
            url="https://example.com/alert",
            source="경남도민일보",
            importance=5,
            scope="gyeongnam",
            summary="현장에서 사고 발생",
        ),
        Article(
            title="중대재해 관련 긴급 대응",
            url="https://example.com/alert4",
            source="경남도민일보",
            importance=4,
            scope="gyeongnam",
            summary="중대재해 수사 진행",
        ),
    ]

    msg = format_alert_message(articles)
    assert "🚨 [속보]" in msg
    assert "🔥 [5|경남]" in msg
    assert "🔥 [4|경남]" in msg
    assert "STX 조선 대형 산재 발생" in msg
    assert "중대재해 관련 긴급 대응" in msg

def test_storage_alert_seen():
    """Storage의 alert_seen 관련 동작 검증"""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_seen.db"
        storage = Storage(db_path)

        url_hash = "abc123hash"
        assert not storage.is_alert_processed(url_hash)

        storage.mark_alert_processed(
            url_hash, "https://example.com", "테스트 속보", importance=5, sent_alert=True
        )

        assert storage.is_alert_processed(url_hash)
        assert url_hash in storage.get_alert_seen_hashes(days=7)
from src.telegram_push import split_message, MAX_MESSAGE_LENGTH


def test_split_message_oversized_no_double_newline():
    """\n\n이 없는 4096자 초과 단락도 4096자 이하로 안전하게 분할된다"""
    oversized_text = "A" * 5000
    chunks = split_message(oversized_text)

    assert len(chunks) > 1
    for c in chunks:
        assert len(c) <= MAX_MESSAGE_LENGTH

    oversized_lines = ("B" * 3000) + "\n" + ("C" * 3000)
    chunks_lines = split_message(oversized_lines)

    assert len(chunks_lines) == 2
    for c in chunks_lines:
        assert len(c) <= MAX_MESSAGE_LENGTH
from src.keyword_boost import load_keywords

def test_urgent_keywords_configuration():
    """config/keywords.yaml에 urgent_keywords와 속보 제외·심야 방해금지 규칙이 올바르게 정의되어 있는지 검증"""
    settings = load_keywords()
    urgent = settings.get("urgent_keywords", [])
    exclude_phrases = settings.get("urgent_exclude_phrases", [])
    exclude_titles = settings.get("urgent_exclude_title_keywords", [])
    quiet_hours = settings.get("alert_quiet_hours", {})
    assert isinstance(urgent, list)
    assert "중대재해" in urgent
    assert "탄핵" not in urgent
    for kw in (
        "탄핵안 발의",
        "탄핵소추안 발의",
        "탄핵안 가결",
        "탄핵소추안 가결",
        "탄핵 인용",
        "탄핵 기각",
    ):
        assert kw in urgent
    assert quiet_hours == {"start": 22, "end": 7}
    assert "중대재해예방" in exclude_phrases
    assert "중대재해 예방" in exclude_phrases
    for kw in ("기념식", "시상식", "표창", "예방교육", "안전교육", "캠페인", "수료식", "워크숍", "포럼", "세미나"):
        assert kw in exclude_titles
    for kw in ("[사설]", "[칼럼]", "[기고]", "톱뉴스", "주요 신문"):
        assert kw in exclude_titles
    soft_exclude = settings.get("urgent_soft_exclude_title_keywords", [])
    confirmed_events = settings.get("urgent_confirmed_event_keywords", [])
    for kw in (
        "촉구",
        "규탄",
        "신중론",
        "전망",
        "입장 낼까",
        "발의 예정",
        "반기",
        "반발",
        "공동입장",
        "확산",
        "우려",
        "반대 입장",
        "집단행동",
    ):
        assert kw in soft_exclude
    for kw in ("총파업 돌입", "산재 사망", "구속영장 청구", "구속영장 발부", "탄핵안 발의", "탄핵안 가결"):
        assert kw in confirmed_events
from src.main import (
    KST,
    filter_duplicate_urgent_articles,
    is_alert_quiet_hour,
    is_urgent_article,
    matches_urgent_keywords,
)


def test_is_urgent_article_conditions():
    """is_urgent_article 조건 검증 (4점 이상 + 긴급 키워드 필수, 4점 미만 또는 키워드 없으면 미발송)"""
    keywords = ["중대재해", "탄핵"]

    # 1. 5점 기사라도 키워드 없으면 False (지역 가산점으로 5점이 된 일반 뉴스 차단)
    a5 = Article(title="보통 뉴스", url="u1", source="s1", importance=5)
    assert is_urgent_article(a5, keywords) is False

    # 2. 5점 기사 + 속보 키워드 -> True
    a5_kw = Article(title="현장 중대재해 발생", url="u1b", source="s1", importance=5)
    assert is_urgent_article(a5_kw, keywords) is True

    # 3. 4점 기사 + 속보 키워드 -> True
    a4_kw = Article(title="현장 중대재해 발생", url="u2", source="s2", importance=4)
    assert is_urgent_article(a4_kw, keywords) is True

    # 4. 4점 기사 + 키워드 없음 -> False
    a4_nokw = Article(title="지방의회 일상 회의", url="u3", source="s3", importance=4)
    assert is_urgent_article(a4_nokw, keywords) is False

    # 5. 3점 이하 기사 + 속보 키워드 -> False (4점 이상 필수)
    a3_kw = Article(title="중대재해 토론회 개최", url="u4", source="s4", importance=3)
    assert is_urgent_article(a3_kw, keywords) is False


def test_is_urgent_article_excludes_ceremonial_and_prevention_phrases():
    """예방·교육 복합어와 행사성 제목은 속보에서 제외하고, 진짜 사고 기사는 예방 언급이 있어도 통과한다"""
    settings = load_keywords()
    urgent_kw = settings["urgent_keywords"]
    exclude_phrases = settings["urgent_exclude_phrases"]
    exclude_titles = settings["urgent_exclude_title_keywords"]

    # 1. 12/3 실제 오발송 사례: 기념식 + 본문 "중대재해예방 유공 표창" → False
    false_alarm = Article(
        title="경남도·경남경총, 경영인의 날 기념식…산업평화상 누구 - 뉴시스",
        url="u_false1",
        source="구글알리미-경남노동",
        importance=5,
        summary="이날 행사에서는 중대재해예방 유공 표창 수여가 진행됐다.",
    )
    assert is_urgent_article(false_alarm, urgent_kw, exclude_phrases, exclude_titles) is False

    # 2. 제목에 '기념식'이 없더라도 본문에 '중대재해예방'만 있으면 복합어 제외로 False
    prevention_only = Article(
        title="경남도·경남경총, 경영인의 날 개최",
        url="u_false2",
        source="구글알리미-경남노동",
        importance=5,
        summary="중대재해예방 유공자에게 상을 전달했다.",
    )
    assert is_urgent_article(prevention_only, urgent_kw, exclude_phrases, exclude_titles) is False

    # 3. 행사·교육 제목(예방교육·포럼·세미나 등)은 본문에 중대재해가 있어도 False
    edu_event = Article(
        title="마산자유무역지역 기업협회, 산업재해·안전사고 예방교육 열어",
        url="u_false3",
        source="경남도민일보",
        importance=5,
        summary="중대재해처벌법 대응 방안을 안내했다.",
    )
    assert is_urgent_article(edu_event, urgent_kw, exclude_phrases, exclude_titles) is False

    # 4. 진짜 중대재해 사고 기사에 '예방 대책'이 곁가지로 들어가도 정상 통과 (True)
    real_accident = Article(
        title="여수산단서 청소 작업 중 석탄 무너져…노동자 1명 심정지·1명 중상",
        url="u_real1",
        source="경향신문",
        importance=4,
        summary="고용노동부는 중대재해처벌법 위반 여부를 조사하고 유사 사고 예방 대책을 점검하기로 했다.",
    )
    assert is_urgent_article(real_accident, urgent_kw, exclude_phrases, exclude_titles) is True

    # 5. 진짜 사고 기사에 '중대재해 발생'과 '중대재해 예방 대책'이 함께 있어도 정상 통과 (True)
    real_accident_both = Article(
        title="창원 공장서 중대재해 발생…노동자 1명 사망",
        url="u_real2",
        source="경남도민일보",
        importance=5,
        summary="노동부는 사고 원인을 조사하고 중대재해 예방 대책을 마련하기로 했다.",
    )
    assert is_urgent_article(real_accident_both, urgent_kw, exclude_phrases, exclude_titles) is True


import pytest
import src.scrape as scrape_module
import src.main as main_module
from src.main import run_alert_pipeline


async def _send_true(*args, **kwargs):
    return True


async def _send_false(*args, **kwargs):
    return False


def _patch_pipeline(monkeypatch, tmp_path, articles, send_fn):
    """run_alert_pipeline의 외부 의존성을 목으로 대체하고 임시 DB를 사용하게 한다"""
    from src.storage import Storage

    db_path = tmp_path / "test_alert.db"
    storage = Storage(db_path)
    monkeypatch.setattr(main_module, "Storage", lambda: Storage(db_path))

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "test")

    monkeypatch.setattr(main_module, "get_now_kst", lambda: datetime(2026, 12, 8, 14, 0, tzinfo=KST))
    monkeypatch.setattr(main_module, "load_feeds", lambda: [])
    monkeypatch.setattr(scrape_module, "load_scrape_config", lambda: [])
    monkeypatch.setattr(main_module, "collect_all", lambda hours=6: list(articles))
    monkeypatch.setattr(main_module, "scrape_all", lambda **kwargs: [])
    monkeypatch.setattr(main_module, "deduplicate_similar", lambda a: a)
    monkeypatch.setattr(main_module, "prefilter_articles", lambda a, s: (a, 0))
    monkeypatch.setattr(
        main_module,
        "enrich_primary_articles_for_summary",
        lambda cands, **kwargs: None,
    )
    monkeypatch.setattr(main_module, "classify_articles", lambda a, k: (a, 0, 0))
    monkeypatch.setattr(main_module, "apply_keyword_boost", lambda a: a)
    monkeypatch.setattr(main_module, "apply_trusted_boost", lambda a, s: a)
    monkeypatch.setattr(main_module, "load_keywords", lambda: {"urgent_keywords": ["중대재해"]})
    monkeypatch.setattr(main_module, "attach_issue_context", lambda a, s: a)
    monkeypatch.setattr(main_module, "format_alert_message", lambda a: "alert")
    monkeypatch.setattr(main_module, "send_telegram", send_fn)

    return storage


def _urgent_article(url: str) -> Article:
    return Article(
        title="경남 창원 중대재해 발생",
        url=url,
        source="도민일보",
        importance=5,
        classified_ok=True,
    )


@pytest.mark.asyncio
async def test_run_alert_pipeline_success_marks_seen(monkeypatch, tmp_path):
    """속보 발송 성공 시 정기 브리핑 장부(seen)에도 기록되어 다음 브리핑 중복을 막는다"""
    art = _urgent_article("https://example.com/urgent-success")
    storage = _patch_pipeline(monkeypatch, tmp_path, [art], _send_true)

    await run_alert_pipeline()

    assert art.url_hash in storage.get_seen_hashes()
    assert art.url_hash in storage.get_alert_seen_hashes()


@pytest.mark.asyncio
async def test_run_alert_pipeline_failure_skips_seen(monkeypatch, tmp_path):
    """속보 발송 실패 시 정기 브리핑 장부(seen)에 기록되지 않아 다음 점검에서 재시도 가능하다"""
    art = _urgent_article("https://example.com/urgent-fail")
    storage = _patch_pipeline(monkeypatch, tmp_path, [art], _send_false)

    await run_alert_pipeline()

    assert art.url_hash not in storage.get_seen_hashes()
    assert art.url_hash not in storage.get_alert_seen_hashes()


@pytest.mark.asyncio
async def test_run_alert_pipeline_passes_skip_url_hashes_to_scrape_all(monkeypatch, tmp_path):
    """속보 파이프라인은 seen + alert_seen 해시를 scrape_all에 넘겨 이미 본 기사의 본문 읽기를 건너뛴다"""
    storage = _patch_pipeline(monkeypatch, tmp_path, [], _send_true)
    storage.mark_seen("seen_hash_1", "https://example.com/1", "이미 본 기사")
    storage.mark_alert_processed("alert_hash_2", "https://example.com/2", "이미 속보 점검한 기사", 3, False)

    captured = {}

    def fake_scrape_all(**kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(main_module, "scrape_all", fake_scrape_all)
    await run_alert_pipeline()

    assert captured.get("skip_url_hashes") == {"seen_hash_1", "alert_hash_2"}


@pytest.mark.asyncio
async def test_run_alert_pipeline_blocks_ceremonial_false_alarm(monkeypatch, tmp_path):
    """속보 파이프라인이 keywords.yaml 제외 규칙으로 행사성 오발송을 차단하고 alert_seen에 미발송 기록한다"""
    false_alarm = Article(
        title="경남도·경남경총, 경영인의 날 기념식…산업평화상 누구",
        url="https://example.com/ceremony-false-alarm",
        source="구글알리미-경남노동",
        summary="중대재해예방 유공 표창을 수여했다.",
        importance=5,
        classified_ok=True,
    )
    sent_called = []

    async def spy_send(*args, **kwargs):
        sent_called.append(args)
        return True

    storage = _patch_pipeline(monkeypatch, tmp_path, [false_alarm], spy_send)
    monkeypatch.setattr(main_module, "load_keywords", load_keywords)

    await run_alert_pipeline()

    assert sent_called == []
    assert false_alarm.url_hash in storage.get_alert_seen_hashes()
    assert false_alarm.url_hash not in storage.get_seen_hashes()


def test_is_urgent_article_blocks_editorial_roundup_and_statements_but_allows_real_events():
    """사설·칼럼·톱뉴스·단순 촉구/발언/전망 오발송을 차단하고, 실제 긴급 사건 발생은 예외로 정상 통과시킨다."""
    settings = load_keywords()
    kwargs = dict(
        urgent_keywords=settings["urgent_keywords"],
        exclude_phrases=settings["urgent_exclude_phrases"],
        exclude_title_keywords=settings["urgent_exclude_title_keywords"],
        soft_exclude_title_keywords=settings["urgent_soft_exclude_title_keywords"],
        confirmed_event_keywords=settings["urgent_confirmed_event_keywords"],
    )

    # 최근 14일 실제 오발송 사례들 + 사설·칼럼·기고·규탄 → 전부 차단(False)
    false_alarms = [
        Article(title="[사설] 철도노사, 총파업 전에 합의 길 찾아라", url="f1", source="경남신문", importance=4),
        Article(title="[사설] 총파업 돌입 앞둔 노사, 대화로 풀어야", url="f2", source="경향신문", importance=5),
        Article(title="[사설]막 오른 판사회의, 사법 신뢰 훼손 성찰도 함께 가야", url="f3", source="경향신문", summary="조희대 탄핵 논란", importance=4),
        Article(title="[칼럼] 중대재해처벌법 시행 4년, 현장의 과제", url="f4", source="한겨레", importance=4),
        Article(title="[기고] 산재 사망 줄이려면 안전 투자 늘려야", url="f5", source="경남일보", importance=4),
        Article(title="[전국 주요 신문 톱뉴스](26일 조간)", url="f6", source="구글알리미-경남정치", summary="탄핵 추진 관련 주요 신문 1면", importance=4),
        Article(title="진주시민행동, 조희대 대법원장 탄핵·내란 청산 촉구", url="f7", source="단디뉴스", importance=5),
        Article(title="정성호 \"조희대 탄핵, 민주당이 후과 책임져야\"…연일 신중론", url="f8", source="프레시안", importance=4),
        Article(title="'曺 탄핵추진' 파장 속 30일 모이는 법관 대표들…공동 입장 낼까 - 미주한국일보", url="f9", source="구글알리미", importance=4),
        Article(title="조희대 탄핵 추진에 법관들 대응 나설까…30일 대표회의 - 국제신문", url="f10", source="구글알리미", importance=4),
        Article(title="내일 법관대표회의…'조희대 탄핵' 반대 입장 낼까 - 미주중앙일보", url="f11", source="구글알리미", importance=4),
        Article(title="'조희대 탄핵 중단' 요구안, 30일 전국법관대표회의서 발의 예정 - 에포크타임스", url="f12", source="구글알리미", importance=4),
        Article(title="야당, 대법원장 탄핵안 발의 예정…여당 반발 전망", url="f13", source="구글알리미", importance=4),
        Article(title="민주당-진보 4당, 조희대 공동탄핵안 추진... 문구 조율중", url="f14", source="오마이뉴스", importance=4),
        Article(title="경남 시민단체, 중대재해 기업 엄벌 규탄 기자회견", url="f15", source="경남도민일보", importance=5),
    ]
    for art in false_alarms:
        assert is_urgent_article(art, **kwargs) is False, f"차단되어야 함: {art.title}"

    # 실제 긴급 사건 발생 기사 (제목에 촉구·규탄·우려가 함께 있어도 통과해야 함) → 전부 통과(True)
    real_events = [
        Article(title="학교비정규직 오늘 총파업… 경남 262개교 대체 급식", url="r1", source="경남신문", importance=5),
        Article(title="학교 비정규직 27일 총파업…급식·돌봄 차질 우려에 교육당국 비상 대응", url="r2", source="경향신문", importance=4),
        Article(title="철도노조 오늘 총파업 돌입…정부, 원만한 합의 촉구", url="r3", source="경향신문", importance=5),
        Article(title="창원 공장서 중대재해 발생…노동자 1명 사망, 노조 책임자 처벌 촉구", url="r4", source="경남도민일보", importance=5),
        Article(title="창원 컨테이너 적재장서 트레일러에 깔린 60대 사망", url="r5", source="구글알리미", summary="고용노동부 중대재해 조사 착수", importance=5),
        Article(title="거제 조선소 산재 사망 사고…하청노조 진상규명 규탄 집회", url="r6", source="거제신문", importance=5),
        Article(title="검찰, 전 경남지사 구속영장 청구…야당 엄정 수사 촉구", url="r7", source="경남도민일보", importance=5),
        Article(title="법원, 뇌물 혐의 현직 시장 구속영장 발부", url="r8", source="경남일보", importance=5),
        Article(title="국회, 대법원장 탄핵안 발의…여야 공방 격화", url="r9", source="한겨레", importance=4),
        Article(title="국회 본회의, 대법원장 탄핵안 가결…국민의힘 규탄", url="r10", source="경향신문", importance=5),
        Article(title="사측 직장폐쇄 단행…노조 철회 촉구", url="r11", source="매일노동뉴스", importance=5),
    ]
    for art in real_events:
        assert is_urgent_article(art, **kwargs) is True, f"통과되어야 함: {art.title}"


@pytest.mark.asyncio
async def test_run_alert_pipeline_blocks_editorial_and_statement_false_alarms(monkeypatch, tmp_path):
    """속보 파이프라인이 사설·시민단체 촉구 오발송은 막고, 실제 총파업 돌입 기사는 정상 발송한다."""
    editorial = Article(
        title="[사설] 철도노사, 총파업 전에 합의 길 찾아라",
        url="https://example.com/editorial-1",
        source="경남신문",
        importance=4,
        classified_ok=True,
    )
    statement = Article(
        title="진주시민행동, 조희대 대법원장 탄핵·내란 청산 촉구",
        url="https://example.com/statement-1",
        source="단디뉴스",
        importance=5,
        classified_ok=True,
    )
    real_strike = Article(
        title="철도노조 오늘 총파업 돌입…정부 대책 촉구",
        url="https://example.com/strike-1",
        source="매일노동뉴스",
        importance=5,
        classified_ok=True,
    )
    sent_batches = []

    async def spy_send(*args, **kwargs):
        return True

    storage = _patch_pipeline(monkeypatch, tmp_path, [editorial, statement, real_strike], spy_send)
    monkeypatch.setattr(main_module, "load_keywords", load_keywords)
    monkeypatch.setattr(
        main_module,
        "format_alert_message",
        lambda arts: (sent_batches.append([a.title for a in arts]), "alert")[1],
    )

    await run_alert_pipeline()

    assert sent_batches == [["철도노조 오늘 총파업 돌입…정부 대책 촉구"]]
    assert real_strike.url_hash in storage.get_seen_hashes()
    assert editorial.url_hash not in storage.get_seen_hashes()
    assert statement.url_hash not in storage.get_seen_hashes()
    assert editorial.url_hash in storage.get_alert_seen_hashes()
    assert statement.url_hash in storage.get_alert_seen_hashes()


def test_is_alert_quiet_hour_boundaries():
    """심야 방해금지 시간대(22:00~06:59 KST)는 True, 주간(07:00~21:59 KST)은 False를 반환한다."""
    quiet_cfg = {"start": 22, "end": 7}

    for hour, minute in ((22, 0), (23, 59), (0, 4), (3, 4), (6, 59)):
        dt = datetime(2026, 12, 8, hour, minute, tzinfo=KST)
        assert is_alert_quiet_hour(dt, quiet_cfg) is True, f"심야 차단되어야 함: {hour:02d}:{minute:02d}"

    for hour, minute in ((7, 0), (14, 0), (21, 59)):
        dt = datetime(2026, 12, 8, hour, minute, tzinfo=KST)
        assert is_alert_quiet_hour(dt, quiet_cfg) is False, f"주간 통과되어야 함: {hour:02d}:{minute:02d}"

    # UTC 시각을 넘겨도 KST로 변환해 정확히 판정한다 (13:30 UTC == 22:30 KST → 심야)
    assert is_alert_quiet_hour(datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc), quiet_cfg) is True
    # 05:00 UTC == 14:00 KST → 주간
    assert is_alert_quiet_hour(datetime(2026, 12, 8, 5, 0, tzinfo=timezone.utc), quiet_cfg) is False
    # 설정이 없거나 start==end면 비활성화
    assert is_alert_quiet_hour(datetime(2026, 12, 8, 3, 0, tzinfo=KST), None) is False
    assert is_alert_quiet_hour(datetime(2026, 12, 8, 3, 0, tzinfo=KST), {"start": 0, "end": 0}) is False


@pytest.mark.asyncio
async def test_run_alert_pipeline_skips_during_quiet_hours_without_collecting_or_classifying(
    monkeypatch, tmp_path
):
    """심야 방해금지 시간대(03:04 KST)에는 수집·분류·발송 없이 즉시 종료해 AI 비용을 아낀다."""
    called = []
    art = _urgent_article("https://example.com/night-urgent")
    _patch_pipeline(monkeypatch, tmp_path, [art], _send_true)
    monkeypatch.setattr(main_module, "load_keywords", load_keywords)
    monkeypatch.setattr(main_module, "get_now_kst", lambda: datetime(2026, 12, 8, 3, 4, tzinfo=KST))
    monkeypatch.setattr(main_module, "collect_all", lambda **kwargs: (called.append("collect"), [art])[1])
    monkeypatch.setattr(main_module, "scrape_all", lambda **kwargs: (called.append("scrape"), [])[1])
    monkeypatch.setattr(
        main_module, "classify_articles", lambda a, k: (called.append("classify"), (a, 0, 0))[1]
    )

    async def spy_send(*args, **kwargs):
        called.append("send")
        return True

    monkeypatch.setattr(main_module, "send_telegram", spy_send)
    await run_alert_pipeline()

    assert called == []


def test_is_urgent_article_blocks_impeachment_reactions_and_allows_real_events_1208():
    """법원·정치권 탄핵 반발·공동입장 기사는 제외하고, 탄핵안 발의/가결·중대재해 사망·총파업 돌입은 통과한다."""
    settings = load_keywords()
    kwargs = dict(
        urgent_keywords=settings["urgent_keywords"],
        exclude_phrases=settings["urgent_exclude_phrases"],
        exclude_title_keywords=settings["urgent_exclude_title_keywords"],
        soft_exclude_title_keywords=settings["urgent_soft_exclude_title_keywords"],
        confirmed_event_keywords=settings["urgent_confirmed_event_keywords"],
    )

    reactions = [
        Article(title="‘조희대 탄핵’ 반기, 전국 확산", url="r_blk1", source="경향신문", importance=4),
        Article(
            title="曺 탄핵에 판사들 공동입장…'우려'서 '단호히 반대'로 수위 높여",
            url="r_blk2",
            source="한겨레",
            importance=4,
        ),
        Article(
            title="‘조희대 탄핵’ 반기, 전국 확산",
            url="r_blk3",
            source="경향신문",
            summary="야당의 탄핵안 발의 움직임에 법원 내부 반발이 커지고 있다.",
            importance=5,
        ),
    ]
    for art in reactions:
        assert is_urgent_article(art, **kwargs) is False, f"제외되어야 함: {art.title}"

    real_events = [
        Article(title="국회, 조희대 대법원장 탄핵안 발의", url="r_ok1", source="한겨레", importance=5),
        Article(title="국회 본회의, 대법원장 탄핵안 가결", url="r_ok2", source="경향신문", importance=5),
        Article(title="창원 공장서 중대재해 사망 사고 발생", url="r_ok3", source="경남도민일보", importance=5),
        Article(title="철도노조 오늘 총파업 돌입", url="r_ok4", source="매일노동뉴스", importance=5),
    ]
    for art in real_events:
        assert is_urgent_article(art, **kwargs) is True, f"통과되어야 함: {art.title}"


@pytest.mark.asyncio
async def test_run_alert_pipeline_blocks_48h_duplicate_topic_and_keeps_one_per_event(
    monkeypatch, tmp_path
):
    """최근 48시간 이미 발송한 속보와 같은 사건은 재발송하지 않고, 같은 회차 중복 후보도 대표 1건만 발송한다."""
    dup_of_recent = Article(
        title="조희대 대법원장 탄핵소추안 발의…사법부 긴장",
        url="https://example.com/dup-recent",
        source="경향신문",
        importance=4,
        classified_ok=True,
    )
    strike_best = Article(
        title="철도노조 오늘 총파업 돌입…전국 열차 감축 운행",
        url="https://example.com/strike-best",
        source="매일노동뉴스",
        summary="철도노조가 임금·안전 대책을 요구하며 오늘 오전 9시부터 총파업에 돌입했다. " * 3,
        importance=5,
        classified_ok=True,
    )
    strike_dup = Article(
        title="전국철도노조 총파업 돌입…정부 대책 촉구",
        url="https://example.com/strike-dup",
        source="한겨레",
        summary="짧은 요약",
        importance=4,
        classified_ok=True,
    )

    sent_batches: list[list[str]] = []

    async def spy_send(*args, **kwargs):
        return True

    storage = _patch_pipeline(
        monkeypatch, tmp_path, [dup_of_recent, strike_dup, strike_best], spy_send
    )
    # 12시간 전 이미 발송된 속보 기록
    storage.mark_alert_processed(
        "prev_sent_hash",
        "https://example.com/prev-impeachment",
        "국회, 조희대 대법원장 탄핵안 발의…여야 충돌",
        importance=5,
        sent_alert=True,
    )
    monkeypatch.setattr(main_module, "load_keywords", load_keywords)
    monkeypatch.setattr(
        main_module,
        "format_alert_message",
        lambda arts: (sent_batches.append([a.title for a in arts]), "alert")[1],
    )

    await run_alert_pipeline()

    # 탄핵 중복은 차단되고, 총파업 2건 중 대표 1건(strike_best)만 발송된다
    assert sent_batches == [[strike_best.title]]
    assert strike_best.url_hash in storage.get_seen_hashes()
    assert dup_of_recent.url_hash not in storage.get_seen_hashes()
    assert strike_dup.url_hash not in storage.get_seen_hashes()

    # 중복 제외된 2건 모두 alert_seen에 sent_alert=0으로 기록돼 재분류·재발송을 막는다
    with sqlite3.connect(storage.db_path) as conn:
        rows = dict(conn.execute("SELECT url_hash, sent_alert FROM alert_seen").fetchall())
    assert rows[strike_best.url_hash] == 1
    assert rows[dup_of_recent.url_hash] == 0
    assert rows[strike_dup.url_hash] == 0


def test_filter_duplicate_urgent_articles_keeps_distinct_incidents():
    """서로 다른 지역·사건의 속보는 중복으로 오판하지 않고 모두 유지한다."""
    a1 = Article(title="창원 공장서 중대재해 사망 사고", url="u1", source="도민일보", importance=5)
    a2 = Article(title="거제 조선소 중대재해 사망 사고", url="u2", source="거제신문", importance=5)
    to_send, skipped = filter_duplicate_urgent_articles(
        [a1, a2],
        recent_alert_titles=["철도노조 오늘 총파업 돌입"],
    )
    assert [a.url for a in to_send] == ["u1", "u2"]
    assert skipped == []


def test_matches_urgent_keywords_checks_text_without_importance():
    """matches_urgent_keywords는 AI 분류 전(importance=0)에도 속보 텍스트 조건만 정확히 판정한다."""
    settings = load_keywords()
    kwargs = dict(
        urgent_keywords=settings["urgent_keywords"],
        exclude_phrases=settings["urgent_exclude_phrases"],
        exclude_title_keywords=settings["urgent_exclude_title_keywords"],
        soft_exclude_title_keywords=settings["urgent_soft_exclude_title_keywords"],
        confirmed_event_keywords=settings["urgent_confirmed_event_keywords"],
    )

    candidate = Article(title="창원 공장서 중대재해 발생…노동자 사망", url="u_c", source="도민일보", importance=0)
    normal = Article(title="경남도 내년 예산안 설명회 개최", url="u_n", source="도민일보", importance=0)
    editorial = Article(title="[사설] 총파업 전에 대화로 풀어야", url="u_e", source="경향신문", importance=0)
    prevention = Article(
        title="경남도 산업안전 간담회",
        url="u_p",
        source="도민일보",
        summary="중대재해예방 유공자를 격려했다.",
        importance=0,
    )

    assert matches_urgent_keywords(candidate, **kwargs) is True
    assert is_urgent_article(candidate, **kwargs, check_importance=False) is True
    assert is_urgent_article(candidate, **kwargs) is False  # importance=0 < 4

    assert matches_urgent_keywords(normal, **kwargs) is False
    assert matches_urgent_keywords(editorial, **kwargs) is False
    assert matches_urgent_keywords(prevention, **kwargs) is False


@pytest.mark.asyncio
async def test_run_alert_pipeline_skips_ai_when_no_urgent_keyword_candidates(monkeypatch, tmp_path):
    """속보 키워드 후보가 0건이면 AI 분류를 호출하지 않고 비후보만 alert_seen(importance=0)에 기록한다."""
    normal1 = Article(title="창원시 버스 노선 개편", url="https://example.com/n1", source="경남도민일보")
    normal2 = Article(
        title="[사설] 철도노사 총파업 전에 합의해야",
        url="https://example.com/n2",
        source="경향신문",
    )
    classify_called = []

    storage = _patch_pipeline(monkeypatch, tmp_path, [normal1, normal2], _send_true)
    monkeypatch.setattr(main_module, "load_keywords", load_keywords)
    monkeypatch.setattr(
        main_module,
        "classify_articles",
        lambda arts, key: (classify_called.append(arts), (arts, 0, 0))[1],
    )

    await run_alert_pipeline()

    # AI 분류가 단 한 번도 호출되지 않아야 한다
    assert classify_called == []
    # 정기 브리핑 수집에 영향이 없도록 seen 테이블에는 넣지 않는다
    assert storage.get_seen_hashes() == set()
    # 비후보는 alert_seen에 importance=0, sent_alert=0으로 기록된다
    with sqlite3.connect(storage.db_path) as conn:
        rows = {
            url_hash: (importance, sent_alert)
            for url_hash, importance, sent_alert in conn.execute(
                "SELECT url_hash, importance, sent_alert FROM alert_seen"
            ).fetchall()
        }
    assert rows == {
        normal1.url_hash: (0, 0),
        normal2.url_hash: (0, 0),
    }


@pytest.mark.asyncio
async def test_run_alert_pipeline_classifies_only_keyword_candidates_and_records_dropped(
    monkeypatch, tmp_path
):
    """속보 키워드 후보만 AI 분류에 넘기고, 4점 미만 탈락 후보도 alert_seen에 기록한다."""
    non_candidate = Article(
        title="김해시 내년도 문화행사 일정 공개",
        url="https://example.com/non-cand",
        source="김해뉴스",
    )
    low_score_cand = Article(
        title="중대재해 토론회 개최 안내",
        url="https://example.com/low-cand",
        source="경남도민일보",
        importance=3,
        classified_ok=True,
    )
    real_urgent = Article(
        title="창원 공장서 중대재해 사망 사고 발생",
        url="https://example.com/real-cand",
        source="경남도민일보",
        importance=5,
        classified_ok=True,
    )
    classified_titles: list[str] = []
    sent_batches: list[list[str]] = []

    storage = _patch_pipeline(
        monkeypatch, tmp_path, [non_candidate, low_score_cand, real_urgent], _send_true
    )
    monkeypatch.setattr(main_module, "load_keywords", load_keywords)

    def spy_classify(arts, key):
        classified_titles.extend(a.title for a in arts)
        return arts, 100, 20

    monkeypatch.setattr(main_module, "classify_articles", spy_classify)
    monkeypatch.setattr(
        main_module,
        "format_alert_message",
        lambda arts: (sent_batches.append([a.title for a in arts]), "alert")[1],
    )

    await run_alert_pipeline()

    # 비후보는 AI 분류에서 빠지고, 후보 2건만 분류에 넘어간다
    assert classified_titles == [low_score_cand.title, real_urgent.title]
    # 최종 발송은 4점 이상인 real_urgent 1건만
    assert sent_batches == [[real_urgent.title]]
    # seen에는 발송 성공한 real_urgent만 기록 (비후보·탈락 후보는 정기 브리핑 대상 유지)
    assert storage.get_seen_hashes() == {real_urgent.url_hash}

    with sqlite3.connect(storage.db_path) as conn:
        rows = {
            url_hash: (importance, sent_alert)
            for url_hash, importance, sent_alert in conn.execute(
                "SELECT url_hash, importance, sent_alert FROM alert_seen"
            ).fetchall()
        }
    assert rows == {
        non_candidate.url_hash: (0, 0),
        low_score_cand.url_hash: (3, 0),
        real_urgent.url_hash: (5, 1),
    }


def test_urgent_keywords_include_passage_and_suspension_1211():
    """12/11 보강: 탄핵안 통과·탄핵소추안 통과·직무정지가 속보 키워드에 포함되고 반응 제외 규칙은 유지된다."""
    settings = load_keywords()
    urgent_kw = settings["urgent_keywords"]
    for kw in ("탄핵안 통과", "탄핵소추안 통과", "직무정지"):
        assert kw in urgent_kw

    kwargs = dict(
        urgent_keywords=urgent_kw,
        exclude_phrases=settings["urgent_exclude_phrases"],
        exclude_title_keywords=settings["urgent_exclude_title_keywords"],
        soft_exclude_title_keywords=settings["urgent_soft_exclude_title_keywords"],
        confirmed_event_keywords=settings["urgent_confirmed_event_keywords"],
    )

    passed = Article(
        title="[속보] 사상 초유의 ‘대법원장 탄핵안’ 국회 통과···조희대 즉시 직무정지",
        url="https://example.com/impeach-pass",
        source="경향신문",
        importance=5,
    )
    passed_with_reaction = Article(
        title="대법원장 탄핵소추안 통과·즉시 직무정지…국민의힘 반발",
        url="https://example.com/impeach-pass-react",
        source="한겨레",
        importance=5,
    )
    reaction_only = Article(
        title="‘조희대 탄핵’ 반기, 법관 반발 전국 확산",
        url="https://example.com/impeach-react",
        source="경향신문",
        importance=4,
    )

    assert is_urgent_article(passed, **kwargs) is True
    assert is_urgent_article(passed_with_reaction, **kwargs) is True
    assert is_urgent_article(reaction_only, **kwargs) is False


def test_filter_duplicate_urgent_prefers_confirmed_stage_and_allows_stage_transition():
    """같은 회차 발의(긴 본문) vs 국회 통과·직무정지(짧은 본문)에서 확정 단계를 채택하고, 예비→확정 전환만 허용한다."""
    proposal_long = Article(
        title="과반 여권, 조희대 대법원장 탄핵소추안 발의",
        url="https://example.com/impeach-proposal",
        source="한겨레",
        summary="여권 의원들이 대법원장 탄핵소추안을 발의하고 국회 의안과에 제출했다. " * 6,
        importance=5,
    )
    passed_short = Article(
        title="[속보] 사상 초유의 ‘대법원장 탄핵안’ 국회 통과···조희대 즉시 직무정지",
        url="https://example.com/impeach-passed",
        source="경향신문",
        summary="국회 본회의 통과.",
        importance=5,
    )

    # 1. 같은 회차: 발의(긴 요약)보다 국회 통과·직무정지(짧은 요약)를 우선 채택
    to_send, skipped = filter_duplicate_urgent_articles([proposal_long, passed_short], [])
    assert [a.url for a in to_send] == [passed_short.url]
    assert [a.url for a in skipped] == [proposal_long.url]

    # 2. 앞서 발의 발송 후 국회 통과·직무정지 도착 → 예비→확정 전환이므로 통과
    to_send_trans, skipped_trans = filter_duplicate_urgent_articles(
        [passed_short],
        recent_alert_titles=[proposal_long.title],
    )
    assert [a.url for a in to_send_trans] == [passed_short.url]
    assert skipped_trans == []

    # 3. 국회 통과 발송 후 발의 또는 또 다른 국회 통과·가결 보도 → 중복 차단
    passed_another = Article(
        title="조희대 대법원장 탄핵소추안 국회 가결…헌정 사상 첫 직무정지",
        url="https://example.com/impeach-passed-2",
        source="오마이뉴스",
        importance=5,
    )
    to_send_blk, skipped_blk = filter_duplicate_urgent_articles(
        [proposal_long, passed_another],
        recent_alert_titles=[passed_short.title],
    )
    assert to_send_blk == []
    assert {a.url for a in skipped_blk} == {proposal_long.url, passed_another.url}

    # 4. '구속영장 청구'(예비)와 '구속영장 발부'(확정), '돌입 예고'(예비)와 '돌입'(확정)도 정확히 구분
    warrant_req = Article(
        title="검찰, 전 경남지사 구속영장 청구",
        url="https://example.com/warrant-req",
        source="경남도민일보",
        summary="상세 설명 " * 20,
        importance=5,
    )
    warrant_issued = Article(
        title="법원, 전 경남지사 구속영장 발부",
        url="https://example.com/warrant-issued",
        source="경남신문",
        summary="짧음",
        importance=5,
    )
    to_send_w, skipped_w = filter_duplicate_urgent_articles([warrant_req, warrant_issued], [])
    assert [a.url for a in to_send_w] == [warrant_issued.url]
    assert [a.url for a in skipped_w] == [warrant_req.url]

    # 예비(구속영장 청구) 기발송 후 확정(구속영장 발부) → 통과
    to_send_w2, _ = filter_duplicate_urgent_articles(
        [warrant_issued],
        recent_alert_titles=[warrant_req.title],
    )
    assert [a.url for a in to_send_w2] == [warrant_issued.url]

    # 예비(총파업 돌입 예고) 기발송 후 확정(총파업 돌입) → 통과
    strike_preview = "철도노조 10일 총파업 돌입 예고"
    strike_start = Article(
        title="철도노조 오늘 총파업 돌입…전국 열차 감축",
        url="https://example.com/strike-start",
        source="매일노동뉴스",
        importance=5,
    )
    to_send_s, _ = filter_duplicate_urgent_articles(
        [strike_start],
        recent_alert_titles=[strike_preview],
    )
    assert [a.url for a in to_send_s] == [strike_start.url]


def test_산업현장_노동자_사망사고_교차조건_속보_감지_및_비산재_제외():
    """중대재해 고정 표현이 없어도 산업현장+사망·중상 제목이면 속보로 감지하고 비산재·해외·사설은 제외한다."""
    settings = load_keywords()
    cross_rules = settings.get("urgent_cross_rules", [])
    assert cross_rules

    kwargs = dict(
        urgent_keywords=settings["urgent_keywords"],
        exclude_phrases=settings["urgent_exclude_phrases"],
        exclude_title_keywords=settings["urgent_exclude_title_keywords"],
        soft_exclude_title_keywords=settings["urgent_soft_exclude_title_keywords"],
        confirmed_event_keywords=settings["urgent_confirmed_event_keywords"],
        urgent_cross_rules=cross_rules,
    )

    # 통과 사례 (12/16~12/17 실제 누락 사례)
    pass_titles = [
        "밀양 건설현장 벌목작업 중 나무에 깔린 40대 작업자 숨져",
        "밀양 창고 신축 현장서 벌목하던 40대 노동자 나무에 맞아 숨져(종합) - 연합뉴스",
        "HD현대삼호 하청노동자 사망, 질식사 우선 고려",
    ]
    for idx, title in enumerate(pass_titles):
        art = Article(
            title=title,
            url=f"https://example.com/industrial-pass-{idx}",
            source="연합뉴스",
            summary="현장 사고 경위를 조사하고 있다.",
            importance=4,
        )
        assert matches_urgent_keywords(art, **kwargs) is True, title
        assert is_urgent_article(art, **kwargs) is True, title

    # 제외 사례 (해수욕장 익사, 해외/군사, 사설, 교통사고 오탐 방지)
    exclude_titles = [
        "[사건] 거제 함목해수욕장 인근서 물에 빠진 60대 남성 숨져",
        "이스라엘군 포탄에 시리아 유엔시설 피격···네팔 평화유지군 2명 사망",
        "[사설] 건설현장 노동자 사망 막으려면",
        "밀양 공장 인근 도로 교통사고로 40대 노동자 숨져",
        "우크라이나 발전소 포격으로 작업자 2명 사망",
    ]
    for idx, title in enumerate(exclude_titles):
        art = Article(
            title=title,
            url=f"https://example.com/industrial-exclude-{idx}",
            source="연합뉴스",
            summary="",
            importance=5,
        )
        assert matches_urgent_keywords(art, **kwargs) is False, title
        assert is_urgent_article(art, **kwargs) is False, title


@pytest.mark.asyncio
async def test_run_alert_pipeline이_산업현장_사망_교차조건_속보를_발송한다(monkeypatch, tmp_path):
    """run_alert_pipeline이 keywords.yaml의 urgent_cross_rules로 산업현장 사망 속보를 선필터·발송한다."""
    real_settings = load_keywords()
    sent_batches: list[list[Article]] = []

    accident = Article(
        title="밀양 창고 신축 현장서 벌목하던 40대 노동자 나무에 맞아 숨져(종합) - 연합뉴스",
        url="https://example.com/miryang-worker-death",
        source="구글알리미-경남노동",
        summary="경남 밀양 창고 신축 현장에서 벌목 작업을 하던 노동자가 숨졌다.",
        importance=4,
        classified_ok=True,
    )
    non_accident = Article(
        title="[사건] 거제 함목해수욕장 인근서 물에 빠진 60대 남성 숨져",
        url="https://example.com/geoje-drowning",
        source="경남도민일보",
        summary="해수욕장 인근 해상 사고",
        importance=5,
        classified_ok=True,
    )

    storage = _patch_pipeline(monkeypatch, tmp_path, [accident, non_accident], _send_true)
    monkeypatch.setattr(main_module, "load_keywords", lambda: real_settings)

    def capture_format(arts):
        sent_batches.append(list(arts))
        return "alert"

    monkeypatch.setattr(main_module, "format_alert_message", capture_format)

    await run_alert_pipeline()

    assert len(sent_batches) == 1
    assert [a.url for a in sent_batches[0]] == [accident.url]
    assert accident.url_hash in storage.get_seen_hashes()
    assert non_accident.url_hash not in storage.get_seen_hashes()
    assert non_accident.url_hash in storage.get_alert_seen_hashes()


def test_filter_duplicate_urgent_checks_recent_briefing_titles_with_stage_exceptions():
    """정기 브리핑 기발송 사건의 속보 재발송은 막되, 예비→확정 및 중대재해 전개 전환 예외는 유지한다."""
    briefing_fatal = "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사"
    briefing_ongoing = "평택 위험물 보관 창고서 높이 20m 선반이 ‘쿵’ 노동자 2명 고립···소방 당국, 대응 1단계 발령"
    briefing_strike_preview = "철도노조 10일 총파업 돌입 예고"
    briefing_impeach_proposal = "국회, 조희대 대법원장 탄핵안 발의…여야 충돌"

    dup_alert_moneytoring = Article(
        title="한화오션 거제사업장 추락사고 조사와 사망 - 머니터링",
        url="https://moneytoring.ai/news/hanwha-fall",
        source="구글알리미-거제",
        importance=5,
    )
    dup_alert_kbs = Article(
        title="거제 한화오션에서 노동자 1명 작업 중 추락해 숨져 - KBS 뉴스",
        url="https://news.kbs.co.kr/news/hanwha-fall",
        source="구글알리미-거제",
        importance=5,
    )
    escalated_accident = Article(
        title="평택 창고 선반 붕괴로 노동자 2명 사망, 노동부 특별감독",
        url="https://example.com/pyeongtaek-fatal",
        source="한겨레",
        importance=5,
    )
    confirmed_strike = Article(
        title="철도노조 오늘 총파업 돌입…전국 열차 감축",
        url="https://example.com/rail-strike-now",
        source="매일노동뉴스",
        importance=5,
    )
    confirmed_impeach = Article(
        title="[속보] 대법원장 탄핵안 국회 통과…조희대 즉시 직무정지",
        url="https://example.com/impeach-pass-now",
        source="경향신문",
        importance=5,
    )
    distinct_accident = Article(
        title="창원 공장서 중대재해 사망 사고 발생",
        url="https://example.com/changwon-distinct",
        source="경남도민일보",
        importance=5,
    )

    to_send, skipped = filter_duplicate_urgent_articles(
        [
            dup_alert_moneytoring,
            dup_alert_kbs,
            escalated_accident,
            confirmed_strike,
            confirmed_impeach,
            distinct_accident,
        ],
        recent_alert_titles=[],
        recent_briefing_titles=[
            briefing_fatal,
            briefing_ongoing,
            briefing_strike_preview,
            briefing_impeach_proposal,
        ],
    )

    assert {a.url for a in to_send} == {
        escalated_accident.url,
        confirmed_strike.url,
        confirmed_impeach.url,
        distinct_accident.url,
    }
    assert {a.url for a in skipped} == {dup_alert_moneytoring.url, dup_alert_kbs.url}

    # 중대재해 진행/구조 중 → 추락사 확정 전환도 통과한다
    fall_confirmed = Article(
        title="성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
        url="https://example.com/hanwha-fall-confirmed",
        source="거제신문",
        importance=5,
    )
    to_send_fall, skipped_fall = filter_duplicate_urgent_articles(
        [fall_confirmed],
        recent_alert_titles=[],
        recent_briefing_titles=["거제 한화오션서 작업자 1명 추락 고립…소방 구조 중"],
    )
    assert [a.url for a in to_send_fall] == [fall_confirmed.url]
    assert skipped_fall == []


@pytest.mark.asyncio
async def test_run_alert_pipeline_blocks_duplicate_of_recent_briefing_but_allows_progression(
    monkeypatch, tmp_path
):
    """12/26 실사례: 최근 48시간 정기 브리핑 기발송 사건의 속보 중복은 막고 미발송·전개 전환 건은 정상 발송한다."""
    real_settings = load_keywords()
    sent_batches: list[list[str]] = []

    dup_of_briefing = Article(
        title="한화오션 거제사업장 추락사고 조사와 사망 - 머니터링",
        url="https://moneytoring.ai/news/hanwha-dup",
        source="구글알리미-거제",
        summary="한화오션 거제사업장 추락사고로 노동자가 사망해 조사가 진행 중이다.",
        importance=5,
        classified_ok=True,
    )
    accident_progression = Article(
        title="평택 창고 선반 붕괴로 노동자 2명 사망, 노동부 특별감독",
        url="https://example.com/pyeongtaek-fatal-2",
        source="한겨레",
        summary="고용노동부가 평택 창고 붕괴 중대재해 특별감독에 착수했다.",
        importance=5,
        classified_ok=True,
    )
    unsent_briefing_topic = Article(
        title="창원 공장서 중대재해 사망 사고 발생",
        url="https://example.com/changwon-unsent-topic",
        source="경남도민일보",
        summary="창원 공장 중대재해 발생.",
        importance=5,
        classified_ok=True,
    )

    storage = _patch_pipeline(
        monkeypatch,
        tmp_path,
        [dup_of_briefing, accident_progression, unsent_briefing_topic],
        _send_true,
    )
    monkeypatch.setattr(main_module, "load_keywords", lambda: real_settings)
    monkeypatch.setattr(
        main_module,
        "format_alert_message",
        lambda arts: (sent_batches.append([a.title for a in arts]), "alert")[1],
    )

    # 최근 정기 브리핑에서 실제 발송된(ai_summary 비어 있지 않음) 기사 2건 저장
    briefing_fatal = Article(
        title="성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
        url="https://www.geojenews.co.kr/news/hanwha-morning",
        source="거제신문",
        importance=5,
        ai_summary="거제 한화오션 조선소에서 작업 중이던 40대 노동자가 추락해 숨졌다.",
    )
    briefing_ongoing = Article(
        title="평택 위험물 보관 창고서 높이 20m 선반이 ‘쿵’ 노동자 2명 고립···소방 당국, 대응 1단계 발령",
        url="https://example.com/pyeongtaek-ongoing",
        source="경향신문",
        importance=5,
        ai_summary="평택 위험물 보관 창고에서 20m 선반이 무너져 노동자 2명이 고립돼 소방이 구조 중이다.",
    )
    # ai_summary가 비어 있는(정기 브리핑 미발송) 기사는 속보 차단 대상이 아님
    briefing_unsent = Article(
        title="창원 공장서 중대재해 사망 사고 발생",
        url="https://example.com/changwon-not-sent",
        source="경남신문",
        importance=3,
        ai_summary="",
    )
    storage.save_articles([briefing_fatal, briefing_ongoing, briefing_unsent], briefing_date="2026-12-26")

    await run_alert_pipeline()

    assert len(sent_batches) == 1
    assert set(sent_batches[0]) == {accident_progression.title, unsent_briefing_topic.title}
    assert dup_of_briefing.url_hash not in storage.get_seen_hashes()

    with sqlite3.connect(storage.db_path) as conn:
        rows = dict(conn.execute("SELECT url_hash, sent_alert FROM alert_seen").fetchall())
    assert rows[dup_of_briefing.url_hash] == 0
    assert rows[accident_progression.url_hash] == 1
    assert rows[unsent_briefing_topic.url_hash] == 1


@pytest.mark.asyncio
async def test_run_alert_pipeline_blocks_stale_untrusted_origin_article_and_allows_fresh_and_trusted(
    monkeypatch, tmp_path
):
    """속보 점검 경로도 비신뢰 수집처 14일 이상 옛날 원문은 AI 분류 전에 차단하고 13일 이내·신뢰 매체는 발송한다."""
    import sqlite3

    kbs_old = Article(
        title="창원 시내버스 총파업 돌입…준공영제 5년 갈등 - KBS 뉴스",
        url="https://www.google.com/url?url=https://news.kbs.co.kr/news/pc/view/view.do?ncd=8526579",
        source="구글알리미-창원",
        summary="창원 시내버스 총파업 돌입 소식",
        published_at=datetime(2026, 12, 27, 21, 15, 33),
        importance=5,
        classified_ok=True,
    )
    untrusted_15d = Article(
        title="김해 산단 공장 중대재해 발생 - 지역뉴스",
        url="https://www.google.com/url?url=https://example.com/gimhae-15d",
        source="구글알리미-김해",
        summary="입력 2026.12.13 김해 산단 중대재해 사고",
        published_at=datetime(2026, 12, 27, 20, 0, 0),
        importance=5,
        classified_ok=True,
    )
    untrusted_13d_fresh = Article(
        title="거제 조선소 중대재해 사고 발생 - 지역뉴스",
        url="https://www.google.com/url?url=https://example.com/geoje-13d",
        source="구글알리미-거제",
        summary="거제 조선소 중대재해 속보",
        published_at=datetime(2026, 12, 28, 8, 0, 0),
        importance=5,
        classified_ok=True,
    )
    trusted_article = Article(
        title="양산 공장 직장폐쇄 단행",
        url="https://www.idomin.com/news/articleView.html?idxno=99999",
        source="경남도민일보",
        summary="양산 공장 노사 갈등으로 직장폐쇄가 단행됐다.",
        published_at=datetime(2026, 12, 28, 8, 30, 0),
        origin_published_at=datetime(2026, 12, 1),
        importance=5,
        classified_ok=True,
    )

    storage = _patch_pipeline(
        monkeypatch,
        tmp_path,
        [kbs_old, untrusted_15d, untrusted_13d_fresh, trusted_article],
        _send_true,
    )
    monkeypatch.setattr(main_module, "get_now_kst", lambda: datetime(2026, 12, 28, 9, 0, tzinfo=KST))
    monkeypatch.setattr(
        main_module,
        "load_feeds",
        lambda: [{"name": "경남도민일보", "url": "https://idomin.com/rss", "trusted": True}],
    )
    monkeypatch.setattr(
        main_module,
        "load_keywords",
        lambda: {
            "urgent_keywords": ["총파업", "중대재해", "직장폐쇄"],
            "collect_exclude": {"max_origin_age_days": 14},
        },
    )

    enriched_urls: list[str] = []

    def fake_enrich(cands, **kwargs):
        for a in cands:
            enriched_urls.append(a.url)
            if a is kbs_old:
                a.origin_published_at = datetime(2026, 4, 3)
            elif a is untrusted_13d_fresh:
                a.origin_published_at = datetime(2026, 12, 15)

    classified_urls: list[str] = []

    def spy_classify(arts, _key):
        classified_urls.extend(a.url for a in arts)
        return arts, 10, 5

    sent_batches: list[list[str]] = []

    monkeypatch.setattr(main_module, "enrich_primary_articles_for_summary", fake_enrich)
    monkeypatch.setattr(main_module, "classify_articles", spy_classify)
    monkeypatch.setattr(
        main_module,
        "format_alert_message",
        lambda arts: (sent_batches.append([a.url for a in arts]), "alert")[1],
    )

    await run_alert_pipeline()

    # KBS 2026-04-03(원문 확인)과 15일 전 기사는 AI 분류·발송에서 제외, 13일 이내와 신뢰 매체만 통과
    assert kbs_old.url in enriched_urls
    assert untrusted_13d_fresh.url in enriched_urls
    assert trusted_article.url not in enriched_urls
    assert set(classified_urls) == {untrusted_13d_fresh.url, trusted_article.url}
    assert len(sent_batches) == 1
    assert set(sent_batches[0]) == {untrusted_13d_fresh.url, trusted_article.url}

    with sqlite3.connect(storage.db_path) as conn:
        rows = dict(conn.execute("SELECT url_hash, sent_alert FROM alert_seen").fetchall())
    assert rows[kbs_old.url_hash] == 0
    assert rows[untrusted_15d.url_hash] == 0
    assert rows[untrusted_13d_fresh.url_hash] == 1
    assert rows[trusted_article.url_hash] == 1


def test_keywords_yaml_defines_incident_dedupe_days_and_no_body_video_max_age():
    """config/keywords.yaml에 단발 사고 확장 중복 기간(5~7일)과 본문 없는 영상 경과 기준(24시간)이 설정돼 있다."""
    settings = load_keywords()
    assert 5 <= int(settings["incident_dedupe_days"]) <= 7
    assert int(settings["no_body_video_max_age_hours"]) == 24


@pytest.mark.asyncio
async def test_run_alert_pipeline_blocks_delayed_incident_after_48h_but_allows_new_milestone(
    monkeypatch, tmp_path
):
    """2026-12-28 실사례: 48시간이 지난 한화오션 추락사의 사흘 뒤 해사신문 지연 속보는 7일 기록으로 차단하고 압수수색·구속영장은 통과한다."""
    real_settings = load_keywords()
    sent_batches: list[list[str]] = []

    delayed_haesa = Article(
        title="한화오션 거제사업장서 원청 정규직 노동자 추락 사망…노사, 사고 원인 공방 - 해사신문",
        url="https://www.google.com/url?url=http://www.haesanews.com/news/articleView.html?idxno=154233",
        source="구글알리미-경남노동",
        summary="한화오션 거제사업장에서 원청 정규직 노동자가 추락 사망한 사고를 두고 노사 공방이 벌어지고 있다.",
        importance=5,
        classified_ok=True,
    )
    new_warrant = Article(
        title="검찰, 한화오션 거제사업장 추락사 책임자 구속영장 청구",
        url="https://www.idomin.com/news/articleView.html?idxno=20261229",
        source="경남도민일보",
        summary="검찰이 한화오션 거제사업장 중대재해 추락사 관련 책임자에 대해 구속영장을 청구했다.",
        importance=5,
        classified_ok=True,
    )
    distinct_incident = Article(
        title="충남 예산 예당산단 화학공장 폭발 사고로 1명 사망",
        url="https://www.ohmynews.com/NWS_Web/View/at_pg.aspx?CNTN_CD=A0003298322",
        source="오마이뉴스",
        summary="충남 예산 예당산단 화학공장에서 폭발 사고가 발생해 노동자 1명이 숨졌다.",
        importance=5,
        classified_ok=True,
    )

    storage = _patch_pipeline(
        monkeypatch,
        tmp_path,
        [delayed_haesa, new_warrant, distinct_incident],
        _send_true,
    )
    monkeypatch.setattr(main_module, "load_keywords", lambda: real_settings)
    monkeypatch.setattr(
        main_module,
        "load_feeds",
        lambda: [
            {"name": "경남도민일보", "url": "https://idomin.com/rss", "trusted": True},
            {"name": "오마이뉴스", "url": "https://ohmynews.com/rss", "trusted": True},
        ],
    )
    monkeypatch.setattr(
        main_module,
        "format_alert_message",
        lambda arts: (sent_batches.append([a.title for a in arts]), "alert")[1],
    )

    # 3일(72시간) 전 정기 브리핑·속보 발송 기록 삽입 (48시간 조회에는 안 걸리지만 7일 확장 조회에는 포함)
    three_days_ago = datetime.now() - timedelta(hours=72)
    three_days_iso = three_days_ago.isoformat()
    three_days_date = three_days_ago.strftime("%Y-%m-%d")
    with sqlite3.connect(storage.db_path) as conn:
        conn.execute(
            """INSERT INTO articles
               (url_hash, url, title, source, ai_summary, briefing_date, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                "hanwha_briefing_72h",
                "https://www.geojenews.co.kr/news/articleView.html?idxno=98552",
                "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
                "거제신문",
                "성탄절인 12월 25일 경남 거제시 한화오션 거제사업장에서 40대 노동자가 추락해 숨졌다.",
                three_days_date,
                three_days_iso,
            ),
        )
        conn.execute(
            """INSERT INTO alert_seen
               (url_hash, url, title, importance, sent_alert, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                "hanwha_alert_72h",
                "https://www.knnews.co.kr/news/articleView.php?idxno=1558342",
                "거제 조선소서 40대 노동자 추락해 숨져",
                5,
                1,
                three_days_iso,
            ),
        )
        conn.commit()

    # 48시간 조회만으로는 비어 있어야 이 테스트가 7일 확장 경로를 진짜 검증한다
    assert storage.get_recent_sent_titles(hours=48) == []
    assert storage.get_recent_sent_alert_titles(hours=48) == []

    await run_alert_pipeline()

    # 해사신문 지연 속보는 차단되고, 구속영장 청구(새 국면)와 예산 공장 폭발(별개 사고)만 발송된다
    assert len(sent_batches) == 1
    assert set(sent_batches[0]) == {new_warrant.title, distinct_incident.title}
    assert delayed_haesa.url_hash not in storage.get_seen_hashes()

    with sqlite3.connect(storage.db_path) as conn:
        rows = dict(conn.execute("SELECT url_hash, sent_alert FROM alert_seen").fetchall())
    assert rows[delayed_haesa.url_hash] == 0
    assert rows[new_warrant.url_hash] == 1
    assert rows[distinct_incident.url_hash] == 1
