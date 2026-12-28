"""
weekly_summary.py 및 주간 보고서 텔레그램 HTML 포맷·발송 단위 테스트
"""

import json
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.telegram_push import (
    MAX_MESSAGE_LENGTH,
    WEEKLY_DIVIDER,
    _markdown_to_telegram_html,
    format_weekly_summary_message,
    send_telegram,
    split_message,
)
from src.weekly_summary import (
    MAX_ACTION_ARTICLES,
    MAX_IMPORTANT_ARTICLES,
    SUMMARY_MAX_CHARS,
    generate_weekly_summary,
)


def _extract_payload_from_prompt(prompt_text: str) -> dict:
    """주간 요약 프롬프트 문자열에 삽입된 JSON 페이로드를 파싱한다"""
    start_idx = prompt_text.index("{")
    end_idx = prompt_text.rindex("}") + 1
    return json.loads(prompt_text[start_idx:end_idx])


def test_format_weekly_summary_message():
    """주간 요약 메시지 포맷팅 기본 검증 (헤더 <b> 태그 포함)"""
    msg = format_weekly_summary_message(
        summary_text="📌 이번 주 3대 이슈\n1. STX 파업",
        start_date="2026-08-01",
        end_date="2026-08-07",
        total_articles=50,
    )

    assert "<b>📊 [주간 브리핑] 경남도당 이슈 주간 리포트</b>" in msg
    assert "2026-08-01 ~ 2026-08-07" in msg
    assert "50건" in msg
    assert "STX 파업" in msg


def test_format_weekly_summary_converts_markdown_to_telegram_html():
    """마크다운 기호(###, **, ---, -)와 특수문자(<, >, &)가 안전한 텔레그램 HTML로 변환된다"""
    raw_markdown = (
        "## 📌 이번 주 핵심 리포트\n"
        "### 1. **한화오션 추락사** <중대재해> & 대응\n"
        "---\n"
        "- **발생 시점**: 12월 25일 거제조선소\n"
        "- **영향**: A < B & C > D 비교 분석\n"
        "### 2. 도당 행동 권고\n"
        "* **성명 발표** 및 현장 연대\n"
    )

    msg = format_weekly_summary_message(
        summary_text=raw_markdown,
        start_date="2026-12-21",
        end_date="2026-12-27",
        total_articles=3100,
    )

    # 생 마크다운 기호가 남지 않아야 한다
    assert "**" not in msg
    assert "###" not in msg
    assert "## " not in msg
    assert "\n---\n" not in msg

    # 유효한 텔레그램 HTML 태그와 이스케이프가 적용돼야 한다
    assert "<b>📌 이번 주 핵심 리포트</b>" in msg
    assert "<b>1. 한화오션 추락사 &lt;중대재해&gt; &amp; 대응</b>" in msg
    assert WEEKLY_DIVIDER in msg
    assert "• <b>발생 시점</b>: 12월 25일 거제조선소" in msg
    assert "• <b>영향</b>: A &lt; B &amp; C &gt; D 비교 분석" in msg
    assert "<b>2. 도당 행동 권고</b>" in msg
    assert "• <b>성명 발표</b> 및 현장 연대" in msg
    # 중첩 <b><b> 태그가 생기지 않아야 한다
    assert "<b><b>" not in msg
    assert msg.count("<b>") == msg.count("</b>")


def test_markdown_to_telegram_html_handles_existing_bold_and_unclosed_tag():
    """AI가 직접 출력한 <b> 태그는 내부 특수문자를 안전하게 이스케이프하고 미닫힘 태그는 무력화한다"""
    text = "<b>노조 & 원청 <교섭></b> 진행\n미완성 <b>태그만 있는 줄"
    converted = _markdown_to_telegram_html(text)

    assert "<b>노조 &amp; 원청 &lt;교섭&gt;</b> 진행" in converted
    assert "미완성 &lt;b&gt;태그만 있는 줄" in converted
    assert converted.count("<b>") == converted.count("</b>")


def test_split_message_preserves_telegram_html_tags_on_long_weekly_summary():
    """4096자를 넘는 HTML 주간 요약 분할 시 <b> 태그가 중간에 깨지지 않는다"""
    paragraphs = [
        f"### {i}. **경남 주간 핵심 이슈 {i}번**\n"
        f"- **내용**: " + ("경남 노동·기후 현안 분석 요약 문장입니다. " * 10)
        for i in range(1, 25)
    ]
    formatted = format_weekly_summary_message(
        summary_text="\n\n".join(paragraphs),
        start_date="2026-12-21",
        end_date="2026-12-27",
        total_articles=2500,
    )
    assert len(formatted) > MAX_MESSAGE_LENGTH

    chunks = split_message(formatted)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert len(chunk) <= MAX_MESSAGE_LENGTH
        assert chunk.count("<b>") == chunk.count("</b>")
        # 잘린 열린 태그(<b 등)가 없어야 한다
        assert not re.search(r"<[^>]*$", chunk)


@pytest.mark.asyncio
async def test_send_telegram_passes_parse_mode_only_when_requested():
    """send_telegram은 parse_mode='HTML' 지정 시에만 payload에 포함하고 기본값은 생략한다"""
    captured_payloads: list[dict] = []

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"ok": True}

    async def fake_post(url, json=None, timeout=30):
        captured_payloads.append(json)
        return mock_response

    mock_client = AsyncMock()
    mock_client.post.side_effect = fake_post
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch("src.telegram_push.httpx.AsyncClient", return_value=mock_client):
        ok_html = await send_telegram("<b>주간 요약</b>", "tok", "chan", parse_mode="HTML")
        ok_plain = await send_telegram("일반 브리핑", "tok", "chan")

    assert ok_html is True
    assert ok_plain is True
    assert captured_payloads[0]["parse_mode"] == "HTML"
    assert "parse_mode" not in captured_payloads[1]


@patch("src.weekly_summary.anthropic.Anthropic")
def test_generate_weekly_summary(mock_anthropic_class):
    """주간 요약 생성 함수 기본 검증 (모킹)"""
    mock_client = MagicMock()
    mock_anthropic_class.return_value = mock_client

    mock_response = MagicMock()
    mock_response.content = [MagicMock(type="text", text="요약 본문 테스트")]
    mock_response.usage.input_tokens = 100
    mock_response.usage.output_tokens = 50
    mock_client.messages.create.return_value = mock_response

    storage = MagicMock()
    storage.get_recent_articles.return_value = [
        {"title": "기사 1", "category": "labor", "importance": 4, "briefing_date": "2026-08-10"}
    ]

    summary_text, start_str, end_str, total_cnt, tokens_in, tokens_out = (
        generate_weekly_summary(storage, api_key="fake-key", days=7)
    )

    assert summary_text == "요약 본문 테스트"
    assert total_cnt == 1
    assert tokens_in == 100
    assert tokens_out == 50
    create_kwargs = mock_client.messages.create.call_args.kwargs
    assert "temperature" not in create_kwargs
    assert create_kwargs["max_tokens"] == 8000
    assert "messages" in create_kwargs


@patch("src.weekly_summary.anthropic.Anthropic")
def test_generate_weekly_summary_calls_messages_create_without_temperature(
    mock_anthropic_class,
):
    """주간 요약 API 호출 시 미지원 인자(temperature)를 전달하지 않는다"""
    mock_client = MagicMock()
    mock_anthropic_class.return_value = mock_client

    # 실제 SDK에서 temperature 인자가 들어오면 TypeError가 나는 상황을 재현
    def _strict_create(*, model, max_tokens, output_config, messages):
        resp = MagicMock()
        resp.content = [MagicMock(type="text", text="주간 요약 완료")]
        resp.usage.input_tokens = 200
        resp.usage.output_tokens = 80
        return resp

    mock_client.messages.create.side_effect = _strict_create

    storage = MagicMock()
    storage.get_recent_articles.return_value = [
        {"title": "경남 노동 현안", "category": "labor", "importance": 5, "briefing_date": "2026-12-07"}
    ]

    summary_text, _, _, total_cnt, tokens_in, tokens_out = generate_weekly_summary(
        storage, api_key="fake-key", days=7
    )

    assert summary_text == "주간 요약 완료"
    assert total_cnt == 1
    assert tokens_in == 200
    assert tokens_out == 80
    assert "temperature" not in mock_client.messages.create.call_args.kwargs


@patch("src.weekly_summary.anthropic.Anthropic")
def test_generate_weekly_summary_balances_all_7_days_even_when_latest_day_flooded(
    mock_anthropic_class,
):
    """최근 하루에 기사가 20건 이상 몰려 있어도 7일 전 기간의 주요·대응필요 기사가 고르게 포함된다"""
    mock_client = MagicMock()
    mock_anthropic_class.return_value = mock_client

    mock_response = MagicMock()
    mock_response.content = [MagicMock(type="text", text="7일 종합 요약")]
    mock_response.usage.input_tokens = 500
    mock_response.usage.output_tokens = 300
    mock_client.messages.create.return_value = mock_response

    dates = [f"2026-12-{day:02d}" for day in range(21, 28)]  # 7일치
    articles: list[dict] = []

    # 최근 하루(2026-12-27)에 서로 다른 주제의 4~5점 기사 25건 집중 (기존 슬라이싱 버그 재현 조건)
    dec27_topics = [
        "창원시 버스 준공영제 재정 개편 논의",
        "김해 경전철 적자 보전 갈등 심화",
        "진주 우주항공청 정주여건 개선 요구",
        "거제 조선업 하청 임금체불 대책 촉구",
        "양산 사송신도시 광역교통망 지연 논란",
        "통영 해상풍력 어민 상생협의체 출범",
        "사천 항공부품 중소기업 납품단가 갈등",
        "밀양 나노산단 환경영향평가 재검토",
        "함안 농공단지 외국인 노동자 기숙사 점검",
        "거창 공공산후조리원 의료진 확보 난항",
        "남해 해저터널 공사 소음 피해 민원",
        "하동 화력발전소 폐쇄 정의로운 전환 토론회",
        "산청 지리산 케이블카 찬반 주민 공청회",
        "함양 귀농 청년 주거지원 예산 축소 반발",
        "합천 태양광 발전단지 산사태 안전 점검",
        "창녕 우포늪 생태보전 조례 개정 추진",
        "의령 지역소멸대응기금 집행률 저조 지적",
        "고성 조선기자재 특구 인력난 해소 방안",
        "경남교육청 급식실 조리종사자 환기 개선",
        "경남도의회 출자출연기관 경영평가 공개",
        "마산해양신도시 개발사업 소송 2심 선고",
        "진해신항 건설 어업권 보상 협의 난항",
        "경남은행 합병 반대 노조 천막농성 돌입",
        "경남 공공기관 2차 이전 원점 재검토 촉구",
        "경남 올해 산업현장 중대재해 50명 사망",
    ]
    for i, topic in enumerate(dec27_topics):
        articles.append({
            "url_hash": f"hash-27-{i}",
            "url": f"https://example.com/27/{i}",
            "title": topic,
            "source": "경남신문",
            "category": "regional_politics",
            "importance": 5 if i < 3 else 4,
            "scope": "gyeongnam",
            "response_needed": "high" if i < 10 else "medium",
            "ai_summary": f"{topic}에 대한 12월 27일 요약입니다.",
            "briefing_date": "2026-12-27",
        })

    # 주초~주중(2026-12-21 ~ 2026-12-26) 각 날짜별 서로 다른 주제의 4~5점 기사 배치
    earlier_topics = {
        "2026-12-21": [
            "창원시 115억 관급공사 산재 원청 입찰 배제 누락",
            "DL이앤씨 노조 주 75시간 초과근무 노동청 고발",
            "김해시의회 내년 예산안 74억원 삭감 의결",
            "양산시 어린이집 보육교사 처우개선비 인상",
            "경남 청년월세 지원사업 신청 기준 완화",
        ],
        "2026-12-22": [
            "양산 산후조리원 보안 허점 개선 요구 확산",
            "진주시 대동 회생절차 협력업체 긴급 금융지원",
            "거제시의회 의정소식지 전자발행 조례 가결",
            "경남 여성농업인 특수건강검진 확대 시행",
            "창원 국가산단 노후 배관 정밀안전진단 착수",
        ],
        "2026-12-23": [
            "경남 학교 당직노동자 명절 유급휴가 보장 요구",
            "양산시장 캠프 회계책임자 불송치 처분 규탄",
            "진주 시내버스 노선 개편 주민 불편 민원",
            "통영 굴 양식장 미세플라스틱 저감 시범사업",
            "김해 외국인 주민 지원센터 통역 인력 확충",
        ],
        "2026-12-24": [
            "원청 하청노동자 안전 교섭 의제 선별 논란",
            "조선·방산·우주항공 공공기관 경남 이전 제외 반발",
            "HD현대중공업 이주노동자 안전 소통 체계 지적",
            "경남도 기후위기 대응 탄소중립 기본계획 점검",
            "거제 장애인 이동권 보장 저상버스 도입 촉구",
        ],
        "2026-12-25": [
            "필수 의약품 주사제 공급 중단 환자 피해 우려",
            "양산 봉안시설 갈등 해소 주민협의체 가동",
            "장애인 휠체어 경사로 설치 기준 위반 점검",
            "거제 재난 대피소 반려동물 임시보호 추진",
            "경남 겨울철 취약계층 난방비 긴급 지원",
        ],
        "2026-12-26": [
            "BNK 금융지주 은행부문 통합 노조 반발 격화",
            "경남도의회 공공기관 지방이전 홀대 규탄 성명",
            "창원 대형 관광시설 70억 예산 타당성 논란",
            "경남 시군 출산장려금 지원 격차 해소 과제",
            "진해 도심 불법 낙서 주민 불안 치안 강화",
        ],
    }
    for d in dates[:-1]:
        for j, topic in enumerate(earlier_topics[d]):
            articles.append({
                "url_hash": f"hash-{d}-{j}",
                "url": f"https://example.com/{d}/{j}",
                "title": topic,
                "source": "경남도민일보",
                "category": "labor" if j % 2 == 0 else "climate",
                "importance": 5 if j == 0 else 4,
                "scope": "gyeongnam",
                "response_needed": "high" if j < 2 else "none",
                "ai_summary": f"{topic}에 대한 {d} 발송 요약",
                "briefing_date": d,
            })

    # 12월 25일 핵심 5점 사건 (발송 완료본 + 미발송 중복본 2건)
    articles.extend([
        {
            "url_hash": "hanwha-sent",
            "url": "https://example.com/hanwha-sent",
            "title": "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
            "source": "거제신문",
            "category": "labor",
            "importance": 5,
            "scope": "gyeongnam",
            "response_needed": "high",
            "ai_summary": "성탄절인 25일 거제 한화오션 조선소에서 40대 하청 노동자가 작업 중 추락해 숨졌다.",
            "summary": "원본 짧은 요약",
            "briefing_date": "2026-12-25",
        },
        {
            "url_hash": "hanwha-dup-1",
            "url": "https://example.com/hanwha-dup-1",
            "title": "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
            "source": "다른매체",
            "category": "labor",
            "importance": 5,
            "scope": "gyeongnam",
            "response_needed": "high",
            "ai_summary": "",
            "summary": "미발송 중복 기사",
            "briefing_date": "2026-12-25",
        },
        {
            "url_hash": "hanwha-sent",  # 동일 url_hash 중복
            "url": "https://example.com/hanwha-sent",
            "title": "한화오션 추락사 재수집 기사",
            "source": "거제신문",
            "category": "labor",
            "importance": 5,
            "scope": "gyeongnam",
            "response_needed": "high",
            "ai_summary": "",
            "briefing_date": "2026-12-25",
        },
    ])

    storage = MagicMock()
    storage.get_recent_articles.return_value = articles

    generate_weekly_summary(storage, api_key="fake-key", days=7)

    sent_prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    payload = _extract_payload_from_prompt(sent_prompt)

    top_articles = payload["top_important_articles"]
    action_articles = payload["action_needed_articles"]

    # 1. 상한 준수
    assert len(top_articles) <= MAX_IMPORTANT_ARTICLES
    assert len(action_articles) <= MAX_ACTION_ARTICLES

    # 2. 7일 전 기간(2026-12-21 ~ 2026-12-27) 모든 날짜가 주요 기사·대응 필요 기사에 고르게 포함
    top_dates = {a["date"] for a in top_articles}
    action_dates = {a["date"] for a in action_articles}
    assert top_dates == set(dates)
    assert action_dates == set(dates)

    # 주초~주중 각 날짜가 최소 4건 이상 확보되고, 최근 하루(12-27)가 전체를 독점하지 않아야 한다
    for earlier_date in dates[:-1]:
        earlier_count = sum(1 for a in top_articles if a["date"] == earlier_date)
        assert earlier_count >= 4
    dec27_count = sum(1 for a in top_articles if a["date"] == "2026-12-27")
    assert dec27_count <= len(top_articles) // 2

    # 3. 주중 핵심 5점 사건(한화오션 추락사)이 발송본 기준으로 정확히 1건만 포함 (중복 제거 + 발송본 우선)
    hanwha_items = [a for a in top_articles if "한화오션" in a["title"]]
    assert len(hanwha_items) == 1
    assert "40대 하청 노동자" in hanwha_items[0]["summary"]
    assert hanwha_items[0]["source"] == "거제신문"

    # 4. 날짜별 전체 기사 분포(daily_counts) 포함
    assert set(payload["daily_counts"].keys()) == set(dates)
    assert payload["daily_counts"]["2026-12-27"] == 25


@patch("src.weekly_summary.anthropic.Anthropic")
def test_generate_weekly_summary_prioritizes_sent_articles_and_truncates_long_summary(
    mock_anthropic_class,
):
    """발송된 기사(ai_summary 존재)를 미발송 기사보다 우선 선정하고 긴 요약은 절제한다"""
    mock_client = MagicMock()
    mock_anthropic_class.return_value = mock_client

    mock_response = MagicMock()
    mock_response.content = [MagicMock(type="text", text="요약 완료")]
    mock_response.usage.input_tokens = 120
    mock_response.usage.output_tokens = 60
    mock_client.messages.create.return_value = mock_response

    long_summary = "경남 조선업 하청 노동자 처우 개선 요구가 확산되고 있다. " * 20
    storage = MagicMock()
    storage.get_recent_articles.return_value = [
        {
            "url_hash": "unsent-1",
            "url": "https://example.com/unsent-1",
            "title": "창원 공단 하청 노동자 처우 개선 기자회견",
            "source": "미발송매체",
            "category": "labor",
            "importance": 4,
            "scope": "gyeongnam",
            "response_needed": "high",
            "ai_summary": "",
            "summary": "미발송 원본 요약",
            "briefing_date": "2026-12-24",
        },
        {
            "url_hash": "sent-1",
            "url": "https://example.com/sent-1",
            "title": "창원 공단 하청 노동자 처우 개선 기자회견",
            "source": "경남도민일보",
            "category": "labor",
            "importance": 4,
            "scope": "gyeongnam",
            "response_needed": "high",
            "ai_summary": long_summary,
            "summary": "",
            "briefing_date": "2026-12-24",
        },
    ]

    generate_weekly_summary(storage, api_key="fake-key", days=7)

    sent_prompt = mock_client.messages.create.call_args.kwargs["messages"][0]["content"]
    payload = _extract_payload_from_prompt(sent_prompt)
    top_articles = payload["top_important_articles"]

    assert len(top_articles) == 1
    assert top_articles[0]["source"] == "경남도민일보"
    assert len(top_articles[0]["summary"]) <= SUMMARY_MAX_CHARS
    assert top_articles[0]["summary"].endswith("…")
