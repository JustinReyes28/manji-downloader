"""Per-site user-supplied cookie jar loader with strict permission and host isolation."""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from manji.config.models import AppConfig
from manji.errors import ConfigError


@dataclass(frozen=True, slots=True)
class CookieRecord:
    """A single cookie parsed from a user-exported cookie file."""

    domain: str
    include_subdomains: bool
    path: str
    secure: bool
    expires: float | None
    name: str
    value: str


def check_cookie_file_permissions(path: Path) -> str | None:
    """Verify ``path`` exists and is readable only by its owner on POSIX systems."""

    if not path.exists():
        raise ConfigError(f"Cookie file not found: {path}")
    if not path.is_file():
        raise ConfigError(f"Cookie path is not a file: {path}")
    if sys.platform == "win32":
        return (
            f"Cookie file {path} cannot be permission-checked on Windows; "
            "restrict access with file-system ACLs."
        )
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        raise ConfigError(
            f"Cookie file {path} is accessible by other users (mode {mode:o}). "
            "Run: chmod 600 <cookie-file>"
        )
    return None


def load_cookie_file(path: Path | str) -> tuple[CookieRecord, ...]:
    """Validate permissions and parse a Netscape or JSON cookie export."""

    cookie_path = Path(path)
    check_cookie_file_permissions(cookie_path)
    try:
        raw_text = cookie_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"Cannot read cookie file {cookie_path}: {error}") from error

    stripped = raw_text.lstrip()
    if cookie_path.suffix.lower() == ".json" or stripped.startswith(("[", "{")):
        return _parse_json_cookies(cookie_path, raw_text)
    return _parse_netscape_cookies(cookie_path, raw_text)


def _parse_json_cookies(path: Path, raw_text: str) -> tuple[CookieRecord, ...]:
    try:
        document = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise ConfigError(f"Cannot parse JSON cookie file {path}: {error}") from error

    if isinstance(document, dict):
        items = document.get("cookies")
        if not isinstance(items, list):
            raise ConfigError(
                f"Invalid JSON cookie file {path}: expected a list or a mapping with 'cookies'."
            )
    elif isinstance(document, list):
        items = document
    else:
        raise ConfigError(
            f"Invalid JSON cookie file {path}: expected a list or a mapping with 'cookies'."
        )

    records: list[CookieRecord] = []
    for index, entry in enumerate(items):
        if not isinstance(entry, dict):
            raise ConfigError(f"Invalid cookie entry #{index + 1} in {path}: expected an object.")
        raw_domain = entry.get("domain")
        name = entry.get("name")
        value = entry.get("value")
        if (
            not isinstance(raw_domain, str)
            or not raw_domain.strip()
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(value, str)
        ):
            raise ConfigError(
                f"Invalid cookie entry #{index + 1} in {path}: "
                "'domain', 'name', and 'value' are required."
            )

        cleaned_domain = raw_domain.strip().lower()
        include_subdomains = cleaned_domain.startswith(".")
        domain = cleaned_domain.lstrip(".")
        if not domain:
            raise ConfigError(f"Invalid cookie domain {raw_domain!r} in {path}.")

        raw_path = entry.get("path", "/")
        if not isinstance(raw_path, str) or not raw_path.startswith("/"):
            raise ConfigError(f"Invalid cookie path {raw_path!r} in {path}.")

        raw_secure = entry.get("secure", False)
        if not isinstance(raw_secure, bool):
            raise ConfigError(f"Invalid 'secure' flag in {path}: expected boolean.")

        raw_expires = entry.get("expirationDate")
        if raw_expires is None:
            raw_expires = entry.get("expires")
        expires: float | None
        if raw_expires is None:
            expires = None
        elif isinstance(raw_expires, bool) or not isinstance(raw_expires, (int, float)):
            raise ConfigError(f"Invalid cookie expiration {raw_expires!r} in {path}.")
        else:
            expires = None if float(raw_expires) == 0.0 else float(raw_expires)

        records.append(
            CookieRecord(
                domain=domain,
                include_subdomains=include_subdomains,
                path=raw_path,
                secure=raw_secure,
                expires=expires,
                name=name,
                value=value,
            )
        )
    return tuple(records)


def _parse_netscape_cookies(path: Path, raw_text: str) -> tuple[CookieRecord, ...]:
    records: list[CookieRecord] = []
    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
        elif line.lstrip().startswith("#"):
            continue

        fields = line.split("\t")
        if len(fields) != 7:
            raise ConfigError(
                f"Malformed Netscape cookie line {line_no} in {path}: "
                "expected 7 tab-separated columns."
            )
        raw_domain, raw_flag, cookie_path, raw_secure, raw_expires, name, value = fields
        cleaned_domain = raw_domain.strip().lower()
        domain = cleaned_domain.lstrip(".")
        if not domain:
            raise ConfigError(f"Empty cookie domain on line {line_no} in {path}.")

        flag_upper = raw_flag.strip().upper()
        if flag_upper not in {"TRUE", "FALSE"}:
            raise ConfigError(
                f"Invalid domain flag {raw_flag!r} on line {line_no} in {path}: "
                "expected TRUE or FALSE."
            )
        include_subdomains = (flag_upper == "TRUE") or cleaned_domain.startswith(".")

        if not cookie_path.startswith("/"):
            raise ConfigError(f"Invalid cookie path {cookie_path!r} on line {line_no} in {path}.")

        secure_upper = raw_secure.strip().upper()
        if secure_upper not in {"TRUE", "FALSE"}:
            raise ConfigError(
                f"Invalid secure flag {raw_secure!r} on line {line_no} in {path}: "
                "expected TRUE or FALSE."
            )
        secure = secure_upper == "TRUE"

        try:
            expires_int = int(raw_expires.strip())
        except ValueError as error:
            raise ConfigError(
                f"Invalid expiration {raw_expires!r} on line {line_no} in {path}."
            ) from error
        expires = None if expires_int == 0 else float(expires_int)

        if not name:
            raise ConfigError(f"Empty cookie name on line {line_no} in {path}.")

        records.append(
            CookieRecord(
                domain=domain,
                include_subdomains=include_subdomains,
                path=cookie_path,
                secure=secure,
                expires=expires,
                name=name,
                value=value,
            )
        )
    return tuple(records)


def _domain_matches(host: str, domain: str, *, include_subdomains: bool) -> bool:
    if host == domain:
        return True
    if not include_subdomains:
        return False
    return host.endswith(f".{domain}")


def _path_matches(request_path: str, cookie_path: str) -> bool:
    if cookie_path == "/":
        return request_path.startswith("/")
    if request_path == cookie_path:
        return True
    if cookie_path.endswith("/"):
        return request_path.startswith(cookie_path)
    return request_path.startswith(f"{cookie_path}/")


class SiteCookieStore:
    """In-memory cookie store scoped strictly to each site's ``base_domain``."""

    def __init__(
        self,
        site_files: Mapping[str, tuple[str, Path]] | None = None,
        *,
        now_fn: Callable[[], float] | None = None,
        strict: bool = True,
    ) -> None:
        self._site_files: dict[str, tuple[str, Path]] = {
            site_id: (domain.strip().lower().lstrip("."), Path(path))
            for site_id, (domain, path) in (site_files or {}).items()
        }
        self._now: Callable[[], float] = now_fn or time.time
        self._lock = threading.Lock()
        self._records: dict[str, tuple[str, tuple[CookieRecord, ...]]] = {}
        self.reload(strict=strict)

    @classmethod
    def from_config(
        cls,
        config: AppConfig,
        *,
        now_fn: Callable[[], float] | None = None,
        strict: bool = True,
    ) -> SiteCookieStore:
        site_files: dict[str, tuple[str, Path]] = {}
        for site_id, adapter_cfg in config.site_adapters.items():
            if adapter_cfg.enabled and adapter_cfg.cookie_file:
                site_files[site_id] = (adapter_cfg.base_domain, Path(adapter_cfg.cookie_file))
        return cls(site_files, now_fn=now_fn, strict=strict)

    def reload(self, *, strict: bool = True) -> None:
        """Re-check file permissions and reload all configured site cookie files."""

        loaded: dict[str, tuple[str, tuple[CookieRecord, ...]]] = {}
        for site_id, (base_domain, path) in self._site_files.items():
            try:
                loaded[site_id] = (base_domain, load_cookie_file(path))
            except ConfigError:
                if strict:
                    raise
                loaded[site_id] = (base_domain, ())
        with self._lock:
            self._records = loaded

    def cookie_header_for(self, url: str) -> str | None:
        """Build the ``Cookie`` header value for ``url`` honoring domain, path, and TLS rules."""

        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        host = (parts.hostname or "").lower()
        if not host:
            return None
        scheme = parts.scheme.lower()
        req_path = parts.path or "/"
        now = self._now()

        with self._lock:
            snapshot = tuple(self._records.values())

        pairs: list[str] = []
        for base_domain, cookies in snapshot:
            if not _domain_matches(host, base_domain, include_subdomains=True):
                continue
            for cookie in cookies:
                if cookie.expires is not None and cookie.expires <= now:
                    continue
                if cookie.secure and scheme != "https":
                    continue
                if not _domain_matches(
                    host, cookie.domain, include_subdomains=cookie.include_subdomains
                ):
                    continue
                if not _path_matches(req_path, cookie.path):
                    continue
                pairs.append(f"{cookie.name}={cookie.value}")

        return "; ".join(pairs) if pairs else None
