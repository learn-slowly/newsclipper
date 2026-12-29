"""
1차 분류 모듈 (Claude Haiku 5.5)

기사 제목+요약을 Haiku에 넘겨서 카테고리·중요도·스코프를 분류한다.
2026-08-08: Claude Haiku → GPT-5.6 Luna로 교체.
2026-12-20: GPT-5.6 Luna → Claude Haiku 5.5로 교체 (AI 호출을 Claude로 통일).
"""

import json
from pathlib import Path
from typing import Any, Optional

import anthropic
from loguru import logger

from src import MIN_CONTENT_LENGTH
from src.claude_api import CLASSIFY_MODEL, billable_input_tokens, extract_text
from src.collect import Article


# ── 본문 미확인 시 프롬프트 앞에 prepend되는 가드 문구 ─────────────
LOW_CONTENT_GUARD = (
    "⚠️ 본문이 확보되지 않았다. 제목만 보고 분류하되, "
    "정당 카테고리(justice_party, allied_parties)나 importance 4-5점은 "
    "제목에 명시적 근거가 있을 때만 부여하라. 추측 금지.\n\n"
)


# ── 상수 ────────────────────────────────────
# 응답은 JSON 한 줄이지만 모델 내부 사고 토큰도 이 한도에 포함되므로 넉넉히 잡는다
MAX_CLASSIFY_TOKENS = 2000

# 기사 수가 많고 답이 짧은 작업이라 사고는 적게 (속도·비용 절약)
CLASSIFY_EFFORT = "low"

# 기사별 user 메시지 형식 (고정 지침은 system으로 분리해 프롬프트 캐싱 활용)
USER_PROMPT_TEMPLATE = "제목: {title}\n요약: {summary}\n출처: {source}"

# 분류 프롬프트 파일 경로
PROMPT_PATH = Path(__file__).parent / "prompts" / "classify.txt"

# 구글알리미 출처 중립화 상수 (출처 꼬리표에 의한 정당·지역 오분류 차단)
GOOGLE_ALERT_SOURCE_PREFIX = "구글알리미-"
GOOGLE_ALERT_NEUTRAL_SOURCE = "구글알리미"

# 정의당(justice_party)·연대정당(allied_parties) 분류 사후 검증용 정당 키워드
JUSTICE_PARTY_KEYWORD = "정의당"
# 연대정당은 오직 노동당·녹색당만 해당
ALLIED_PARTY_KEYWORDS: tuple[str, ...] = ("노동당", "녹색당")
# 민주당 블럭(범여권/일반 정당) — allied_parties로 오분류 시 즉시 사후 교정 대상
NON_ALLIED_PARTY_KEYWORDS: tuple[str, ...] = (
    "진보당",
    "조국혁신당",
    "기본소득당",
    "사회민주당",
)

# 유효한 카테고리 목록
VALID_CATEGORIES = {
    "labor", "climate", "gender_minority", "youth", "welfare_care",
    "regional_politics", "justice_party", "allied_parties", "other",
}

# 유효한 스코프 목록
VALID_SCOPES = {"gyeongnam", "national", "both"}

# 유효한 대응 필요도 목록
VALID_RESPONSE_NEEDED = {"high", "medium", "none"}

# 분류 실패 시 기본값
FALLBACK_CATEGORY = "other"
FALLBACK_IMPORTANCE = 1
FALLBACK_SCOPE = "national"
FALLBACK_RESPONSE_NEEDED = "none"

# 응답 형식 — 허용된 값만 나오도록 API에 지정한다
CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": sorted(VALID_CATEGORIES)},
        "importance": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
        "scope": {"type": "string", "enum": sorted(VALID_SCOPES)},
        "response_needed": {"type": "string", "enum": sorted(VALID_RESPONSE_NEEDED)},
    },
    "required": ["category", "importance", "scope", "response_needed"],
    "additionalProperties": False,
}

_FALLBACK_RESULT = {
    "category": FALLBACK_CATEGORY,
    "importance": FALLBACK_IMPORTANCE,
    "scope": FALLBACK_SCOPE,
    "response_needed": FALLBACK_RESPONSE_NEEDED,
    "tokens_in": 0,
    "tokens_out": 0,
    "classified_ok": False,
}


def _load_prompt() -> str:
    """분류 프롬프트 텍스트 로드"""
    with open(PROMPT_PATH, "r", encoding="utf-8") as f:
        return f.read()


def normalize_source_for_classify(source: str) -> str:
    """AI 분류 요청에 전달할 출처 이름을 중립화한다 (원본 article.source는 변경하지 않음).

    '구글알리미-정의당', '구글알리미-경남도의회'처럼 검색 키워드 꼬리표가 붙은 출처명은
    AI가 기사 내용 대신 출처 이름만 보고 정당·지역을 오판하는 원인이 되므로 '구글알리미'로만 전달한다.
    """
    if (source or "").startswith(GOOGLE_ALERT_SOURCE_PREFIX):
        return GOOGLE_ALERT_NEUTRAL_SOURCE
    return source


def resolve_justice_party_category(
    article: Article,
    category: Optional[str] = None,
) -> str:
    """justice_party 분류 결과를 제목·본문(summary) 근거로 검증·교정한다.

    - category가 'justice_party'가 아니면 그대로 반환한다.
    - 제목+본문에 '정의당'이 있으면 'justice_party'를 유지한다.
    - '정의당'이 없고 연대정당('노동당'·'녹색당') 중 하나가 있으면 'allied_parties'로 교정한다.
    - '정의당'·연대정당명 없이 민주당 블럭 정당('진보당'·'조국혁신당'·'기본소득당'·'사회민주당')이
      명시돼 있거나, 본문이 충분히 확보된 경우(1차 분류 시 MIN_CONTENT_LENGTH 이상
      또는 Step 5-b에서 body_fetched=True로 원문을 보완해 온 뒤)에는 'other'로 교정한다.
    """
    current = category if category is not None else article.category
    if current != "justice_party":
        return current

    text = f"{article.title or ''} {article.summary or ''}"
    if JUSTICE_PARTY_KEYWORD in text:
        return "justice_party"

    matched_allied = next((kw for kw in ALLIED_PARTY_KEYWORDS if kw in text), None)
    if matched_allied is not None:
        logger.info(
            f"정당 분류 교정(justice_party→allied_parties, '{matched_allied}' 확인): "
            f"{article.title[:45]}"
        )
        return "allied_parties"

    matched_non_allied = next((kw for kw in NON_ALLIED_PARTY_KEYWORDS if kw in text), None)
    if matched_non_allied is not None:
        logger.info(
            f"정당 분류 교정(justice_party→other, 타 정당 '{matched_non_allied}' 확인): "
            f"{article.title[:45]}"
        )
        return "other"

    has_sufficient_body = (
        getattr(article, "body_fetched", False)
        or len((article.summary or "").strip()) >= MIN_CONTENT_LENGTH
    )
    if has_sufficient_body:
        logger.info(
            f"정당 분류 교정(justice_party→other, '정의당' 미언급 본문 확인): "
            f"{article.title[:45]}"
        )
        return "other"

    return "justice_party"


def resolve_allied_party_category(
    article: Article,
    category: Optional[str] = None,
) -> str:
    """allied_parties 분류 결과를 제목·본문(summary) 근거로 검증·교정한다.

    - category가 'allied_parties'가 아니면 그대로 반환한다.
    - 제목+본문에 연대정당('노동당'·'녹색당')이 명시돼 있으면 'allied_parties'를 유지한다.
    - '노동당'·'녹색당'이 없고 진보당·조국혁신당·기본소득당·사회민주당(민주당 블럭/일반 정당)이
      명시돼 있으면 즉시 'other'로 교정한다.
    - '노동당'·'녹색당'이 없고 본문이 충분히 확보된 경우(1차 분류 시 MIN_CONTENT_LENGTH 이상
      또는 Step 5-b에서 body_fetched=True로 원문을 보완해 온 뒤)에도 'other'로 교정한다.
    """
    current = category if category is not None else article.category
    if current != "allied_parties":
        return current

    text = f"{article.title or ''} {article.summary or ''}"
    if any(kw in text for kw in ALLIED_PARTY_KEYWORDS):
        return "allied_parties"

    matched_non_allied = next((kw for kw in NON_ALLIED_PARTY_KEYWORDS if kw in text), None)
    if matched_non_allied is not None:
        logger.info(
            f"정당 분류 교정(allied_parties→other, 비연대 정당 '{matched_non_allied}' 확인): "
            f"{article.title[:45]}"
        )
        return "other"

    has_sufficient_body = (
        getattr(article, "body_fetched", False)
        or len((article.summary or "").strip()) >= MIN_CONTENT_LENGTH
    )
    if has_sufficient_body:
        logger.info(
            f"정당 분류 교정(allied_parties→other, '노동당·녹색당' 미언급 본문 확인): "
            f"{article.title[:45]}"
        )
        return "other"

    return "allied_parties"


def validate_justice_party_category(article: Article) -> bool:
    """기사 객체의 justice_party 분류를 검증·교정하고, 변경됐으면 True를 반환한다."""
    resolved = resolve_justice_party_category(article)
    if resolved != article.category:
        article.category = resolved
        return True
    return False


def validate_allied_party_category(article: Article) -> bool:
    """기사 객체의 allied_parties 분류를 검증·교정하고, 변경됐으면 True를 반환한다."""
    resolved = resolve_allied_party_category(article)
    if resolved != article.category:
        article.category = resolved
        return True
    return False


def build_classify_request(
    article: Article,
    prompt_template: str,
    *,
    is_low_content: bool = False,
) -> dict[str, Any]:
    """Claude 분류 요청의 system·messages 부분을 구성한다.

    - 기본 분류 지침(`classify.txt`처럼 `{title}` 자리표시자가 없는 고정 지침)은
      `system`에 두고 캐시 표시를 붙인다. 기사마다 달라지는 제목·요약·출처(+ 본문 미확인 가드)는
      `user` 메시지로 분리해, 긴 지침을 기사마다 새로 계산하지 않게 한다.
    - 출처가 '구글알리미-'로 시작하면 AI에게는 키워드 꼬리표를 뗀 '구글알리미'만 전달한다.
    - 테스트 등에서 `{title}` 자리표시자가 포함된 커스텀 템플릿을 넘긴 경우에는
      기존과 호환되도록 단일 `user` 메시지로 포맷팅한다.
    """
    summary = article.summary or "(요약 없음)"
    classify_source = normalize_source_for_classify(article.source)

    if "{title}" in prompt_template or "{summary}" in prompt_template or "{source}" in prompt_template:
        prompt = prompt_template.format(
            title=article.title,
            summary=summary,
            source=classify_source,
        )
        if is_low_content:
            prompt = LOW_CONTENT_GUARD + prompt
        return {"messages": [{"role": "user", "content": prompt}]}

    user_content = USER_PROMPT_TEMPLATE.format(
        title=article.title,
        summary=summary,
        source=classify_source,
    )
    if is_low_content:
        user_content = LOW_CONTENT_GUARD + user_content

    return {
        "system": [{
            "type": "text",
            "text": prompt_template.strip(),
            "cache_control": {"type": "ephemeral"},
        }],
        "messages": [{"role": "user", "content": user_content}],
    }


def classify_article(
    article: Article,
    client: anthropic.Anthropic,
    prompt_template: Optional[str] = None,
) -> dict:
    """단일 기사 분류

    Args:
        article: 분류할 기사
        client: Anthropic 클라이언트
        prompt_template: 프롬프트 템플릿 (테스트용, 없으면 파일에서 로드)

    Returns:
        {"category": str, "importance": int, "scope": str,
         "tokens_in": int, "tokens_out": int, "classified_ok": bool}
        tokens_in은 캐시 할인까지 반영한 환산 토큰 수다.
    """
    template = prompt_template or _load_prompt()

    # 본문 미확인 체크 (제목 + RSS 요약 길이)
    content_length = len((article.title or "") + (article.summary or ""))
    is_low_content = content_length < MIN_CONTENT_LENGTH
    if is_low_content:
        article.low_content = True

    request = build_classify_request(
        article,
        template,
        is_low_content=is_low_content,
    )

    try:
        response = client.messages.create(
            model=CLASSIFY_MODEL,
            max_tokens=MAX_CLASSIFY_TOKENS,
            output_config={
                "effort": CLASSIFY_EFFORT,
                "format": {"type": "json_schema", "schema": CLASSIFY_SCHEMA},
            },
            **request,
        )

        # 토큰 사용량
        tokens_in = billable_input_tokens(response.usage)
        tokens_out = response.usage.output_tokens

        # JSON 파싱 (```json 코드 블록 제거)
        text = extract_text(response)
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        result = json.loads(text)
        if not isinstance(result, dict):
            raise json.JSONDecodeError("JSON 객체가 아닙니다", text, 0)

        # 값 검증
        category = result.get("category", FALLBACK_CATEGORY)
        if category not in VALID_CATEGORIES:
            logger.warning(f"유효하지 않은 카테고리 '{category}' → other로 변경")
            category = FALLBACK_CATEGORY
        category = resolve_justice_party_category(article, category)
        category = resolve_allied_party_category(article, category)

        importance = result.get("importance", FALLBACK_IMPORTANCE)
        if not isinstance(importance, int) or not (1 <= importance <= 5):
            importance = FALLBACK_IMPORTANCE

        scope = result.get("scope", FALLBACK_SCOPE)
        if scope not in VALID_SCOPES:
            scope = FALLBACK_SCOPE

        response_needed = result.get("response_needed", FALLBACK_RESPONSE_NEEDED)
        if response_needed not in VALID_RESPONSE_NEEDED:
            response_needed = FALLBACK_RESPONSE_NEEDED

        return {
            "category": category,
            "importance": importance,
            "scope": scope,
            "response_needed": response_needed,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "classified_ok": True,
        }

    except json.JSONDecodeError as e:
        logger.warning(f"분류 응답 파싱 실패 [{article.title[:30]}]: {e}")
        return dict(_FALLBACK_RESULT)
    except anthropic.APIError as e:
        logger.error(f"분류 API 오류 [{article.title[:30]}]: {e}")
        return dict(_FALLBACK_RESULT)


def classify_articles(
    articles: list[Article],
    api_key: str,
) -> tuple[list[Article], int, int]:
    """여러 기사 일괄 분류

    Args:
        articles: 분류할 기사 리스트
        api_key: Anthropic API 키

    Returns:
        (분류된 기사 리스트, 총 입력 토큰, 총 출력 토큰)
    """
    prompt_template = _load_prompt()

    total_tokens_in = 0
    total_tokens_out = 0

    client = anthropic.Anthropic(api_key=api_key)
    for article in articles:
        result = classify_article(article, client, prompt_template)

        article.category = result["category"]
        article.importance = result["importance"]
        article.scope = result["scope"]
        article.response_needed = result["response_needed"]
        article.classified_ok = result["classified_ok"]
        total_tokens_in += result["tokens_in"]
        total_tokens_out += result["tokens_out"]

    # 통계 로그
    category_counts = {}
    for a in articles:
        category_counts[a.category] = category_counts.get(a.category, 0) + 1

    logger.info(
        f"분류 완료: {len(articles)}건 "
        f"(토큰: 입력 {total_tokens_in}, 출력 {total_tokens_out})"
    )
    for cat, count in sorted(category_counts.items()):
        logger.info(f"  {cat}: {count}건")

    return articles, total_tokens_in, total_tokens_out
