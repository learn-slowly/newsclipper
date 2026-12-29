"""
collect.py · scrape.py · body_fetch.py 중간 인증서 보완 테스트

경남도민일보(idomin.com)·KNN(knn.co.kr)처럼 중간 인증서를 빠뜨리는 서버에만
저장소의 중간 인증서를 더해 검증하는지 확인한다. 실제 네트워크 접속은 하지 않는다.
"""

import hashlib
import ssl
from unittest.mock import MagicMock, patch

import httpx

from src import body_fetch, collect, scrape
from src.body_fetch import (
    fetch_body_directly,
    fetch_body_directly_with_browser_headers,
)
from src.collect import (
    CERTS_DIR,
    EXTRA_INTERMEDIATE_CERTS,
    _extra_cert_file_for,
    _ssl_context_with_intermediate,
    collect_from_feed,
)
from src.scrape import scrape_source

IDOMIN_CERT = "sectigo_public_server_authentication_ca_dv_r36.pem"
# Sectigo 공식 배포본에서 확인한 SHA-256 지문 (crt.sh ID 4267304690 과 일치)
IDOMIN_CERT_SHA256 = (
    "8c54c334b66ba4e426772af4a3f9136c19a1aec729fdb28c535c07a5a4ef22e0"
)

KNN_CERT = "globalsign_gcc_r46_ov_tls_ca_2025.pem"
# GlobalSign 공식 배포본(http://secure.globalsign.com/cacert/gsgccr46ovtlsca2025.crt) SHA-256 지문
KNN_CERT_SHA256 = (
    "d160e2de4e56cb10b66c1cb0adcb79cf93c78dcd9db30c2018220262c04063f9"
)

SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>t</title>
<item><title>sample</title><link>https://www.idomin.com/news/1</link></item>
</channel></rss>"""

SAMPLE_KNN_LIST_HTML = """<html><body>
<a href="https://news.knn.co.kr/news/article/196379">
  <div class="tit">창원 지역 노동자 안전 점검 강화 추진</div>
</a>
</body></html>"""

SAMPLE_KNN_ARTICLE_HTML = (
    "<html><body><div class='article_body'><p>"
    "경남 창원 지역 제조업 사업장의 산업재해 예방을 위한 합동 안전 점검이 이달부터 본격 시행된다. "
    "관계 당국은 원청과 하청 사업장 전반의 안전 수칙 준수 여부를 집중 확인할 계획이다."
    "</p></div></body></html>"
)


def test_idomin_hosts_match():
    """idomin.com 과 그 하위 주소만 보완 대상"""
    assert _extra_cert_file_for("https://www.idomin.com/rss/allArticle.xml") == IDOMIN_CERT
    assert _extra_cert_file_for("https://idomin.com/rss") == IDOMIN_CERT
    assert _extra_cert_file_for("https://WWW.IDOMIN.COM/rss") == IDOMIN_CERT


def test_knn_hosts_match():
    """knn.co.kr 과 그 하위 주소만 보완 대상"""
    assert _extra_cert_file_for("https://news.knn.co.kr/news") == KNN_CERT
    assert _extra_cert_file_for("https://news.knn.co.kr/news/article/196379") == KNN_CERT
    assert _extra_cert_file_for("https://knn.co.kr/news") == KNN_CERT
    assert _extra_cert_file_for("https://NEWS.KNN.CO.KR/news") == KNN_CERT


def test_other_hosts_not_matched():
    """다른 매체나 이름만 비슷한 사이트는 보완하지 않는다"""
    assert _extra_cert_file_for("https://cdn.gnnews.co.kr/rss/gn_rss_allArticle.xml") is None
    assert _extra_cert_file_for("https://fakeidomin.com/rss") is None
    assert _extra_cert_file_for("https://idomin.com.evil.example/rss") is None
    assert _extra_cert_file_for("https://fakeknn.co.kr/news") is None
    assert _extra_cert_file_for("https://knn.co.kr.evil.example/news") is None
    assert _extra_cert_file_for("not a url") is None


def test_cert_file_is_expected_sectigo_intermediate():
    """저장소의 인증서 파일이 확인한 Sectigo 중간 인증서와 같은지 지문으로 확인"""
    pem = (CERTS_DIR / IDOMIN_CERT).read_text()
    body = pem[pem.index("-----BEGIN CERTIFICATE-----"):]
    der = ssl.PEM_cert_to_DER_cert(body)
    assert hashlib.sha256(der).hexdigest() == IDOMIN_CERT_SHA256
    assert EXTRA_INTERMEDIATE_CERTS["idomin.com"] == IDOMIN_CERT


def test_cert_file_is_expected_globalsign_intermediate():
    """저장소의 인증서 파일이 확인한 GlobalSign 중간 인증서와 같은지 지문으로 확인"""
    pem = (CERTS_DIR / KNN_CERT).read_text()
    body = pem[pem.index("-----BEGIN CERTIFICATE-----"):]
    der = ssl.PEM_cert_to_DER_cert(body)
    assert hashlib.sha256(der).hexdigest() == KNN_CERT_SHA256
    assert EXTRA_INTERMEDIATE_CERTS["knn.co.kr"] == KNN_CERT


def test_context_keeps_verification_on_and_adds_cert():
    """인증서 검사·주소 확인은 켜진 채, 중간 인증서가 신뢰 목록에 더해진다"""
    ctx = _ssl_context_with_intermediate(IDOMIN_CERT)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    subjects = [
        dict(x[0] for x in c["subject"]).get("commonName")
        for c in ctx.get_ca_certs()
    ]
    assert "Sectigo Public Server Authentication CA DV R36" in subjects


def test_context_keeps_verification_on_and_adds_knn_cert():
    """KNN용 컨텍스트도 인증서 검사·주소 확인을 유지한 채 GlobalSign 중간 인증서를 더한다"""
    ctx = _ssl_context_with_intermediate(KNN_CERT)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    subjects = [
        dict(x[0] for x in c["subject"]).get("commonName")
        for c in ctx.get_ca_certs()
    ]
    assert "GlobalSign GCC R46 OV TLS CA 2025" in subjects


def test_idomin_feed_uses_intermediate_context():
    """경남도민일보 피드는 공용 client 대신 보완 컨텍스트로 요청한다"""
    shared_client = MagicMock()
    fake_response = MagicMock(content=SAMPLE_RSS)
    with patch.object(collect.httpx, "get", return_value=fake_response) as mock_get:
        articles = collect_from_feed(
            {"name": "경남도민일보", "url": "https://www.idomin.com/rss/allArticle.xml"},
            client=shared_client,
        )
    shared_client.get.assert_not_called()
    assert mock_get.call_args.kwargs["verify"] is _ssl_context_with_intermediate(IDOMIN_CERT)
    assert len(articles) == 1


def test_other_feed_keeps_shared_client():
    """다른 매체는 기존처럼 공용 client를 그대로 쓴다"""
    shared_client = MagicMock()
    shared_client.get.return_value = MagicMock(content=SAMPLE_RSS)
    with patch.object(collect.httpx, "get") as mock_get:
        collect_from_feed(
            {"name": "경남일보", "url": "https://cdn.gnnews.co.kr/rss/gn_rss_allArticle.xml"},
            client=shared_client,
        )
    shared_client.get.assert_called_once()
    mock_get.assert_not_called()


def test_knn_scrape_source_uses_intermediate_context():
    """KNN 목록 스크래핑은 공용 client 대신 GlobalSign 중간 인증서 컨텍스트로 요청한다"""
    shared_client = MagicMock()
    fake_response = MagicMock(text=SAMPLE_KNN_LIST_HTML)
    with patch.object(scrape.httpx, "get", return_value=fake_response) as mock_get:
        articles = scrape_source(
            {
                "name": "KNN",
                "url": "https://news.knn.co.kr/news",
                "base_url": "https://news.knn.co.kr",
            },
            client=shared_client,
        )
    shared_client.get.assert_not_called()
    assert mock_get.call_args.kwargs["verify"] is _ssl_context_with_intermediate(KNN_CERT)
    assert len(articles) == 1
    assert articles[0].url == "https://news.knn.co.kr/news/article/196379"


def test_other_scrape_source_keeps_shared_client():
    """중간 인증서 보완 대상이 아닌 스크래핑 매체는 공용 client를 그대로 쓴다"""
    shared_client = MagicMock()
    shared_client.get.return_value = MagicMock(
        text='<a href="../news/articleView.php?idxno=1548870">경남신문 테스트 기사 제목입니다</a>'
    )
    with patch.object(scrape.httpx, "get") as mock_get:
        articles = scrape_source(
            {
                "name": "경남신문",
                "url": "https://www.knnews.co.kr",
                "base_url": "https://www.knnews.co.kr",
            },
            client=shared_client,
        )
    shared_client.get.assert_called_once()
    mock_get.assert_not_called()
    assert len(articles) == 1


def test_knn_body_fetch_uses_intermediate_context_directly():
    """실제 httpx.Client로 KNN 기사 본문 직접 읽기 시 처음부터 중간 인증서 컨텍스트를 사용한다"""
    fake_response = httpx.Response(
        200,
        content=SAMPLE_KNN_ARTICLE_HTML.encode("utf-8"),
        headers={"content-type": "text/html; charset=utf-8"},
    )
    with httpx.Client(follow_redirects=True) as real_client:
        with patch.object(body_fetch.httpx, "get", return_value=fake_response) as mock_get:
            body, status, reason = fetch_body_directly(
                "https://news.knn.co.kr/news/article/196379",
                real_client,
            )
    assert status == "ok"
    assert reason == ""
    assert "합동 안전 점검" in body
    assert mock_get.call_args.kwargs["verify"] is _ssl_context_with_intermediate(KNN_CERT)


def test_knn_body_fetch_connect_error_fallback_uses_intermediate_context():
    """클라이언트에서 CERTIFICATE_VERIFY_FAILED 오류가 나도 KNN 중간 인증서 컨텍스트로 재요청한다"""
    def fail_ssl(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate",
            request=request,
        )

    fake_response = httpx.Response(
        200,
        content=SAMPLE_KNN_ARTICLE_HTML.encode("utf-8"),
        headers={"content-type": "text/html; charset=utf-8"},
    )
    with httpx.Client(transport=httpx.MockTransport(fail_ssl)) as mock_client:
        with patch.object(body_fetch.httpx, "get", return_value=fake_response) as mock_get:
            body, status, reason = fetch_body_directly(
                "https://news.knn.co.kr/news/article/196379",
                mock_client,
            )
    assert status == "ok"
    assert reason == ""
    assert "합동 안전 점검" in body
    assert mock_get.call_args.kwargs["verify"] is _ssl_context_with_intermediate(KNN_CERT)


def test_knn_body_fetch_browser_retry_uses_intermediate_context():
    """브라우저 헤더 1회 직접 읽기 재시도에서도 KNN 중간 인증서 컨텍스트를 사용한다"""
    fake_response = httpx.Response(
        200,
        content=SAMPLE_KNN_ARTICLE_HTML.encode("utf-8"),
        headers={"content-type": "text/html; charset=utf-8"},
    )
    mock_retry_client = MagicMock()
    mock_retry_client.__enter__.return_value = mock_retry_client
    mock_retry_client.get.return_value = fake_response

    with patch.object(body_fetch.httpx, "Client", return_value=mock_retry_client) as mock_client_cls:
        body, status, reason = fetch_body_directly_with_browser_headers(
            "https://news.knn.co.kr/news/article/196379"
        )
    assert status == "ok"
    assert reason == ""
    assert "합동 안전 점검" in body
    assert mock_client_cls.call_args.kwargs["verify"] is _ssl_context_with_intermediate(KNN_CERT)
