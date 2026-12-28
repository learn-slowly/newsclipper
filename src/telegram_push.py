"""
텔레그램 발송 모듈

섹션별로 정리된 브리핑 메시지를 텔레그램 비공개 채널에 발송한다.
4096자 제한을 고려해 섹션 경계에서 자동 분할한다.
"""

import html
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from loguru import logger

from src import LOW_CONTENT_MARKER
from src.collect import Article
from src.section_builder import ArticleGroup, Section


# 텔레그램 메시지 최대 길이
MAX_MESSAGE_LENGTH = 4096

# 주간 보고서 구분선 (마크다운 --- 대체)
WEEKLY_DIVIDER = "──────────"
# 텔레그램 HTML로 변환하기 전 기존 <b>/<strong> 태그를 정규화하는 패턴 (같은 줄 내 닫힘 쌍만 허용)
_INLINE_HTML_BOLD_RE = re.compile(r"<(?:b|strong)>(.+?)</(?:b|strong)>", re.IGNORECASE)
# 마크다운 구분선(---, ***, ___ 등) 판별 패턴
_MARKDOWN_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
# 마크다운 제목(# ~ ######) 판별 패턴
_MARKDOWN_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.+?)\s*#*\s*$")
_MARKDOWN_BARE_HEADING_RE = re.compile(r"^\s*#{1,6}\s*$")
# 마크다운 불릿(- 또는 *) 판별 패턴
_MARKDOWN_BULLET_RE = re.compile(r"^(\s*)[-*]\s+")
# 마크다운 굵게(**...**, __...__) 및 인라인 코드(`...`) 패턴
_MARKDOWN_BOLD_ASTERISK_RE = re.compile(r"\*\*(.+?)\*\*")
_MARKDOWN_BOLD_UNDER_RE = re.compile(r"(?<!\w)__(.+?)__(?!\w)")
_STRAY_UNDER_BOLD_RE = re.compile(r"(?<!\w)__|__(?!\w)")
_MARKDOWN_CODE_RE = re.compile(r"`([^`\n]+)`")


def _format_scope(scope: str) -> str:
    """스코프를 한국어로 변환"""
    return {"gyeongnam": "경남", "national": "전국", "both": "전국+경남"}.get(
        scope, scope
    )


def _sanitize_briefing_text(text: str) -> str:
    """브리핑 제목·라벨용 텍스트에서 마크다운 기호를 제거하고 HTML 특수문자를 이스케이프한다.

    결과는 항상 한 줄이며 HTML 태그를 포함하지 않으므로 <b>...</b>로 안전하게 감쌀 수 있다.
    """
    if not text:
        return ""

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned_lines: list[str] = []
    for raw_line in normalized.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        heading_match = _MARKDOWN_HEADING_RE.match(line)
        if heading_match:
            line = heading_match.group(1)
        else:
            line = _MARKDOWN_BARE_HEADING_RE.sub("", line)

        # 짝이 맞는 마크다운 강조·코드 기호를 벗긴다
        prev = None
        while prev != line:
            prev = line
            line = _MARKDOWN_BOLD_ASTERISK_RE.sub(r"\1", line)
            line = _MARKDOWN_BOLD_UNDER_RE.sub(r"\1", line)
            line = _MARKDOWN_CODE_RE.sub(r"\1", line)

        # 짝이 안 맞는 잔여 마크다운 기호 정리
        line = line.replace("**", "")
        line = _STRAY_UNDER_BOLD_RE.sub("", line)
        line = line.replace("`", "")
        line = line.strip()
        if line:
            cleaned_lines.append(line)

    return html.escape(" ".join(cleaned_lines), quote=False)


def _format_briefing_inline_html(text: str) -> str:
    """브리핑 코멘트·이슈 맥락 텍스트를 텔레그램 HTML로 안전하게 변환한다.

    마크다운 기호(**, __, ###, `)를 텔레그램 HTML 태그로 바꾸거나 정리하고,
    짝이 안 맞는 잔여 마크다운 기호도 남기지 않는다.
    모든 HTML 태그는 한 줄 안에서 완결된다.
    """
    if not text:
        return ""

    converted = _markdown_to_telegram_html(text)
    cleaned_lines: list[str] = []
    for line in converted.split("\n"):
        if _MARKDOWN_BARE_HEADING_RE.match(line):
            continue
        line = line.replace("**", "")
        line = _STRAY_UNDER_BOLD_RE.sub("", line)
        line = line.replace("`", "")
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines).strip()


def _escape_url(url: str) -> str:
    """텔레그램 HTML 모드에서 URL이 깨지지 않고 클릭 가능하도록 이스케이프한다."""
    return html.escape((url or "").strip(), quote=False)


def _format_headline(article: Article) -> str:
    """기사 첫 줄(아이콘·중요도·범위·굵은 제목)을 텔레그램 HTML 형식으로 구성한다."""
    if article.low_content:
        prefix = "⚠️ "
    elif getattr(article, "response_needed", "") == "high":
        prefix = "📢 "
    elif article.importance == 5:
        prefix = "🔥 "
    else:
        prefix = ""

    scope_label = _sanitize_briefing_text(_format_scope(article.scope))
    safe_title = _sanitize_briefing_text(article.title)
    title_html = f"<b>{safe_title}</b>" if safe_title else ""
    title_suffix = (
        f" {html.escape(LOW_CONTENT_MARKER, quote=False)}"
        if article.low_content
        else ""
    )
    return f"{prefix}[{article.importance}|{scope_label}] {title_html}{title_suffix}"


def _format_statement_block(statement) -> str:
    """대응 필요(high) 기사 하단의 참고 논평 안내 블록을 텔레그램 HTML 형식으로 만든다."""
    if statement:
        safe_title = _sanitize_briefing_text(statement.title)
        safe_date = _sanitize_briefing_text(statement.date)
        safe_link = _escape_url(statement.link)
        return (
            f"\n   📌 참고 논평: {safe_title} ({safe_date})"
            f"\n      {safe_link}"
        )
    return "\n   📌 중앙당 참고 논평 없음 — 도당 자체 대응 검토"


def _format_article(article: Article, statement=None) -> str:
    """단일 기사를 텔레그램 HTML 메시지 포맷으로 변환"""
    line = _format_headline(article)

    # 이슈 경과 맥락 표시
    if article.ongoing_context:
        context_html = _format_briefing_inline_html(article.ongoing_context)
        if context_html:
            line += "\n   " + context_html.replace("\n", "\n   ")

    # AI 코멘트가 있으면 추가
    if article.ai_comment:
        comment_html = _format_briefing_inline_html(article.ai_comment)
        if comment_html:
            line += "\n   → " + comment_html.replace("\n", "\n   ")

    line += f"\n   {_escape_url(article.url)}"
    # 대응 필요(high) 기사에 중앙당 논평 표시
    if getattr(article, "response_needed", "") == "high":
        line += _format_statement_block(statement)

    return line


def _format_group(group: ArticleGroup, statement=None) -> str:
    """기사 그룹을 텔레그램 HTML 메시지 포맷으로 변환

    대표 기사: 제목 + 코멘트 + 링크
    관련 기사: 출처명 + 링크만 간략히
    statement: 매칭된 중앙당 논평 (있으면 표시)
    """
    primary = group.primary
    line = _format_headline(primary)

    # 이슈 경과 맥락 표시
    if primary.ongoing_context:
        context_html = _format_briefing_inline_html(primary.ongoing_context)
        if context_html:
            line += "\n   " + context_html.replace("\n", "\n   ")

    if primary.ai_comment:
        comment_html = _format_briefing_inline_html(primary.ai_comment)
        if comment_html:
            line += "\n   → " + comment_html.replace("\n", "\n   ")

    line += f"\n   {_escape_url(primary.url)}"
    # 관련 기사가 있으면 출처 + 링크 추가
    if group.related:
        line += f"\n   📎 관련 {len(group.related)}건:"
        for related in group.related:
            safe_source = _sanitize_briefing_text(related.source)
            safe_rel_url = _escape_url(related.url)
            line += f"\n   · [{safe_source}] {safe_rel_url}"

    # 대응 필요(high) 기사에 중앙당 논평 표시
    if getattr(primary, "response_needed", "") == "high":
        line += _format_statement_block(statement)

    return line


def _format_section(section: Section, statement_map: dict | None = None) -> str:
    """단일 섹션을 텔레그램 HTML 메시지 포맷으로 변환"""
    total = len(section.articles)
    group_count = len(section.groups)
    smap = statement_map or {}
    safe_emoji = _sanitize_briefing_text(section.emoji)
    safe_name = _sanitize_briefing_text(section.name)

    # 그룹이 있으면 이슈 수로 표시
    if group_count < total:
        header = f"<b>{safe_emoji} {safe_name} ({group_count}건의 이슈, {total}건 기사)</b>"
    else:
        header = f"<b>{safe_emoji} {safe_name} ({total}건)</b>"

    # 소제목이 있는 섹션(경남 시군 소식): 📍 지역별로 나눠서 보여줌
    if section.subsections:
        blocks = []
        for region, groups in section.subsections:
            region_total = sum(len(g.all_articles) for g in groups)
            safe_region = _sanitize_briefing_text(region)
            body = "\n\n".join(
                _format_group(g, smap.get(g.primary.url)) for g in groups
            )
            blocks.append(f"<b>📍 {safe_region} ({region_total}건)</b>\n{body}")
        items_text = "\n\n".join(blocks)
    # 그룹 기반으로 포맷
    elif section.groups:
        items_text = "\n\n".join(
            _format_group(g, smap.get(g.primary.url))
            for g in section.groups
        )
    else:
        items_text = "\n\n".join(
            _format_article(a, smap.get(a.url)) for a in section.articles
        )

    return f"{header}\n{items_text}"


def format_briefing(
    sections: list[Section],
    total_collected: int,
    statement_map: dict | None = None,
) -> str:
    """전체 브리핑 메시지 생성 (텔레그램 HTML 형식)

    statement_map: 기사 URL → Statement 매칭 (없으면 빈 dict)
    """
    tz = ZoneInfo(os.getenv("TIMEZONE", "Asia/Seoul"))
    now = datetime.now(tz)
    today = now.strftime("%Y-%m-%d (%a)")
    total_selected = sum(len(s.articles) for s in sections)

    # 오전/저녁 구분 (정오 기준, KST)
    time_label = "아침" if now.hour < 12 else "저녁"

    header = (
        f"<b>📰 경남도당 {time_label} 브리핑 | {today}</b>\n"
        f"오늘 총 {total_collected}건 중 {total_selected}건 선별"
    )

    section_texts = [_format_section(s, statement_map) for s in sections]

    return header + "\n\n" + "\n\n".join(section_texts)


def format_alert_message(articles: list[Article]) -> str:
    """속보 전용 텔레그램 메시지 생성"""
    tz = ZoneInfo(os.getenv("TIMEZONE", "Asia/Seoul"))
    now = datetime.now(tz)
    time_str = now.strftime("%Y-%m-%d %H:%M")

    header = f"🚨 [속보] 중요 뉴스 긴급 알림 | {time_str}"

    items = []
    for a in articles:
        scope_label = _format_scope(a.scope)
        item = f"🔥 [{a.importance}|{scope_label}] [{a.source}] {a.title}"
        if a.summary:
            # summary의 첫 100자만 간략히
            short_sum = a.summary.strip().replace("\n", " ")
            if len(short_sum) > 100:
                short_sum = short_sum[:100] + "..."
            item += f"\n   → {short_sum}"
        if a.ongoing_context:
            item += f"\n   {a.ongoing_context}"
        item += f"\n   {a.url}"
        items.append(item)

    return header + "\n\n" + "\n\n".join(items)


def _markdown_to_telegram_html(text: str) -> str:
    """AI가 생성한 마크다운 텍스트를 텔레그램 HTML 형식으로 안전하게 변환한다.

    모든 <b>/<code> 태그는 한 줄 안에서 열고 닫히도록 변환하므로
    split_message의 문단/줄 단위 분할 시 HTML 태그가 중간에 깨지지 않는다.
    """
    if not text:
        return ""

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    # AI가 이미 <b>...</b>를 출력한 경우에도 내부 특수문자(<, >, &)가 안전하게
    # 이스케이프되도록 먼저 **...**로 통일한 뒤 html.escape를 거친다.
    normalized = _INLINE_HTML_BOLD_RE.sub(r"**\1**", normalized)
    escaped = html.escape(normalized, quote=False)

    converted_lines: list[str] = []
    for raw_line in escaped.split("\n"):
        if _MARKDOWN_HR_RE.match(raw_line):
            converted_lines.append(WEEKLY_DIVIDER)
            continue

        heading_match = _MARKDOWN_HEADING_RE.match(raw_line)
        if heading_match:
            heading_text = heading_match.group(1)
            heading_text = _MARKDOWN_BOLD_ASTERISK_RE.sub(r"\1", heading_text)
            heading_text = _MARKDOWN_BOLD_UNDER_RE.sub(r"\1", heading_text)
            converted_lines.append(f"<b>{heading_text}</b>")
            continue

        line = _MARKDOWN_BULLET_RE.sub(r"\1• ", raw_line)
        line = _MARKDOWN_BOLD_ASTERISK_RE.sub(r"<b>\1</b>", line)
        line = _MARKDOWN_BOLD_UNDER_RE.sub(r"<b>\1</b>", line)
        line = _MARKDOWN_CODE_RE.sub(r"<code>\1</code>", line)
        converted_lines.append(line)

    result = "\n".join(converted_lines)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def format_weekly_summary_message(
    summary_text: str, start_date: str, end_date: str, total_articles: int
) -> str:
    """주간 요약 보고서 메시지 생성 (텔레그램 HTML 형식)"""
    safe_start = html.escape(start_date, quote=False)
    safe_end = html.escape(end_date, quote=False)
    header = (
        f"<b>📊 [주간 브리핑] 경남도당 이슈 주간 리포트</b>\n"
        f"📅 {safe_start} ~ {safe_end} (수집 총 {total_articles}건)"
    )
    body = _markdown_to_telegram_html(summary_text)
    if not body:
        return header
    return header + "\n\n" + body

def split_message(text: str) -> list[str]:
    """텔레그램 4096자 제한에 맞게 메시지 분할

    \n\n(섹션) -> \n(줄) -> 글자 수 하드 컷 순으로 4096자 제한 준수
    """
    if len(text) <= MAX_MESSAGE_LENGTH:
        return [text]

    def _split_chunk(chunk: str, sep: str, next_sep: str | None) -> list[str]:
        if len(chunk) <= MAX_MESSAGE_LENGTH:
            return [chunk]
        res = []
        subparts = chunk.split(sep)
        curr = ""
        for p in subparts:
            if len(p) > MAX_MESSAGE_LENGTH:
                if curr:
                    res.append(curr)
                    curr = ""
                if next_sep is not None:
                    res.extend(_split_chunk(p, next_sep, None))
                else:
                    for i in range(0, len(p), MAX_MESSAGE_LENGTH):
                        res.append(p[i:i+MAX_MESSAGE_LENGTH])
                continue

            delim = sep if (curr and sep) else ""
            if len(curr) + len(delim) + len(p) > MAX_MESSAGE_LENGTH:
                if curr:
                    res.append(curr)
                curr = p
            else:
                curr = curr + delim + p if curr else p
        if curr:
            res.append(curr)
        return res

    return _split_chunk(text, "\n\n", "\n")


async def send_telegram(
    text: str,
    bot_token: str,
    channel_id: str,
    parse_mode: str | None = None,
) -> bool:
    """텔레그램 메시지 발송

    Args:
        text: 발���할 메시지
        bot_token: 텔레그램 봇 토큰
        channel_id: 채널 ID

    Returns:
        발송 성공 여부
    """
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    messages = split_message(text)
    failed = 0

    async with httpx.AsyncClient() as client:
        for i, msg in enumerate(messages):
            payload = {
                "chat_id": channel_id,
                "text": msg,
                "disable_web_page_preview": True,
            }
            if parse_mode:
                payload["parse_mode"] = parse_mode

            try:
                response = await client.post(url, json=payload, timeout=30)

                if response.status_code != 200:
                    body = response.text
                    logger.error(
                        f"텔레그램 발송 실패 ({i+1}/{len(messages)}): "
                        f"HTTP {response.status_code} - {body}\n"
                        f"메시지 길이: {len(msg)}자"
                    )
                    failed += 1
                    continue

                data = response.json()
                if not data.get("ok"):
                    logger.error(f"텔레그램 API 오류 ({i+1}/{len(messages)}): {data}")
                    failed += 1
                    continue

            except Exception as e:
                logger.error(f"텔레그램 발송 오류 ({i+1}/{len(messages)}): {e}")
                failed += 1
                continue

    if failed:
        logger.warning(f"텔레그램 발송: {len(messages)}개 중 {failed}개 실패")
        return failed < len(messages)  # 전부 실패한 경우만 False

    logger.info(f"텔레그램 발송 완료 ({len(messages)}개 메시지)")
    return True


async def send_error_alert(
    error_msg: str,
    bot_token: str,
    admin_user_id: str,
):
    """오류 알림을 관리자에게 DM으로 발송"""
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    text = f"⚠️ clipboard055 오류 알림\n\n{error_msg}"

    async with httpx.AsyncClient() as client:
        try:
            await client.post(
                url,
                json={
                    "chat_id": admin_user_id,
                    "text": text[:MAX_MESSAGE_LENGTH],
                },
                timeout=30,
            )
        except Exception as e:
            logger.error(f"오류 알림 발송 실패: {e}")
