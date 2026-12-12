"""Integration tests for CompliantClient with HttpCache and SiteCookieStore."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from manji.net.cache import HttpCache
from manji.net.client import ClientSettings, CompliantClient
from manji.net.cookies import SiteCookieStore
from manji.net.limiter import FakeClock
from manji.net.redaction import RedactionFilter
from tests.conftest import TEST_USER_AGENT
from tests.helpers import HostRewriteTransport, MockSite
from tests.helpers.mock_site import running_site

pytestmark = [pytest.mark.integration, pytest.mark.compliance]


def _write_secure(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    if sys.platform != "win32":
        path.chmod(0o600)
    return path


def test_http_cache_etag_304_revalidation_and_max_age_hit(
    mock_json_site: MockSite, tmp_path: Path
) -> None:
    now = {"value": 100.0}
    cache = HttpCache(tmp_path / "cache", now_fn=lambda: now["value"])

    # Endpoint 1: ETag with no max-age -> second request revalidates with If-None-Match -> 304
    mock_json_site.static(
        "/series/etag-only",
        status=200,
        body='{"series":"ETag"}',
        headers={"Content-Type": "application/json", "ETag": '"etag-1"'},
    )
    # Endpoint 2: max-age=60 -> second request is served from cache without hitting server
    mock_json_site.static(
        "/series/fresh",
        status=200,
        body='{"series":"Fresh"}',
        headers={
            "Content-Type": "application/json",
            "ETag": '"fresh-1"',
            "Cache-Control": "max-age=60",
        },
    )

    client = CompliantClient(
        ClientSettings(
            user_agent=TEST_USER_AGENT, timeout_seconds=5.0, default_request_delay_seconds=0.0
        ),
        transport=HostRewriteTransport(mock_json_site.base_url),
        clock=FakeClock(),
        cache=cache,
    )
    try:
        r1 = client.get("https://mock-json.test/series/etag-only")
        assert r1.status_code == 200
        assert r1.text == '{"series":"ETag"}'
        r1.close()

        r2 = client.get("https://mock-json.test/series/etag-only")
        assert r2.status_code == 200
        assert r2.headers.get("X-Manji-Cache") == "REVALIDATED"
        assert r2.text == '{"series":"ETag"}'
        r2.close()

        # Verify server received If-None-Match on the second request.
        etag_requests = [
            headers
            for method, path, headers in mock_json_site.request_headers
            if method == "GET" and path == "/series/etag-only"
        ]
        assert len(etag_requests) == 2
        assert etag_requests[1].get("if-none-match") == '"etag-1"'

        f1 = client.get("https://mock-json.test/series/fresh")
        assert f1.status_code == 200
        f1.close()

        now["value"] = 120.0
        f2 = client.get("https://mock-json.test/series/fresh")
        assert f2.status_code == 200
        assert f2.headers.get("X-Manji-Cache") == "HIT"
        assert f2.text == '{"series":"Fresh"}'
        f2.close()
        assert mock_json_site.hits("/series/fresh") == 1
        # robots.txt was still fetched once and enforced before returning cached response.
        assert mock_json_site.hits("/robots.txt") == 1
    finally:
        client.close()


def test_cookie_store_attaches_only_to_matching_domain_skips_cache_and_redacts_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cookie_path = _write_secure(
        tmp_path / "alpha.txt",
        "\n".join(
            [
                "mock-json.test\tFALSE\t/\tFALSE\t0\tsession_token\tsuper-secret-cookie-value",
                "mock-html.test\tFALSE\t/\tFALSE\t0\tleak_attempt\tshould-never-send",
            ]
        ),
    )
    cookie_store = SiteCookieStore(
        {"mock_json": ("mock-json.test", cookie_path)}, now_fn=lambda: 1.0
    )
    cache = HttpCache(tmp_path / "cache")

    with running_site() as json_site, running_site() as html_site:
        json_site.static("/robots.txt", body="User-agent: *\n")
        html_site.static("/robots.txt", body="User-agent: *\n")
        json_site.static(
            "/series/auth",
            status=200,
            body='{"ok": true}',
            headers={"Content-Type": "application/json", "Cache-Control": "max-age=300"},
        )
        json_site.static(
            "/series/redirect-other",
            status=302,
            body="",
            headers={"Location": "https://mock-html.test/series/target"},
        )
        html_site.static("/series/target", status=200, body="target-ok")

        client = CompliantClient(
            ClientSettings(
                user_agent=TEST_USER_AGENT,
                timeout_seconds=5.0,
                default_request_delay_seconds=0.0,
            ),
            transport=HostRewriteTransport(
                json_site.base_url,
                routes={
                    "mock-json.test": json_site.base_url,
                    "mock-html.test": html_site.base_url,
                },
            ),
            clock=FakeClock(),
            cache=cache,
            cookie_store=cookie_store,
        )

        net_logger = logging.getLogger("manji.net.client")
        redaction_filter = RedactionFilter()
        net_logger.addFilter(redaction_filter)
        try:
            with caplog.at_level(logging.DEBUG, logger="manji.net.client"):
                resp = client.get("https://mock-json.test/series/auth")
                assert resp.status_code == 200
                resp.close()

                # Authenticated response must NOT be cached to disk.
                assert cache.stats() == (0, 0)

                redir = client.get("https://mock-json.test/series/redirect-other")
                assert redir.status_code == 200
                assert redir.text == "target-ok"
                redir.close()
        finally:
            net_logger.removeFilter(redaction_filter)
            client.close()

        auth_headers = [
            headers
            for method, path, headers in json_site.request_headers
            if method == "GET" and path == "/series/auth"
        ]
        assert auth_headers[0].get("cookie") == "session_token=super-secret-cookie-value"

        target_headers = [
            headers
            for method, path, headers in html_site.request_headers
            if method == "GET" and path == "/series/target"
        ]
        assert "cookie" not in target_headers[0]
        assert "super-secret-cookie-value" not in caplog.text
        assert "should-never-send" not in caplog.text
