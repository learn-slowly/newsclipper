"""
collect.py 중간 인증서 보완 테스트

경남도민일보(idomin.com)처럼 중간 인증서를 빠뜨리는 서버에만
저장소의 중간 인증서를 더해 검증하는지 확인한다. 실제 네트워크 접속은 하지 않는다.
"""

import hashlib
import ssl
from unittest.mock import MagicMock, patch

from src import collect
from src.collect import (
    CERTS_DIR,
    EXTRA_INTERMEDIATE_CERTS,
    _extra_cert_file_for,
    _ssl_context_with_intermediate,
    collect_from_feed,
)

IDOMIN_CERT = "sectigo_public_server_authentication_ca_dv_r36.pem"
# Sectigo 공식 배포본에서 확인한 SHA-256 지문 (crt.sh ID 4267304690 과 일치)
IDOMIN_CERT_SHA256 = (
    "8c54c334b66ba4e426772af4a3f9136c19a1aec729fdb28c535c07a5a4ef22e0"
)

SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>t</title>
<item><title>sample</title><link>https://www.idomin.com/news/1</link></item>
</channel></rss>"""


def test_idomin_hosts_match():
    """idomin.com 과 그 하위 주소만 보완 대상"""
    assert _extra_cert_file_for("https://www.idomin.com/rss/allArticle.xml") == IDOMIN_CERT
    assert _extra_cert_file_for("https://idomin.com/rss") == IDOMIN_CERT
    assert _extra_cert_file_for("https://WWW.IDOMIN.COM/rss") == IDOMIN_CERT


def test_other_hosts_not_matched():
    """다른 매체나 이름만 비슷한 사이트는 보완하지 않는다"""
    assert _extra_cert_file_for("https://cdn.gnnews.co.kr/rss/gn_rss_allArticle.xml") is None
    assert _extra_cert_file_for("https://fakeidomin.com/rss") is None
    assert _extra_cert_file_for("https://idomin.com.evil.example/rss") is None
    assert _extra_cert_file_for("not a url") is None


def test_cert_file_is_expected_sectigo_intermediate():
    """저장소의 인증서 파일이 확인한 Sectigo 중간 인증서와 같은지 지문으로 확인"""
    pem = (CERTS_DIR / IDOMIN_CERT).read_text()
    body = pem[pem.index("-----BEGIN CERTIFICATE-----"):]
    der = ssl.PEM_cert_to_DER_cert(body)
    assert hashlib.sha256(der).hexdigest() == IDOMIN_CERT_SHA256
    assert EXTRA_INTERMEDIATE_CERTS["idomin.com"] == IDOMIN_CERT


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
