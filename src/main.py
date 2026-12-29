"""
clipboard055 메인 파이프라인

전체 실행 흐름:
1. RSS 수집 (collect)
2. DB 중복 제거 (dedupe - seen 테이블)
3. 제목 유사도 중복 제거 (dedupe - 유사 제목)
4. 1차 분류 (classify - Claude Haiku 5.5)
5. 2차 요약 (summarize - Sonnet, 중요도 3점 이상)
6. 섹션 구성 (section_builder)
7. 텔레그램 발송 (telegram_push)
8. DB 기록 (storage - briefings)
"""

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import argparse

from dotenv import load_dotenv
from loguru import logger

from src.collect import (
    DEFAULT_MAX_ORIGIN_AGE_DAYS,
    Article,
    collect_all,
    deduplicate_by_url_hash,
    is_stale_origin_article,
    load_collect_exclude_rules,
    load_feeds,
)
from src.classify import classify_articles
from src.keyword_boost import apply_keyword_boost, apply_trusted_boost, load_keywords, prefilter_articles
from src.scrape import (
    JinaFetchStats,
    build_jina_failure_alert,
    enrich_primary_articles_for_summary,
    enrich_rss_articles_with_body,
    load_jina_alert_config,
    scrape_all,
)
from src.dedupe import (
    deduplicate_similar,
    filter_seen,
    is_duplicate_of_sent_title,
    is_forward_stage_progression,
    is_single_incident_article,
)
from src.section_builder import (
    DEFAULT_MAX_ITEMS,
    DEFAULT_MAX_OPINION_ITEMS,
    DEFAULT_MAX_PER_SECTION,
    DEFAULT_MIN_IMPORTANCE,
    DEFAULT_MIN_PER_SECTION,
    DEFAULT_NO_BODY_VIDEO_MAX_AGE_HOURS,
    DEFAULT_SIGUN_MAX_PER_REGION,
    DEFAULT_SIGUN_MAX_TOTAL,
    DEFAULT_SIGUN_MIN_PER_REGION,
    PHASE1_ACTIVE,
    _is_same_issue,
    build_sections,
    filter_unusable_groups,
    is_stale_no_body_video_article,
    replace_failed_primary_articles,
    revalidate_justice_party_sections,
)
from src.storage import (
    DEFAULT_INCIDENT_DEDUPE_DAYS,
    DEFAULT_RECENT_SENT_HOURS,
    Storage,
)
from src.summarize import summarize_articles
from src.telegram_push import (
    format_briefing,
    send_error_alert,
    send_telegram,
    format_alert_message,
    format_weekly_summary_message,
)
from src.jpnews_reader import read_statements, find_matching_statement
from src.jarchive_client import find_best_match as jarchive_find_match, JarchiveUnavailable
from src.issue_tracker import attach_issue_context
from src.weekly_summary import generate_weekly_summary


def prune_storage_safely(storage) -> None:
    """DB 정리 실패가 파이프라인 결과를 가리지 않도록 감서서 실행

    크기 관리 자체는 워크플로의 `scripts/prune_db.py` 단계에서도 보장한다.
    """
    try:
        storage.prune()
    except Exception as e:
        logger.warning(f"DB 정리 실패(무시하고 계속): {e}")


# ── 로거 설정 ─────────────────────────────────
def setup_logger():
    """로거 초기화"""
    logger.remove()  # 기본 핸들러 제거
    logger.add(
        sys.stderr,
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="<level>{level: <8}</level> | {message}",
    )

    # 파일 로그
    log_dir = Path(__file__).parent.parent / "logs"
    log_dir.mkdir(exist_ok=True)
    logger.add(
        log_dir / f"briefing_{datetime.now().strftime('%Y%m%d')}.log",
        level="DEBUG",
        rotation="1 day",
        retention="7 days",
        encoding="utf-8",
    )


# ── 비용 계산 ─────────────────────────────────
# 분류 Haiku 5.5: 입력 $0.10/M, 출력 $0.50/M (2026-12-20 확인, 프롬프트 10만 토큰 이하)
# 요약 Sonnet 5.5: 입력 $2.00/M, 출력 $10.00/M
# ※ 분류 입력 토큰은 캐시 할인까지 반영한 환산값으로 들어온다 (src/claude_api.py)
CLASSIFY_INPUT_COST_PER_TOKEN = 0.10 / 1_000_000
CLASSIFY_OUTPUT_COST_PER_TOKEN = 0.50 / 1_000_000
SONNET_INPUT_COST_PER_TOKEN = 2.00 / 1_000_000
SONNET_OUTPUT_COST_PER_TOKEN = 10.00 / 1_000_000

# 일일 비용 경고 임계값
DAILY_COST_WARNING = 1.5

# Step 5-b에서 빈 요약·구기사 제외 후 다음 순위 정상 기사로 보충하는 최대 반복 횟수
MAX_UNUSABLE_BACKFILL_ROUNDS = 2

# 한국 표준시 (KST = UTC+9)
KST = timezone(timedelta(hours=9))

# 속보 실제 사건 예외 판정 전 제목에서 먼저 걷어낼 예정·전망 복합 표현
# 예: "탄핵안 발의 예정"이 "탄핵안 발의" 예외에 잘못 걸리지 않게 방지한다.
URGENT_PLANNED_PHRASES = (
    "발의 예정",
    "추진 예정",
    "돌입 예정",
    "청구 예정",
)

# 속보 단계 분류 값: 결과 확정 단계(2) > 일반/중립(1) > 예비·추진 단계(0)
URGENT_STAGE_PRELIMINARY = 0
URGENT_STAGE_NEUTRAL = 1
URGENT_STAGE_CONFIRMED = 2

# 확정 키워드가 겉으로만 포함된 예비·심사 복합 표현 (확정 단계 판정 전에 먼저 걷어낸다)
# 예: "구속영장 청구"는 '구속' 글자가 들어 있지만 실제 의미는 예비 단계(청구)다.
URGENT_CONFIRMED_FALSE_POSITIVES: tuple[str, ...] = (
    "구속영장 청구",
    "구속영장 신청",
    "구속영장 심사",
    "구속영장 실질심사",
    "구속 전 피의자 심문",
    "구속심사",
    "돌입 예고",
    "돌입 예정",
    "돌입 추진",
    "통과 예고",
    "통과 예정",
    "통과 추진",
    "가결 예고",
    "가결 예정",
    "가결 추진",
)

# 결과 확정 단계 키워드 (같은 회차에서 예비 단계보다 우선 채택, 예비→확정 전환 시 재발송 허용)
URGENT_CONFIRMED_STAGE_KEYWORDS: tuple[str, ...] = (
    "통과",
    "가결",
    "직무정지",
    "인용",
    "기각",
    "구속영장 발부",
    "영장 발부",
    "구속",
    "타결",
    "잠정 합의",
    "잠정합의",
    "최종 합의",
    "최종합의",
    "파업 유보",
    "파업유보",
    "유보",
    "철회",
    "파업 종료",
    "파업 돌입",
    "총파업 돌입",
    "전면파업 돌입",
    "직장폐쇄 단행",
    "직장폐쇄 돌입",
)

# 예비·추진·예고 단계 키워드
URGENT_PRELIMINARY_STAGE_KEYWORDS: tuple[str, ...] = (
    "발의",
    "예고",
    "청구",
    "추진",
    "돌입 예고",
    "신청",
    "예정",
    "대비",
    "초읽기",
)


def _get_urgent_stage(title: str) -> int:
    """속보 제목의 사건 진행 단계를 판정한다 (확정=2 > 일반=1 > 예비=0).

    제목에 '구속영장 청구'·'돌입 예고'처럼 확정 단어가 포함된 예비 표현은 먼저 걷어낸 뒤
    확정 단계 여부를 검사해 예비 보도가 확정으로 오분류되지 않게 한다.
    """
    raw = (title or "").strip()
    if not raw:
        return URGENT_STAGE_NEUTRAL

    masked = raw
    for phrase in URGENT_CONFIRMED_FALSE_POSITIVES:
        masked = masked.replace(phrase, " ")

    if any(kw in masked for kw in URGENT_CONFIRMED_STAGE_KEYWORDS):
        return URGENT_STAGE_CONFIRMED
    if any(kw in raw for kw in URGENT_PRELIMINARY_STAGE_KEYWORDS):
        return URGENT_STAGE_PRELIMINARY
    return URGENT_STAGE_NEUTRAL


def _is_preliminary_to_confirmed_transition(new_title: str, prev_title: str) -> bool:
    """이미 발송된 속보가 예비 단계이고 새 속보가 결과 확정 단계로 전환됐는지 판정한다."""
    return (
        _get_urgent_stage(prev_title) == URGENT_STAGE_PRELIMINARY
        and _get_urgent_stage(new_title) == URGENT_STAGE_CONFIRMED
    )


def get_now_kst() -> datetime:
    """현재 한국 시각(KST)을 반환한다."""
    return datetime.now(KST)


def is_alert_quiet_hour(now_kst: datetime, quiet_hours: dict | None) -> bool:
    """현재 한국 시각(KST)이 속보 방해금지 시간대에 속하는지 판정한다.

    Args:
        now_kst: 기준 시각 (타임존이 있으면 KST로 변환, 없으면 KST로 간주)
        quiet_hours: {"start": 22, "end": 7} 형태 설정. 없거나 start==end면 비활성화(False).

    Returns:
        방해금지 시간대이면 True (수집·분류·발송 생략)
    """
    if not quiet_hours or "start" not in quiet_hours or "end" not in quiet_hours:
        return False
    start = int(quiet_hours["start"])
    end = int(quiet_hours["end"])
    if start == end:
        return False

    kst_dt = now_kst.astimezone(KST) if now_kst.tzinfo is not None else now_kst
    hour = kst_dt.hour
    if start > end:
        # 자정을 넘기는 야간 구간 (예: 22:00 ~ 06:59)
        return hour >= start or hour < end
    return start <= hour < end


def _is_same_alert_topic(
    article: Article,
    sent_title: str,
    sent_ai_summary: str = "",
) -> bool:
    """속보 후보 기사가 이미 발송된 속보·정기 브리핑(또는 같은 회차 대표 속보)과 같은 사건·주제인지 판정한다.

    - 이미 발송된 기사가 예비 단계(발의·예고·청구 등)이고 새 속보가 결과 확정 단계
      (통과·가결·직무정지·인용·기각·타결·유보·구속 등)로 전환된 경우는 중복 차단하지 않는다.
    - 이미 발송된 기사가 중대재해·사고 진행/구조 단계(고립·실종·매몰·구조)에서 사망 확인·행정조치로
      전환되거나, 단발 사고 기발송 후 압수수색·특별감독·구속영장·기소 등 중대한 새 국면으로 전환된
      경우도 중복 차단하지 않는다.
    """
    if _is_preliminary_to_confirmed_transition(article.title, sent_title):
        return False
    if is_forward_stage_progression(article.title, sent_title):
        return False
    if is_duplicate_of_sent_title(
        article.title,
        sent_title,
        summary=article.summary or "",
        sent_ai_summary=sent_ai_summary,
    ):
        return True
    sent_stub = Article(title=sent_title, url="", source="", summary=sent_ai_summary)
    return _is_same_issue(article, sent_stub)


def filter_duplicate_urgent_articles(
    urgent_articles: list[Article],
    recent_alert_titles: list[str],
    recent_briefing_titles: list[str] | None = None,
    recent_incident_articles: list[tuple[str, str]] | None = None,
) -> tuple[list[Article], list[Article]]:
    """속보 후보 중 최근 48시간(단발 사고는 5~7일) 이미 발송된 속보·정기 브리핑 주제 및 같은 회차 내 중복 사건을 걸러낸다.

    - 같은 회차 안에 같은 사건 후보가 여러 건 잡히면 중요도 → 결과 확정 단계(통과·가결·직무정지 등) →
      요약 길이 순으로 대표 1건을 우선 채택한다.
    - 이미 발송된 기사가 예비 단계이고 새 속보가 결과 확정 단계로 전환된 경우,
      중대재해·사고 진행/구조 단계에서 사망 확인·행정조치 단계로 전환된 경우,
      또는 단발 사고 기발송 후 압수수색·특별감독·구속영장·기소 등 중대한 새 국면으로 전환된 경우
      발송을 허용하며, 단순 사고 경위 재보도·지연 보도는 중복 차단한다.

    Returns:
        (발송할 속보 목록, 중복으로 제외된 속보 목록)
    """
    if not urgent_articles:
        return [], []

    # 중요도 → 결과 확정 단계(확정>일반>예비) → 요약 길이 순으로 대표 우선 채택
    ordered = sorted(
        urgent_articles,
        key=lambda a: (
            a.importance,
            _get_urgent_stage(a.title),
            len((a.summary or "").strip()),
        ),
        reverse=True,
    )

    to_send: list[Article] = []
    skipped_duplicates: list[Article] = []
    seen_titles: list[str] = list(recent_alert_titles)
    if recent_briefing_titles:
        seen_titles.extend(recent_briefing_titles)
    incident_entries: list[tuple[str, str]] = list(recent_incident_articles or [])

    for article in ordered:
        is_dup = any(_is_same_alert_topic(article, prev_title) for prev_title in seen_titles)
        if (
            not is_dup
            and incident_entries
            and is_single_incident_article(article.title, article.summary or "")
        ):
            is_dup = any(
                _is_same_alert_topic(article, prev_title, prev_summary)
                for prev_title, prev_summary in incident_entries
            )
        if is_dup:
            skipped_duplicates.append(article)
            logger.info(f"중복 속보 제외: {article.title[:50]}")
            continue
        to_send.append(article)
        seen_titles.append(article.title)

    return to_send, skipped_duplicates


def calculate_cost(
    classify_in: int, classify_out: int, sonnet_in: int, sonnet_out: int
) -> float:
    """토큰 사용량에서 비용 계산 (USD)"""
    return (
        classify_in * CLASSIFY_INPUT_COST_PER_TOKEN
        + classify_out * CLASSIFY_OUTPUT_COST_PER_TOKEN
        + sonnet_in * SONNET_INPUT_COST_PER_TOKEN
        + sonnet_out * SONNET_OUTPUT_COST_PER_TOKEN
    )


def _matches_urgent_cross_rules(
    title: str,
    cross_rules: list[dict] | None,
) -> bool:
    """기사 제목이 산업현장 노동자 사망·중상 등 속보 교차 조건에 맞는지 검사한다.

    각 규칙의 subjects(대상/현장 단어) 중 하나 이상과 incidents(사망/중상 단어) 중
    하나 이상이 제목에 함께 나오면 True. 단, exclude_keywords(교통사고·익사·자살·범죄·
    군사/해외 등 비산재 오탐 단어)가 제목에 있으면 해당 규칙에서 제외한다.
    """
    if not title or not cross_rules:
        return False
    for rule in cross_rules:
        if not isinstance(rule, dict):
            continue
        subjects = [kw for kw in rule.get("subjects", []) if kw]
        incidents = [kw for kw in rule.get("incidents", []) if kw]
        if not subjects or not incidents:
            continue
        excludes = [kw for kw in rule.get("exclude_keywords", []) if kw]
        if excludes and any(kw in title for kw in excludes):
            continue
        if any(kw in title for kw in subjects) and any(kw in title for kw in incidents):
            return True
    return False


def matches_urgent_keywords(
    article: Article,
    urgent_keywords: list[str],
    exclude_phrases: list[str] | None = None,
    exclude_title_keywords: list[str] | None = None,
    soft_exclude_title_keywords: list[str] | None = None,
    confirmed_event_keywords: list[str] | None = None,
    urgent_cross_rules: list[dict] | None = None,
) -> bool:
    """중요도 점수와 무관하게 기사가 속보 텍스트 조건을 만족하는지 검사한다.

    - 제목에 행사·시상·교육·사설·칼럼·신문 요약 키워드(exclude_title_keywords)가 있으면 무조건 제외한다.
    - 제목에 단순 발언·촉구·전망 키워드(soft_exclude_title_keywords)가 있으면 제외한다.
      단, 제목에 실제 긴급 사건 발생 표현(confirmed_event_keywords: 총파업 돌입, 산재 사망,
      구속영장 청구/발부, 탄핵안 발의/가결 등 — '발의 예정' 등 예정 표현 제외)이 함께 있으면 예외로 허용한다.
    - 제목+요약에서 예방·교육 복합 표현(exclude_phrases)을 먼저 걷어낸 뒤
      속보 긴급 키워드(urgent_keywords)가 남아 있거나,
      제목이 속보 교차 조건(urgent_cross_rules)을 만족하면 후보로 인정한다.
    """
    if not urgent_keywords and not urgent_cross_rules:
        return False
    title = article.title or ""
    if exclude_title_keywords and any(kw in title for kw in exclude_title_keywords):
        return False
    if soft_exclude_title_keywords and any(kw in title for kw in soft_exclude_title_keywords):
        title_without_planned = title
        for planned in URGENT_PLANNED_PHRASES:
            title_without_planned = title_without_planned.replace(planned, " ")
        has_confirmed_event = bool(
            confirmed_event_keywords
            and any(ev in title_without_planned for ev in confirmed_event_keywords)
        )
        if not has_confirmed_event:
            return False
    if urgent_keywords:
        text = f"{title} {article.summary}"
        if exclude_phrases:
            for phrase in exclude_phrases:
                if phrase:
                    text = text.replace(phrase, " ")
        if any(kw in text for kw in urgent_keywords):
            return True
    return _matches_urgent_cross_rules(title, urgent_cross_rules)


def is_urgent_article(
    article: Article,
    urgent_keywords: list[str],
    exclude_phrases: list[str] | None = None,
    exclude_title_keywords: list[str] | None = None,
    soft_exclude_title_keywords: list[str] | None = None,
    confirmed_event_keywords: list[str] | None = None,
    urgent_cross_rules: list[dict] | None = None,
    *,
    check_importance: bool = True,
) -> bool:
    """속보 대상 기사인지 판정한다.

    - check_importance=True(기본값)이면 중요도 4점 이상이어야 한다.
    - 텍스트 조건 판정은 matches_urgent_keywords()와 동일 규칙을 사용한다.
    """
    if check_importance and article.importance < 4:
        return False
    return matches_urgent_keywords(
        article,
        urgent_keywords,
        exclude_phrases=exclude_phrases,
        exclude_title_keywords=exclude_title_keywords,
        soft_exclude_title_keywords=soft_exclude_title_keywords,
        confirmed_event_keywords=confirmed_event_keywords,
        urgent_cross_rules=urgent_cross_rules,
    )


# ── 분류 전멸 감지 ────────────────────────────────
def build_classify_failure_alert(total: int, ok: int) -> str | None:
    """분류 성공이 0건이면 관리자 경고 메시지를 만든다. 정상이면 None.

    크레딧 소진·API 장애 시 모든 기사가 분류 실패 → 브리핑이 조용히 누락된다.
    이때 관리자에게 DM으로 알려야 장애를 바로 알아챌 수 있다 (2026-07-02 사고 교훈).
    """
    if total > 0 and ok == 0:
        return (
            f"AI 분류 전멸: 기사 {total}건이 모두 분류에 실패했습니다.\n"
            "크레딧 소진 또는 Claude API 장애가 의심됩니다.\n"
            "platform.claude.com → 결제에서 크레딧 잔액을 확인하세요."
        )
    return None



def _sheet_fallback_match(
    high_articles: list[Article],
    statement_map: dict,
) -> None:
    """구글 시트에서 논평을 읽어 대응 필요 기사에 매칭한다 (대체 경로).

    jarchive 미설정이거나 접속 실패 시 사용.
    statement_map을 직접 수정한다.
    """
    jpnews_creds = os.environ.get("JPNEWS_SHEETS_CREDENTIALS", "")
    jpnews_sheet = os.environ.get("JPNEWS_SHEET_ID", "")
    if not (jpnews_creds and jpnews_sheet):
        logger.info("시트도 미설정 — 논평 매칭 없이 발송")
        return
    try:
        statements = read_statements(jpnews_creds, jpnews_sheet, months=6)
        matched = 0
        for art in high_articles:
            match = find_matching_statement(statements, art.category, art.title)
            if match:
                statement_map[art.url] = match
                matched += 1
        logger.info(f"시트 대체 매칭: 대응 필요 {len(high_articles)}건 / 매칭 {matched}건")
    except Exception as e:
        logger.warning(f"시트 논평 매칭도 실패 (브리핑은 계속): {e}")

# ── 메인 파이프라인 ──────────────────────────────
async def notify_jina_failures(
    jina_stats: JinaFetchStats, bot_token: str, admin_id: str
) -> None:
    """본문 가져오기(Jina) 대량 실패면 관리자에게 경고 DM (브리핑은 계속 진행)"""
    jina_ratio, jina_min_attempts = load_jina_alert_config()
    jina_alert = build_jina_failure_alert(
        jina_stats, failure_ratio=jina_ratio, min_attempts=jina_min_attempts
    )
    if jina_alert:
        logger.error(jina_alert)
        if admin_id:
            await send_error_alert(jina_alert, bot_token, admin_id)


async def run_pipeline():
    """브리핑 파이프라인 실행"""
    setup_logger()

    logger.info("=" * 50)
    logger.info("📰 clipboard055 브리핑 시작")
    logger.info(f"⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info("=" * 50)

    # 환경변수 로드
    load_dotenv()

    api_key = os.getenv("ANTHROPIC_API_KEY")
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    channel_id = os.getenv("TELEGRAM_CHANNEL_ID")
    admin_id = os.getenv("TELEGRAM_ADMIN_USER_ID", "")

    if not api_key:
        logger.error("ANTHROPIC_API_KEY가 설정되지 않았습니다 (분류·요약용)")
        sys.exit(1)
    if not bot_token or not channel_id:
        logger.error("TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHANNEL_ID가 설정되지 않았습니다")
        sys.exit(1)

    storage = Storage()

    try:
        # 신뢰 매체 목록 구성 (RSS: trusted 필드가 없거나 true인 매체 + 스크래핑 매체 전부)
        all_feeds = load_feeds()
        trusted_sources = {
            f["name"] for f in all_feeds
            if f.get("trusted", True) is True
        }
        # 스크래핑 매체도 신뢰 매체에 포함 (MBC경남, KNN, KBS경남 등)
        from src.scrape import load_scrape_config
        scrape_sources = load_scrape_config()
        for s in scrape_sources:
            trusted_sources.add(s["name"])
        logger.info(f"신뢰 매체: {len(trusted_sources)}개")

        # 1. RSS 수집 + 웹 스크래핑
        logger.info("📥 Step 1-a: RSS 수집")
        articles = collect_all(hours=24)

        logger.info("📥 Step 1-b: 웹 스크래핑 (경남 지역 매체)")
        jina_stats = JinaFetchStats()
        seen_hashes = storage.get_seen_hashes()
        scraped = scrape_all(jina_stats=jina_stats, skip_url_hashes=seen_hashes)
        articles.extend(scraped)

        # 본문 가져오기 대량 실패 알림은 RSS 매체 본문 가져오기(3-c)까지 합산해
        # 한 번만 보낸다. 중간에 기사가 없어 끝나도 finally에서 꼭 보낸다.
        try:
            if not articles:
                logger.warning("수집된 기사가 없습니다")
                return

            # URL 해시 기준 중복 제거 (RSS·스크래핑·구글알리미 간 겹치는 기사 통합, 원매체 우선)
            articles = deduplicate_by_url_hash(articles)

            total_collected = len(articles)

            # 2. DB 중복 제거
            logger.info("🔄 Step 2: 중복 제거")
            articles = filter_seen(articles, storage)

            if not articles:
                logger.info("새로운 기사가 없습니다")
                return

            # 3. 제목 유사도 중복 제거
            logger.info("🔗 Step 3: 유사 제목 중복 제��")
            settings = load_keywords()
            incident_dedupe_days = int(
                settings.get("incident_dedupe_days", DEFAULT_INCIDENT_DEDUPE_DAYS)
            )
            no_body_video_max_age_hours = int(
                settings.get(
                    "no_body_video_max_age_hours",
                    DEFAULT_NO_BODY_VIDEO_MAX_AGE_HOURS,
                )
            )
            recent_sent_articles = storage.get_recent_sent_articles()
            recent_incident_articles = (
                storage.get_recent_sent_incident_articles(days=incident_dedupe_days)
                if incident_dedupe_days > 0
                else []
            )
            articles = deduplicate_similar(
                articles,
                recent_articles=recent_sent_articles,
                recent_incident_articles=recent_incident_articles,
                trusted_sources=trusted_sources,
            )

            if not articles:
                logger.info("유사 중복 제거 후 기사가 없습니다")
                return

            logger.info(f"✨ 신규 기사: {len(articles)}건")

            # 3-b. 사전 키워드 필터 (구글 알리미 노이즈 제거)
            logger.info("🔍 Step 3-b: 사전 키워드 필터")
            articles, filtered_count = prefilter_articles(articles, trusted_sources)

            if not articles:
                logger.info("키워드 필터 후 기사가 없습니다")
                return

            # 3-c. RSS 매체 본문 가져오기 (feeds.yaml의 fetch_body 매체 — 한겨레·구글뉴스-경남도)
            # 제목 키워드 일치 여부와 무관하게 소개글이 비었거나 짧은 새 기사 전체의 본문 앞부분(500자)을 가져온다.
            # 가져온 본문은 분류·요약에만 쓰고 DB에는 남기지 않는다 (storage.py).
            # 앞선 스크래핑 단계에서 Jina 차단이 이미 감지됐으면 바로 직접 읽기로 진행한다.
            logger.info("📥 Step 3-c: RSS 매체 본문 가져오기")
            jina_stats.add(
                enrich_rss_articles_with_body(
                    articles,
                    skip_jina=jina_stats.circuit_opened,
                )
            )
            # 원문 HTML에서 오래된 과거 작성일이 확인된 비신뢰 수집처 옛날 기사와
            # 하루(기본 24시간) 넘은 본문 없는 영상 링크는 AI 분류 전에 제외한다
            now_kst = get_now_kst()
            exclude_cfg = load_collect_exclude_rules()
            max_origin_age_days = int(
                exclude_cfg.get("max_origin_age_days", DEFAULT_MAX_ORIGIN_AGE_DAYS)
            )
            fresh_articles: list[Article] = []
            stale_origin_dropped = 0
            stale_video_dropped = 0
            for article in articles:
                if is_stale_origin_article(
                    article,
                    max_age_days=max_origin_age_days,
                    now=now_kst,
                    trusted_sources=trusted_sources,
                ):
                    stale_origin_dropped += 1
                    continue
                if is_stale_no_body_video_article(
                    article,
                    max_age_hours=no_body_video_max_age_hours,
                    now=now_kst,
                ):
                    stale_video_dropped += 1
                    continue
                fresh_articles.append(article)
            if stale_origin_dropped > 0:
                logger.info(f"🕰️ 과거 작성 원문 기사 {stale_origin_dropped}건 제외")
            if stale_video_dropped > 0:
                logger.info(
                    f"🎬 {no_body_video_max_age_hours}시간 초과 본문 없는 영상 {stale_video_dropped}건 제외"
                )
            if stale_origin_dropped > 0 or stale_video_dropped > 0:
                articles = fresh_articles
                if not articles:
                    logger.info("과거 기사·노후 영상 제외 후 남은 기사가 없습니다")
                    return
        finally:
            await notify_jina_failures(jina_stats, bot_token, admin_id)

        # 4. 1차 분류 (Claude Haiku 5.5)
        logger.info("🏷️ Step 4: AI 분류 (Haiku)")
        articles, classify_in, classify_out = classify_articles(articles, api_key)

        # 4-b. 키워드 교차 매칭 가산 (지역명 × 카테고리 키워드)
        logger.info("🔍 Step 4-b: 키워드 교차 매칭 가산")
        articles = apply_keyword_boost(articles)

        # 4-c. 신뢰 매체 가산
        logger.info("⭐ Step 4-c: 신뢰 매체 가산")
        articles = apply_trusted_boost(articles, trusted_sources)

        # 4-d. 분류 성공 기사 seen 기록 (재수집 방지)
        # 분류에 성공한 기사는 발송 여부와 무관하게 여기서 "이미 봤음"으로 기록한다.
        # 이렇게 하면 발송이 실패해도 같은 기사를 다음 실행 때 다시 수집하지 않는다.
        # 단, 크레딧 장애 등으로 분류 실패한 기사(classified_ok=False)는 기록하지 않아
        # 다음 실행 때 다시 시도할 수 있게 한다(복구 가능).
        classified_ok = [a for a in articles if a.classified_ok]
        for article in classified_ok:
            storage.mark_seen(article.url_hash, article.url, article.title)
        logger.info(f"💾 Step 4-d: 분류 성공 {len(classified_ok)}건 seen 기록")

        # 4-e. 분류 전멸 감지 → 관리자 경고 DM
        # 전부 실패면 아래 단계를 진행해도 발송할 게 없으므로 여기서 알리고 종료한다.
        failure_alert = build_classify_failure_alert(
            total=len(articles), ok=len(classified_ok)
        )
        if failure_alert:
            logger.error(failure_alert)
            if admin_id:
                await send_error_alert(failure_alert, bot_token, admin_id)
            return

        # 4-f. 이슈 경과 맥락 부여
        logger.info("📋 Step 4-f: 이슈 경과 맥락 부여")
        articles = attach_issue_context(articles, storage)

        # 중요도 1점 제거
        articles = [a for a in articles if a.importance > 1]
        logger.info(f"중요도 2점 이상: {len(articles)}건")

        if not articles:
            logger.info("관련성 높은 기사가 없습니다")
            return

        # 5. 섹션 구성 — 같은 사건 묶기 + 분량 제한
        # 요약보다 먼저 한다. 발송할 묶음의 대표 기사만 요약하면 되므로 비용이 크게 준다.
        logger.info("📋 Step 5: 섹션 구성 (같은 사건 묶기 + 분량 제한)")
        min_importance = settings.get("min_importance", DEFAULT_MIN_IMPORTANCE)
        max_items = settings.get("max_items", DEFAULT_MAX_ITEMS)
        min_per_section = settings.get("min_per_section", DEFAULT_MIN_PER_SECTION)
        max_per_section = settings.get("max_per_section", DEFAULT_MAX_PER_SECTION)
        max_opinion_items = settings.get("max_opinion_items", DEFAULT_MAX_OPINION_ITEMS)
        opinion_config = settings.get("opinion_boost_cap")
        logger.info(
            f"발송 기준: 중요도 {min_importance}점 이상, "
            f"최대 {max_items}건, 섹션당 {min_per_section}~{max_per_section}건, "
            f"의견 기사 최대 {max_opinion_items}건"
        )
        # 경남 시군 소식(섹션 10) 설정 — 없으면 section_builder의 기본값
        sigun_min = settings.get("sigun_min_per_region", DEFAULT_SIGUN_MIN_PER_REGION)
        sigun_max = settings.get("sigun_max_per_region", DEFAULT_SIGUN_MAX_PER_REGION)
        sigun_max_total = settings.get("sigun_max_total", DEFAULT_SIGUN_MAX_TOTAL)
        logger.info(
            f"시군 소식: 지역마다 {sigun_min}~{sigun_max}건 (전체 최대 {sigun_max_total}건)"
        )
        build_kwargs = dict(
            active_sections=PHASE1_ACTIVE,
            min_importance=min_importance,
            max_items=max_items,
            min_per_section=min_per_section,
            max_per_section=max_per_section,
            sigun_regions=settings.get("sigun_regions"),
            sigun_min_per_region=sigun_min,
            sigun_max_per_region=sigun_max,
            sigun_max_total=sigun_max_total,
            sigun_exclusive_regions=settings.get("sigun_exclusive_regions"),
            max_opinion_items=max_opinion_items,
            opinion_config=opinion_config,
        )
        sections = build_sections(articles, **build_kwargs)

        if not sections:
            logger.info("활성 섹션에 배치된 기사가 없습니다")
            return

        for s in sections:
            logger.info(f"  {s.emoji} {s.name}: {len(s.groups)}건 (기사 {len(s.articles)}건)")

        # 5-b. 요약 직전 짧은 소개글·잘린 RSS(400자 미만) 대표 기사 본문 보완 + 본문 실패·구기사 제외 및 보충
        # 최종 발송 묶음의 대표 기사 중 요약문이 짧거나 잘린(400자 미만) 기사(유튜브·SNS 제외)는
        # 원문 앞부분(최대 500자)을 직접 읽어 Sonnet 요약 품질을 높인다.
        # 보완 후에도 본문 확보가 최종 실패해 본문이 100자 미만만 남은 비신뢰 구글 기사·옛날 원문 기사는
        # 묶음 내 정상 본문 기사로 대표를 교체하거나 반쪽 요약 발송 대신 제외하고,
        # 가능하면 같은 회차의 다음 순위 정상 기사로 보충한다.
        # 새로 채운 본문은 body_fetched=True로 표시해 seen.db에 저장하지 않는다 (저작권).
        max_origin_age_days = int(
            (settings.get("collect_exclude") or {}).get(
                "max_origin_age_days", DEFAULT_MAX_ORIGIN_AGE_DAYS
            )
        )
        enrich_fn = lambda cands: enrich_primary_articles_for_summary(
            cands,
            skip_jina=jina_stats.circuit_opened,
        )
        dropped_ids: set[int] = set()
        for backfill_round in range(MAX_UNUSABLE_BACKFILL_ROUNDS + 1):
            to_summarize = [g.primary for s in sections for g in s.groups]
            if backfill_round == 0:
                logger.info("📥 Step 5-b: 발송 대표 기사 짧은·잘린 본문 보완 (400자 미만)")
            else:
                logger.info(f"📥 Step 5-b 보충({backfill_round}차): 다음 순위 대표 기사 본문 보완")
            enrich_fn(to_summarize)
            enriched_primary_ids = {id(a) for a in to_summarize}
            replace_failed_primary_articles(
                sections,
                enrich_fn=enrich_fn,
                opinion_config=opinion_config,
            )
            sections, newly_dropped = filter_unusable_groups(
                sections,
                trusted_sources=trusted_sources,
                max_origin_age_days=max_origin_age_days,
                no_body_video_max_age_hours=no_body_video_max_age_hours,
                now=now_kst,
                opinion_config=opinion_config,
            )
            # 대표 교체로 새로 올라온 기사(예: 300자 RSS 관련 기사)도 400자 미만이면 본문을 보완하고
            # 보완 결과 원문 작성일이 오래된 비신뢰 기사로 드러나면 다시 정리한다
            promoted = [
                g.primary
                for s in sections
                for g in s.groups
                if id(g.primary) not in enriched_primary_ids
                and not getattr(g.primary, "body_fetched", False)
            ]
            if promoted:
                enrich_fn(promoted)
                sections, extra_dropped = filter_unusable_groups(
                    sections,
                    trusted_sources=trusted_sources,
                    max_origin_age_days=max_origin_age_days,
                    no_body_video_max_age_hours=no_body_video_max_age_hours,
                    now=now_kst,
                    opinion_config=opinion_config,
                )
                if extra_dropped:
                    newly_dropped.extend(extra_dropped)
            if not newly_dropped:
                break
            dropped_ids.update(id(a) for a in newly_dropped)
            if backfill_round >= MAX_UNUSABLE_BACKFILL_ROUNDS:
                break
            remaining_pool = [a for a in articles if id(a) not in dropped_ids]
            if not remaining_pool:
                sections = []
                break
            sections = build_sections(remaining_pool, **build_kwargs)
            if not sections:
                break

        if not sections:
            logger.info("본문 미확보·구기사 제외 후 발송할 기사가 없습니다")
            return

        # 5-c. 본문 보완 직후 정의당(justice_party)·연대정당(allied_parties) 오분류 재검증·섹션 재배치
        # 짧은 구글알리미 단계에서는 정당명이 가려져 있었으나 원문 확인 결과
        # 노동당·녹색당이거나 정의당·연대정당 무관 기사(진보당·조국혁신당·기본소득당·사회민주당 등 포함)인 경우
        # 연대정당 섹션 이동/제외 처리한다.
        sections = revalidate_justice_party_sections(sections)
        if not sections:
            logger.info("정당 분류 재검증 후 발송할 기사가 없습니다")
            return
        to_summarize = [g.primary for s in sections for g in s.groups]

        # 6. 2차 요약 (Sonnet) — 발송할 묶음의 대표 기사만 요약
        # 같은 사건 기사는 대표 하나만 요약하고, 나머지는 링크로만 붙는다.
        logger.info("📝 Step 6: AI 요약 (Sonnet)")
        logger.info(f"요약 대상: {len(to_summarize)}건 (발송 묶음의 대표 기사만)")
        monthly_cost = storage.get_monthly_cost()
        _summarized, sonnet_in, sonnet_out = summarize_articles(
            to_summarize, api_key, monthly_cost
        )
        # summarize_articles가 전달한 기사 객체를 그대로 바꾸므로,
        # sections 안의 기사에도 요약 결과가 반영된다.

        # 비용 계산
        cost = calculate_cost(classify_in, classify_out, sonnet_in, sonnet_out)
        logger.info(f"💰 오늘 비용: ${cost:.4f}")

        if cost > DAILY_COST_WARNING:
            logger.warning(f"⚠️ 일일 비용 경고! ${cost:.4f} > ${DAILY_COST_WARNING}")

        # 7. 논평 매칭 (대응 필요 기사에 참고 논평 연결)
        #    1순위: jarchive 검색 (뜻 검색 — 정확도 높음)
        #    2순위: 구글 시트 직접 읽기 (jarchive 접속 안 될 때 대체)
        logger.info("📌 Step 7: 논평 매칭")
        jarchive_url = os.environ.get("JARCHIVE_API_URL", "")
        statement_map = {}  # article URL → Statement/MatchedStatement

        # 대응 필요(high) 기사 목록 먼저 모으기
        high_articles = []
        for s in sections:
            for g in s.groups:
                art = g.primary
                if art.response_needed == "high":
                    high_articles.append(art)

        if not high_articles:
            logger.info("대응 필요(high) 기사 0건 — 논평 매칭 건너뜀")
        elif jarchive_url:
            # 1순위: jarchive 검색
            logger.info(f"jarchive 검색 시도 ({jarchive_url})")
            try:
                matched = 0
                for art in high_articles:
                    result = jarchive_find_match(jarchive_url, art.title, art.category)
                    if result:
                        statement_map[art.url] = result
                        matched += 1
                logger.info(f"대응 필요(high) {len(high_articles)}건 / jarchive 매칭 {matched}건")
            except JarchiveUnavailable as e:
                # jarchive 접속 실패 → 시트 대체
                logger.warning(f"jarchive 접속 실패 — 시트 대체 전환: {e}")
                statement_map = {}
                _sheet_fallback_match(high_articles, statement_map)
        else:
            # jarchive 미설정 → 기존 시트 방식
            _sheet_fallback_match(high_articles, statement_map)

        # 8. 텔레그램 발송
        logger.info("📤 Step 8: 텔레그램 발송")
        briefing_text = format_briefing(sections, total_collected, statement_map)
        sent = await send_telegram(
            briefing_text, bot_token, channel_id, parse_mode="HTML"
        )

        if not sent:
            logger.error("텔레그램 발송 실패")
            if admin_id:
                await send_error_alert("텔레그램 브리핑 발송 실패", bot_token, admin_id)

        # 8. DB 기록
        logger.info("💾 Step 8: 실행 기록 저장")
        today = datetime.now().strftime("%Y-%m-%d")

        # 처리한 기사를 seen에 기록 (안전망)
        # 대부분 Step 4-d에서 이미 기록됐지만, 분류 실패했어도 가산점으로
        # 브리핑에 포함돼 발송된 기사를 마저 기록한다. mark_seen은 중복 무시(IGNORE)라 안전하다.
        for article in articles:
            storage.mark_seen(article.url_hash, article.url, article.title)

        # 기사 개별 저장
        storage.save_articles(articles, briefing_date=today)

        # 브리핑 실행 기록 저장
        storage.save_briefing(
            date=today,
            article_count=len(articles),
            sent_telegram=sent,
            # DB 컬럼명은 초기 스키마(haiku_*) 유지 — 내용물은 분류 모델 토큰
            haiku_tokens_in=classify_in,
            haiku_tokens_out=classify_out,
            sonnet_tokens_in=sonnet_in,
            sonnet_tokens_out=sonnet_out,
            estimated_cost_usd=cost,
        )

    except Exception as e:
        logger.exception(f"파이프라인 오류: {e}")
        if admin_id and bot_token:
            await send_error_alert(f"파이프라인 오류: {e}", bot_token, admin_id)
        raise
    finally:
        # 오래된 레코드 정리 + DB 크기 관리 (git 100MB 제한 대비)
        # 오류로 중단돼도 DB는 반드시 상한 아래로 정리해 둔다 (커밋 단계는 always())
        prune_storage_safely(storage)

    logger.info("=" * 50)
    logger.info("✅ 브리핑 완료")
    logger.info("=" * 50)



async def run_alert_pipeline():
    """속보 점검 파이프라인 (중요도 4점 이상 긴급 사건 즉시 발송)"""
    setup_logger()

    now_kst = get_now_kst()
    logger.info("=" * 50)
    logger.info("🚨 clipboard055 속보 점검 시작")
    logger.info(f"⏰ {now_kst.strftime('%Y-%m-%d %H:%M:%S KST')}")
    logger.info("=" * 50)

    # 심야 방해금지 시간대에는 수집·분류·발송을 모두 건너뛰어 알림 피로와 AI 비용을 줄인다.
    settings = load_keywords()
    quiet_hours = settings.get("alert_quiet_hours")
    if is_alert_quiet_hour(now_kst, quiet_hours):
        logger.info(
            f"🌙 속보 심야 방해금지 시간대({quiet_hours['start']:02d}:00~{quiet_hours['end']:02d}:00 KST, "
            f"현재 {now_kst.strftime('%H:%M')} KST) — 수집·분류·발송을 건너뜁니다"
        )
        return

    load_dotenv()

    api_key = os.getenv("ANTHROPIC_API_KEY")
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    channel_id = os.getenv("TELEGRAM_CHANNEL_ID")
    admin_id = os.getenv("TELEGRAM_ADMIN_USER_ID", "")

    if not api_key or not bot_token or not channel_id:
        logger.error("필수 환경변수가 설정되지 않았습니다")
        return

    storage = Storage()

    try:
        all_feeds = load_feeds()
        trusted_sources = {f["name"] for f in all_feeds if f.get("trusted", True) is True}
        from src.scrape import load_scrape_config
        scrape_sources = load_scrape_config()
        for s in scrape_sources:
            trusted_sources.add(s["name"])

        # 이미 처리한 기사 해시 (정기 브리핑 seen + 이미 속보 점검한 alert_seen)
        # 스크래핑 단계에 미리 넘겨 이미 본 기사는 본문 읽기를 건너뛴다.
        seen_hashes = storage.get_seen_hashes() | storage.get_alert_seen_hashes()

        # 1. 수집
        articles = collect_all(hours=6)
        articles.extend(scrape_all(skip_url_hashes=seen_hashes))
        if not articles:
            logger.info("수집된 기사가 없습니다")
            return

        # URL 해시 기준 중복 제거 (원매체 직접 기사 우선)
        articles = deduplicate_by_url_hash(articles)

        # DB 중복 제거 (정기 브리핑 seen + 이미 속보 점검한 alert_seen)
        articles = [a for a in articles if a.url_hash not in seen_hashes]
        if not articles:
            logger.info("신규 기사가 없습니다")
            return

        # 제목 유사도 중복 제거
        articles = deduplicate_similar(articles)
        if not articles:
            return

        # 사전 키워드 필터
        articles, _ = prefilter_articles(articles, trusted_sources)
        if not articles:
            logger.info("키워드 필터 후 기사가 없습니다")
            return

        # 속보 텍스트 선필터링 — AI 분류 전에 속보 키워드 조건을 만족하는 후보만 추려 비용을 아낀다.
        # 비후보 기사는 AI 분류 없이 alert_seen에만 기록하고(seen에는 넣지 않아 정기 브리핑에 영향 없음) 건너뛴다.
        urgent_keywords = settings.get("urgent_keywords", [])
        urgent_cross_rules = settings.get("urgent_cross_rules", [])
        urgent_exclude_phrases = settings.get("urgent_exclude_phrases", [])
        urgent_exclude_title_keywords = settings.get("urgent_exclude_title_keywords", [])
        urgent_soft_exclude_title_keywords = settings.get("urgent_soft_exclude_title_keywords", [])
        urgent_confirmed_event_keywords = settings.get("urgent_confirmed_event_keywords", [])
        alert_dedupe_hours = int(settings.get("alert_dedupe_hours", DEFAULT_RECENT_SENT_HOURS))
        incident_dedupe_days = int(
            settings.get("incident_dedupe_days", DEFAULT_INCIDENT_DEDUPE_DAYS)
        )

        keyword_candidates: list[Article] = []
        non_candidates: list[Article] = []
        for article in articles:
            if matches_urgent_keywords(
                article,
                urgent_keywords,
                exclude_phrases=urgent_exclude_phrases,
                exclude_title_keywords=urgent_exclude_title_keywords,
                soft_exclude_title_keywords=urgent_soft_exclude_title_keywords,
                confirmed_event_keywords=urgent_confirmed_event_keywords,
                urgent_cross_rules=urgent_cross_rules,
            ):
                keyword_candidates.append(article)
            else:
                non_candidates.append(article)

        for article in non_candidates:
            storage.mark_alert_processed(
                article.url_hash, article.url, article.title, importance=0, sent_alert=False
            )

        logger.info(
            f"속보 키워드 선필터링: {len(articles)}건 중 후보 {len(keyword_candidates)}건 "
            f"(비후보 {len(non_candidates)}건 AI 분류 생략)"
        )
        if not keyword_candidates:
            logger.info("속보 후보 기사가 없어 AI 분류 없이 종료합니다")
            return

        # 비신뢰 수집처(구글 알리미·구글뉴스 등) 속보 후보는 원문 작성일(기본 14일 기준)을 확인해
        # 옛날 기사가 속보로 오발송되는 것을 AI 분류 전에 차단한다.
        max_origin_age_days = int(
            (settings.get("collect_exclude") or {}).get(
                "max_origin_age_days", DEFAULT_MAX_ORIGIN_AGE_DAYS
            )
        )
        stale_candidates: list[Article] = []
        fresh_candidates: list[Article] = []
        for article in keyword_candidates:
            if is_stale_origin_article(
                article,
                max_age_days=max_origin_age_days,
                now=now_kst,
                trusted_sources=trusted_sources,
            ):
                stale_candidates.append(article)
            else:
                fresh_candidates.append(article)

        untrusted_to_check = [
            a
            for a in fresh_candidates
            if a.source not in trusted_sources and a.origin_published_at is None
        ]
        if untrusted_to_check:
            enrich_primary_articles_for_summary(untrusted_to_check)
            remaining_candidates: list[Article] = []
            for article in fresh_candidates:
                if is_stale_origin_article(
                    article,
                    max_age_days=max_origin_age_days,
                    now=now_kst,
                    trusted_sources=trusted_sources,
                ):
                    stale_candidates.append(article)
                else:
                    remaining_candidates.append(article)
            fresh_candidates = remaining_candidates

        for stale in stale_candidates:
            storage.mark_alert_processed(
                stale.url_hash, stale.url, stale.title, importance=0, sent_alert=False
            )
        if stale_candidates:
            logger.info(
                f"🕰️ 과거 작성 원문 속보 후보 {len(stale_candidates)}건 제외 "
                f"(기준 {max_origin_age_days}일, alert_seen 미발송 기록)"
            )
        keyword_candidates = fresh_candidates
        if not keyword_candidates:
            logger.info("과거 작성 원문 제외 후 속보 후보 기사가 없어 AI 분류 없이 종료합니다")
            return

        # 후보 기사만 AI 분류 (Haiku) → 키워드·신뢰 매체 가산 → 중요도 4점 이상 최종 판정
        keyword_candidates, classify_in, classify_out = classify_articles(
            keyword_candidates, api_key
        )
        keyword_candidates = apply_keyword_boost(keyword_candidates)
        keyword_candidates = apply_trusted_boost(keyword_candidates, trusted_sources)

        # 중요도 4점 미만 등으로 탈락한 후보도 alert_seen에 기록 (미발송 상태, 재분류 방지)
        non_urgent = [
            a for a in keyword_candidates
            if a.classified_ok
            and not is_urgent_article(
                a,
                urgent_keywords,
                exclude_phrases=urgent_exclude_phrases,
                exclude_title_keywords=urgent_exclude_title_keywords,
                soft_exclude_title_keywords=urgent_soft_exclude_title_keywords,
                confirmed_event_keywords=urgent_confirmed_event_keywords,
                urgent_cross_rules=urgent_cross_rules,
            )
        ]
        for article in non_urgent:
            storage.mark_alert_processed(
                article.url_hash, article.url, article.title, article.importance, sent_alert=False
            )

        # 최종 속보 대상 추출 (중요도 4점 이상 포함)
        urgent_candidates = [
            a for a in keyword_candidates
            if is_urgent_article(
                a,
                urgent_keywords,
                exclude_phrases=urgent_exclude_phrases,
                exclude_title_keywords=urgent_exclude_title_keywords,
                soft_exclude_title_keywords=urgent_soft_exclude_title_keywords,
                confirmed_event_keywords=urgent_confirmed_event_keywords,
                urgent_cross_rules=urgent_cross_rules,
            )
        ]
        if not urgent_candidates:
            logger.info("속보 대상 기사가 없습니다")
            return

        # 최근 48시간(단발 사고는 최근 N일) 이미 발송된 속보·정기 브리핑 주제 및 같은 회차 내 중복 사건 차단 (대표 1건만 발송)
        recent_alert_titles = storage.get_recent_sent_alert_titles(hours=alert_dedupe_hours)
        recent_briefing_titles = storage.get_recent_sent_titles(hours=alert_dedupe_hours)
        recent_incident_articles = (
            storage.get_recent_sent_incident_articles(days=incident_dedupe_days)
            if incident_dedupe_days > 0
            else []
        )
        urgent_articles, duplicate_urgent = filter_duplicate_urgent_articles(
            urgent_candidates,
            recent_alert_titles,
            recent_briefing_titles=recent_briefing_titles,
            recent_incident_articles=recent_incident_articles,
        )
        for dup in duplicate_urgent:
            storage.mark_alert_processed(
                dup.url_hash, dup.url, dup.title, dup.importance, sent_alert=False
            )
        if duplicate_urgent:
            incident_note = (
                f"·단발 사고 {incident_dedupe_days}일"
                if incident_dedupe_days > 0
                else ""
            )
            logger.info(
                f"🔁 중복 속보 {len(duplicate_urgent)}건 발송 제외 "
                f"(최근 {alert_dedupe_hours}시간{incident_note} 속보·브리핑 발송·동일 회차 중복, alert_seen 미발송 기록)"
            )
        if not urgent_articles:
            logger.info("중복 속보 제외 후 발송할 속보 기사가 없습니다")
            return

        # 이슈 맥락 부여
        urgent_articles = attach_issue_context(urgent_articles, storage)

        logger.info(f"🚨 속보 대상 {len(urgent_articles)}건 발송 시도")
        alert_text = format_alert_message(urgent_articles)
        sent = await send_telegram(alert_text, bot_token, channel_id)

        if sent:
            for a in urgent_articles:
                storage.mark_alert_processed(
                    a.url_hash, a.url, a.title, a.importance, sent_alert=True
                )
                storage.mark_seen(a.url_hash, a.url, a.title)
            cost = calculate_cost(classify_in, classify_out, 0, 0)
            today = datetime.now().strftime("%Y-%m-%d")
            storage.save_briefing(
                date=today,
                article_count=len(urgent_articles),
                sent_telegram=True,
                haiku_tokens_in=classify_in,
                haiku_tokens_out=classify_out,
                estimated_cost_usd=cost,
            )
            logger.info("속보 알림 발송 완료")
        else:
            logger.error("속보 알림 텔레그램 발송 실패")

    except Exception as e:
        logger.exception(f"속보 파이프라인 오류: {e}")
        if admin_id and bot_token:
            await send_error_alert(f"속보 파이프라인 오류: {e}", bot_token, admin_id)
    finally:
        # 속보 모드만 실행되는 날에도 DB가 찌지 않도록 항상 정리
        prune_storage_safely(storage)


async def run_weekly_pipeline():
    """주간 요약 보고서 파이프라인"""
    setup_logger()

    logger.info("=" * 50)
    logger.info("📊 clipboard055 주간 요약 보고서 시작")
    logger.info(f"⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info("=" * 50)

    load_dotenv()

    api_key = os.getenv("ANTHROPIC_API_KEY")
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    channel_id = os.getenv("TELEGRAM_CHANNEL_ID")
    admin_id = os.getenv("TELEGRAM_ADMIN_USER_ID", "")

    if not api_key or not bot_token or not channel_id:
        logger.error("필수 환경변수가 설정되지 않았습니다 (ANTHROPIC_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHANNEL_ID)")
        return

    storage = Storage()

    try:
        summary_text, start_str, end_str, total_cnt, sonnet_in, sonnet_out = (
            generate_weekly_summary(storage, api_key, days=7)
        )

        if not summary_text:
            if total_cnt > 0:
                err_msg = (
                    f"주간 요약 생성 실패 (대상 기사 {total_cnt}건, "
                    f"기간 {start_str} ~ {end_str}). 실행 로그를 확인해 주세요."
                )
                logger.error(err_msg)
                if admin_id and bot_token:
                    await send_error_alert(err_msg, bot_token, admin_id)
            else:
                logger.warning("생성된 주간 요약 내용이 없습니다 (대상 기사 0건)")
            return

        msg_text = format_weekly_summary_message(
            summary_text, start_str, end_str, total_cnt
        )
        sent = await send_telegram(
            msg_text, bot_token, channel_id, parse_mode="HTML"
        )

        if sent:
            cost = calculate_cost(0, 0, sonnet_in, sonnet_out)
            today = datetime.now().strftime("%Y-%m-%d")
            storage.save_briefing(
                date=today,
                article_count=total_cnt,
                sent_telegram=True,
                sonnet_tokens_in=sonnet_in,
                sonnet_tokens_out=sonnet_out,
                estimated_cost_usd=cost,
            )
            logger.info("주간 요약 보고서 발송 완료")
        else:
            err_msg = "주간 요약 텔레그램 발송 실패"
            logger.error(err_msg)
            if admin_id and bot_token:
                await send_error_alert(err_msg, bot_token, admin_id)

    except Exception as e:
        logger.exception(f"주간 요약 파이프라인 오류: {e}")
        if admin_id and bot_token:
            await send_error_alert(f"주간 요약 파이프라인 오류: {e}", bot_token, admin_id)
    finally:
        prune_storage_safely(storage)


def main():
    """진입점 (CLI 모드 파싱)"""
    parser = argparse.ArgumentParser(description="clipboard055 뉴스 브리핑 시스템")
    parser.add_argument(
        "--mode",
        choices=["briefing", "alert", "weekly"],
        default="briefing",
        help="실행 모드: briefing(정기 브리핑), alert(속보 점검), weekly(주간 요약)",
    )
    args = parser.parse_args()

    if args.mode == "alert":
        asyncio.run(run_alert_pipeline())
    elif args.mode == "weekly":
        asyncio.run(run_weekly_pipeline())
    else:
        asyncio.run(run_pipeline())



if __name__ == "__main__":
    main()
