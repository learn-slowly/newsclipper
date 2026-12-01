"""jarchive 검색 클라이언트 테스트

Vercel 콜드 스타트 대응(대기 시간 25초 확대 + TimeoutException 시 1회 재시도)을
실제 네트워크 호출 없이 모킹으로 검증한다.
"""

from unittest.mock import MagicMock, patch

import httpx
import pytest
from loguru import logger

from src.jarchive_client import (
    MAX_TIMEOUT_RETRIES,
    REQUEST_TIMEOUT,
    JarchiveUnavailable,
    search_statements,
)


def _ok_response(results: list[dict]) -> MagicMock:
    """정상 jarchive JSON 응답 모킹 객체"""
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"success": True, "results": results}
    return resp


SAMPLE_ITEM = {
    "title": "[논평] 조선업 하청 노동자 파업 지지",
    "published_at": "2026-11-20",
    "doc_type": "논평",
    "issuer": "중앙당",
    "source_url": "https://t.me/justicekr/9999",
    "score": 82,
}


def test_timeout_constant_is_25_and_passed_to_httpx():
    """대기 시간 상수가 25초이고 실제 호출에 전달된다"""
    assert REQUEST_TIMEOUT == 25
    assert MAX_TIMEOUT_RETRIES == 1

    with patch("src.jarchive_client.httpx.get", return_value=_ok_response([SAMPLE_ITEM])) as mock_get:
        results = search_statements("https://jarchive.example", "조선업 파업", topic="labor")

    assert mock_get.call_count == 1
    assert mock_get.call_args.kwargs["timeout"] == 25
    assert len(results) == 1
    assert results[0].title == SAMPLE_ITEM["title"]


def test_retry_succeeds_after_first_timeout():
    """첫 요청이 시간초과되면 1회 재시도해 결과를 정상 반환한다"""
    side_effects = [
        httpx.ReadTimeout("timed out"),
        _ok_response([SAMPLE_ITEM]),
    ]
    logs: list[str] = []
    sink_id = logger.add(logs.append, level="WARNING")
    try:
        with patch("src.jarchive_client.httpx.get", side_effect=side_effects) as mock_get:
            results = search_statements("https://jarchive.example", "조선업 파업", topic="labor")
    finally:
        logger.remove(sink_id)

    assert mock_get.call_count == 2
    assert len(results) == 1
    assert results[0].score == 82
    assert any("재시도" in msg for msg in logs)


def test_raises_unavailable_when_both_attempts_timeout():
    """첫 요청과 재시도 모두 시간초과되면 JarchiveUnavailable 예외를 던진다"""
    side_effects = [
        httpx.ReadTimeout("first timeout"),
        httpx.ReadTimeout("second timeout"),
    ]
    with patch("src.jarchive_client.httpx.get", side_effect=side_effects) as mock_get:
        with pytest.raises(JarchiveUnavailable):
            search_statements("https://jarchive.example", "조선업 파업", topic="labor")

    assert mock_get.call_count == 2


def test_non_timeout_http_error_does_not_retry():
    """시간초과가 아닌 일반 HTTP 오류는 재시도 없이 즉시 JarchiveUnavailable을 던진다"""
    with patch(
        "src.jarchive_client.httpx.get",
        side_effect=httpx.ConnectError("connection refused"),
    ) as mock_get:
        with pytest.raises(JarchiveUnavailable):
            search_statements("https://jarchive.example", "조선업 파업")

    assert mock_get.call_count == 1
