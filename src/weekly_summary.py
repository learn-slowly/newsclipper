"""
주간 요약 보고서 생성 모듈

지난 7일간 DB에 저장된 기사 데이터를 집계하여
Sonnet 5.5로 주간 뉴스 트렌드 및 핵심 이슈 요약 보고서를 생성한다.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from difflib import SequenceMatcher
import json
from pathlib import Path

import anthropic
from loguru import logger

from src.claude_api import SUMMARY_MODEL, extract_text
from src.dedupe import is_duplicate_of_sent_title
from src.section_builder import normalize_title_for_comparison
from src.storage import Storage

# 주간 요약 프롬프트 파일 경로
PROMPT_PATH = Path(__file__).parent / "prompts" / "weekly_summary.txt"
# 주간 보고서 최대 토큰 수 (모델 내부 사고 토큰 포함)
MAX_WEEKLY_TOKENS = 8000

# 사고 깊이 — 일주일에 한 번이라 깊게 생각하게 둔다
WEEKLY_EFFORT = "high"

# 주간 주요 기사 선정 기준 상수
MIN_WEEKLY_IMPORTANCE = 4        # 주간 주요 기사 최소 중요도
TOP_IMPORTANCE_SCORE = 5         # 최상위 중요도 (날짜 무관 우선 포함)
MAX_IMPORTANT_ARTICLES = 45      # AI에 전달할 주요 기사 최대 건수 (7일 고른 분산)
MAX_ACTION_ARTICLES = 15         # AI에 전달할 대응 필요(high) 기사 최대 건수 (7일 고른 분산)
SUMMARY_MAX_CHARS = 200          # 기사당 전달 요약 최대 길이 (토큰 비용 절제)
COMMENT_MAX_CHARS = 120          # 기사당 전달 코멘트 최대 길이 (토큰 비용 절제)
DUPLICATE_TITLE_SIMILARITY = 0.7 # 중복 기사 판정 제목 유사도 임계값

# 우선순위 가중치 (높을수록 우선 선정)
RESPONSE_PRIORITY: dict[str, int] = {"high": 2, "medium": 1, "none": 0}
SCOPE_PRIORITY: dict[str, int] = {"gyeongnam": 2, "both": 1, "national": 0}


def _load_prompt() -> str:
    """주간 요약 프롬프트 텍스트 로드"""
    with open(PROMPT_PATH, "r", encoding="utf-8") as f:
        return f.read()


def _has_ai_summary(article: dict) -> bool:
    """실제 브리핑에 발송되어 AI 요약이 채워진 기사인지 확인"""
    return bool((article.get("ai_summary") or "").strip())


def _article_priority_key(article: dict) -> tuple[int, int, int, int, int, str]:
    """주간 요약 기사 우선순위 정렬 키 (내림차순 정렬용)

    1. 실제 브리핑 발송 여부(ai_summary 존재) 우선
    2. 중요도 (5 > 4 > ...)
    3. 대응 필요도 (high > medium > none)
    4. 지역 범위 (gyeongnam > both > national)
    5. 요약문 보유 여부
    6. 최근 날짜 우선 (동점 처리)
    """
    summary_text = (article.get("ai_summary") or article.get("summary") or "").strip()
    return (
        1 if _has_ai_summary(article) else 0,
        int(article.get("importance") or 0),
        RESPONSE_PRIORITY.get(article.get("response_needed") or "none", 0),
        SCOPE_PRIORITY.get(article.get("scope") or "", 0),
        1 if summary_text else 0,
        article.get("briefing_date") or "",
    )


def _title_bigrams(text: str) -> frozenset[str]:
    """공백 제거 문자열에서 2글자 조각(바이그램) 집합을 추출한다 (중복 후보 사전 선별용)"""
    compact = "".join(text.split())
    if len(compact) < 2:
        return frozenset({compact}) if compact else frozenset()
    return frozenset(compact[i : i + 2] for i in range(len(compact) - 1))


def _deduplicate_weekly_articles(articles: list[dict]) -> list[dict]:
    """주간 기사 후보에서 중복(URL 해시·URL·유사 제목)을 정리한다.

    우선순위가 높은 기사(발송 완료·고중요도·대응 필요·경남 우선)를 대표로 남긴다.
    """
    ordered = sorted(articles, key=_article_priority_key, reverse=True)
    kept: list[dict] = []
    seen_hashes: set[str] = set()
    seen_urls: set[str] = set()
    seen_norm_titles: set[str] = set()
    kept_titles: list[tuple[str, str, frozenset[str]]] = []  # (원제목, 정규화 제목, 바이그램)
    bigram_index: dict[str, list[int]] = defaultdict(list)

    for article in ordered:
        url_hash = (article.get("url_hash") or "").strip()
        url = (article.get("url") or "").strip()
        if url_hash and url_hash in seen_hashes:
            continue
        if url and url in seen_urls:
            continue

        raw_title = (article.get("title") or "").strip()
        norm_title = normalize_title_for_comparison(raw_title) if raw_title else ""
        if norm_title and norm_title in seen_norm_titles:
            continue

        bigrams = _title_bigrams(norm_title) if norm_title else frozenset()
        is_dup = False
        if norm_title and bigrams:
            # 최소 3개 이상(짧은 제목은 2개) 바이그램이 겹치는 기존 기사만 정밀 비교한다
            overlap_counts: dict[int, int] = defaultdict(int)
            for bg in bigrams:
                for idx in bigram_index.get(bg, ()):
                    overlap_counts[idx] += 1

            min_overlap = min(3, len(bigrams))
            for idx, shared in overlap_counts.items():
                if shared < min_overlap:
                    continue
                prev_raw, prev_norm, _ = kept_titles[idx]
                if (
                    SequenceMatcher(None, norm_title, prev_norm).ratio()
                    >= DUPLICATE_TITLE_SIMILARITY
                ):
                    is_dup = True
                    break
                if prev_raw and is_duplicate_of_sent_title(raw_title, prev_raw):
                    is_dup = True
                    break

        if is_dup:
            continue

        kept.append(article)
        if url_hash:
            seen_hashes.add(url_hash)
        if url:
            seen_urls.add(url)
        if norm_title:
            seen_norm_titles.add(norm_title)
            title_idx = len(kept_titles)
            kept_titles.append((raw_title, norm_title, bigrams))
            for bg in bigrams:
                bigram_index[bg].append(title_idx)

    return kept


def _round_robin_by_date(articles: list[dict], limit: int) -> list[dict]:
    """기사 목록을 날짜별 라운드로빈으로 최대 limit건 선정한다.

    각 날짜 안에서는 우선순위 높은 기사부터 꺼낸다.
    """
    if limit <= 0 or not articles:
        return []

    by_date: dict[str, list[dict]] = defaultdict(list)
    for article in articles:
        date_key = article.get("briefing_date") or ""
        by_date[date_key].append(article)

    for date_key in by_date:
        by_date[date_key].sort(key=_article_priority_key, reverse=True)

    # 최근 날짜부터 순회하되 라운드마다 날짜당 1건씩 뽑아 특정 날짜 독점을 방지한다
    sorted_dates = sorted(by_date.keys(), reverse=True)
    selected: list[dict] = []

    while len(selected) < limit:
        picked_in_round = False
        for date_key in sorted_dates:
            bucket = by_date[date_key]
            if not bucket:
                continue
            selected.append(bucket.pop(0))
            picked_in_round = True
            if len(selected) >= limit:
                break
        if not picked_in_round:
            break

    return selected


def _select_balanced_articles(
    articles: list[dict],
    limit: int,
    *,
    prioritize_top_importance: bool = True,
) -> list[dict]:
    """7일 전 기간에 걸쳐 기사가 고르게 분포되도록 최대 limit건을 선정한다.

    1단계: 5점(최상위 중요도) 기사를 날짜별 라운드로빈으로 우선 포함한다.
    2단계: 남은 자리는 현재 선정 건수가 가장 적은 날짜부터 우선순위 순으로 채워
           주초~주말 전 기간이 균형 있게 반영되도록 한다.
    """
    if limit <= 0 or not articles:
        return []

    selected: list[dict] = []
    if prioritize_top_importance:
        top_articles = [
            a for a in articles if int(a.get("importance") or 0) >= TOP_IMPORTANCE_SCORE
        ]
        other_articles = [
            a for a in articles if int(a.get("importance") or 0) < TOP_IMPORTANCE_SCORE
        ]
        selected.extend(_round_robin_by_date(top_articles, limit))
    else:
        other_articles = list(articles)

    remaining_slots = limit - len(selected)
    if remaining_slots > 0 and other_articles:
        date_counts: dict[str, int] = defaultdict(int)
        for article in selected:
            date_counts[article.get("briefing_date") or ""] += 1

        by_date: dict[str, list[dict]] = defaultdict(list)
        for article in other_articles:
            by_date[article.get("briefing_date") or ""].append(article)
        for date_key in by_date:
            by_date[date_key].sort(key=_article_priority_key, reverse=True)

        # 선정 건수가 가장 적은 날짜부터 1건씩 채워 특정 날짜 편중을 완화한다
        while remaining_slots > 0:
            available_dates = [d for d, items in by_date.items() if items]
            if not available_dates:
                break
            target_date = min(
                available_dates,
                key=lambda d: (date_counts[d], -_date_sort_ordinal(d)),
            )
            selected.append(by_date[target_date].pop(0))
            date_counts[target_date] += 1
            remaining_slots -= 1

    # AI가 주간 시간 흐름을 자연스럽게 파악할 수 있도록 날짜 오름차순·중요도 내림차순 정렬
    selected.sort(
        key=lambda a: (
            a.get("briefing_date") or "",
            -int(a.get("importance") or 0),
            -(1 if _has_ai_summary(a) else 0),
        )
    )
    return selected


def _date_sort_ordinal(date_str: str) -> int:
    """YYYY-MM-DD 문자열을 비교용 정수로 변환 (파싱 실패 시 0)"""
    try:
        return datetime.strptime(date_str[:10], "%Y-%m-%d").toordinal()
    except (ValueError, TypeError):
        return 0


def _truncate_text(text: str | None, max_chars: int) -> str:
    """줄바꿈·연속 공백을 정리하고 최대 글자 수로 절제한다"""
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 1].rstrip() + "…"


def _serialize_important_article(article: dict) -> dict:
    """AI 전달용 주요 기사 항목 구성"""
    item = {
        "date": article.get("briefing_date") or "",
        "importance": int(article.get("importance") or 0),
        "category": article.get("category") or "",
        "scope": article.get("scope") or "",
        "response_needed": article.get("response_needed") or "none",
        "source": article.get("source") or "",
        "title": article.get("title") or "",
        "summary": _truncate_text(
            article.get("ai_summary") or article.get("summary"),
            SUMMARY_MAX_CHARS,
        ),
    }
    comment = _truncate_text(article.get("ai_comment"), COMMENT_MAX_CHARS)
    if comment:
        item["comment"] = comment
    return item


def _serialize_action_article(article: dict) -> dict:
    """AI 전달용 대응 필요 기사 항목 구성"""
    return {
        "date": article.get("briefing_date") or "",
        "importance": int(article.get("importance") or 0),
        "category": article.get("category") or "",
        "scope": article.get("scope") or "",
        "source": article.get("source") or "",
        "title": article.get("title") or "",
        "summary": _truncate_text(
            article.get("ai_summary") or article.get("summary"),
            SUMMARY_MAX_CHARS,
        ),
    }


def generate_weekly_summary(
    storage: Storage, api_key: str, days: int = 7
) -> tuple[str, str, str, int, int, int]:
    """지난 N일간의 기사 데이터를 기반으로 주간 요약 생성

    Returns:
        (summary_text, start_date_str, end_date_str, total_articles, tokens_in, tokens_out)
    """
    recent_articles = storage.get_recent_articles(days=days)
    if not recent_articles:
        logger.warning("주간 요약 대상 기사가 없습니다")
        return "", "", "", 0, 0, 0

    end_date = datetime.now()
    start_date = end_date - timedelta(days=days - 1)
    start_str = start_date.strftime("%Y-%m-%d")
    end_str = end_date.strftime("%Y-%m-%d")

    # 1. 분야별·날짜별 전체 기사 분포 집계
    category_counts: dict[str, int] = {}
    daily_counts: dict[str, int] = {}
    important_candidates: list[dict] = []
    action_candidates: list[dict] = []

    for article in recent_articles:
        cat = article.get("category") or "기타"
        category_counts[cat] = category_counts.get(cat, 0) + 1

        date_key = article.get("briefing_date") or "미상"
        daily_counts[date_key] = daily_counts.get(date_key, 0) + 1

        if int(article.get("importance") or 0) >= MIN_WEEKLY_IMPORTANCE:
            important_candidates.append(article)

        if article.get("response_needed") == "high":
            action_candidates.append(article)

    # 2. 중복 제거 후 7일 전 기간에 걸쳐 고르게 분산 선정
    deduped_important = _deduplicate_weekly_articles(important_candidates)
    selected_important = _select_balanced_articles(
        deduped_important,
        limit=MAX_IMPORTANT_ARTICLES,
        prioritize_top_importance=True,
    )

    deduped_actions = _deduplicate_weekly_articles(action_candidates)
    selected_actions = _select_balanced_articles(
        deduped_actions,
        limit=MAX_ACTION_ARTICLES,
        prioritize_top_importance=False,
    )

    data_payload = {
        "period": f"{start_str} ~ {end_str}",
        "total_articles": len(recent_articles),
        "daily_counts": dict(sorted(daily_counts.items())),
        "category_counts": category_counts,
        "top_important_articles": [
            _serialize_important_article(a) for a in selected_important
        ],
        "action_needed_articles": [
            _serialize_action_article(a) for a in selected_actions
        ],
    }

    prompt_template = _load_prompt()
    prompt = prompt_template.replace(
        "{weekly_data_json}", json.dumps(data_payload, ensure_ascii=False, indent=2)
    )

    client = anthropic.Anthropic(api_key=api_key)

    try:
        response = client.messages.create(
            model=SUMMARY_MODEL,
            max_tokens=MAX_WEEKLY_TOKENS,
            output_config={"effort": WEEKLY_EFFORT},
            messages=[{"role": "user", "content": prompt}],
        )

        tokens_in = response.usage.input_tokens
        tokens_out = response.usage.output_tokens
        summary_text = extract_text(response)

        logger.info(
            f"주간 요약 생성 완료 (전체 {len(recent_articles)}건, "
            f"주요 선별 {len(selected_important)}건, 대응 필요 {len(selected_actions)}건, "
            f"토큰 In: {tokens_in}, Out: {tokens_out})"
        )
        return summary_text, start_str, end_str, len(recent_articles), tokens_in, tokens_out

    except Exception as e:
        logger.error(f"주간 요약 생성 실패: {e}")
        return "", start_str, end_str, len(recent_articles), 0, 0
