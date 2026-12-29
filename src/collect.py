"""
RSS 뉴스 수집 모듈

config/feeds.yaml에 정의된 RSS 피드에서 최근 24시간 내 뉴스를 수집한다.
"""

import base64
import hashlib
import html
import json
import re
import ssl
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, quote, unquote, urlparse

import feedparser
import httpx
import yaml
from loguru import logger


@lru_cache(maxsize=1)
def _legacy_ssl_context() -> ssl.SSLContext:
    """구형 서버용 SSL 컨텍스트 (보안 레벨 1)

    민중의소리(vop.co.kr)처럼 낡은 1024비트 DH 키를 쓰는 서버는
    최신 OpenSSL이 'DH_KEY_TOO_SMALL' 오류로 연결을 거부한다.
    보안 레벨을 1로 낮춰 이 서버에 한해 연결을 허용한다.
    (feeds.yaml에서 legacy_ssl: true 로 지정한 피드에만 사용)
    """
    ctx = ssl.create_default_context()
    ctx.set_ciphers("DEFAULT@SECLEVEL=1")
    return ctx


# 중간 인증서를 빠뜨리고 보내는 서버 → 저장소에 넣어둔 중간 인증서 파일
# (인증서 검사를 끄는 게 아니라, 빠진 연결 고리 하나만 채워서 정상 검증한다)
CERTS_DIR = Path(__file__).parent.parent / "config" / "certs"
EXTRA_INTERMEDIATE_CERTS: dict[str, str] = {
    # 경남도민일보: 2026-11-20부터 Sectigo 중간 인증서를 빠뜨림
    "idomin.com": "sectigo_public_server_authentication_ca_dv_r36.pem",
    # KNN: 2026-12-26부터 GlobalSign 중간 인증서를 빠뜨림
    "knn.co.kr": "globalsign_gcc_r46_ov_tls_ca_2025.pem",
}


def _extra_cert_file_for(url: str) -> Optional[str]:
    """이 주소가 중간 인증서 보완이 필요한 사이트면 인증서 파일 이름을, 아니면 None

    'idomin.com' 은 idomin.com 과 www.idomin.com 같은 하위 주소만 맞고,
    'fakeidomin.com' 처럼 이름만 비슷한 다른 사이트는 맞지 않는다.
    """
    host = (urlparse(url).hostname or "").lower()
    for domain, cert_file in EXTRA_INTERMEDIATE_CERTS.items():
        if host == domain or host.endswith("." + domain):
            return cert_file
    return None


@lru_cache(maxsize=4)
def _ssl_context_with_intermediate(cert_file: str) -> ssl.SSLContext:
    """기본 신뢰 목록 + 저장소의 중간 인증서 1개로 검증하는 SSL 컨텍스트

    기본 신뢰 목록은 httpx가 평소 쓰는 것과 같다.
    인증서 검사·주소 이름 확인은 그대로 켜져 있다.
    """
    ctx = httpx.create_ssl_context()
    ctx.load_verify_locations(cafile=str(CERTS_DIR / cert_file))
    return ctx


@dataclass
class Article:
    """뉴스 기사 데이터 모델"""

    # 필수
    title: str
    url: str
    source: str  # 언론사 이름

    # RSS에서 가져오는 정보
    summary: str = ""  # RSS 요약문
    published_at: Optional[datetime] = None
    # 원문 HTML·본문에서 확인된 실제 작성일 (재색인된 수년 전 옛날 기사 차단용)
    origin_published_at: Optional[datetime] = None
    collected_at: datetime = field(default_factory=datetime.now)

    # URL 해시 (중복 체크용)
    url_hash: str = ""

    # 분류 결과 (classify.py에서 채움)
    category: str = ""
    importance: int = 0
    scope: str = ""
    response_needed: str = "none"  # high, medium, none (classify.py에서 채움)

    # 요약 결과 (summarize.py에서 채움)
    ai_summary: str = ""
    ai_comment: str = ""

    # 본문 미확인 플래그 (classify/summarize에서 세팅)
    low_content: bool = False

    # 본문 가져오기 (RSS 매체용, feeds.yaml의 fetch_body 스위치)
    # fetch_body: 소개글이 비면 기사 본문 앞부분을 가져와도 되는 매체인지
    # body_fetched: summary가 RSS 소개글이 아니라 가져온 본문인지.
    #   True면 저작권을 고려해 DB(seen.db)에 summary를 남기지 않는다 (분류·요약에만 씀).
    fetch_body: bool = False
    body_fetched: bool = False

    # 분류 성공 여부 (classify.py에서 세팅)
    # AI 분류가 실제로 성공하면 True, API/파싱 오류로 기본값 처리되면 False.
    # 수집 단계 seen 기록 시 성공한 기사만 기록해 장애 기사 복구를 가능하게 한다.
    classified_ok: bool = False

    # 이슈 경과 추적 (issue_tracker.py에서 채움)
    # 예: "📋 3일째 진행 중 (이번 주 12건)"
    ongoing_context: str = ""

    def __post_init__(self):
        """URL 해시 자동 생성 (구글 알리미 중계 주소는 실제 기사 주소 기준으로 정규화)"""
        if not self.url_hash and self.url:
            self.url_hash = compute_url_hash(self.url)


# ── 설정 파일 경로 ─────────────────────────
FEEDS_PATH = Path(__file__).parent.parent / "config" / "feeds.yaml"
KEYWORDS_PATH = Path(__file__).parent.parent / "config" / "keywords.yaml"

# RSS 요약문 저장 최대 길이 (저작권 준수: 원문 전체 복사 금지, 앞부분 요약만 유지)
RSS_SUMMARY_MAX_LENGTH = 500

# RSS 피드 요청 재시도 설정 (일시적 429·5xx·네트워크/타임아웃 오류 시 1회 재시도)
FEED_FETCH_MAX_RETRIES = 1
FEED_FETCH_RETRY_DELAY = 1.5
RETRYABLE_HTTP_STATUS_CODES: frozenset[int] = frozenset({429})
_RETRYABLE_REQUEST_ERRORS = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)

# 영상 보도 도메인 (유튜브 등 — 설명란 정리·본문 없음 안내 문구·우선순위 판정에 공용 사용)
VIDEO_URL_DOMAINS: tuple[str, ...] = (
    "youtube.com",
    "youtu.be",
)

# 유튜브 설명란에서 제거할 구독·홈페이지·저작권·제작진 안내 패턴
_YOUTUBE_BOILERPLATE_PREFIXES: tuple[str, ...] = ("☞", "▶", "▷", "●", "■")
_YOUTUBE_BOILERPLATE_MARKERS: tuple[str, ...] = (
    "copyright ⓒ",
    "copyright ©",
    "all rights reserved",
    "무단 전재",
    "재배포",
    "구독하기",
    "제보하기",
    "홈페이지 :",
    "홈페이지:",
    "공식 유튜브",
    "공식 페이스북",
    "촬영기자:",
    "영상편집:",
    "그래픽:",
    "촬영:",
)
_YOUTUBE_URL_ONLY_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
_ZERO_WIDTH_RE = re.compile(r"[\u200b\ufeff]+")

# ── 구글 뉴스 중계 주소 해석 설정 ──────────────────────
GOOGLE_NEWS_HOST = "news.google.com"
GOOGLE_NEWS_BATCHEXECUTE_URL = (
    "https://news.google.com/_/DotsSplashUi/data/batchexecute"
)
GOOGLE_NEWS_RESOLVE_TIMEOUT = 15
GOOGLE_NEWS_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)
GOOGLE_NEWS_LEGACY_PREFIX = b"\x08\x13\x22"
GOOGLE_NEWS_LEGACY_SUFFIX = b"\xd2\x01\x00"
GOOGLE_NEWS_SG_RE = re.compile(r'data-n-a-sg="([^"]+)"')
GOOGLE_NEWS_TS_RE = re.compile(r'data-n-a-ts="([^"]+)"')


def is_google_news_article_url(url: str) -> bool:
    """구글 뉴스 중계 기사 주소(news.google.com/rss/articles/... 등)인지 확인한다."""
    if not url:
        return False
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host != GOOGLE_NEWS_HOST:
        return False
    parts = [p for p in parsed.path.split("/") if p]
    return len(parts) >= 2 and parts[-2] in ("articles", "read") and bool(parts[-1])


def _extract_google_news_token(url: str) -> Optional[str]:
    """구글 뉴스 중계 주소에서 인코딩된 기사 토큰을 꺼낸다."""
    if not is_google_news_article_url(url):
        return None
    parts = [p for p in urlparse(url).path.split("/") if p]
    return parts[-1]


def _decode_google_news_legacy_url(token: str) -> Optional[str]:
    """구형 구글 뉴스 base64(protobuf) 토큰에서 원문 URL을 네트워크 호출 없이 복원한다.

    최신 토큰(AU_yqL... 형태)은 원문 URL이 직접 들어 있지 않으므로 None을 돌려준다.
    """
    if not token:
        return None
    padded = token + "=" * (-len(token) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded)
    except Exception:
        return None

    if raw.startswith(GOOGLE_NEWS_LEGACY_PREFIX):
        raw = raw[len(GOOGLE_NEWS_LEGACY_PREFIX):]
    if raw.endswith(GOOGLE_NEWS_LEGACY_SUFFIX):
        raw = raw[: -len(GOOGLE_NEWS_LEGACY_SUFFIX)]
    if len(raw) < 2:
        return None

    # protobuf 길이(varint) 읽기: 128 미만이면 1바이트, 이상이면 2바이트
    first = raw[0]
    if first >= 0x80:
        if len(raw) < 3:
            return None
        length = (first & 0x7F) | ((raw[1] & 0x7F) << 7)
        payload = raw[2 : 2 + length]
    else:
        payload = raw[1 : 1 + first]

    try:
        decoded = payload.decode("utf-8")
    except UnicodeDecodeError:
        return None

    if not decoded.startswith(("http://", "https://")):
        return None
    host = (urlparse(decoded).hostname or "").lower()
    if host == GOOGLE_NEWS_HOST:
        return None
    return decoded


def _parse_batchexecute_url(body_text: str) -> Optional[str]:
    """구글 뉴스 batchexecute 응답에서 실제 원문 기사 URL(garturlres)을 꺼낸다."""
    if not body_text:
        return None
    for line in body_text.splitlines():
        if "garturlres" not in line:
            continue
        try:
            outer = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(outer, list):
            continue
        for entry in outer:
            if not (isinstance(entry, list) and len(entry) >= 3 and isinstance(entry[2], str)):
                continue
            try:
                inner = json.loads(entry[2])
            except json.JSONDecodeError:
                continue
            if (
                isinstance(inner, list)
                and len(inner) >= 2
                and inner[0] == "garturlres"
                and isinstance(inner[1], str)
                and inner[1].startswith(("http://", "https://"))
            ):
                host = (urlparse(inner[1]).hostname or "").lower()
                if host and host != GOOGLE_NEWS_HOST:
                    return inner[1]
    return None


def resolve_google_news_url(
    url: str,
    client: Optional[httpx.Client] = None,
) -> Optional[str]:
    """구글 뉴스 중계 주소에서 실제 언론사 원문 URL을 해석한다.

    1. 구형 base64 토큰이면 네트워크 호출 없이 즉시 복원한다.
    2. 최신 토큰(AU_yqL...)이면 구글 뉴스 페이지에서 서명(sg)·시각(ts)을 읽어
       batchexecute(Fbv4je) 요청으로 원문 URL을 받아온다.
    3. 어떤 단계에서든 실패하면 예외를 던지지 않고 None을 반환한다.
    """
    token = _extract_google_news_token(url)
    if not token:
        return None

    legacy = _decode_google_news_legacy_url(token)
    if legacy:
        return legacy

    headers = {"User-Agent": GOOGLE_NEWS_BROWSER_UA}
    own_client: Optional[httpx.Client] = None
    http = client
    try:
        if http is None:
            own_client = httpx.Client(
                headers=headers,
                follow_redirects=True,
                timeout=GOOGLE_NEWS_RESOLVE_TIMEOUT,
            )
            http = own_client

        # 서명(data-n-a-sg)·타임스탬프(data-n-a-ts) 확보 (/rss/articles 우선, 없으면 /articles)
        sg: Optional[str] = None
        ts: Optional[str] = None
        for page_url in (
            f"https://{GOOGLE_NEWS_HOST}/rss/articles/{token}",
            f"https://{GOOGLE_NEWS_HOST}/articles/{token}",
        ):
            resp = http.get(
                page_url,
                headers=headers,
                timeout=GOOGLE_NEWS_RESOLVE_TIMEOUT,
            )
            if not resp.is_success:
                continue

            # 서버가 바로 원문 언론사로 리다이렉트해 준 경우 그대로 사용
            final_url = str(resp.url)
            final_host = (urlparse(final_url).hostname or "").lower()
            if (
                final_url.startswith(("http://", "https://"))
                and final_host
                and final_host != GOOGLE_NEWS_HOST
                and not final_host.endswith(".google.com")
            ):
                return final_url

            sg_match = GOOGLE_NEWS_SG_RE.search(resp.text)
            ts_match = GOOGLE_NEWS_TS_RE.search(resp.text)
            if sg_match and ts_match:
                sg = sg_match.group(1)
                ts = ts_match.group(1)
                break

        if not (sg and ts):
            return None

        ts_value: int | str = int(ts) if ts.isdigit() else ts
        inner_req = json.dumps(
            [
                "garturlreq",
                [
                    [
                        "X",
                        "X",
                        ["X", "X"],
                        None,
                        None,
                        1,
                        1,
                        "KR:ko",
                        None,
                        1,
                        None,
                        None,
                        None,
                        None,
                        None,
                        0,
                        1,
                    ],
                    "X",
                    "X",
                    1,
                    [1, 1, 1],
                    1,
                    1,
                    None,
                    0,
                    0,
                    None,
                    0,
                ],
                token,
                ts_value,
                sg,
            ],
            separators=(",", ":"),
        )
        outer_req = json.dumps(
            [[["Fbv4je", inner_req, None, "generic"]]],
            separators=(",", ":"),
        )
        post_resp = http.post(
            GOOGLE_NEWS_BATCHEXECUTE_URL,
            headers={
                **headers,
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            },
            content="f.req=" + quote(outer_req),
            timeout=GOOGLE_NEWS_RESOLVE_TIMEOUT,
        )
        if not post_resp.is_success:
            return None
        return _parse_batchexecute_url(post_resp.text)
    except Exception as e:
        logger.warning(f"[구글뉴스] 원문 주소 해석 중 오류(무시하고 계속): {e}")
        return None
    finally:
        if own_client is not None:
            own_client.close()


def load_collect_exclude_rules(keywords_path: Optional[Path] = None) -> dict:
    """keywords.yaml에서 비신뢰 수집처 제외 규칙(collect_exclude) 로드

    파일이나 항목이 없으면 빈 딕셔너리를 돌려준다.
    """
    path = keywords_path or KEYWORDS_PATH
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    rules = config.get("collect_exclude")
    return rules if isinstance(rules, dict) else {}


def _is_google_redirect_url(url: str) -> bool:
    """구글 알리미 등의 리다이렉트 주소(google.com/url?...)인지 확인"""
    if not url:
        return False
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return (host == "google.com" or host.endswith(".google.com")) and parsed.path == "/url"


def extract_real_url(url: str) -> str:
    """구글 리다이렉트 주소(google.com/url?url=...)에서 실제 기사 주소를 꺼낸다.

    구글 리다이렉트 주소가 아니면 원래 주소를 그대로 돌려준다.
    """
    if not _is_google_redirect_url(url):
        return url

    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    targets = qs.get("url") or qs.get("q")
    if not targets:
        return url

    target = targets[0].strip()
    # 이중 인코딩(https%3A%2F%2F...)된 경우 한 번 더 디코딩
    if not target.startswith(("http://", "https://")):
        decoded = unquote(target)
        if decoded.startswith(("http://", "https://")):
            target = decoded
    return target


def normalize_url_for_hash(url: str) -> str:
    """중복 해시 생성용 URL 정규화.

    구글 알리미 중계 주소(google.com/url?...)면 실제 기사 주소를 꺼낸 뒤
    앞뒤 공백을 정리해 원매체 주소와 같은 해시가 나오도록 한다.
    일반 언론사 주소는 기존 seen.db 해시 호환을 위해 원형을 유지한다.
    """
    return extract_real_url(url).strip()


def compute_url_hash(url: str) -> str:
    """정규화된 실제 기사 주소 기준 SHA-256 해시를 반환한다."""
    canonical = normalize_url_for_hash(url)
    return hashlib.sha256(canonical.encode()).hexdigest()


def deduplicate_by_url_hash(articles: list[Article]) -> list[Article]:
    """URL 해시 기준으로 같은 기사를 한 건만 남긴다.

    원매체 직접 주소와 구글 알리미 중계 주소가 같은 회차에 함께 수집되면
    원매체 직접 기사(요약문·신뢰도 보존)를 우선 유지한다.
    """
    index_by_key: dict[str, int] = {}
    unique: list[Article] = []

    for article in articles:
        key = article.url_hash or article.url
        if key not in index_by_key:
            index_by_key[key] = len(unique)
            unique.append(article)
        else:
            existing_idx = index_by_key[key]
            existing = unique[existing_idx]
            if _is_google_redirect_url(existing.url) and not _is_google_redirect_url(article.url):
                unique[existing_idx] = article

    return unique


# 경남 전용 비신뢰 피드 타 시도 필터링 기본 보호 지역명 (keywords.yaml 미지정 시 fallback)
DEFAULT_GYEONGNAM_REGION_KEYWORDS: tuple[str, ...] = (
    "경남", "경상남도", "부울경",
    "창원", "마산", "진해", "진주", "통영", "사천", "김해", "밀양", "거제", "양산",
    "물금", "웅상", "덕계", "평산", "서창", "사송",
    "의령", "함안", "창녕", "고성", "남해", "하동", "산청", "함양", "거창", "합천",
)

# 타 시도 키워드가 함께 감지됐을 때 단순 글자 일치만으로 경남 예외로 인정하지 않을 동명이인·모호 지명
# 예: 경기 오산시 양산동(양산1초)·광주 양산동·양주시 덕계동·인천 서창동·성남 사송동·강원 고성군 등
AMBIGUOUS_GYEONGNAM_REGION_KEYWORDS: frozenset[str] = frozenset({
    "양산", "덕계", "평산", "서창", "사송", "고성",
})

# 타 시도 기사 속 동명이인 지명('양산1초'·'양산초'·'양산중'·'양산고'·'양산동'·'양산지구'·'양산면'·'양산리') 마스킹용
_AMBIGUOUS_YANGSAN_PLACE_RE = re.compile(
    r"양산(?:\d*초(?:등학교)?|중(?:학교)?|고(?:등학교)?|동|지구|면|리)"
)

# 타 시도 키워드와 함께 등장해도 확실한 경남 양산시 근거로 인정하는 명시적 키워드
STRONG_YANGSAN_KEYWORDS: tuple[str, ...] = (
    "양산시",
    "양산시청",
    "양산시장",
    "양산시의회",
    "양산부산대",
    "양산경찰",
    "양산소방",
    "양산교육",
    "양산신도시",
    "양산일반산단",
    "양산산단",
    "양산갑",
    "양산을",
    "양산선",
    "양산시민",
    "양산신문",
    "양산뉴스파크",
    "양산타임스",
    "웅상출장소",
    "경남 양산",
    "경상남도 양산",
)

# 구글 알리미 제목 끝의 짧은 매체명 꼬리표(예: " - 경남포스트", " | 서울경제") 제거용
# 부제(긴 문장이나 쉼표·따옴표 포함)는 훼손하지 않도록 짧은 매체명 형태만 제거한다.
_TRAILING_SHORT_MEDIA_RE = re.compile(r"\s+[-|ㅣ]\s+([^\s\-|ㅣ,.\"'“”‘’…][^,\-|ㅣ\"'“”‘’…]{0,24})$")

# 비신뢰 수집처 제목 맨 앞의 과거 연도 공지·구기사 판정용 (예: "2023년 김해 ...", "양산, 2016. ...")
# 2000년대 연도만 대상으로 삼아 1923년·1960년·1979년 같은 역사 회고 기사는 건드리지 않는다.
_LEADING_PAST_YEAR_RE = re.compile(
    r"^(?:\[[^\]]+\]\s*|\([^)]+\)\s*|[가-힣]{2,6}\s*,\s*)?(20\d{2})(?:\s*(?:학년도|년도|년)|[./-])"
)
# 통계 비교·기준 시점 표현("2020년 대비", "2024년 기준", "2022년 이후" 등) 오차단 방지용
_STALE_YEAR_STAT_EXCEPTION_RE = re.compile(
    r"20\d{2}\s*년(?:대|도)?\s*(?:대비|기준|이후|부터|보다|까지|말|초|에\s+비해|과\s+비교)"
)
_CURRENT_COMPARISON_WORDS: tuple[str, ...] = ("올해", "내년", "현재", "지금")


# 비신뢰 수집처 원문·미리보기에서 확인된 실제 작성일 기준 최대 허용 경과 일수 (기본 14일)
DEFAULT_MAX_ORIGIN_AGE_DAYS = 14

# 언론사 홈페이지 상단 지역·섹션 내비게이션 메뉴 조각 감지용 토큰 패턴 (2026-12-19 추가)
# 예: "... 경상남도 전라북도 전남광주 세종 · 정치 · 사회 · 생활경제 · 자치· ..."
_NAV_OTHER_REGION_TOKENS: tuple[str, ...] = (
    "서울특별시", "서울시", "서울",
    "인천광역시", "인천시", "인천",
    "경기도", "경기",
    "강원특별자치도", "강원도", "강원",
    "충청북도", "충북",
    "충청남도", "충남",
    "대전광역시", "대전시", "대전",
    "세종특별자치시", "세종시", "세종",
    "전북특별자치도", "전라북도", "전북",
    "전라남도", "전남광주", "광주전남", "전남",
    "광주광역시", "광주시", "광주",
    "대구광역시", "대구시", "대구",
    "경상북도", "경북",
    "제주특별자치도", "제주도", "제주",
    "수도권", "충청권", "충청", "호남권", "호남",
)
_NAV_ALL_REGION_TOKENS: tuple[str, ...] = (
    *_NAV_OTHER_REGION_TOKENS,
    "경상남도", "경남",
    "부산광역시", "부산시", "부산",
    "울산광역시", "울산시", "울산",
    "부울경", "영남권", "영남", "전국",
)
_NAV_SECTION_MENU_TOKENS: tuple[str, ...] = (
    "생활경제", "전체기사", "최신기사", "오피니언", "부동산", "스포츠",
    "정치", "사회", "경제", "자치", "문화", "연예", "사설", "칼럼",
    "포토", "영상", "국제", "기획", "종합", "지역", "인물", "생활",
    "교육", "복지", "산업", "피플", "뉴스", "전체",
)
_NAV_OTHER_REGION_SET: frozenset[str] = frozenset(_NAV_OTHER_REGION_TOKENS)
_NAV_REGION_SET: frozenset[str] = frozenset(_NAV_ALL_REGION_TOKENS)
_NAV_SECTION_SET: frozenset[str] = frozenset(_NAV_SECTION_MENU_TOKENS)

_NAV_REGION_ALT = "|".join(sorted(_NAV_ALL_REGION_TOKENS, key=len, reverse=True))
_NAV_SECTION_ALT = "|".join(sorted(_NAV_SECTION_MENU_TOKENS, key=len, reverse=True))
_NAV_SEP = r"[\s·ㆍ|ㅣ/>•,]+"
# 조사나 합성어('경상남도와', '경기도의회' 등)가 붙지 않은 맨 지역·섹션 메뉴 토큰 연속 구간
_NAV_MENU_RUN_RE = re.compile(
    rf"(?<![가-힣A-Za-z0-9])(?:(?:{_NAV_REGION_ALT}|{_NAV_SECTION_ALT})(?![가-힣]))"
    rf"(?:{_NAV_SEP}(?:{_NAV_REGION_ALT}|{_NAV_SECTION_ALT})(?![가-힣])){{2,}}"
    rf"(?:[\s·ㆍ|ㅣ/>•]*)"
)
_NAV_TOKEN_EXTRACT_RE = re.compile(
    rf"(?<![가-힣A-Za-z0-9])({_NAV_REGION_ALT}|{_NAV_SECTION_ALT})(?![가-힣])"
)
# 실제 기사 문장 속 다지역 병렬 표현("서울·경기·인천·경남 4개 시도 공동...") 오제거 방지
_NAV_SENTENCE_FOLLOW_RE = re.compile(
    r"^\s*(?:등\b|\d+\s*개|공동|광역|지자체|시도|시·도|지역|협의|교류|협력|합동|연대)"
)

# 원문·미리보기에서 명시적 기사 작성일(2000년대)을 뽑는 패턴 (1900년대 역사·통계 비교 문구 오차단 방지)
_EXPLICIT_DATELINE_RE = re.compile(
    r"(?:기사\s*)?(?:입력|등록|작성|게재|발행|게시|승인)(?:일시?|날짜)?\s*[:：]?\s*"
    r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})"
)
_LEADING_SNIPPET_DATE_RE = re.compile(
    r"^\s*(20\d{2})\s*(?:년\s*|[.\-/]\s*)(\d{1,2})\s*(?:월\s*|[.\-/]\s*)(\d{1,2})\s*(?:일|\.)?\s*(?:[—–\-·|]|$)"
)

# 영상 제목에서 방송·제작 날짜(예: "2026.12.25 (금) | ...", "(2026.12.25/뉴스데스크/MBC경남)",
# "/ KBS 2026.12.25.", "ㅣ26년 12월 25일 MBC경남")를 추출하기 위한 패턴
_VIDEO_TITLE_LEADING_NUM_DATE_RE = re.compile(
    r"^\s*(?:[\[(]\s*)?(20\d{2})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})\.?"
)
_VIDEO_TITLE_LEADING_KO_DATE_RE = re.compile(
    r"^\s*(?:[\[(]\s*)?(20\d{2})년\s*(\d{1,2})월\s*(\d{1,2})일"
)
_VIDEO_TITLE_BRACKET_DATE_RE = re.compile(
    r"[\[(]\s*(\d{2,4})\s*(?:년\s*|[.\-/]\s*)(\d{1,2})\s*(?:월\s*|[.\-/]\s*)(\d{1,2})\s*(?:일|\.)?(?:\s*/[^)\]]*)?\s*[\])]"
)
_VIDEO_TITLE_TRAILING_DATE_RE = re.compile(
    r"(?:[|ㅣ｜/]\s*(?:KBS|MBC|SBS|YTN|JTBC|KNN)?\s*)(\d{2,4})\s*(?:년\s*|[.\-/]\s*)(\d{1,2})\s*(?:월\s*|[.\-/]\s*)(\d{1,2})\s*(?:일|\.)?(?:\s*(?:MBC경남|KBS경남|KBS|MBC|KNN))?\s*$",
    re.IGNORECASE,
)
_VIDEO_DATE_STAT_FOLLOW_RE = re.compile(
    r"^\s*(?:대비|기준|이후|부터|보다|까지|에\s+비해|과\s+비교)"
)


def _build_calendar_datetime(year_str: str, month_str: str, day_str: str) -> Optional[datetime]:
    """2자리·4자리 연도 문자열과 월·일로 유효한 2000년대 날짜(datetime)를 만든다."""
    try:
        year = int(year_str)
        if len(year_str) == 2:
            year += 2000
        month = int(month_str)
        day = int(day_str)
        if 2000 <= year <= 2100:
            return datetime(year, month, day)
    except ValueError:
        return None
    return None


def extract_video_title_date(title: str) -> Optional[datetime]:
    """유튜브 등 영상 제목에 적힌 방송·제작 날짜(YYYY.MM.DD 등)를 추출한다.

    통계·회고 비교 표현('2024년 12월 3일 이후', '2020.01.01 대비' 등)은 날짜로 잡지 않는다.
    """
    if not title:
        return None

    for pattern in (_VIDEO_TITLE_LEADING_NUM_DATE_RE, _VIDEO_TITLE_LEADING_KO_DATE_RE):
        match = pattern.match(title)
        if not match:
            continue
        tail = title[match.end() : match.end() + 12]
        if _VIDEO_DATE_STAT_FOLLOW_RE.match(tail):
            continue
        parsed = _build_calendar_datetime(match.group(1), match.group(2), match.group(3))
        if parsed is not None:
            return parsed

    for pattern in (_VIDEO_TITLE_BRACKET_DATE_RE, _VIDEO_TITLE_TRAILING_DATE_RE):
        match = pattern.search(title)
        if not match:
            continue
        parsed = _build_calendar_datetime(match.group(1), match.group(2), match.group(3))
        if parsed is not None:
            return parsed

    return None


def strip_navigation_region_menu(text: str) -> str:
    """구글 알리미 미리보기·요약에 섞인 언론사 상단 지역·섹션 메뉴 조각을 제거한다.

    예: '... 경상남도 전라북도 전남광주 세종 · 정치 · 사회 · 생활경제 · 자치· ...'
    - 부울경('부산·울산·경남')이나 '경남·전북, 선택과목...' 같은 정상 기사 문장은 유지한다.
    - 타 시도(비부울경) 2곳 이상을 포함한 지역 3개 이상 나열, 또는 타 시도 포함 지역 2개 이상 +
      섹션 메뉴어(정치·사회·경제·자치 등) 2개 이상이 연달아 붙은 내비게이션 조각만 걷어낸다.
    """
    if not text:
        return ""

    def _replace_if_nav(match: re.Match[str]) -> str:
        span = match.group(0)
        tokens = _NAV_TOKEN_EXTRACT_RE.findall(span)
        regions = {t for t in tokens if t in _NAV_REGION_SET}
        other_regions = {t for t in regions if t in _NAV_OTHER_REGION_SET}
        sections = {t for t in tokens if t in _NAV_SECTION_SET}

        if not other_regions:
            return span

        is_nav_with_sections = len(regions) >= 2 and len(sections) >= 2
        is_pure_region_nav = len(regions) >= 3 and len(other_regions) >= 2
        if not (is_nav_with_sections or is_pure_region_nav):
            return span

        # 섹션 메뉴어가 붙지 않은 지역 나열 직후에 '4개 시도'·'공동'·'등'이 나오면 실제 문장으로 보호한다
        if not is_nav_with_sections:
            tail = text[match.end() : match.end() + 20]
            if _NAV_SENTENCE_FOLLOW_RE.match(tail):
                return span

        return " "

    cleaned = _NAV_MENU_RUN_RE.sub(_replace_if_nav, text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def extract_explicit_date_from_text(text: str, *, max_chars: int = 400) -> Optional[datetime]:
    """텍스트에서 명시적 기사 작성일(입력/등록/작성일 또는 미리보기 맨 앞 날짜 표기)을 추출한다.

    1900년대 역사 회고 연도나 통계 비교 문구('2020년 대비', '2023년 기준')는 절대 잡지 않는다.
    """
    if not text:
        return None
    head = text[:max_chars] if max_chars > 0 else text
    for pattern in (_EXPLICIT_DATELINE_RE, _LEADING_SNIPPET_DATE_RE):
        match = pattern.search(head)
        if not match:
            continue
        try:
            year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
            if 2000 <= year <= 2100:
                return datetime(year, month, day)
        except ValueError:
            continue
    return None


def is_stale_origin_article(
    article: Article,
    *,
    max_age_days: int = DEFAULT_MAX_ORIGIN_AGE_DAYS,
    now: Optional[datetime] = None,
    trusted_sources: Optional[set[str]] = None,
) -> bool:
    """비신뢰 수집처 기사에서 확인된 실제 작성일이 기준 일수(기본 14일) 이상 오래된 옛날 기사인지 판정한다.

    신뢰 매체(trusted_sources에 포함된 출처)는 기존 정책을 유지해 이 기준으로 차단하지 않는다.
    """
    if max_age_days <= 0:
        return False
    if trusted_sources is not None and article.source in trusted_sources:
        return False
    origin_dt = getattr(article, "origin_published_at", None)
    if origin_dt is None:
        origin_dt = extract_explicit_date_from_text(article.summary or "")
    if origin_dt is None:
        return False
    ref_now = now or datetime.now()
    origin_naive = origin_dt.replace(tzinfo=None) if origin_dt.tzinfo is not None else origin_dt
    ref_naive = ref_now.replace(tzinfo=None) if ref_now.tzinfo is not None else ref_now
    return (ref_naive - origin_naive).days >= max_age_days


def _strip_trailing_media_suffix(title: str) -> str:
    """지역명 판정 시 제목 끝의 짧은 매체명 꼬리표(' - 경남포스트' 등)를 제거한다."""
    stripped = _TRAILING_SHORT_MEDIA_RE.sub("", title).strip()
    return stripped or title


def _find_stale_leading_year(title: str, min_year_gap: int, current_year: int) -> Optional[int]:
    """제목 맨 앞이 현재 연도보다 min_year_gap년 이상 과거인 공지·구기사면 해당 연도를 돌려준다.

    통계 비교("2020년 대비"·"2024년 기준"·"올해"/"내년"·현재/내년 연도 동시 언급)나
    1900년대 역사 기사는 정상 기사로 보아 None을 반환한다.
    """
    if min_year_gap <= 0 or not title:
        return None
    match = _LEADING_PAST_YEAR_RE.match(title)
    if not match:
        return None
    year = int(match.group(1))
    if year < 2000 or year > current_year - min_year_gap:
        return None
    if _STALE_YEAR_STAT_EXCEPTION_RE.search(title):
        return None
    if any(word in title for word in _CURRENT_COMPARISON_WORDS):
        return None
    if str(current_year) in title or str(current_year + 1) in title:
        return None
    return year


def _find_keyword_in_text(text: str, keywords: list[str] | tuple[str, ...]) -> Optional[str]:
    """텍스트에서 키워드 목록 중 처음 일치하는 항목을 돌려준다 (영문은 대소문자 무시)."""
    if not text or not keywords:
        return None
    lowered = text.lower()
    for raw_kw in keywords:
        kw = str(raw_kw).strip()
        if not kw:
            continue
        if kw.isascii():
            if kw.lower() in lowered:
                return kw
        elif kw in text:
            return kw
    return None


def has_strong_gyeongnam_evidence(
    text: str,
    gn_region_kws: list[str] | tuple[str, ...] = DEFAULT_GYEONGNAM_REGION_KEYWORDS,
) -> bool:
    """타 시도 키워드가 감지된 텍스트에 확실한 경남 근거가 있는지 판정한다.

    '양산1초'·'양산초'·'양산중'·'양산고'·'양산동'·'양산지구'·'양산면'·'양산리' 같은
    동명이인 지명이나 타 시도 지자체명이 명시된 기사의 단순 '양산'·'고성'·'덕계'·'서창'·
    '사송'·'평산' 글자 일치로는 경남 예외를 인정하지 않고,
    '경남'·'경상남도'·'부울경'·'양산시'·'양산시청'·'양산시장'·'양산시의회'·'양산부산대' 및
    명확한 경남 시군명(창원·김해·진주 등)이 있을 때만 True를 반환한다.
    """
    if not text:
        return False
    cleaned = strip_navigation_region_menu(text)
    cleaned = _AMBIGUOUS_YANGSAN_PLACE_RE.sub(" ", cleaned)
    if _find_keyword_in_text(cleaned, STRONG_YANGSAN_KEYWORDS):
        return True
    strong_gn_kws = [
        kw for kw in gn_region_kws
        if str(kw).strip() not in AMBIGUOUS_GYEONGNAM_REGION_KEYWORDS
    ]
    return _find_keyword_in_text(cleaned, strong_gn_kws) is not None


def find_other_region_exclude_reason(
    title: str,
    summary: str,
    rules: dict,
) -> Optional[str]:
    """경남 전용 비신뢰 수집처 기사에서 타 시도 단독 또는 울산·부산 단독 정치·시정 기사인지 판정한다.

    - 제목 끝 매체명("- 경남포스트", "- 부산일보", "- 울산매일")과 요약의 상단 지역 메뉴 조각은
      지역명 오판을 막기 위해 걷어낸 뒤 검사한다.
    - 1) 일반 타 시도(other_region_exclude_keywords): 제목 우선 검사 후 요약 보조 검사, 확실한 경남 근거가 있으면 보호한다.
    - 2) 울산·부산 단독 정치·시정(busan_ulsan_solo_exclude): 제목+요약 전체에 확실한 경남 근거와
      부울경 광역 현안 보호 키워드(가덕도신공항·BNK·경남은행·광역교통·진보정당 등)가 전혀 없고,
      울산·부산 키워드와 정치·시정 키워드가 함께 맞을 때만 제외 사유를 돌려준다.
    """
    if not rules:
        return None

    clean_title = (title or "").strip()
    summary_no_nav = strip_navigation_region_menu((summary or "").strip())
    other_region_kws = rules.get("other_region_exclude_keywords") or []
    gn_region_kws = rules.get("gyeongnam_region_keywords") or DEFAULT_GYEONGNAM_REGION_KEYWORDS
    title_for_region = _strip_trailing_media_suffix(clean_title)
    combined_for_region = f"{title_for_region} {summary_no_nav}".strip()

    matched_other_in_title = _find_keyword_in_text(title_for_region, other_region_kws)
    if matched_other_in_title and not has_strong_gyeongnam_evidence(title_for_region, gn_region_kws):
        return f"타 시도 기사({matched_other_in_title})"

    if summary_no_nav:
        matched_other_in_summary = _find_keyword_in_text(summary_no_nav, other_region_kws)
        if matched_other_in_summary and not has_strong_gyeongnam_evidence(combined_for_region, gn_region_kws):
            return f"타 시도 기사({matched_other_in_summary})"

    bu_cfg = rules.get("busan_ulsan_solo_exclude") or {}
    if isinstance(bu_cfg, dict) and combined_for_region:
        region_kws = bu_cfg.get("region_keywords") or []
        context_kws = bu_cfg.get("context_keywords") or []
        protect_kws = bu_cfg.get("protect_keywords") or []
        if region_kws and context_kws:
            if not has_strong_gyeongnam_evidence(combined_for_region, gn_region_kws) and not _find_keyword_in_text(
                combined_for_region, protect_kws
            ):
                matched_bu_region = _find_keyword_in_text(combined_for_region, region_kws)
                if matched_bu_region:
                    matched_bu_context = _find_keyword_in_text(combined_for_region, context_kws)
                    if matched_bu_context:
                        return f"울산·부산 단독 정치·시정 기사({matched_bu_region}+{matched_bu_context})"

    return None


def get_collect_exclude_reason(
    url: str,
    title: str,
    rules: dict,
    *,
    scope: str = "",
    is_untrusted: bool = False,
    summary: str = "",
    source: str = "",
    published_at: Optional[datetime] = None,
    now: Optional[datetime] = None,
) -> Optional[str]:
    """비신뢰 수집처 기사가 제외 대상인지 검사하고 사유를 돌려준다.

    구글 리다이렉트 주소면 실제 기사 주소를 꺼낸 뒤
    제외 도메인 → 제외 URL 경로 패턴 → 짧은 제목 →
    (비신뢰 피드 한정) 깨진 제목·채용·모집 공고/게시판 공지·과거 연도 공지/오래된 게시물 →
    (경남 비신뢰 피드 한정) 양산 대량생산 동음이의어·타 시도/울산·부산 단독 정치·시정 기사 순으로 확인한다.
    정상 기사면 None을 돌려준다.
    """
    if not rules:
        return None

    real_url = extract_real_url(url)
    parsed = urlparse(real_url)
    host = (parsed.hostname or "").lower()
    path = unquote(parsed.path or "").strip().lower()

    for domain in rules.get("domains", []):
        d = str(domain).lower().strip()
        if not d:
            continue
        if host == d or host.endswith("." + d):
            return f"제외 도메인({d})"

    for pattern in rules.get("url_path_patterns", []):
        p = str(pattern).lower().strip()
        if not p:
            continue
        # 확장자 패턴(예: '.pdf')은 쿼리를 뺀 경로 끝 또는 경로 세그먼트 끝에서 일치 확인
        if p.startswith("."):
            if path.endswith(p) or f"{p}/" in path:
                return f"제외 URL 경로({pattern})"
        elif p in path:
            return f"제외 URL 경로({pattern})"

    min_title_length = rules.get("min_title_length", 0)
    clean_title = (title or "").strip()
    if isinstance(min_title_length, int) and min_title_length > 0:
        if len(clean_title) < min_title_length:
            return f"짧은 제목({len(clean_title)}자)"

    clean_summary = (summary or "").strip()
    ref_now = now or datetime.now()

    # 비신뢰 수집처(구글 알리미 등) 공통 필터: 깨진 제목, 채용·모집 공고, 과거 연도 공지, 오래된 발행일
    if is_untrusted:
        broken_title_kws = rules.get("broken_title_keywords") or []
        matched_broken = _find_keyword_in_text(clean_title, broken_title_kws)
        if matched_broken:
            return f"깨진 제목({matched_broken})"

        notice_kws = rules.get("notice_title_keywords") or []
        notice_exceptions = rules.get("notice_title_exceptions") or []
        matched_notice = _find_keyword_in_text(clean_title, notice_kws)
        if matched_notice and not _find_keyword_in_text(clean_title, notice_exceptions):
            return f"공고·게시판 글({matched_notice})"

        min_year_gap = rules.get("stale_title_min_year_gap", 0)
        if isinstance(min_year_gap, int) and min_year_gap > 0:
            stale_year = _find_stale_leading_year(clean_title, min_year_gap, ref_now.year)
            if stale_year is not None:
                return f"과거 연도 게시물({stale_year}년)"

        max_age_days = rules.get("max_published_age_days", 0)
        if isinstance(max_age_days, int) and max_age_days > 0 and published_at is not None:
            pub_naive = (
                published_at.replace(tzinfo=None)
                if published_at.tzinfo is not None
                else published_at
            )
            ref_naive = ref_now.replace(tzinfo=None) if ref_now.tzinfo is not None else ref_now
            age_days = (ref_naive - pub_naive).days
            if age_days >= max_age_days:
                return f"오래된 게시물({age_days}일 전)"

        max_origin_age_days = rules.get("max_origin_age_days", DEFAULT_MAX_ORIGIN_AGE_DAYS)
        if isinstance(max_origin_age_days, int) and max_origin_age_days > 0 and clean_summary:
            origin_dt = extract_explicit_date_from_text(clean_summary)
            if origin_dt is not None:
                ref_naive = ref_now.replace(tzinfo=None) if ref_now.tzinfo is not None else ref_now
                if (ref_naive - origin_dt).days >= max_origin_age_days:
                    return f"과거 작성 게시물({origin_dt.strftime('%Y-%m-%d')})"

    # 경남 전용 비신뢰 수집처(구글 알리미 등) 필터링
    if scope == "gyeongnam" and is_untrusted:
        summary_no_nav = strip_navigation_region_menu(clean_summary)
        # 1) 양산(대량 생산, 量産) 동음이의어 차단:
        #    양산 지명 근거가 제목·요약에 전혀 없고 대량생산·산업/IT 맥락이면 수집 제외
        yangsan_cfg = rules.get("yangsan_homonym_exclude") or {}
        if isinstance(yangsan_cfg, dict):
            target_sources = {
                str(s).strip() for s in (yangsan_cfg.get("sources") or []) if str(s).strip()
            }
            if source and source in target_sources:
                combined_text = f"{clean_title} {summary_no_nav}".strip()
                place_kws = yangsan_cfg.get("place_keywords") or []
                mass_kws = yangsan_cfg.get("mass_production_keywords") or []
                if not _find_keyword_in_text(combined_text, place_kws):
                    matched_mass = _find_keyword_in_text(combined_text, mass_kws)
                    if matched_mass:
                        return f"양산 대량생산 동음이의어({matched_mass})"

        # 2) 타 시도 단독 및 울산·부산 단독 정치·시정 기사 차단
        other_region_reason = find_other_region_exclude_reason(clean_title, clean_summary, rules)
        if other_region_reason:
            return other_region_reason

    return None


def load_feeds(feeds_path: Optional[Path] = None) -> list[dict]:
    """feeds.yaml에서 피드 목록 로드

    Returns:
        [{"name": "경남도민일보", "url": "https://...", "scope": "gyeongnam"}, ...]
    """
    path = feeds_path or FEEDS_PATH

    with open(path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    feeds = []
    for group_name, feed_list in config.items():
        if not isinstance(feed_list, list):
            continue
        for feed in feed_list:
            if "url" in feed:
                feeds.append(feed)

    logger.info(f"피드 {len(feeds)}개 로드 완료")
    return feeds


def _parse_date(entry) -> Optional[datetime]:
    """feedparser 엔트리에서 날짜 추출"""
    # feedparser가 파싱한 구조화된 날짜 사용
    if hasattr(entry, "published_parsed") and entry.published_parsed:
        try:
            return datetime(*entry.published_parsed[:6])
        except (TypeError, ValueError):
            pass

    if hasattr(entry, "updated_parsed") and entry.updated_parsed:
        try:
            return datetime(*entry.updated_parsed[:6])
        except (TypeError, ValueError):
            pass

    return None


# 이중·삼중 인코딩된 HTML 엔티티(&amp;#34; 등) 최대 복원 반복 횟수
HTML_UNESCAPE_MAX_ROUNDS = 3


def unescape_html_repeatedly(
    text: str,
    max_rounds: int = HTML_UNESCAPE_MAX_ROUNDS,
) -> str:
    """이중·삼중 인코딩된 HTML 엔티티가 더 이상 변하지 않을 때까지 복원한다."""
    for _ in range(max_rounds):
        unescaped = html.unescape(text)
        if unescaped == text:
            break
        text = unescaped
    return text


def is_video_url(url: str) -> bool:
    """유튜브 등 영상 보도 도메인 주소인지 확인한다."""
    if not url:
        return False
    host = (urlparse(extract_real_url(url)).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in VIDEO_URL_DOMAINS)


def _clean_html(text: str) -> str:
    """HTML 태그·이중 인코딩 엔티티 제거, 공백 정리"""
    text = re.sub(r"<[^>]+>", "", text)     # 태그 제거
    text = unescape_html_repeatedly(text)   # &amp;#34; 등 이중 인코딩 엔티티까지 디코딩
    text = re.sub(r"\s+", " ", text)        # 연속 공백 정리
    return text.strip()


def _is_youtube_boilerplate_line(line: str) -> bool:
    """유튜브 설명란 한 줄이 방송 원고가 아닌 구독·홈페이지·저작권·해시태그 안내문인지 판정한다."""
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.startswith(_YOUTUBE_BOILERPLATE_PREFIXES):
        return True
    lowered = stripped.lower()
    if any(marker in lowered for marker in _YOUTUBE_BOILERPLATE_MARKERS):
        return True
    if _YOUTUBE_URL_ONLY_RE.match(stripped):
        return True
    # 공백으로 나눈 모든 토큰이 해시태그(#...)로만 이루어진 줄은 제외
    tokens = stripped.split()
    if tokens and all(tok.startswith("#") for tok in tokens):
        return True
    return False


def _clean_youtube_summary(text: str) -> str:
    """유튜브 RSS 설명란에서 안내문·해시태그·저작권 문구를 걷어내고 실제 방송 원고만 정리한다.

    ☞ KBS창원 홈페이지 안내문이나 구독 안내 줄만 있는 영상은 빈 문자열("")을 돌려준다.
    """
    if not text:
        return ""
    cleaned = re.sub(r"<[^>]+>", "", text)
    cleaned = unescape_html_repeatedly(cleaned)
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)

    kept_lines = [
        line.strip()
        for line in cleaned.splitlines()
        if not _is_youtube_boilerplate_line(line)
    ]
    if not kept_lines:
        return ""
    return re.sub(r"\s+", " ", " ".join(kept_lines)).strip()


def _is_retryable_http_status(status_code: int) -> bool:
    """일시적 과부하·서버 오류(429·5xx)로 재시도할 HTTP 상태 코드인지 판정한다."""
    return status_code in RETRYABLE_HTTP_STATUS_CODES or 500 <= status_code < 600


def _fetch_feed_response(
    feed_config: dict,
    url: str,
    client: Optional[httpx.Client],
):
    """피드 설정(legacy_ssl·중간 인증서 보완·공용 클라이언트)에 맞춰 HTTP GET 응답을 가져온다."""
    extra_cert_file = _extra_cert_file_for(url)
    if feed_config.get("legacy_ssl"):
        # 낡은 SSL을 쓰는 구형 서버(예: 민중의소리)는 보안 레벨을 낮춘
        # 전용 컨텍스트로 직접 요청한다. 공용 client는 기본 SSL이라 거부당한다.
        return httpx.get(
            url,
            timeout=15,
            follow_redirects=True,
            headers={"User-Agent": "clipboard055/1.0"},
            verify=_legacy_ssl_context(),
        )
    if extra_cert_file:
        # 중간 인증서를 빠뜨리는 서버(예: 경남도민일보)는 그 인증서를 더한
        # 전용 컨텍스트로 직접 요청한다. 공용 client로는 검증에 실패한다.
        return httpx.get(
            url,
            timeout=15,
            follow_redirects=True,
            headers={"User-Agent": "clipboard055/1.0"},
            verify=_ssl_context_with_intermediate(extra_cert_file),
        )
    if client:
        return client.get(url, timeout=15)
    return httpx.get(url, timeout=15, follow_redirects=True)


def collect_from_feed(
    feed_config: dict,
    hours: int = 24,
    client: Optional[httpx.Client] = None,
    exclude_rules: Optional[dict] = None,
    retry_delay: float = FEED_FETCH_RETRY_DELAY,
    max_retries: int = FEED_FETCH_MAX_RETRIES,
) -> list[Article]:
    """단일 RSS 피드에서 기사 수집

    Args:
        feed_config: {"name": "...", "url": "...", "scope": "..."}
        hours: 최근 N시간 이내 기사만 수집
        client: httpx 클라이언트 (재사용)
        exclude_rules: 비신뢰 수집처 제외 규칙 (미지정 시 keywords.yaml에서 로드)
        retry_delay: 일시 오류(429·5xx·네트워크/타임아웃) 시 재시도 전 대기 시간(초)
        max_retries: 일시 오류 시 최대 재시도 횟수 (기본 1회)

    Returns:
        수집된 Article 리스트
    """
    name = feed_config["name"]
    url = feed_config["url"]
    feed_scope = str(feed_config.get("scope", ""))
    cutoff = datetime.now() - timedelta(hours=hours)
    is_untrusted = feed_config.get("trusted", True) is False

    articles = []
    excluded_count = 0
    rules = exclude_rules

    try:
        response = None
        status_code: Optional[int] = None
        for attempt in range(max_retries + 1):
            try:
                response = _fetch_feed_response(feed_config, url, client)
            except _RETRYABLE_REQUEST_ERRORS as e:
                if attempt < max_retries:
                    logger.warning(
                        f"[{name}] 네트워크/타임아웃 오류({e}) — "
                        f"{retry_delay:.1f}초 후 재시도 ({attempt + 1}/{max_retries})"
                    )
                    if retry_delay > 0:
                        time.sleep(retry_delay)
                    continue
                logger.warning(f"[{name}] 수집 실패 (네트워크/타임아웃 오류: {e})")
                return []

            raw_status = getattr(response, "status_code", None)
            status_code = raw_status if isinstance(raw_status, int) else None
            if status_code is not None and status_code >= 400:
                if _is_retryable_http_status(status_code) and attempt < max_retries:
                    logger.warning(
                        f"[{name}] HTTP {status_code} 오류 — "
                        f"{retry_delay:.1f}초 후 재시도 ({attempt + 1}/{max_retries})"
                    )
                    if retry_delay > 0:
                        time.sleep(retry_delay)
                    continue
                logger.warning(f"[{name}] 수집 실패 (HTTP {status_code})")
                return []
            break

        content = response.content
        feed = feedparser.parse(content)
        if not feed.entries and getattr(feed, "bozo", False):
            bozo_exc = getattr(feed, "bozo_exception", None)
            status_label = f"HTTP {status_code}" if status_code is not None else "HTTP 상태 미상"
            logger.warning(
                f"[{name}] 피드 파싱 오류로 0건 수집 ({status_label}, 원인: {bozo_exc})"
            )
            return []
        if not feed.entries and content and not feed.get("version"):
            status_label = f"HTTP {status_code}" if status_code is not None else "HTTP 상태 미상"
            logger.warning(
                f"[{name}] 피드 형식이 아닌 응답으로 0건 수집 ({status_label})"
            )
            return []

        # 피드별 선택 설정 (feeds.yaml) — 없으면 예전과 똑같이 동작
        # title_remove_pattern: 제목에서 지울 꼬리 (예: " / KBS 2026.11.27.")
        # skip_title_pattern: 제목에 이 패턴이 있으면 뺀다 (예: 통째 뉴스 방송본)
        # use_summary: false → 피드 설명문을 요약으로 안 씀 (유튜브 구독 안내문 방지)
        title_remove = feed_config.get("title_remove_pattern")
        skip_title = feed_config.get("skip_title_pattern")
        use_summary = feed_config.get("use_summary", True)
        # fetch_body: true → 소개글이 빈 기사는 나중에 본문 앞부분을 가져온다 (한겨레처럼 소개글이 사진뿐인 매체)
        fetch_body = bool(feed_config.get("fetch_body", False))

        for entry in feed.entries:
            raw_title = _clean_html(entry.get("title", ""))
            title = raw_title
            if skip_title and re.search(skip_title, title):
                continue
            if title_remove:
                title = re.sub(title_remove, "", title).strip()
            link = entry.get("link", "")
            is_video_entry = is_video_url(link) or is_video_url(url)
            video_origin_date: Optional[datetime] = None
            if is_video_entry:
                raw_video_date = extract_video_title_date(raw_title)
                if raw_video_date is not None and extract_video_title_date(title) is None:
                    video_origin_date = raw_video_date
            summary = ""
            if use_summary:
                raw_summary = (
                    entry.get("summary")
                    or entry.get("description")
                    or entry.get("media_description")
                    or ""
                )
                if is_video_entry:
                    summary = _clean_youtube_summary(raw_summary)
                else:
                    summary = _clean_html(raw_summary)
            pub_date = _parse_date(entry)

            # 빈 제목이나 링크는 스킵
            if not title or not link:
                continue

            # 시간 필터링
            if pub_date and pub_date < cutoff:
                continue

            # 비신뢰 수집처(구글 알리미 등) 또는 google.com/url 리다이렉트 주소는
            # 커뮤니티·SNS·목록/태그 페이지 여부를 실제 주소 기준으로 걸러내고,
            # 미리보기에 섞인 사이트 상단 지역 메뉴 조각을 정리한다.
            if is_untrusted or _is_google_redirect_url(link):
                if rules is None:
                    rules = load_collect_exclude_rules()
                exclude_reason = get_collect_exclude_reason(
                    link,
                    title,
                    rules,
                    scope=feed_scope,
                    is_untrusted=is_untrusted,
                    summary=summary,
                    source=name,
                    published_at=pub_date,
                )
                if exclude_reason:
                    excluded_count += 1
                    logger.debug(
                        f"[{name}] 수집 제외 ({exclude_reason}): {title[:40]}"
                    )
                    continue
                if summary:
                    summary = strip_navigation_region_menu(summary)

            article = Article(
                title=title,
                url=link,
                source=name,
                summary=summary[:RSS_SUMMARY_MAX_LENGTH] if summary else "",
                published_at=pub_date,
                origin_published_at=video_origin_date,
                fetch_body=fetch_body,
            )
            articles.append(article)

        if excluded_count > 0:
            logger.info(
                f"[{name}] {len(articles)}건 수집 (커뮤니티·목록 등 {excluded_count}건 제외)"
            )
        else:
            logger.info(f"[{name}] {len(articles)}건 수집")

    except Exception as e:
        # 피드 하나 실패해도 전체 파이프라인은 계속 (graceful degradation)
        logger.warning(f"[{name}] 수집 실패: {e}")

    return articles


def collect_all(
    hours: int = 24,
    feeds_path: Optional[Path] = None,
    keywords_path: Optional[Path] = None,
) -> list[Article]:
    """모든 피드에서 기사 수집

    Args:
        hours: 최근 N시간 이내 기사만
        feeds_path: feeds.yaml 경로 (테스트용)
        keywords_path: keywords.yaml 경로 (테스트용)

    Returns:
        중복 URL 제거된 전체 Article 리스트
    """
    feeds = load_feeds(feeds_path)
    exclude_rules = load_collect_exclude_rules(keywords_path)

    all_articles = []
    with httpx.Client(
        headers={"User-Agent": "clipboard055/1.0"},
        follow_redirects=True,
    ) as client:
        for feed_config in feeds:
            articles = collect_from_feed(
                feed_config,
                hours=hours,
                client=client,
                exclude_rules=exclude_rules,
            )
            all_articles.extend(articles)

    # URL 해시 기준 중복 제거 (같은 기사가 원매체·구글알리미 등 여러 피드에 나올 수 있음)
    unique = deduplicate_by_url_hash(all_articles)

    logger.info(f"전체 수집: {len(all_articles)}건 → 중복 제거 후 {len(unique)}건")
    return unique
