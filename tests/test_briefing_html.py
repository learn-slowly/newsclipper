"""아침·저녁 정기 브리핑 텔레그램 HTML 서식·마크다운 제거·분할 안전성 단위 테스트"""

import re

from src.collect import Article
from src.jpnews_reader import Statement
from src.section_builder import ArticleGroup, Section
from src.telegram_push import (
    MAX_MESSAGE_LENGTH,
    _format_article,
    format_briefing,
    split_message,
)


def _make_article(
    title: str,
    url: str = "https://www.idomin.com/news/articleView.php?idxno=100",
    source: str = "경남도민일보",
    importance: int = 4,
    scope: str = "gyeongnam",
    response_needed: str = "none",
    ai_comment: str = "",
    ongoing_context: str = "",
    low_content: bool = False,
) -> Article:
    art = Article(title=title, url=url, source=source)
    art.importance = importance
    art.scope = scope
    art.response_needed = response_needed
    art.ai_comment = ai_comment
    art.ongoing_context = ongoing_context
    art.low_content = low_content
    return art


def test_format_briefing_applies_html_bold_to_headers_sections_regions_and_titles():
    """정기 브리핑의 맨 위 제목·섹션·지역 소제목·기사 제목에 <b> 태그가 깔끔하게 적용된다"""
    a1 = _make_article(
        "STX 조선 하청 노동자 200명 파업 돌입",
        url="https://www.idomin.com/news/1",
        importance=5,
        scope="gyeongnam",
        response_needed="high",
        ai_comment="경남 조선업 첫 대규모 파업. 도당 연대 성명 검토 필요",
    )
    a1_rel = _make_article(
        "STX 하청 파업 관련 보도",
        url="https://www.knnews.co.kr/news/2",
        source="경남신문",
    )
    a2 = _make_article(
        "플랫폼 노동자 산재 인정 판결",
        url="https://www.labortoday.co.kr/news/3",
        importance=5,
        scope="national",
    )
    a3 = _make_article(
        "창원시 예산 심사 논란",
        url="https://www.idomin.com/news/4",
        importance=4,
        scope="gyeongnam",
        low_content=True,
    )

    sec_labor = Section(number=1, name="노동·파업·산재", emoji="💼", articles=[a1, a1_rel, a2])
    sec_labor.groups = [
        ArticleGroup(primary=a1, related=[a1_rel]),
        ArticleGroup(primary=a2),
    ]
    sec_sigun = Section(number=10, name="경남 시군 소식", emoji="🏘", articles=[a3])
    sec_sigun.groups = [ArticleGroup(primary=a3)]
    sec_sigun.subsections = [("창원", [ArticleGroup(primary=a3)])]

    stmt = Statement(
        date="2026-12-20",
        type="논평",
        title="조선업 하도급 노동자의 정당한 권리를 지지한다",
        topic="labor",
        link="https://t.me/justicekr/5678",
    )

    msg = format_briefing([sec_labor, sec_sigun], total_collected=120, statement_map={a1.url: stmt})

    # 브리핑 맨 위 제목 굵게
    assert re.search(r"^<b>📰 경남도당 (?:아침|저녁) 브리핑 \| \d{4}-\d{2}-\d{2} \([A-Za-z]{3}\)</b>\n", msg)
    assert "오늘 총 120건 중 4건 선별" in msg
    # 섹션 제목 굵게 (이슈 묶음 표기 / 일반 표기)
    assert "<b>💼 노동·파업·산재 (2건의 이슈, 3건 기사)</b>" in msg
    assert "<b>🏘 경남 시군 소식 (1건)</b>" in msg
    # 지역 소제목 굵게
    assert "<b>📍 창원 (1건)</b>" in msg
    # 기사 제목 굵게 (아이콘·중요도·범위·본문 미확인 표시와 조화)
    assert "📢 [5|경남] <b>STX 조선 하청 노동자 200명 파업 돌입</b>" in msg
    assert "🔥 [5|전국] <b>플랫폼 노동자 산재 인정 판결</b>" in msg
    assert "⚠️ [4|경남] <b>창원시 예산 심사 논란</b> [본문 미확인]" in msg
    # HTML 태그 균형 확인
    assert msg.count("<b>") == msg.count("</b>")
    assert "<b><b>" not in msg


def test_format_briefing_removes_markdown_and_escapes_html_special_chars():
    """제목·코멘트·이슈 맥락·참고 논평의 마크다운 기호와 <, >, & 특수문자가 안전하게 처리된다"""
    art = _make_article(
        title="### **한화오션** <중대재해> & __하청__ `안전대책` **미완성",
        url="https://www.idomin.com/news/articleView.php?idxno=123&sc_code=S1N1&__ref=rss",
        source="경남도민일보",
        importance=5,
        scope="gyeongnam",
        response_needed="high",
        ongoing_context="🔥 **3일째** <연속> & __이슈__ **잔여",
        ai_comment="### 핵심 판단\n**원청 책임** 및 __도당 대응__ <긴급> & `성명` 검토 **누락",
    )
    rel = _make_article(
        title="관련 기사",
        url="https://www.knnews.co.kr/view?a=1&b=2",
        source="**경남** <지역>&신문",
    )
    stmt = Statement(
        date="2026-12-25",
        type="성명",
        title="### **조선업** <산재> & __원청__ 책임 촉구 **",
        topic="labor",
        link="https://jarchive.example.com/view?id=9&type=stmt",
    )

    sec = Section(number=1, name="노동 & <산재>", emoji="💼", articles=[art, rel])
    sec.groups = [ArticleGroup(primary=art, related=[rel])]

    msg = format_briefing([sec], total_collected=10, statement_map={art.url: stmt})

    # 생 마크다운 기호가 전혀 남지 않아야 한다 (URL 경로의 __ref는 그대로 유지)
    assert "**" not in msg
    assert "###" not in msg
    assert "`" not in msg
    assert " __" not in msg
    assert "__ " not in msg

    # 제목·섹션·출처·논평의 HTML 특수문자 이스케이프 확인
    assert "<b>💼 노동 &amp; &lt;산재&gt; (1건의 이슈, 2건 기사)</b>" in msg
    assert "📢 [5|경남] <b>한화오션 &lt;중대재해&gt; &amp; 하청 안전대책 미완성</b>" in msg
    assert "· [경남 &lt;지역&gt;&amp;신문] https://www.knnews.co.kr/view?a=1&amp;b=2" in msg
    assert "📌 참고 논평: 조선업 &lt;산재&gt; &amp; 원청 책임 촉구 (2026-12-25)" in msg

    # 이슈 맥락·코멘트의 안전한 인라인 HTML 변환 확인
    assert "🔥 <b>3일째</b> &lt;연속&gt; &amp; <b>이슈</b> 잔여" in msg
    assert "   → <b>핵심 판단</b>\n   <b>원청 책임</b> 및 <b>도당 대응</b> &lt;긴급&gt; &amp; <code>성명</code> 검토 누락" in msg

    # URL은 &만 &amp;로 이스케이프되어 텔레그램에서 그대로 클릭 가능하게 유지
    assert "https://www.idomin.com/news/articleView.php?idxno=123&amp;sc_code=S1N1&amp;__ref=rss" in msg
    assert "https://jarchive.example.com/view?id=9&amp;type=stmt" in msg

    # 중첩 <b> 및 미닫힘 태그 없음 확인
    assert "<b><b>" not in msg
    assert msg.count("<b>") == msg.count("</b>")
    assert msg.count("<code>") == msg.count("</code>")


def test_format_article_fallback_path_also_uses_html_and_strips_markdown():
    """그룹이 비어 있어 _format_article 경로로 렌더링될 때도 HTML 굵은 글씨와 마크다운 정리가 적용된다"""
    art = _make_article(
        title="**거제** <기후> & 에너지 전환",
        url="https://example.com/view?x=1&y=2",
        importance=4,
        scope="gyeongnam",
        ai_comment="**정의로운 전환** 논의 필요 **",
    )
    text = _format_article(art)

    assert "[4|경남] <b>거제 &lt;기후&gt; &amp; 에너지 전환</b>" in text
    assert "→ <b>정의로운 전환</b> 논의 필요" in text
    assert "https://example.com/view?x=1&amp;y=2" in text
    assert "**" not in text
    assert text.count("<b>") == text.count("</b>")


def test_split_message_preserves_html_tags_on_long_briefing():
    """4096자를 초과하는 긴 정기 브리핑을 분할해도 모든 조각의 HTML 태그가 온전하게 유지된다"""
    articles = [
        _make_article(
            title=f"**경남 핵심 이슈 {i}번** <현장> & 대책 점검",
            url=f"https://www.idomin.com/news/articleView.php?idxno={i}&sc_code=S1N1",
            importance=5 if i % 2 == 0 else 4,
            scope="gyeongnam",
            response_needed="high" if i % 3 == 0 else "none",
            ongoing_context=f"🔥 **{i}일째** 이어진 이슈 (총 {i + 1}건)",
            ai_comment=f"**도당 대응** 필요: `현장 연대` 및 <논평> 검토 — " + ("경남 노동·기후 현안 분석입니다. " * 6),
        )
        for i in range(1, 35)
    ]
    sec = Section(number=1, name="노동·파업·산재", emoji="💼", articles=articles)
    sec.groups = [ArticleGroup(primary=a) for a in articles]

    msg = format_briefing([sec], total_collected=200)
    assert len(msg) > MAX_MESSAGE_LENGTH

    chunks = split_message(msg)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert len(chunk) <= MAX_MESSAGE_LENGTH
        assert chunk.count("<b>") == chunk.count("</b>")
        assert chunk.count("<code>") == chunk.count("</code>")
        assert not re.search(r"<[^>]*$", chunk)
        assert "**" not in chunk
