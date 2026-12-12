# Manji Downloader — Project Roadmap

This document outlines the planned progression of **Manji Downloader** from its initial universal adapter foundation to a multi-site, compliance-first anime series downloader and link extractor.

## 1. Milestone 1: Minimum Viable Product (MVP)

The objective of the MVP is to establish the universal **Source Adapter Registry**, the interactive `manji` CLI wizard, and the core downloading/link-export pipeline.

**Status:** Phases 1–5 of the implementation plan are complete. The package, contracts, configuration, selection engine, compliance HTTP layer, downloader, link exporter, organizer, CLI commands, wizard, and packaging all exist and are covered by tests against synthetic mock adapters. **npm `0.1.1` is published** via OIDC trusted publishing with provenance and installable via `npx manji-downloader`. PyPI trusted publishing is configured in CI (`PYPI_ENABLED=true`, `pypi` environment) and is pending pending-publisher registration on `pypi.org`. The MVP is still **not** useful to end users, because no production site adapter exists — that is the remaining blocker below.

### Completed

- Universal Adapter Registry & URL Router with normalized `SeriesCatalog` output.
- Interactive CLI wizard plus `info`, `retrieve`, and `export-links` commands.
- Variant filtering by quality/container and `biggest_size` / `latest` / `most_downloaded` sorting.
- `links.txt` export plus `links-manifest.json`, filename templates, and metadata sidecars.
- Compliant HTTP engine: per-domain `robots.txt`, rate limiting, `Retry-After` backoff, and challenge halting.
- Streaming downloader with atomic writes, Range resume, and conflict policies.
- Unit, integration, and CLI end-to-end tests using only loopback mock servers.
- PyPI/npm packaging, version-sync checks, and a tag-driven release workflow.
- **Distribution go-live:** `manji-downloader@0.1.1` and its five platform packages are published on npm with provenance, installable with `npx manji-downloader` and `npm install -g manji-downloader`. Releases use npm trusted publishing (OIDC), so no long-lived npm token is stored. PyPI trusted publishing is wired in CI and awaiting pending-publisher registration on `pypi.org`.

### Remaining

- **Initial Reference Site Adapter:** the first real adapter is blocked until an authorized source and its approved access method are documented. Until then only synthetic test adapters exist, so `manji adapters list` reports no adapters.

<!-- TODO: document approved access method for this source. -->

## 2. Milestone 2: Version 0.2 (Multi-Site Expansion & Interactive TUI)

The focus of v0.2 is onboarding additional anime site adapters, enriching the terminal UI, and supporting user-authenticated sessions safely.

### Deliverables & Goals

- **Multi-Site Adapter Expansion Pack (Batch 1):** Onboard additional source adapters for user-specified authorized anime catalogs and platforms using the universal `SourceAdapter` interface.
- **Interactive Terminal UI (TUI) Selector:** *(Implemented)* Rich terminal tables displaying the detected site adapter, available categories, selected items, resolutions, containers, formatted file sizes, upload dates, and download counts before confirming download or export.
- **Custom Filename Manifests for External Downloaders:** *(Implemented)* Companion rename manifests (`links-manifest.json`) alongside `links.txt` using `{series_title}/{category}/{series_title} - Episode {episode_number} [{quality}].{ext}`.
- **Per-Site User Session Cookie Support:** *(Implemented)* Ingest user-exported Netscape or JSON session cookies per domain (`SiteCookieStore`) with strict POSIX file permission checks (`chmod 600`) and strict host isolation.
    - Detect authentication challenges, Cloudflare interstitials, or verification prompts on any supported site.
    - Gracefully pause interactive CLI execution (`manji` wizard) and prompt the user with the URL for manual resolution in a standard web browser.
    - Reload per-site cookie files and resume operation once the user confirms completion.
- **Local Catalog Caching:** *(Implemented)* On-disk conditional HTTP response cache (`HttpCache`) supporting `ETag` / `If-None-Match`, `Last-Modified` / `If-Modified-Since`, `Cache-Control: max-age`, TTL/LRU eviction, and privacy guards skipping authenticated or `no-store`/`private` responses.
- **Signed Release Artifacts:** Code-sign Windows binaries, notarize macOS binaries, and publish npm packages with provenance *(npm provenance implemented)*.

<!-- TODO: List specific Batch 1 anime site adapters as target URLs/sites are provided -->

<!-- TODO: document approved access method for this source. -->

## 3. Milestone 3: Version 1.0 (Plugin Ecosystem, Series Sync & Production Readiness)

Version 1.0 represents the stable, production-ready release of Manji Downloader with a drop-in adapter plugin system, incremental series tracking across sites, and compliance audit tools.

### Deliverables & Goals

- **Pluggable Site Adapter Architecture:** *(Implemented)* External adapter packages register through the `manji.adapters` entry-point group (`AdapterRegistry.load_entry_points`) without changing the core package.
- **Cross-Site Series Sync ("Watchlist" Mode):** Track previously downloaded anime episodes locally and fetch or export only newly released episodes across supported sites.
- **Quality & Site Fallback Profiles:** Automatically fall back to a secondary resolution (`720p` if `1080p` is missing — *implemented*) or an alternative configured authorized mirror when requested by the user.
- **Media Server Metadata Sidecars:** Support exporting series and episode metadata in standardized media center formats (Jellyfin / Plex / Kodi NFO, JSON-LD, YAML — *`series.json` / `episode.yaml` implemented*).
- **Compliance Audit Tooling (`manji audit`):** *(Implemented)* Dedicated sub-command (`manji audit [--site <id>] [--check-robots]`) to inspect active site adapters, verify credential hygiene and rate-limit safety (`>= 1.0s`), and optionally verify `robots.txt` policies before launching batch jobs.
- **Resumable Transfers & Exclusion Registry:** Full byte-range resume on interrupted direct downloads *(implemented)* and automated synchronization with the maintainer-managed domain opt-out list.
- **Broader Distribution:** Homebrew, Scoop, and winget manifests alongside npm and PyPI.

<!-- TODO: Identify candidate authorized anime platforms for official v1.0 adapter certification -->
