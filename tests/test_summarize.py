"""요약 모듈 테스트

1. 비용 안전장치: 월 $60 한도 초과 시 요약 기준이 4→5점으로 올라가는 장치 검증.
2. 응답 파싱·토큰 한도: max_tokens=6000 적용, 앞뒤 문구가 섞인 JSON 추출,
   중간 잘림(stop_reason == "max_tokens") 및 파싱 실패 시 한국어 경고 로그 검증.
실제 Claude API는 호출하지 않고 모킹한다.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from loguru import logger

from src.collect import Article
from src.summarize import (
    LOW_CONTENT_SUMMARY,
    MAX_SUMMARY_TOKENS,
    PARTIAL_PREVIEW_SUFFIX,
    PREVIEW_FALLBACK_MAX_LENGTH,
    VIDEO_CONTENT_SUMMARY,
    _get_kst_today,
    _parse_summary_json,
    summarize_article,
    summarize_articles,
)


def _make_article(importance: int) -> Article:
    """테스트용 기사 생성"""
    a = Article(
        title=f"테스트 기사 (중요도 {importance})",
        url=f"https://example.com/news/{importance}",
        source="경남도민일보",
        summary="경남 노동자 파업 관련 충분한 길이의 본문 요약 내용입니다. " * 3,
    )
    a.importance = importance
    a.category = "labor"
    a.scope = "gyeongnam"
    return a


def _make_mock_client(
    text: str,
    stop_reason: str = "end_turn",
    input_tokens: int = 300,
    output_tokens: int = 200,
) -> MagicMock:
    """가짜 Anthropic 클라이언트 생성"""
    response = SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking="", signature="sig"),
            SimpleNamespace(type="text", text=text),
        ],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
        stop_reason=stop_reason,
    )
    client = MagicMock()
    client.messages.create.return_value = response
    return client


_SIMPLE_PROMPT = "제목: {title}\n출처: {source}\n분류: {category}/{scope}\n내용: {content}"


_MOCK_RESULT = {
    "summary": "요약",
    "comment": "코멘트",
    "tokens_in": 100,
    "tokens_out": 50,
}


@patch("src.summarize.summarize_article", return_value=_MOCK_RESULT)
def test_한도_미만이면_4점_기사_요약(mock_summarize):
    """월 비용이 $60 미만이면 4점 기사도 요약한다"""
    art = _make_article(importance=4)
    summarize_articles([art], "fake-key", monthly_cost=59.99)
    assert mock_summarize.called


@patch("src.summarize.summarize_article", return_value=_MOCK_RESULT)
def test_한도_도달하면_4점_기사_건너뜀(mock_summarize):
    """월 비용이 $60 이상이면 4점 기사는 요약하지 않는다"""
    art = _make_article(importance=4)
    summarize_articles([art], "fake-key", monthly_cost=60.00)
    assert not mock_summarize.called


@patch("src.summarize.summarize_article", return_value=_MOCK_RESULT)
def test_한도_도달해도_5점_기사는_요약(mock_summarize):
    """월 비용이 $60 이상이어도 5점 기사는 요약한다"""
    art = _make_article(importance=5)
    summarize_articles([art], "fake-key", monthly_cost=60.00)
    assert mock_summarize.called


def test_요약_호출시_max_tokens_6000_전달():
    """Claude 호출 시 MAX_SUMMARY_TOKENS(6000)를 전달한다"""
    assert MAX_SUMMARY_TOKENS == 6000
    client = _make_mock_client('{"summary": "핵심 요약입니다.", "comment": "도당 관점입니다."}')
    art = _make_article(importance=5)

    result = summarize_article(art, client, prompt_template=_SIMPLE_PROMPT)

    assert client.messages.create.call_args.kwargs["max_tokens"] == 6000
    assert result["summary"] == "핵심 요약입니다."
    assert result["comment"] == "도당 관점입니다."
    assert result["tokens_in"] == 300
    assert result["tokens_out"] == 200


def test_코드블록과_앞뒤_문구가_섞인_JSON_추출():
    """```json 블록이나 앞뒤 안내 문구가 붙어도 JSON 객체를 안정적으로 꺼낸다"""
    fenced = '```json\n{"summary": "요약1", "comment": "코멘트1"}\n```'
    assert _parse_summary_json(fenced) == {"summary": "요약1", "comment": "코멘트1"}

    wrapped = '다음은 기사 요약입니다.\n{"summary": "요약2", "comment": "코멘트2"}\n참고 바랍니다.'
    assert _parse_summary_json(wrapped) == {"summary": "요약2", "comment": "코멘트2"}


def test_토큰한도_초과로_중간잘림시_원인_로그_기록():
    """stop_reason이 max_tokens이고 JSON이 잘리면 원인을 한국어 경고로 남긴다"""
    truncated = '{"summary": "길게 쓰다가 중간에 잘린 문자열'
    client = _make_mock_client(truncated, stop_reason="max_tokens", output_tokens=MAX_SUMMARY_TOKENS)
    art = _make_article(importance=5)

    logs: list[str] = []
    sink_id = logger.add(logs.append, level="WARNING")
    try:
        result = summarize_article(art, client, prompt_template=_SIMPLE_PROMPT)
    finally:
        logger.remove(sink_id)

    assert result["summary"] == ""
    assert result["comment"] == ""
    assert result["tokens_out"] == MAX_SUMMARY_TOKENS
    assert any("길이 한도" in msg and "잘림" in msg for msg in logs)


def test_일반_JSON_파싱실패시_원인_로그_기록():
    """길이 한도 초과가 아닌 JSON 오류도 한국어 경고 로그를 남긴다"""
    client = _make_mock_client("JSON이 아닌 일반 텍스트", stop_reason="end_turn")
    art = _make_article(importance=5)

    logs: list[str] = []
    sink_id = logger.add(logs.append, level="WARNING")
    try:
        result = summarize_article(art, client, prompt_template=_SIMPLE_PROMPT)
    finally:
        logger.remove(sink_id)

    assert result["summary"] == ""
    assert result["comment"] == ""
    assert any("JSON 형식 오류" in msg for msg in logs)


def test_토큰한도_도달했지만_JSON_성공시에도_경고_로그():
    """stop_reason이 max_tokens이면 파싱에 성공해도 한도 도달 경고를 남긴다"""
    client = _make_mock_client(
        '{"summary": "요약", "comment": "코멘트"}',
        stop_reason="max_tokens",
        output_tokens=MAX_SUMMARY_TOKENS,
    )
    art = _make_article(importance=5)

    logs: list[str] = []
    sink_id = logger.add(logs.append, level="WARNING")
    try:
        result = summarize_article(art, client, prompt_template=_SIMPLE_PROMPT)
    finally:
        logger.remove(sink_id)

    assert result["summary"] == "요약"
    assert any("길이 한도" in msg for msg in logs)


def test_본문없는_영상기사는_Sonnet_스킵하고_영상_안내문구_반환():
    """유튜브 영상 기사가 본문 부족이면 Sonnet을 호출하지 않고(비용 0원) 영상 안내 문구를 반환한다"""
    client = MagicMock()
    video_art = Article(
        title="경남교육청, 지방교육교부금법 개정안 의결에 유감",
        url="https://www.youtube.com/watch?v=2pccn7hfogQ",
        source="MBC경남",
        summary="",
    )
    video_art.importance = 4
    video_art.category = "youth"
    video_art.scope = "gyeongnam"

    result = summarize_article(video_art, client, prompt_template=_SIMPLE_PROMPT)

    assert not client.messages.create.called
    assert video_art.low_content is True
    assert result["summary"] == VIDEO_CONTENT_SUMMARY
    assert result["tokens_in"] == 0
    assert result["tokens_out"] == 0


def test_본문없는_일반기사는_기존_본문미확인_문구_유지():
    """영상이 아닌 일반 기사가 본문 부족이면 기존 LOW_CONTENT_SUMMARY를 반환한다"""
    client = MagicMock()
    text_art = Article(
        title="짧은 기사 제목",
        url="https://www.example.com/news/1",
        source="경남신문",
        summary="",
    )
    text_art.importance = 4
    text_art.category = "labor"
    text_art.scope = "gyeongnam"

    result = summarize_article(text_art, client, prompt_template=_SIMPLE_PROMPT)

    assert not client.messages.create.called
    assert text_art.low_content is True
    assert result["summary"] == LOW_CONTENT_SUMMARY


def test_방송원고있는_KBS경남_유튜브기사는_정상_Sonnet_요약():
    """KBS경남 유튜브 기사라도 방송 원고가 충분(80자 이상)하면 Sonnet으로 정상 요약한다"""
    client = _make_mock_client('{"summary": "KBS 방송 요약입니다.", "comment": "도당 관점입니다."}')
    kbs_art = Article(
        title="BNK 경남-부산은행 합병 검토",
        url="https://www.youtube.com/watch?v=0EZblgogbCc",
        source="KBS경남",
        summary="[앵커] BNK금융지주가 경남은행과 부산은행 합병 가능성을 공식 검토하기로 했습니다. " * 3,
    )
    kbs_art.importance = 5
    kbs_art.category = "labor"
    kbs_art.scope = "gyeongnam"

    result = summarize_article(kbs_art, client, prompt_template=_SIMPLE_PROMPT)

    assert client.messages.create.called
    assert kbs_art.low_content is False
    assert result["summary"] == "KBS 방송 요약입니다."


def test_요약_프롬프트에_본문없는_사업장_경남연결_추측금지_명시():
    """summarize.txt에 본문에 없는 기업 사업장 위치나 경남 지역 연결 추측 금지 규칙이 포함된다"""
    from src.summarize import PROMPT_PATH

    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "본문에 없는 기업 사업장 위치나 경남 지역과의 연결을 추측·지어내지 말 것" in prompt
    assert "기준일(오늘): {today}" in prompt
    formatted = prompt.format(
        today="2026년 12월 7일",
        title="삼성전자 D램 기술 유출",
        source="뉴스필드",
        category="other",
        scope="national",
        content="본문",
    )
    assert "기준일(오늘): 2026년 12월 7일" in formatted
    assert "삼성전자 D램 기술 유출" in formatted


def test_요약_프롬프트에_KST_오늘날짜_전달():
    """summarize_article은 기본 프롬프트에 KST 기준 오늘 날짜를 포함해 Claude에 전달한다"""
    # UTC 기준 12월 6일 20:00은 한국 시간(KST) 기준 12월 7일 05:00
    utc_time = datetime(2026, 12, 6, 20, 0, 0, tzinfo=UTC)
    assert _get_kst_today(utc_time) == "2026년 12월 7일"

    client = _make_mock_client('{"summary": "내년도 예산안 심사 요약", "comment": "도당 관점"}')
    art = _make_article(importance=5)

    with patch("src.summarize._get_kst_today", return_value="2026년 12월 7일"):
        result = summarize_article(art, client)

    sent_prompt = client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "기준일(오늘): 2026년 12월 7일" in sent_prompt
    assert "본문에 없는 연도를 임의로 추측해 적지 말 것" in sent_prompt
    assert result["summary"] == "내년도 예산안 심사 요약"


def test_today_플레이스홀더_없는_커스텀_템플릿도_오류없이_동작():
    """{today} 플레이스홀더가 없는 커스텀 prompt_template을 넘겨도 KeyError 없이 동작한다"""
    client = _make_mock_client('{"summary": "커스텀 템플릿 요약", "comment": "코멘트"}')
    art = _make_article(importance=4)
    custom_template = "제목={title}\n출처={source}\n분류={category}/{scope}\n본문={content}"

    result = summarize_article(art, client, prompt_template=custom_template)

    sent_prompt = client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert art.title in sent_prompt
    assert "{today}" not in sent_prompt
    assert result["summary"] == "커스텀 템플릿 요약"


def test_120자미만_말줄임표로_끝나는_잘린_미리보기는_low_content로_스킵한다():
    """12/12 진주인터넷뉴스 사례처럼 80~119자이고 '...'/'…'로 끝나는 잘린 조각은 Sonnet을 스킵한다."""
    for suffix in ("...", "…"):
        client = MagicMock()
        snippet = (
            "진주시가 내년도 지역 복지·돌봄 예산 집행 계획을 발표하며 시민단체와 현장 의견을 폭넓게 수렴하기로 했다. "
            "시 관계자는 주요 사업 현장 점검을 이어갈 예정" + suffix
        )
        assert 80 <= len(snippet) < 120
        art = Article(
            title="진주시 내년도 복지 예산 집행 계획 발표 - 진주인터넷뉴스",
            url="https://www.jinju.news/article/12345",
            source="구글알리미-진주",
            summary=snippet,
        )
        art.importance = 4
        art.category = "welfare_care"
        art.scope = "gyeongnam"

        result = summarize_article(art, client, prompt_template=_SIMPLE_PROMPT)

        assert not client.messages.create.called
        assert art.low_content is True
        assert result["summary"] == f"{snippet} {PARTIAL_PREVIEW_SUFFIX}"
        assert len(result["summary"]) <= PREVIEW_FALLBACK_MAX_LENGTH
        assert result["comment"] == ""
        assert result["tokens_in"] == 0
        assert result["tokens_out"] == 0


def test_80자이상_완결본문과_120자이상_말줄임표_본문은_정상_Sonnet_요약한다():
    """정상적인 80자 이상 완결 문장이나 120자 이상 본문은 잘린 미리보기 차단 대상이 아니다."""
    complete_90 = (
        "진주시가 내년도 지역 복지·돌봄 예산 집행 계획을 발표하며 시민단체와 현장 의견을 폭넓게 수렴하기로 했다. "
        "시 관계자는 주요 사업 현장 점검도 함께 추진한다고 밝혔다."
    )
    assert 80 <= len(complete_90) < 120
    assert not complete_90.endswith(("...", "…"))

    art_complete = _make_article(importance=4)
    art_complete.summary = complete_90
    client1 = _make_mock_client('{"summary": "완결 본문 요약", "comment": "코멘트"}')
    res1 = summarize_article(art_complete, client1, prompt_template=_SIMPLE_PROMPT)
    assert client1.messages.create.called
    assert art_complete.low_content is False
    assert res1["summary"] == "완결 본문 요약"

    long_ellipsis = "경남도의회가 내년도 예산안 심사 과정에서 복지·노동 관련 사업비를 집중 점검했다. " * 3 + "..."
    assert len(long_ellipsis) >= 120
    art_long = _make_article(importance=4)
    art_long.summary = long_ellipsis
    client2 = _make_mock_client('{"summary": "긴 본문 요약", "comment": "코멘트"}')
    res2 = summarize_article(art_long, client2, prompt_template=_SIMPLE_PROMPT)
    assert client2.messages.create.called
    assert art_long.low_content is False
    assert res2["summary"] == "긴 본문 요약"


def test_요약_프롬프트에_기관성격_추측단정_금지_규칙이_있다():
    """summarize.txt에 노조명만으로 사립병원을 공공병원으로 단정하는 등 기관 성격 추측 금지 규칙이 포함된다."""
    from src.summarize import PROMPT_PATH

    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "공공병원" in prompt
    assert "사립병원" in prompt
    assert "추측·단정하지 말 것" in prompt
    formatted = prompt.format(
        today="2026년 12월 13일",
        title="공공운수노조 울산대병원분회 파업 돌입",
        source="민중의소리",
        category="labor",
        scope="national",
        content="울산대병원 노조가 처우 개선을 요구하며 파업에 돌입했다.",
    )
    assert "공공병원" in formatted


def test_본문미확보_기사에_실질적_짧은_미리보기가_있으면_미리보기와_부분확인_안내를_채운다():
    """80자 미만이지만 25자 이상의 유의미한 구글알리미 미리보기가 있으면 빈 요약 대신 미리보기+안내를 반환한다."""
    client = MagicMock()
    preview_76 = (
        "경남 밀양의 한 창고 신축 현장에서 벌목 작업을 하던 40대 노동자가 쓰러진 나무에 맞아 숨져 경찰이 조사 중이다."
    )
    assert 25 <= len(preview_76) < 80

    art = Article(
        title="밀양 창고 신축 현장서 벌목하던 40대 노동자 숨져 - 연합뉴스",
        url="https://www.yna.co.kr/amp/view/AKR20261216089100051",
        source="구글알리미-경남노동",
        summary=preview_76,
    )
    art.importance = 4
    art.category = "labor"
    art.scope = "gyeongnam"

    result = summarize_article(art, client, prompt_template=_SIMPLE_PROMPT)

    assert not client.messages.create.called
    assert art.low_content is True
    assert result["summary"] == f"{preview_76} {PARTIAL_PREVIEW_SUFFIX}"
    assert len(result["summary"]) <= PREVIEW_FALLBACK_MAX_LENGTH
    assert result["tokens_in"] == 0
    assert result["tokens_out"] == 0


def test_low_content_긴_미리보기도_150자_한도_이내로_잘라_안내한다():
    """저작권 준수를 위해 low_content 기사의 미리보기 안내는 전체 150자 이내로 제한된다."""
    client = MagicMock()
    long_preview = (
        "경상남도 창원시 의창구 산업단지 내 협력업체 노동자들이 임금 체불 해결과 원청의 직접 교섭을 요구하며 "
        "시청 앞에서 기자회견을 열고 노동부의 특별근로감독을 촉구했다. 노조는 다음 주 총파업 찬반투표에 들어갈 계획이다."
    )
    art = Article(
        title="창원산단 협력업체 노조 임금 체불 해결 촉구",
        url="https://example.com/news/long-low-content",
        source="구글알리미-경남노동",
        summary=long_preview,
        low_content=True,
    )
    art.importance = 4

    result = summarize_article(art, client, prompt_template=_SIMPLE_PROMPT)

    assert not client.messages.create.called
    assert result["summary"].endswith(PARTIAL_PREVIEW_SUFFIX)
    assert len(result["summary"]) <= PREVIEW_FALLBACK_MAX_LENGTH


def test_본문미확보_기사가_빈요약_안내문_URL조각_유튜브구독문구뿐이면_기본문구를_유지한다():
    """실질적 기사 문장이 없는 빈 요약·25자 미만·URL 조각·유튜브 구독 안내문·보안 안내문은 기존 LOW_CONTENT_SUMMARY를 유지한다."""
    non_meaningful_summaries = [
        "",
        "짧은 스니펫 15자 미만",
        "https://www.yna.co.kr/view/AKR20261216089100051 원문 보기",
        "구독과 좋아요, 알림 설정 부탁드립니다! 유튜브 채널에서 더 많은 소식을 만나보세요.",
        "접근이 차단되었습니다. 로봇이 아닙니다 보안 확인을 완료해 주세요.",
        "무단전재 및 재배포 금지 저작권자 연합뉴스 뉴스 제공 안내문입니다.",
        "창원시청 보도자료 제목 그대로 반복하는 경우의 예시 제목입니다",
    ]

    for idx, bad_summary in enumerate(non_meaningful_summaries):
        client = MagicMock()
        art = Article(
            title="창원시청 보도자료 제목 그대로 반복하는 경우의 예시 제목입니다",
            url=f"https://example.com/news/bad-{idx}",
            source="경남신문",
            summary=bad_summary,
        )
        art.importance = 4
        art.category = "labor"
        art.scope = "gyeongnam"

        result = summarize_article(art, client, prompt_template=_SIMPLE_PROMPT)

        assert not client.messages.create.called
        assert art.low_content is True
        assert result["summary"] == LOW_CONTENT_SUMMARY, f"failed for: {bad_summary!r}"


def test_요약_프롬프트에_충분한_본문시_원문확인필요_단서_반복금지_규칙이_있다():
    """summarize.txt에 충분한 본문이 있을 때 불필요한 원문 확인 필요 단서를 반복하지 않고 추측 금지 규칙을 유지한다."""
    from src.summarize import PROMPT_PATH

    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "원문 확인 필요" in prompt
    assert "덧붙이지 말고" in prompt
    assert "추측하지 말고" in prompt
    formatted = prompt.format(
        today="2026년 12월 21일",
        title="경남도민일보 500자 보완 기사",
        source="경남도민일보",
        category="labor",
        scope="gyeongnam",
        content="충분한 길이의 본문 내용 " * 25,
    )
    assert "2026년 12월 21일" in formatted


def test_요약_프롬프트에_연대정당은_노동당_녹색당으로_명시된다():
    """summarize.txt에 allied_parties가 노동당·녹색당(정의당·노동당·녹색당 3당 연대) 기준으로 명시된다."""
    from src.summarize import PROMPT_PATH

    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "allied_parties 기사(노동당·녹색당)" in prompt
    assert "정의당·노동당·녹색당 3당 연대" in prompt
    assert "진보당" not in prompt
