"""
storage.py의 response_needed 저장 및 조회 테스트
"""

import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from src.collect import Article
from src.storage import Storage


def test_storage_response_needed():
    """articles 테이블에 response_needed 저장 및 조회 검증"""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_storage.db"
        storage = Storage(db_path)

        art = Article(
            title="대응 필요 테스트 기사",
            url="https://example.com/test1",
            source="도민일보",
            importance=5,
            category="labor",
            response_needed="high",
        )

        # get_recent_articles는 실행 시점 기준이므로 오늘 날짜로 저장한다
        today = datetime.now().strftime("%Y-%m-%d")
        storage.save_articles([art], briefing_date=today)

        recent = storage.get_recent_articles(days=7)
        assert len(recent) == 1
        assert recent[0]["response_needed"] == "high"
        assert recent[0]["title"] == "대응 필요 테스트 기사"


def _insert_article(conn, url_hash: str, briefing_date: str, text: str = ""):
    conn.execute(
        """INSERT INTO articles
           (url_hash, url, title, source, summary, ai_summary, ai_comment,
            briefing_date, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            url_hash,
            f"https://example.com/{url_hash}",
            f"기사 {url_hash}",
            "도민일보",
            text,
            text,
            text,
            briefing_date,
            f"{briefing_date}T08:00:00",
        ),
    )


def test_prune_removes_old_records_and_vacuums():
    """보존 기간이 지난 기사·중복 기록은 지우고 최근 것은 남긴다"""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_prune.db"
        storage = Storage(db_path)

        today = datetime.now().date()
        old_day = (today - timedelta(days=100)).isoformat()
        recent_day = (today - timedelta(days=3)).isoformat()
        old_seen = (datetime.now() - timedelta(days=100)).isoformat()
        recent_seen = (datetime.now() - timedelta(days=1)).isoformat()

        conn = sqlite3.connect(db_path)
        _insert_article(conn, "old-hash", old_day, "가" * 2000)
        _insert_article(conn, "recent-hash", recent_day, "나" * 2000)
        conn.execute(
            "INSERT INTO seen (url_hash, url, title, first_seen_at) VALUES (?, ?, ?, ?)",
            ("old-hash", "https://example.com/old", "오래된 기사", old_seen),
        )
        conn.execute(
            "INSERT INTO seen (url_hash, url, title, first_seen_at) VALUES (?, ?, ?, ?)",
            ("recent-hash", "https://example.com/recent", "최근 기사", recent_seen),
        )
        conn.execute(
            """INSERT INTO alert_seen (url_hash, url, title, created_at)
               VALUES (?, ?, ?, ?)""",
            ("old-alert", "https://example.com/a", "오래된 속보", old_seen),
        )
        conn.commit()
        conn.close()

        stats = storage.prune(article_days=45, seen_days=30, max_db_size_mb=50)

        assert stats["deleted_articles"] == 1
        assert stats["deleted_seen"] == 1
        assert stats["deleted_alerts"] == 1

        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 1
        assert conn.execute("SELECT url_hash FROM articles").fetchone()[0] == "recent-hash"
        assert conn.execute("SELECT COUNT(*) FROM seen").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM alert_seen").fetchone()[0] == 0
        # VACUUM 후에는 빈 페이지가 남지 않는다
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
        conn.close()


def test_prune_enforces_size_cap():
    """상한을 넘으면 오래된 기사부터 추가로 지워 파일 크기를 상한 아래로 만든다"""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_cap.db"
        storage = Storage(db_path)

        today = datetime.now().date()
        conn = sqlite3.connect(db_path)
        for i in range(300):
            day = (today - timedelta(days=i % 40)).isoformat()
            _insert_article(conn, f"hash-{i:04d}", day, "다" * 4000)
        conn.commit()
        conn.close()

        size_before = db_path.stat().st_size
        assert size_before > 1024 * 1024  # 1MB 이상은 되어야 상한 테스트가 의미 있다

        stats = storage.prune(article_days=45, seen_days=30, max_db_size_mb=1.0)

        assert stats["forced_deleted"] > 0
        assert stats["size_after_bytes"] <= 1024 * 1024
        assert db_path.stat().st_size == stats["size_after_bytes"]


def test_get_seen_hashes_returns_all_retained_by_default_and_supports_days_filter():
    """get_seen_hashes()는 기본적으로 7일 넘은 기록까지 전체 반환하고, days 인자로 기간 필터도 유지한다"""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_seen_days.db"
        storage = Storage(db_path)

        old_seen = (datetime.now() - timedelta(days=15)).isoformat()
        recent_seen = (datetime.now() - timedelta(days=2)).isoformat()
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO seen (url_hash, url, title, first_seen_at) VALUES (?, ?, ?, ?)",
            ("old-15d", "https://example.com/old15", "15일 전 기사", old_seen),
        )
        conn.execute(
            "INSERT INTO seen (url_hash, url, title, first_seen_at) VALUES (?, ?, ?, ?)",
            ("recent-2d", "https://example.com/recent2", "2일 전 기사", recent_seen),
        )
        conn.commit()
        conn.close()

        # 기본 호출(days=None): 15일 전 기록까지 모두 포함 (7일 이후 무한 재발송 방지)
        all_hashes = storage.get_seen_hashes()
        assert all_hashes == {"old-15d", "recent-2d"}

        # 명시적 days=7 호출: 하위 호환 기간 필터 유지
        recent_only = storage.get_seen_hashes(days=7)
        assert recent_only == {"recent-2d"}


def test_get_seen_hashes_includes_real_url_hash_for_legacy_google_redirect():
    """과거 구글 알리미 중계 주소로 저장된 seen 레코드도 실제 기사 URL 해시로 즉시 매칭된다"""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_seen_redirect.db"
        storage = Storage(db_path)

        real_url = "https://www.idomin.com/news/articleView.html?idxno=2021025"
        redirect_url = (
            "https://www.google.com/url?rct=j&sa=t"
            "&url=https%3A%2F%2Fwww.idomin.com%2Fnews%2FarticleView.html%3Fidxno%3D2021025&ct=ga"
        )
        storage.mark_seen("legacy-redirect-hash", redirect_url, "과거 구글알리미 기사")

        hashes = storage.get_seen_hashes()
        direct_article = Article(title="원매체 기사", url=real_url, source="경남도민일보")
        assert "legacy-redirect-hash" in hashes
        assert direct_article.url_hash in hashes


def test_get_recent_sent_titles_only_returns_sent_within_hours():
    """최근 N시간 이내 ai_summary가 있는(실제 발송된) 기사 제목만 반환한다"""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_recent_sent.db"
        storage = Storage(db_path)

        now = datetime.now()
        within_48h = (now - timedelta(hours=12)).isoformat()
        older_72h = (now - timedelta(hours=72)).isoformat()
        today = now.strftime("%Y-%m-%d")

        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO articles
               (url_hash, url, title, source, ai_summary, briefing_date, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("h1", "https://example.com/1", "최근 발송 기사", "경남도민일보", "요약문 있음", today, within_48h),
        )
        conn.execute(
            """INSERT INTO articles
               (url_hash, url, title, source, ai_summary, briefing_date, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("h2", "https://example.com/2", "최근 미발송 기사", "경남도민일보", "", today, within_48h),
        )
        conn.execute(
            """INSERT INTO articles
               (url_hash, url, title, source, ai_summary, briefing_date, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("h3", "https://example.com/3", "72시간 전 발송 기사", "경남도민일보", "오래된 요약", today, older_72h),
        )
        conn.commit()
        conn.close()

        titles = storage.get_recent_sent_titles(hours=48)
        assert titles == ["최근 발송 기사"]


def test_get_recent_sent_articles_returns_title_and_ai_summary_within_hours():
    """최근 N시간 이내 실제 발송된 기사의 (제목, AI 요약) 튜플 목록을 반환하고 기존 제목 조회와 호환된다."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_recent_sent_articles.db"
        storage = Storage(db_path)

        now = datetime.now()
        within_48h = (now - timedelta(hours=10)).isoformat()
        older_72h = (now - timedelta(hours=72)).isoformat()
        today = now.strftime("%Y-%m-%d")

        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO articles
               (url_hash, url, title, source, ai_summary, briefing_date, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                "s1",
                "https://example.com/s1",
                "경남도 ‘지역 맞춤형 필수의료’ 판 짠다… 344억 투입·건강의료국 신설",
                "구글뉴스-경남도",
                "경남도는 344억 원 규모의 지역주도 의료공백 해소 지원사업과 건강의료국 신설을 추진한다.",
                today,
                within_48h,
            ),
        )
        conn.execute(
            """INSERT INTO articles
               (url_hash, url, title, source, ai_summary, briefing_date, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("s2", "https://example.com/s2", "미발송 기사", "경남도민일보", "   ", today, within_48h),
        )
        conn.execute(
            """INSERT INTO articles
               (url_hash, url, title, source, ai_summary, briefing_date, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("s3", "https://example.com/s3", "72시간 전 기사", "경남도민일보", "오래된 요약", today, older_72h),
        )
        conn.commit()
        conn.close()

        sent_articles = storage.get_recent_sent_articles(hours=48)
        assert sent_articles == [
            (
                "경남도 ‘지역 맞춤형 필수의료’ 판 짠다… 344억 투입·건강의료국 신설",
                "경남도는 344억 원 규모의 지역주도 의료공백 해소 지원사업과 건강의료국 신설을 추진한다.",
            )
        ]
        assert storage.get_recent_sent_titles(hours=48) == [
            "경남도 ‘지역 맞춤형 필수의료’ 판 짠다… 344억 투입·건강의료국 신설"
        ]


def test_get_recent_sent_alert_titles_only_returns_sent_within_hours():
    """최근 N시간 이내 sent_alert=1로 실제 발송된 속보 제목만 반환한다"""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_recent_alerts.db"
        storage = Storage(db_path)

        now = datetime.now()
        within_48h = (now - timedelta(hours=6)).isoformat()
        older_72h = (now - timedelta(hours=72)).isoformat()

        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO alert_seen (url_hash, url, title, importance, sent_alert, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            ("a1", "https://example.com/a1", "최근 발송 속보", 5, 1, within_48h),
        )
        conn.execute(
            """INSERT INTO alert_seen (url_hash, url, title, importance, sent_alert, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            ("a2", "https://example.com/a2", "최근 미발송 기사", 4, 0, within_48h),
        )
        conn.execute(
            """INSERT INTO alert_seen (url_hash, url, title, importance, sent_alert, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            ("a3", "https://example.com/a3", "72시간 전 발송 속보", 5, 1, older_72h),
        )
        conn.commit()
        conn.close()

        titles = storage.get_recent_sent_alert_titles(hours=48)
        assert titles == ["최근 발송 속보"]


def test_get_recent_sent_incident_articles_merges_briefing_and_alerts_within_days():
    """최근 N일 이내 발송된 정기 브리핑(ai_summary 있음)과 속보(sent_alert=1)를 합쳐 반환한다."""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_recent_incidents.db"
        storage = Storage(db_path)

        now = datetime.now()
        within_3d = (now - timedelta(days=3)).isoformat()
        within_5d = (now - timedelta(days=5)).isoformat()
        older_9d = (now - timedelta(days=9)).isoformat()
        day_3 = (now - timedelta(days=3)).strftime("%Y-%m-%d")
        day_9 = (now - timedelta(days=9)).strftime("%Y-%m-%d")

        conn = sqlite3.connect(db_path)
        # 3일 전 정기 브리핑 발송 기사 (ai_summary 있음)
        conn.execute(
            """INSERT INTO articles
               (url_hash, url, title, source, ai_summary, briefing_date, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                "b1",
                "https://example.com/b1",
                "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
                "거제신문",
                "한화오션 거제사업장에서 40대 노동자가 추락해 숨졌다.",
                day_3,
                within_3d,
            ),
        )
        # 3일 전 정기 브리핑 미발송 기사 (ai_summary 비어 있음 → 제외)
        conn.execute(
            """INSERT INTO articles
               (url_hash, url, title, source, ai_summary, briefing_date, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("b2", "https://example.com/b2", "미발송 사고 기사", "경남도민일보", "", day_3, within_3d),
        )
        # 9일 전 정기 브리핑 발송 기사 (7일 초과 → 제외)
        conn.execute(
            """INSERT INTO articles
               (url_hash, url, title, source, ai_summary, briefing_date, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("b3", "https://example.com/b3", "9일 전 발송 사고 기사", "경남도민일보", "오래된 요약", day_9, older_9d),
        )
        # 5일 전 속보 발송 기사 (sent_alert=1 → 포함)
        conn.execute(
            """INSERT INTO alert_seen (url_hash, url, title, importance, sent_alert, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            ("a1", "https://example.com/a1", "거제 조선소서 40대 노동자 추락해 숨져", 5, 1, within_5d),
        )
        # 정기 브리핑과 같은 제목이 속보에도 있으면 AI 요약이 있는 브리핑 항목 1건만 유지
        conn.execute(
            """INSERT INTO alert_seen (url_hash, url, title, importance, sent_alert, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                "a_dup",
                "https://example.com/a_dup",
                "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
                5,
                1,
                within_3d,
            ),
        )
        # 미발송 속보(sent_alert=0) 및 9일 전 속보 → 제외
        conn.execute(
            """INSERT INTO alert_seen (url_hash, url, title, importance, sent_alert, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            ("a2", "https://example.com/a2", "미발송 속보", 4, 0, within_3d),
        )
        conn.execute(
            """INSERT INTO alert_seen (url_hash, url, title, importance, sent_alert, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            ("a3", "https://example.com/a3", "9일 전 발송 속보", 5, 1, older_9d),
        )
        conn.commit()
        conn.close()

        items = storage.get_recent_sent_incident_articles(days=7)
        assert items == [
            (
                "성탄절 거제조선소 덮친 비극…한화오션서 40대 노동자 추락사",
                "한화오션 거제사업장에서 40대 노동자가 추락해 숨졌다.",
            ),
            ("거제 조선소서 40대 노동자 추락해 숨져", ""),
        ]
        assert storage.get_recent_sent_incident_articles(days=0) == []
