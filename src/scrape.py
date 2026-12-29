"""
웹 스크래핑 수집 모듈

RSS가 없는 경남 지역 매체(경남신문, MBC경남, KBS경남, KNN)에서
최신 기사 제목과 URL을 스크래핑으로 수집한다.
"""

import html
import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse, urlsplit, urlunsplit

import httpx
import yaml
from loguru import logger

from src import MIN_CONTENT_LENGTH
from src.body_fetch import (
    CODE_OR_ERROR_BODY_REASON,
    EMPTY_SHELL_BODY_REASON,
    _hangul_ratio,
    _parse_published_date_value,
    fetch_body_directly,
    fetch_body_directly_with_browser_headers,
    is_code_or_error_body,
    is_empty_shell_body,
)
from src.collect import (
    Article,
    _extra_cert_file_for,
    _legacy_ssl_context,
    _ssl_context_with_intermediate,
    extract_explicit_date_from_text,
    extract_real_url,
    is_google_news_article_url,
    resolve_google_news_url,
    unescape_html_repeatedly,
)


# ── 설정 ─────────────────────────────────────
SCRAPE_CONFIG_PATH = Path(__file__).parent.parent / "config" / "scrape.yaml"

# 브라우저처럼 보이는 User-Agent 및 기본 요청 헤더 (봇 차단·지자체 포털 연결 안정화)
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)
SCRAPE_BROWSER_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

# 연합뉴스 모바일/AMP 기사 주소를 일반 데스크톱 기사 주소로 정규화할 호스트 목록
YNA_HOSTS = frozenset({"www.yna.co.kr", "m.yna.co.kr", "yna.co.kr"})

# HTML 태그 제거용
TAG_RE = re.compile(r"<[^>]+>")

# 경남신문 기사 카드 내부의 제목 요소 패턴 (본문 리드문·부제를 제외한 제목 태그만 추출)
# 1) class="title" 또는 id="..._title" (subtitle/subtitle1/title-group 제외)
# 2) id/class="headline_mid_div_3rd" (중단 헤드라인 제목; 4th가 리드문)
# 3) id/class="headline_bottom_left_div_1st" (하단 좌측 헤드라인 제목; 2st_detail이 리드문)
KNNEWS_TITLE_PATTERNS = (
    re.compile(
        r'<(p|div|h[1-6]|span)\b[^>]*\b(?:class|id)="(?:[^"]*[\s_-])?title(?=["\s])[^"]*"[^>]*>(.*?)</\1>',
        re.DOTALL | re.IGNORECASE,
    ),
    re.compile(
        r'<div\b[^>]*\b(?:id|class)="[^"]*headline_mid_div_3rd[^"]*"[^>]*>(.*?)</div>',
        re.DOTALL | re.IGNORECASE,
    ),
    re.compile(
        r'<div\b[^>]*\b(?:id|class)="[^"]*headline_bottom_left_div_1st[^"]*"[^>]*>(.*?)</div>',
        re.DOTALL | re.IGNORECASE,
    ),
)
# 경남신문 카드에 새 레이아웃이 생겨 제목 패턴에 안 걸려도 리드문 조각을 걷어내는 안전망
KNNEWS_LEAD_STRIP_RE = re.compile(
    r'<(p|div|span)\b[^>]*\b(?:class|id)="[^"]*(?:content|detail|_sub|headline_mid_div_4th)[^"]*"[^>]*>.*?</\1>',
    re.DOTALL | re.IGNORECASE,
)

# 경남신문 HTML 경로에서 옛날 영상 코너(gubun=vod) 링크를 걸러내기 위한 패턴
KNNEWS_VOD_QUERY_RE = re.compile(r"[?&]gubun=vod(?:&|$)", re.IGNORECASE)

# 경남신문 Jina 마크다운 링크 텍스트에서 제목과 붙어 나온 리드문을 분리할 때 쓰는 기준 상수
KNNEWS_JINA_MIN_TITLE_CHARS = 8
KNNEWS_JINA_MAX_TITLE_CHARS = 65
KNNEWS_JINA_COMBINED_MIN_LENGTH = 45
KNNEWS_JINA_MIN_LEAD_CHARS = 18
KNNEWS_JINA_SUBJECT_MIN_LEAD_CHARS = 25
KNNEWS_JINA_MIN_LINE_LEAD_CHARS = 25
KNNEWS_JINA_BOLD_LEAD_RE = re.compile(r"^\*\*([^*]+?)\*\*\s+(.+)$", re.DOTALL)
KNNEWS_JINA_LEAD_END_RE = re.compile(
    r"(?:다\.|다[\"”’]|요\.|까\.|\.\.\.|…)$"
)
KNNEWS_JINA_SENTENCE_SPLIT_RE = re.compile(r"다\.\s+")
# 제목 끝이 문장 중간(조사·접속어·쉼표 등)으로 어색하게 잘리지 않았는지 확인하는 패턴
KNNEWS_JINA_DANGLING_HEAD_RE = re.compile(
    r"(?:[,·ㆍ…\-\(\[]|(?:에서|에게|으로|까지|부터|처럼|보다|의|을|를|은|는|와|과|및))$|"
    r"(?:^|\s)(?:이|가|에|도)$"
)
# 본문 첫 문장 주어로 자주 등장하는 기관·지자체·단체 + 조사 패턴
KNNEWS_JINA_ORG_SUBJECT_RE = re.compile(
    r"^(?:경상남도|경남도|경남도의회|경남교육청|고용노동부|해양수산부|국토교통부|환경부|법무부|대법원|헌법재판소|"
    r"[가-힣]{2,6}(?:시|도|군|구|청|의회|교육청|부|원|처|공사|공단|노조|지부|위원회|경찰|검찰|법원|지자체|정부|국회))"
    r"(?:이|가|은|는|와|과|에서)$"
)
KNNEWS_JINA_PARTICLE_TAIL_RE = re.compile(
    r"^(?:시|도|군|구|청|의회|교육청|노조|당|측)?(?:이|가|은|는|에서|도|와|과|측이|측은)?$"
)
KNNEWS_JINA_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ("‘", "’"),
    ("“", "”"),
)

# KNN 기사 카드 제목 추출·분야 꼬리표 제거용 패턴
KNN_CATEGORY_TAGS = (
    "사건사고", "정치", "사회", "경제", "문화", "스포츠",
    "국제", "교육", "날씨", "기획", "지역", "생활",
)
KNN_CATEGORY_GROUP = "|".join(KNN_CATEGORY_TAGS)
# 제목 앞 꼬리표: 공백이 뒤따를 때만 제거 (예: "정치권"·"사회적" 훼손 방지)
KNN_LEADING_CATEGORY_RE = re.compile(rf"^(?:{KNN_CATEGORY_GROUP})\s+")
# 제목 끝 꼬리표: 앞쪽에 공백이 있을 때만 제거 (예: "지역정치"·"다문화" 훼손 방지)
KNN_TRAILING_CATEGORY_RE = re.compile(rf"\s+(?:{KNN_CATEGORY_GROUP})$")
# KNN 카드 HTML의 제목 전용 요소 (<div class="tit"> 우선, 없으면 <h2>/<h3>)
KNN_TIT_ELEMENT_RE = re.compile(
    r'<(div|p|span|strong|h[1-6])\b[^>]*\bclass="[^"]*\btit\b[^"]*"[^>]*>(.*?)</\1>',
    re.DOTALL | re.IGNORECASE,
)
KNN_HEADING_RE = re.compile(r"<h[23][^>]*>(.*?)</h[23]>", re.DOTALL | re.IGNORECASE)
# KNN 카드에서 제목 외 메타 요소(분야 꼬리표·날짜·본문 발췌)를 걷어내는 안전망
KNN_META_STRIP_RE = re.compile(
    r'<(div|span|li|p)\b[^>]*\bclass="[^"]*\b(?:cate|date|substance)\b[^"]*"[^>]*>.*?</\1>',
    re.DOTALL | re.IGNORECASE,
)

# MBC경남 NewsViewFunc(ID) 패턴
MBC_ID_RE = re.compile(r"NewsViewFunc\((\d+)\)")

# 스크래핑 기본 타임아웃(초). 느린 매체는 scrape.yaml의 timeout 값으로 개별 조정한다.
DEFAULT_SCRAPE_TIMEOUT = 15
# 타임아웃 시 재시도 횟수 (느린 서버가 한 번에 응답 못 하는 경우 대비)
SCRAPE_MAX_ATTEMPTS = 2
# 타임아웃 발생 후 재시도 전 짧은 백오프 대기 시간(초)
SCRAPE_RETRY_BACKOFF_SECONDS = 4
# 목록 페이지 2회 연속 타임아웃 시 Jina Reader 1회 폴백 타임아웃(초)
JINA_LIST_TIMEOUT = 20

# Jina Reader 마크다운 목록에서 기사 링크([제목](URL)) 추출용 패턴
# 링크 텍스트 안에 이미지 마크다운(![...](...))이 섞인 카드 링크도 함께 인식한다.
_JINA_LIST_MD_LINK_RE = re.compile(
    r"(?<!\!)\[((?:!\[[^\]]*\]\([^)]*\)|[^\[\]])+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)"
)
# 매체별 기사 URL 경로 판별 패턴 (Jina 마크다운 목록 폴백 추출용)
# _extract_links_from_jina_markdown에서 목록 페이지 URL(page_url) 기준으로
# 상대경로를 절대 URL로 합친 뒤 이 패턴으로 실제 기사·보도자료 상세 링크만 통과시킨다.
_JINA_SOURCE_URL_PATTERNS: dict[str, re.Pattern[str]] = {
    "프레시안": re.compile(r"(?:^https?://(?:www\.)?pressian\.com)?/pages/articles/\d+/?$"),
    "민중의소리": re.compile(r"(?:^https?://(?:www\.)?vop\.co\.kr)?/A\d{6,}\.html$"),
    "KNN": re.compile(r"(?:^https?://news\.knn\.co\.kr)?/news/article/\d+/?$"),
    "경남신문": re.compile(r"(?:^https?://(?:www\.)?knnews\.co\.kr)?/news/articleView\.php\?idxno=\d+$"),
    "양산웅상신문": re.compile(r"(?:^https?://m\.ungsangnews\.com/)?view\.php\?idx=\d+"),
    # 지자체·교육청 보도자료 상세 URL 패턴 (홈페이지 메뉴·푸터·목록·앵커 링크 유입 차단)
    "창원시청": re.compile(
        r"^https?://(?:www\.)?changwon\.go\.kr/cwportal/10310/10429/10432\.web\?"
        r"(?=(?:[^#]*&)?amode=view(?:&|$))"
        r"(?=(?:[^#]*&)?idx=\d+(?:&|$))"
        r"[^#]+$"
    ),
    # 양산시청 목록은 현재 onclick JS(POST) 방식이라 Jina 마크다운에 상세 href가 노출되지 않는다.
    # 이 패턴을 등록해 두면 폴백 시 홈페이지 메뉴 유입을 0건으로 차단하고, 직접 view.do 링크가 노출될 때만 통과시킨다.
    "양산시청": re.compile(
        r"^https?://(?:www\.)?yangsan\.go\.kr/portal/saeol/news/view\.do\?"
        r"(?=(?:[^#]*&)?newsEpctNo=\d+(?:&|$))"
        r"[^#]+$"
    ),
    "경남교육청": re.compile(
        r"^https?://(?:www\.)?gne\.go\.kr/pr/user/bbs/BD_selectBbs\.do\?"
        r"(?=(?:[^#]*&)?q_bbsSn=1350(?:&|$))"
        r"(?=(?:[^#]*&)?q_bbsDocNo=\d+(?:&|$))"
        r"[^#]+$"
    ),
}

# 지자체·교육청 Jina 마크다운 링크 제목 정제용 상수·패턴
GOV_JINA_MIN_TITLE_CHARS = 5
CHANGWON_JINA_MIN_LEAD_CHARS = 15
CHANGWON_JINA_NEW_BADGE_RE = re.compile(r"\s*새\s*글(?:\s+|$)")
CHANGWON_JINA_BOLD_TITLE_RE = re.compile(r"^\*\*(.+?)\*{2,3}\s+(.+)$", re.DOTALL)
GOV_JINA_TRAILING_META_RE = re.compile(
    r"\s+\d{4}-\d{2}-\d{2}(?:\s+.*?)?\s+조회수\s*:?\s*\d+\s*$"
)
GNE_JINA_DUPLICATE_TITLE_RE = re.compile(r"^(.{8,80}?)\s+\1(?:\s|$)")

# 목록에 날짜가 있는 스크래핑 매체(웅상신문)에서 몇 시간 이내 기사만 남길지.
# 24시간으로 두면 하루 2회 실행 시 아침 수집분이 저녁에 다시 실릴 수 있어 48시간으로 넉넉히 잡는다.
SCRAPE_RECENCY_HOURS = 48

# ── 본문 추출(직접 읽기 우선 + Jina 보조) 설정 ──────────
# 스크래핑 매체(KNN·경남신문·프레시안·민중의소리 등)와 fetch_body 매체(한겨레)는
# 먼저 기사 웹페이지를 직접 읽어 본문을 추출하고, 실패하거나 본문이 부족할 때만
# Jina Reader(https://r.jina.ai)를 보조 경로로 사용한다.
JINA_BASE_URL = "https://r.jina.ai/"
JINA_TIMEOUT = 15
JINA_RATE_LIMIT_SLEEP = 0.5      # Jina 보조 호출 뒤 sleep (초)
DIRECT_FETCH_SLEEP = 0.2         # 직접 읽기 호출 사이 sleep (초)
BODY_TRUNCATE_LENGTH = 500       # Article.summary에 저장할 최대 길이
MIN_DIRECT_CONTENT_LENGTH = 100  # 직접읽기·보완 결과를 실질적 본문으로 인정할 최소 길이 (100자 미만이면 Jina 보조 시도)
SHORT_SUMMARY_ENRICH_THRESHOLD = 400  # 요약 직전 대표 기사 본문 보완 기준 길이 (300자 잘린 RSS 포함 400자 미만이면 원문 앞부분 읽기)
JINA_ERROR_SNIPPET_LENGTH = 120  # 실패 시 로그에 남길 Jina 오류 응답의 최대 길이

# 본문 웹페이지 직접 읽기를 건너뛸 영상·SNS 도메인 (하위 도메인 포함)
NON_ARTICLE_BODY_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "instagram.com",
    "facebook.com",
    "x.com",
    "twitter.com",
    "tiktok.com",
    "threads.net",
)

# Jina 마크다운 본문 정제용 패턴 (헤더·메뉴·아이콘·이미지 링크 찌꺼기 제거)
JINA_HEADER_LINE_RE = re.compile(
    r"^(?:Title|URL Source|Published Time|Markdown Content)\s*:", re.IGNORECASE
)
JINA_LINKED_IMAGE_RE = re.compile(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)")
JINA_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
JINA_SKIP_LINK_RE = re.compile(
    r"\[(?:본문바로가기|TOP|Video\s*\d*|\s*)\]\([^)]*\)", re.IGNORECASE
)
JINA_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
JINA_BULLET_RE = re.compile(r"^\s*[-*+•]\s+")
JINA_SEPARATOR_RE = re.compile(r"^[\s\-=_*#|·•/>]+$")
JINA_META_LINE_RE = re.compile(
    r"^(?:최종편집|기사입력|최종수정|입력\s*:|수정\s*:|승인\s*:|조회수\s*:|검색어|로그인|회원가입"
    r"|\d{4}년\s*\d{1,2}월\s*\d{1,2}일|\d{4}[./-]\d{1,2}[./-]\d{1,2})\b"
)
JINA_BYLINE_DATE_RE = re.compile(
    r"^.{1,25}(?:기자\s*[|·]?\s*)?(?:기사입력|입력|등록|수정)\s*[:\s]\s*\d{4}[./-]\d{1,2}[./-]\d{1,2}"
)
JINA_SENTENCE_END_RE = re.compile(
    r"(?:[다요까죠]\.|[다요까죠][\"'”’]|[?!.]\s|[다요]\s*$)"
)
JINA_MIN_NON_LINK_CHARS = 15     # 링크가 섞인 줄에서 링크 외 본문 글자가 이 미만이면 메뉴로 판단
JINA_MIN_PLAIN_LINE_CHARS = 20   # 문장 종결 부호가 없는 짧은 줄을 메뉴·버튼 조각으로 거를 기준

# Jina IP 차단·요청 한도 감지 시 해당 실행 동안 Jina 보조 호출을 중단 (시간 낭비 방지)
JINA_BLOCK_STATUS_CODES = {401, 402, 429, 451}
# Jina가 차단·오류(401/402/403/422/429/451 등)로 실패했을 때 브라우저 헤더 직접 재시도를 허용할 상태 코드
JINA_RETRY_TRIGGER_STATUS_CODES = JINA_BLOCK_STATUS_CODES | {403, 422}
JINA_BLOCK_CIRCUIT_THRESHOLD = 3  # 차단 응답이 이 횟수 연속 나오면 남은 기사에서 Jina 보조 생략
JINA_ERROR_CIRCUIT_THRESHOLD = 5  # 그 외 Jina 오류(403·5xx·시간초과 등)가 이 횟수 연속이면 생략
# 같은 도메인에서 직접 읽기 시간초과가 이 횟수 연속 발생하면 남은 같은 도메인 기사는 직접 읽기를 건너뛰고 Jina 보조로 넘긴다
DIRECT_DOMAIN_TIMEOUT_THRESHOLD = 3
DIRECT_TIMEOUT_SKIP_REASON = "직접읽기 생략(도메인 연속 시간초과)"

# 본문 가져오기 대량 실패 알림 기본값 (scrape.yaml의 jina_alert로 덮어쓴다)
DEFAULT_JINA_ALERT_FAILURE_RATIO = 0.5   # 시도 중 이 비율 이상 실패하면 알림
DEFAULT_JINA_ALERT_MIN_ATTEMPTS = 10     # 시도가 이보다 적으면 알림 안 함 (몇 건 실패로 울리지 않게)
JINA_ALERT_TOP_REASONS = 3               # 알림에 보여줄 실패 이유 개수

# ── 보안 차단·봇 확인 페이지 판별 설정 ─────────────────────
# Cloudflare·WAF·CAPTCHA 차단 화면이 500자 이상 텍스트로 내려와 정상 본문으로 오인되는 것을 막는다.
SECURITY_BLOCK_REASON = "보안 차단 화면"
# 대상 언론사 페이지 자체의 비정상 본문 판정 사유 (Jina 자체 장애로 오인해 회로 차단기를 열지 않음)
INVALID_BODY_REASONS: frozenset[str] = frozenset({
    SECURITY_BLOCK_REASON,
    CODE_OR_ERROR_BODY_REASON,
    EMPTY_SHELL_BODY_REASON,
})
SECURITY_BLOCK_MAX_SHORT_CHARS = 1200     # 영문 차단 화면으로 간주할 짧은 페이지 상한
SECURITY_BLOCK_MAX_KO_SHORT_CHARS = 600   # 한글 차단 안내 화면으로 간주할 짧은 페이지 상한
SECURITY_BLOCK_LONG_NEWS_CHARS = 1500     # 긴 한글 기사에서 영문 문구를 단순 인용한 예외 기준
SECURITY_BLOCK_LOW_HANGUL_RATIO = 0.15    # 영문 위주 차단 화면 판별용 한글 비율 기준
SECURITY_BLOCK_HIGH_HANGUL_RATIO = 0.40   # 정상 한국어 기사 본문 보호용 한글 비율 기준

JINA_TITLE_LINE_RE = re.compile(r"^Title\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
JINA_PUBLISHED_TIME_RE = re.compile(
    r"^Published\s+Time\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE
)
JINA_RAW_DATELINE_SCAN_CHARS = 2000

# 정상 기사 본문에 거의 등장하지 않는 보안 차단 화면 전용 문구 (1개만 있어도 차단 화면 판정)
SECURITY_BLOCK_STRONG_PHRASES: tuple[str, ...] = (
    "verify you are human",
    "checking your browser",
    "checking if the site connection is secure",
    "enable javascript and cookies",
    "attention required! | cloudflare",
    "sorry, you have been blocked",
    "you are unable to access",
    "review the security of your connection",
    "performance & security by cloudflare",
    "ddos protection by cloudflare",
    "cloudflare ray id",
    "why have i been blocked",
    "this website is using a security service to protect itself",
    "you don't have permission to access",
    "please complete the security check",
    "please enable cookies",
    "pardon our interruption",
    "robot or human?",
    "접근이 차단되었습니다",
    "접근이 거부되었습니다",
    "웹 방화벽에 의해 차단",
    "보안 확인을 완료",
    "로봇이 아님을 확인",
    "자동화된 접근이 감지",
    "비정상적인 접근이 감지",
)

# 단독으로는 정상 기사 본문에도 스칠 수 있어 복수 신호 조합·짧은 페이지/낮은 한글 비율과 함께 판별하는 신호
SECURITY_BLOCK_SIGNAL_PHRASES: tuple[str, ...] = (
    "cloudflare",
    "just a moment",
    "attention required",
    "ray id",
    "access denied",
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "403 forbidden",
    "로봇이 아닙니다",
    "보안 확인",
    "접근이 차단",
    "차단된 요청",
)
SECURITY_BLOCK_ENGLISH_SIGNALS: frozenset[str] = frozenset({
    "cloudflare",
    "just a moment",
    "attention required",
    "ray id",
    "access denied",
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "403 forbidden",
})


@dataclass
class JinaFetchStats:
    """한 번 실행 동안의 기사 본문 가져오기(직접 읽기 우선 + Jina 보조) 결과 집계

    - attempted: 본문 가져오기를 시도한 기사 건수 (요약문 있음·유튜브로 건너뛴 건 제외)
    - succeeded: 직접 읽기 또는 Jina 보조로 최종 본문을 얻은 건수
    - failed: 직접 읽기와 Jina 보조 모두 실패해 본문을 못 얻은 최종 실패 건수 (알림 판단 기준)
    - jina_succeeded / jina_failed: Jina 보조 시도 결과 세부 건수
    - direct_succeeded / direct_failed: 직접 읽기 시도 결과 세부 건수
    - circuit_opened: 실행 중 Jina 연속 차단·오류 감지로 Jina 보조가 중단됐는지
    - reasons: 최종 실패 이유별 건수 (예: {"HTTP 403": 60, "시간초과(15초)": 5})
    - failed_by_source: 매체별 최종 실패 건수
    """

    attempted: int = 0
    succeeded: int = 0
    failed: int = 0
    reasons: Counter = field(default_factory=Counter)
    failed_by_source: Counter = field(default_factory=Counter)
    jina_succeeded: int = 0
    jina_failed: int = 0
    direct_succeeded: int = 0
    direct_failed: int = 0
    circuit_opened: bool = False

    def add(self, other: "JinaFetchStats") -> None:
        """다른 집계를 이 집계에 더한다 (스크래핑 매체 + RSS 매체 합산용)"""
        self.attempted += other.attempted
        self.succeeded += other.succeeded
        self.failed += other.failed
        self.reasons.update(other.reasons)
        self.failed_by_source.update(other.failed_by_source)
        self.jina_succeeded += other.jina_succeeded
        self.jina_failed += other.jina_failed
        self.direct_succeeded += other.direct_succeeded
        self.direct_failed += other.direct_failed
        self.circuit_opened = self.circuit_opened or other.circuit_opened

    @property
    def failure_ratio(self) -> float:
        """최종 실패 비율 (시도 0건이면 0)"""
        if self.attempted == 0:
            return 0.0
        return self.failed / self.attempted


def _clean_title(text: str) -> str:
    """기사 제목 정제: HTML 태그·이중 인코딩 엔티티 제거, 공백 정리"""
    text = TAG_RE.sub("", text)            # HTML 태그 제거
    text = unescape_html_repeatedly(text)  # &amp;#34; 같은 이중 인코딩 엔티티까지 복원
    text = re.sub(r"\s+", " ", text)       # 연속 공백·줄바꿈 → 공백 1개
    return text.strip()


def _strip_knn_category_tags(title: str, *, strip_leading: bool = True) -> str:
    """KNN 기사 제목 앞·끝에 붙은 분야 꼬리표(정치·사회·사건사고 등)를 제거한다.

    공백 경계를 엄격히 확인해 정상 제목의 일부인 단어(예: '지역정치', '사회적')는 훼손하지 않는다.
    """
    cleaned = title.strip()
    if strip_leading:
        cleaned = KNN_LEADING_CATEGORY_RE.sub("", cleaned).strip()
    cleaned = KNN_TRAILING_CATEGORY_RE.sub("", cleaned).strip()
    return cleaned


def _extract_knn_title(inner_html: str) -> str:
    """KNN 기사 <a> 태그 내부에서 분야 꼬리표·날짜·본문 발췌를 제외하고 제목만 추출한다."""
    tit_match = KNN_TIT_ELEMENT_RE.search(inner_html)
    if tit_match:
        title = _clean_title(tit_match.group(2))
        if title:
            # 전용 제목 요소(<div class="tit">)는 앞쪽 정상 단어('교육 재정' 등)를 보존한다
            return _strip_knn_category_tags(title, strip_leading=False)

    heading_match = KNN_HEADING_RE.search(inner_html)
    if heading_match:
        title = _clean_title(heading_match.group(1))
        if title:
            return _strip_knn_category_tags(title, strip_leading=False)

    stripped = KNN_META_STRIP_RE.sub("", inner_html)
    title = _clean_title(stripped)
    return _strip_knn_category_tags(title, strip_leading=True)


def _extract_knnews_title(inner_html: str) -> str:
    """경남신문 기사 <a> 태그 내부에서 리드문을 제외하고 제목 요소만 추출한다."""
    for pattern in KNNEWS_TITLE_PATTERNS:
        match = pattern.search(inner_html)
        if match:
            raw_title = match.group(match.lastindex)
            cleaned = _clean_title(raw_title)
            if cleaned:
                return cleaned

    stripped = KNNEWS_LEAD_STRIP_RE.sub("", inner_html)
    return _clean_title(stripped)


def load_scrape_config(config_path: Optional[Path] = None) -> list[dict]:
    """scrape.yaml에서 스크래핑 대상 로드"""
    path = config_path or SCRAPE_CONFIG_PATH

    if not path.exists():
        logger.debug("scrape.yaml 없음 — 스크래핑 건너뜀")
        return []

    with open(path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    sources = config.get("sources", [])
    logger.info(f"스크래핑 대상 {len(sources)}개 로드")
    return sources


def _extract_links_from_html(html_text: str, source_config: dict) -> list[dict]:
    """HTML에서 기사 링크와 제목을 추출한다.

    BeautifulSoup 없이 정규식으로 처리 (의존성 최소화)
    """
    name = source_config["name"]
    selector_hint = source_config.get("selector", "")
    base_url = source_config.get("base_url", "")

    articles = []
    seen_urls = set()

    if name == "MBC경남":
        # href="javascript:NewsViewFunc(ID)" + title 속성 또는 <h2> 제목
        template = source_config.get(
            "article_url_template",
            "https://www.mbcgn.kr/01_new/new01_view.asp?mn_lnk=B&idx={id}",
        )
        # 방법 1: title 속성이 있는 링크에서 추출
        pattern = r'<a\s+[^>]*href="javascript:NewsViewFunc\((\d+)\)"[^>]*title="([^"]+)"'
        for article_id, title in re.findall(pattern, html_text):
            title = _clean_title(title)
            url = template.format(id=article_id)
            if title and len(title) >= 5 and url not in seen_urls:
                seen_urls.add(url)
                articles.append({"title": title, "url": url})

        # 방법 2: title 속성이 없으면 <h2> 태그에서 추출
        if not articles:
            blocks = re.findall(
                r'NewsViewFunc\((\d+)\).*?<h[23][^>]*>(.*?)</h[23]>',
                html_text,
                re.DOTALL,
            )
            for article_id, title in blocks:
                title = _clean_title(title)
                url = template.format(id=article_id)
                if title and len(title) >= 5 and url not in seen_urls:
                    seen_urls.add(url)
                    articles.append({"title": title, "url": url})

    elif name == "KNN":
        # 절대 URL: href="https://news.knn.co.kr/news/article/186658"
        # 또는 상대 URL: href="/news/article/186658"
        # 카드 내부에 <div class="tit">제목</div>과 <div class="cate">정치</div>·<div class="date">가
        # 함께 들어 있으므로 제목 요소만 추출하고 앞·끝 분야 꼬리표도 안전하게 제거한다.
        pattern = r'<a\s+[^>]*href="((?:https?://news\.knn\.co\.kr)?/news/article/\d+)"[^>]*>(.*?)</a>'
        for path, inner in re.findall(pattern, html_text, re.DOTALL):
            title = _extract_knn_title(inner)
            url = path if path.startswith("http") else urljoin(base_url, path)
            if title and len(title) >= 5 and url not in seen_urls:
                seen_urls.add(url)
                articles.append({"title": title, "url": url})

    elif name == "경남신문":
        # 상대경로: href="../news/articleView.php?idxno=1539710&gubun="
        # 옛날 영상 코너(&gubun=vod) 링크는 제외하고, 카드형 링크에서는 리드문 없이 제목 요소만 꺼낸다.
        pattern = r'<a\s+[^>]*href="(?:\.\.)?(/news/articleView\.php\?idxno=\d+[^"]*)"[^>]*>(.*?)</a>'
        for path, inner in re.findall(pattern, html_text, re.DOTALL):
            clean_path = html.unescape(path)
            if KNNEWS_VOD_QUERY_RE.search(clean_path):
                continue
            title = _extract_knnews_title(inner)
            if not title or len(title) < 5:
                continue
            url = urljoin(base_url, clean_path)
            if url not in seen_urls:
                seen_urls.add(url)
                articles.append({"title": title, "url": url})

    elif name == "양산웅상신문":
        # 웅상신문(2026-08-15 제호 변경: 양산웅상신문) 모바일 목록
        # <a href="view.php?idx=43566"> 블록 안에
        #   <span class="news_tit">제목</span>
        #   <span class="news_modify">2025/06/08 12:37</span>
        # 목록이 오래된 순(2022~2023년 기사가 위)이라 날짜로 걸러낸다.
        # 블록 단위로 자른 뒤 각 블록 안에서만 파싱 — news_modify가 없는
        # 기사가 다음 기사의 날짜를 끌어오지 않게 한다.
        blocks = re.split(r'(?=<a\s[^>]*href="view\.php\?idx=)', html_text)
        for block in blocks:
            link = re.search(r'href="(view\.php\?idx=\d+)"', block)
            if not link:
                continue
            path = link.group(1)
            tit = re.search(
                r'<span class="news_tit">(.*?)</span>', block, re.DOTALL
            )
            if not tit:
                continue
            title = _clean_title(tit.group(1))
            if not title or len(title) < 5:
                continue
            pub_date = None
            mod = re.search(
                r'<span class="news_modify">'
                r'(\d{4})/(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})</span>',
                block,
            )
            if mod:
                try:
                    pub_date = datetime(
                        int(mod.group(1)), int(mod.group(2)), int(mod.group(3)),
                        int(mod.group(4)), int(mod.group(5)),
                    )
                except ValueError:
                    pub_date = None
            url = urljoin(base_url, path)
            if url not in seen_urls:
                seen_urls.add(url)
                articles.append({"title": title, "url": url, "published_at": pub_date})

    elif name == "KBS경남":
        # 유튜브 채널 페이지에서 ytInitialData JSON으로 영상 제목·URL 추출
        match = re.search(r'var ytInitialData = ({.+?});</script>', html_text)
        if match:
            try:
                data = json.loads(match.group(1))
                tabs = data.get("contents", {}).get("twoColumnBrowseResultsRenderer", {}).get("tabs", [])
                for tab in tabs:
                    items = tab.get("tabRenderer", {}).get("content", {}).get("richGridRenderer", {}).get("contents", [])
                    for item in items:
                        video = item.get("richItemRenderer", {}).get("content", {}).get("videoRenderer", {})
                        if not video:
                            continue
                        title = video.get("title", {}).get("runs", [{}])[0].get("text", "")
                        video_id = video.get("videoId", "")
                        if title and video_id:
                            # 제목에서 " / KBS  2026.04.21." 같은 꼬리 제거
                            title = re.sub(r"\s*/\s*KBS\s*\d{4}\.\d{2}\.\d{2}\.\s*$", "", title).strip()
                            url = f"https://www.youtube.com/watch?v={video_id}"
                            if title and len(title) >= 5 and url not in seen_urls:
                                seen_urls.add(url)
                                articles.append({"title": title, "url": url})
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning(f"[KBS경남] 유튜브 JSON 파싱 실패: {e}")

    elif name == "민중의소리":
        # 기사 URL: href="/A00001695553.html", 링크 안 텍스트가 제목
        pattern = r'<a\s+[^>]*href="(/A\d{6,}\.html)"[^>]*>(.*?)</a>'
        for path, inner in re.findall(pattern, html_text, re.DOTALL):
            title = _clean_title(inner)
            if not title or len(title) < 5:
                continue
            url = urljoin(base_url, path)
            if url not in seen_urls:
                seen_urls.add(url)
                articles.append({"title": title, "url": url})


    elif name == "프레시안":
        # 기사 URL: href="/pages/articles/2026081214152226144", 링크 안 텍스트가 제목
        pattern = r'<a\s+[^>]*href="(/pages/articles/\d+)"[^>]*>(.*?)</a>'
        for path, inner in re.findall(pattern, html_text, re.DOTALL):
            title = _clean_title(inner)
            if not title or len(title) < 5:
                continue
            url = urljoin(base_url, path)
            if url not in seen_urls:
                seen_urls.add(url)
                articles.append({"title": title, "url": url})

    elif name == "양산시청":
        # 양산시청 보도자료/해명자료 목록: <a ... data-action="..." data-keyset="{'newsEpctNo': '...'}">
        # 읍·면·동 주민센터 단순 미담/간식 나눔 건은 필터링하여 AI 비용 방어
        rows = re.findall(r'<tr[^>]*>(.*?)</tr>', html_text, re.DOTALL)
        for row in rows:
            keyset_match = re.search(r"data-keyset=\"\{'newsEpctNo':\s*'(\d+)'\}\"", row)
            if not keyset_match:
                continue
            news_no = keyset_match.group(1)

            link_match = re.search(r'<a\s+[^>]*data-action="([^"]+)"[^>]*>(.*?)</a>', row, re.DOTALL)
            if not link_match:
                continue
            action_path = link_match.group(1)
            raw_title = link_match.group(2)
            title = _clean_title(raw_title)
            if not title or len(title) < 5:
                continue

            tds = re.findall(r'<td[^>]*>(.*?)</td>', row, re.DOTALL)
            dept = ""
            date_str = ""
            if len(tds) >= 4:
                dept = _clean_title(tds[2])
                date_str = _clean_title(tds[3])

            # 부서 필터: 읍·면·동 단위 단순 미담/간식/생일/성금/나눔 등 제외
            if re.search(r'(동|읍|면|주민센터|행정복지센터)$', dept):
                if re.search(r'(나눔|기탁|간식|생일|후원|어르신|경로당|이웃돕기|봉사|전달)', title):
                    continue
                if not re.search(r'(조례|예산|대책|설명회|공청회|청사|주민자치회|투표|선거)', title):
                    continue
            pub_date = None
            date_match = re.search(r'(\d{4})-(\d{1,2})-(\d{1,2})', date_str)
            if date_match:
                try:
                    pub_date = datetime(
                        int(date_match.group(1)),
                        int(date_match.group(2)),
                        int(date_match.group(3)),
                    )
                except ValueError:
                    pub_date = None

            url = f"https://www.yangsan.go.kr{action_path}?newsEpctNo={news_no}&mid=0105010000"
            if url not in seen_urls:
                seen_urls.add(url)
                articles.append({
                    "title": title,
                    "url": url,
                    "published_at": pub_date,
                    "summary": f"[{dept}] {title}" if dept else title,
                })

    elif name == "창원시청":
        # 창원시청 보도자료 목록: <li class="li1">...<strong class="t1">제목</strong><span class="t2">요약</span>
        items = re.findall(r'<li\s+class="li1"[^>]*>(.*?)</li>', html_text, re.DOTALL)
        for item in items:
            link_match = re.search(r'<a\s+[^>]*href="([^"]+)"[^>]*>', item)
            if not link_match:
                continue
            href = link_match.group(1)

            title_match = re.search(r'<strong\s+class="t1"[^>]*>(.*?)</strong>', item, re.DOTALL)
            if not title_match:
                continue
            raw_title = title_match.group(1)
            title = _clean_title(raw_title)
            title = re.sub(r'새\s*글\s*$', '', title).strip()
            if not title or len(title) < 5:
                continue

            summary = ""
            sum_match = re.search(r'<span\s+class="t2"[^>]*>(.*?)</span>', item, re.DOTALL)
            if sum_match:
                summary = _clean_title(sum_match.group(1))

            pub_date = None
            t3_list = re.findall(r'<span\s+class="t3"[^>]*>(.*?)</span>', item, re.DOTALL)
            dept = ""
            for t3_text in t3_list:
                cleaned = _clean_title(t3_text)
                date_match = re.search(r'(\d{4})-(\d{1,2})-(\d{1,2})', cleaned)
                if date_match and not pub_date:
                    try:
                        pub_date = datetime(
                            int(date_match.group(1)),
                            int(date_match.group(2)),
                            int(date_match.group(3)),
                        )
                    except ValueError:
                        pub_date = None
                elif not date_match and not cleaned.startswith("조회수") and cleaned:
                    dept = cleaned

            clean_href = html.unescape(href)
            # 상대경로가 ?gcode=... 형태이므로 목록 페이지 URL을 기준으로 합친다
            page_url = source_config.get("url") or base_url
            url = urljoin(page_url, clean_href)
            if url not in seen_urls:
                seen_urls.add(url)
                full_summary = f"[{dept}] {summary}" if dept and summary else (summary or title)
                articles.append({
                    "title": title,
                    "url": url,
                    "published_at": pub_date,
                    "summary": full_summary,
                })

    elif name == "경남교육청":
        # 경남교육홍보관 보도자료 목록: <p class="tit">제목</p><div class="comn">요약</div><p class="date">날짜</p>
        items = re.findall(r'<li[^>]*>\s*<a\s+[^>]*href="([^"]+)"[^>]*>(.*?)</a>\s*</li>', html_text, re.DOTALL)
        for href, inner in items:
            tit_match = re.search(r'<p\s+class="tit"[^>]*>(.*?)</p>', inner, re.DOTALL)
            if not tit_match:
                continue
            title = _clean_title(tit_match.group(1))
            if not title or len(title) < 5:
                continue

            summary = ""
            comn_match = re.search(r'<div\s+class="comn"[^>]*>(.*?)</div>', inner, re.DOTALL)
            if comn_match:
                summary = _clean_title(comn_match.group(1))

            pub_date = None
            date_match = re.search(r'<p\s+class="date"[^>]*>(\d{4})-(\d{1,2})-(\d{1,2})</p>', inner)
            if date_match:
                try:
                    pub_date = datetime(
                        int(date_match.group(1)),
                        int(date_match.group(2)),
                        int(date_match.group(3)),
                    )
                except ValueError:
                    pub_date = None

            clean_href = html.unescape(href)
            page_url = source_config.get("url") or base_url
            url = urljoin(page_url, clean_href)
            if url not in seen_urls:
                seen_urls.add(url)
                articles.append({
                    "title": title,
                    "url": url,
                    "published_at": pub_date,
                    "summary": summary or title,
                })
    else:
        # 기본: href에서 링크 추출
        pattern = r'<a\s+[^>]*href="([^"]+)"[^>]*>(.*?)</a>'
        for path, title in re.findall(pattern, html_text, re.DOTALL):
            title = _clean_title(title)
            if not title or len(title) < 5:
                continue
            url = urljoin(base_url, path) if not path.startswith("http") else path
            if url not in seen_urls:
                seen_urls.add(url)
                articles.append({"title": title, "url": url})

    return articles


def _has_balanced_quotes(text: str) -> bool:
    """제목 후보 안에 열리고 닫히지 않은 따옴표가 없는지 확인한다."""
    for open_q, close_q in KNNEWS_JINA_QUOTE_PAIRS:
        if text.count(open_q) != text.count(close_q):
            return False
    for straight_q in ('"', "'"):
        if text.count(straight_q) % 2 != 0:
            return False
    return True


def _is_valid_knnews_head(head: str, max_len: int = KNNEWS_JINA_MAX_TITLE_CHARS) -> bool:
    """분리된 앞부분이 경남신문 단독 기사 제목으로 자연스러운지 확인한다."""
    stripped = head.strip()
    if not (KNNEWS_JINA_MIN_TITLE_CHARS <= len(stripped) <= max_len):
        return False
    if not _has_balanced_quotes(stripped):
        return False
    if KNNEWS_JINA_DANGLING_HEAD_RE.search(stripped):
        return False
    return True


def _looks_like_knnews_lead(text: str, min_chars: int = KNNEWS_JINA_MIN_LEAD_CHARS) -> bool:
    """뒷부분 텍스트가 기사 본문 첫 문단(리드문) 형태인지 보수적으로 판별한다."""
    stripped = text.strip()
    if len(stripped) < min_chars:
        return False
    return bool(
        KNNEWS_JINA_LEAD_END_RE.search(stripped)
        or KNNEWS_JINA_SENTENCE_SPLIT_RE.search(stripped)
    )


def _extract_leading_subject_stems(text: str) -> list[str]:
    """제목 첫 어절에서 리드문 주어로 반복될 수 있는 핵심 명사 어간을 뽑는다."""
    stems: list[str] = []
    # 앞쪽 [단독]·[기획] 말머리는 건너뛴다
    body = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", text.strip())
    tokens = body.split()
    if not tokens:
        return stems
    cleaned = re.sub(r"^['\"‘’“”(\[]+|['\"‘’“”)\],·ㆍ:…!?]+$", "", tokens[0])
    if len(cleaned) < 2:
        return stems
    stems.append(cleaned)
    # '진주시' → '진주', '경남도' → '경남'처럼 행정단위가 붙어 바뀔 수 있는 어간도 보조 후보로 추가
    if len(cleaned) >= 3 and cleaned[-1] in ("시", "도", "군"):
        short_stem = cleaned[:-1]
        if len(short_stem) >= 2 and short_stem not in stems:
            stems.append(short_stem)
    return stems


def _clean_single_jina_line(line: str) -> str:
    """Jina 마크다운 링크 텍스트 한 줄에서 헤딩·강조 기호와 HTML 태그를 정리한다."""
    cleaned = re.sub(r"^#{1,6}\s+", "", (line or "").strip())
    cleaned = re.sub(r"[*_`]+", "", cleaned)
    return _clean_title(cleaned)


def _extract_knnews_jina_title(raw_text: str) -> str:
    """경남신문 Jina 마크다운 카드 링크 텍스트에서 본문 리드문을 제외하고 순수 제목만 분리한다.

    정상적인 단일 제목은 훼손하지 않도록 보수적 조건을 적용한다:
    1. 굵은 제목(**제목**) 뒤에 본문 리드문이 이어진 경우
    2. 줄바꿈으로 제목 줄과 리드문 줄이 나뉜 카드 링크인 경우
    3. 한 줄에 제목과 리드문이 공백으로 붙은 경우(제목 앞 주어 반복 또는 기관 주어+리드문 종결)
    """
    without_images = JINA_IMAGE_RE.sub("", raw_text or "").strip()
    if not without_images:
        return ""

    # 1. **제목** 뒤에 리드문이 바로 이어진 마크다운 구조
    bold_match = KNNEWS_JINA_BOLD_LEAD_RE.match(without_images)
    if bold_match:
        head = _clean_single_jina_line(bold_match.group(1))
        tail = _clean_single_jina_line(bold_match.group(2))
        if _is_valid_knnews_head(head) and (
            _looks_like_knnews_lead(tail) or len(tail) >= KNNEWS_JINA_MIN_LINE_LEAD_CHARS
        ):
            return head

    # 2. 줄바꿈으로 제목과 본문 첫 문단이 분리된 카드 링크
    lines = [
        cleaned_line
        for raw_line in without_images.splitlines()
        if (cleaned_line := _clean_single_jina_line(raw_line))
    ]
    if len(lines) >= 2:
        rest_from_1 = " ".join(lines[1:])
        if _is_valid_knnews_head(lines[0]) and (
            _looks_like_knnews_lead(rest_from_1)
            or len(rest_from_1) >= KNNEWS_JINA_MIN_LINE_LEAD_CHARS
        ):
            return lines[0]
        if len(lines) >= 3:
            rest_from_2 = " ".join(lines[2:])
            if _is_valid_knnews_head(lines[1]) and (
                _looks_like_knnews_lead(rest_from_2)
                or len(rest_from_2) >= KNNEWS_JINA_MIN_LINE_LEAD_CHARS
            ):
                return lines[1]

    cleaned = _clean_single_jina_line(without_images)
    if len(cleaned) < KNNEWS_JINA_COMBINED_MIN_LENGTH or not _looks_like_knnews_lead(
        cleaned, min_chars=KNNEWS_JINA_COMBINED_MIN_LENGTH
    ):
        return cleaned

    # 3-a. 한 줄로 붙은 경우: 제목 앞 주어(예: '경남도의회,', '진주')가 리드문 시작('경남도의회가', '진주시가')으로 반복
    tokens = cleaned.split()
    stems = _extract_leading_subject_stems(cleaned)
    if stems and len(tokens) >= 4:
        for idx in range(2, len(tokens)):
            head = " ".join(tokens[:idx])
            if len(head) < KNNEWS_JINA_MIN_TITLE_CHARS:
                continue
            if len(head) > KNNEWS_JINA_MAX_TITLE_CHARS:
                break
            tail = " ".join(tokens[idx:])
            if not _looks_like_knnews_lead(tail, min_chars=KNNEWS_JINA_MIN_LEAD_CHARS):
                continue
            if not _is_valid_knnews_head(head):
                continue

            token = re.sub(r"^['\"‘’“”(\[]+|['\"‘’“”)\],·ㆍ:…!?]+$", "", tokens[idx])
            for stem in stems:
                if token.startswith(stem):
                    suffix = token[len(stem):]
                    if KNNEWS_JINA_PARTICLE_TAIL_RE.match(suffix):
                        return head

    # 3-b. 한 줄로 붙고 리드문이 다른 기관·지자체 주어(예: '경상남도가', '고용노동부와')로 시작하는 긴 문자열
    if len(tokens) >= 5:
        for idx in range(2, len(tokens)):
            head = " ".join(tokens[:idx])
            if len(head) < KNNEWS_JINA_MIN_TITLE_CHARS:
                continue
            if len(head) > KNNEWS_JINA_MAX_TITLE_CHARS:
                break
            tail = " ".join(tokens[idx:])
            if not _looks_like_knnews_lead(tail, min_chars=KNNEWS_JINA_SUBJECT_MIN_LEAD_CHARS):
                continue
            if not _is_valid_knnews_head(head):
                continue
            token = re.sub(r"^['\"‘’“”(\[]+|['\"‘’“”)\],·ㆍ:…!?]+$", "", tokens[idx])
            if KNNEWS_JINA_ORG_SUBJECT_RE.match(token):
                return head

    return cleaned


def _extract_changwon_jina_title(raw_text: str) -> str:
    """창원시청 Jina 마크다운 카드 링크에서 '새 글' 배지·요약문·날짜/부서/조회수 꼬리표를 제거한다."""
    without_images = JINA_IMAGE_RE.sub("", raw_text or "").strip()
    if not without_images:
        return ""

    # 1. 굵은 제목(**제목** 또는 **제목 *새 글***) 뒤에 요약문이 이어진 마크다운 구조
    bold_match = CHANGWON_JINA_BOLD_TITLE_RE.match(without_images)
    if bold_match:
        head = _clean_single_jina_line(bold_match.group(1))
        tail = _clean_single_jina_line(bold_match.group(2))
        head_parts = CHANGWON_JINA_NEW_BADGE_RE.split(head, maxsplit=1)
        if len(head_parts) == 2 and len(head_parts[0].strip()) >= GOV_JINA_MIN_TITLE_CHARS:
            head = head_parts[0].strip()
        if len(head) >= GOV_JINA_MIN_TITLE_CHARS and (
            len(tail) >= CHANGWON_JINA_MIN_LEAD_CHARS or "조회수" in tail
        ):
            return head

    # 2. 줄바꿈으로 제목 줄과 요약·메타 줄이 나뉜 카드 링크
    lines = [
        cleaned_line
        for raw_line in without_images.splitlines()
        if (cleaned_line := _clean_single_jina_line(raw_line))
    ]
    if len(lines) >= 2 and len(lines[0]) >= GOV_JINA_MIN_TITLE_CHARS:
        first_line = lines[0]
        parts = CHANGWON_JINA_NEW_BADGE_RE.split(first_line, maxsplit=1)
        if len(parts) == 2 and len(parts[0].strip()) >= GOV_JINA_MIN_TITLE_CHARS:
            return parts[0].strip()
        return GOV_JINA_TRAILING_META_RE.sub("", first_line).strip()

    # 3. 한 줄로 합쳐진 경우: '새 글' 배지 뒤 요약·메타 제거, 배지가 없으면 끝 날짜·부서·조회수 제거
    cleaned = _clean_single_jina_line(without_images)
    parts = CHANGWON_JINA_NEW_BADGE_RE.split(cleaned, maxsplit=1)
    if len(parts) == 2 and len(parts[0].strip()) >= GOV_JINA_MIN_TITLE_CHARS:
        return parts[0].strip()

    return GOV_JINA_TRAILING_META_RE.sub("", cleaned).strip()


def _extract_gne_jina_title(raw_text: str) -> str:
    """경남교육청 Jina 마크다운 카드 링크에서 본문 요약·날짜/부서/조회수 꼬리표를 제외하고 제목만 남긴다."""
    without_images = JINA_IMAGE_RE.sub("", raw_text or "").strip()
    if not without_images:
        return ""

    # 1. 블록 요소(<p class="tit">, <div class="comn">, <p class="date">)가 줄바꿈으로 나뉜 경우
    lines = [
        cleaned_line
        for raw_line in without_images.splitlines()
        if (cleaned_line := _clean_single_jina_line(raw_line))
    ]
    if len(lines) >= 2 and len(lines[0]) >= GOV_JINA_MIN_TITLE_CHARS:
        return GOV_JINA_TRAILING_META_RE.sub("", lines[0]).strip()

    cleaned = _clean_single_jina_line(without_images)
    # 2. 한 줄로 합쳐지며 본문 첫머리(제목 반복)가 이어 붙은 경우
    dup_match = GNE_JINA_DUPLICATE_TITLE_RE.match(cleaned)
    if dup_match:
        return dup_match.group(1).strip()

    return GOV_JINA_TRAILING_META_RE.sub("", cleaned).strip()


def _clean_jina_link_title(raw_text: str, source_name: str) -> str:
    """Jina 마크다운 링크 텍스트에서 이미지·강조 기호를 걷어내고 기사 제목만 정리한다."""
    if source_name == "경남신문":
        return _extract_knnews_jina_title(raw_text)
    if source_name == "창원시청":
        return _extract_changwon_jina_title(raw_text)
    if source_name == "경남교육청":
        return _extract_gne_jina_title(raw_text)
    cleaned = JINA_IMAGE_RE.sub("", raw_text or "")
    cleaned = re.sub(r"^#{1,6}\s+", "", cleaned.strip())
    cleaned = re.sub(r"[*_`]+", "", cleaned)
    cleaned = _clean_title(cleaned)
    if source_name == "KNN":
        cleaned = _strip_knn_category_tags(cleaned, strip_leading=True)
    return cleaned


def _extract_links_from_jina_markdown(markdown_text: str, source_config: dict) -> list[dict]:
    """Jina Reader가 반환한 마크다운 목록 페이지에서 매체별 기사 제목·URL을 추출한다."""
    if not markdown_text:
        return []

    name = source_config["name"]
    base_url = source_config.get("base_url") or source_config.get("url", "")
    # ?gcode=...·BD_selectBbs.do?... 같은 상대 경로는 목록 페이지 URL을 기준으로 합쳐야 정확하다
    page_url = source_config.get("url") or base_url
    url_pattern = _JINA_SOURCE_URL_PATTERNS.get(name)
    base_host = (urlparse(base_url).hostname or "").lower()

    marker = "Markdown Content:"
    idx = markdown_text.find(marker)
    content = markdown_text[idx + len(marker):] if idx >= 0 else markdown_text

    articles: list[dict] = []
    seen_urls: set[str] = set()

    for raw_text, raw_href in _JINA_LIST_MD_LINK_RE.findall(content):
        href = html.unescape(raw_href.strip())
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue

        full_url = href if href.startswith(("http://", "https://")) else urljoin(page_url, href)

        if url_pattern is not None:
            if not url_pattern.search(full_url):
                continue
        else:
            cand_host = (urlparse(full_url).hostname or "").lower()
            if base_host and cand_host != base_host:
                continue

        title = _clean_jina_link_title(raw_text, name)
        if not title or len(title) < 5:
            continue

        if full_url not in seen_urls:
            seen_urls.add(full_url)
            articles.append({"title": title, "url": full_url})

    return articles


def _fetch_list_via_jina(
    source_config: dict,
    client: Optional[httpx.Client] = None,
) -> tuple[list[dict], str]:
    """목록 페이지 직접 접속이 모두 타임아웃됐을 때 Jina Reader로 1회 폴백 수집한다.

    Returns:
        (추출된 raw 기사 목록, 상태 문자열: "ok" | "blocked" | "error")
    """
    name = source_config["name"]
    url = source_config["url"]
    headers = {"User-Agent": BROWSER_UA, "Accept": "text/plain"}
    api_key = os.getenv("JINA_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    jina_url = f"{JINA_BASE_URL}{url}"
    try:
        if client is not None:
            response = client.get(jina_url, headers=headers, timeout=JINA_LIST_TIMEOUT)
        else:
            response = httpx.get(
                jina_url,
                headers=headers,
                timeout=JINA_LIST_TIMEOUT,
                follow_redirects=True,
            )
    except httpx.TimeoutException:
        logger.warning(f"[{name}] Jina 목록 보조 수집 시간초과 ({JINA_LIST_TIMEOUT}초)")
        return [], "error"
    except Exception as e:
        logger.warning(f"[{name}] Jina 목록 보조 수집 오류: {e}")
        return [], "error"

    if not response.is_success:
        status = (
            "blocked"
            if response.status_code in JINA_BLOCK_STATUS_CODES
            else f"HTTP {response.status_code}"
        )
        logger.warning(
            f"[{name}] Jina 목록 보조 수집 실패 (HTTP {response.status_code})"
        )
        return [], status

    raw_articles = _extract_links_from_jina_markdown(response.text, source_config)
    return raw_articles, "ok"


def _build_scrape_request_headers(url: str, attempt: int) -> dict[str, str]:
    """스크래핑 목록 직접 접속용 브라우저 헤더를 구성한다.

    재시도(attempt > 1)에서는 Referer·Cache-Control·Connection: close를 추가해
    창원시청 등 지자체 서버의 연결 끊김·지연 가능성을 낮춘다.
    """
    headers = dict(SCRAPE_BROWSER_HEADERS)
    if attempt > 1:
        parsed = urlparse(url or "")
        if parsed.scheme and parsed.netloc:
            headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
        headers["Cache-Control"] = "no-cache"
        headers["Connection"] = "close"
    return headers


def _build_scraped_articles(raw_articles: list[dict], name: str) -> list[Article]:
    """추출된 raw 기사 딕셔너리 목록을 최신 기사(SCRAPE_RECENCY_HOURS 이내) Article로 변환한다."""
    cutoff = datetime.now() - timedelta(hours=SCRAPE_RECENCY_HOURS)
    articles: list[Article] = []
    for raw in raw_articles:
        article = Article(
            title=raw["title"],
            url=raw["url"],
            source=name,
            summary=raw.get("summary", ""),
            published_at=raw.get("published_at"),
        )
        if article.published_at and article.published_at < cutoff:
            continue
        articles.append(article)
    return articles


def scrape_source(
    source_config: dict,
    client: Optional[httpx.Client] = None,
    *,
    skip_jina: bool = False,
) -> list[Article]:
    """단일 매체에서 기사 스크래핑

    Args:
        source_config: scrape.yaml의 개별 소스 설정
        client: httpx 클라이언트 (재사용)
        skip_jina: True이면 2회 타임아웃 후 Jina Reader 목록 폴백을 생략한다

    Returns:
        수집된 Article 리스트
    """
    name = source_config["name"]
    url = source_config["url"]
    # 매체별 타임아웃 (scrape.yaml에 timeout 지정 시 우선, 없으면 기본값)
    timeout = source_config.get("timeout", DEFAULT_SCRAPE_TIMEOUT)
    # 낡은 SSL을 쓰는 서버(예: 민중의소리)는 보안 레벨 낮춘 전용 컨텍스트로 요청
    legacy_ssl = source_config.get("legacy_ssl", False)
    # 중간 인증서를 빠뜨리는 서버(예: KNN)는 저장소 중간 인증서를 더한 컨텍스트로 요청
    extra_cert_file = _extra_cert_file_for(url)

    # 타임아웃은 일시적일 수 있으므로 짧은 백오프 후 SCRAPE_MAX_ATTEMPTS회까지 재시도한다.
    # HTTP 오류·파싱 오류 등은 재시도해도 같으므로 즉시 중단한다.
    for attempt in range(1, SCRAPE_MAX_ATTEMPTS + 1):
        req_headers = _build_scrape_request_headers(url, attempt)
        try:
            if legacy_ssl:
                # 공용 client는 기본 SSL이라 거부당하므로 전용 컨텍스트로 직접 요청
                response = httpx.get(
                    url,
                    timeout=timeout,
                    follow_redirects=True,
                    headers=req_headers,
                    verify=_legacy_ssl_context(),
                )
            elif extra_cert_file:
                # 중간 인증서를 빠뜨리는 서버(예: KNN)는 그 인증서를 더한
                # 전용 컨텍스트로 직접 요청한다. 공용 client로는 검증에 실패한다.
                response = httpx.get(
                    url,
                    timeout=timeout,
                    follow_redirects=True,
                    headers=req_headers,
                    verify=_ssl_context_with_intermediate(extra_cert_file),
                )
            elif client:
                response = client.get(url, timeout=timeout, headers=req_headers)
            else:
                response = httpx.get(
                    url,
                    timeout=timeout,
                    follow_redirects=True,
                    headers=req_headers,
                )

            response.raise_for_status()
            html_text = response.text

            raw_articles = _extract_links_from_html(html_text, source_config)
            articles = _build_scraped_articles(raw_articles, name)

            logger.info(f"[{name}] 스크래핑 {len(articles)}건 수집")
            return articles

        except httpx.TimeoutException:
            if attempt < SCRAPE_MAX_ATTEMPTS:
                logger.warning(
                    f"[{name}] 타임아웃 (시도 {attempt}/{SCRAPE_MAX_ATTEMPTS}, "
                    f"{timeout}초) — {SCRAPE_RETRY_BACKOFF_SECONDS}초 대기 후 재시도"
                )
                if SCRAPE_RETRY_BACKOFF_SECONDS > 0:
                    time.sleep(SCRAPE_RETRY_BACKOFF_SECONDS)
                continue

            if skip_jina:
                logger.warning(
                    f"[{name}] 스크래핑 실패: 타임아웃 {SCRAPE_MAX_ATTEMPTS}회 "
                    f"({timeout}초, Jina 보조 생략)"
                )
                return []

            logger.warning(
                f"[{name}] 타임아웃 {SCRAPE_MAX_ATTEMPTS}회 ({timeout}초) — "
                "Jina 목록 보조 경로 1회 시도"
            )
            fallback_raw, jina_status = _fetch_list_via_jina(source_config, client)
            fallback_articles = _build_scraped_articles(fallback_raw, name)
            if fallback_articles:
                logger.info(
                    f"[{name}] Jina 목록 보조 수집 성공: {len(fallback_articles)}건"
                )
                return fallback_articles

            if jina_status == "blocked":
                logger.warning(
                    f"[{name}] 스크래핑 실패: 타임아웃 {SCRAPE_MAX_ATTEMPTS}회 ({timeout}초), "
                    "Jina 목록 보조 차단됨 — 추가 재시도 없이 건너뜁니다"
                )
            elif jina_status != "ok":
                logger.warning(
                    f"[{name}] 스크래핑 실패: 타임아웃 {SCRAPE_MAX_ATTEMPTS}회 ({timeout}초), "
                    f"Jina 목록 보조 실패({jina_status}) — 건너뜁니다"
                )
            else:
                logger.warning(
                    f"[{name}] 스크래핑 실패: 타임아웃 {SCRAPE_MAX_ATTEMPTS}회 ({timeout}초) 및 Jina 보조 0건"
                )
            return []
        except httpx.HTTPStatusError as e:
            logger.warning(f"[{name}] HTTP 오류 {e.response.status_code}: {url}")
            return []
        except Exception as e:
            # 하나 실패해도 전체 파이프라인은 계속 (graceful degradation)
            logger.warning(f"[{name}] 스크래핑 실패: {e}")
            return []

    return []


def _short_error_text(text: str) -> str:
    """Jina 오류 응답을 로그용으로 한 줄·짧게 줄인다 (기사 원문이 아닌 오류 안내문)"""
    text = re.sub(r"\s+", " ", text or "").strip()
    return text[:JINA_ERROR_SNIPPET_LENGTH]


def _clean_jina_markdown(text: str) -> str:
    """Jina Reader 마크다운 응답에서 웹페이지 헤더·메뉴·이미지·아이콘 링크 찌꺼기를 제거한다.

    - Title:, URL Source:, Markdown Content: 헤더 제거
    - 링크된 이미지([![Image...](...)](...)), 단독 이미지(![Image...](...)),
      [본문바로가기], [TOP], 빈 링크([](...)), 메뉴 불릿(* [...](...)) 제거
    - 링크가 대부분을 차지하는 네비게이션·관련기사 목록 줄 제거
    - 실제 기사 문장 위주로 합쳐 반환한다.
    """
    if not text:
        return ""

    marker = "Markdown Content:"
    idx = text.find(marker)
    if idx >= 0:
        text = text[idx + len(marker):]

    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if JINA_HEADER_LINE_RE.match(line):
            continue
        if JINA_SEPARATOR_RE.match(line):
            continue

        # 불릿 메뉴 라인 중 링크나 이미지가 들어 있으면 상단·사이드 메뉴로 보고 제거
        if JINA_BULLET_RE.match(line) and (JINA_MD_LINK_RE.search(line) or "![" in line):
            continue

        # 링크된 이미지·단독 이미지·본문바로가기·빈 링크 제거
        line = JINA_LINKED_IMAGE_RE.sub("", line)
        line = JINA_IMAGE_RE.sub("", line)
        line = JINA_SKIP_LINK_RE.sub("", line)
        line = line.strip()
        if not line:
            continue

        # 마크다운 링크가 섞인 줄: 링크를 뺀 나머지 본문 글자가 거의 없으면 메뉴/링크 나열로 보고 제거
        if JINA_MD_LINK_RE.search(line):
            without_links = JINA_MD_LINK_RE.sub("", line)
            without_links = re.sub(
                r"[\s|·•/>\-=_*#\[\](),.:;\"']+", "", without_links
            )
            if len(without_links) < JINA_MIN_NON_LINK_CHARS:
                continue
            line = JINA_MD_LINK_RE.sub(r"\1", line)

        # 마크다운 헤딩(#)·강조 기호·여분 공백 정리
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"[*_`]+", "", line)
        line = re.sub(r"\s+", " ", line).strip()
        if not line or JINA_SEPARATOR_RE.match(line):
            continue

        # 날짜·조회수·바이라인·단독 숫자 등 메타 찌꺼기 제거
        if JINA_META_LINE_RE.match(line) or JINA_BYLINE_DATE_RE.match(line):
            continue
        if line.isdigit():
            continue
        if len(line) < JINA_MIN_PLAIN_LINE_CHARS and not JINA_SENTENCE_END_RE.search(line):
            continue

        cleaned_lines.append(line)

    return " ".join(cleaned_lines).strip()


def is_security_block_page(text: str) -> bool:
    """본문 추출 결과가 Cloudflare·WAF·CAPTCHA 등 보안 차단 화면인지 판별한다.

    정상 기사가 본문에서 우연히 'Cloudflare'나 '보안 확인' 같은 단어를 언급한 경우는
    오차단하지 않도록, 차단 화면 고유 문구·복수 신호 조합·한글 비율과 길이를 함께 확인한다.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return False

    lowered = cleaned.lower()
    hangul_ratio = _hangul_ratio(cleaned)

    # 1. 차단 화면 고유 문구가 있으면 보안 차단 페이지로 판정
    #    (단, 한글이 풍부한 긴 기사 본문 안에 영문 문구를 인용한 드문 경우는 보호)
    if any(phrase in lowered for phrase in SECURITY_BLOCK_STRONG_PHRASES):
        if not (
            len(cleaned) >= SECURITY_BLOCK_LONG_NEWS_CHARS
            and hangul_ratio >= SECURITY_BLOCK_HIGH_HANGUL_RATIO
        ):
            return True

    # 2. 단독으로는 정상 기사에도 스칠 수 있는 보안 신호 검사
    matched_signals = [sig for sig in SECURITY_BLOCK_SIGNAL_PHRASES if sig in lowered]
    if not matched_signals:
        return False

    # 2-a. 영문 위주(한글 비율 15% 미만) 페이지에서 신호 2개 이상이거나,
    #      짧은 페이지(1200자 이하)에 영문 보안 신호가 포함된 경우 차단 화면으로 판정
    if hangul_ratio < SECURITY_BLOCK_LOW_HANGUL_RATIO:
        if len(matched_signals) >= 2:
            return True
        if len(cleaned) <= SECURITY_BLOCK_MAX_SHORT_CHARS and any(
            sig in SECURITY_BLOCK_ENGLISH_SIGNALS for sig in matched_signals
        ):
            return True

    # 2-b. 한글이 포함된 짧은 안내 페이지(600자 이하)에 보안 신호 2개 이상이 겹치면 차단 화면으로 판정
    if len(cleaned) <= SECURITY_BLOCK_MAX_KO_SHORT_CHARS and len(matched_signals) >= 2:
        return True

    return False


def detect_invalid_body_reason(text: str, title: str = "") -> str:
    """추출된 본문이 보안 차단 화면·코드/오류 조각·빈 껍데기인지 검사해 실패 이유를 반환한다.

    정상 기사 본문이면 빈 문자열("")을 반환한다.
    """
    if is_security_block_page(text):
        return SECURITY_BLOCK_REASON
    if is_code_or_error_body(text):
        return CODE_OR_ERROR_BODY_REASON
    if is_empty_shell_body(text, title=title):
        return EMPTY_SHELL_BODY_REASON
    return ""


def _extract_jina_title(raw_text: str) -> str:
    """Jina Reader 마크다운 응답 상단의 Title: 헤더 값을 꺼낸다."""
    match = JINA_TITLE_LINE_RE.search(raw_text or "")
    return match.group(1).strip() if match else ""


def _extract_jina_published_date(raw_text: str) -> Optional[datetime]:
    """Jina Reader 원시 응답의 Published Time 헤더나 마크다운 본문 상단 명시적 입력일을 추출한다."""
    if not raw_text:
        return None
    header_match = JINA_PUBLISHED_TIME_RE.search(raw_text[:1000])
    if header_match:
        raw_val = header_match.group(1).strip()
        parsed_dt = _parse_published_date_value(raw_val)
        if parsed_dt is not None:
            return parsed_dt
        try:
            rfc_dt = parsedate_to_datetime(raw_val)
            if 2000 <= rfc_dt.year <= 2100:
                return datetime(rfc_dt.year, rfc_dt.month, rfc_dt.day)
        except (TypeError, ValueError):
            pass

    marker = "Markdown Content:"
    idx = raw_text.find(marker)
    content_head = raw_text[idx + len(marker):] if idx >= 0 else raw_text
    return extract_explicit_date_from_text(
        content_head, max_chars=JINA_RAW_DATELINE_SCAN_CHARS
    )


def fetch_body_via_jina(
    url: str,
    client: httpx.Client,
    out_meta: Optional[dict] = None,
) -> tuple[str, str, str]:
    """Jina Reader로 기사 본문 추출 (웹페이지 메뉴·아이콘 마크다운 정제 포함)

    Args:
        url: 원본 기사 URL
        client: httpx 클라이언트 (재사용)

    Returns:
        (정제된 본문 텍스트, 상태 라벨, 실패 이유)
        - 성공: (본문, "ok", "")
        - 429 요청 한도 초과: ("", "rate_limit", "HTTP 429 ...")
        - 기타 실패: ("", "error", "HTTP 403 ..." / "시간초과(15초)" / "연결 오류(ConnectError)" 등)
        실패 이유는 로그와 운영자 알림에 그대로 쓰인다.
    """
    headers = {"User-Agent": BROWSER_UA, "Accept": "text/plain"}

    # 환경변수에 키가 있으면 추가 (없어도 무료 티어로 동작)
    api_key = os.getenv("JINA_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    jina_url = f"{JINA_BASE_URL}{url}"

    try:
        response = client.get(jina_url, headers=headers, timeout=JINA_TIMEOUT)
    except httpx.TimeoutException:
        return "", "error", f"시간초과({JINA_TIMEOUT}초)"
    except httpx.HTTPError as e:
        # 연결 실패·인증서 오류 등 응답 자체를 못 받은 경우
        return "", "error", f"연결 오류({type(e).__name__})"
    except Exception as e:
        return "", "error", f"알 수 없는 오류({type(e).__name__})"

    if not response.is_success:
        detail = f"HTTP {response.status_code}"
        snippet = _short_error_text(response.text)
        reason = f"{detail} {snippet}".strip()
        status = "rate_limit" if response.status_code == 429 else "error"
        return "", status, reason

    if out_meta is not None:
        pub_dt = _extract_jina_published_date(response.text)
        if pub_dt is not None:
            out_meta["published_at"] = pub_dt

    body = _clean_jina_markdown(response.text)
    jina_title = _extract_jina_title(response.text)
    check_text = f"{jina_title}\n{body}".strip() if jina_title else body
    if is_security_block_page(body) or is_security_block_page(check_text):
        return "", "error", SECURITY_BLOCK_REASON
    invalid_reason = detect_invalid_body_reason(body, title=jina_title)
    if invalid_reason:
        return "", "error", invalid_reason
    return body, "ok", ""


def _reason_key(reason: str) -> str:
    """실패 이유를 집계용 짧은 이름으로 (예: "HTTP 403 {...}" → "HTTP 403")"""
    if reason.startswith("HTTP "):
        return " ".join(reason.split()[:2])
    if reason.startswith("본문 부족"):
        return "본문 부족"
    return reason


def _is_jina_block_reason(reason: str) -> bool:
    """Jina 자체의 IP 차단·인증 요구·요청 한도 초과(401/402/429/451)인지 판별한다."""
    if not reason.startswith("HTTP "):
        return False
    parts = reason.split()
    if len(parts) < 2 or not parts[1].isdigit():
        return False
    return int(parts[1]) in JINA_BLOCK_STATUS_CODES


def _is_timeout_reason(reason: str) -> bool:
    """직접 읽기 실패 이유가 시간 초과(Timeout)인지 판별한다."""
    return (reason or "").startswith("시간초과")


def normalize_article_fetch_url(url: str) -> str:
    """본문 읽기 전 연합뉴스 모바일/AMP 주소를 일반 웹 기사 주소로 정규화한다.

    예:
    - https://www.yna.co.kr/amp/view/AKR... → https://www.yna.co.kr/view/AKR...
    - https://m.yna.co.kr/view/AKR... → https://www.yna.co.kr/view/AKR...
    - https://m.yna.co.kr/amp/view/AKR... → https://www.yna.co.kr/view/AKR...
    기사 원본 article.url·url_hash는 건드리지 않고 본문 요청용 주소만 안전하게 변환한다.
    """
    raw = (url or "").strip()
    if not raw:
        return raw

    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if host not in YNA_HOSTS:
        return raw

    path = parts.path or ""
    new_path = path
    if path.startswith("/amp/view/"):
        new_path = "/view/" + path[len("/amp/view/"):]
    elif host != "m.yna.co.kr" or not path.startswith("/view/"):
        return raw

    new_scheme = parts.scheme or "https"
    new_netloc = "www.yna.co.kr"
    if parts.port:
        new_netloc = f"{new_netloc}:{parts.port}"
    return urlunsplit((new_scheme, new_netloc, new_path, parts.query, parts.fragment))


def _is_retryable_direct_failure(reason: str) -> bool:
    """직접 읽기 실패가 브라우저 헤더·HTTP/1.1 1회 재시도 대상(403·일시 연결 오류)인지 판별한다."""
    if not reason:
        return False
    return reason.startswith("HTTP 403") or reason.startswith("연결 오류(")


def _is_jina_unavailable_for_retry(
    used_jina: bool,
    jina_reason: str,
    circuit_open: bool,
) -> bool:
    """Jina 보조가 차단(401/402/403/422/429/451)·시간초과·중단 상태인지 판별한다."""
    if not used_jina:
        return circuit_open
    if not jina_reason:
        return False
    if jina_reason.startswith("HTTP "):
        parts = jina_reason.split()
        if len(parts) >= 2 and parts[1].isdigit():
            return int(parts[1]) in JINA_RETRY_TRIGGER_STATUS_CODES
    return jina_reason.startswith(("시간초과", "연결 오류("))


def is_non_article_body_url(url: str) -> bool:
    """유튜브·SNS 등 기사 본문 직접 읽기가 적절하지 않은 주소인지 판별한다.

    구글 알리미 리다이렉트 주소(google.com/url?...)는 실제 주소를 먼저 꺼낸 뒤 확인한다.
    """
    real_url = extract_real_url(url or "")
    host = (urlparse(real_url).hostname or "").lower()
    if not host:
        return False
    return any(host == domain or host.endswith("." + domain) for domain in NON_ARTICLE_BODY_DOMAINS)


def enrich_articles_with_body(
    articles: list[Article],
    client: httpx.Client,
    *,
    skip_jina: bool = False,
    legacy_ssl_sources: Optional[set[str]] = None,
    legacy_client: Optional[httpx.Client] = None,
    min_summary_length: int = MIN_CONTENT_LENGTH,
    min_fetched_length: int = MIN_DIRECT_CONTENT_LENGTH,
) -> JinaFetchStats:
    """Article 리스트의 summary를 본문 앞부분으로 채운다 (직접 읽기 우선 + Jina 보조).

    in-place로 article.summary를 수정한다.
    - 이미 요약문이 충분하거나(min_summary_length 이상) 유튜브·SNS 주소면 건너뛴다.
    - 구글 알리미 리다이렉트 주소(google.com/url?...)는 실제 원문 URL을 추출해 요청한다.
    - 먼저 기사 웹페이지를 직접 읽어 본문을 추출하고, 실패하거나 본문이 짧을 때만
      Jina Reader를 보조 경로로 호출한다 (정제 후 기준 길이 미만이면 실패 처리).
    - 같은 실행에서 Jina 보조가 IP 차단(HTTP 401/402/429/451)이나 오류를 연속 반환하면
      남은 기사에서는 Jina 보조 호출을 생략하고 직접 읽기만 진행한다.
    - 직접 읽기와 Jina 보조 모두 실패한 최종 건수만 실패(failed)로 집계하며,
      기존 소개글(summary)은 손상시키지 않고 그대로 유지한다.

    Args:
        articles: 본문을 채울 기사 목록
        client: 재사용할 httpx 클라이언트
        skip_jina: 이전 단계에서 이미 Jina 차단이 감지돼 Jina 보조를 처음부터 생략할지
        legacy_ssl_sources: 구형 SSL 서버를 쓰는 매체명 집합 (예: {"민중의소리"})
        legacy_client: 구형 SSL 매체용 재사용 httpx 클라이언트 (선택)
        min_summary_length: 이 길이 이상의 요약문이 이미 있으면 본문 읽기를 건너뛴다

    Returns:
        이번 실행의 성공·실패 집계 (대량 실패 알림 판단용)
    """
    stats = JinaFetchStats(circuit_opened=skip_jina)
    circuit_open = skip_jina
    consecutive_jina_blocks = 0
    consecutive_jina_errors = 0
    # 도메인별 직접 읽기 연속 시간초과 횟수 및 직접 읽기 생략 도메인 집합
    domain_consecutive_timeouts: dict[str, int] = {}
    timeout_skipped_domains: set[str] = set()
    legacy_names = legacy_ssl_sources or set()

    if skip_jina and articles:
        logger.info(
            f"[본문] 이전 단계에서 Jina 차단 감지됨 — Jina 보조 없이 직접 읽기만 진행합니다 ({len(articles)}건)"
        )

    for i, article in enumerate(articles):
        title_short = article.title[:30]
        fetch_url = extract_real_url(article.url)
        is_gnews = is_google_news_article_url(fetch_url)
        existing_len = len((article.summary or "").strip())

        # 이미 충분한 요약문이 확보된 경우 본문 조회 생략 (창원시청, 경남교육청, 일반 RSS 등)
        # 단, 구글 뉴스 중계 주소는 RSS 소개글이 제목+언론사명뿐이므로 원문 URL 해석 후 본문을 가져온다.
        if not is_gnews and existing_len >= min_summary_length:
            logger.debug(f"[본문] 이미 요약문 있음 (생략): {title_short}")
            continue

        # 구글 뉴스 중계 주소(news.google.com/rss/articles/...)면 실제 원문 기사 URL을 먼저 해석한다.
        # url_hash는 기존 중계 주소 기준을 유지해 다음 실행에서도 seen DB 중복 제거가 그대로 작동하게 한다.
        if is_gnews:
            resolved_url = resolve_google_news_url(fetch_url, client)
            if not resolved_url:
                stats.attempted += 1
                stats.failed += 1
                stats.reasons["구글뉴스 주소 해석 실패"] += 1
                stats.failed_by_source[article.source] += 1
                logger.warning(
                    f"[구글뉴스] ✗ 원문 주소 해석 실패 (건너뜀) | {article.source} | {title_short}"
                )
                continue
            article.url = resolved_url
            fetch_url = resolved_url
            logger.info(
                f"[구글뉴스] ✓ 원문 주소 해석 완료 | {article.source} | {title_short}"
            )

        # 유튜브·SNS 영상/게시물 주소는 본문 직접 읽기 대상에서 제외한다
        if is_non_article_body_url(fetch_url):
            logger.debug(f"[본문] 영상·SNS URL 스킵: {title_short}")
            continue

        # 연합뉴스 모바일/AMP 주소는 본문 읽기용으로 일반 웹 기사 주소로 정규화한다
        # (article.url과 url_hash는 원본 그대로 유지해 중복 체크·링크 보존과 충돌하지 않는다)
        normalized_fetch_url = normalize_article_fetch_url(fetch_url)
        if normalized_fetch_url != fetch_url:
            logger.debug(f"[본문] 연합뉴스 주소 정규화: {fetch_url} → {normalized_fetch_url}")
            fetch_url = normalized_fetch_url

        # 직접읽기·Jina 보완 결과는 최소 min_fetched_length(기본 100자) 이상이어야 성공으로 인정한다.
        # (예: 가야일보 87자처럼 실질적 본문 부족이면 실패로 보고 Jina 보조 읽기를 시도한다.)
        # 기존 소개글이 이미 더 길다면 새로 읽어온 본문이 기존보다 짧아지지 않도록 기준을 잡는다.
        required_len = max(min_fetched_length, existing_len)

        stats.attempted += 1
        filled = False
        used_jina = False
        direct_skipped_timeout = False
        direct_fail_reason = ""
        jina_fail_reason = ""
        domain = (urlparse(fetch_url).hostname or "").lower()

        # 1단계: 기사 웹페이지 직접 읽기 우선 시도 (빠르고 메뉴 찌꺼기 없음)
        # 단, 같은 도메인이 연속 시간초과 임계값에 도달했으면 직접 읽기를 건너뛰고 바로 Jina 보조로 넘긴다.
        if domain and domain in timeout_skipped_domains:
            direct_skipped_timeout = True
            direct_fail_reason = DIRECT_TIMEOUT_SKIP_REASON
        else:
            is_legacy = article.source in legacy_names
            direct_meta: dict = {}
            direct_body, direct_status, direct_reason = fetch_body_directly(
                fetch_url,
                client,
                legacy_ssl=is_legacy,
                legacy_client=legacy_client,
                out_meta=direct_meta,
            )
            if direct_meta.get("published_at") is not None:
                article.origin_published_at = direct_meta["published_at"]

            direct_invalid_reason = (
                detect_invalid_body_reason(direct_body, title=article.title)
                if direct_status == "ok"
                else ""
            )
            if direct_invalid_reason:
                stats.direct_failed += 1
                direct_fail_reason = direct_invalid_reason
                if domain:
                    domain_consecutive_timeouts[domain] = 0
            elif direct_status == "ok" and len(direct_body) >= required_len:
                stats.succeeded += 1
                stats.direct_succeeded += 1
                article.summary = direct_body[:BODY_TRUNCATE_LENGTH]
                filled = True
                if domain:
                    domain_consecutive_timeouts[domain] = 0
                logger.info(
                    f"[직접읽기] ✓ {article.source} | {len(direct_body)}자 → "
                    f"{len(article.summary)}자 저장 | {title_short}"
                )
            else:
                stats.direct_failed += 1
                direct_fail_reason = (
                    direct_reason
                    if direct_status != "ok"
                    else f"본문 부족({len(direct_body)}자)"
                )
                if domain:
                    if direct_status != "ok" and _is_timeout_reason(direct_reason):
                        timeout_count = domain_consecutive_timeouts.get(domain, 0) + 1
                        domain_consecutive_timeouts[domain] = timeout_count
                        if timeout_count >= DIRECT_DOMAIN_TIMEOUT_THRESHOLD:
                            timeout_skipped_domains.add(domain)
                            logger.warning(
                                f"[본문] ⚡ 도메인 직접읽기 연속 시간초과 감지({domain} "
                                f"{timeout_count}회) — 남은 같은 도메인 기사는 직접 읽기를 건너뛰고 "
                                "Jina 보조 경로로 바로 전환합니다"
                            )
                    else:
                        domain_consecutive_timeouts[domain] = 0

        # 2단계: 직접 읽기 실패 또는 본문 부족일 때만 Jina Reader 보조 시도 (차단 전환 전)
        if not filled and not circuit_open:
            used_jina = True
            jina_meta: dict = {}
            jina_body, jina_status, jina_reason = fetch_body_via_jina(
                fetch_url, client, out_meta=jina_meta
            )
            if article.origin_published_at is None and jina_meta.get("published_at") is not None:
                article.origin_published_at = jina_meta["published_at"]

            jina_invalid_reason = (
                detect_invalid_body_reason(jina_body, title=article.title)
                if jina_status == "ok"
                else ""
            )
            if jina_invalid_reason:
                stats.jina_failed += 1
                consecutive_jina_blocks = 0
                consecutive_jina_errors = 0
                jina_fail_reason = jina_invalid_reason
            elif jina_status == "ok" and len(jina_body) >= required_len:
                consecutive_jina_blocks = 0
                consecutive_jina_errors = 0
                stats.succeeded += 1
                stats.jina_succeeded += 1
                article.summary = jina_body[:BODY_TRUNCATE_LENGTH]
                if article.origin_published_at is None:
                    origin_dt = extract_explicit_date_from_text(jina_body)
                    if origin_dt is not None:
                        article.origin_published_at = origin_dt
                filled = True
                logger.info(
                    f"[Jina] ✓ (직접읽기 보조) {article.source} | {len(jina_body)}자 → "
                    f"{len(article.summary)}자 저장 | {title_short}"
                )
            else:
                stats.jina_failed += 1
                if jina_status == "ok":
                    # Jina 응답은 왔으나 정제 후 본문이 짧음 → 서버 차단은 아니므로 연속 오류 초기화
                    consecutive_jina_blocks = 0
                    consecutive_jina_errors = 0
                    jina_fail_reason = f"본문 부족({len(jina_body)}자)"
                elif jina_reason in INVALID_BODY_REASONS:
                    # 대상 언론사의 차단·오류·빈 껍데기 페이지 → Jina 자체 장애가 아니므로 연속 오류에 누적하지 않음
                    consecutive_jina_blocks = 0
                    consecutive_jina_errors = 0
                    jina_fail_reason = jina_reason
                else:
                    jina_fail_reason = jina_reason
                    consecutive_jina_errors += 1
                    if _is_jina_block_reason(jina_reason):
                        consecutive_jina_blocks += 1
                    else:
                        consecutive_jina_blocks = 0

                    # 연속 차단·오류 감지 시 남은 기사부터 Jina 보조 호출 생략
                    if consecutive_jina_blocks >= JINA_BLOCK_CIRCUIT_THRESHOLD:
                        circuit_open = True
                        stats.circuit_opened = True
                        logger.warning(
                            f"[본문] ⚡ Jina 연속 차단 감지({_reason_key(jina_reason)} "
                            f"{consecutive_jina_blocks}회) — 남은 기사는 Jina 보조를 생략하고 "
                            "직접 읽기만 진행합니다"
                        )
                    elif consecutive_jina_errors >= JINA_ERROR_CIRCUIT_THRESHOLD:
                        circuit_open = True
                        stats.circuit_opened = True
                        logger.warning(
                            f"[본문] ⚡ Jina 연속 오류 감지({consecutive_jina_errors}회) — "
                            "남은 기사는 Jina 보조를 생략하고 직접 읽기만 진행합니다"
                        )

        # 2-b단계: 직접 읽기가 403 또는 일시 연결 오류로 실패했고 Jina 보조까지 차단·실패한 경우
        # 일반 브라우저 헤더(Referer·Accept-Language·Accept 보강) + HTTP/1.1로 1회만 추가 직접 읽기 재시도
        retry_fail_reason = ""
        if (
            not filled
            and not direct_skipped_timeout
            and _is_retryable_direct_failure(direct_fail_reason)
            and _is_jina_unavailable_for_retry(used_jina, jina_fail_reason, circuit_open)
        ):
            is_legacy = article.source in legacy_names
            retry_meta: dict = {}
            retry_body, retry_status, retry_reason = fetch_body_directly_with_browser_headers(
                fetch_url,
                client,
                legacy_ssl=is_legacy,
                out_meta=retry_meta,
            )
            if retry_meta.get("published_at") is not None:
                article.origin_published_at = retry_meta["published_at"]
            retry_invalid_reason = (
                detect_invalid_body_reason(retry_body, title=article.title)
                if retry_status == "ok"
                else ""
            )
            if retry_invalid_reason:
                retry_fail_reason = retry_invalid_reason
            elif retry_status == "ok" and len(retry_body) >= required_len:
                stats.succeeded += 1
                stats.direct_succeeded += 1
                stats.direct_failed = max(0, stats.direct_failed - 1)
                article.summary = retry_body[:BODY_TRUNCATE_LENGTH]
                filled = True
                if domain:
                    domain_consecutive_timeouts[domain] = 0
                logger.info(
                    f"[직접읽기 재시도] ✓ (브라우저 헤더·HTTP/1.1) {article.source} | "
                    f"{len(retry_body)}자 → {len(article.summary)}자 저장 | {title_short}"
                )
            else:
                retry_fail_reason = (
                    retry_reason
                    if retry_status != "ok"
                    else f"본문 부족({len(retry_body)}자)"
                )

        # 최종 실패 집계 (직접 읽기·Jina 모두 실패 또는 Jina 보조 중단 상태에서 직접 읽기 실패)
        if not filled:
            stats.failed += 1
            stats.reasons[_reason_key(direct_fail_reason)] += 1
            stats.failed_by_source[article.source] += 1
            retry_note = f", 재시도: {retry_fail_reason}" if retry_fail_reason else ""
            if used_jina:
                logger.warning(
                    f"[본문] ✗ 직접읽기·Jina 모두 실패 | {article.source} | {title_short} | "
                    f"이유: {direct_fail_reason} (Jina: {jina_fail_reason}{retry_note})"
                )
            else:
                logger.warning(
                    f"[직접읽기] ✗ 실패 | {article.source} | {title_short} | "
                    f"이유: {direct_fail_reason}{retry_note}"
                )

        # 마지막 항목 뒤엔 sleep 안 함 (직접 읽기와 Jina를 모두 생략한 경우에도 대기하지 않음)
        if i < len(articles) - 1:
            if used_jina:
                sleep_sec = JINA_RATE_LIMIT_SLEEP
            elif not direct_skipped_timeout:
                sleep_sec = DIRECT_FETCH_SLEEP
            else:
                sleep_sec = 0
            if sleep_sec > 0:
                time.sleep(sleep_sec)

    if stats.attempted:
        reasons_text = ", ".join(f"{k} {v}건" for k, v in stats.reasons.most_common())
        switch_note = ", Jina 차단으로 보조 중단됨" if stats.circuit_opened else ""
        logger.info(
            f"[본문] 결과: 시도 {stats.attempted}건 | "
            f"최종 성공 {stats.succeeded}건 (직접읽기 {stats.direct_succeeded}건, "
            f"Jina 보조 {stats.jina_succeeded}건) | "
            f"최종 실패 {stats.failed}건 (직접읽기 실패 {stats.direct_failed}건, "
            f"Jina 실패 {stats.jina_failed}건{switch_note})"
            + (f" (이유: {reasons_text})" if reasons_text else "")
        )

    return stats


def select_rss_body_targets(
    articles: list[Article],
    keywords: Optional[list[str]] = None,
) -> list[Article]:
    """RSS 기사 중 본문을 가져올 대상 고르기

    두 조건을 모두 만족하는 기사를 본문 앞부분(500자) 직접 읽기 대상으로 선별한다:
    1. feeds.yaml에서 fetch_body: true 인 매체(한겨레·구글뉴스-경남도)이거나
       구글 뉴스 중계 기사 주소(news.google.com/rss/articles/...)인 경우
    2. RSS 소개글이 비었거나 너무 짧음(MIN_CONTENT_LENGTH 미만) 또는 구글 뉴스 중계 주소

    ※ 한겨레 등 fetch_body 허용 매체는 제목에 prefilter_keywords가 없어도 핵심 현안이 많아
       키워드 일치 여부와 무관하게 새 기사 전체를 본문 읽기 대상에 포함한다.
       keywords 인자는 기존 호출부·테스트 호환성을 위해 선택 인자로만 유지한다.
    """
    _ = keywords  # 기존 호출부 호환성 유지용 선택 인자
    return [
        a for a in articles
        if (a.fetch_body or is_google_news_article_url(a.url))
        and (
            len((a.summary or "").strip()) < MIN_CONTENT_LENGTH
            or is_google_news_article_url(a.url)
        )
    ]


def enrich_rss_articles_with_body(
    articles: list[Article],
    keywords: Optional[list[str]] = None,
    client: Optional[httpx.Client] = None,
    *,
    skip_jina: bool = False,
) -> JinaFetchStats:
    """fetch_body 매체(한겨레·구글뉴스-경남도) 기사의 빈 소개글을 본문 앞부분으로 채운다.

    스크래핑 매체에 쓰는 enrich_articles_with_body를 그대로 쓴다.
    본문을 채운 기사는 body_fetched=True로 표시해 DB에 남지 않게 한다 (저작권).

    Args:
        articles: 사전 필터를 통과한 기사 목록 (in-place로 summary를 채움)
        keywords: 하위 호환성 유지용 선택 인자 (현재 선별에 사용하지 않음)
        client: 테스트용 httpx 클라이언트 (없으면 새로 만든다)
        skip_jina: 이전 단계에서 이미 Jina 차단이 감지돼 처음부터 직접 읽기로 갈지

    Returns:
        본문 가져오기 성공·실패 집계 (대량 실패 알림용)
    """
    targets = select_rss_body_targets(articles, keywords)
    if not targets:
        return JinaFetchStats()

    logger.info(f"📥 RSS 매체 본문 가져오기 시작 ({len(targets)}건, fetch_body 매체 전체)")
    before = {id(a): a.summary for a in targets}

    if client is not None:
        stats = enrich_articles_with_body(targets, client, skip_jina=skip_jina)
    else:
        with httpx.Client(
            headers={"User-Agent": BROWSER_UA}, follow_redirects=True
        ) as own_client:
            stats = enrich_articles_with_body(targets, own_client, skip_jina=skip_jina)

    for a in targets:
        if a.summary != before[id(a)]:
            a.body_fetched = True

    return stats


def select_short_summary_targets(
    articles: list[Article],
    min_summary_length: int = SHORT_SUMMARY_ENRICH_THRESHOLD,
) -> list[Article]:
    """요약 직전 본문 앞부분 보완이 필요한 대표 기사를 선별한다.

    세 조건을 모두 만족하는 기사(구글알리미 짧은 미리보기 및 300자 잘린 RSS 등)만 고른다:
    1. 아직 본문을 직접 가져오지 않음 (body_fetched=False)
    2. 요약문(summary)이 짧음 (min_summary_length 미만, 기본 400자)
    3. 유튜브·SNS 영상/게시물 주소가 아님 (구글 리다이렉트 해제 후 도메인 판별)
    """
    return [
        a for a in articles
        if not getattr(a, "body_fetched", False)
        and len((a.summary or "").strip()) < min_summary_length
        and not is_non_article_body_url(a.url)
    ]


def enrich_primary_articles_for_summary(
    articles: list[Article],
    client: Optional[httpx.Client] = None,
    *,
    skip_jina: bool = False,
    min_summary_length: int = SHORT_SUMMARY_ENRICH_THRESHOLD,
) -> JinaFetchStats:
    """Step 6(Sonnet 요약) 직전, 요약문이 짧은 발송 대표 기사의 본문 앞부분을 보완한다.

    - 구글알리미 짧은 미리보기 및 300자 잘린 RSS 요약문(400자 미만)을 대상으로 삼아
      실제 기사 원문 URL에서 본문 앞부분(최대 500자)을 직접 읽어 채운다.
    - 실패·시간초과 시 기존 소개글을 그대로 유지해 정상 진행한다 (graceful degradation).
    - 저작권 준수: 새로 본문을 채운 기사는 body_fetched=True로 표시해
      storage.save_articles()가 seen.db에 원문을 저장하지 않도록 한다.
    - 앞선 분류 단계에서 low_content로 표시됐던 기사도 충분한 본문을 얻으면 해제한다.
    """
    targets = select_short_summary_targets(articles, min_summary_length=min_summary_length)
    if not targets:
        return JinaFetchStats()

    logger.info(
        f"📥 요약 직전 짧은 대표 기사 본문 보완 시작 "
        f"({len(targets)}/{len(articles)}건, {min_summary_length}자 미만·유튜브/SNS 제외)"
    )
    before = {id(a): a.summary for a in targets}

    if client is not None:
        stats = enrich_articles_with_body(
            targets,
            client,
            skip_jina=skip_jina,
            min_summary_length=min_summary_length,
        )
    else:
        with httpx.Client(
            headers={"User-Agent": BROWSER_UA}, follow_redirects=True
        ) as own_client:
            stats = enrich_articles_with_body(
                targets,
                own_client,
                skip_jina=skip_jina,
                min_summary_length=min_summary_length,
            )

    for a in targets:
        if a.summary != before[id(a)]:
            a.body_fetched = True
            if len((a.summary or "").strip()) >= MIN_DIRECT_CONTENT_LENGTH:
                a.low_content = False

    return stats


def load_jina_alert_config(config_path: Optional[Path] = None) -> tuple[float, int]:
    """scrape.yaml의 jina_alert 설정 읽기 → (실패 비율 기준, 최소 시도 건수)

    설정이 없거나 잘못돼 있으면 기본값을 쓴다.
    """
    path = config_path or SCRAPE_CONFIG_PATH
    ratio = DEFAULT_JINA_ALERT_FAILURE_RATIO
    min_attempts = DEFAULT_JINA_ALERT_MIN_ATTEMPTS

    if not path.exists():
        return ratio, min_attempts

    try:
        with open(path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
        alert_cfg = config.get("jina_alert") or {}
        ratio = float(alert_cfg.get("failure_ratio", ratio))
        min_attempts = int(alert_cfg.get("min_attempts", min_attempts))
    except Exception as e:
        logger.warning(f"jina_alert 설정 읽기 실패 — 기본값 사용: {e}")
        return DEFAULT_JINA_ALERT_FAILURE_RATIO, DEFAULT_JINA_ALERT_MIN_ATTEMPTS

    return ratio, min_attempts


def build_jina_failure_alert(
    stats: JinaFetchStats,
    failure_ratio: float = DEFAULT_JINA_ALERT_FAILURE_RATIO,
    min_attempts: int = DEFAULT_JINA_ALERT_MIN_ATTEMPTS,
) -> Optional[str]:
    """본문 가져오기(직접 읽기 + Jina 보조) 최종 대량 실패면 운영자 알림 문구, 아니면 None"""
    if stats.attempted < min_attempts:
        return None
    if stats.failure_ratio < failure_ratio:
        return None

    reasons = ", ".join(
        f"{k} {v}건" for k, v in stats.reasons.most_common(JINA_ALERT_TOP_REASONS)
    )
    sources = ", ".join(
        f"{k} {v}건" for k, v in stats.failed_by_source.most_common()
    )
    return (
        "기사 본문 가져오기(직접읽기 + Jina 보조) 대량 실패\n"
        f"- 시도 {stats.attempted}건 중 최종 실패 {stats.failed}건 "
        f"({stats.failure_ratio:.0%}, 알림 기준 {failure_ratio:.0%})\n"
        f"- 주요 이유: {reasons or '알 수 없음'}\n"
        f"- 매체별 실패: {sources}\n"
        "브리핑은 계속 발송되지만, 해당 매체 기사는 본문 없이 제목만으로 분류됩니다."
    )


def scrape_all(
    config_path: Optional[Path] = None,
    jina_stats: Optional[JinaFetchStats] = None,
    skip_url_hashes: Optional[set[str]] = None,
    skip_jina: bool = False,
) -> list[Article]:
    """모든 스크래핑 대상에서 기사 수집

    Args:
        config_path: scrape.yaml 경로 (테스트용)
        jina_stats: 넘기면 본문 가져오기 성공·실패 집계를 여기에 채운다 (대량 실패 알림용)
        skip_url_hashes: 이미 DB(seen/alert_seen)에 기록된 기사 URL 해시 집합.
            여기에 포함된 기사는 본문 가져오기를 건너뛰어 실행 시간을 크게 줄인다.
        skip_jina: True이면 목록 폴백 및 본문 보완에서 Jina Reader 호출을 생략한다.

    Returns:
        수집된 전체 Article 리스트
    """
    sources = load_scrape_config(config_path)

    if not sources:
        return []

    legacy_ssl_sources = {s["name"] for s in sources if s.get("legacy_ssl")}
    effective_skip_jina = skip_jina or bool(jina_stats and jina_stats.circuit_opened)

    all_articles = []
    with httpx.Client(
        headers=SCRAPE_BROWSER_HEADERS,
        follow_redirects=True,
        http2=False,
    ) as client:
        for source_config in sources:
            if effective_skip_jina:
                articles = scrape_source(source_config, client, skip_jina=True)
            else:
                articles = scrape_source(source_config, client)
            all_articles.extend(articles)

        # URL 기준 중복 제거
        seen_urls = set()
        unique = []
        for article in all_articles:
            if article.url not in seen_urls:
                seen_urls.add(article.url)
                unique.append(article)

        logger.info(
            f"스크래핑 전체: {len(all_articles)}건 → 중복 제거 후 {len(unique)}건"
        )

        # 이미 처리한 기사는 본문 가져오기를 건너뛴다
        if skip_url_hashes:
            body_targets = [a for a in unique if a.url_hash not in skip_url_hashes]
            skipped_count = len(unique) - len(body_targets)
            if skipped_count > 0:
                logger.info(
                    f"📥 이미 본 기사 {skipped_count}건은 본문 읽기 건너뜀 "
                    f"→ 신규 {len(body_targets)}건만 본문 가져오기"
                )
        else:
            body_targets = unique

        # 본문 가져오기 (직접 읽기 우선, 실패·부족 시 Jina Reader 보조)
        if body_targets:
            logger.info(f"📥 기사 본문 가져오기 시작 ({len(body_targets)}건)")
            if legacy_ssl_sources:
                with httpx.Client(
                    headers={"User-Agent": BROWSER_UA},
                    follow_redirects=True,
                    verify=_legacy_ssl_context(),
                ) as legacy_client:
                    result = enrich_articles_with_body(
                        body_targets,
                        client,
                        skip_jina=effective_skip_jina,
                        legacy_ssl_sources=legacy_ssl_sources,
                        legacy_client=legacy_client,
                    )
            else:
                result = enrich_articles_with_body(
                    body_targets,
                    client,
                    skip_jina=effective_skip_jina,
                )
            if jina_stats is not None:
                jina_stats.add(result)

    return unique
