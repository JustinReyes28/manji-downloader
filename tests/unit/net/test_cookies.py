"""Unit tests for per-site cookie jar loading and host isolation."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from manji.config.models import AppConfig, SiteAdapterConfig
from manji.errors import ConfigError
from manji.net.cookies import SiteCookieStore, load_cookie_file

pytestmark = [pytest.mark.unit, pytest.mark.compliance]


def _write_secure(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    if sys.platform != "win32":
        path.chmod(0o600)
    return path


def test_parse_netscape_cookies_including_httponly_and_subdomains(tmp_path: Path) -> None:
    cookie_path = _write_secure(
        tmp_path / "cookies.txt",
        "\n".join(
            [
                "# Netscape HTTP Cookie File",
                ".alpha.test\tTRUE\t/\tTRUE\t4102444800\tsid\tsecret-sid",
                "#HttpOnly_alpha.test\tFALSE\t/series\tFALSE\t0\tprefs\tdark",
                "alpha.test\tFALSE\t/\tFALSE\t10\texpired\told",
                "",
            ]
        ),
    )

    records = load_cookie_file(cookie_path)
    assert len(records) == 3

    store = SiteCookieStore(
        {"alpha": ("alpha.test", cookie_path)},
        now_fn=lambda: 1000.0,
    )
    assert store.cookie_header_for("https://sub.alpha.test/series/1") == "sid=secret-sid"
    assert store.cookie_header_for("https://alpha.test/series/1") == "sid=secret-sid; prefs=dark"
    assert store.cookie_header_for("http://alpha.test/series/1") == "prefs=dark"
    assert store.cookie_header_for("https://alpha.test/other") == "sid=secret-sid"


def test_parse_json_cookies_list_and_mapping(tmp_path: Path) -> None:
    list_path = _write_secure(
        tmp_path / "cookies.json",
        json.dumps(
            [
                {
                    "domain": ".beta.test",
                    "path": "/",
                    "secure": True,
                    "expirationDate": 4102444800,
                    "name": "token_cookie",
                    "value": "abc123",
                }
            ]
        ),
    )
    mapping_path = _write_secure(
        tmp_path / "wrapped.json",
        json.dumps(
            {
                "cookies": [
                    {
                        "domain": "beta.test",
                        "path": "/api",
                        "secure": False,
                        "expires": None,
                        "name": "session",
                        "value": "xyz",
                    }
                ]
            }
        ),
    )

    assert len(load_cookie_file(list_path)) == 1
    assert len(load_cookie_file(mapping_path)) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits only")
def test_cookie_file_permissions_enforced_on_load(tmp_path: Path) -> None:
    cookie_path = tmp_path / "cookies.txt"
    cookie_path.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    cookie_path.chmod(0o644)

    with pytest.raises(ConfigError, match="chmod 600"):
        load_cookie_file(cookie_path)


def test_base_domain_isolation_blocks_foreign_cookies(tmp_path: Path) -> None:
    cookie_path = _write_secure(
        tmp_path / "site_a.txt",
        "\n".join(
            [
                "site-a.test\tFALSE\t/\tFALSE\t0\ta_cookie\tval_a",
                "other.test\tFALSE\t/\tFALSE\t0\tforeign\tval_foreign",
            ]
        ),
    )
    store = SiteCookieStore({"site_a": ("site-a.test", cookie_path)}, now_fn=lambda: 100.0)
    assert store.cookie_header_for("https://site-a.test/series/1") == "a_cookie=val_a"
    assert store.cookie_header_for("https://other.test/series/1") is None


def test_reload_picks_up_updated_cookie_file(tmp_path: Path) -> None:
    cookie_path = _write_secure(
        tmp_path / "cookies.txt",
        "alpha.test\tFALSE\t/\tFALSE\t0\tsid\tfirst\n",
    )
    cfg = AppConfig(
        site_adapters={
            "alpha": SiteAdapterConfig(
                enabled=True,
                base_domain="alpha.test",
                cookie_file=str(cookie_path),
            )
        }
    )
    store = SiteCookieStore.from_config(cfg, now_fn=lambda: 100.0)
    assert store.cookie_header_for("https://alpha.test/") == "sid=first"

    _write_secure(cookie_path, "alpha.test\tFALSE\t/\tFALSE\t0\tsid\tsecond\n")
    store.reload()
    assert store.cookie_header_for("https://alpha.test/") == "sid=second"
