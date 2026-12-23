"""scrape 모듈 단위 테스트

웅상신문(양산웅상신문) 블록 단위 파싱과 오래된 기사 필터,
경남신문 기사 링크 파싱을 검증한다.
2026-08-19: 양산시 집중 프로토타입에서 신규 추가.
"""

from datetime import datetime, timedelta

import httpx

from src.collect import _clean_html, unescape_html_repeatedly
from src.scrape import _clean_title, _extract_links_from_html, scrape_source


def _woongsang_html(now: datetime) -> str:
    """웅상신문 모바일 목록 실제 HTML 구조 (2026-08-19 실측)

    - 최근 기사: news_tit + news_modify
    - 오래된 기사: news_tit + news_modify (48시간 필터로 걸러야 함)
    - 날짜 없는 기사: news_tit만 (문화·카페 섹션, 다음 기사 날짜를 끌어오면 안 됨)
    """
    recent = (now - timedelta(hours=12)).strftime("%Y/%m/%d %H:%M")
    old = (now - timedelta(days=30)).strftime("%Y/%m/%d %H:%M")
    return f"""<ul>
<li><a href="view.php?idx=999">
<div class="txt_news">
<span class="news_tit">최근 양산 기사</span>
<em class="news_ctg">[웅상]</em>
<span class="news_modify">{recent}</span>
</div></a></li>
<li><a href="view.php?idx=1000">
<div class="txt_news">
<span class="news_tit">오래된 양산 기사</span>
<span class="news_modify">{old}</span>
</div></a></li>
<li><a href="view.php?idx=1001">
<div class="txt_news">
<span class="news_tit">날짜 없는 기사</span>
</div></a></li>
</ul>"""


def test_양산웅상신문_블록_파싱():
    """각 기사 블록 안에서 제목·URL·날짜를 추출한다.

    날짜 없는 기사는 None이어야 한다 (다음 기사의 날짜를 끌어오지 않음).
    """
    now = datetime.now()
    config = {"name": "양산웅상신문", "base_url": "http://m.ungsangnews.com"}
    articles = _extract_links_from_html(_woongsang_html(now), config)

    assert len(articles) == 3
    assert articles[0]["title"] == "최근 양산 기사"
    assert articles[0]["url"] == "http://m.ungsangnews.com/view.php?idx=999"
    assert articles[0]["published_at"] is not None
    assert articles[1]["title"] == "오래된 양산 기사"
    assert articles[1]["published_at"] is not None
    # 날짜가 없는 기사는 None (경계 침범 금지)
    assert articles[2]["title"] == "날짜 없는 기사"
    assert articles[2]["published_at"] is None


def test_양산웅상신문_오래된_기사_필터():
    """48시간보다 오래된 기사는 수집에서 제외된다.

    웅상신문 목록은 오래된 순(2022~2023년 기사가 위)이라
    날짜 필터 없이는 과거 기사가 '오늘 뉴스'로 브리핑에 실린다.
    """
    now = datetime.now()

    def handler(request):
        return httpx.Response(200, text=_woongsang_html(now))

    client = httpx.Client(
        transport=httpx.MockTransport(handler),
        headers={"User-Agent": "Mozilla/5.0"},
    )
    config = {
        "name": "양산웅상신문",
        "url": "http://m.ungsangnews.com/list.php?part_idx=291",
        "base_url": "http://m.ungsangnews.com",
    }

    articles = scrape_source(config, client=client)

    titles = [a.title for a in articles]
    assert "오래된 양산 기사" not in titles, "30일 전 기사는 필터링되어야 함"
    assert "최근 양산 기사" in titles
    assert "날짜 없는 기사" in titles


def test_경남신문_기사_링크_파싱():
    """경남신문 홈페이지의 articleView 링크에서 제목·URL을 추출한다."""
    html = (
        '<a href="../news/articleView.php?idxno=1548870">'
        "수마가 할퀸 터전… 쓸고 닦아도 막막"
        "</a>"
    )
    config = {"name": "경남신문", "base_url": "https://www.knnews.co.kr"}
    articles = _extract_links_from_html(html, config)

    assert len(articles) == 1
    assert articles[0]["title"] == "수마가 할퀸 터전… 쓸고 닦아도 막막"
    assert articles[0]["url"] == (
        "https://www.knnews.co.kr/news/articleView.php?idxno=1548870"
    )


def test_양산시청_보도자료_파싱_및_부서필터():
    """양산시청 보도자료 목록에서 시청 부서 글은 수집하고, 읍면동 단순 미담은 제외한다."""
    html = """
    <table>
        <tr>
            <td>24185</td>
            <td><a href="#" data-action="/portal/saeol/news/view.do" data-keyset="{'newsEpctNo': '28169'}">하북면, 착한나눔가게 53호점 협약식</a></td>
            <td>하북면</td>
            <td>2026-08-19</td>
        </tr>
        <tr>
            <td>24184</td>
            <td><a href="#" data-action="/portal/saeol/news/view.do" data-keyset="{'newsEpctNo': '28168'}">양산시, 2026년 첨단 스마트도시 사업 추진 계획 발표</a></td>
            <td>미래산업과</td>
            <td>2026-08-19</td>
        </tr>
        <tr>
            <td>24183</td>
            <td><a href="#" data-action="/portal/saeol/news/view.do" data-keyset="{'newsEpctNo': '28167'}">물금읍, 주민참여예산 조례 관련 주민설명회 개최</a></td>
            <td>물금읍</td>
            <td>2026-08-19</td>
        </tr>
    </table>
    """
    config = {"name": "양산시청", "base_url": "https://www.yangsan.go.kr"}
    articles = _extract_links_from_html(html, config)

    titles = [a["title"] for a in articles]
    # 읍면동 단순 나눔은 제외
    assert "하북면, 착한나눔가게 53호점 협약식" not in titles
    # 시청 부서의 정책 발표는 포함
    assert "양산시, 2026년 첨단 스마트도시 사업 추진 계획 발표" in titles
    # 읍면동이라도 조례/설명회 등 중요 정책 키워드가 있으면 포함
    assert "물금읍, 주민참여예산 조례 관련 주민설명회 개최" in titles

    assert len(articles) == 2
    assert articles[0]["url"] == "https://www.yangsan.go.kr/portal/saeol/news/view.do?newsEpctNo=28168&mid=0105010000"
    assert articles[0]["published_at"] == datetime(2026, 8, 19)
    assert "[미래산업과]" in articles[0]["summary"]


def test_창원시청_보도자료_파싱():
    """창원시청 보도자료 목록에서 제목, 요약문, 부서, 날짜와 언이스케이프된 URL을 정확히 추출한다."""
    html = """
    <ul>
        <li class="li1">
            <div class="wrap1">
                <a href="?gcode=1011&amp;idx=882795&amp;amode=view&amp;" class="a1">
                    <span class="wrap1texts">
                        <strong class="t1">창원특례시, 시내버스 ‘준공영제 2.0’ 시대 연다<i class="ic1 new"><span class="t1">새 글</span></i></strong>
                        <span class="t2">창원특례시는 시내버스 준공영제 갱신 협약을 체결했다.</span>
                        <i class="wrap1t3">
                            <span class="t3">2026-08-19</span>
                            <span class="t3">버스운영과</span>
                            <span class="t3">조회수 : 37</span>
                        </i>
                    </span>
                </a>
            </div>
        </li>
    </ul>
    """
    config = {
        "name": "창원시청",
        "url": "https://www.changwon.go.kr/cwportal/10310/10429/10432.web",
        "base_url": "https://www.changwon.go.kr",
    }
    articles = _extract_links_from_html(html, config)

    assert len(articles) == 1
    assert articles[0]["title"] == "창원특례시, 시내버스 ‘준공영제 2.0’ 시대 연다"
    # &amp;가 &로 언이스케이프되고 목록 URL 경로가 유지되어야 함
    assert articles[0]["url"] == "https://www.changwon.go.kr/cwportal/10310/10429/10432.web?gcode=1011&idx=882795&amode=view&"
    assert articles[0]["published_at"] == datetime(2026, 8, 19)
    assert "[버스운영과]" in articles[0]["summary"]
    assert "창원특례시는 시내버스" in articles[0]["summary"]


def test_경남교육청_보도자료_파싱():
    """경남교육청 보도자료 목록에서 제목, 요약문, 날짜, URL을 정확히 추출한다."""
    html = """
    <ul>
        <li>
            <a href="BD_selectBbs.do?q_bbsSn=1350&amp;q_bbsDocNo=20260819111426335">
                <div class="cont">
                    <p class="tit">가짜 뉴스, 사이버 폭력 스스로 거른다</p>
                    <div class="comn">경상남도교육청은 디지털 미디어 문해교육을 운영한다고 밝혔다.</div>
                    <div class="info">
                        <p class="date">2026-08-19</p>
                    </div>
                </div>
            </a>
        </li>
    </ul>
    """
    config = {
        "name": "경남교육청",
        "url": "https://www.gne.go.kr/pr/user/bbs/BD_selectBbsList.do?q_bbsSn=1350",
        "base_url": "https://www.gne.go.kr",
    }
    articles = _extract_links_from_html(html, config)

    assert len(articles) == 1
    assert articles[0]["title"] == "가짜 뉴스, 사이버 폭력 스스로 거른다"
    assert articles[0]["url"] == "https://www.gne.go.kr/pr/user/bbs/BD_selectBbs.do?q_bbsSn=1350&q_bbsDocNo=20260819111426335"
    assert articles[0]["published_at"] == datetime(2026, 8, 19)
    assert "디지털 미디어 문해교육" in articles[0]["summary"]


def test_경남신문_카드형_기사에서_리드문_제외하고_제목만_추출():
    """경남신문 홈페이지의 카드형 HTML 구조 5종에서 리드문을 제외하고 제목만 추출한다."""
    html = """
    <a href="../news/articleView.php?idxno=101">
        <div class="title-group">
            <img src="a.jpg" />
            <p class="subtitle1">부제목 설명 문구</p>
            <p class="title">도청 예산안 심사 돌입</p>
            <p class="content">경상남도가 내년도 예산안을 도의회에 제출하며 본격적인 심사가 시작됐다. 이번 예산안에는 지역 현안 사업이 대거 포함됐다.</p>
        </div>
    </a>
    <a href="../news/articleView.php?idxno=102">
        <div id="headline_mid_div_2nd"><a href="../news/articleView.php?idxno=102"><img src="b.jpg" /></div>
        <div id="headline_mid_div_3rd">창원 시내버스 노사 협상 재개</div>
        <div id="headline_mid_div_4th">창원 시내버스 노사가 임금 협상을 둘러싸고 이견을 좁히지 못한 채 다시 협상 테이블에 마주 앉았다.</div>
    </a>
    <a href="../news/articleView.php?idxno=103">
        <div class="headline_bottom_left_div">
            <div class="headline_bottom_left_div_1st">진주 남강 수질 개선 대책 마련</div>
            <div class="headline_bottom_left_div_2st">
                <div class="headline_bottom_left_div_2st_pic"><img src="c.jpg" /></div>
                <div class="headline_bottom_left_div_2st_detail">진주시가 여름철 녹조 발생에 대비해 남강 수질 개선 종합대책을 수립하고 점검에 나선다.</div>
            </div>
        </div>
    </a>
    <a href="../news/articleView.php?idxno=104">
        <div id="mainnews_group_top_left_article_1st">
            <div id="mainnews_group_top_left_article_1st_pic"><img src="d.jpg" /></div>
            <div id="mainnews_group_top_left_article_1st_title">거제 조선소 안전 점검 강화</div>
            <div id="mainnews_group_top_left_article_1st_sub">고용노동부와 지자체가 거제 지역 조선소 하청 사업장을 대상으로 특별 안전 점검을 실시한다.</div>
        </div>
    </a>
    <a href="../news/articleView.php?idxno=105">
        <img src="e.jpg" />
        <div class="subtitle">기획 연재 부제</div>
        <div class="title">김해 대중교통 개편안 공개</div>
    </a>
    """
    config = {"name": "경남신문", "base_url": "https://www.knnews.co.kr"}
    articles = _extract_links_from_html(html, config)

    assert [a["title"] for a in articles] == [
        "도청 예산안 심사 돌입",
        "창원 시내버스 노사 협상 재개",
        "진주 남강 수질 개선 대책 마련",
        "거제 조선소 안전 점검 강화",
        "김해 대중교통 개편안 공개",
    ]
    assert all(len(a["title"]) <= 70 for a in articles)


def test_경남교육청_이중_인코딩_HTML_엔티티_복원():
    """&amp;#34; 처럼 이중 인코딩된 따옴표가 원래 문자(")로 복원된다."""
    html = """
    <ul>
        <li>
            <a href="BD_selectBbs.do?q_bbsSn=1350&amp;q_bbsDocNo=202612020001">
                <div class="cont">
                    <p class="tit">경남교육청, &amp;#34;안전한 학교 만들기&amp;#34; 추진</p>
                    <div class="comn">경남교육청이 &amp;#39;학생 안전&amp;#39; 대책을 발표했다.</div>
                    <div class="info"><p class="date">2026-12-02</p></div>
                </div>
            </a>
        </li>
    </ul>
    """
    config = {
        "name": "경남교육청",
        "url": "https://www.gne.go.kr/pr/user/bbs/BD_selectBbsList.do?q_bbsSn=1350",
        "base_url": "https://www.gne.go.kr",
    }
    articles = _extract_links_from_html(html, config)

    assert len(articles) == 1
    assert articles[0]["title"] == '경남교육청, "안전한 학교 만들기" 추진'
    assert articles[0]["summary"] == "경남교육청이 '학생 안전' 대책을 발표했다."


def test_제목_및_RSS_정제에서_이중_삼중_엔티티_반복_복원():
    """_clean_title, _clean_html, unescape_html_repeatedly가 이중·삼중 엔티티를 복원한다."""
    assert _clean_title("<b>&amp;#34;테스트&amp;#34;</b>") == '"테스트"'
    assert _clean_html("&amp;amp;quot;인용&amp;amp;quot;") == '"인용"'
    assert unescape_html_repeatedly("&amp;#34;제목&amp;#34;") == '"제목"'
    # 일반 문자열은 1회 만에 변하지 않아 그대로 반환된다
    assert unescape_html_repeatedly("일반 제목") == "일반 제목"


def test_KNN_제목_요소_추출_및_끝_꼬리표_제거():
    """KNN 카드 HTML에서 <div class="tit">만 추출하고, 텍스트 폴백에서도 끝·앞 분야 꼬리표를 제거한다."""
    html = """
    <a href="https://news.knn.co.kr/news/article/195306">
        <div class="title">
            <div class="tit">&apos;광란의 마약파티&apos; 외국인 덮쳤더니...</div>
            <div class="cate">사건사고</div>
        </div>
    </a>
    <a href="https://news.knn.co.kr/news/article/195307">
        <div class="title">
            <div class="tit">교육 재정 축소 불가피…문제 해결 재원은?</div>
            <div class="cate">교육</div>
        </div>
    </a>
    <a href="https://news.knn.co.kr/news/article/195308">
        <div class="txtbox">
            <div class="tit">[취재수첩]-아파트 횡단보도 사고, 한쪽 눈까지 마비</div>
            <div class="date">2026.12.04</div>
        </div>
    </a>
    <a href="/news/article/195309">
        경남도의회 "도비 줄어 시군 부담 증가" 정치
    </a>
    <a href="/news/article/195310">
        부산대 1만 2천여 계정 유출..대학가 해킹 비상 사회
    </a>
    <a href="/news/article/195311">
        정치 창원시의회 내년도 예산안 심사 돌입
    </a>
    <a href="/news/article/195312">
        경남 지역정치 개혁과 사회적 약자 보호
    </a>
    """
    config = {"name": "KNN", "base_url": "https://news.knn.co.kr"}
    articles = _extract_links_from_html(html, config)

    assert [a["title"] for a in articles] == [
        "'광란의 마약파티' 외국인 덮쳤더니...",
        "교육 재정 축소 불가피…문제 해결 재원은?",
        "[취재수첩]-아파트 횡단보도 사고, 한쪽 눈까지 마비",
        '경남도의회 "도비 줄어 시군 부담 증가"',
        "부산대 1만 2천여 계정 유출..대학가 해킹 비상",
        "창원시의회 내년도 예산안 심사 돌입",
        "경남 지역정치 개혁과 사회적 약자 보호",
    ]


def test_목록_타임아웃시_백오프_재시도후_성공하면_Jina를_호출하지_않는다(monkeypatch):
    """1회 타임아웃 후 백오프 대기 뒤 2회차 직접 접속이 성공하면 Jina 폴백 없이 수집한다."""
    from src import scrape

    sleep_calls: list[float] = []
    requested_urls: list[str] = []
    monkeypatch.setattr(scrape.time, "sleep", lambda sec: sleep_calls.append(sec))

    html = '<a href="/pages/articles/2026120609000012345">프레시안 정상 재시도 수집 기사 제목</a>'

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        if len(requested_urls) == 1:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(200, text=html)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    config = {
        "name": "프레시안",
        "url": "https://www.pressian.com/pages/news-politics",
        "base_url": "https://www.pressian.com",
        "timeout": 30,
    }

    articles = scrape_source(config, client=client)

    assert len(articles) == 1
    assert articles[0].title == "프레시안 정상 재시도 수집 기사 제목"
    assert sleep_calls == [scrape.SCRAPE_RETRY_BACKOFF_SECONDS]
    assert all("r.jina.ai" not in u for u in requested_urls)


def test_목록_2회_타임아웃시_Jina_폴백으로_프레시안_기사를_추출한다(monkeypatch):
    """직접 접속이 2회 모두 타임아웃이면 Jina Reader 목록 폴백 1회로 기사 링크를 추출한다."""
    from src import scrape

    sleep_calls: list[float] = []
    requested_urls: list[str] = []
    monkeypatch.setattr(scrape.time, "sleep", lambda sec: sleep_calls.append(sec))

    jina_md = """Title: 프레시안 정치
URL Source: https://www.pressian.com/pages/news-politics

Markdown Content:
* [정치](https://www.pressian.com/pages/news-politics)
* [![Image 1](https://img.pressian.com/a.jpg) **경남 지역 노동 현안 긴급 점검 토론회 열려**](https://www.pressian.com/pages/articles/2026120608100011111)
* [정의당 경남도당, 공공돌봄 예산 확충 촉구](/pages/articles/2026120608200022222)
* [짧음](https://www.pressian.com/pages/articles/2026120608300033333)
"""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested_urls.append(url)
        if url.startswith(scrape.JINA_BASE_URL):
            return httpx.Response(200, text=jina_md)
        raise httpx.ReadTimeout("timeout", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    config = {
        "name": "프레시안",
        "url": "https://www.pressian.com/pages/news-politics",
        "base_url": "https://www.pressian.com",
        "timeout": 30,
    }

    articles = scrape_source(config, client=client)

    assert len(articles) == 2
    assert [a.title for a in articles] == [
        "경남 지역 노동 현안 긴급 점검 토론회 열려",
        "정의당 경남도당, 공공돌봄 예산 확충 촉구",
    ]
    assert [a.url for a in articles] == [
        "https://www.pressian.com/pages/articles/2026120608100011111",
        "https://www.pressian.com/pages/articles/2026120608200022222",
    ]
    assert sleep_calls == [scrape.SCRAPE_RETRY_BACKOFF_SECONDS]
    assert len(requested_urls) == 3
    assert requested_urls[2] == f"{scrape.JINA_BASE_URL}https://www.pressian.com/pages/news-politics"


def test_skip_jina가_True이면_2회_타임아웃이어도_Jina_폴백을_생략한다(monkeypatch):
    """skip_jina=True 정책이 켜져 있으면 2회 타임아웃 후에도 Jina를 호출하지 않는다."""
    from src import scrape

    monkeypatch.setattr(scrape.time, "sleep", lambda _sec: None)
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        raise httpx.ReadTimeout("timeout", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    config = {
        "name": "프레시안",
        "url": "https://www.pressian.com/pages/news-society",
        "base_url": "https://www.pressian.com",
        "timeout": 30,
    }

    articles = scrape_source(config, client=client, skip_jina=True)

    assert articles == []
    assert len(requested_urls) == 2
    assert all("r.jina.ai" not in u for u in requested_urls)


def test_정상_응답시_백오프_대기와_Jina_호출이_전혀_발생하지_않는다(monkeypatch):
    """1회차에 정상 응답하면 sleep과 Jina 폴백이 전혀 호출되지 않는다."""
    from src import scrape

    sleep_calls: list[float] = []
    requested_urls: list[str] = []
    monkeypatch.setattr(scrape.time, "sleep", lambda sec: sleep_calls.append(sec))

    html = '<a href="/pages/articles/2026120609000099999">프레시안 정상 1회차 수집 기사</a>'

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(200, text=html)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    config = {
        "name": "프레시안",
        "url": "https://www.pressian.com/pages/nation-kn",
        "base_url": "https://www.pressian.com",
        "timeout": 30,
    }

    articles = scrape_source(config, client=client)

    assert len(articles) == 1
    assert sleep_calls == []
    assert len(requested_urls) == 1


def test_경남신문_Jina_목록_수집에서_vod_쿼리_제외하고_리드문을_분리한다():
    """12/15 실사례: 경남신문 Jina 목록에서 &gubun=vod 링크를 제외하고 카드 리드문을 떼어내 순수 제목만 추출한다."""
    from src.scrape import _clean_jina_link_title, _extract_links_from_jina_markdown

    jina_md = """Title: 경남신문
URL Source: https://www.knnews.co.kr

Markdown Content:
* [경남도의회, ‘창고 보관’ 도 미술품 39점 이달 반납 경남도의회가 경남도에서 빌린 뒤 전시하지 않고 창고에 보관 중인 미술품 39점을 이달 반납하기로 했다.](https://www.knnews.co.kr/news/articleView.php?idxno=1558001)
* [옛날 영상 코너 보도 기사 제목](https://www.knnews.co.kr/news/articleView.php?idxno=1556240&gubun=vod)
* [부가 쿼리 붙은 기사 링크 제목](https://www.knnews.co.kr/news/articleView.php?idxno=1556241&page=2)
* [진주 남강 수질 개선 대책 마련

![Image 1](https://www.knnews.co.kr/img/a.jpg)

진주시가 여름철 녹조 발생에 대비해 남강 수질 개선 종합대책을 수립하고 점검에 나선다.](https://www.knnews.co.kr/news/articleView.php?idxno=1558002)
* [**거제 조선소 안전 점검 강화** 고용노동부와 지자체가 거제 지역 조선소 하청 사업장을 대상으로 특별 안전 점검을 실시한다.](https://www.knnews.co.kr/news/articleView.php?idxno=1558003)
* [도청 예산안 심사 돌입 경상남도가 내년도 예산안을 도의회에 제출하며 본격적인 심사가 시작됐다.](/news/articleView.php?idxno=1558004)
* [창원 시내버스 노사 임금 협상 재개…파업 위기 고비](https://www.knnews.co.kr/news/articleView.php?idxno=1558005)
"""
    config = {"name": "경남신문", "base_url": "https://www.knnews.co.kr"}
    articles = _extract_links_from_jina_markdown(jina_md, config)

    assert [a["url"] for a in articles] == [
        "https://www.knnews.co.kr/news/articleView.php?idxno=1558001",
        "https://www.knnews.co.kr/news/articleView.php?idxno=1558002",
        "https://www.knnews.co.kr/news/articleView.php?idxno=1558003",
        "https://www.knnews.co.kr/news/articleView.php?idxno=1558004",
        "https://www.knnews.co.kr/news/articleView.php?idxno=1558005",
    ]
    assert [a["title"] for a in articles] == [
        "경남도의회, ‘창고 보관’ 도 미술품 39점 이달 반납",
        "진주 남강 수질 개선 대책 마련",
        "거제 조선소 안전 점검 강화",
        "도청 예산안 심사 돌입",
        "창원 시내버스 노사 임금 협상 재개…파업 위기 고비",
    ]

    # 정상적인 단일 제목(긴 제목·말줄임표 포함 제목)은 훼손하지 않는다
    normal_long = "경남도의회, 내년도 경남도 예산안 심사 앞두고 교육청·지자체 재정 부담 해소 촉구"
    assert _clean_jina_link_title(normal_long, "경남신문") == normal_long
    normal_ellipsis = "경남도의회 ‘창고 보관’ 미술품 반납 촉구…도청 관리 부실 도마 위"
    assert _clean_jina_link_title(normal_ellipsis, "경남신문") == normal_ellipsis
    # 12/15 실제 잘린 말줄임표 리드문 사례도 깔끔히 분리한다
    actual_1215 = (
        "경남도의회, ‘창고 보관’ 도 미술품 39점 이달 반납 "
        "경남도의회가 경남도에서 빌린 뒤 전시하지 않고..."
    )
    assert (
        _clean_jina_link_title(actual_1215, "경남신문")
        == "경남도의회, ‘창고 보관’ 도 미술품 39점 이달 반납"
    )


def test_경남신문_HTML_파싱에서도_vod_링크는_제외하고_일반_기사는_유지한다():
    """경남신문 직접 HTML 파싱에서 &gubun=vod(및 &amp;gubun=vod)는 제외하고 일반 기사는 정상 수집한다."""
    html = """
    <a href="../news/articleView.php?idxno=1558010">정상 일반 기사 제목입니다</a>
    <a href="../news/articleView.php?idxno=1558011&amp;gubun=">빈 구분값 일반 기사 제목</a>
    <a href="../news/articleView.php?idxno=1556240&gubun=vod">옛날 영상 코너 링크 제목</a>
    <a href="../news/articleView.php?idxno=1556241&amp;gubun=VOD">대문자 엔티티 영상 코너 링크</a>
    """
    config = {"name": "경남신문", "base_url": "https://www.knnews.co.kr"}
    articles = _extract_links_from_html(html, config)

    assert [a["title"] for a in articles] == [
        "정상 일반 기사 제목입니다",
        "빈 구분값 일반 기사 제목",
    ]
    assert all("gubun=vod" not in a["url"].lower() for a in articles)


def test_창원시청_직접접속_브라우저헤더_보강_및_Jina_401_차단시_추가재시도_없이_종료(monkeypatch):
    """창원시청 스크래핑은 브라우저 헤더를 전송하고, 2회 타임아웃 후 Jina 401/422 실패 시 추가 지연 없이 깔끔히 종료한다."""
    from loguru import logger
    from src import scrape

    sleep_calls: list[float] = []
    captured_requests: list[tuple[str, dict]] = []
    monkeypatch.setattr(scrape.time, "sleep", lambda sec: sleep_calls.append(sec))

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        headers = {k.lower(): v for k, v in request.headers.items()}
        captured_requests.append((url, headers))
        if url.startswith(scrape.JINA_BASE_URL):
            return httpx.Response(401, text="Unauthorized")
        raise httpx.ReadTimeout("timeout", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    config = {
        "name": "창원시청",
        "url": "https://www.changwon.go.kr/cwportal/10310/10429/10432.web",
        "base_url": "https://www.changwon.go.kr",
        "timeout": 30,
    }

    logs: list[str] = []
    sink_id = logger.add(lambda m: logs.append(str(m)), level="WARNING")
    try:
        articles = scrape_source(config, client=client)
    finally:
        logger.remove(sink_id)

    assert articles == []
    # 직접 2회 + Jina 1회만 시도하고 추가 재시도·지연 없음
    assert len(captured_requests) == 3
    assert sleep_calls == [scrape.SCRAPE_RETRY_BACKOFF_SECONDS]
    # 1차 직접 요청에도 Accept·Accept-Language 브라우저 헤더가 포함되고, 2차 재시도에는 Referer가 추가된다
    first_headers = captured_requests[0][1]
    second_headers = captured_requests[1][1]
    assert "text/html" in first_headers.get("accept", "").lower()
    assert "ko-kr" in first_headers.get("accept-language", "").lower()
    assert second_headers.get("referer") == "https://www.changwon.go.kr/"
    assert any("Jina 목록 보조 차단됨" in m for m in logs)


def test_창원시청_Jina_목록_수집에서_메뉴_차단하고_보도자료_제목만_정리한다():
    """2026-12-23 실사례: 창원시청 Jina 폴백에서 홈페이지 메뉴·앵커·목록 링크는 0건으로 차단하고,
    보도자료 상세 링크만 추출하며 '새 글'과 뒤 요약·메타 꼬리표를 깔끔히 제거한다."""
    from src.scrape import _clean_jina_link_title, _extract_links_from_jina_markdown

    jina_md = """Title: 보도자료 | 창원특례시
URL Source: https://www.changwon.go.kr/cwportal/10310/10429/10432.web

Markdown Content:
* [본문 바로가기](https://www.changwon.go.kr/cwportal/10310/10429/10432.web#body)
* [주 메뉴 바로가기](https://www.changwon.go.kr/cwportal/10310/10429/10432.web#tnb1)
* [오늘 안보이기](https://www.changwon.go.kr/cwportal/10310/10429/10432.web)
* [창원시 포털 메인](https://www.changwon.go.kr/cwportal/portal.web)
* [기업·경제 안내](https://www.changwon.go.kr/cwportal/biz.web)
* [개인정보처리방침](https://www.changwon.go.kr/cwportal/10783/10908/10909.web)
* [자치행정국 조직안내](https://www.changwon.go.kr/cwportal/10671/10684/10686.web?deptCd=56706190000)
* [실국/직속기관/사업소 홈페이지 목록 펼치기](https://www.changwon.go.kr/cwportal/10310/10429/10432.web#familysite1)
* [다른 게시판 상세](https://www.changwon.go.kr/cwportal/10310/10429/99999.web?gcode=1011&idx=12345&amode=view)
* [예약 상세 페이지](https://www.changwon.go.kr/booking/100/200/300.web?amode=view&idx=12345)
* [다음 페이지 이동](?gcode=1011&cpage=2)
* [창원시, 매월 14일‘기업 동행의 날’ 지정・운영 새 글 창원특례시(시장 강기윤)는 기업과의 상시 소통을 강화하고 기업 현장의 어려움을 선제적으로 발굴하고 해소하기 위해 매월 14일을 ‘기업 동행의 날’로 지정해 운영한다고 밝혔다. ... 2026-12-23 지역경제과 조회수 : 62](https://www.changwon.go.kr/cwportal/10310/10429/10432.web?gcode=1011&idx=889434&amode=view&)
* [![Image 1](https://www.changwon.go.kr/cwportal/cmsfile/image.do?idx=595106) **창원 마천일반산단, 국토부 노후산단 재생사업 선정 *새 글*** 창원특례시(시장 강기윤)는 국토교통부가 주관한 공모에 최종 선정됐다. 2026-12-23 산업단지계획과 조회수 : 60](?gcode=1011&amp;idx=889427&amp;amode=view&amp;)
* [![Image 2](https://www.changwon.go.kr/cwportal/cmsfile/image.do?idx=595107) **창원특례시, 시내버스 준공영제 2.0 시대 연다** 창원특례시는 시내버스 준공영제 갱신 협약을 체결했다. 2026-12-10 버스운영과 조회수 : 120](https://www.changwon.go.kr/cwportal/10310/10429/10432.web?amode=view&idx=889428&gcode=1011)
* [창원시 수돗물정보 홈페이지에서 실시간으로 확인하세요 (현안 브리핑)

창원시민이 동네 수돗물 정보를 시 누리집을 통해 실시간으로 볼 수 있게 된다.

2026-12-23 수도행정과 조회수 : 71](https://www.changwon.go.kr/cwportal/10310/10429/10432.web?idx=889429&amode=view)
"""
    config = {
        "name": "창원시청",
        "url": "https://www.changwon.go.kr/cwportal/10310/10429/10432.web",
        "base_url": "https://www.changwon.go.kr",
    }
    articles = _extract_links_from_jina_markdown(jina_md, config)

    assert [a["url"] for a in articles] == [
        "https://www.changwon.go.kr/cwportal/10310/10429/10432.web?gcode=1011&idx=889434&amode=view&",
        "https://www.changwon.go.kr/cwportal/10310/10429/10432.web?gcode=1011&idx=889427&amode=view&",
        "https://www.changwon.go.kr/cwportal/10310/10429/10432.web?amode=view&idx=889428&gcode=1011",
        "https://www.changwon.go.kr/cwportal/10310/10429/10432.web?idx=889429&amode=view",
    ]
    assert [a["title"] for a in articles] == [
        "창원시, 매월 14일‘기업 동행의 날’ 지정・운영",
        "창원 마천일반산단, 국토부 노후산단 재생사업 선정",
        "창원특례시, 시내버스 준공영제 2.0 시대 연다",
        "창원시 수돗물정보 홈페이지에서 실시간으로 확인하세요 (현안 브리핑)",
    ]

    # 정상 제목에 '새 글로벌' 등 유사 표현이 들어가도 훼손하지 않고, 끝 날짜·부서·조회수는 정리한다
    assert _clean_jina_link_title("창원시, 새 글로벌 산업 허브 도약 선언", "창원시청") == (
        "창원시, 새 글로벌 산업 허브 도약 선언"
    )
    assert _clean_jina_link_title(
        "창원시, 내년도 예산안 확정 2026-12-23 예산과 조회수 : 45", "창원시청"
    ) == "창원시, 내년도 예산안 확정"


def test_양산시청_Jina_목록_수집에서_홈페이지_메뉴_차단_및_보도자료만_허용():
    """양산시청 Jina 폴백에서 현재 onclick 구조의 메뉴 링크는 0건으로 차단하고,
    실제 보도자료 상세(view.do?newsEpctNo=...) 링크만 허용한다."""
    from src.scrape import _extract_links_from_jina_markdown

    config = {
        "name": "양산시청",
        "url": "https://www.yangsan.go.kr/portal/saeol/news/list.do?mid=0105010000",
        "base_url": "https://www.yangsan.go.kr",
    }

    # 1. 실제 양산시청 목록처럼 보도자료가 onclick(href="#")이고 나머지는 메뉴 링크뿐인 경우 → 0건
    menu_only_md = """Title: 보도자료 | 양산시청
URL Source: https://www.yangsan.go.kr/portal/saeol/news/list.do?mid=0105010000

Markdown Content:
* [양산시청 메인페이지](https://www.yangsan.go.kr/portal/main.do)
* [보도자료 목록 바로가기](https://www.yangsan.go.kr/portal/saeol/news/list.do?mid=0105010000)
* [오늘의 수질 안내](https://www.yangsan.go.kr/water/waterToday/Firstview.do?mid=0401000000)
* [개인정보처리방침 안내](https://www.yangsan.go.kr/portal/contents.do?mId=0701000000)
* [양산시, 2027년부터 출산장려금 지원 확대](#)
"""
    assert _extract_links_from_jina_markdown(menu_only_md, config) == []

    # 2. 실제 보도자료 상세 링크(절대·상대·파라미터 순서 변경)가 있으면 그것만 통과하고 메뉴는 제외
    mixed_md = menu_only_md + """
* [양산시, 2026년 첨단 스마트도시 사업 추진 계획 발표](https://www.yangsan.go.kr/portal/saeol/news/view.do?newsEpctNo=28923&mid=0105010000)
* [양산시, 지방재정 집행 우수기관 선정 장관 표창](view.do?mid=0105010000&newsEpctNo=28933)
* [잘못된 번호 상세 링크](https://www.yangsan.go.kr/portal/saeol/news/view.do?mid=0105010000)
"""
    articles = _extract_links_from_jina_markdown(mixed_md, config)
    assert articles == [
        {
            "title": "양산시, 2026년 첨단 스마트도시 사업 추진 계획 발표",
            "url": "https://www.yangsan.go.kr/portal/saeol/news/view.do?newsEpctNo=28923&mid=0105010000",
        },
        {
            "title": "양산시, 지방재정 집행 우수기관 선정 장관 표창",
            "url": "https://www.yangsan.go.kr/portal/saeol/news/view.do?mid=0105010000&newsEpctNo=28933",
        },
    ]


def test_경남교육청_Jina_목록_수집에서_메뉴와_타게시판_차단_및_보도자료_추출():
    """경남교육청 Jina 폴백에서 홈페이지 메뉴·목록·타 게시판·채용 상세는 제외하고,
    보도자료(q_bbsSn=1350 + q_bbsDocNo) 링크만 추출하며 본문·날짜 꼬리표를 정리한다."""
    from src.scrape import _extract_links_from_jina_markdown

    jina_md = """Title: 보도자료 | 경남교육홍보관
URL Source: https://www.gne.go.kr/pr/user/bbs/BD_selectBbsList.do?q_bbsSn=1350

Markdown Content:
* [경남교육홍보관 메인](https://www.gne.go.kr/pr/main.do)
* [보도자료 목록 페이지](https://www.gne.go.kr/pr/user/bbs/BD_selectBbsList.do?q_bbsSn=1350)
* [카드뉴스 게시판 목록](/pr/user/bbs/BD_selectBbsList.do?q_bbsSn=1509)
* [타 게시판 상세 게시물](https://www.gne.go.kr/pr/user/bbs/BD_selectBbs.do?q_bbsSn=1509&q_bbsDocNo=202612230001)
* [채용 공고 상세 페이지](https://www.gne.go.kr/works/user/recruitment/BD_recruitmentDetail.do?regSn=12345)
* [![이미지](https://www.gne.go.kr/img/a.jpg)

경남교육청, 함께 키운 유보통합의 결실 나눠

경남교육청, 함께 키운 유보통합의 결실 나눠 2026 유보통합 시범사업 성과 공유회 개최

2026-12-23

유보통합추진단

조회수 66](BD_selectBbs.do?q_bbsSn=1350&amp;q_bbsDocNo=20261223160350416)
* [일흔에도 아흔에도, 배움의 꿈을 꽃피우다 일흔에도 아흔에도, 배움의 꿈을 꽃피우다 경상남도교육청은 성인문해교육 성과를 공유했다. 2026-12-23 창의인재과 조회수 42](https://www.gne.go.kr/pr/user/bbs/BD_selectBbs.do?q_bbsSn=1350&q_bbsDocNo=20261223161810064)
* [경남교육청, 제48회 경남교육상 시상식 개최 2026-12-23 총무과 조회수 51](https://www.gne.go.kr/pr/user/bbs/BD_selectBbs.do?q_bbsDocNo=20261223144035856&q_bbsSn=1350)
"""
    config = {
        "name": "경남교육청",
        "url": "https://www.gne.go.kr/pr/user/bbs/BD_selectBbsList.do?q_bbsSn=1350",
        "base_url": "https://www.gne.go.kr",
    }
    articles = _extract_links_from_jina_markdown(jina_md, config)

    assert articles == [
        {
            "title": "경남교육청, 함께 키운 유보통합의 결실 나눠",
            "url": "https://www.gne.go.kr/pr/user/bbs/BD_selectBbs.do?q_bbsSn=1350&q_bbsDocNo=20261223160350416",
        },
        {
            "title": "일흔에도 아흔에도, 배움의 꿈을 꽃피우다",
            "url": "https://www.gne.go.kr/pr/user/bbs/BD_selectBbs.do?q_bbsSn=1350&q_bbsDocNo=20261223161810064",
        },
        {
            "title": "경남교육청, 제48회 경남교육상 시상식 개최",
            "url": "https://www.gne.go.kr/pr/user/bbs/BD_selectBbs.do?q_bbsDocNo=20261223144035856&q_bbsSn=1350",
        },
    ]


def test_지자체_교육청_3곳_정상_직접접속_수집은_기존과_동일하게_유지된다():
    """Jina 폴백 규칙 추가 이후에도 창원시청·양산시청·경남교육청의 정상 HTML 직접 파싱은 기존과 동일하다."""
    changwon_html = """
    <ul><li class="li1"><a href="?gcode=1011&amp;idx=889434&amp;amode=view&amp;">
        <strong class="t1">창원시, 매월 14일 ‘기업 동행의 날’ 운영<i class="ic1 new"><span>새 글</span></i></strong>
        <span class="t2">창원특례시는 기업과의 상시 소통을 강화한다.</span>
        <span class="t3">2026-12-23</span><span class="t3">지역경제과</span>
    </a></li></ul>
    """
    yangsan_html = """
    <table><tr>
        <td>24966</td>
        <td><a href="#" data-action="/portal/saeol/news/view.do" data-keyset="{'newsEpctNo': '28951'}">양산시, 2027년 출산장려금 지원 확대 발표</a></td>
        <td>복지국 아동보육과</td>
        <td>2026-12-23</td>
    </tr></table>
    """
    gne_html = """
    <ul><li><a href="BD_selectBbs.do?q_bbsSn=1350&amp;q_bbsDocNo=20261223161810064">
        <p class="tit">일흔에도 아흔에도, 배움의 꿈을 꽃피우다</p>
        <div class="comn">경남교육청이 성인문해교육 성과를 공유했다.</div>
        <p class="date">2026-12-23</p>
    </a></li></ul>
    """

    cw = _extract_links_from_html(
        changwon_html,
        {
            "name": "창원시청",
            "url": "https://www.changwon.go.kr/cwportal/10310/10429/10432.web",
            "base_url": "https://www.changwon.go.kr",
        },
    )
    ys = _extract_links_from_html(
        yangsan_html,
        {
            "name": "양산시청",
            "url": "https://www.yangsan.go.kr/portal/saeol/news/list.do?mid=0105010000",
            "base_url": "https://www.yangsan.go.kr",
        },
    )
    gne = _extract_links_from_html(
        gne_html,
        {
            "name": "경남교육청",
            "url": "https://www.gne.go.kr/pr/user/bbs/BD_selectBbsList.do?q_bbsSn=1350",
            "base_url": "https://www.gne.go.kr",
        },
    )

    assert len(cw) == 1
    assert cw[0]["title"] == "창원시, 매월 14일 ‘기업 동행의 날’ 운영"
    assert cw[0]["url"] == "https://www.changwon.go.kr/cwportal/10310/10429/10432.web?gcode=1011&idx=889434&amode=view&"
    assert cw[0]["summary"] == "[지역경제과] 창원특례시는 기업과의 상시 소통을 강화한다."

    assert len(ys) == 1
    assert ys[0]["title"] == "양산시, 2027년 출산장려금 지원 확대 발표"
    assert ys[0]["url"] == "https://www.yangsan.go.kr/portal/saeol/news/view.do?newsEpctNo=28951&mid=0105010000"
    assert ys[0]["summary"] == "[복지국 아동보육과] 양산시, 2027년 출산장려금 지원 확대 발표"

    assert len(gne) == 1
    assert gne[0]["title"] == "일흔에도 아흔에도, 배움의 꿈을 꽃피우다"
    assert gne[0]["url"] == "https://www.gne.go.kr/pr/user/bbs/BD_selectBbs.do?q_bbsSn=1350&q_bbsDocNo=20261223161810064"
    assert gne[0]["summary"] == "경남교육청이 성인문해교육 성과를 공유했다."

