"""classify 모듈 단위 테스트

분류 성공/실패에 따라 classified_ok 플래그가 올바르게 세팅되는지 검증한다.
이 플래그는 수집 단계 seen 기록(재수집 방지 + 장애 기사 복구)의 기준이 되므로 중요하다.
Claude API 호출은 모두 모킹한다 — 실제 호출 금지(CLAUDE.md 규칙).
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import anthropic
import httpx

from src.classify import (
    ALLIED_PARTY_KEYWORDS,
    LOW_CONTENT_GUARD,
    NON_ALLIED_PARTY_KEYWORDS,
    PROMPT_PATH,
    build_classify_request,
    classify_article,
    normalize_source_for_classify,
    resolve_allied_party_category,
    resolve_justice_party_category,
    validate_allied_party_category,
    validate_justice_party_category,
)
from src.collect import Article


def _make_client(text: str = "", raise_exc: Exception | None = None) -> MagicMock:
    """Anthropic 클라이언트 모킹 헬퍼 (답 앞에 사고 블록이 먼저 오는 실제 응답 모양)"""
    client = MagicMock()
    if raise_exc is not None:
        client.messages.create.side_effect = raise_exc
    else:
        client.messages.create.return_value = SimpleNamespace(
            content=[
                SimpleNamespace(type="thinking", thinking="", signature="sig"),
                SimpleNamespace(type="text", text=text),
            ],
            usage=SimpleNamespace(
                input_tokens=10,
                output_tokens=5,
                cache_creation_input_tokens=0,
                cache_read_input_tokens=1000,
            ),
        )
    return client


def _connection_error() -> anthropic.APIConnectionError:
    return anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))


# 본문 길이 가드를 넘기 위한 충분히 긴 요약
_LONG_SUMMARY = "정의당 경남도당이 노동 정책을 발표했다. " * 5
_TEMPLATE = "제목:{title}\n요약:{summary}\n매체:{source}"


def _make_article() -> Article:
    return Article(
        title="정의당 경남도당 노동 정책 발표",
        url="http://example.com/1",
        source="경남도민일보",
        summary=_LONG_SUMMARY,
    )


def test_분류_성공시_classified_ok_True():
    """정상 JSON 응답이면 classified_ok=True"""
    client = _make_client(
        text='{"category":"justice_party","importance":4,"scope":"gyeongnam"}'
    )
    result = classify_article(_make_article(), client, _TEMPLATE)

    assert result["classified_ok"] is True
    assert result["category"] == "justice_party"
    assert result["importance"] == 4


def test_API_오류시_classified_ok_False():
    """크레딧 소진 등 API 오류면 classified_ok=False (재시도 대상)"""
    client = _make_client(raise_exc=_connection_error())
    result = classify_article(_make_article(), client, _TEMPLATE)

    assert result["classified_ok"] is False
    assert result["importance"] == 1  # FALLBACK_IMPORTANCE


def test_HTTP_오류시_classified_ok_False():
    """서버가 오류 코드를 돌려주면 classified_ok=False"""
    request = httpx.Request("POST", "https://api.anthropic.com")
    client = _make_client(raise_exc=anthropic.RateLimitError(
        "rate limited", response=httpx.Response(429, request=request), body=None
    ))
    result = classify_article(_make_article(), client, _TEMPLATE)

    assert result["classified_ok"] is False


def test_JSON_파싱_실패시_classified_ok_False():
    """응답이 JSON이 아니면 classified_ok=False"""
    client = _make_client(text="이건 JSON이 아닙니다")
    result = classify_article(_make_article(), client, _TEMPLATE)

    assert result["classified_ok"] is False



def test_response_needed_high_파싱():
    """response_needed=high가 정상 파싱됨"""
    client = _make_client(
        text='{"category":"labor","importance":5,"scope":"gyeongnam","response_needed":"high"}'
    )
    result = classify_article(_make_article(), client, _TEMPLATE)
    assert result["classified_ok"] is True
    assert result["response_needed"] == "high"


def test_response_needed_medium_파싱():
    """response_needed=medium이 정상 파싱됨"""
    client = _make_client(
        text='{"category":"labor","importance":3,"scope":"national","response_needed":"medium"}'
    )
    result = classify_article(_make_article(), client, _TEMPLATE)
    assert result["response_needed"] == "medium"


def test_response_needed_없으면_none():
    """응답에 response_needed가 없으면 기본값 none"""
    client = _make_client(
        text='{"category":"labor","importance":3,"scope":"national"}'
    )
    result = classify_article(_make_article(), client, _TEMPLATE)
    assert result["response_needed"] == "none"


def test_response_needed_잘못된_값_none으로():
    """response_needed에 허용되지 않은 값이면 none으로 변경"""
    client = _make_client(
        text='{"category":"labor","importance":3,"scope":"national","response_needed":"urgent"}'
    )
    result = classify_article(_make_article(), client, _TEMPLATE)
    assert result["response_needed"] == "none"


def test_분류_실패시_response_needed_none():
    """분류 실패(API 오류)면 response_needed도 기본값 none"""
    client = _make_client(raise_exc=_connection_error())
    result = classify_article(_make_article(), client, _TEMPLATE)
    assert result["classified_ok"] is False
    assert result["response_needed"] == "none"


def test_Article_기본값_none():
    """Article 생성 시 response_needed 기본값이 none"""
    art = Article(title="테스트", url="http://x.com", source="test")
    assert art.response_needed == "none"


def test_분류_프롬프트에_정의당_핵심발언_논평_4점_기준이_있다():
    """자당 과대평가 방지(단순 행사·인사·일정 3점)와 핵심 발언·논평 4점 기준이 모두 명시된다."""
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "정의당 단순 행사·인사·일정 보도자료는 기본적으로 3점" in prompt
    assert "당대표·지도부 발언 및 인터뷰" in prompt
    assert "정당 노선·진로·연대 논의" in prompt
    assert "주요 정책·예산 논평" in prompt
    assert "4점으로 분류한다" in prompt
    messages = build_classify_request(
        Article(title="정의당 당대표 인터뷰", url="http://x/1", source="테스트", summary="요약"),
        prompt,
    )
    assert messages["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "정의당 당대표 인터뷰" in messages["messages"][0]["content"]


def test_분류_프롬프트에_정의당_연대정당_시도당_지역위_공식논평_선거방침_4점_기준이_있다():
    """자당·연대정당 시도당·지역위 공식 정책 논평·현안 입장·선거 방침 4점 기준과 단순 행사·홍보 3점 이하 기준을 확인한다."""
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "시·도당 및 지역위원회의 공식 정책 논평" in prompt
    assert "노동·민생·기후 현안 공식 입장" in prompt
    assert "선거 방침(출마·미출마·연대 결정 등)" in prompt
    assert "대구시 노동감독과 신설" in prompt
    assert "경비노동자 휴게실 전수조사" in prompt
    assert "지방선거 비례대표 후보 미출마" in prompt
    assert "노동당·녹색당(allied_parties)" in prompt
    assert "단순 행사 참석·안내" in prompt
    assert "단순 홍보성 보도자료" in prompt
    assert "3점 이하" in prompt

    messages = build_classify_request(
        Article(
            title='정의당 대구시당 "대구시 노동감독과 신설, 노동계 목소리부터 들어야"',
            url="http://x/daegu",
            source="구글알리미-정의당",
            summary="정의당 대구시당이 대구시 노동감독과 신설과 관련해 노동계 의견 수렴을 촉구하는 논평을 냈다.",
        ),
        prompt,
    )
    assert messages["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "정의당 대구시당" in messages["messages"][0]["content"]
    assert "출처: 구글알리미" in messages["messages"][0]["content"]


def test_분류_프롬프트에_양산_대량생산_구분_규칙이_있다():
    """'양산'이 대량 생산(量産)을 뜻할 때 경남 양산시로 오분류하지 않도록 명시한다."""
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "대량 생산(量産" in prompt
    assert "scope=gyeongnam으로 분류하지 말고 national로 처리한다" in prompt
    messages = build_classify_request(
        Article(title="HBM4 양산 돌입", url="http://x/2", source="테스트", summary="반도체 양산"),
        prompt,
    )
    assert "HBM4 양산 돌입" in messages["messages"][0]["content"]


def test_분류_프롬프트에_일반_채용공고_1_2점_기준이_있다():
    """일반 직원·공무직 채용 공고는 노동 정책 뉴스가 아니므로 1~2점으로 분류하도록 명시한다."""
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "일반 직원·공무직·기간제·강사 채용 공고" in prompt
    assert "중요도 1~2점으로 분류하고" in prompt


def test_분류_프롬프트에_부산울산단독_의전포토_사설상한_짧은본문_규칙이_있다():
    """12/8 개선 규칙 4종(부산·울산 단독 scope=national, 의전·포토 3점 이하, 사설·기고 최대 4점, 100자 미만 5점 금지)을 확인한다."""
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "부산·울산 단독" in prompt
    assert 'scope="national"' in prompt
    assert "명예조합원 가입" in prompt
    assert "[포토뉴스]" in prompt
    assert "중요도 3점 이하" in prompt
    assert "최대 4점" in prompt
    assert "5점 금지" in prompt
    assert "100자 미만" in prompt
    messages = build_classify_request(
        Article(title="부산시의회 청년예산 삭감", url="http://x/3", source="가야일보", summary="짧은 요약"),
        prompt,
    )
    assert "부산시의회 청년예산 삭감" in messages["messages"][0]["content"]


def test_기본_분류_요청은_system과_user를_분리해_캐싱_접두사를_고정한다():
    """기본 classify.txt는 고정 지침을 system, 기사별 제목·요약·출처를 user 메시지로 분리한다."""
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "{title}" not in prompt
    assert "{summary}" not in prompt
    assert "{source}" not in prompt
    assert "{{" not in prompt
    assert '{"category": "...", "importance": N, "scope": "...", "response_needed": "..."}' in prompt

    client = _make_client(
        text='{"category":"labor","importance":4,"scope":"gyeongnam","response_needed":"high"}'
    )
    art1 = Article(
        title="창원 공장 노동자 파업 돌입",
        url="http://example.com/a1",
        source="경남도민일보",
        summary=_LONG_SUMMARY,
    )
    art2 = Article(
        title="짧은 제목",
        url="http://example.com/a2",
        source="한겨레",
        summary="",
    )

    classify_article(art1, client)
    body1 = client.messages.create.call_args.kwargs
    classify_article(art2, client)
    body2 = client.messages.create.call_args.kwargs

    # 두 요청 모두 system과 user로 나뉘어 전송되며, system 접두사가 완전히 동일하다
    assert [m["role"] for m in body1["messages"]] == ["user"]
    assert [m["role"] for m in body2["messages"]] == ["user"]
    assert body1["system"] == body2["system"]
    assert body1["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "창원 공장 노동자 파업 돌입" not in body1["system"][0]["text"]
    assert "제목: 창원 공장 노동자 파업 돌입" in body1["messages"][0]["content"]
    assert "출처: 경남도민일보" in body1["messages"][0]["content"]
    assert LOW_CONTENT_GUARD not in body1["messages"][0]["content"]

    # 본문 미확인 기사는 LOW_CONTENT_GUARD가 system이 아닌 user 메시지에만 붙는다
    assert art2.low_content is True
    assert LOW_CONTENT_GUARD not in body2["system"][0]["text"]
    assert body2["messages"][0]["content"].startswith(LOW_CONTENT_GUARD)
    assert "제목: 짧은 제목" in body2["messages"][0]["content"]
    assert "요약: (요약 없음)" in body2["messages"][0]["content"]


def test_커스텀_템플릿_호환성_유지():
    """테스트 등에서 {title} 자리표시자가 있는 커스텀 템플릿을 넘겨도 기존처럼 안전하게 동작한다."""
    client = _make_client(
        text='{"category":"justice_party","importance":4,"scope":"gyeongnam","response_needed":"none"}'
    )
    short_article = Article(title="정의당 논평", url="http://example.com/s", source="테스트", summary="")
    result = classify_article(short_article, client, _TEMPLATE)

    assert result["classified_ok"] is True
    sent_messages = client.messages.create.call_args.kwargs["messages"]
    assert len(sent_messages) == 1
    assert sent_messages[0]["role"] == "user"
    assert sent_messages[0]["content"].startswith(LOW_CONTENT_GUARD)
    assert "제목:정의당 논평" in sent_messages[0]["content"]


def test_구글알리미_출처는_키워드_꼬리표를_떼고_AI에_전달하되_원본은_유지한다():
    """구글알리미-정의당·구글알리미-경남도의회 등은 AI에게 '구글알리미'로만 전달하고 원본 source는 보존한다."""
    assert normalize_source_for_classify("구글알리미-정의당") == "구글알리미"
    assert normalize_source_for_classify("구글알리미-경남도의회") == "구글알리미"
    assert normalize_source_for_classify("경남도민일보") == "경남도민일보"

    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    alert_article = Article(
        title="손솔, 법관 집단행동 내막 공개…탄핵 반대 동참 40%뿐",
        url="http://example.com/sonsol",
        source="구글알리미-정의당",
        summary="손솔 진보당 의원은 국회 법제사법위원회 긴급현안질의에서 표결 수치를 공개했다. " * 2,
    )

    # 기본 system/user 분리 경로
    messages = build_classify_request(alert_article, prompt)
    assert "출처: 구글알리미" in messages["messages"][0]["content"]
    assert "구글알리미-정의당" not in messages["messages"][0]["content"]
    assert alert_article.source == "구글알리미-정의당"

    # 커스텀 템플릿 경로
    custom_messages = build_classify_request(alert_article, _TEMPLATE)
    assert "매체:구글알리미" in custom_messages["messages"][0]["content"]
    assert "구글알리미-정의당" not in custom_messages["messages"][0]["content"]
    assert alert_article.source == "구글알리미-정의당"


def test_정의당_분류_사후검증이_노동당_녹색당만_연대정당으로_진보당_및_무관본문은_other로_교정한다():
    """justice_party 분류 시 본문에 정의당이 없고 노동당·녹색당이면 allied_parties, 진보당 등 타 정당·무관 본문이면 other로 교정."""
    # 1. 진보당·조국혁신당·기본소득당·사회민주당 기사는 justice_party 오분류 시 allied_parties가 아닌 other로 교정
    client = _make_client(
        text='{"category":"justice_party","importance":4,"scope":"national","response_needed":"none"}'
    )
    sonsol = Article(
        title="손솔, 법관 집단행동 내막 공개…탄핵 반대 동참 40%뿐 - OBC 더원방송",
        url="http://example.com/sonsol",
        source="구글알리미-정의당",
        summary="손솔 진보당 의원은 8일 국회 법제사법위원회 긴급현안질의에서 법관 내부 표결 수치를 공개했다. " * 2,
    )
    res_sonsol = classify_article(sonsol, client, _TEMPLATE)
    assert res_sonsol["category"] == "other"

    # 2. 노동당·녹색당 기사만 allied_parties로 교정
    labor_party = Article(
        title="기후위기 대응 공동행동 제안",
        url="http://example.com/lp",
        source="구글알리미-정의당",
        summary="녹색당과 노동당이 기후위기 대응 공동행동을 제안했다.",
        category="justice_party",
    )
    assert validate_justice_party_category(labor_party) is True
    assert labor_party.category == "allied_parties"

    # 3. 12/2 실사례: 개혁신당 등 정의당 무관 기사(본문 충분) → other로 교정
    reform_youtube = Article(
        title="Reform Party holds press conference on budget",
        url="http://example.com/reform",
        source="구글알리미-정의당",
        summary="개혁신당 지도부가 국회에서 내년도 예산안 관련 기자회견을 열고 입장을 밝혔다. " * 3,
    )
    res_reform = classify_article(reform_youtube, client, _TEMPLATE)
    assert res_reform["category"] == "other"

    # 4. 본문이 아직 비어 있는 짧은 기사는 1차 분류에서 바로 other로 버리지 않고 Step 5-b 보완 후 판정
    short_unfetched = Article(
        title="법관 집단행동 내막 공개",
        url="http://example.com/short",
        source="구글알리미-정의당",
        summary="",
        category="justice_party",
    )
    assert resolve_justice_party_category(short_unfetched) == "justice_party"

    # 5. Step 5-b 원문 보완(body_fetched=True) 이후 정의당 미언급이 확인되면 other로 교정
    short_unfetched.summary = "국회 법사위 회의에서 법관 내부 표결 수치가 공개됐다."
    short_unfetched.body_fetched = True
    assert validate_justice_party_category(short_unfetched) is True
    assert short_unfetched.category == "other"

    # 6. 제목·본문에 '정의당'이 명시된 정상 기사는 justice_party 유지
    real_jp = Article(
        title="정의당 경남도당, 공공의료 확충 촉구 논평",
        url="http://example.com/jp",
        source="구글알리미-정의당",
        summary="정의당 경남도당이 논평을 냈다.",
        category="justice_party",
    )
    assert validate_justice_party_category(real_jp) is False
    assert real_jp.category == "justice_party"


def test_연대정당_분류_사후검증이_노동당_녹색당만_유지하고_민주당블럭_정당은_other로_교정한다():
    """allied_parties는 오직 노동당·녹색당만 유지하고 진보당·조국혁신당·기본소득당·사회민주당은 other로 교정한다."""
    assert ALLIED_PARTY_KEYWORDS == ("노동당", "녹색당")
    assert set(NON_ALLIED_PARTY_KEYWORDS) == {"진보당", "조국혁신당", "기본소득당", "사회민주당"}

    client = _make_client(
        text='{"category":"allied_parties","importance":4,"scope":"national","response_needed":"none"}'
    )

    # 1. 노동당·녹색당 기사는 allied_parties 유지
    for party_name in ("노동당", "녹색당"):
        art = Article(
            title=f"{party_name}, 노동·기후 정의 실현 촉구 공식 성명",
            url=f"http://example.com/{party_name}",
            source="경남도민일보",
            summary=f"{party_name}이 공식 성명을 발표했다.",
        )
        res = classify_article(art, client, _TEMPLATE)
        assert res["category"] == "allied_parties"

    # 2. 진보당·조국혁신당·기본소득당·사회민주당이 allied_parties로 오분류되면 짧은 요약이어도 즉시 other로 교정
    for other_party in ("진보당", "조국혁신당", "기본소득당", "사회민주당"):
        art = Article(
            title=f"{other_party}, 국회 원내 현안 논평 발표",
            url=f"http://example.com/{other_party}",
            source="오마이뉴스",
            summary="",
        )
        res = classify_article(art, client, _TEMPLATE)
        assert res["category"] == "other", f"{other_party}는 allied_parties에서 제외돼야 함"

    # 3. 정당명 미언급 + 본문 미확보는 Step 5-b 전까지 임시 유지, 본문 보완 후 무관 확인 시 other로 교정
    short_pending = Article(
        title="기후정의 공동행동 기자회견",
        url="http://example.com/allied-pending",
        source="구글알리미",
        summary="",
        category="allied_parties",
    )
    assert resolve_allied_party_category(short_pending) == "allied_parties"
    short_pending.summary = "시민사회단체와 민주당 소속 의원들이 기자회견을 열었다."
    short_pending.body_fetched = True
    assert validate_allied_party_category(short_pending) is True
    assert short_pending.category == "other"


def test_분류_프롬프트에_연대정당_정의변경과_정의당_중앙당_공식성명_4점이상_기준이_명시된다():
    """연대정당(노동당·녹색당만) 정의, 민주당 블럭 제외 규칙, 정의당 중앙당 정치·외교·노동 공식 성명 4점 이상 기준을 검증한다."""
    prompt = PROMPT_PATH.read_text(encoding="utf-8")

    # 1. 연대정당은 오직 노동당·녹색당만 해당, 진보당·조국혁신당·기본소득당·사회민주당은 민주당 블럭/일반 정당으로 제외
    assert "오직 노동당·녹색당" in prompt
    assert "진보당·조국혁신당·기본소득당·사회민주당" in prompt
    assert "민주당 블럭" in prompt
    assert "절대 allied_parties에 넣지 말고" in prompt
    assert "노동당·녹색당·진보당" not in prompt

    # 2. 정의당 중앙당 주요 정치·외교·노동 공식 성명·논평 4점 이상 기준 + 단순 홍보·의전 3점 이하 중립성 유지
    assert "정의당 중앙당" in prompt
    assert "주요 정치·외교·노동 공식 성명·논평" in prompt
    assert "4점 이상으로 분류한다" in prompt
    assert "단순 홍보·의전" in prompt
    assert "3점 이하 유지" in prompt

    # 고정 system 프롬프트 규칙(캐싱): 자리표시자 미포함 확인
    assert "{title}" not in prompt
    assert "{summary}" not in prompt
    assert "{source}" not in prompt


def test_분류_프롬프트에_경남_핵심산업_지역경제_민생_분류_기준이_있다():
    """12/15 개선: 케이조선 매각 난항·경남 가구 부채 등 지역 핵심 산업·민생 사안의 other 누락 방지 기준을 확인한다."""
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "케이조선 매각 난항" in prompt
    assert "경남 가구 부채 급증" in prompt
    assert "regional_politics" in prompt
    assert "고용·노조·노동자" in prompt
    messages = build_classify_request(
        Article(
            title="케이조선 매각 난항…지역 조선업 위기감 고조",
            url="http://example.com/kship",
            source="경남도민일보",
            summary="케이조선 매각이 난항을 겪으며 경남 지역 조선업계와 노동계의 우려가 커지고 있다.",
        ),
        prompt,
    )
    assert messages["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "케이조선 매각 난항" in messages["messages"][0]["content"]


def test_분류_프롬프트에_의원_시민사회_공동대응_other_방지_기준이_있다():
    """12/23 개선: 의원·시민사회단체 공동 대응(초광역특구법 등)이 other로 빠지지 않고 주제·정당 섹션으로 분류되는 기준을 확인한다."""
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "정당 의원·시민사회단체" in prompt
    assert "초광역특구법 제정 중단하라" in prompt
    assert "other 금지" in prompt
    assert "기사에 정당명이 없으면 소속을 추측해 정당 카테고리로 분류하지 말고" in prompt
    assert "allied_parties" in prompt
    # PR #29 정의당·연대정당 시·도당·지역위 4점 기준도 충돌 없이 유지된다
    assert "시·도당 및 지역위원회의 공식 정책 논평" in prompt
    assert "노동당·녹색당(allied_parties)" in prompt

    messages = build_classify_request(
        Article(
            title="정혜경 의원·시민사회단체 ‘초광역특구법 제정 중단하라’ - 경남도민일보",
            url="http://example.com/special-zone",
            source="구글알리미-경남노동",
            summary="정부가 추진하는 초광역특구 조성사업에 노동·농민·환경·시민사회단체들이 거듭 제동을 걸고 있다.",
        ),
        prompt,
    )
    assert messages["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "초광역특구법 제정 중단하라" in messages["messages"][0]["content"]
    assert "출처: 구글알리미" in messages["messages"][0]["content"]


def test_분류는_Haiku_5_5로_허용된_값만_받고_캐시_할인을_비용에_반영한다():
    """모델·출력 형식 지정과, 캐시 읽기 토큰의 0.1배 환산을 확인한다."""
    client = _make_client(
        text='{"category":"labor","importance":4,"scope":"gyeongnam","response_needed":"none"}'
    )
    result = classify_article(_make_article(), client)

    kwargs = client.messages.create.call_args.kwargs
    assert kwargs["model"] == "claude-haiku-5-5"
    schema = kwargs["output_config"]["format"]["schema"]
    assert schema["properties"]["importance"]["enum"] == [1, 2, 3, 4, 5]
    assert "temperature" not in kwargs
    assert result["tokens_in"] == 110  # 새 토큰 10 + 캐시 읽기 1000 × 0.1
    assert result["tokens_out"] == 5


def test_분류_프롬프트에_경남핵심현안_대통령_중앙정부_공식반박_4점이상_기준이_있다():
    """12/27 개선: 공공기관 2차 이전 등 경남 핵심 현안에 대한 대통령·중앙정부의 공식 반박·방침 발언 4점 이상 기준을 확인한다."""
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    assert "경남 핵심 현안(공공기관 2차 이전" in prompt
    assert "대통령·중앙정부의 공식 반박·추진 방침·입장 발표" in prompt
    assert "중요도 4점 이상" in prompt
    assert "scope=both" in prompt
    # 고정 system 프롬프트 규칙: 자리표시자를 추가하지 않는다
    assert "{title}" not in prompt
    assert "{summary}" not in prompt
    assert "{source}" not in prompt

    messages = build_classify_request(
        Article(
            title="이 대통령, 공공기관 지방이전에 “반발 이겨내고 필요한 일 하라고 국민이 권한 주신 것”",
            url="http://example.com/relocation-rebuttal",
            source="경향신문",
            summary="이재명 대통령이 공공기관 지방이전을 둘러싼 반발과 관련해 반발을 이겨내고 필요한 일을 추진하겠다는 방침을 밝혔다.",
        ),
        prompt,
    )
    assert messages["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "공공기관 지방이전" in messages["messages"][0]["content"]
