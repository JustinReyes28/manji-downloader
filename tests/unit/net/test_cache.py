"""Unit tests for the on-disk conditional HTTP response cache."""

from __future__ import annotations

from pathlib import Path

import pytest

from manji.config.models import CacheConfig
from manji.net.cache import HttpCache

pytestmark = [pytest.mark.unit, pytest.mark.compliance]


def test_put_get_and_conditional_headers(tmp_path: Path) -> None:
    now = {"value": 100.0}
    cache = HttpCache(tmp_path, now_fn=lambda: now["value"])

    stored = cache.put(
        "https://mock-json.test/series/example",
        status_code=200,
        headers={
            "Content-Type": "application/json",
            "ETag": '"v1"',
            "Last-Modified": "Wed, 21 Oct 2026 07:28:00 GMT",
            "Cache-Control": "max-age=60",
        },
        body=b'{"title":"Example"}',
    )
    assert stored is True

    entry = cache.get("https://mock-json.test/series/example")
    assert entry is not None
    assert entry.body == b'{"title":"Example"}'
    assert cache.is_fresh(entry) is True
    assert cache.conditional_headers(entry) == {
        "If-None-Match": '"v1"',
        "If-Modified-Since": "Wed, 21 Oct 2026 07:28:00 GMT",
    }

    now["value"] = 165.0
    assert cache.is_fresh(entry) is False

    refreshed = cache.refresh(
        "https://mock-json.test/series/example",
        entry,
        {"ETag": '"v2"', "Cache-Control": "max-age=120"},
    )
    assert refreshed.etag == '"v2"'
    assert refreshed.max_age == 120.0
    assert cache.is_fresh(refreshed) is True


@pytest.mark.parametrize(
    ("method", "url", "headers"),
    [
        ("POST", "https://mock-json.test/series/1", None),
        ("GET", "https://mock-json.test/series/1", {"Authorization": "Bearer secret"}),
        ("GET", "https://mock-json.test/series/1", {"Cookie": "sid=xyz"}),
        ("GET", "https://mock-json.test/series/1?token=secret", None),
        ("GET", "https://mock-json.test/series/1?sig=abc", None),
        ("GET", "https://user:pass@mock-json.test/series/1", None),
    ],
)
def test_privacy_guards_block_unsafe_requests(
    tmp_path: Path, method: str, url: str, headers: dict[str, str] | None
) -> None:
    cache = HttpCache(tmp_path)
    assert cache.is_request_cacheable(method, url, headers) is False


@pytest.mark.parametrize(
    ("status_code", "headers"),
    [
        (404, {"Content-Type": "text/plain"}),
        (200, {"Cache-Control": "no-store"}),
        (200, {"Cache-Control": "private, max-age=60"}),
        (200, {"Set-Cookie": "session=secret; HttpOnly"}),
    ],
)
def test_privacy_guards_block_unsafe_responses(
    tmp_path: Path, status_code: int, headers: dict[str, str]
) -> None:
    cache = HttpCache(tmp_path)
    assert (
        cache.put(
            "https://mock-json.test/series/1", status_code=status_code, headers=headers, body=b"x"
        )
        is False
    )
    assert cache.stats() == (0, 0)


def test_ttl_expiry_and_corrupt_cleanup(tmp_path: Path) -> None:
    now = {"value": 10.0}
    cache = HttpCache(tmp_path, retention_seconds=30.0, now_fn=lambda: now["value"])
    url = "https://mock-json.test/series/expired"
    assert cache.put(url, status_code=200, headers={}, body=b"hello") is True

    now["value"] = 50.0
    assert cache.get(url) is None
    assert cache.stats() == (0, 0)

    # Corrupt file cleanup
    assert cache.put(url, status_code=200, headers={}, body=b"hello") is True
    files = list(cache.root.rglob("*.json"))
    assert len(files) == 1
    files[0].write_text("{corrupt", encoding="utf-8")
    assert cache.get(url) is None
    assert cache.stats() == (0, 0)


def test_lru_eviction_respects_max_size(tmp_path: Path) -> None:
    now = {"value": 1.0}
    # Each JSON entry with 200 raw bytes is ~500 bytes; cap at 1100 bytes so 2 fit and 3 evict.
    cache = HttpCache(tmp_path, max_size_bytes=1100, now_fn=lambda: now["value"])

    assert (
        cache.put("https://mock-json.test/1", status_code=200, headers={}, body=b"a" * 200) is True
    )
    now["value"] = 2.0
    assert (
        cache.put("https://mock-json.test/2", status_code=200, headers={}, body=b"b" * 200) is True
    )
    now["value"] = 3.0
    # Touch /1 so /2 becomes least recently accessed.
    assert cache.get("https://mock-json.test/1") is not None
    now["value"] = 4.0
    assert (
        cache.put("https://mock-json.test/3", status_code=200, headers={}, body=b"c" * 200) is True
    )

    count, total_bytes = cache.stats()
    assert total_bytes <= 1100
    assert count == 2
    assert cache.get("https://mock-json.test/2") is None
    assert cache.get("https://mock-json.test/3") is not None

    cache.clear()
    assert cache.stats() == (0, 0)


def test_from_config_disabled_cache_noops(tmp_path: Path) -> None:
    cfg = CacheConfig(
        directory=str(tmp_path / "cache"), enabled=False, max_size_mb=10, retention_hours=1
    )
    cache = HttpCache.from_config(cfg)
    assert cache.is_request_cacheable("GET", "https://mock-json.test/series/1") is False
    assert (
        cache.put("https://mock-json.test/series/1", status_code=200, headers={}, body=b"ok")
        is False
    )
    assert cache.get("https://mock-json.test/series/1") is None
