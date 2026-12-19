"""
기사 웹페이지 직접 읽기·본문 추출 모듈

Jina Reader가 IP 차단(HTTP 401)·요청 한도 초과(429)·시간초과 등으로 실패할 때
외부 서비스 없이 기사 웹페이지를 직접 내려받아 본문을 추출하는 대체(fallback) 경로다.
의존성을 늘리지 않도록 Python 표준 라이브러리(html.parser, json, re)와
기존 httpx만 사용한다.
"""

from datetime import datetime
import html
from html.parser import HTMLParser
import json
import re
from typing import Optional
from urllib.parse import urlparse

import httpx

from src import MIN_CONTENT_LENGTH
from src.collect import (
    _extra_cert_file_for,
    _legacy_ssl_context,
    _ssl_context_with_intermediate,
    extract_explicit_date_from_text,
    unescape_html_repeatedly,
)


# ── 직접 읽기 설정 ─────────────────────────────────
DIRECT_FETCH_TIMEOUT = 15
DIRECT_RETRY_TIMEOUT = 8          # 403·일시 연결 오류 시 브라우저 헤더·HTTP/1.1 1회 재시도 짧은 타임아웃
DIRECT_ERROR_SNIPPET_LENGTH = 120

# 브라우저처럼 보이는 기본 요청 헤더 (한국어 응답 우선)
DIRECT_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)
DIRECT_HEADERS = {
    "User-Agent": DIRECT_BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
}

# ── 인코딩 판별 설정 ────────────────────────────────
# 앞부분 몇 KB만 훑어 <meta charset=...> 선언을 찾는다
META_CHARSET_SCAN_BYTES = 4096
CONTENT_TYPE_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?([a-zA-Z0-9._-]+)", re.I)
META_CHARSET_RE = re.compile(
    r"<meta[^>]+charset\s*=\s*[\"']?([a-zA-Z0-9._-]+)", re.I
)
# HTTP 기본값으로 내려오는 latin-1 계열은 한국어 페이지에서 오판이 잦으므로 우선순위를 낮춘다
WEAK_CHARSETS = {"iso-8859-1", "latin-1", "latin1", "ascii"}
# 한국어 구형 인코딩은 확장 완성형(cp949)으로 풀어야 특수 한글이 깨지지 않는다
KOREAN_LEGACY_CHARSETS = {
    "euc-kr",
    "euckr",
    "ks_c_5601-1987",
    "ksc5601",
    "ksc_5601",
    "x-windows-949",
    "ms949",
    "cp949",
}

# 허용하는 텍스트 기반 Content-Type 접두어
ALLOWED_CONTENT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")

# ── HTML 본문 추출 설정 ─────────────────────────────
# 닫는 태그가 없는 HTML5 빈 요소
VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img",
    "input", "link", "meta", "param", "source", "track", "wbr",
}
# 본문과 무관해 내부 전체를 건너뛸 태그
# 주의: <form>은 양산시청 등 지자체 포털이 본문 전체를 감싸는 경우가 있어 제외한다.
SKIP_TAGS = {
    "script", "style", "noscript", "svg", "iframe", "head", "template",
    "nav", "header", "footer", "aside", "button", "select", "option",
    "textarea", "figcaption",
}
# 줄바꿈 경계를 만들어 문장이 붙지 않게 할 블록 태그
BLOCK_TAGS = {
    "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "section", "article", "main", "td", "th", "dt", "dd", "hr",
}
# 본문 후보로 평가할 컨테이너 태그
CANDIDATE_TAGS = {"article", "main", "section", "div", "td"}

# 기사 본문 영역에 흔히 쓰이는 id·class 패턴 (한국 언론사·지자체 포털 포함)
STRONG_BODY_RE = re.compile(
    r"(?:article[_-]?(?:body|text|txt|cont|content|view)"
    r"|view[_-]?(?:cont|content|con|body|article|text|txt)"
    r"|news[_-]?(?:body|cont|content|text|txt|area|view)"
    r"|(?:body|post|entry|story|detail|board|bbs)[_-]?(?:cont|content|body|text|view)"
    r"|cont_cont|bod_view|vcontent|fontszarea|articlebody|articletext"
    r"|newsbody|newscontent|viewcont)",
    re.I,
)

# 메뉴·댓글·관련기사·광고 등 본문 밖 노이즈 영역을 가리키는 id·class 패턴
NOISE_RE = re.compile(
    r"(?:^|[\s_-])(?:gnb|lnb|snb|nav|navbar|menu|sitemap|breadcrumb|footer|copyright|"
    r"sidebar|aside|comment|comments|reply|related|relation|recommend|ranking|popular|"
    r"share|sns|social|banner|ads|advert|popup|modal|login|byline|reporter|journalist|"
    r"writer|caption|toolbar|paging|pagination|hashtag|taglist|prevnext)(?:$|[\s_-])"
    r"|ad[_-]|[_-]ad(?:$|[\s_-])|news[_-]?list|more[_-]?news|hot[_-]?news"
    r"|best[_-]?news|photo[_-]?desc|img[_-]?desc",
    re.I,
)

# 한국어·일반 문장 종결 신호 (메뉴 목록 대신 실제 기사 문장을 고르기 위한 가중치)
SENTENCE_END_RE = re.compile(r"(?:[다요까죠]\.|[다요까죠][\"'”’]|\.\s)")
JSONLD_SCRIPT_RE = re.compile(
    r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.S | re.I,
)
META_TAG_RE = re.compile(r"<meta\s+[^>]+>", re.I)
ATTR_RE = re.compile(r"([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
HTML_TAG_HINT_RE = re.compile(r"<(?:html|body|div|p|article|main|section|meta)\b", re.I)

# 본문 컨테이너 판정 임계값
STRONG_MAX_LINK_DENSITY = 0.30    # 본문 후보의 최대 링크 텍스트 비율
ARTICLE_MAX_LINK_DENSITY = 0.35   # <article>/<main>의 최대 링크 텍스트 비율
GENERIC_MAX_LINK_DENSITY = 0.25   # 일반 컨테이너의 최대 링크 텍스트 비율
TIGHTER_CHILD_MIN_CHARS = 150     # 안쪽 본문 블록이 이 길이를 넘으면 바깥 래퍼보다 우선
TIGHTER_CHILD_MIN_RATIO = 0.50    # 또는 바깥 블록 비링크 텍스트의 절반 이상이면 안쪽 우선
GENERIC_MIN_CHARS_NO_SENT = 150   # 문장 부호가 없을 때 일반 컨테이너로 인정할 최소 길이
PARAGRAPH_MIN_CHARS = 20          # <p> 합치기 대체 경로에서 채택할 최소 문단 길이
SENTENCE_SCORE_WEIGHT = 40        # 문장 종결 1개당 가산 점수


def _normalize_charset(charset: str) -> str:
    """인코딩 이름을 Python codecs에서 안전하게 쓸 표준 이름으로 정리한다."""
    cleaned = (charset or "").strip().strip("\"'").lower()
    if cleaned in KOREAN_LEGACY_CHARSETS:
        return "cp949"
    if cleaned == "utf8":
        return "utf-8"
    return cleaned


def decode_html_bytes(content: bytes, content_type: str = "") -> str:
    """HTML 바이트를 UTF-8 / EUC-KR(CP949) 인코딩에 맞춰 깨짐 없이 디코딩한다.

    1. HTTP Content-Type 헤더의 charset(단, latin-1 기본값 제외)
    2. HTML 앞부분의 <meta charset=...> 선언
    3. UTF-8 엄격 디코딩 → CP949(EUC-KR 확장) 엄격 디코딩
    4. 마지막 안전망: 교체 문자 허용 디코딩
    """
    if not content:
        return ""

    candidates: list[str] = []

    header_match = CONTENT_TYPE_CHARSET_RE.search(content_type or "")
    header_cs = _normalize_charset(header_match.group(1)) if header_match else ""
    if header_cs and header_cs not in WEAK_CHARSETS:
        candidates.append(header_cs)

    head_latin = content[:META_CHARSET_SCAN_BYTES].decode("latin-1", errors="ignore")
    meta_match = META_CHARSET_RE.search(head_latin)
    if meta_match:
        meta_cs = _normalize_charset(meta_match.group(1))
        if meta_cs and meta_cs not in candidates:
            candidates.append(meta_cs)

    for fallback_cs in ("utf-8", "cp949"):
        if fallback_cs not in candidates:
            candidates.append(fallback_cs)

    for encoding in candidates:
        try:
            return content.decode(encoding, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue

    # 엄격 디코딩이 모두 실패해도 크래시 없이 최대한 읽는다
    for encoding in candidates:
        try:
            return content.decode(encoding, errors="replace")
        except LookupError:
            continue
    return content.decode("utf-8", errors="replace")


def _clean_extracted_text(text: str) -> str:
    """추출한 텍스트에서 보이지 않는 문자와 과도한 공백을 정리한다."""
    text = text.replace("\xa0", " ").replace("\u200b", "").replace("\ufeff", "")
    lines = []
    for line in text.splitlines():
        normalized = re.sub(r"[ \t\r\f\v]+", " ", line).strip()
        if normalized:
            lines.append(normalized)
    return " ".join(lines)


class _DomNode:
    """본문 후보 계산용 가벼운 DOM 노드"""

    __slots__ = ("tag", "cid", "cls", "items", "is_strong", "is_article")

    def __init__(self, tag: str, cid: str, cls: str):
        self.tag = tag
        self.cid = cid
        self.cls = cls
        self.items: list = []  # (text, is_link) 또는 자식 _DomNode
        ident = f"{cid} {cls}".strip()
        self.is_strong = bool(ident and STRONG_BODY_RE.search(ident))
        self.is_article = tag == "article"


class _ArticleHTMLParser(HTMLParser):
    """노이즈 태그·영역을 걸러내며 본문 후보 트리를 구성하는 HTML 파서"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _DomNode("root", "", "")
        self.node_stack: list[_DomNode] = [self.root]
        self.tag_stack: list[str] = []
        self.skip_start: Optional[int] = None
        self.link_depth: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if tag in VOID_TAGS:
            if self.skip_start is None and tag == "br":
                self.node_stack[-1].items.append(("\n", False))
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs}
        cid = attr_map.get("id", "")
        cls = attr_map.get("class", "")
        ident = f"{cid} {cls}".strip()

        self.tag_stack.append(tag)
        if self.skip_start is not None:
            return

        # 본문 패턴과 겹치지 않는 노이즈 영역만 통째로 건너뛴다
        is_noise_ident = bool(
            ident and NOISE_RE.search(ident) and not STRONG_BODY_RE.search(ident)
        )
        if tag in SKIP_TAGS or is_noise_ident:
            self.skip_start = len(self.tag_stack) - 1
            return

        if tag == "a":
            self.link_depth += 1
        if tag in BLOCK_TAGS:
            self.node_stack[-1].items.append(("\n", False))

        node = _DomNode(tag, cid, cls)
        self.node_stack[-1].items.append(node)
        self.node_stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in VOID_TAGS:
            return

        # 건너뛰기 구간 안의 짝 없는 닫힘 태그가 바깥 블록을 닫지 않도록 경계를 제한한다
        min_idx = self.skip_start if self.skip_start is not None else 0
        found = -1
        for i in range(len(self.tag_stack) - 1, min_idx - 1, -1):
            if self.tag_stack[i] == tag:
                found = i
                break
        if found < 0:
            return

        self.tag_stack = self.tag_stack[:found]
        if self.skip_start is not None:
            if found <= self.skip_start:
                self.skip_start = None
            return

        if tag == "a" and self.link_depth > 0:
            self.link_depth -= 1

        for i in range(len(self.node_stack) - 1, 0, -1):
            if self.node_stack[i].tag == tag:
                self.node_stack = self.node_stack[:i]
                if tag in BLOCK_TAGS:
                    self.node_stack[-1].items.append(("\n", False))
                break

    def handle_data(self, data: str) -> None:
        if self.skip_start is not None or not data:
            return
        self.node_stack[-1].items.append((data, self.link_depth > 0))


def _flatten_node(node: _DomNode) -> tuple[list[str], int]:
    """노드 하위 텍스트 조각과 링크 텍스트 길이를 순서대로 모은다."""
    chunks: list[str] = []
    link_len = 0
    for item in node.items:
        if isinstance(item, _DomNode):
            sub_chunks, sub_link = _flatten_node(item)
            chunks.extend(sub_chunks)
            link_len += sub_link
        else:
            text, is_link = item
            chunks.append(text)
            if is_link:
                link_len += len(text.strip())
    return chunks, link_len


def _extract_jsonld_article_body(html_text: str) -> str:
    """JSON-LD 구조화 데이터에 articleBody가 들어 있으면 추출한다."""
    for raw in JSONLD_SCRIPT_RE.findall(html_text):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue

        queue: list = parsed if isinstance(parsed, list) else [parsed]
        while queue:
            item = queue.pop(0)
            if isinstance(item, list):
                queue.extend(item)
                continue
            if not isinstance(item, dict):
                continue
            body = item.get("articleBody")
            if isinstance(body, str):
                cleaned = _clean_extracted_text(body)
                if len(cleaned) >= MIN_CONTENT_LENGTH:
                    return cleaned
            graph = item.get("@graph")
            if isinstance(graph, list):
                queue.extend(graph)
    return ""


def _extract_meta_description(html_text: str) -> str:
    """og:description / description 메타 태그에서 요약문을 찾는다."""
    candidates: dict[str, str] = {}
    for tag_str in META_TAG_RE.findall(html_text):
        attrs = {
            name.lower(): (v1 or v2)
            for name, v1, v2 in ATTR_RE.findall(tag_str)
        }
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        content = unescape_html_repeatedly(attrs.get("content", ""))
        if key in ("og:description", "twitter:description", "description") and content:
            candidates[key] = _clean_extracted_text(content)

    for key in ("og:description", "description", "twitter:description"):
        text = candidates.get(key, "")
        if len(text) >= MIN_CONTENT_LENGTH:
            return text
    return ""


def _pick_best_candidate(pool: list[tuple]) -> Optional[tuple]:
    """후보 목록에서 불필요한 바깥 래퍼를 제외하고 가장 본문다운 블록 1개를 고른다."""
    if not pool:
        return None

    filtered = []
    for cand in pool:
        node_id = id(cand[0])
        non_link_len = cand[2]
        has_tighter_child = any(
            node_id in other[5]
            and (
                other[2] >= TIGHTER_CHILD_MIN_CHARS
                or other[2] >= non_link_len * TIGHTER_CHILD_MIN_RATIO
            )
            for other in pool
            if id(other[0]) != node_id
        )
        if not has_tighter_child:
            filtered.append(cand)

    target = filtered or pool
    return max(
        target,
        key=lambda c: c[2] * (1.0 - c[3]) + c[4] * SENTENCE_SCORE_WEIGHT,
    )


def extract_body_from_html(html_text: str) -> str:
    """기사 웹페이지 HTML에서 메뉴·스크립트를 제거하고 본문 텍스트만 추출한다."""
    if not html_text or not html_text.strip():
        return ""

    # HTML 구조가 없는 순수 텍스트 응답이면 공백만 정리해 반환한다
    if not HTML_TAG_HINT_RE.search(html_text):
        return _clean_extracted_text(html_text)

    parser = _ArticleHTMLParser()
    parser.feed(html_text)
    parser.close()

    candidates: list[tuple] = []
    paragraphs: list[str] = []

    def walk(node: _DomNode, ancestors: list[int]) -> None:
        if node.tag in CANDIDATE_TAGS:
            chunks, link_len = _flatten_node(node)
            text = _clean_extracted_text("".join(chunks))
            total = len(text)
            if total >= MIN_CONTENT_LENGTH:
                link_density = link_len / total
                non_link = max(0, total - link_len)
                if link_density <= ARTICLE_MAX_LINK_DENSITY and non_link >= MIN_CONTENT_LENGTH:
                    sentences = len(SENTENCE_END_RE.findall(text))
                    candidates.append(
                        (node, text, non_link, link_density, sentences, set(ancestors))
                    )
        elif node.tag == "p":
            chunks, link_len = _flatten_node(node)
            text = _clean_extracted_text("".join(chunks))
            if len(text) >= PARAGRAPH_MIN_CHARS and (link_len / len(text)) <= STRONG_MAX_LINK_DENSITY:
                paragraphs.append(text)

        next_ancestors = ancestors + [id(node)]
        for item in node.items:
            if isinstance(item, _DomNode):
                walk(item, next_ancestors)

    walk(parser.root, [])

    # 1순위: 기사 본문 id/class 패턴이 일치하는 컨테이너
    strong = [c for c in candidates if c[0].is_strong and c[3] <= STRONG_MAX_LINK_DENSITY]
    best = _pick_best_candidate(strong)
    if best:
        return best[1]

    # 2순위: <article> 또는 <main> 시맨틱 컨테이너
    semantic = [c for c in candidates if c[0].is_article or c[0].tag == "main"]
    best = _pick_best_candidate(semantic)
    if best:
        return best[1]

    # 3순위: 링크 비율이 낮고 문장 구조가 있는 일반 블록 컨테이너
    generic = [
        c for c in candidates
        if c[3] <= GENERIC_MAX_LINK_DENSITY
        and (c[4] >= 1 or c[2] >= GENERIC_MIN_CHARS_NO_SENT)
    ]
    best = _pick_best_candidate(generic)
    if best:
        return best[1]

    # 4순위: JSON-LD articleBody
    jsonld_body = _extract_jsonld_article_body(html_text)
    if jsonld_body:
        return jsonld_body

    # 5순위: 본문 <p> 문단 모음
    joined_paragraphs = " ".join(paragraphs)
    if len(joined_paragraphs) >= MIN_CONTENT_LENGTH:
        return joined_paragraphs

    # 6순위: 메타 설명문 (최소 길이 충족 시)
    return _extract_meta_description(html_text)


def _short_direct_error(text: str) -> str:
    """직접 읽기 오류 응답을 로그용으로 짧게 한 줄로 정리한다."""
    return re.sub(r"\s+", " ", text or "").strip()[:DIRECT_ERROR_SNIPPET_LENGTH]


def _get_direct_response(
    url: str,
    client: httpx.Client,
    legacy_ssl: bool = False,
    legacy_client: Optional[httpx.Client] = None,
) -> httpx.Response:
    """기사 페이지를 직접 GET 요청한다 (구형 SSL·중간 인증서 서버 자동 대응)."""
    if legacy_ssl:
        if legacy_client is not None:
            return legacy_client.get(
                url, headers=DIRECT_HEADERS, timeout=DIRECT_FETCH_TIMEOUT
            )
        return httpx.get(
            url,
            headers=DIRECT_HEADERS,
            timeout=DIRECT_FETCH_TIMEOUT,
            follow_redirects=True,
            verify=_legacy_ssl_context(),
        )

    try:
        return client.get(url, headers=DIRECT_HEADERS, timeout=DIRECT_FETCH_TIMEOUT)
    except httpx.ConnectError as e:
        msg = str(e)
        if "DH_KEY_TOO_SMALL" in msg:
            if legacy_client is not None:
                return legacy_client.get(
                    url, headers=DIRECT_HEADERS, timeout=DIRECT_FETCH_TIMEOUT
                )
            return httpx.get(
                url,
                headers=DIRECT_HEADERS,
                timeout=DIRECT_FETCH_TIMEOUT,
                follow_redirects=True,
                verify=_legacy_ssl_context(),
            )
        cert_file = _extra_cert_file_for(url)
        if cert_file and "CERTIFICATE_VERIFY_FAILED" in msg:
            return httpx.get(
                url,
                headers=DIRECT_HEADERS,
                timeout=DIRECT_FETCH_TIMEOUT,
                follow_redirects=True,
                verify=_ssl_context_with_intermediate(cert_file),
            )
        raise


def build_browser_retry_headers(url: str) -> dict[str, str]:
    """직접 읽기 403·일시 연결 오류 재시도용 일반 브라우저 헤더를 구성한다."""
    parsed = urlparse(url or "")
    referer = (
        f"{parsed.scheme}://{parsed.netloc}/"
        if parsed.scheme and parsed.netloc
        else "https://www.google.com/"
    )
    return {
        "User-Agent": DIRECT_BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": referer,
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
    }


# 원문 HTML 메타 태그에서 최초 작성일을 찾을 키 목록 (수정일 modified_time 제외)
PUBLISHED_DATE_META_KEYS: tuple[str, ...] = (
    "article:published_time",
    "og:article:published_time",
    "pubdate",
    "publishdate",
    "publish_date",
    "dcterms.created",
    "dcterms.issued",
    "og:regdate",
    "regdate",
)
_ISO_OR_SLASH_DATE_RE = re.compile(
    r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})"
)
_COMPACT_DATE_RE = re.compile(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)")


def _parse_published_date_value(raw_value: str) -> Optional[datetime]:
    """메타·JSON-LD 날짜 문자열(ISO-8601, YYYY.MM.DD, YYYYMMDD)을 2000년대 datetime으로 파싱한다."""
    text = (raw_value or "").strip()
    if not text:
        return None
    for pattern in (_ISO_OR_SLASH_DATE_RE, _COMPACT_DATE_RE):
        match = pattern.search(text)
        if not match:
            continue
        try:
            year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
            if 2000 <= year <= 2100:
                return datetime(year, month, day)
        except ValueError:
            continue
    return None


def extract_published_date_from_html(html_text: str) -> Optional[datetime]:
    """기사 HTML의 메타 태그·JSON-LD·명시적 작성일 표기에서 최초 작성일을 추출한다.

    - 1순위: <meta property/name="article:published_time" / "pubdate" / "og:regdate" 등>
    - 2순위: JSON-LD datePublished / dateCreated
    - 3순위: 본문 내 명시적 '입력 YYYY-MM-DD'·'등록 YYYY.MM.DD' 표기
    - 1900년대 역사 연도나 본문 속 일반 통계 연도는 추출하지 않는다.
    """
    if not html_text:
        return None

    # 1순위: <meta> 작성일 태그
    meta_dates: dict[str, datetime] = {}
    for tag_str in META_TAG_RE.findall(html_text):
        attrs = {
            name.lower(): (v1 or v2)
            for name, v1, v2 in ATTR_RE.findall(tag_str)
        }
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        if key in PUBLISHED_DATE_META_KEYS:
            parsed_dt = _parse_published_date_value(attrs.get("content", ""))
            if parsed_dt is not None and key not in meta_dates:
                meta_dates[key] = parsed_dt
    for key in PUBLISHED_DATE_META_KEYS:
        if key in meta_dates:
            return meta_dates[key]

    # 2순위: JSON-LD datePublished / dateCreated
    for raw in JSONLD_SCRIPT_RE.findall(html_text):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        queue: list = parsed if isinstance(parsed, list) else [parsed]
        while queue:
            item = queue.pop(0)
            if isinstance(item, list):
                queue.extend(item)
                continue
            if not isinstance(item, dict):
                continue
            for field in ("datePublished", "dateCreated"):
                val = item.get(field)
                if isinstance(val, str):
                    parsed_dt = _parse_published_date_value(val)
                    if parsed_dt is not None:
                        return parsed_dt
            graph = item.get("@graph")
            if isinstance(graph, list):
                queue.extend(graph)

    # 3순위: 페이지 텍스트 내 명시적 입력/등록/작성일 표기
    plain_head = re.sub(r"<[^>]+>", " ", html_text[:20000])
    plain_head = re.sub(r"\s+", " ", plain_head)
    return extract_explicit_date_from_text(plain_head)


def _extract_body_from_response(
    response: httpx.Response,
    out_meta: Optional[dict] = None,
) -> tuple[str, str, str]:
    """HTTP 응답의 상태·Content-Type을 확인하고 HTML에서 본문을 추출한다."""
    if not response.is_success:
        detail = f"HTTP {response.status_code}"
        snippet = _short_direct_error(
            decode_html_bytes(response.content, response.headers.get("content-type", ""))
        )
        reason = f"{detail} {snippet}".strip()
        return "", "error", reason

    content_type = (response.headers.get("content-type") or "").lower()
    if content_type and not any(ct in content_type for ct in ALLOWED_CONTENT_TYPES):
        short_ct = content_type.split(";")[0].strip()
        return "", "error", f"HTML 아님({short_ct})"

    html_text = decode_html_bytes(response.content, content_type)
    if out_meta is not None:
        pub_dt = extract_published_date_from_html(html_text)
        if pub_dt is not None:
            out_meta["published_at"] = pub_dt
    body = extract_body_from_html(html_text)
    return body, "ok", ""


def fetch_body_directly(
    url: str,
    client: httpx.Client,
    legacy_ssl: bool = False,
    legacy_client: Optional[httpx.Client] = None,
    out_meta: Optional[dict] = None,
) -> tuple[str, str, str]:
    """기사 URL에 직접 접속해 HTML에서 본문을 추출한다.

    Args:
        url: 원본 기사 URL
        client: 재사용할 httpx 클라이언트
        legacy_ssl: 민중의소리 등 구형 SSL 서버 여부
        legacy_client: 구형 SSL 서버용 재사용 클라이언트 (선택)
        out_meta: 넘기면 원문 HTML에서 추출한 published_at 등 메타 정보를 채워 돌려준다 (선택)

    Returns:
        (본문 텍스트, 상태 라벨, 실패 이유)
        - 성공: (본문, "ok", "")
        - 실패: ("", "error", "HTTP 403 ..." / "시간초과(15초)" / "연결 오류(ConnectError)" 등)
    """
    try:
        response = _get_direct_response(
            url, client, legacy_ssl=legacy_ssl, legacy_client=legacy_client
        )
    except httpx.TimeoutException:
        return "", "error", f"시간초과({DIRECT_FETCH_TIMEOUT}초)"
    except httpx.HTTPError as e:
        return "", "error", f"연결 오류({type(e).__name__})"
    except Exception as e:
        return "", "error", f"알 수 없는 오류({type(e).__name__})"

    return _extract_body_from_response(response, out_meta=out_meta)


def fetch_body_directly_with_browser_headers(
    url: str,
    client: Optional[httpx.Client] = None,
    *,
    legacy_ssl: bool = False,
    timeout: float = DIRECT_RETRY_TIMEOUT,
    out_meta: Optional[dict] = None,
) -> tuple[str, str, str]:
    """일반 브라우저 헤더와 HTTP/1.1 설정으로 기사 URL에 1회 직접 읽기 재시도를 수행한다.

    기존 직접 읽기가 HTTP 403 또는 일시 연결 오류(RemoteProtocolError 등)로 실패하고
    Jina 보조까지 차단된 경우, 짧은 타임아웃(기본 8초)으로 새 HTTP/1.1 요청을 1회만 시도한다.
    테스트에서 MockTransport 클라이언트가 전달되면 외부 네트워크 없이 해당 transport를 재사용한다.
    """
    headers = build_browser_retry_headers(url)
    mock_transport = (
        getattr(client, "_transport", None)
        if client is not None and isinstance(getattr(client, "_transport", None), httpx.MockTransport)
        else None
    )

    try:
        if mock_transport is not None:
            with httpx.Client(
                transport=mock_transport,
                http2=False,
                follow_redirects=True,
            ) as retry_client:
                response = retry_client.get(url, headers=headers, timeout=timeout)
        else:
            verify = _legacy_ssl_context() if legacy_ssl else True
            try:
                with httpx.Client(
                    http2=False,
                    follow_redirects=True,
                    verify=verify,
                ) as retry_client:
                    response = retry_client.get(url, headers=headers, timeout=timeout)
            except httpx.ConnectError as e:
                msg = str(e)
                if not legacy_ssl and "DH_KEY_TOO_SMALL" in msg:
                    with httpx.Client(
                        http2=False,
                        follow_redirects=True,
                        verify=_legacy_ssl_context(),
                    ) as retry_client:
                        response = retry_client.get(url, headers=headers, timeout=timeout)
                else:
                    cert_file = _extra_cert_file_for(url)
                    if cert_file and "CERTIFICATE_VERIFY_FAILED" in msg:
                        with httpx.Client(
                            http2=False,
                            follow_redirects=True,
                            verify=_ssl_context_with_intermediate(cert_file),
                        ) as retry_client:
                            response = retry_client.get(url, headers=headers, timeout=timeout)
                    else:
                        raise
    except httpx.TimeoutException:
        return "", "error", f"시간초과({timeout}초)"
    except httpx.HTTPError as e:
        return "", "error", f"연결 오류({type(e).__name__})"
    except Exception as e:
        return "", "error", f"알 수 없는 오류({type(e).__name__})"

    return _extract_body_from_response(response, out_meta=out_meta)
