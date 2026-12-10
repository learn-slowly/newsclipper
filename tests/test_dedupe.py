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
