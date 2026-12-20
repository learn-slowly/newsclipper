"""
Claude API 공용 도우미

분류(classify)·요약(summarize)·주간 요약(weekly_summary)이 함께 쓰는 모델 이름과 응답 해석을 모은다.
"""

from typing import Any

# ── 모델 ────────────────────────────────────
CLASSIFY_MODEL = "claude-haiku-5-5"
SUMMARY_MODEL = "claude-sonnet-5-5"

# ── 프롬프트 캐시 요금 배율 (기본 입력 단가 대비) ─────────
CACHE_WRITE_MULTIPLIER = 1.25
CACHE_READ_MULTIPLIER = 0.1


def extract_text(response: Any) -> str:
    """응답에서 글자 블록만 모아 돌려준다.

    5.5 모델은 답 앞에 사고(thinking) 블록이 먼저 올 수 있어 content[0].text로 읽으면 안 된다.
    """
    blocks = getattr(response, "content", None) or []
    return "".join(b.text for b in blocks if getattr(b, "type", None) == "text").strip()


def billable_input_tokens(usage: Any) -> int:
    """캐시 쓰기·읽기까지 합친 입력 토큰을 '기본 단가 환산' 개수로 돌려준다.

    usage.input_tokens에는 캐시로 처리된 토큰이 빠져 있어 그대로 쓰면 비용이 실제보다 적게 기록된다.
    """
    def count(name: str) -> int:
        value = getattr(usage, name, 0)
        return value if isinstance(value, int) else 0

    return round(
        count("input_tokens")
        + count("cache_creation_input_tokens") * CACHE_WRITE_MULTIPLIER
        + count("cache_read_input_tokens") * CACHE_READ_MULTIPLIER
    )
