"""
[시험 스크립트] 저장된 분류 결과와 지금 분류 모델의 결과 비교

운영 파이프라인과 무관하다 (텔레그램 발송·DB 쓰기 없음). state/seen.db에 저장된 과거 기사를
지금 코드의 분류기로 다시 분류하고 같은 키워드·신뢰 매체 가산까지 적용해, 발송 결정이 얼마나 달라지는지 잰다.

실행: python scripts/compare_classify.py [표본 수, 기본 200]
출력: 화면 요약 + logs/classify_compare_YYYYMMDD_HHMM.md (불일치 목록 포함)
"""

import os
import random
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import anthropic  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from src.classify import classify_article  # noqa: E402
from src.claude_api import CLASSIFY_MODEL  # noqa: E402
from src.collect import Article, load_feeds  # noqa: E402
from src.keyword_boost import apply_keyword_boost, apply_trusted_boost  # noqa: E402
from src.main import calculate_cost  # noqa: E402

DB_PATH = ROOT / "state" / "seen.db"
DEFAULT_SAMPLE_SIZE = 200
SEND_THRESHOLD = 4      # 발송 기준 중요도
RECENT_LIMIT = 3000     # 최근 기사 중에서만 뽑는다
CONCURRENCY = 6


def load_sample(size: int) -> list[sqlite3.Row]:
    """표본 추출 — 발송 경계(3·4·5점)와 정당 기사를 절반 이상 섞는다."""
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "select title, summary, source, url, category, importance from articles "
        "where category != '' order by id desc limit ?", (RECENT_LIMIT,)
    ).fetchall()
    conn.close()

    key = [r for r in rows
           if r["importance"] >= 3 or r["category"] in ("justice_party", "allied_parties")]
    rest = [r for r in rows if r not in key]
    random.seed(42)  # 다시 돌려도 같은 표본
    picked = random.sample(key, min(len(key), size * 2 // 3))
    return picked + random.sample(rest, min(len(rest), size - len(picked)))


def main() -> None:
    load_dotenv(ROOT / ".env")
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        sys.exit("ANTHROPIC_API_KEY가 .env에 없습니다")

    size = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SAMPLE_SIZE
    sample = load_sample(size)
    client = anthropic.Anthropic(api_key=api_key)
    trusted = {f["name"] for f in load_feeds() if f.get("trusted", True) is True}

    def run(row: sqlite3.Row) -> tuple[sqlite3.Row, Article, dict]:
        art = Article(title=row["title"], url=row["url"], source=row["source"],
                      summary=row["summary"] or "")
        result = classify_article(art, client)
        for name in ("category", "importance", "scope", "response_needed", "classified_ok"):
            setattr(art, name, result[name])
        apply_trusted_boost(apply_keyword_boost([art]), trusted)  # 저장된 점수도 가산 후 값이라 같은 조건으로 맞춘다
        return row, art, result

    with ThreadPoolExecutor(CONCURRENCY) as pool:
        results = list(pool.map(run, sample))

    ok = [(r, a) for r, a, res in results if res["classified_ok"]]
    n = len(ok)
    if not n:
        sys.exit("모두 분류에 실패했습니다. 키와 크레딧을 확인하세요")
    cost = calculate_cost(sum(x[2]["tokens_in"] for x in results),
                          sum(x[2]["tokens_out"] for x in results), 0, 0)

    def sends(importance: int) -> bool:
        return importance >= SEND_THRESHOLD

    same_cat = sum(r["category"] == a.category for r, a in ok)
    near = sum(abs(r["importance"] - a.importance) <= 1 for r, a in ok)
    same_send = sum(sends(r["importance"]) == sends(a.importance) for r, a in ok)
    newly_sent = sum(not sends(r["importance"]) and sends(a.importance) for r, a in ok)
    newly_cut = sum(sends(r["importance"]) and not sends(a.importance) for r, a in ok)

    lines = [
        f"# 분류 비교: 저장된 결과 vs {CLASSIFY_MODEL} ({datetime.now():%Y-%m-%d %H:%M})",
        "",
        f"- 표본 {len(sample)}건 중 성공 {n}건",
        f"- 카테고리 일치: {same_cat}/{n} ({same_cat / n:.0%})",
        f"- 중요도 ±1점 이내: {near}/{n} ({near / n:.0%})",
        f"- 발송 여부 일치(4점 경계): {same_send}/{n} ({same_send / n:.0%})",
        f"- 새로 발송될 기사 {newly_sent}건 / 빠질 기사 {newly_cut}건",
        f"- 시험 비용: ${cost:.4f}",
        "",
        "| 제목 | 출처 | 저장된 결과 | 새 결과 |",
        "|---|---|---|---|",
    ]
    for r, a in ok:
        if r["category"] != a.category or sends(r["importance"]) != sends(a.importance):
            title = r["title"][:45].replace("|", "/")
            lines.append(f"| {title} | {r['source']} | {r['category']} {r['importance']}점 "
                         f"| {a.category} {a.importance}점 |")

    out = ROOT / "logs" / f"classify_compare_{datetime.now():%Y%m%d_%H%M}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:8]))
    print(f"\n전체 보고서: {out}")


if __name__ == "__main__":
    main()
