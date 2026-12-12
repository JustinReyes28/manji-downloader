# Manji Downloader — Architecture & System Design

This document details the high-level architecture, module decomposition, and multi-site extension patterns of **Manji Downloader**. The system is designed as a compliance-first, universal anime series retrieval assistant where new site adapters can be plugged in seamlessly over time without modifying the core CLI, filtering engine, or downloader.

## 1. System Overview

Manji Downloader follows a pipelined, layered architecture. When a user pastes an anime series URL from any supported site, the URL flows through the **Multi-Site Adapter Registry**, policy validation, catalog normalization, interactive user selection (category, episode range, quality, sorting), rate-limited variant resolution, and final execution (direct local download or `links.txt` batch export).

### Core Architectural Principles

- **Universal Multi-Site Extensibility:** Site-specific catalog structures are isolated inside modular Source Adapters that normalize data into a single universal `SeriesCatalog` and `MediaVariant` model.
- **Interactive & Batch Dual-Mode:** Supports both guided interactive terminal menus (`manji`) and non-interactive CLI flag execution.
- **Compliance by Design:** Per-domain policy checks (`robots.txt`, rate limits) sit directly in the request execution path across all registered site adapters.
- **Fail-Safe Operation:** Non-bypassable guardrails ensure requests halt immediately upon permission denial, Cloudflare/anti-bot interstitials, or unrecognized challenges.
- **Zero Evasion:** Strict absence of fingerprint spoofing, headless browser evasion, DRM decryption, or automated CAPTCHA-solving hooks.

<!-- TODO: Insert architecture diagram: [Pasted URL] -> [Adapter Registry] -> [Site Adapter (1..N)] -> [Normalized SeriesCatalog] -> [Interactive Range/Quality Selector] -> [Downloader / links.txt Exporter] -->

## 2. Module Decomposition

### 2.1 CLI Parser & Interactive Prompt Engine

- **Responsibility:** Ingest command-line arguments, manage the `manji` interactive terminal wizard, validate episode range syntax, audit compliance readiness (`manji audit`), and dispatch commands to core controllers.
- **Key Functions:**
    - **Interactive Wizard:** Prompts the user to paste an anime series URL, displays the automatically detected site adapter and discovered item counts (Main Episodes, OVAs, Movies, Specials), accepts range inputs (e.g., `1-12` or `0` for none), presents quality/sorting choices, renders a detailed table of selected variants (resolution, container, size, upload date, downloads), and handles interactive challenge handoff.
    - **Compliance Audit (`manji audit`):** Inspects global compliance settings, configured/registered adapters, effective request delays (`>= 1.0s`), credential/cookie hygiene, and optional live `robots.txt` checks (`--check-robots`).
    - **Range Expression Parser:** Parses and validates range strings (`1-24`, `1-1`, comma-separated lists, or `0`) against the total available items in each category.
    - **Configuration Merging:** Merges CLI flags, interactive choices, per-site adapter settings, and global configuration defaults.

<!-- TODO: Define CLI argument schema and interactive state machine interfaces -->

### 2.2 Multi-Site Adapter Registry & Source Adapter Interface

- **Responsibility:** Enable universal compatibility across multiple anime platforms by dynamically routing incoming URLs to the appropriate site module and normalizing the results.
- **Adapter Registry Functions:**
    - `register(adapter)`: Registers a site adapter into the active runtime catalog.
    - `load_entry_points()`: Discovers and instantiates external adapter plugins registered under the `manji.adapters` Python entry-point group (supporting adapter classes, factories, or pre-built instances, logging warnings without crashing on broken plugins).
    - `resolve_for_url(url)`: Matches the pasted URL's domain and path pattern against registered adapters and returns the matching handler (or a clear unsupported-site message).
    - `list_supported_sites()`: Returns metadata on all registered site adapters, their supported URL patterns, and authentication requirements.
- **Source Adapter Interface Contract (Implemented per Site):**
    - `get_site_metadata()`: Returns the adapter's unique slug, display name, supported domains, and default rate-limit profile.
    - `can_handle(url)`: Inspects an incoming anime series or episode URL to confirm compatibility.
    - `validate_access(target)`: Verifies whether required API tokens or user session credentials are present for that site.
    - `resolve_series_catalog(series_url)`: Queries the site's authorized endpoints to return a normalized `SeriesCatalog` containing the series title and categorized lists of `Episodes`, `OVAs`, `Movies`, and `Specials`.
    - `resolve_episode_variants(episode_item)`: Queries the site's authorized endpoints for a specific episode to return normalized `MediaVariant` objects (resolution/quality tag, container format, byte size, upload timestamp, download count, and direct URL).
- **Onboarding New Sites Later Down the Road:**
    - Adding support for a new anime site requires only creating a new adapter class implementing the protocol above and registering its host patterns—no changes are required in the CLI prompt engine, quality sorter, or downloader. Third-party adapters can ship as separate Python packages that register through the `manji.adapters` entry-point group.

<!-- TODO: document approved access method for this source. -->

<!-- TODO: Add per-site adapter specification stubs as target anime sites are provided -->

In the Python implementation, `SourceAdapter` is a `typing.Protocol` with synchronous methods and adapters are plain classes. The registry and public plugin imports live in `manji.adapters`.

### 2.3 Variant Filtering & Sorting Engine

- **Responsibility:** Filter and rank normalized candidate files for each selected episode across any supported site according to user criteria.
- **Key Functions:**
    - **Category & Range Filtering:** Restricts processing to the exact subset of Episodes, OVAs, Movies, and Specials selected by the user.
    - **Quality / Format Matching:** Filters available variants by target resolution (`1080p`, `720p`, `480p`), codec, or container (`MKV`, `MP4`), with configurable fallback rules if a preferred resolution is unavailable on that site.
    - **Deterministic Sorting Criteria:** Selects the winning file variant per episode using the user's chosen sorting rule:
        - `Biggest Size`: Selects the variant with the largest byte size.
        - `Latest`: Selects the variant with the newest upload/publication timestamp.
        - `Most Downloaded`: Selects the variant with the highest verified download count.

<!-- TODO: Define tie-breaker precedence rules when multiple variants match quality criteria -->

### 2.4 HTTP Client Abstraction

- **Responsibility:** Provide a centralized network layer shared by all site adapters, encapsulating session handling, headers, timeouts, and transport security.
- **Capabilities:**
    - Configurable connection pooling and per-domain persistent sessions.
    - Standardized TLS configuration adhering to secure system defaults.
    - Interceptor chain for telemetry, per-domain rate limiting, and response validation.

### 2.5 Per-Domain Rate Limiter

- **Responsibility:** Regulate request frequency independently for each supported anime site—especially when resolving download links across dozens of episodes—to protect remote infrastructure from overloading.
- **Mechanisms:**
    - Independent per-host limiter state with configurable minimum delays.
    - Immediate compliance with `Retry-After` headers on HTTP 429 / 503 responses.
    - Configurable per-site minimum delays between consecutive episode metadata lookups.
    - Strict concurrency caps (replacing unthrottled multi-threading with bounded, polite worker pools).

### 2.6 Cache Layer

- **Responsibility:** Minimize redundant network roundtrips across supported sites by caching public `GET` responses (series catalogs, episode variant lists) and `robots.txt` records.
- **Key Functions:**
    - On-disk conditional HTTP response cache (`HttpCache`) supporting `ETag`/`If-None-Match`, `Last-Modified`/`If-Modified-Since`, and `Cache-Control: max-age` freshness hits with `304 Not Modified` revalidation.
    - Privacy guards that refuse caching requests carrying `Authorization`/`Cookie` headers or sensitive query parameters (`token`, `sig`, `auth`, `key`, etc.), as well as responses with `Set-Cookie` or `Cache-Control: no-store` / `private`.
    - `robots.txt` policy caching (`RobotsCache`) respecting `Cache-Control` max-age per domain and checked before serving cached hits.
    - Local cache eviction policies based on TTL (`retention_hours`) and disk usage quotas (`max_size_mb` LRU eviction).

### 2.7 Downloader & Batch Link Exporter (links.txt)

- **Responsibility:** Execute the final retrieval plan either by streaming files locally or exporting structured link lists for external download managers.
- **Direct Downloader Functions:**
    - Chunked streaming to prevent high memory consumption on large anime video files.
    - Atomic writes via temporary files (write to `.tmp`, verify integrity, rename).
    - Resumable transfers using standard HTTP `Range` headers where supported.
- **Batch Link Exporter Functions (**`links.txt`**):**
    - Generates a clean, newline-separated `links.txt` file containing resolved URLs for bulk import into external tools (e.g., IDM, `aria2`, `wget`, `yt-dlp`).
    - Outputs an optional companion rename/manifest file (`links-manifest.json`) mapping each raw URL to its standardized anime series and episode filename.

### 2.8 Metadata Organizer

- **Responsibility:** Structure downloaded anime assets into clean series/category folders regardless of which site adapter they originated from.
- **Key Functions:**
    - Templated directory tree creation based on universal variables (`{series_title}`, `{site_id}`, `{category}`, `{episode_number}`, `{quality}`).
    - Sidecar file generation (`series.json` or `episode.yaml`) detailing provenance, source adapter ID, source URL, selected variant metrics, and retrieval timestamp.

### 2.9 Logging and Telemetry

- **Responsibility:** Provide comprehensive operational insight while protecting user privacy across all configured site adapters.
- **Key Functions:**
    - Configurable log levels (DEBUG, INFO, WARN, ERROR).
    - Automatic redaction of sensitive data (passwords, API keys, session cookies, signed URL tokens).

### 2.10 Distribution & Packaging

- **Responsibility:** Deliver the same Python core through Python-native and Node-native entry points.
- **Channels:**
    - PyPI package `manji-downloader` with the `manji` console script.
    - npm package `manji-downloader` plus per-platform optional packages containing PyInstaller binaries.
    - Standalone archives attached to GitHub Releases.
- **Rules:**
    - The Python package is the source of truth; the npm launcher contains no site logic.
    - The launcher resolves `manji-downloader-{platform}-{arch}` and spawns the bundled binary with inherited stdio.
    - Platform packages use `os`/`cpu` metadata so npm installs only the matching binary.
    - No `postinstall` downloads; binaries are shipped in optional dependency packages.
    - Python and npm versions must match; releases are tagged `vX.Y.Z`.
    - Built binaries are CI artifacts, never committed.

See [PACKAGING.md](PACKAGING.md) for the build and release process.

## 3. Challenge-Aware HTTP Layer

Because Manji Downloader is designed to interact with diverse external hosts over time, its HTTP layer operates under an explicit "challenge-aware" philosophy. Unlike single-site scrapers (such as [Tokyo-Downloader](https://github.com/MaJoRX0/Tokyo-Downloader)) that break when a site enables Cloudflare protection or attempt brittle bypasses, Manji Downloader addresses challenges strictly through safe, authorized mechanisms:

### Permitted Authentication & Ingestion Paths

1. **Official Site APIs:** Preferred channel whenever a supported anime platform provides a documented developer or catalog API.
2. **User-Provided Session Cookies (`SiteCookieStore`):** Where personal account access is authorized, users may supply their own exported Netscape or JSON browser session cookies per site in a protected local configuration file (`chmod 600` enforced on POSIX). Cookies are isolated strictly to each configured `base_domain`, stripped on cross-origin redirects, and excluded from logs and disk caches.
3. **Manual Browser Handoff:**
    - If a supported site presents an interactive verification prompt, Cloudflare interstitial, CAPTCHA, or re-authentication challenge, Manji Downloader immediately halts automated requests for that domain without retrying.
    - In non-interactive commands, `manji` exits immediately with the manual browser-handoff URL and exit code `4`.
    - In the interactive wizard, `manji` pauses and prompts the user to open the URL in their standard desktop web browser, complete the challenge or authenticate manually, update their local session cookies, and confirm resume (`Services.reload_cookies()` reloads cookies for one follow-up attempt without looping).
4. **Respect for Robots.txt and Terms of Service:**
    - Every domain interaction checks for `robots.txt` directives prior to querying series catalogs or episode links.
    - If an endpoint or user-agent is disallowed by `robots.txt`, the operation aborts with a descriptive status code.

### Architectural Prohibitions (No Evasion)

- **No Fingerprint Manipulation:** No spoofing of TLS/JA3 fingerprints, canvas, WebGL, or browser client headers.
- **No Anti-Bot Circumvention:** No integration with Cloudflare bypass libraries, automated CAPTCHA solvers, proxy rotators, or headless browser stealth plugins.
- **No Paywall or DRM Bypass:** No decryption of encrypted media streams (EME/Widevine/HLS-AES) and no header spoofing to bypass subscription paywalls.

<!-- TODO: document approved access method for this source. -->
