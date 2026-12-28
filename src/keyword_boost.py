"""
키워드 매칭 모듈

1. 사전 필터 (prefilter): 구글 알리미 등 비신뢰 소스 기사 중
   키워드가 하나도 없는 노이즈를 AI 분류 전에 걸러낸다.
2. 신뢰 매체 가산 (trusted boost): 기존 등록 매체 기사에 +1점.
3. 교차 매칭 가산 (cross boost): 지역명 × 카테고리 키워드 동시 매칭 시 +1점.
4. 의회 핵심 일정 가산 (council agenda boost, 2026-11-30): 제목에 도의회·시의회 + 예산·심사·조례·
   행정사무감사 같은 말이 함께 나오는 경남 기사에 +1점.
   ※ 3과 4가 둘 다 맞으면 더해서 주되, 합계는 council_agenda.max_total_boost(기본 +2)를 넘지 않는다.
     3끼리(지역명×주제어가 여러 개 맞아도)는 +1 한 번만이다.
5. 가산 제외 (boost exclude, 2026-11-30): 단체·기업의 기부·봉사·나눔·행사 성료 소식은
   제목에 정책·예산·노동 쟁점이 없으면 3·4의 가산을 주지 않는다.
"""

from functools import lru_cache
from pathlib import Path
import re

import yaml
from loguru import logger

from src.collect import (
    DEFAULT_GYEONGNAM_REGION_KEYWORDS,
    Article,
    _find_keyword_in_text,
    _strip_trailing_media_suffix,
    has_strong_gyeongnam_evidence,
    load_feeds,
    strip_navigation_region_menu,
)
from src.scrape import is_non_article_body_url


# ── 설정 파일 경로 ─────────────────────────────
KEYWORDS_PATH = Path(__file__).parent.parent / "config" / "keywords.yaml"

# 가산 후 최대 중요도
MAX_IMPORTANCE = 5

# ── 정의당 경남도당(및 경남 지역위원회) 성명·논평 최우선 보호 패턴 ──────────
_GN_JP_PROVINCE_PREFIXES: tuple[str, ...] = ("경상남도", "경남")
_GN_JP_LOCAL_REGIONS: tuple[str, ...] = (
    "창원", "진주", "김해", "거제", "양산", "통영", "밀양", "사천",
    "거창", "함안", "남해", "하동", "고성", "함양", "산청", "의령", "창녕", "합천",
    "마산", "진해", "물금", "웅상",
)
_GN_JP_CHAPTER_REGIONS: tuple[str, ...] = _GN_JP_PROVINCE_PREFIXES + _GN_JP_LOCAL_REGIONS
_GN_JP_OTHER_PROVINCE_NAMES: tuple[str, ...] = (
    "서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종",
    "경기", "강원", "충북", "충청북", "충남", "충청남",
    "전북", "전라북", "전남", "전라남", "경북", "경상북", "제주",
)
_GN_JP_CENTRAL_COMMITTEES: tuple[str, ...] = (
    "중앙위원회", "비상대책위원회", "비대위", "선거대책위원회", "선대위",
    "정책위원회", "정책위", "윤리위원회", "당기위원회", "예결위원회",
    "공천관리위원회", "공관위", "혁신위원회", "혁신위", "전국위원회",
)
_GN_JP_OTHER_PROVINCE_CHAPTER_RE = re.compile(
    r"(?:" + "|".join(_GN_JP_OTHER_PROVINCE_NAMES) + r")(?:특별자치|광역)?(?:시당|도당)"
)
_GN_JP_NAMED_CHAPTER_RE = re.compile(
    r"정의당[\s,]*(?P<chapter>[가-힣·ㆍ]{2,20}?(?:(?:특별자치|광역)?(?:시당|도당)|(?:시·군|시군|시|군|구|지역)?위원회|(?:시|군|구)위|(?<!시)위|당협))"
    r"(?=$|[\s,·ㆍ\"'‘’“”(\[:…\-]|은|는|이|가|의|도)"
)
_GN_JP_DIRECT_REGION_RE = re.compile(
    r"정의당[\s,]*(?:" + "|".join(_GN_JP_CHAPTER_REGIONS) + r")(?:시|군)?"
    r"(?=$|[\s,·ㆍ\"'‘’“”(\[:…\-]|은|는|이|가|의|도)"
)
_GN_JP_PREFIX_REGION_RE = re.compile(
    r"(?:경상남도|경남)\s+정의당(?=$|[\s,·ㆍ\"'‘’“”(\[:…\-]|은|는|이|가|의|도)"
)
_GN_JP_DIRECT_OTHER_PROVINCE_RE = re.compile(
    r"정의당[\s,]*(?:" + "|".join(_GN_JP_OTHER_PROVINCE_NAMES) + r")(?:특별자치|광역)?(?:시|도)?"
    r"(?=$|[\s,·ㆍ\"'‘’“”(\[:…\-]|은|는|이|가|의|도)"
)
_GN_JP_LEADING_TAG_RE = re.compile(r"^(?:(?:\[[^\]]+\]|【[^】]+】|〈[^〉]+〉|《[^》]+》)\s*)+")
_GN_JP_LEADING_QUOTE_RE = re.compile(
    r"^(?:[\"“][^\"”]+[\"”]|['‘][^'’]+['’])\s*(?:…|\.\.\.|···|[-–—,:|ㅣ｜])?\s*"
)
_GN_JP_QUOTE_RE = re.compile(r"[\"“'‘][^\"”'’]{2,}[\"”'’]")
_GN_JP_RIVAL_PARTIES: tuple[str, ...] = (
    "국민의힘", "국힘", "더불어민주당", "민주당", "민주도당", "민주 도당",
    "개혁신당", "조국혁신당", "진보당", "여야",
)
_GN_JP_ALL_OTHER_PARTIES: tuple[str, ...] = (*_GN_JP_RIVAL_PARTIES, "노동당", "녹색당")
_GN_JP_MULTI_PARTY_BEFORE_RE = re.compile(
    r"(?:" + "|".join(_GN_JP_RIVAL_PARTIES) + r")[^\"'‘’“”]{0,16}[·ㆍ,/]\s*(?:[^\"'‘’“”]{0,16}[·ㆍ,/]\s*)?정의당"
)
_GN_JP_MULTI_PARTY_AFTER_RE = re.compile(
    r"정의당\s*[·ㆍ,/]\s*(?:국민의힘|국힘|더불어민주당|민주당|개혁신당|조국혁신당|여야)"
)
_GN_JP_OTHER_SUBJECT_ACTORS: tuple[str, ...] = (
    *_GN_JP_ALL_OTHER_PARTIES,
    "도의회", "시의회", "군의회", "도의원", "시의원", "군의원", "국회의원", "의원",
    "도지사", "경남지사", "지사", "박완수", "시장", "군수", "구청장",
    "대통령", "장관", "교육감", "경남도청", "경상남도청", "창원시", "김해시", "진주시",
    "양산시", "거제시", "통영시", "밀양시", "사천시",
    "노조", "노동조합", "민주노총", "한국노총", "노동계", "시민단체", "환경단체",
    "BNK", "경남은행", "부산은행",
)
_GN_JP_PROVINCIAL_GOV_PREFIX_RE = re.compile(r"경(?:상)?남도(?!당)(?:청|,|는|가|의|\s+[^정의당])")
_GN_JP_PAST_OR_TARGET_RE = re.compile(
    r"정의당(?:[\s,]*(?:경상남도당|경남도당|[가-힣·ㆍ]{2,12}(?:시당|도당|(?:시|군|지역)?위원회)))?"
    r"\s*(?:"
    r"(?:과거|옛|이전|당시)\s*(?:논평|성명|입장|발언)"
    r"|(?:을|를|에|에게)\s*(?:비판|반박|규탄|소환|겨냥|직격|저격)"
    r"|의\s*(?:과거|옛|주장|논평|성명)(?:을|를|에)?\s*(?:비판|반박|규탄|소환)"
    r"|(?:이|은)\s*왜\s*무너"
    r")"
)
_GN_JP_STATEMENT_ACTION_KEYWORDS: tuple[str, ...] = (
    "성명", "논평", "입장", "기자회견", "회견", "촉구", "규탄", "반대",
    "비판", "철회", "중단", "요구", "반발", "부결", "폐기", "재검토",
    "백지화", "사퇴", "퇴진", "고발", "항의", "유감", "환영", "지지",
    "제안", "건의", "호소", "발표", "선언", "대응", "경고", "지적",
    "질타", "하라", "해야", "말라", "멈춰", "나서라", "책임져",
)
_GN_JP_YANGSAN_MASS_PROD_KEYWORDS: tuple[str, ...] = (
    "반도체", "배터리", "이차전지", "2차전지", "대량생산", "대량 생산",
    "양산 체제", "양산체제", "양산 라인", "양산라인", "양산 돌입", "양산 확대",
)
_GN_JP_SUMMARY_BYLINE_RE = re.compile(
    r"^(?:\[(?:앵커|리포트|기자|속보|단독|[^\]]{1,12})\]\s*|"
    r"\([^)]{1,25}=\s*[^)]{1,15}\)\s*[가-힣]{2,4}\s*기자\s*=\s*|"
    r"[가-힣]{2,4}\s*기자\s*=\s*)+"
)
_GN_JP_SUMMARY_BACKGROUND_RE = re.compile(r"(?:한편|앞서|지난|반면|이에\s*앞서|이와\s*관련해|중앙당)")
_GN_JP_SUMMARY_LEAD_CHARS = 120
_GN_JP_SUMMARY_ACTION_WINDOW_CHARS = 250

# 일반 교차 매칭 단독 가산 시 기본 중요도 상한 (3→4점 승격은 유지, 4→5점 과밀 방지)
DEFAULT_CROSS_BOOST_MAX_IMPORTANCE = 4

# 유튜브·SNS 주소 기사에서 교차 가산을 허용할 최소 본문 길이 (이 미만이면 짧은 미리보기 조각으로 보아 교차 가산·scope 승격 제외)
SHORT_SNS_CROSS_BOOST_MIN_LENGTH = 200

# 변형 사설·칼럼·기고·포토 말머리 기본 정규식 (keywords.yaml의 opinion_boost_cap.patterns 미지정 시 fallback)
# 대괄호([OO칼럼]), 겹괄호·꺾쇠(【기자칼럼】·《칼럼》), 대괄호 없는 제목 시작 말머리(현장칼럼-·OO칼럼:·기자수첩-·데스크칼럼- 등)를 모두 포괄한다.
DEFAULT_OPINION_TITLE_PATTERNS: tuple[str, ...] = (
    r"\[[^\]\n]{0,20}(?:칼럼|시론|사설|기고|기자\s*수첩|포토|포토뉴스|포토누스|발언대|기자의?\s*시각|데스크\s*(?:시각|시선)|5분\s*(?:자유)?\s*발언|오피니언|독자\s*투고)[^\]\n]{0,10}\]",
    r"^\s*(?:【[^】\n]{0,40}(?:칼럼|시론|사설|기고|기자\s*수첩|포토|발언대|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고)[^】\n]{0,40}】|《[^》\n]{0,25}(?:칼럼|시론|사설|기고|기자\s*수첩|포토|발언대|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고)[^》\n]{0,15}》|〈[^〉\n]{0,25}(?:칼럼|시론|사설|기고|기자\s*수첩|포토|발언대|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고)[^〉\n]{0,15}〉|<[^>\n]{0,25}(?:칼럼|시론|사설|기고|기자\s*수첩|포토|발언대|기자의?\s*시각|데스크\s*(?:시각|시선)|오피니언|독자\s*투고)[^>\n]{0,15}>)",
    r"^\s*(?:(?:[가-힣A-Za-z0-9]{1,8}\s?)?(?:칼럼|시론|사설|포토)|(?:독자|특별|외부|초대|초청|시민|전문가|현장|긴급|연속|명사|기획|열린|경남|지역)?\s*기고|기자\s*수첩|기자의?\s*시각|기자\s*발언대|데스크\s*(?:칼럼|시각|시선)|독자\s*투고|오피니언|5분\s*(?:자유)?\s*발언)\s*[-–—:：|ㅣ｜\]]",
    r"^\s*(?:[가-힣A-Za-z0-9]{1,8}(?:칼럼|시론)|(?:독자|특별|외부|초대|초청|시민|전문가|현장|긴급|연속|명사|기획)기고|기자\s*수첩|기자의?\s*시각|기자\s*발언대|데스크\s*(?:칼럼|시각|시선)|독자\s*투고|오피니언)\s+\S",
)


def load_keywords(path: Path = KEYWORDS_PATH) -> dict:
    """keywords.yaml 로드"""
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def find_cross_matches(text: str, regions: list[str], category_keywords: dict) -> list[dict]:
    """텍스트에서 지역명 × 카테고리 키워드 교차 매칭 검색

    Args:
        text: 검색 대상 텍스트 (제목 + 요약)
        regions: 지역명 리스트
        category_keywords: {"labor": ["노동", "파업", ...], ...}

    Returns:
        매칭 결과 리스트: [{"region": "창원", "category": "labor", "keyword": "파업"}, ...]
    """
    matched_regions = [r for r in regions if r in text]

    if not matched_regions:
        return []

    matches = []
    for category, keywords in category_keywords.items():
        for keyword in keywords:
            if keyword in text:
                for region in matched_regions:
                    matches.append({
                        "region": region,
                        "category": category,
                        "keyword": keyword,
                    })

    return matches


def find_council_agenda_match(text: str, council_config: dict) -> str | None:
    """도의회·시의회 핵심 일정(예산·심사·조례·행정사무감사 등) 기사인지 확인

    다른 지역 의회(경북도의회·경기도의회 등)는 먼저 지운 뒤에 찾는다.
    "경북도의회"에도 "도의회"라는 글자가 들어 있어서, 지우지 않으면 잘못 걸린다.

    Args:
        text: 검색 대상 텍스트 (제목 + 요약)
        council_config: keywords.yaml의 council_agenda 설정
            {"councils": [...], "agenda": [...], "exclude_councils": [...]}

    Returns:
        맞으면 "의회말+일정말" 형태의 설명 문자열, 아니면 None
    """
    for other in council_config.get("exclude_councils", []):
        text = text.replace(other, " ")

    council = next((c for c in council_config.get("councils", []) if c in text), None)
    if council is None:
        return None

    agenda = next((k for k in council_config.get("agenda", []) if k in text), None)
    if agenda is None:
        return None

    return f"{council}+{agenda}"


def is_boost_excluded(title: str, exclude_config: dict) -> bool:
    """가산을 주지 않을 기사(기부·봉사·나눔·행사·시상·교육·상업 홍보·일반 건강 칼럼)인지 확인

    제목만 본다 (요약에는 '나눔'·'후원' 같은 말이 곁가지로 섞이는 일이 많아서).
    - exclude_compounds(예: '성매매', '인신매매')는 먼저 지워 정상 사회·인권 기사를 보호한다.
    - 제목에 정책·예산·노동 쟁점 말(exception_keywords)이 함께 있으면 예외로 가산을 그대로 준다.
    - 단, strict_event_keywords(기념식·표창·예방교육·건강 상식 칼럼 등)가 걸린 경우에는
      strict_ignore_exceptions('산재'·'노동')만으로는 예외를 허용하지 않는다.

    Args:
        title: 기사 제목
        exclude_config: keywords.yaml의 boost_exclude 설정

    Returns:
        가산 제외 대상이면 True
    """
    normalized = title.lower()
    for compound in exclude_config.get("exclude_compounds", []):
        if compound:
            normalized = normalized.replace(compound.lower(), " ")

    matched_keywords = [
        kw for kw in exclude_config.get("keywords", [])
        if kw and kw.lower() in normalized
    ]
    if not matched_keywords:
        return False

    strict_events = {
        kw.lower() for kw in exclude_config.get("strict_event_keywords", []) if kw
    }
    is_strict_event = any(kw.lower() in strict_events for kw in matched_keywords)
    ignored_exceptions = (
        {
            kw.lower()
            for kw in exclude_config.get("strict_ignore_exceptions", [])
            if kw
        }
        if is_strict_event
        else set()
    )

    has_issue = any(
        kw.lower() in normalized
        for kw in exclude_config.get("exception_keywords", [])
        if kw and kw.lower() not in ignored_exceptions
    )
    return not has_issue


def is_opinion_title(title: str, opinion_config: dict) -> bool:
    """제목이 사설·칼럼·기고·포토 등 의견/포토 기사 말머리를 포함하는지 확인한다."""
    if not opinion_config:
        return False
    raw_title = (title or "").strip()
    normalized = raw_title.lower()
    if any(
        kw.lower() in normalized
        for kw in opinion_config.get("keywords", [])
        if kw
    ):
        return True
    patterns = opinion_config.get("patterns")
    if patterns is None:
        patterns = DEFAULT_OPINION_TITLE_PATTERNS
    return any(
        bool(pattern and re.search(pattern, raw_title, re.IGNORECASE))
        for pattern in patterns
    )


_GN_JP_EDITORIAL_OPINION_CONFIG: dict = {
    "keywords": [
        "[사설]", "사설]", "[칼럼]", "[기고]", "[시론]",
        "[천왕봉]", "[촉석루]", "[정정당담]", "[세상을 보며]",
        "[독자투고]", "[오피니언]", "[기자수첩]",
        "[포토뉴스]", "[포토누스]", "[오마이포토]", "[포토]",
    ],
    "patterns": list(DEFAULT_OPINION_TITLE_PATTERNS),
}


def _is_gyeongnam_chapter_name(chapter: str, context_text: str = "") -> bool:
    """조직명(예: 경남도당·거제시위원회·사천·남해·하동지역위원회)이 경남 조직인지 판정한다."""
    if chapter in _GN_JP_CENTRAL_COMMITTEES:
        return False
    if "강원" in context_text and "경남" not in context_text and "경상남도" not in context_text:
        return False
    return any(region in chapter for region in _GN_JP_CHAPTER_REGIONS)


def _find_explicit_gn_jp_subject_pos(text: str, context_text: str = "") -> int:
    """텍스트에서 '정의당 경남도당'·'정의당 경남'·'정의당 <경남시군>(위원회/시당)'의 첫 시작 위치를 반환한다 (없으면 -1)."""
    ctx = context_text or text
    if "강원" in ctx and "경남" not in ctx and "경상남도" not in ctx:
        return -1
    positions: list[int] = []
    for match in _GN_JP_NAMED_CHAPTER_RE.finditer(text):
        if _is_gyeongnam_chapter_name(match.group("chapter"), ctx):
            positions.append(match.start())
            break
    direct = _GN_JP_DIRECT_REGION_RE.search(text)
    if direct:
        positions.append(direct.start())
    prefixed = _GN_JP_PREFIX_REGION_RE.search(text)
    if prefixed:
        positions.append(prefixed.start())
    return min(positions) if positions else -1


def _has_explicit_gn_jp_subject(text: str, context_text: str = "") -> bool:
    """텍스트에 '정의당 경남도당'·'정의당 경남'·'정의당 <경남시군>(위원회/시당)'이 직접 주체로 있는지 확인한다."""
    return _find_explicit_gn_jp_subject_pos(text, context_text) != -1


def _has_only_other_jp_chapter(text: str, context_text: str = "") -> bool:
    """텍스트가 정의당 타 시도당·타 지역위·중앙당 단독(제주도당·강원도당·대전시당·서산태안위 등)을 지칭하고 경남 조직이 없는지 확인한다."""
    if _has_explicit_gn_jp_subject(text, context_text):
        return False
    if "중앙당" in text:
        return True
    if _GN_JP_OTHER_PROVINCE_CHAPTER_RE.search(text):
        return True
    if _GN_JP_DIRECT_OTHER_PROVINCE_RE.search(text):
        return True
    for match in _GN_JP_NAMED_CHAPTER_RE.finditer(text):
        chapter = match.group("chapter")
        if chapter not in _GN_JP_CENTRAL_COMMITTEES and not _is_gyeongnam_chapter_name(chapter, context_text or text):
            return True
    return False


def _has_title_gyeongnam_cue(clean_title: str, clean_summary: str = "") -> bool:
    """제목에 경남 지역(경남·경상남도·18개 시군 등) 현안 근거가 있는지 확인한다."""
    combined = f"{clean_title} {clean_summary}"
    matched_regions = [r for r in _GN_JP_CHAPTER_REGIONS if r in clean_title]
    if not matched_regions:
        return False
    # '고성'만 걸린 경우 강원 고성 기사 오판 차단
    if matched_regions == ["고성"] and "강원" in combined and "경남" not in combined and "경상남도" not in combined:
        return False
    # '양산'만 걸린 경우 대량생산(量産) 동음이의어 오판 차단
    if matched_regions == ["양산"] and any(kw in combined for kw in _GN_JP_YANGSAN_MASS_PROD_KEYWORDS):
        if not any(kw in combined for kw in ("양산시", "양산지역", "양산갑", "양산을", "경남")):
            return False
    return True


def _is_direct_jp_subject_in_title(subject_title: str) -> bool:
    """제목(앞 인용구 제거 후)에서 '정의당'이 타 정당·타 기관 뒤에 묻히지 않고 직접 주어로 등장하는지 판정한다."""
    jp_pos = subject_title.find("정의당")
    if jp_pos == -1:
        return False
    if _GN_JP_MULTI_PARTY_BEFORE_RE.search(subject_title):
        return False
    if _GN_JP_MULTI_PARTY_AFTER_RE.search(subject_title):
        return False
    if _GN_JP_PAST_OR_TARGET_RE.search(subject_title):
        return False

    prefix = subject_title[:jp_pos]
    if any(actor in prefix for actor in _GN_JP_OTHER_SUBJECT_ACTORS):
        return False
    if _GN_JP_PROVINCIAL_GOV_PREFIX_RE.search(prefix):
        return False
    # 여야 종합 기사(예: '여야 경남도당 ...') 차단
    if "여야" in prefix:
        return False
    return True


def _has_gn_jp_lead_in_summary(clean_summary: str) -> bool:
    """요약(본문) 첫머리에 정의당 경남도당(지역위)이 직접 성명·입장 주체로 등장하는지 확인한다."""
    if not clean_summary or "정의당" not in clean_summary:
        return False
    lead_body = _GN_JP_SUMMARY_BYLINE_RE.sub("", clean_summary).strip()
    lead = lead_body[:_GN_JP_SUMMARY_LEAD_CHARS]
    if not lead or "정의당" not in lead:
        return False
    if _has_only_other_jp_chapter(lead, clean_summary):
        return False
    gn_jp_pos = _find_explicit_gn_jp_subject_pos(lead, clean_summary)
    if gn_jp_pos == -1:
        return False

    prefix = lead[:gn_jp_pos]
    if _GN_JP_SUMMARY_BACKGROUND_RE.search(prefix):
        return False
    if any(actor in prefix for actor in _GN_JP_OTHER_SUBJECT_ACTORS):
        return False
    if _GN_JP_PROVINCIAL_GOV_PREFIX_RE.search(prefix):
        return False
    if _GN_JP_MULTI_PARTY_BEFORE_RE.search(lead) or _GN_JP_MULTI_PARTY_AFTER_RE.search(lead):
        return False
    if _GN_JP_PAST_OR_TARGET_RE.search(lead):
        return False
    return any(
        kw in lead_body[:_GN_JP_SUMMARY_ACTION_WINDOW_CHARS]
        for kw in _GN_JP_STATEMENT_ACTION_KEYWORDS
    )


def is_gyeongnam_justice_party_text(title: str, summary: str = "") -> bool:
    """제목·요약 기준으로 정의당 경남도당(및 경남 지역위원회)의 직접 성명·논평 보도인지 판정한다.

    판정 대상:
    1. 제목에 '정의당 경남도당'·'정의당 경남'·'정의당 <경남 18개 시·군>(위원회/시당)'이 직접 주체로 등장
    2. 제목에 '정의당'이 직접 주어로 등장하고, 경남 지역 현안 + 성명/논평/입장/기자회견/촉구/규탄/반대 등
       행동 표현(또는 직접 인용)이 함께 나오거나, 요약 첫머리에서 정의당 경남도당(지역위)이 직접 주체로 확인됨
    3. 제목이 순수 인용문 등으로 타 기관 주체가 없고, 요약 첫머리에서 정의당 경남도당(지역위)이
       직접 성명·논평 주체로 등장

    오판 방지:
    - 정의당 제주도당·강원도당·대전시당·서산태안위 등 타 시도당·타 지역위 기사는 절대 True를 반환하지 않는다.
    - 타 정당의 '정의당 과거 논평 소환', 여야 여러 정당 나열 종합 기사, 신문 사설·칼럼·포토뉴스,
      타 기관 기사의 요약에 배경으로 스쳐 언급된 기사는 제외한다.
    """
    raw_title = (title or "").strip()
    if not raw_title:
        return False
    if is_opinion_title(raw_title, _GN_JP_EDITORIAL_OPINION_CONFIG):
        return False

    clean_title = _strip_trailing_media_suffix(raw_title)
    clean_title = _GN_JP_LEADING_TAG_RE.sub("", clean_title).strip()
    clean_summary = strip_navigation_region_menu((summary or "").strip())

    if "정의당" not in clean_title and "정의당" not in clean_summary:
        return False

    # 제목에 타 시도당·타 지역위가 명시된 경우(경남 조직 동시 명시 제외) 즉시 제외
    if _has_only_other_jp_chapter(clean_title, f"{clean_title} {clean_summary}"):
        return False

    non_quoted_title = _GN_JP_LEADING_QUOTE_RE.sub("", clean_title).strip()
    subject_title = non_quoted_title or clean_title

    if "정의당" in clean_title:
        if not _is_direct_jp_subject_in_title(subject_title):
            return False
        # 1. 제목에 '정의당 경남도당' / '정의당 경남' / '정의당 <경남시군>위원회' 직접 명시
        if _has_explicit_gn_jp_subject(subject_title, f"{clean_title} {clean_summary}"):
            return True
        # 2. 제목에 '정의당'이 직접 주어로 나오고, 경남 지역 현안 + 성명/촉구/규탄/반대(또는 인용) 포함
        has_action_or_quote = (
            any(kw in clean_title for kw in _GN_JP_STATEMENT_ACTION_KEYWORDS)
            or bool(_GN_JP_QUOTE_RE.search(clean_title))
        )
        if _has_title_gyeongnam_cue(clean_title, clean_summary) and has_action_or_quote:
            return True
        # 3. 제목에는 '정의당'만 직접 주어로 나오지만 요약 첫머리에서 정의당 경남도당(지역위)이 확인되는 경우
        if has_action_or_quote and _has_gn_jp_lead_in_summary(clean_summary):
            return True
        return False

    # 제목에 '정의당'이 없는 경우: 제목(앞 인용구 제외)에 다른 기관·정당 주체가 없을 때만 요약 첫머리 직접 주체를 인정
    if non_quoted_title:
        if any(actor in non_quoted_title for actor in _GN_JP_OTHER_SUBJECT_ACTORS):
            return False
        if _GN_JP_PROVINCIAL_GOV_PREFIX_RE.search(non_quoted_title):
            return False
    return _has_gn_jp_lead_in_summary(clean_summary)


def is_gyeongnam_justice_party_article(article: Article) -> bool:
    """기사 객체가 정의당 경남도당(및 경남 지역위원회)의 직접 성명·논평 보도인지 판정한다."""
    return is_gyeongnam_justice_party_text(article.title or "", article.summary or "")


def promote_gyeongnam_justice_party_article(article: Article) -> bool:
    """정의당 경남도당(지역위) 성명·논평 보도를 5점·justice_party·gyeongnam(both 유지)으로 최우선 보호·승격한다.

    Returns:
        보호 대상에 해당해 승격·보장이 적용됐으면 True
    """
    if not is_gyeongnam_justice_party_article(article):
        return False

    old_imp = article.importance
    old_cat = article.category
    old_scope = article.scope

    article.importance = MAX_IMPORTANCE
    article.category = "justice_party"
    if article.scope != "both":
        article.scope = "gyeongnam"

    logger.debug(
        f"정의당 경남도당 최우선 보호: [{article.title[:40]}] "
        f"{old_cat}/{old_imp}점/{old_scope} → {article.category}/{article.importance}점/{article.scope}"
    )
    return True


def is_short_sns_article(
    article: Article,
    min_length: int = SHORT_SNS_CROSS_BOOST_MIN_LENGTH,
) -> bool:
    """본문이 짧은(기본 200자 미만) 유튜브·SNS 주소 기사인지 확인한다.

    구글 알리미 리다이렉트 주소(google.com/url?...)도 실제 주소를 꺼내 판별한다.
    """
    if not is_non_article_body_url(article.url):
        return False
    return len((article.summary or "").strip()) < min_length


@lru_cache(maxsize=1)
def _get_untrusted_gyeongnam_sources() -> frozenset[str]:
    """feeds.yaml에서 경남 전용 비신뢰 피드(scope=gyeongnam, trusted=false) 이름 집합을 1회 로드한다."""
    try:
        return frozenset(
            str(feed["name"])
            for feed in load_feeds()
            if feed.get("scope") == "gyeongnam" and feed.get("trusted", True) is False and feed.get("name")
        )
    except Exception as e:
        logger.warning(f"경남 비신뢰 피드 목록 로드 실패(빈 집합 사용): {e}")
        return frozenset()


def has_real_gyeongnam_evidence(
    title: str,
    summary: str,
    gn_region_kws: list[str] | tuple[str, ...] = DEFAULT_GYEONGNAM_REGION_KEYWORDS,
    other_region_kws: list[str] | tuple[str, ...] = (),
) -> bool:
    """제목 끝 매체명과 요약 속 사이트 지역 메뉴 조각을 걷어낸 뒤 실제 경남 근거가 있는지 판정한다."""
    title_clean = _strip_trailing_media_suffix((title or "").strip())
    summary_clean = strip_navigation_region_menu((summary or "").strip())
    combined = f"{title_clean} {summary_clean}".strip()
    if not combined:
        return False
    if other_region_kws and _find_keyword_in_text(combined, other_region_kws):
        return has_strong_gyeongnam_evidence(combined, gn_region_kws)
    return _find_keyword_in_text(combined, gn_region_kws) is not None


def is_other_region_title_without_gyeongnam(
    title: str,
    other_region_kws: list[str],
    gn_region_kws: list[str] | tuple[str, ...] = DEFAULT_GYEONGNAM_REGION_KEYWORDS,
) -> bool:
    """제목에 타 시도 지자체명이 명시돼 있고 확실한 경남 근거가 없는지 확인한다.

    예: '오산시, 양산1초 통학로 안전점검'은 타 시도명('오산시')이 명시돼 있고
    '양산1초'의 '양산'은 동명이인 지명이므로 True를 반환한다.
    '오산시·양산시 정책 교류'나 '경기도·경남도 공동 건의'는 확실한 경남 근거가 있어 False.
    """
    if not title or not other_region_kws:
        return False
    title_for_region = _strip_trailing_media_suffix(title.strip())
    if not _find_keyword_in_text(title_for_region, other_region_kws):
        return False
    return not has_strong_gyeongnam_evidence(title_for_region, gn_region_kws)


def prefilter_articles(
    articles: list[Article],
    trusted_sources: set[str],
    keywords_path: Path = KEYWORDS_PATH,
) -> tuple[list[Article], int]:
    """비신뢰 소스 기사 중 키워드가 없는 노이즈를 사전 필터링

    신뢰 매체(feeds.yaml에 등록된 기존 매체) 기사는 무조건 통과.
    구글 알리미 등 비신뢰 소스 기사는 제목+요약에 키워드가 하나라도 있어야 통과.

    Args:
        articles: 전체 기사 리스트
        trusted_sources: 신뢰 매체 이름 집합 (예: {"경남도민일보", "한겨레", ...})
        keywords_path: keywords.yaml 경로

    Returns:
        (필터 통과 기사 리스트, 필터링된 건수)
    """
    config = load_keywords(keywords_path)
    prefilter_kw = config.get("prefilter_keywords", [])

    if not prefilter_kw:
        logger.warning("사전 필터 키워드가 없어서 필터링을 건너뜁니다")
        return articles, 0

    passed = []
    filtered_count = 0

    for article in articles:
        # 신뢰 매체는 무조건 통과
        if article.source in trusted_sources:
            passed.append(article)
            continue

        # 비신뢰 소스: 키워드 매칭 검사
        text = f"{article.title} {article.summary}"
        if any(kw in text for kw in prefilter_kw):
            passed.append(article)
        else:
            filtered_count += 1
            logger.debug(f"사전 필터 제거: [{article.source}] {article.title[:40]}")

    logger.info(
        f"사전 필터: {len(articles)}건 → {len(passed)}건 통과 "
        f"({filtered_count}건 노이즈 제거)"
    )
    return passed, filtered_count


def apply_trusted_boost(
    articles: list[Article],
    trusted_sources: set[str],
    keywords_path: Path = KEYWORDS_PATH,
) -> list[Article]:
    """신뢰 매체 기사에 가산점 적용

    Args:
        articles: 분류 완료된 기사 리스트
        trusted_sources: 신뢰 매체 이름 집합
        keywords_path: keywords.yaml 경로

    Returns:
        가산 적용된 기사 리스트
    """
    config = load_keywords(keywords_path)
    boost = config.get("trusted_boost", 1)

    boosted_count = 0
    for article in articles:
        if article.source in trusted_sources:
            old = article.importance
            article.importance = min(article.importance + boost, MAX_IMPORTANCE)
            if article.importance > old:
                boosted_count += 1

    logger.info(f"신뢰 매체 가산: {boosted_count}건에 +{boost}점 적용")
    return articles


def calc_keyword_boost(
    cross_matched: bool,
    council_matched: bool,
    cross_boost: int,
    council_boost: int,
    max_total: int,
) -> int:
    """교차 매칭·의회 일정 가산을 합친 점수 (합계 상한 적용)

    예) 기본 설정(교차 1, 의회 1, 상한 2): 교차만 → 1, 의회만 → 1, 둘 다 → 2
        상한을 1로 바꾸면: 둘 다 맞아도 → 1
    """
    total = (cross_boost if cross_matched else 0) + (council_boost if council_matched else 0)
    return min(total, max_total)


def apply_keyword_boost(articles: list[Article], keywords_path: Path = KEYWORDS_PATH) -> list[Article]:
    """기사 리스트에 키워드 가산 적용 (교차 매칭 또는 의회 핵심 일정)

    AI 분류(classify) 이후에 호출한다.
    - 교차 매칭: 지역명 + 카테고리 키워드가 동시에 나오면
    - 의회 핵심 일정: 경남 기사(scope가 gyeongnam·both) 제목에 도의회·시의회 + 예산·심사 등이 나오면
    교차 매칭은 +boost_score(여러 개 맞아도 한 번), 의회 일정은 +council_agenda.boost.
    둘 다 맞으면 더하되 합계는 council_agenda.max_total_boost를 넘지 않는다.
    단, 기부·봉사·나눔·행사 성료 소식(boost_exclude)은 가산하지 않는다.

    Args:
        articles: 분류 완료된 기사 리스트
        keywords_path: keywords.yaml 경로

    Returns:
        가산 적용된 기사 리스트 (원본 수정)
    """
    config = load_keywords(keywords_path)
    regions = config.get("regions", [])
    category_keywords = config.get("categories", {})
    council_config = config.get("council_agenda", {})
    exclude_config = config.get("boost_exclude", {})
    opinion_config = config.get("opinion_boost_cap", {})
    collect_exclude = config.get("collect_exclude", {}) or {}
    other_region_kws = collect_exclude.get("other_region_exclude_keywords") or []
    gn_region_kws = (
        collect_exclude.get("gyeongnam_region_keywords")
        or DEFAULT_GYEONGNAM_REGION_KEYWORDS
    )
    boost = config.get("boost_score", 1)
    cross_max = min(
        MAX_IMPORTANCE,
        int(config.get("cross_boost_max_importance", DEFAULT_CROSS_BOOST_MAX_IMPORTANCE)),
    )
    council_boost = council_config.get("boost", boost)
    max_total = council_config.get("max_total_boost", boost)
    opinion_max = min(
        MAX_IMPORTANCE,
        int(opinion_config.get("max_importance", MAX_IMPORTANCE)),
    ) if opinion_config else MAX_IMPORTANCE

    untrusted_gn_sources = _get_untrusted_gyeongnam_sources()
    boosted_count = 0
    excluded_count = 0
    opinion_capped_count = 0
    gn_jp_protected_count = 0

    for article in articles:
        # 0. 정의당 경남도당(및 경남 지역위) 성명·논평 보도는 AI 분류 결과와 무관하게
        #    5점·justice_party·gyeongnam(기존 both 유지)으로 최우선 보호·승격한다.
        if promote_gyeongnam_justice_party_article(article):
            gn_jp_protected_count += 1
            continue

        is_opinion = is_opinion_title(article.title, opinion_config)
        is_other_region = is_other_region_title_without_gyeongnam(
            article.title, other_region_kws, gn_region_kws
        )
        title_clean = _strip_trailing_media_suffix((article.title or "").strip())
        summary_clean = strip_navigation_region_menu((article.summary or "").strip())
        is_untrusted_gn = article.source in untrusted_gn_sources
        lacks_gn_evidence_in_untrusted_gn = is_untrusted_gn and not has_real_gyeongnam_evidence(
            article.title, article.summary or "", gn_region_kws, other_region_kws
        )
        skip_cross_boost = (
            article.category == "other"
            or is_short_sns_article(article)
            or is_other_region
            or lacks_gn_evidence_in_untrusted_gn
        )

        # 제목(끝 매체명 제거) + 요약(사이트 상단 지역 메뉴 조각 제거)을 합쳐서 검색
        # AI가 other로 분류했거나, 본문이 짧은(200자 미만) 유튜브·SNS 주소 기사거나,
        # 제목에 타 시도 지자체명이 명시되고 확실한 경남 근거가 없는 기사,
        # 경남 전용 비신뢰 알리미인데 제목·정리된 미리보기에 실제 경남 근거가 전혀 없는 기사는
        # 지역×주제어 교차 가산(+1)과 scope both 승격을 적용하지 않는다.
        matches = []
        if not skip_cross_boost:
            text = f"{title_clean} {summary_clean}".strip()
            matches = find_cross_matches(text, regions, category_keywords)

        # 의회 핵심 일정은 경남 기사로 판정된 것만, 제목에서만 찾는다
        # (요약까지 보면 의회가 곁가지로 언급된 기사까지 걸린다)
        council_match = None
        if (
            not is_other_region
            and not lacks_gn_evidence_in_untrusted_gn
            and article.scope in ("gyeongnam", "both")
        ):
            council_match = find_council_agenda_match(article.title, council_config)

        if matches or council_match is not None:
            if is_boost_excluded(article.title, exclude_config):
                excluded_count += 1
                logger.debug(
                    f"가산 제외 (기부·봉사·행사·의전·포토뉴스·건강칼럼 등): [{article.title[:30]}]"
                )
            else:
                total = calc_keyword_boost(
                    bool(matches), council_match is not None, boost, council_boost, max_total
                )
                old_importance = article.importance
                # 일반 교차 매칭만 해당할 때는 cross_boost_max_importance(기본 4점)까지만 올리고,
                # AI가 이미 5점을 준 기사는 낮추지 않는다. 5점 승격은 의회 핵심 일정 가산에만 허용한다.
                boost_cap = (
                    MAX_IMPORTANCE
                    if council_match is not None
                    else max(old_importance, cross_max)
                )
                cap = min(boost_cap, opinion_max) if is_opinion else boost_cap
                article.importance = min(old_importance + total, cap)

                # scope도 지역 매칭이면 gyeongnam 또는 both로 조정
                if matches and article.scope == "national":
                    article.scope = "both"

                if article.importance > old_importance:
                    boosted_count += 1
                elif is_opinion and article.importance < old_importance:
                    opinion_capped_count += 1

                reasons = [f"{m['region']}+{m['keyword']}" for m in matches[:3]]
                if council_match:
                    reasons.append(f"의회일정:{council_match}")
                if is_opinion and old_importance + total > cap:
                    reasons.append(f"사설·칼럼·포토 상한:{cap}점")
                elif council_match is None and old_importance + total > cap:
                    reasons.append(f"교차매칭 상한:{cross_max}점")
                logger.debug(
                    f"가산 적용: [{article.title[:30]}] "
                    f"{old_importance}→{article.importance}점 ({', '.join(reasons)})"
                )

        # 키워드 가산·제외 여부와 무관하게 의견/포토 기사는 상한(기본 4점)을 강제한다 (AI가 이미 5점 부여한 경우 포함)
        if is_opinion and article.importance > opinion_max:
            old_importance = article.importance
            article.importance = min(article.importance, opinion_max)
            opinion_capped_count += 1
            logger.debug(
                f"사설·칼럼·포토 상한 강제: [{article.title[:30]}] "
                f"{old_importance}→{article.importance}점 (상한 {opinion_max}점)"
            )

    logger.info(
        f"키워드 가산: {boosted_count}/{len(articles)}건에 적용 "
        f"(정의당 경남도당 최우선 보호 {gn_jp_protected_count}건, "
        f"기부·봉사·행사 소식 {excluded_count}건은 가산 제외, "
        f"의견·포토 상한 조정 {opinion_capped_count}건)"
    )
    return articles
