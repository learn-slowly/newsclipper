"""
중복 제거(dedupe.py) 및 URL 해시 정규화(collect.py) 단위 테스트

1. 구글 알리미 중계 주소와 원매체 직접 주소가 같은 url_hash를 생성하는지 확인한다.
2. 같은 회차에 원매체와 구글 알리미가 동시에 수집되면 원매체 기사를 우선 유지하는지 확인한다.
3. 최근 48시간 발송 제목 대비 중복 재발송을 정확히 걸러내고,
   시군·상임위·담당 부서가 다른 정상 기사는 오탐 없이 통과시키는지 검증한다.
"""

from urllib.parse import quote

from src.collect import Article, deduplicate_by_url_hash
from src.dedupe import deduplicate_similar, is_duplicate_of_sent_title


def _google_redirect(target_url: str) -> str:
    return (
        f"https://www.google.com/url?rct=j&sa=t"
        f"&url={quote(target_url, safe='')}&ct=ga&usg=AOvVawTEST"
    )


def test_google_redirect_and_direct_article_share_same_url_hash():
    """구글 알리미 중계 주소와 원매체 직접 주소는 동일한 url_hash를 갖는다"""
    real_url = "https://www.idomin.com/news/articleView.html?idxno=2021025"
    direct = Article(title="한화오션 원·하청 단체교섭 9차서도 진전없어", url=real_url, source="경남도민일보")
    alert = Article(
        title="한화오션 원·하청 단체교섭 9차서도 진전없어 - 경남도민일보",
        url=_google_redirect(real_url),
        source="구글알리미-경남노동",
    )

    assert alert.url_hash == direct.url_hash
    # 화면·외부 링크용 원본 URL은 유지한다
    assert alert.url.startswith("https://www.google.com/url?")


def test_deduplicate_by_url_hash_prefers_direct_media_over_google_alert():
    """같은 기사가 구글 알리미와 원매체로 함께 수집되면 원매체 직접 기사를 우선 남긴다"""
    real_url = "https://www.knnews.co.kr/news/articleView.php?idxno=12345"
    alert = Article(
        title="노동계, 30인 미만 사업장 감독 준비 미흡 - 경남신문",
        url=_google_redirect(real_url),
        source="구글알리미-경남노동",
        summary="짧은 미리보기",
    )
    direct = Article(
        title="노동계, 30인 미만 사업장 감독 준비 미흡",
        url=real_url,
        source="경남신문",
        summary="충분한 원매체 본문 요약입니다. " * 10,
    )

    # 구글 알리미가 먼저 들어와도 원매체 직접 기사로 교체된다
    unique = deduplicate_by_url_hash([alert, direct])
    assert len(unique) == 1
    assert unique[0].source == "경남신문"
    assert unique[0].url == real_url


def test_cross_run_duplicate_catches_real_resends_with_media_suffix_and_paraphrase():
    """어제 발송된 기사가 다른 매체·구글알리미·말머리 형태로 다시 오면 정확히 제외한다"""
    recent_sent = [
        "한화오션 원·하청 단체교섭 9차서도 진전없어",
        "진주시의회 예결특위, 제2회 추경서 20억 4400만 원 삭감",
        "김해시, 2030년까지 온실가스 39.8% 감축…탄소중립생태도시 비전 선포",
        "경남경찰청 6.3 지선 선거사범 255명 송치",
        "“성평등이 성장 이끄는 여성친화도시 양산” - 경남포스트",
    ]
    incoming = [
        Article(
            title="[속보] 한화오션 원·하청 단체교섭 9차서도 진전없어 - 경남도민일보",
            url="https://example.com/1",
            source="구글알리미-경남노동",
        ),
        Article(
            title="진주시의회 예결특위, 제2회 추경서 20억 4400만 원 삭감 - 경남저널",
            url="https://example.com/2",
            source="구글알리미-경남정치",
        ),
        Article(
            title="김해시, 미세먼지 없는 탄소중립생태도시 비전 선포 - 저널25방송",
            url="https://example.com/3",
            source="구글알리미-김해",
        ),
        Article(
            title="경남경찰, 6.3지방선거 선거사범 255명 송치",
            url="https://example.com/4",
            source="MBC경남",
        ),
        Article(
            title="“성평등이 성장 이끄는 여성친화도시 양산”",
            url="https://example.com/5",
            source="양산시청",
        ),
        Article(
            title="거제 조선소 하청 노동자 임금체불 해결 촉구 기자회견",
            url="https://example.com/6",
            source="거제신문",
        ),
    ]

    kept = deduplicate_similar(incoming, recent_titles=recent_sent)
    assert [a.url for a in kept] == ["https://example.com/6"]


def test_cross_run_duplicate_avoids_false_positives_for_different_regions_and_committees():
    """지역·시군·상임위·담당 부서·안건이 다른 기사는 절대 중복으로 제거하지 않는다"""
    non_duplicate_pairs = [
        # 서로 다른 시의회 추경 기사
        ("양산시의회 제3회 추경 심사", "진주시의회 제2회 추경 삭감"),
        ("양산시의회 예결특위, 제3회 추경서 20억 원 삭감", "진주시의회 예결특위, 제2회 추경서 20억 4400만 원 삭감"),
        # 서로 다른 도의회 상임위·담당 부서 예산 심사
        (
            "경남도의회 문화복지위, 2027년도 보건의료국 예산안·식품진흥기금 운용계획안 심사",
            "경남도의회 문화복지위원회, 2027년도 문화체육국 예산안 심사 - 코리아타임뉴스",
        ),
        (
            "경남도의회 문화복지위원회, 2027년도 문화체육국 예산안 심사 - 코리아타임뉴스",
            "경남도의회 교육위원회, 2027년 교육청 본예산 심사 돌입 - 코리아타임뉴스",
        ),
        # 교육청 서로 다른 교육·연수 기사
        (
            "경남교육청, 학교운동부 투명성·안전 강화 연수 교육",
            "경남교육청, 학교 외부인 출입 통제 강화 교육",
        ),
        # 시군 조례 vs 광역 지원 사업 (범위 차이)
        (
            "김해 응급의료기관·달빛어린이병원·협력약국 지원 기반 마련",
            "달빛어린이병원 협력약국 지원 첫발…확대·기준 마련 과제 - 서울신문",
        ),
        # 예산 심사 진행 단계 진전 (심사 돌입 → 수정의결)
        (
            "경남도의회 교육위원회, 학생 학력 향상 강조...2027년 교육청 예산안 수정의결",
            "경남도의회 교육위원회, 2027년 교육청 본예산 심사 돌입 - 코리아타임뉴스",
        ),
    ]

    for new_title, sent_title in non_duplicate_pairs:
        assert not is_duplicate_of_sent_title(new_title, sent_title), (
            f"오탐 발생: {new_title!r} vs {sent_title!r}"
        )


def test_within_batch_deduplicate_similar_respects_region_difference():
    """동일 회차 내 유사 제목 비교에서도 시군이 다른 기사는 제거하지 않는다"""
    articles = [
        Article(title="양산시의회 제3회 추경 심사 돌입", url="https://example.com/a", source="양산신문"),
        Article(title="진주시의회 제3회 추경 심사 돌입", url="https://example.com/b", source="단디뉴스"),
    ]
    kept = deduplicate_similar(articles)
    assert len(kept) == 2


def test_cross_run_duplicate_catches_reordered_and_event_token_overlap_resends():
    """글자 순서 유사도가 0.48~0.61 수준이어도 같은 지역·사건 핵심어가 겹치면 재발송을 걸러낸다"""
    duplicate_pairs = [
        (
            "창원특례시, 국가철도망 구축계획에 핵심 철도 사업 3개 반영",
            "창원특례시, 5조원대 핵심 철도사업 3건 국가계획 반영 쾌거, 광역교통ㆍ물류 대동맥 확충",
        ),
        (
            "진주시 조직개편안 시의회서 부결…찬성 11명, 정족수 미달",
            '진주시, 조직개편안 부결에 "깊은 유감"',
        ),
        (
            "[사건] 거제 캠핑장 주차 구역서 SUV에 어린이 3명 치여…6세 여아 숨져",
            "거제 캠핑장서 SUV가 앉아있던 아이들 치어 3명 사상",
        ),
        (
            "경남체육회장선거 신석민·김상석·서종락 3파전",
            "민선 3기 경남체육회장 ‘김상석·서종락·신석민’ 3파전…16일 선거",
        ),
    ]
    for new_title, sent_title in duplicate_pairs:
        assert is_duplicate_of_sent_title(new_title, sent_title), (
            f"재발송 미탐: {new_title!r} vs {sent_title!r}"
        )


def test_cross_run_duplicate_does_not_overmerge_distinct_developments_or_rhetoric():
    """단순 상투어('깊은 유감')나 같은 주체의 다른 전개·사설은 오탐하지 않는다"""
    distinct_pairs = [
        (
            '진주시, 조직개편안 부결에 "깊은 유감" - 경남뉴스',
            '경남교육청, 교부금법 개정에 깊은 유감…“학생의 학력·인성·안전은 지키겠다”',
        ),
        (
            "창원 청년 3명 중 1명 '타지로 떠나겠다'",
            "청년 떠나는 조선소, 숙련 임금체계 도입 목소리",
        ),
        (
            "진해신항 북극항로 용역비 2억 원 충분한가…박동철 경남도의원, 예산 적정성 따져",
            "[사설] 북극항로 시대, 진해신항의 과제",
        ),
        (
            "12·3 비상계엄 2년…국민의힘 제주도당, 도민 앞에 어떤 답을 내놓을 것인가",
            "제주 진보 3개 정당, 12·3 비상계엄 2년 맞아 국민의힘 규탄 기자회견 예고",
        ),
    ]
    for new_title, sent_title in distinct_pairs:
        assert not is_duplicate_of_sent_title(new_title, sent_title), (
            f"서로 다른 사건 오탐: {new_title!r} vs {sent_title!r}"
        )


def test_cross_run_duplicate_catches_1208_regression_cases():
    """12/7~12/8 실제 재발송 7개 사건은 표기 변형·낮은 글자 유사도에서도 정확히 차단한다"""
    duplicate_pairs = [
        # 1. 경남도의회 필수/의무경비 7866억 미편성·돌려막기 예산
        (
            '경남도의회 "법정*의무경비 7천8백억원 미편성"',
            "필수경비 7866억 원 미편성…경남도의회 ‘돌려막기 예산’ 질타",
        ),
        (
            "“경남도, 돌려막기식 예산 편성… 재정 부담·사업 차질 우려”",
            "필수경비 7866억 원 미편성…경남도의회 ‘돌려막기 예산’ 질타",
        ),
        (
            "경남도의회, 내년 예산안 의무경비 부족 문제 집중 추궁 - 재경일보",
            "필수경비 7866억 원 미편성…경남도의회 ‘돌려막기 예산’ 질타",
        ),
        (
            "경남도의회, 내년 예산안 의무경비 부족 문제 집중 추궁 - 재경일보",
            '경남도의회 "법정*의무경비 7천8백억원 미편성"',
        ),
        # 2. 사천공항 국제공항 승격·세관/출입국 시설
        (
            "사천공항 ‘제7차 공항 개발 종합계획’ 반영… 국제공항 기능 갖춘다",
            "사천공항, 국제공항으로 승격 할려나?",
        ),
        (
            "사천공항 세관·출입국 시설 설치…‘지방공항 살리기’ 시동",
            "사천공항 ‘제7차 공항 개발 종합계획’ 반영… 국제공항 기능 갖춘다",
        ),
        # 3. 경남도 병원선 법적 지위·섬 진료·협의체
        (
            "50년 섬 진료했지만 의료기관 아니다…경남도 공동 대응",
            '경남도, 병원선 법적 지위 확보 개정안 추진…"의료 취약지 지원 강화"',
        ),
        (
            "경남도 ‘병원선’ 운영, 전남광주·충남과 협의체 구성",
            '경남도, 병원선 법적 지위 확보 개정안 추진…"의료 취약지 지원 강화"',
        ),
        (
            "경남도 ‘병원선’ 운영, 전남광주·충남과 협의체 구성",
            "50년 섬 진료했지만 의료기관 아니다…경남도 공동 대응",
        ),
        # 4. 지방노동감독제/지방노동감독관/지방노동감독
        (
            "내일부터 지방노동감독관 활동…서울 등 5개 지역서 332곳 감독 - 한겨레",
            "12월 8일부터 지방노동감독 본격 시행 “경남도가 노동권·현장 안전 직접 챙기겠습니다”",
        ),
        (
            "지방노동감독제, 경남서 첫발… 관리 사각지대 해소 기대",
            "12월 8일부터 지방노동감독 본격 시행 “경남도가 노동권·현장 안전 직접 챙기겠습니다”",
        ),
        (
            "지방노동감독제, 경남서 첫발… 관리 사각지대 해소 기대",
            "내일부터 지방노동감독관 활동…서울 등 5개 지역서 332곳 감독 - 한겨레",
        ),
        # 5. 나동연 양산시장 사법리스크 해소 / 선거법 무혐의
        (
            "'선거법 무혐의’ 나동연 양산시장 “경제회복·시민통합 매진”",
            "나동연 양산시장 사법리스크 해소, 민선 9기 시정 '박차'",
        ),
        # 6. 경남은행·부산은행 합병 반대 / BNK 은행 통합 검토
        (
            "경남도, BNK 은행 통합 검토에 '사회적 약속' 꺼냈다…금고 맡긴 지자체 2곳 한목소리",
            "경남도·창원시·진보당, 경남은행·부산은행 합병 반대…지역금융 독립성 보장 촉구",
        ),
        # 7. 경남FC 구단 쇄신 / 개혁 방안
        (
            "“경남FC 개혁 방안 마련해 이달 공개하라”",
            "구단 쇄신·성적 부진 때마다 감독만 교체하는 경남FC",
        ),
    ]
    for new_title, sent_title in duplicate_pairs:
        assert is_duplicate_of_sent_title(new_title, sent_title), (
            f"재발송 미탐: {new_title!r} vs {sent_title!r}"
        )


def test_cross_run_duplicate_1208_negative_guards():
    """같은 기관(경남은행·경남도의회·경남FC)이나 시설(사천공항)의 별개 사건은 절대 차단하지 않는다"""
    distinct_pairs = [
        (
            "경남은행, 전 임직원 대상 개인정보보호 실천 캠페인",
            "경남도, BNK 은행 통합 검토에 '사회적 약속' 꺼냈다…금고 맡긴 지자체 2곳 한목소리",
        ),
        (
            "경남은행, 전 임직원 대상 개인정보보호 실천 캠페인",
            "경남도·창원시·진보당, 경남은행·부산은행 합병 반대…지역금융 독립성 보장 촉구",
        ),
        (
            "경남도의회 교육위원회, 내년도 교육청 예산안 심사",
            "경남도의회 건설소방위, 내년도 교통건설국 예산안 심사",
        ),
        (
            "경남FC, K리그2 홈경기 2-1 역전승",
            "“경남FC 개혁 방안 마련해 이달 공개하라”",
        ),
        (
            "사천공항 주차장 요금 인상 논란",
            "사천공항 ‘제7차 공항 개발 종합계획’ 반영… 국제공항 기능 갖춘다",
        ),
    ]
    for new_title, sent_title in distinct_pairs:
        assert not is_duplicate_of_sent_title(new_title, sent_title), (
            f"별개 사건 오탐: {new_title!r} vs {sent_title!r}"
        )


def test_cross_run_duplicate_catches_bnk_hanja_bank_abbreviation():
    """12/9 실제 사례: 한자 약어 '부산·경남銀'이 '부산·경남은행' 통합 기사와 중복으로 판정된다."""
    hanja_title = "부산·경남銀 통합 논의 속도…부울경 메가뱅크 구상"
    sent_title = "BNK 부산·경남은행 통합 검토에 경남도·창원시 '제동'"

    assert is_duplicate_of_sent_title(hanja_title, sent_title)
    assert is_duplicate_of_sent_title(sent_title, hanja_title)

    # 같은 한자 약어가 들어간 별개 행사 기사는 중복으로 오탐하지 않는다
    assert not is_duplicate_of_sent_title(
        "경남銀, 전 임직원 대상 개인정보보호 실천 캠페인",
        sent_title,
    )


def test_cross_run_duplicate_catches_1210_body_fact_and_spacing_cases():
    """12/9~12/10 회차 간 재발송 5개 사례(본문 핵심어·금액·띄어쓰기 차이)를 정확히 차단한다."""
    recent_sent_articles = [
        (
            "경남도 ‘지역 맞춤형 필수의료’ 판 짠다… 344억 투입·건강의료국 신설",
            "경남도는 도내 의료공백 해소를 위해 344억 원 규모의 '지역주도 의료공백 해소 지원사업' "
            "투자계획을 마련했다. 2027년 1월 건강의료국 신설을 포함한 조직개편도 단행한다.",
        ),
        (
            "박완수 지사 “부울경 행정통합 언제든 가능…경남 GRDP 300조 시대 이끌 것”",
            "박완수 경남도지사는 2026년 12월 9일 부산 벡스코에서 열린 '2026 대한민국 지역대포럼'에서 "
            "피지컬 AI, 소형모듈원자로(SMR), 우주항공산업 등 제조업 생태계 구축 비전을 제시했다.",
        ),
        (
            "경남도, 섬진강 추가 취수 유보 건의",
            "호남권 반도체 클러스터에 필요한 산업용수를 섬진강에서 추가 취수할 경우 하동 등 하류 지역의 "
            "바닷물 역류 피해가 심화될 수 있어 경남도가 정부와 국회에 대책 마련을 공식 건의했다.",
        ),
        (
            "김해시, 민선9기 공약사업 집중점검 보고회 개최",
            "김해시는 9일 시청 대회의실에서 정영두 시장과 부서장 등 70여 명이 참석한 가운데 "
            "'민선9기 공약사업 집중점검 보고회'를 열어 27개 부서 38개 사업 추진 현황을 점검했다.",
        ),
        (
            "경남도, 철도파업 비상수송대책상황실 운영…예비차량 68대 준비",
            "전국철도노동조합이 12월 10일 총파업을 예고한 가운데 경남도는 9일 오후부터 "
            "비상수송대책 상황실을 운영하고 예비차량 68대를 투입할 계획이다.",
        ),
    ]

    incoming = [
        # 1-a. 344억 필수의료 재발송 (구글뉴스 빈 요약)
        Article(
            title="경남도, 지역에 필요한 의료 직접 설계한다 “투자계획부터 조직개편까지 필수의료 체계 재정비”",
            url="https://example.com/1210/med1",
            source="구글뉴스-경남도",
            summary="",
        ),
        # 1-b. 344억 필수의료 재발송 (띄어쓰기 차이 '지역 주도')
        Article(
            title="경남도, '지역 주도' 의료공백 해소 본격화",
            url="https://example.com/1210/med2",
            source="구글뉴스-경남도",
            summary="",
        ),
        # 2. 박완수 지사 부산 벡스코 지역대포럼 (한자 '大' 포함)
        Article(
            title='박완수 경남지사 "경남, 최강 제조업 생태계 만들 것"',
            url="https://example.com/1210/forum",
            source="프레시안",
            summary=(
                "박완수 경남도지사는 9일 부산 벡스코(BEXCO) '2026 대한민국 지역大포럼'에서 "
                "피지컬 AI·소형모듈원전(SMR)·우주항공산업 제조업 생태계 구축을 강조했다."
            ),
        ),
        # 3. 섬진강 짠물 경남도 건의
        Article(
            title="섬진강 짠물 신음… 경남도 “정부 대책 내놔라”",
            url="https://example.com/1210/river",
            source="경남신문",
            summary=(
                "속보= 경남도가 정부의 호남권 반도체 클러스터 용수공급 계획에 따른 섬진강 하류 "
                "염해 피해를 예방하기 위해 정부와 국회에 대책 마련을 공식 건의했다."
            ),
        ),
        # 4. 김해시 민선9기 공약사업 집중점검 보고회
        Article(
            title="김해시, 공약 실행력 높이고 생활환경 바꾼다 - 인더스트리뉴스",
            url="https://example.com/1210/gimhae",
            source="구글알리미-김해",
            summary=(
                "김해시는 9일 정영두 시장 주재로 '민선 9기 공약사업 집중점검 보고회'를 열어 "
                "27개 부서 38개 사업 추진 현황을 점검했다."
            ),
        ),
        # 5. 철도파업 비상수송체제·예비버스 68대 (띄어쓰기·유사표현 차이)
        Article(
            title="경남도, 철도노조 총파업 대비 비상수송체제 가동···예비버스 68대 확보",
            url="https://example.com/1210/rail",
            source="구글뉴스-경남도",
            summary="",
        ),
        # 통과해야 할 신규 사건 1: 철도노사 잠정 합의·파업 유보 (전개 반전!)
        Article(
            title="철도노사 총파업 9시간 앞두고 잠정 합의…10일 총파업 유보",
            url="https://example.com/1210/rail-settled",
            source="경남신문",
            summary=(
                "철도노조가 총파업 예고 시간을 9시간여 앞두고 한국철도공사와 잠정 합의안을 도출하며 "
                "10일 총파업이 유보됐다. 안전인력 충원과 승진제도 개선 등에 합의했다."
            ),
        ),
        # 통과해야 할 신규 사건 2: 섬진강 재첩 캐릭터 개발 (별개 사안)
        Article(
            title="하동군, 섬진강 재첩잡이 손틀어업 캐릭터 개발",
            url="https://example.com/1210/hadong-char",
            source="프레시안",
            summary=(
                "경남 하동군은 세계중요농업유산인 섬진강 재첩잡이 손틀어업을 알리기 위해 "
                "캐릭터 금동이·강태·해랑이 등 3종을 개발했다고 밝혔다."
            ),
        ),
    ]

    kept = deduplicate_similar(incoming, recent_articles=recent_sent_articles)
    assert [a.url for a in kept] == [
        "https://example.com/1210/rail-settled",
        "https://example.com/1210/hadong-char",
    ]


def test_cross_run_duplicate_body_facts_blocks_false_positives_on_boilerplate_and_regions():
    """언론사 저작권 고지·타 시군·전혀 다른 주제 기사는 본문 핵심어 비교에서 오탐하지 않는다."""
    sent_title = "김해시, 민선9기 공약사업 집중점검 보고회 개최"
    sent_ai = (
        "김해시는 9일 시청 대회의실에서 민선9기 공약사업 집중점검 보고회를 열어 "
        "38개 사업 추진 현황을 점검했다."
    )
    # 다른 시군(양산시)의 공약사업 점검 보고회는 지역 충돌로 차단
    assert not is_duplicate_of_sent_title(
        "양산시, 민선9기 공약사업 집중점검 보고회 개최",
        sent_title,
        summary="양산시는 9일 시청 대회의실에서 민선9기 공약사업 집중점검 보고회를 열어 38개 사업을 점검했다.",
        sent_ai_summary=sent_ai,
    )

    # 같은 언론사 저작권 고지만 공유하는 무관한 기사는 오탐 금지
    footer = "< 경남신문의 콘텐츠는 저작권법의 보호를 받는 바, 무단전재·크롤링·복사·재배포를 금합니다. > 홍길동 기자의 다른기사 검색"
    assert not is_duplicate_of_sent_title(
        "인제대, 마약류 중독자 사회복귀 지원 방안 논의",
        "'여러 비위 의혹' 경남경찰청 간부… 경찰, 강제수사 착수",
        summary=f"인제대학교 사회복지학과가 마약류 중독자 회복 지원 방안을 논의했다. {footer}",
        sent_ai_summary=f"대전경찰청이 경남경찰청 간부 비위 의혹과 관련해 강제수사에 착수했다. {footer}",
    )


def test_stale_pre_event_article_blocked_after_resolution_while_forward_transition_allowed():
    """종료·확정 단계(잠정 합의·파업 유보) 기발송 뒤 구식 예고·대비 기사는 차단하고, 반대 순서(예고→타결)는 통과한다."""
    resolved_title = "철도노사 총파업 9시간 앞두고 잠정 합의…10일 총파업 유보"
    resolved_ai = (
        "철도노조와 한국철도공사가 총파업 예고 9시간을 앞두고 잠정 합의에 도달해 "
        "10일 예정된 총파업이 유보됐다."
    )
    stale_prep_title = "경남도, 철도노조 총파업 대비 비상수송체제 가동···예비버스 68대 확보"
    stale_prep_summary = "전국철도노조가 10일 파업 돌입을 예고함에 따라 경남도가 비상수송체제를 가동했다."

    # 1. 종료·확정 기발송 후 구식 예고·대비 기사 → 차단 (요약 유무 모두)
    assert is_duplicate_of_sent_title(
        stale_prep_title,
        resolved_title,
        summary=stale_prep_summary,
        sent_ai_summary=resolved_ai,
    )
    assert is_duplicate_of_sent_title(stale_prep_title, resolved_title)

    # 2. 반대 순서(예고·대비 기발송 후 잠정 합의·파업 유보) → 기존 전개 반전 보호 유지(통과)
    assert not is_duplicate_of_sent_title(
        resolved_title,
        stale_prep_title,
        summary=resolved_ai,
        sent_ai_summary=stale_prep_summary,
    )
    assert not is_duplicate_of_sent_title(resolved_title, stale_prep_title)

    # 3. 다른 주체(학교비정규직·화물연대)의 파업 예고·대비는 철도노사 타결 때문에 오차단하지 않음
    assert not is_duplicate_of_sent_title(
        "경남교육청, 학교비정규직 총파업 대비 대체급식 비상체제 가동",
        resolved_title,
        sent_ai_summary=resolved_ai,
    )
    assert not is_duplicate_of_sent_title(
        "화물연대 총파업 예고…경남도 비상수송체제 가동",
        resolved_title,
        sent_ai_summary=resolved_ai,
    )

    # 4. 특정 시군(김해) 타결이 다른 시군(창원)이나 광역(경남도) 예고 기사를 오차단하지 않음
    assert not is_duplicate_of_sent_title(
        "창원시, 시내버스 파업 대비 비상수송체제 가동",
        "김해시 시내버스 노사 극적 타결…파업 철회",
    )
    assert not is_duplicate_of_sent_title(
        "경남도, 시내버스 파업 대비 비상수송대책 마련",
        "김해시 시내버스 노사 극적 타결…파업 철회",
    )
    # 반면 같은 시군(김해)의 구식 예고 기사는 정상 차단
    assert is_duplicate_of_sent_title(
        "김해시, 시내버스 파업 예고에 비상수송대책 가동",
        "김해시 시내버스 노사 극적 타결…파업 철회",
    )

    # 5. deduplicate_similar 종단 검증
    incoming = [
        Article(
            title=stale_prep_title,
            url="https://example.com/1210/rail-stale",
            source="경남신문",
            summary=stale_prep_summary,
        ),
        Article(
            title="경남교육청, 학교비정규직 총파업 대비 대체급식 비상체제",
            url="https://example.com/1210/school-strike",
            source="경남도민일보",
            summary="학교비정규직 노조 파업 예고에 따라 대체급식을 준비한다.",
        ),
    ]
    kept = deduplicate_similar(
        incoming,
        recent_articles=[(resolved_title, resolved_ai)],
    )
    assert [a.url for a in kept] == ["https://example.com/1210/school-strike"]


def test_cross_run_duplicate_blocks_loose_word_overdeletion_1219_cases():
    """12/18~12/19 실사례: 일반 주제어 2개·6자 법안명 1개·다단 꼬리표 등 느슨한 단어 일치 오삭제를 모두 막는다."""
    non_duplicate_pairs = [
        # 1. 노동자 + 사망 2단어 오탐
        (
            "평택 창고 선반 붕괴로 노동자 2명 사망, 노동부 특별감독",
            "노동자 사망사고로 중처법 위반 기소된 건설사 대표 항소심서 집행유예",
        ),
        # 2. 창고 + 노동자 오병합
        (
            "밀양 창고 신축 현장서 벌목하던 40대 노동자 나무에 맞아 숨져",
            "평택 위험물 보관 창고서 높이 20m 선반이 ‘쿵’ 노동자 2명 고립",
        ),
        # 4a. 기후 + 위기 일반어 2개 오탐
        (
            "손미영 의원, 기후 위기 대응 ‘장례식장 다회용기 전환’ 촉구",
            "[포토] 빙하 녹아 홍수 위기…페루 주민들, 독일 석탄발전 기업에 기후 소송",
        ),
        # 4b. 기후 + 위기 띄어쓰기 결합('기후위기') 오탐
        (
            "손미영 의원, 기후 위기 대응 ‘장례식장 다회용기 전환’ 촉구",
            "남동발전, 기후위기 대응체계 강화",
        ),
        # 5. 6자 법안 복합어('초광역특구법') 1개만으로 48시간 중복 삭제
        (
            "15번 마주 앉았지만 양보 없는 경영계…초광역특구법 사회적 대화 해 넘길 듯",
            "[멈춰라 3대 메가] 초광역특구법에 맞서는 ‘초강력희망버스’…전국 노동·농민·시민, 1월 16일 국회로",
        ),
        # 6a~c. 조희대 + 탄핵 / 탄핵 + 책임 2단어 오탐
        (
            "새벽 1시 성사된 고려대 학생총회, '조희대 탄핵 규탄' 찬성률 98%로 가결",
            "진보당 손솔, 정의당 장혜영에 “탄핵 아니라면 조희대 책임 어떻게 묻겠나”",
        ),
        (
            "李대통령 국정지지도 31%…'조희대 탄핵 반대' 54%",
            "진보당 손솔, 정의당 장혜영에 “탄핵 아니라면 조희대 책임 어떻게 묻겠나”",
        ),
        (
            '정성호 "탄핵 기각시 정치적 책임 져야"',
            "진보당 손솔, 정의당 장혜영에 “탄핵 아니라면 조희대 책임 어떻게 묻겠나”",
        ),
        # 7. AI + 데이터센터 일반어 2개 오탐
        (
            "석탄발전 줄이는 당진에 AI 데이터센터 착공…환경단체 우려",
            "데이터센터·AI로 중소사업장 위험 요소 감지 체계 제안돼",
        ),
        # 8. 하동 + 석탄화력 + 폐지 (2030년 연기 결정 vs 일반 지원 촉구)
        (
            "하동*삼천포 석탄화력 폐지 2030년으로 늦춰져",
            "하동군, 석탄화력발전소 폐지 대응 정부 지원 촉구",
        ),
        # 9. 직장내 + 괴롭힘 일반어 2개 오탐
        (
            "“김해체육회장 직장내 괴롭힘 과태료”…“이의 제기”",
            "직장내 괴롭힘 신고 결과 알려주지 않아도 된다?",
        ),
        # 10. 다단 꼬리표('- NEWS > 상세 | MBC경남') 미제거 오탐
        (
            "더불어민주당 경남도당, 이해충돌 논란 정순욱 시의원 제명 - NEWS > 상세 | MBC경남",
            "진주 상설 예결위 성과와 과제 - NEWS > 상세 | MBC경남",
        ),
    ]

    for a, b in non_duplicate_pairs:
        assert not is_duplicate_of_sent_title(a, b), f"오삭제 발생(정방향): {a!r} vs {b!r}"
        assert not is_duplicate_of_sent_title(b, a), f"오삭제 발생(역방향): {b!r} vs {a!r}"

    # 진짜 같은 사건 재발송은 계속 정확히 차단한다
    assert is_duplicate_of_sent_title(
        "고려대 학생총회, 조희대 탄핵 규탄안 찬성 98%로 통과",
        "새벽 1시 성사된 고려대 학생총회, '조희대 탄핵 규탄' 찬성률 98%로 가결",
    )
    assert is_duplicate_of_sent_title(
        "평택 창고 선반 붕괴 노동자 2명 사망…고용노동부 특별감독 착수",
        "평택 창고 선반 붕괴로 노동자 2명 사망, 노동부 특별감독",
    )


def test_cross_run_duplicate_protects_accident_forward_progression():
    """12/19 실사례: 중대재해·사고의 진행/구조 단계(고립·실종·매몰·구조) → 사망·특별감독·작업중지 전환은 보호한다."""
    ongoing = "평택 위험물 보관 창고서 높이 20m 선반이 ‘쿵’ 노동자 2명 고립···소방 당국, 대응 1단계 발령"
    fatal = "평택 창고 선반 붕괴로 노동자 2명 사망, 노동부 특별감독"

    # 고립 기발송 → 사망·특별감독 신규: 전개 전환 보호로 통과(중복 아님)
    assert not is_duplicate_of_sent_title(fatal, ongoing)
    assert not is_duplicate_of_sent_title(
        "창원 공장 매몰 노동자 결국 숨져…노동부 작업중지 명령",
        "창원 공장 붕괴로 작업자 1명 매몰…소방 구조 중",
    )
    assert not is_duplicate_of_sent_title(
        "거제 조선소 실종 작업자 시신 발견",
        "거제 조선소 작업자 1명 실종…수색 중",
    )

    # 이미 사망·특별감독이 발송된 뒤 뒤늦게 들어온 같은 사고의 고립·사망 중복 기사는 정상 차단
    assert is_duplicate_of_sent_title(ongoing, fatal)
    assert is_duplicate_of_sent_title(
        "평택 창고 선반 붕괴로 2명 숨져…특별감독 착수",
        fatal,
    )


def test_same_batch_deduplicate_similar_prefers_trusted_regional_with_rich_body():
    """12/18 실사례: 같은 회차 중복 시 먼저 온 구글뉴스(35자)보다 본문 확보된 경남신문(500자)을 우선 보존한다."""
    gnews_stub = Article(
        title="경남도, 지방노동감독제 시행 이후 첫 산업안전감독",
        url="https://news.google.com/rss/articles/CBMiTestToken12345",
        source="구글뉴스-경남도",
        summary="경남도, 지방노동감독제 시행 이후 첫 산업안전감독 - 경남신문",
    )
    knnews_full = Article(
        title="경남도, 지방노동감독제 시행 이후 첫 산업안전감독",
        url="https://www.knnews.co.kr/news/articleView.php?idxno=1456789",
        source="경남신문",
        summary="경상남도가 지방노동감독제 시행 이후 도내 제조업 사업장을 대상으로 첫 산업안전감독에 착수했다. " * 10,
    )

    # 구글뉴스가 먼저 들어와도 본문 500자 경남신문으로 교체 보존된다
    kept = deduplicate_similar([gnews_stub, knnews_full], trusted_sources={"경남신문"})
    assert len(kept) == 1
    assert kept[0].source == "경남신문"
    assert len(kept[0].summary) >= 400

    # trusted_sources 인자를 생략해도 설정 파일 기준·본문 길이 비교로 경남신문이 보존된다
    kept_default = deduplicate_similar([gnews_stub, knnews_full])
    assert len(kept_default) == 1
    assert kept_default[0].source == "경남신문"

    # 반대 순서(경남신문 먼저)여도 경남신문이 그대로 유지된다
    kept_rev = deduplicate_similar([knnews_full, gnews_stub], trusted_sources={"경남신문"})
    assert len(kept_rev) == 1
    assert kept_rev[0].source == "경남신문"


def test_cross_run_duplicate_catches_1223_gimhae_branch_and_industrial_electricity_cases():
    """12/22~23 실사례: 김해고용노동지청 3건 및 산업용 전기요금 표기 변형 회차 간 재발송을 차단하고 별개 사건은 통과시킨다."""
    # 1. 김해고용노동지청: 저녁 발송분 대비 다음 아침 발송분 차단 (요약 없는 제목만 비교 포함)
    sent_gimhae_1 = "김해고용노동지청 신설, 내년엔 성사될까 - 국제신문"
    sent_gimhae_2 = "[경남 브리핑 모음(12월22일)] 김해시의회, 김해시 고용노동 행정 수요 절반 넘어…시의회, 전담 지청 ..."
    next_morning_gimhae = "인구 53만인데… 고용노동지청 없는 김해 - 경남신문"

    assert is_duplicate_of_sent_title(next_morning_gimhae, sent_gimhae_1)
    assert is_duplicate_of_sent_title(next_morning_gimhae, sent_gimhae_2)
    assert is_duplicate_of_sent_title(sent_gimhae_2, sent_gimhae_1)

    # 2. 산업용 전기요금 표기 변형 ('산업용 전기요금'↔'산업전기요금', '인하'↔'↓', '부산*경남', '16.4원')
    elec_a = "부산*경남, 산업용 전기요금 1kWh당 최대 16.4원 인하"
    elec_b = "경남 산업전기요금 16.4원 ↓… 고성·하동은 17.4원까지 확대"

    assert is_duplicate_of_sent_title(elec_b, elec_a)
    assert is_duplicate_of_sent_title(elec_a, elec_b)

    # 3. 오탐 방지: 다른 시군·별개 현안은 절대 차단하지 않는다
    distinct_pairs = [
        ("양산고용노동지청 신설 촉구 건의안 채택", sent_gimhae_1),
        ("김해시, 2027년 본예산안 2조 5000억 확정", sent_gimhae_1),
        ("고용노동부 양산지청, 한파 대비 옥외사업장 점검", "고용노동부 양산지청, 임금체불 사업주 구속"),
        ("경남, 내년 가정용 수도요금 10% 인상 추진", elec_a),
        ("경남 석탄화력발전소 조기 폐지 노동자 전환 대책 촉구", elec_b),
    ]
    for new_title, sent_title in distinct_pairs:
        assert not is_duplicate_of_sent_title(new_title, sent_title), (
            f"별개 사건 오탐: {new_title!r} vs {sent_title!r}"
        )


def test_cross_run_duplicate_preserves_major_issue_actor_and_stance_shifts():
    """68번 개선: 대형 현안에서 주체나 입장이 바뀐 후속 기사는 48시간 중복으로 삭제하지 않고 동일 주체·입장 중복만 차단한다."""
    sent_mp = "'제2차 공공기관 이전'...민홍철 경남 김해甲 의원 \"허탈\""
    sent_mp_ai = "민홍철 더불어민주당 의원이 정부의 제2차 공공기관 지방이전 발표에 허탈감을 표하며 재검토를 촉구했다."
    sent_welcome = "[제2차 공공기관 이전 ‘경남 홀대’ 논란] 경남 외면 논란에도… 민주 도당은 ‘환영’"
    sent_welcome_ai = "더불어민주당 경남도당이 정부의 제2차 공공기관 지방이전 발표에 환영 입장을 냈다."

    # 1. 주체가 바뀐 후속 기사(민주노총 성명, 민주당 경남도당 입장, 문체부 노조 반발, 박완수 지사 1인 시위)는 통과
    assert not is_duplicate_of_sent_title(
        "민주노총 경남도본부, 2차 공공기관 이전 반대 성명",
        sent_mp,
        summary="민주노총 경남도본부가 제2차 공공기관 지방이전 계획에 반대 성명을 냈다.",
        sent_ai_summary=sent_mp_ai,
    )
    assert not is_duplicate_of_sent_title(
        "민주당 경남도당, 공공기관 2차 이전 전면 재검토 촉구",
        sent_mp,
        summary="더불어민주당 경남도당이 공공기관 2차 지방이전 계획의 전면 재검토를 촉구했다.",
        sent_ai_summary=sent_mp_ai,
    )
    assert not is_duplicate_of_sent_title(
        "문체부 산하 공공기관 노조들 “졸속·일방적 이전 전면 재검토하라”",
        sent_mp,
    )
    assert not is_duplicate_of_sent_title(
        "박완수 지사, 청와대 앞 '공공기관 이전 재검토' 촉구 1인 시위(종합) - 연합뉴스",
        sent_mp,
    )

    # 2. 같은 주체라도 입장이 선회(환영 → 재검토·입장 선회)한 후속 기사는 통과
    assert not is_duplicate_of_sent_title(
        "민주당 경남도당, 공공기관 2차 이전 ‘환영’서 ‘재검토’로 입장 선회",
        sent_welcome,
        summary="더불어민주당 경남도당이 기존 환영 입장에서 선회해 공공기관 2차 지방이전 전면 재검토를 요구했다.",
        sent_ai_summary=sent_welcome_ai,
    )
    assert not is_duplicate_of_sent_title(
        "더불어민주당 경남도당 “공공기관 2차 이전 전면 재검토해야”",
        sent_welcome,
        sent_ai_summary=sent_welcome_ai,
    )

    # 3. 반대로 같은 주체·같은 입장의 타 매체 중복 보도는 계속 차단한다
    assert is_duplicate_of_sent_title(
        "박완수 경남지사, 청와대 앞 공공기관 이전 재검토 촉구 1인 시위",
        "박완수 지사, 청와대 앞 '공공기관 이전 재검토' 촉구 1인 시위(종합) - 연합뉴스",
    )
    assert is_duplicate_of_sent_title(
        "민주노총 경남본부 “공공기관 2차 이전 전면 재검토하라”",
        "민주노총 경남도본부, 2차 공공기관 이전 반대 성명",
    )
    assert is_duplicate_of_sent_title(
        "더불어민주당 경남도당, 공공기관 2차 지방이전 전면 재검토 촉구",
        "민주당 경남도당, 공공기관 2차 이전 전면 재검토 촉구",
    )


def test_no_body_video_duplicate_of_sent_text_article_is_excluded_while_fresh_video_kept():
    """70번 개선: 48시간 내 글 기사로 기발송된 사안의 본문 없는 영상 링크만 제외하고 첫 보도 영상·원고 있는 영상은 유지한다."""
    sent_news1_title = '정의당 "시민 반응 혹독…與, 당장 조희대 탄핵 중단·철회해야" - 뉴스1'
    sent_news1_ai = (
        "정의당은 2026년 12월 23일 민주당을 향해 조희대 대법원장 탄핵 추진을 중단하고 철회하라고 촉구했다. "
        '정의당은 탄핵소추안 의결 2주째를 맞아 "시민 반응이 혹독하다"고 밝혔다.'
    )

    # 1. 12/25 아침 실사례: 기발송 글 기사와 겹치는 [핫라인] 본문 없는 유튜브 링크 → 제외
    hotline_dup_video = Article(
        title='[핫라인] 정의당 "대법원장 탄핵 당장 철회"···與 김용남 "전남대 탄핵 규탄 91%면 끝난 것"',
        url=_google_redirect("https://www.youtube.com/watch?v=6zgzrYScwys"),
        source="구글알리미-정의당",
        summary="정의당이 23일 더불어민주당에 조희대 대법원장 탄핵소추를 철회하라고 요구했다. 진보 성향 정당에서 나온 첫 탄핵 철회 요구했습니다.",
    )
    # 2. 같은 주제의 첫 보도 본문 없는 영상(기발송 글 없음) → 유지
    fresh_video = Article(
        title="[짧은뉴스] 544억 쏟고 3년에 48억 적자···“함안승마공원 폐지 검토”",
        url="https://www.youtube.com/shorts/2hpe1bVAzBE",
        source="KBS경남",
        summary="",
    )
    # 3. 다른 주체(창원지법)의 본문 없는 [핫라인] 영상 → 정의당 성명과 주체가 다르므로 유지
    other_actor_video = Article(
        title="[핫라인] 창원지법, '조희대 탄핵'에 집단 반발···\"사법제도 근간 흔드는 것\" - YouTube",
        url="https://www.youtube.com/watch?v=otherActor99",
        source="구글알리미-창원",
        summary="",
    )
    # 4. KBS경남처럼 80자 이상 방송 원고가 확보된 영상 기사는 본문 없는 영상 제외 대상이 아님
    kbs_script_video = Article(
        title='[핫라인] 정의당 "대법원장 탄핵 당장 철회" 현장 취재',
        url="https://www.youtube.com/watch?v=kbsScript123",
        source="KBS경남",
        summary=(
            "[앵커] 정의당이 더불어민주당의 조희대 대법원장 탄핵 추진에 대해 중단과 철회를 촉구했습니다. "
            "시민 여론과 사법개혁 과제를 함께 짚어봅니다. [리포트] 정의당은 국회 브리핑에서 입장을 밝혔습니다."
        ),
    )

    kept = deduplicate_similar(
        [hotline_dup_video, fresh_video, other_actor_video, kbs_script_video],
        recent_articles=[(sent_news1_title, sent_news1_ai)],
    )
    kept_urls = [a.url for a in kept]
    assert hotline_dup_video.url not in kept_urls
    assert fresh_video.url in kept_urls
    assert other_actor_video.url in kept_urls
    assert kbs_script_video.url in kept_urls

    # 5. 기발송 기록이 본문 있는 글 기사가 아니라 빈 영상 카드('🎬 영상 보도입니다...')뿐이면 중복 제외하지 않는다
    kept_vs_empty_video = deduplicate_similar(
        [hotline_dup_video],
        recent_articles=[(sent_news1_title, "🎬 영상 보도입니다. 원문 링크에서 영상을 확인해 주세요.")],
    )
    assert [a.url for a in kept_vs_empty_video] == [hotline_dup_video.url]


def test_cross_run_actor_shift_narrowing_catches_labor_ceremony_and_same_stance_duplicates():
    """주체 전환 예외 축소 검증: 노동 진영 통합·단일 행사·동일 환영 재보도는 양방향 중복 차단하고 대형 현안 주체·입장 전환은 통과한다."""
    # 1. PR #33 리뷰 지적 4쌍 + 유사 일반 사례 → 양방향 모두 중복 차단
    duplicate_pairs = [
        # 사례 1: 노조 ↔ 민주노총 (같은 노동 진영 '노동계')
        (
            "거제 조선소 추락사고 노동자 사망…노조 원청 처벌 촉구",
            '거제 조선소 추락 사망, 민주노총 "원청 책임자 처벌하라"',
        ),
        # 사례 2: 민주노총 ↔ 하청 노조 (같은 노동 진영 + 핵심어 5개 일치)
        (
            '민주노총 경남본부 "한화오션 하청 교섭 즉각 재개하라" 파업 돌입',
            "한화오션 하청 노조, 교섭 결렬에 전면 파업 돌입",
        ),
        # 사례 3: 같은 단일 행사(착공식)에 여러 인물이 참석한 재보도
        (
            "박완수 지사, 남부내륙철도 착공식 참석",
            "이 대통령, 남부내륙철도 착공식서 균형발전 강조",
        ),
        # 사례 4: 같은 법안 통과에 대한 동일 환영 입장·고유사도 재보도
        (
            "박완수 지사, 우주항공청 특별법 통과 환영",
            "국민의힘 경남도당, 우주항공청 특별법 국회 통과 환영",
        ),
        # 유사 일반 사례 A: 한국노총 ↔ 노조 (같은 노동 진영)
        (
            "창원 공장 산재 사망…한국노총, 경영책임자 엄벌 촉구",
            '창원 공장 산재 사망, 노조 "경영책임자 구속 처벌하라"',
        ),
        # 유사 일반 사례 B: 민주노총 ↔ 사업장 노조 파업
        (
            '민주노총 "대우버스 노사 교섭 재개 촉구" 총파업 돌입',
            "대우버스 노조, 교섭 결렬에 전면 파업 돌입",
        ),
        # 유사 일반 사례 C: 다른 단일 행사(기공식) 재보도
        (
            "박완수 지사, 가덕도신공항 기공식 참석",
            "국토부 장관, 가덕도신공항 기공식서 조기 개항 강조",
        ),
        # 유사 일반 사례 D: 착공식 기사에 '촉구'가 섞여도 단일 행사 공유 시 중복 차단
        (
            "박완수 지사, 남부내륙철도 착공식서 조기 개통 촉구",
            "이 대통령, 남부내륙철도 착공식서 균형발전 강조",
        ),
        # 유사 일반 사례 E: 같은 시군 단일 개관식 재보도
        (
            "창원시장, 창원 스마트물류센터 개관식 참석",
            "박완수 지사, 창원 스마트물류센터 개관식서 기업 유치 강조",
        ),
        # 유사 일반 사례 F: 다른 법안 통과 동일 환영 재보도
        (
            "박완수 지사, 남해안권 발전 특별법 통과 환영",
            "국민의힘 경남도당, 남해안권 발전 특별법 국회 통과 환영",
        ),
    ]
    for title_a, title_b in duplicate_pairs:
        assert is_duplicate_of_sent_title(title_a, title_b), (
            f"중복 미탐(A→B): {title_a!r} vs {title_b!r}"
        )
        assert is_duplicate_of_sent_title(title_b, title_a), (
            f"중복 미탐(B→A): {title_b!r} vs {title_a!r}"
        )

    # 2. 68번 핵심 통과 사례 + 일반 대형 현안의 주체·입장 전환 후속 기사는 계속 통과한다
    followup_pairs = [
        # 68번: 민주노총 반대 성명 vs 민홍철 의원 / 경남신문 사설
        (
            "민주노총 경남도본부, 2차 공공기관 이전 반대 성명",
            '\'제2차 공공기관 이전\'...민홍철 경남 김해甲 의원 "허탈"',
        ),
        (
            "민주노총 경남도본부, 2차 공공기관 이전 반대 성명",
            "[사설] 2차 공공기관 이전, 공직사회도 달라져야",
        ),
        # 68번: 민주당 경남도당 입장 선회 및 재검토 촉구
        (
            "민주당 경남도당, 공공기관 2차 이전 ‘환영’서 ‘재검토’로 입장 선회",
            '\'제2차 공공기관 이전\'...민홍철 경남 김해甲 의원 "허탈"',
        ),
        (
            "민주당 경남도당 “공공기관 2차 이전 전면 재검토해야”",
            "[제2차 공공기관 이전 ‘경남 홀대’ 논란] 경남 외면 논란에도… 민주 도당은 ‘환영’",
        ),
        # 68번: 문체부 노조 반발 / 박완수 지사 1인 시위
        (
            "문체부 산하 공공기관 노조들 “졸속·일방적 이전 전면 재검토하라”",
            '\'제2차 공공기관 이전\'...민홍철 경남 김해甲 의원 "허탈"',
        ),
        (
            "박완수 지사 청와대 앞 1인 시위…“330만 경남도민의 염원 담았다”",
            '조규일 진주시장 "제2차 공공기관 지방 이전 계획 납득하기 어려워" - 전국 - 더팩트',
        ),
        # 유사 일반 대형 현안 A: 부울경 행정통합 도지사 추진 vs 진보당 반대 성명
        (
            "진보당 경남도당, 부울경 행정통합 일방 추진 중단 촉구 성명",
            '박완수 지사 "부울경 행정통합 속도 내겠다"',
        ),
        # 유사 일반 대형 현안 B: 우주항공청 특별법 박완수 환영 vs 정의당 비판(입장 대립 + 주체 전환)
        (
            "정의당 경남도당, 우주항공청 특별법 노동·지역 대책 미흡 비판",
            "박완수 지사, 우주항공청 특별법 통과 환영",
        ),
    ]
    for new_title, sent_title in followup_pairs:
        assert not is_duplicate_of_sent_title(new_title, sent_title), (
            f"후속 기사 과다 삭제: {new_title!r} vs {sent_title!r}"
        )


def test_no_body_video_dedupe_remains_accurate_with_unified_labor_actor_group():
    """70번 영향 확인: 노동 진영 통합('노동계') 후에도 빈 영상 중복 제외와 첫 보도 영상 유지가 정확히 동작한다."""
    # 1. 노조 기발송 글 기사와 겹치는 민주노총 [핫라인] 빈 영상 → 같은 노동 진영으로 인식해 제외
    labor_dup_video = Article(
        title='[핫라인] 민주노총 "거제 조선소 추락 원청 책임자 처벌하라"···조선업 안전 대책은',
        url="https://www.youtube.com/watch?v=laborUnified1",
        source="구글알리미-경남노동",
        summary="",
    )
    # 2. 기발송 글이 없는 첫 보도 민주노총 빈 영상 → 유지
    labor_fresh_video = Article(
        title="민주노총, 맨홀 사망사고 원청업체 공공사업 수주 규탄",
        url="https://www.youtube.com/watch?v=PrJ_LStRSq0",
        source="MBC경남",
        summary="",
    )
    sent_labor_text = (
        "거제 조선소 추락사고 노동자 사망…노조 원청 처벌 촉구",
        "거제 조선소에서 작업 중이던 노동자가 추락해 사망하자 노조가 원청 책임자 처벌과 안전 대책을 촉구했다.",
    )

    kept = deduplicate_similar(
        [labor_dup_video, labor_fresh_video],
        recent_articles=[sent_labor_text],
    )
    assert [a.url for a in kept] == [labor_fresh_video.url]


def test_cross_run_duplicate_catches_1226_accident_and_council_announcement_resends():
    """12/26~27 실사례: 산재 사망·사고 표현 차이와 같은 기관 규탄 발표(성명서↔결의안) 중복을 차단하고 오삭제는 막는다."""
    # 1. 실사례 1: 한화오션 거제조선소 추락사 ↔ 추락해 숨져 ↔ 추락사고 조사와 사망 (모든 순서)
    hanwha_morning = "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사"
    hanwha_evening_kbs = "거제 한화오션에서 노동자 1명 작업 중 추락해 숨져 - KBS 뉴스"
    hanwha_alert_ai = "한화오션 거제사업장 추락사고 조사와 사망 - 머니터링"

    for new_t, sent_t in (
        (hanwha_evening_kbs, hanwha_morning),
        (hanwha_morning, hanwha_evening_kbs),
        (hanwha_alert_ai, hanwha_morning),
        (hanwha_morning, hanwha_alert_ai),
        (hanwha_alert_ai, hanwha_evening_kbs),
        (hanwha_evening_kbs, hanwha_alert_ai),
    ):
        assert is_duplicate_of_sent_title(new_t, sent_t), f"실사례 1 중복 미탐: {new_t!r} vs {sent_t!r}"

    # 유사 사망·사고 표현 변형 (질식사·감전사·압사·떨어져 숨져)
    for new_t, sent_t in (
        ("거제 한화오션 작업장서 40대 노동자 떨어져 숨져", hanwha_morning),
        ("거제 조선소 작업자 질식해 숨져", "거제 조선소 50대 노동자 질식사"),
        ("창원 공장 노동자 감전돼 사망", "창원 공장서 30대 작업자 감전사"),
        ("김해 공사장서 작업자 깔려 숨져", "김해 공사장 40대 노동자 압사"),
    ):
        assert is_duplicate_of_sent_title(new_t, sent_t), f"사망 표현 중복 미탐: {new_t!r} vs {sent_t!r}"

    # 2. 실사례 2: 경남도의회 제2차 공공기관 지방이전 규탄 성명서 ↔ 건설소방위 이전계획 규탄 결의안
    council_statement = "경남도의회, 제2차 공공기관 지방이전 '경남 홀대' 규탄 성명서 발표"
    council_resolution = "“174개 중 경남은 6개뿐”… 경남도의회 건설소방위, 공공기관 이전계획 규탄 결의안 의결"

    assert is_duplicate_of_sent_title(council_resolution, council_statement)
    assert is_duplicate_of_sent_title(council_statement, council_resolution)

    # 같은 기관의 다른 사안 규탄 발표(성명서 ↔ 결의안)
    assert is_duplicate_of_sent_title(
        "경남도의회 건설소방위, 남부내륙철도 규탄 결의안 의결",
        "경남도의회, 남부내륙철도 지연 규탄 성명서 발표",
    )

    # 3. 오삭제 방지: 다른 회사·지역·사고유형, 전개 전환, 다른 주체·다른 사안·정반대 입장 발표는 통과
    distinct_pairs = [
        ("거제 삼성중공업 50대 작업자 추락사", hanwha_morning),
        ("거제 한화오션 폭발사고 노동자 2명 중상", hanwha_morning),
        ("창원 공사장 40대 노동자 추락해 숨져", hanwha_morning),
        (hanwha_morning, "거제 한화오션서 작업자 1명 추락 고립…소방 구조 중"),
        ("민주노총 경남도본부, 2차 공공기관 이전 반대 성명", council_statement),
        ("민주당 경남도당, 공공기관 2차 이전 전면 재검토 촉구", council_statement),
        ("박완수 지사, 청와대 앞 '공공기관 이전 재검토' 촉구 1인 시위(종합) - 연합뉴스", council_statement),
        ("경남도의회 건설소방위, 남부내륙철도 조기 착공 촉구 결의안 의결", council_statement),
        (
            "경남도의회 교육위, 학교 급식 예산 삭감 규탄 결의안 의결",
            "경남도의회, 내년도 국비 예산 삭감 규탄 성명서 발표",
        ),
        (
            council_resolution,
            "경남도의회, 제2차 공공기관 지방이전 환영 성명서 발표",
        ),
        (
            "진주시의회, 공공기관 이전계획 규탄 결의안 의결",
            "양산시의회, 제2차 공공기관 지방이전 규탄 성명서 발표",
        ),
    ]
    for new_t, sent_t in distinct_pairs:
        assert not is_duplicate_of_sent_title(new_t, sent_t), (
            f"별개 사건 오삭제: {new_t!r} vs {sent_t!r}"
        )


def test_48시간_및_동일회차_중복제거에서_정의당_경남도당_성명은_타기관_기사에_삭제되지_않고_같은성명만_중복차단된다():
    """어제 타 기관의 'BNK 경남은행 합병 중단' 기사가 발송됐더라도 오늘 정의당 경남도당 성명은 보호되고, 같은 성명 재보도만 차단된다."""
    jp_bnk_title = '정의당 경남도당 "BNK, 경남은행 강제 합병 시도 중단하라"'
    jp_bnk_summary = (
        "정의당 경남도당은 성명을 내고 BNK금융지주의 경남은행 강제 합병 시도를 즉각 중단하라고 촉구했다."
    )

    # 1. 어제 시의회·도의회·노조 등 타 기관 기사가 이미 발송됐더라도 오늘 정의당 경남도당 성명은 48시간 중복으로 삭제되지 않는다
    other_sent_articles = [
        (
            "창원시의원 일동 경남은행 통합 논의 중단 촉구 집단행동",
            "창원시의원들이 BNK금융지주의 경남은행 통합 논의 중단을 촉구하며 집단행동에 나섰다.",
        ),
        (
            "경남도의회, BNK 경남은행 강제 합병 시도 중단 촉구 결의안",
            "경남도의회가 BNK의 경남은행 강제 합병 시도 중단을 촉구하는 결의안을 채택했다.",
        ),
        (
            '경남은행 노조 "BNK, 경남은행 강제 합병 시도 중단하라"',
            "경남은행 노동조합이 BNK금융지주의 경남은행 강제 합병 시도 중단을 촉구했다.",
        ),
    ]
    for sent_title, sent_summary in other_sent_articles:
        assert not is_duplicate_of_sent_title(
            jp_bnk_title,
            sent_title,
            summary=jp_bnk_summary,
            sent_ai_summary=sent_summary,
        ), f"타 기관 기발송 기사에 정의당 경남도당 성명이 오삭제됨: {sent_title!r}"
        assert not is_duplicate_of_sent_title(
            sent_title,
            jp_bnk_title,
            summary=sent_summary,
            sent_ai_summary=jp_bnk_summary,
        )

    jp_article = Article(
        title=jp_bnk_title,
        url="https://www.knnews.co.kr/news/jp-bnk",
        source="경남신문",
        summary=jp_bnk_summary,
    )
    kept = deduplicate_similar([jp_article], recent_articles=other_sent_articles)
    assert [a.url for a in kept] == [jp_article.url]

    # 2. 동일 회차에서 제목 유사도가 0.70 이상인 타 기관 기사와 함께 들어와도 서로 삭제되지 않는다
    council_same_title = Article(
        title='경남도의회 "BNK, 경남은행 강제 합병 시도 중단하라"',
        url="https://www.idomin.com/news/council-bnk",
        source="경남도민일보",
        summary="경남도의회가 BNK의 경남은행 강제 합병 시도 중단을 촉구했다. " * 4,
    )
    kept_same_batch = deduplicate_similar([council_same_title, jp_article])
    assert {a.url for a in kept_same_batch} == {council_same_title.url, jp_article.url}

    # 3. 반대로 어제 같은 정의당 경남도당 성명이 이미 발송된 뒤 오늘 같은 성명 재보도는 정상 중복 차단된다
    jp_bnk_repost = '정의당 경남도당 "BNK, 경남은행 강제 합병 시도 즉각 중단하라" - 경남도민일보'
    assert is_duplicate_of_sent_title(
        jp_bnk_repost,
        jp_bnk_title,
        summary=jp_bnk_summary,
        sent_ai_summary=jp_bnk_summary,
    )


def test_is_single_incident_article_distinguishes_real_accidents_from_metaphors_and_prevention():
    """단발 산업재해/사고 기사는 정확히 판별하고 비유적 추락·예방교육·일반 교섭/예산 기사는 제외한다."""
    from src.dedupe import is_single_incident_article

    incident_titles = [
        "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
        "거제 조선소 40대 노동자 추락해 숨져…작업 중단 - NEWS > 상세 | MBC경남",
        "한화오션 거제사업장서 원청 정규직 노동자 추락 사망…노사, 사고 원인 공방 - 해사신문",
        "은평구서 청소차에 밀린 30대, 앞차 적재장치에 끼여 숨져...노동부 중대재해 조사",
        "창원 공장서 중대재해 발생…작업자 1명 중상",
        "평택 위험물 보관 창고서 높이 20m 선반이 ‘쿵’ 노동자 2명 고립",
        "충남 예산 예당산단 화학공장 폭발 사고로 1명 사망",
    ]
    for title in incident_titles:
        assert is_single_incident_article(title) is True, f"단발 사고로 판별되어야 함: {title}"

    non_incident_titles = [
        "'134억 쓰고 9위 추락' 한화, 류지현 감독의 반등 해법은?",
        "‘안정’ 거제마저 ‘소멸우려’ 추락…5년마다 하락 폭 커졌다",
        "[속보] '김어준 여조'도 민주 지지율 '추락'",
        "경남도·경남경총, 경영인의 날 기념식…중대재해예방 유공 표창",
        "마산자유무역지역 기업협회, 산업재해·안전사고 예방교육 열어",
        "한화오션 거제조선소 원·하청 교섭 ‘제자리’…연말 연대 잇따라",
        "국회, 중대재해처벌법 개정안 법사위 상정 논의",
        "경남도의회, 2027년도 본예산안 본회의 통과",
    ]
    for title in non_incident_titles:
        assert is_single_incident_article(title) is False, f"단발 사고 오탐: {title}"


def test_incident_extended_dedupe_blocks_delayed_hanwha_resends_and_allows_major_milestones():
    """2026-12-25~29 실사례: 48시간이 지난 뒤에도 단발 사고 7일 기록으로 지연 재보도는 차단하고 새 국면 전환은 통과한다."""
    sent_7d_incidents = [
        (
            "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
            "성탄절인 12월 25일 경남 거제시 한화오션 거제사업장에서 40대 노동자가 고소차에서 추락해 숨졌다.",
        ),
        ("거제 조선소서 40대 노동자 추락해 숨져", ""),
        # 3일 전 일반 비사고 기사도 7일 목록에 섞여 있더라도 일반 기사에는 7일 확장을 적용하지 않는다
        (
            "경남도의회, 2027년도 본예산안 수정의결 통과",
            "경남도의회가 내년도 본예산안을 본회의에서 수정의결로 통과시켰다.",
        ),
    ]

    # 1. 48시간이 지난 뒤 들어온 지연 재보도 2건 (해사신문·MBC경남) → 7일 단발 사고 기록으로 차단
    delayed_haesa = Article(
        title="한화오션 거제사업장서 원청 정규직 노동자 추락 사망…노사, 사고 원인 공방 - 해사신문",
        url="https://example.com/haesa-1228",
        source="구글알리미-경남노동",
        summary="한화오션 거제사업장에서 원청 정규직 노동자가 추락해 숨진 사고를 두고 노사 공방이 이어지고 있다.",
    )
    delayed_mbc = Article(
        title="거제 조선소 40대 노동자 추락해 숨져…작업 중단 - NEWS > 상세 | MBC경남",
        url="https://example.com/mbc-1229",
        source="구글알리미-경남노동",
        summary="한화오션 거제조선소에서 블록 운반차량과 고소차가 충돌해 40대 노동자가 추락해 숨졌다.",
    )
    # 단순 촉구 성명(실제 집행 아님)도 중복 차단
    rhetoric_only = Article(
        title="민주노총, 거제 한화오션 추락사 특별감독·책임자 구속 촉구",
        url="https://example.com/rhetoric-1229",
        source="경남도민일보",
        summary="민주노총이 한화오션 추락사 특별감독과 책임자 구속을 촉구했다.",
    )

    # 2. 중대한 새 국면 전환 4건 (압수수색·특별감독·구속영장·기소) → 통과
    new_raid = Article(
        title="고용노동부, 40대 노동자 추락사 한화오션 거제사업장 압수수색",
        url="https://example.com/raid-1229",
        source="경남도민일보",
        summary="고용노동부가 한화오션 거제사업장 압수수색에 착수했다.",
    )
    new_supervision = Article(
        title="노동부, 한화오션 거제조선소 추락사 특별감독 착수",
        url="https://example.com/sup-1229",
        source="경향신문",
        summary="고용노동부가 한화오션 거제조선소에 대한 특별감독에 착수했다.",
    )
    new_warrant = Article(
        title="검찰, 한화오션 거제사업장 추락사 책임자 구속영장 청구",
        url="https://example.com/warrant-1230",
        source="한겨레",
        summary="검찰이 사고 책임자에 대해 구속영장을 청구했다.",
    )
    new_indict = Article(
        title="검찰, 한화오션 거제조선소 추락사 원청 임원 기소",
        url="https://example.com/indict-1231",
        source="한겨레",
        summary="검찰이 한화오션 원청 임원을 중대재해처벌법 위반 혐의로 기소했다.",
    )
    # 3. 다른 회사·다른 지역 별개 사고 + 일반 비사고 기사 → 통과
    other_company = Article(
        title="거제 삼성중공업 50대 작업자 추락사",
        url="https://example.com/samsung-1229",
        source="거제신문",
        summary="거제 삼성중공업에서 50대 작업자가 추락해 숨졌다.",
    )
    non_incident_budget = Article(
        title="경남도의회, 2027년도 본예산안 수정의결 통과",
        url="https://example.com/budget-1229",
        source="경남신문",
        summary="경남도의회가 내년도 본예산안을 통과시켰다.",
    )

    kept = deduplicate_similar(
        [
            delayed_haesa,
            delayed_mbc,
            rhetoric_only,
            new_raid,
            new_supervision,
            new_warrant,
            new_indict,
            other_company,
            non_incident_budget,
        ],
        recent_articles=[],
        recent_incident_articles=sent_7d_incidents,
    )
    assert [a.url for a in kept] == [
        new_raid.url,
        new_supervision.url,
        new_warrant.url,
        new_indict.url,
        other_company.url,
        non_incident_budget.url,
    ]

    # 4. 이미 같은 국면(특별감독·구속영장 발부)이 발송된 뒤의 중복·역방향 기사는 차단
    assert is_duplicate_of_sent_title(
        "노동부, 한화오션 거제조선소 추락사 특별감독 실시",
        "노동부, 한화오션 거제조선소 추락사 특별감독 착수",
    )
    assert is_duplicate_of_sent_title(
        "검찰, 한화오션 거제사업장 추락사 책임자 구속영장 청구",
        "법원, 한화오션 거제사업장 추락사 책임자 구속영장 발부",
    )
    # 반면 구속영장 청구 → 발부 정방향 전환은 통과
    assert not is_duplicate_of_sent_title(
        "법원, 한화오션 거제사업장 추락사 책임자 구속영장 발부",
        "검찰, 한화오션 거제사업장 추락사 책임자 구속영장 청구",
    )
