"""On-disk conditional HTTP response cache with compliance and privacy guards."""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from manji.config.models import CacheConfig
from manji.fs import atomic_write_bytes
from manji.net.redaction import DEFAULT_SANITIZER, Sanitizer

_SAFE_RESPONSE_HEADERS = frozenset(
    {
        "content-type",
        "etag",
        "last-modified",
        "cache-control",
        "content-language",
    }
)


@dataclass(frozen=True, slots=True)
class CacheEntry:
    """A cached HTTP 200 GET response and its revalidation metadata."""

    url: str
    status_code: int
    headers: dict[str, str]
    body: bytes
    etag: str | None
    last_modified: str | None
    stored_at: float
    accessed_at: float
    max_age: float | None


def _parse_cache_control(value: str | None) -> tuple[set[str], float | None]:
    """Parse directive names and ``max-age`` from a ``Cache-Control`` header."""

    if not value:
        return set(), None
    directives: set[str] = set()
    max_age: float | None = None
    for part in value.split(","):
        token = part.strip()
        if not token:
            continue
        name, sep, raw_val = token.partition("=")
        directive = name.strip().lower()
        directives.add(directive)
        if directive == "max-age" and sep:
            cleaned = raw_val.strip().strip('"')
            try:
                seconds = int(cleaned)
            except ValueError:
                continue
            if seconds >= 0:
                max_age = float(seconds)
    return directives, max_age


class HttpCache:
    """On-disk HTTP cache honoring privacy headers, TTL, and size limits."""

    def __init__(
        self,
        directory: Path | str,
        *,
        max_size_bytes: int = 500 * 1024 * 1024,
        retention_seconds: float = 72 * 3600.0,
        enabled: bool = True,
        now_fn: Callable[[], float] | None = None,
        sanitizer: Sanitizer | None = None,
    ) -> None:
        self._base_dir = Path(directory).expanduser()
        self._root = self._base_dir / "http"
        self.max_size_bytes = max(0, max_size_bytes)
        self.retention_seconds = max(0.0, retention_seconds)
        self.enabled = enabled
        self._now: Callable[[], float] = now_fn or time.time
        self._sanitizer = sanitizer or DEFAULT_SANITIZER

    @classmethod
    def from_config(
        cls,
        config: CacheConfig,
        *,
        now_fn: Callable[[], float] | None = None,
        sanitizer: Sanitizer | None = None,
    ) -> HttpCache:
        return cls(
            config.directory,
            max_size_bytes=config.max_size_mb * 1024 * 1024,
            retention_seconds=config.retention_hours * 3600.0,
            enabled=config.enabled,
            now_fn=now_fn,
            sanitizer=sanitizer,
        )

    @property
    def root(self) -> Path:
        return self._root

    def _path_for(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self._root / digest[:2] / f"{digest}.json"

    def is_request_cacheable(
        self, method: str, url: str, headers: Mapping[str, str] | None = None
    ) -> bool:
        """Return ``True`` when the request has no credentials or private parameters."""

        if not self.enabled or method.upper() != "GET":
            return False
        if headers:
            lowered = {key.lower() for key in headers}
            if lowered & {"authorization", "proxy-authorization", "cookie"}:
                return False
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        if "@" in parts.netloc:
            return False
        for key, _ in parse_qsl(parts.query, keep_blank_values=True):
            if key.lower() in self._sanitizer.query_keys:
                return False
        return True

    def is_response_cacheable(self, status_code: int, headers: Mapping[str, str]) -> bool:
        """Return ``True`` when the response is public and safe to persist."""

        if not self.enabled or status_code != 200:
            return False
        lowered = {key.lower(): value for key, value in headers.items()}
        if "set-cookie" in lowered:
            return False
        directives, _ = _parse_cache_control(lowered.get("cache-control"))
        return not ("no-store" in directives or "private" in directives)

    def get(self, url: str) -> CacheEntry | None:
        """Return a non-expired cached entry for ``url``, updating ``accessed_at``."""

        if not self.enabled:
            return None
        path = self._path_for(url)
        if not path.is_file():
            return None

        entry = self._read_entry(path)
        if entry is None:
            path.unlink(missing_ok=True)
            return None

        now = self._now()
        if (now - entry.stored_at) > self.retention_seconds:
            path.unlink(missing_ok=True)
            return None

        updated = CacheEntry(
            url=entry.url,
            status_code=entry.status_code,
            headers=entry.headers,
            body=entry.body,
            etag=entry.etag,
            last_modified=entry.last_modified,
            stored_at=entry.stored_at,
            accessed_at=now,
            max_age=entry.max_age,
        )
        self._write_entry(path, updated)
        return updated

    def is_fresh(self, entry: CacheEntry) -> bool:
        """Return ``True`` if ``entry`` can be served directly via ``max-age``."""

        if not self.enabled or entry.max_age is None or entry.max_age <= 0:
            return False
        directives, _ = _parse_cache_control(entry.headers.get("cache-control"))
        if "no-cache" in directives:
            return False
        age = self._now() - entry.stored_at
        if age < 0:
            return False
        return age < min(entry.max_age, self.retention_seconds)

    def conditional_headers(self, entry: CacheEntry) -> dict[str, str]:
        """Build ``If-None-Match`` / ``If-Modified-Since`` headers for revalidation."""

        headers: dict[str, str] = {}
        if entry.etag:
            headers["If-None-Match"] = entry.etag
        if entry.last_modified:
            headers["If-Modified-Since"] = entry.last_modified
        return headers

    def put(
        self,
        url: str,
        *,
        status_code: int,
        headers: Mapping[str, str],
        body: bytes,
    ) -> bool:
        """Persist a cacheable response and enforce retention/size bounds."""

        if not self.is_response_cacheable(status_code, headers):
            return False

        safe_headers = _extract_safe_headers(headers)
        _, max_age = _parse_cache_control(safe_headers.get("cache-control"))
        now = self._now()
        entry = CacheEntry(
            url=self._sanitizer.redact_url(url),
            status_code=status_code,
            headers=safe_headers,
            body=body,
            etag=safe_headers.get("etag"),
            last_modified=safe_headers.get("last-modified"),
            stored_at=now,
            accessed_at=now,
            max_age=max_age,
        )
        encoded = _encode_entry(entry)
        if len(encoded) > self.max_size_bytes:
            return False

        atomic_write_bytes(self._path_for(url), encoded)
        self.evict()
        return True

    def refresh(
        self, url: str, entry: CacheEntry, response_headers: Mapping[str, str]
    ) -> CacheEntry:
        """Update timestamps and metadata for a cached entry after HTTP 304."""

        merged_headers = dict(entry.headers)
        merged_headers.update(_extract_safe_headers(response_headers))
        _, max_age = _parse_cache_control(merged_headers.get("cache-control"))
        now = self._now()
        refreshed = CacheEntry(
            url=entry.url,
            status_code=entry.status_code,
            headers=merged_headers,
            body=entry.body,
            etag=merged_headers.get("etag") or entry.etag,
            last_modified=merged_headers.get("last-modified") or entry.last_modified,
            stored_at=now,
            accessed_at=now,
            max_age=max_age,
        )
        encoded = _encode_entry(refreshed)
        if len(encoded) <= self.max_size_bytes:
            atomic_write_bytes(self._path_for(url), encoded)
            self.evict()
        return refreshed

    def evict(self) -> None:
        """Remove expired files and evict least-recently-accessed entries above quota."""

        if not self._root.is_dir():
            return
        now = self._now()
        surviving: list[tuple[float, float, int, Path]] = []
        total_bytes = 0

        for path in sorted(self._root.rglob("*.json")):
            if not path.is_file():
                continue
            try:
                size = path.stat().st_size
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                path.unlink(missing_ok=True)
                continue
            if not isinstance(raw, dict):
                path.unlink(missing_ok=True)
                continue
            stored_at = raw.get("stored_at")
            accessed_at = raw.get("accessed_at")
            if not isinstance(stored_at, (int, float)) or not isinstance(accessed_at, (int, float)):
                path.unlink(missing_ok=True)
                continue
            if (now - float(stored_at)) > self.retention_seconds:
                path.unlink(missing_ok=True)
                continue
            total_bytes += size
            surviving.append((float(accessed_at), float(stored_at), size, path))

        if total_bytes <= self.max_size_bytes:
            return

        surviving.sort(key=lambda item: (item[0], item[1], str(item[3])))
        for _, _, size, path in surviving:
            if total_bytes <= self.max_size_bytes:
                break
            path.unlink(missing_ok=True)
            total_bytes -= size

    def clear(self) -> None:
        """Delete all cached HTTP entries under this cache directory."""

        if not self._root.is_dir():
            return
        for path in self._root.rglob("*.json"):
            path.unlink(missing_ok=True)
        for directory in sorted(self._root.rglob("*"), reverse=True):
            if directory.is_dir():
                with contextlib.suppress(OSError):
                    directory.rmdir()

    def stats(self) -> tuple[int, int]:
        """Return ``(entry_count, total_bytes)`` currently stored on disk."""

        if not self._root.is_dir():
            return 0, 0
        count = 0
        total = 0
        for path in self._root.rglob("*.json"):
            if path.is_file():
                count += 1
                with contextlib.suppress(OSError):
                    total += path.stat().st_size
        return count, total

    def _read_entry(self, path: Path) -> CacheEntry | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None

        url = payload.get("url")
        status_code = payload.get("status_code")
        raw_headers = payload.get("headers")
        body_b64 = payload.get("body_b64")
        stored_at = payload.get("stored_at")
        accessed_at = payload.get("accessed_at")
        etag = payload.get("etag")
        last_modified = payload.get("last_modified")
        max_age = payload.get("max_age")

        if (
            not isinstance(url, str)
            or not isinstance(status_code, int)
            or not isinstance(raw_headers, dict)
            or not isinstance(body_b64, str)
            or not isinstance(stored_at, (int, float))
            or not isinstance(accessed_at, (int, float))
        ):
            return None

        headers: dict[str, str] = {}
        for key, value in raw_headers.items():
            if isinstance(key, str) and isinstance(value, str):
                headers[key.lower()] = value

        try:
            body = base64.b64decode(body_b64.encode("ascii"), validate=True)
        except (ValueError, binascii.Error):
            return None

        parsed_max_age: float | None
        if max_age is None:
            parsed_max_age = None
        elif isinstance(max_age, (int, float)):
            parsed_max_age = float(max_age)
        else:
            return None

        return CacheEntry(
            url=url,
            status_code=status_code,
            headers=headers,
            body=body,
            etag=etag if isinstance(etag, str) else None,
            last_modified=last_modified if isinstance(last_modified, str) else None,
            stored_at=float(stored_at),
            accessed_at=float(accessed_at),
            max_age=parsed_max_age,
        )

    def _write_entry(self, path: Path, entry: CacheEntry) -> None:
        encoded = _encode_entry(entry)
        if len(encoded) <= self.max_size_bytes:
            with contextlib.suppress(OSError):
                atomic_write_bytes(path, encoded)


def _extract_safe_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {
        key.lower(): value
        for key, value in headers.items()
        if key.lower() in _SAFE_RESPONSE_HEADERS
    }


def _encode_entry(entry: CacheEntry) -> bytes:
    payload: dict[str, object] = {
        "version": "1.0",
        "url": entry.url,
        "status_code": entry.status_code,
        "headers": entry.headers,
        "etag": entry.etag,
        "last_modified": entry.last_modified,
        "stored_at": entry.stored_at,
        "accessed_at": entry.accessed_at,
        "max_age": entry.max_age,
        "body_b64": base64.b64encode(entry.body).decode("ascii"),
    }
    return (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
