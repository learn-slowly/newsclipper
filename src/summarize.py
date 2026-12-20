"""
2차 요약 모듈 (Claude Sonnet)

중요도 기준 통과한 기사에 대해 AI 요약 + 도당 활동 관점 코멘트를 생성한다.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import anthropic
from loguru import logger

from src import MIN_CONTENT_LENGTH
from src.claude_api import SUMMARY_MODEL, extract_text
from src.collect import Article, is_video_url


# 한국 표준시(KST, UTC+9) — UTC 환경(GitHub Actions 등)에서도 한국 기준 오늘 날짜를 사용
try:
    KST = ZoneInfo("Asia/Seoul")
except ZoneInfoNotFoundError:
    KST = timezone(timedelta(hours=9))


# ── 본문 미확인 시 사용자 친화 메시지 ─────────────────
LOW_CONTENT_SUMMARY = "본문을 가져오지 못했습니다. 원문을 직접 확인해 주세요."
VIDEO_CONTENT_SUMMARY = "🎬 영상 보도입니다. 원문 링크에서 영상을 확인해 주세요."
PARTIAL_PREVIEW_SUFFIX = "(원문 일부만 확인됨 — 원문 확인 필요)"
PREVIEW_FALLBACK_MIN_LENGTH = 25   # 실질적인 미리보기 문장으로 인정할 최소 글자 수
PREVIEW_FALLBACK_MAX_LENGTH = 150  # 저작권 준수를 위한 미리보기 안내 전체 최대 글자 수

_PREVIEW_HTML_TAG_RE = re.compile(r"<[^>]+>")
_PREVIEW_URL_RE = re.compile(r"(?:https?://\S+|www\.\S+)", re.IGNORECASE)
_PREVIEW_BOILERPLATE_PHRASES: tuple[str, ...] = (
    "본문을 가져오지 못했습니다",
    "원문을 직접 확인해 주세요",
    "영상 보도입니다",
    "구독과 좋아요",
    "좋아요와 구독",
    "알림 설정",
    "채널을 구독",
    "유튜브 채널",
    "구독하기",
    "무단전재 및 재배포 금지",
    "무단 전재 및 재배포 금지",
    "로그인 후 이용",
    "유료 회원 전용",
    "기사가 존재하지 않",
    "페이지를 찾을 수 없",
    "접근이 차단",
    "접근이 거부",
    "보안 확인",
    "로봇이 아닙니다",
    "cloudflare",
    "access denied",
    "just a moment",
    "enable javascript",
)

# 말줄임표('...', '…')로 끝나는 짧은 잘린 미리보기(구글알리미 등 원문 보완 실패 상태) 판별 기준 길이
TRUNCATED_PREVIEW_MAX_LENGTH = 120
TRUNCATED_ELLIPSIS_SUFFIXES: tuple[str, ...] = ("...", "…")


# ── 상수 ────────────────────────────────────
# 요약 응답 최대 토큰 수 (모델 내부 사고 토큰도 포함되므로, JSON이 중간에 잘리지 않도록 여유 확보)
MAX_SUMMARY_TOKENS = 6000

# 사고 깊이 — 짧은 요약이라 중간이면 충분하다
SUMMARY_EFFORT = "medium"

# 요약 프롬프트 파일 경로
PROMPT_PATH = Path(__file__).parent / "prompts" / "summarize.txt"

# 중요도 임계값: 이 점수 이상만 Sonnet 요약 처리
IMPORTANCE_THRESHOLD = 4

# 월 비용 초과 시 상향되는 임계값
IMPORTANCE_THRESHOLD_HIGH = 5

# 월 비용 한도 (달러)
MONTHLY_COST_LIMIT = 60.0


def _load_prompt() -> str:
    """요약 프롬프트 텍스트 로드"""
    with open(PROMPT_PATH, "r", encoding="utf-8") as f:
        return f.read()


def _get_kst_today(now: Optional[datetime] = None) -> str:
    """한국 시간(KST) 기준 오늘 날짜 문자열을 반환한다 (예: '2026년 12월 7일')."""
    if now is None:
        current = datetime.now(KST)
    elif now.tzinfo is None:
        current = now.replace(tzinfo=KST)
    else:
        current = now.astimezone(KST)
    return f"{current.year}년 {current.month}월 {current.day}일"


def _parse_summary_json(raw_text: str) -> dict:
    """AI 응답 텍스트에서 JSON 객체({...})를 안정적으로 꺼내 파싱한다.

    ```json 코드 블록이나 앞뒤 설명 문구가 섞여 있어도
    가장 바깥쪽 중괄호({...}) 구간을 찾아 JSON으로 해석한다.
    """
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # 앞뒤에 불필요한 안내 문구가 붙은 경우 첫 '{' ~ 마지막 '}' 구간을 꺼내 재시도
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            data = json.loads(text[start : end + 1])
        else:
            raise

    if not isinstance(data, dict):
        raise json.JSONDecodeError("JSON 객체가 아닙니다", text, 0)

    return data


def _is_truncated_preview(content: str) -> bool:
    """120자 미만이고 말줄임표('...', '…')로 끝나는 잘린 미리보기 조각인지 판별한다."""
    stripped = (content or "").strip()
    return (
        len(stripped) < TRUNCATED_PREVIEW_MAX_LENGTH
        and stripped.endswith(TRUNCATED_ELLIPSIS_SUFFIXES)
    )


def _trim_preview_text(text: str, max_length: int) -> str:
    """미리보기 문장을 max_length 이내로 자연스럽게 줄인다."""
    if len(text) <= max_length:
        return text
    cutoff = max(1, max_length - 1)
    head = text[:cutoff].rstrip()
    # 공백 경계가 충분히 뒤쪽에 있으면 어절 중간 절단을 피한다
    last_space = head.rfind(" ")
    if last_space >= int(cutoff * 0.7):
        head = head[:last_space].rstrip()
    return f"{head}…"


def _build_low_content_summary(raw_summary: str, title: str = "") -> str:
    """본문 미확보 기사에서 실질적인 짧은 미리보기가 남아 있으면 안내 문구와 함께 반환한다.

    - 25자 이상의 실질적인 기사 미리보기 문장이 남아 있으면
      `"{정리된 미리보기 문장} (원문 일부만 확인됨 — 원문 확인 필요)"` 형태로 반환한다.
    - 저작권 준수를 위해 전체 반환 길이는 PREVIEW_FALLBACK_MAX_LENGTH(150자) 이내로 제한한다.
    - 빈 요약·25자 미만·URL 조각·안내문·유튜브 구독 문구·제목 단순 반복이면
      기존 LOW_CONTENT_SUMMARY 문구를 그대로 유지한다.
    """
    cleaned = _PREVIEW_HTML_TAG_RE.sub(" ", raw_summary or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return LOW_CONTENT_SUMMARY

    if title and cleaned == re.sub(r"\s+", " ", title).strip():
        return LOW_CONTENT_SUMMARY

    lowered = cleaned.lower()
    if any(phrase in lowered for phrase in _PREVIEW_BOILERPLATE_PHRASES):
        return LOW_CONTENT_SUMMARY

    # URL 조각을 걷어낸 뒤에도 실질적인 문장이 최소 길이 이상 남아야 한다
    without_urls = re.sub(r"\s+", " ", _PREVIEW_URL_RE.sub(" ", cleaned)).strip()
    if len(without_urls) < PREVIEW_FALLBACK_MIN_LENGTH:
        return LOW_CONTENT_SUMMARY

    max_preview_len = PREVIEW_FALLBACK_MAX_LENGTH - len(PARTIAL_PREVIEW_SUFFIX) - 1
    preview = _trim_preview_text(without_urls, max_preview_len)
    return f"{preview} {PARTIAL_PREVIEW_SUFFIX}"


def summarize_article(
    article: Article,
    client: anthropic.Anthropic,
    prompt_template: Optional[str] = None,
    today: Optional[str] = None,
) -> dict:
    """단일 기사 요약

    Args:
        article: 요약할 기사
        client: Anthropic 클라이언트
        prompt_template: 프롬프트 템플릿 (테스트용)
        today: 기준일 문자열 (미지정 시 KST 기준 오늘 날짜 자동 생성)

    Returns:
        {"summary": str, "comment": str,
         "tokens_in": int, "tokens_out": int}
    """
    template = prompt_template or _load_prompt()

    # 본문이 없으면 RSS 요약문을 사용
    content = article.summary or article.title

    # 본문이 너무 짧거나(80자 미만), 120자 미만 잘린 미리보기 조각('...', '…')이거나,
    # 앞선 단계에서 low_content로 판정된 경우 환각 방지 및 비용 절감을 위해 Sonnet 호출을 스킵한다.
    is_low_content_flag = bool(getattr(article, "low_content", False))
    is_too_short = len(content) < MIN_CONTENT_LENGTH
    is_truncated = not is_too_short and _is_truncated_preview(content)
    if is_low_content_flag or is_too_short or is_truncated:
        article.low_content = True
        is_video = is_video_url(article.url)
        fallback_summary = (
            VIDEO_CONTENT_SUMMARY
            if is_video
            else _build_low_content_summary(article.summary, article.title)
        )
        reason_label = (
            "영상 보도(본문 없음)"
            if is_video
            else ("잘린 미리보기 조각" if is_truncated else "본문 미확인")
        )
        logger.info(
            f"{reason_label} — Sonnet 스킵 "
            f"[{article.title[:30]}] (길이 {len(content.strip())}자)"
        )
        return {
            "summary": fallback_summary,
            "comment": "",
            "tokens_in": 0,
            "tokens_out": 0,
        }

    # str.format은 템플릿에 없는 키워드 인자({today} 미포함 커스텀 템플릿 등)를
    # KeyError 없이 무시하므로 기존 호출자·테스트와 그대로 호환된다.
    today_str = today or _get_kst_today()
    prompt = template.format(
        today=today_str,
        title=article.title,
        source=article.source,
        category=article.category,
        scope=article.scope,
        content=content,
    )

    tokens_in = 0
    tokens_out = 0
    stop_reason: Optional[str] = None

    try:
        response = client.messages.create(
            model=SUMMARY_MODEL,
            max_tokens=MAX_SUMMARY_TOKENS,
            output_config={"effort": SUMMARY_EFFORT},
            messages=[{"role": "user", "content": prompt}],
        )

        tokens_in = response.usage.input_tokens
        tokens_out = response.usage.output_tokens
        stop_reason = getattr(response, "stop_reason", None)

        raw_text = extract_text(response)
        result = _parse_summary_json(raw_text)

        if stop_reason == "max_tokens":
            logger.warning(
                f"요약 응답이 길이 한도({MAX_SUMMARY_TOKENS} 토큰)에 도달했습니다 "
                f"[{article.title[:30]}] (출력 토큰: {tokens_out})"
            )

        return {
            "summary": result.get("summary", ""),
            "comment": result.get("comment", ""),
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
        }

    except json.JSONDecodeError as e:
        if stop_reason == "max_tokens":
            reason = f"응답 길이 한도({MAX_SUMMARY_TOKENS} 토큰) 초과로 중간 잘림"
        else:
            reason = f"JSON 형식 오류({e})"
        logger.warning(
            f"요약 JSON 파싱 실패 [{article.title[:30]}]: {reason} "
            f"(stop_reason={stop_reason}, 출력 토큰={tokens_out})"
        )
        return {
            "summary": "",
            "comment": "",
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
        }
    except anthropic.APIError as e:
        logger.error(f"Sonnet API 오류 [{article.title[:30]}]: {e}")
        return {"summary": "", "comment": "", "tokens_in": 0, "tokens_out": 0}


def summarize_articles(
    articles: list[Article],
    api_key: str,
    monthly_cost: float = 0.0,
) -> tuple[list[Article], int, int]:
    """중요도 기준 통과한 기사만 요약

    Args:
        articles: 분류 완료된 기사 리스트
        api_key: Anthropic API 키
        monthly_cost: 이번 달 누적 비용 (비용 관리용)

    Returns:
        (요약 완료된 기사 리스트, 총 입력 토큰, 총 출력 토큰)
    """
    # 월 비용 한도 초과 시 임계값 상향
    threshold = IMPORTANCE_THRESHOLD
    if monthly_cost >= MONTHLY_COST_LIMIT:
        threshold = IMPORTANCE_THRESHOLD_HIGH
        logger.warning(
            f"월 비용 ${monthly_cost:.2f} → 임계값 {threshold}점으로 상향"
        )

    # 임계값 이상인 기사만 필터링
    to_summarize = [a for a in articles if a.importance >= threshold]

    logger.info(
        f"요약 대상: {len(to_summarize)}건 "
        f"(전체 {len(articles)}건 중 중요도 {threshold}점 이상)"
    )

    if not to_summarize:
        return articles, 0, 0

    client = anthropic.Anthropic(api_key=api_key)
    prompt_template = _load_prompt()

    total_tokens_in = 0
    total_tokens_out = 0

    for article in to_summarize:
        result = summarize_article(article, client, prompt_template)

        article.ai_summary = result["summary"]
        article.ai_comment = result["comment"]
        total_tokens_in += result["tokens_in"]
        total_tokens_out += result["tokens_out"]

    logger.info(
        f"요약 완료: {len(to_summarize)}건 "
        f"(토큰: 입력 {total_tokens_in}, 출력 {total_tokens_out})"
    )

    return articles, total_tokens_in, total_tokens_out
