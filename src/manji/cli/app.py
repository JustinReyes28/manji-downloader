"""Typer application and command wiring."""

from __future__ import annotations

import functools
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer
from rich.console import Console
from rich.table import Table

from manji.adapters import AuthMode, SiteMetadata, get_registry
from manji.app import RangeSelection, ResolvedPlan, Services
from manji.config import AppConfig, LoadedConfig, SiteAdapterConfig, load_config
from manji.domain import CATEGORY_ORDER, Category
from manji.errors import ConfigError, ManjiError, SelectionError, UnsupportedSiteError
from manji.net.cookies import load_cookie_file
from manji.selection.selector import SortCriterion
from manji.version import BUILD_DATE, COMMIT, __version__

console = Console()
error_console = Console(stderr=True)

SORT_ALIASES = {
    "biggest-size": SortCriterion.BIGGEST_SIZE,
    "biggest_size": SortCriterion.BIGGEST_SIZE,
    "latest": SortCriterion.LATEST,
    "most-downloaded": SortCriterion.MOST_DOWNLOADED,
    "most_downloaded": SortCriterion.MOST_DOWNLOADED,
}

ServicesFactory = Callable[[LoadedConfig], Services]
_services_factory: ServicesFactory | None = None


def set_services_factory(factory: ServicesFactory | None) -> None:
    """Override service construction (used by tests to inject loopback clients)."""

    global _services_factory
    _services_factory = factory


def _build_services(loaded: LoadedConfig, *, strict_cookies: bool = True) -> Services:
    if _services_factory is not None:
        return _services_factory(loaded)
    return Services.build(
        loaded,
        registry=get_registry(),
        discover_plugins=True,
        strict_cookies=strict_cookies,
    )


class ManjiApp(typer.Typer):
    """Typer app that maps ``ManjiError`` to the documented exit codes."""

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return super().__call__(*args, **kwargs)
        except ManjiError as error:
            _exit_with_error(error)
        except KeyboardInterrupt:
            error_console.print("[yellow]interrupted[/yellow]")
            raise SystemExit(130) from None


def guarded[F: Callable[..., Any]](command: F) -> F:
    """Map domain errors raised by a command to its documented exit code."""

    @functools.wraps(command)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return command(*args, **kwargs)
        except ManjiError as error:
            _exit_with_error(error)

    return wrapper  # type: ignore[return-value]


@dataclass(slots=True)
class CliState:
    """Values resolved by the root callback and shared with subcommands."""

    config_path: str | None = None
    loaded: LoadedConfig | None = None

    @property
    def config(self) -> AppConfig:
        if self.loaded is None:
            return AppConfig()
        return self.loaded.config

    def services(self, *, strict_cookies: bool = True) -> Services:
        active = self.loaded or load_config(explicit=self.config_path)
        return _build_services(active, strict_cookies=strict_cookies)


app = ManjiApp(
    name="manji",
    help=(
        "Compliance-first retrieval for authorized anime series. "
        "Run without arguments for the interactive wizard."
    ),
    no_args_is_help=False,
    invoke_without_command=True,
    add_completion=False,
)

adapters_app = typer.Typer(
    name="adapters",
    help="Inspect registered site adapters.",
    no_args_is_help=True,
)
app.add_typer(adapters_app, name="adapters")


def _format_version() -> str:
    parts = [f"manji {__version__}"]
    if COMMIT:
        parts.append(f"commit {COMMIT}")
    if BUILD_DATE:
        parts.append(f"built {BUILD_DATE}")
    return " | ".join(parts)


def parse_sort(value: str | None) -> SortCriterion | None:
    """Map a CLI sort value (``biggest-size``) to the enum."""

    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in SORT_ALIASES:
        return SORT_ALIASES[normalized]
    allowed = ", ".join(sorted(SORT_ALIASES))
    raise ConfigError(f"Unknown sort criterion {value!r}. Choose one of: {allowed}.")


@app.callback(invoke_without_command=True)
@guarded
def _root(
    ctx: typer.Context,
    config: Annotated[
        str | None,
        typer.Option("--config", help="Path to a manji configuration file."),
    ] = None,
) -> None:
    """Run ``manji`` commands with an optional configuration file."""

    loaded = load_config(explicit=config)
    for warning in loaded.warnings:
        error_console.print(f"[yellow]warning:[/yellow] {warning}")
    ctx.obj = CliState(config_path=config, loaded=loaded)

    if ctx.invoked_subcommand is not None:
        return
    if not sys.stdin.isatty():
        raise ConfigError(
            "No command given and stdin is not a terminal. Use 'manji retrieve', "
            "'manji export-links', or 'manji info' with explicit flags."
        )

    from manji.cli.wizard import run_interactive

    services = ctx.obj.services()
    try:
        code = run_interactive(services)
    finally:
        services.close()
    raise typer.Exit(code=code)


@app.command("version")
@guarded
def version_command() -> None:
    """Print version and build metadata."""

    typer.echo(_format_version())


@adapters_app.command("list")
@guarded
def adapters_list(ctx: typer.Context) -> None:
    """List registered site adapters."""

    if _services_factory is None:
        state = ctx.obj if isinstance(ctx.obj, CliState) else CliState()
        plugin_result = get_registry().load_entry_points(config=state.config)
        for warning in plugin_result.warnings:
            error_console.print(f"[yellow]warning:[/yellow] {warning}")

    entries = get_registry().list_supported_sites()
    if not entries:
        typer.echo("No adapters registered.")
        return

    table = Table(title="Registered adapters")
    table.add_column("ID", style="bold")
    table.add_column("Name")
    table.add_column("Domains")
    table.add_column("Auth")
    table.add_column("Min delay (s)", justify="right")
    for metadata in entries:
        table.add_row(
            metadata.id,
            metadata.display_name,
            ", ".join(metadata.domains),
            metadata.auth_mode.value,
            f"{metadata.default_min_request_delay_seconds:g}",
        )
    console.print(table)


def _audit_credentials(
    auth_mode: AuthMode, cfg: SiteAdapterConfig | None, status: str
) -> tuple[str, str]:
    if auth_mode is AuthMode.NONE:
        if cfg is not None and cfg.cookie_file:
            try:
                records = load_cookie_file(Path(cfg.cookie_file))
            except ConfigError as error:
                return f"invalid cookie file ({error})", "fail"
            return f"{len(records)} cookie(s) loaded", "ok"
        return "none required", "ok"

    if auth_mode is AuthMode.COOKIE_SESSION:
        if cfg is None or not cfg.cookie_file:
            if status == "disabled":
                return "not configured (disabled)", "ok"
            return "missing cookie_file", "fail" if status == "enabled" else "warn"
        try:
            records = load_cookie_file(Path(cfg.cookie_file))
        except ConfigError as error:
            return f"invalid cookie file ({error})", "fail"
        return f"{len(records)} cookie(s) loaded", "ok"

    if cfg is not None and cfg.api_key_env:
        return "configured", "ok"
    if status == "disabled":
        return "not configured (disabled)", "ok"
    return "missing credential", "fail" if status == "enabled" else "warn"


def _audit_robots(
    services: Services,
    domains: tuple[str, ...],
    *,
    status: str,
    check_robots: bool,
) -> tuple[str, str]:
    if not check_robots:
        return "skipped (offline)", "ok"
    if status == "disabled":
        return "skipped (disabled)", "ok"
    if not domains:
        return "no domain", "fail"

    inspections = [services.client.inspect_robots(f"https://{domain}/") for domain in domains]
    failures = [
        f"{domain}: {inspection.status}"
        for domain, inspection in zip(domains, inspections, strict=True)
        if not inspection.allowed
    ]
    if failures:
        return ", ".join(failures), "fail"

    delays = [
        f"{inspection.crawl_delay:g}s"
        for inspection in inspections
        if inspection.crawl_delay is not None
    ]
    if delays:
        return f"allowed (crawl-delay {', '.join(delays)})", "ok"
    return "allowed", "ok"


def _matching_config(
    site_id: str,
    meta: SiteMetadata | None,
    configured: dict[str, SiteAdapterConfig],
) -> SiteAdapterConfig | None:
    if site_id in configured:
        return configured[site_id]
    if meta is not None:
        known = {domain.strip().lower() for domain in meta.domains}
        for cfg in configured.values():
            if cfg.base_domain.strip().lower() in known:
                return cfg
    return None


@app.command("audit")
@guarded
def audit_command(
    ctx: typer.Context,
    site: Annotated[str | None, typer.Option("--site", help="Audit a single adapter ID.")] = None,
    check_robots: Annotated[
        bool,
        typer.Option(
            "--check-robots",
            help="Fetch and verify robots.txt for each active domain.",
        ),
    ] = False,
) -> None:
    """Audit active adapters, rate limits, credentials, and robots.txt compliance."""

    services: Services = ctx.obj.services(strict_cookies=False)
    try:
        registered = {meta.id: meta for meta in services.registry.list_supported_sites()}
        configured = services.config.site_adapters
        all_ids = sorted(set(registered) | set(configured))

        if site is not None:
            if site not in all_ids:
                raise UnsupportedSiteError(
                    f"Unknown adapter {site!r}. Run 'manji adapters list' to see supported sites."
                )
            target_ids = [site]
        else:
            target_ids = all_ids

        summary = Table(title="Global compliance settings")
        summary.add_column("Setting", style="bold")
        summary.add_column("Value")
        summary.add_row(
            "robots.txt enforcement",
            "enabled" if services.config.network.respect_robots_txt else "disabled",
        )
        summary.add_row(
            "Max concurrency per site",
            str(services.config.rate_limits.max_concurrent_requests_per_site),
        )
        summary.add_row(
            "Default request delay",
            f"{services.config.rate_limits.default_request_delay_seconds:g}s",
        )
        summary.add_row(
            "Log secret sanitization",
            "enabled" if services.config.logging.sanitize_secrets else "disabled",
        )
        cache_cfg = services.config.cache
        summary.add_row(
            "HTTP cache",
            (
                f"{'enabled' if cache_cfg.enabled else 'disabled'} "
                f"({cache_cfg.directory}, max {cache_cfg.max_size_mb} MB, "
                f"{cache_cfg.retention_hours}h)"
            ),
        )
        console.print(summary)

        if not target_ids:
            console.print("No adapters registered or configured.")
            return

        audit_table = Table(title="Adapter compliance audit")
        audit_table.add_column("Site ID", style="bold")
        audit_table.add_column("Status")
        audit_table.add_column("Domains")
        audit_table.add_column("Auth")
        audit_table.add_column("Effective Delay (s)", justify="right")
        audit_table.add_column("Credentials")
        audit_table.add_column("Robots")
        audit_table.add_column("Result")

        has_failure = False
        for site_id in target_ids:
            meta = registered.get(site_id)
            cfg = _matching_config(site_id, meta, configured)

            if cfg is not None and not cfg.enabled:
                status = "disabled"
            elif meta is None:
                status = "unregistered"
            else:
                status = "enabled"

            domains = tuple(
                dict.fromkeys(
                    [
                        *(meta.domains if meta is not None else ()),
                        *([cfg.base_domain] if cfg is not None else ()),
                    ]
                )
            )
            auth_mode = (
                meta.auth_mode
                if meta is not None
                else (cfg.auth_mode if cfg is not None else AuthMode.NONE)
            )
            effective_delay = max(
                meta.default_min_request_delay_seconds if meta is not None else 0.0,
                cfg.min_request_delay_seconds if cfg is not None else 0.0,
            )

            cred_note, cred_level = _audit_credentials(auth_mode, cfg, status)
            robots_note, robots_level = _audit_robots(
                services, domains, status=status, check_robots=check_robots
            )

            if effective_delay < 1.0 or cred_level == "fail" or robots_level == "fail":
                result_label = "FAIL"
                has_failure = True
            elif status == "unregistered" or cred_level == "warn":
                result_label = "WARN"
            else:
                result_label = "PASS"

            audit_table.add_row(
                site_id,
                status,
                ", ".join(domains) if domains else "-",
                auth_mode.value,
                f"{effective_delay:g}",
                cred_note,
                robots_note,
                result_label,
            )

        console.print(audit_table)
        if has_failure:
            raise typer.Exit(code=4)
    finally:
        services.close()


def _ranges_from_flags(
    config: AppConfig,
    episodes: str | None,
    ovas: str | None,
    movies: str | None,
    specials: str | None,
) -> RangeSelection:
    defaults = RangeSelection.from_config(config)
    return RangeSelection(
        episodes=episodes if episodes is not None else defaults.episodes,
        ovas=ovas if ovas is not None else defaults.ovas,
        movies=movies if movies is not None else defaults.movies,
        specials=specials if specials is not None else defaults.specials,
    )


def _print_plan(plan: ResolvedPlan, *, verbose: bool) -> None:
    table = Table(title=plan.catalog.title)
    table.add_column("Category")
    table.add_column("Selected", justify="right")
    table.add_column("Available", justify="right")
    selected = plan.counts()
    for category in CATEGORY_ORDER:
        table.add_row(
            category.display_name,
            str(selected[category]),
            str(plan.catalog.count(category)),
        )
    console.print(table)

    if verbose:
        detail = Table(title="Selected variants")
        detail.add_column("Category")
        detail.add_column("No.", justify="right")
        detail.add_column("Title")
        detail.add_column("Quality")
        detail.add_column("Container")
        detail.add_column("Size", justify="right")
        detail.add_column("Uploaded")
        detail.add_column("Downloads", justify="right")
        for entry in plan.selection:
            detail.add_row(
                entry.category.display_name,
                f"{entry.item.number:02d}",
                entry.item.title,
                entry.variant.quality,
                entry.variant.container,
                f"{entry.variant.size_bytes:,}",
                entry.variant.uploaded_at.isoformat() if entry.variant.uploaded_at else "-",
                str(entry.variant.download_count),
            )
        console.print(detail)

    console.print(
        f"Source: [bold]{plan.catalog.site_id}[/bold] | "
        f"Quality: [bold]{plan.quality or 'best'}[/bold] | "
        f"Sort: [bold]{plan.sort.value}[/bold] | Items: [bold]{plan.total}[/bold]"
    )


def _resolve_plan(
    services: Services,
    series_url: str,
    *,
    ranges: RangeSelection,
    quality: str | None,
    sort: SortCriterion | None,
) -> ResolvedPlan:
    return services.resolve_plan(series_url, ranges=ranges, quality=quality, sort=sort)


@app.command("info")
@guarded
def info_command(
    ctx: typer.Context,
    series_url: Annotated[str, typer.Argument(help="Series URL to inspect.")],
    episodes: Annotated[str | None, typer.Option(help="Episode range (e.g. 1-12).")] = None,
    ovas: Annotated[str | None, typer.Option(help="OVA range, or 0 for none.")] = None,
    movies: Annotated[str | None, typer.Option(help="Movie range, or 0 for none.")] = None,
    specials: Annotated[str | None, typer.Option(help="Special range, or 0 for none.")] = None,
    quality: Annotated[str | None, typer.Option(help="Quality label, or 'best'.")] = None,
    sort: Annotated[
        str | None, typer.Option(help="biggest-size | latest | most-downloaded.")
    ] = None,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Show every selected item.")
    ] = False,
) -> None:
    """Inspect a series catalog without downloading anything."""

    services: Services = ctx.obj.services()
    try:
        ranges = _ranges_from_flags(services.config, episodes, ovas, movies, specials)
        plan = _resolve_plan(
            services,
            series_url,
            ranges=ranges,
            quality=quality,
            sort=parse_sort(sort),
        )
        _print_plan(plan, verbose=verbose)
    finally:
        services.close()


@app.command("retrieve")
@guarded
def retrieve_command(
    ctx: typer.Context,
    series_url: Annotated[str, typer.Argument(help="Series URL to download.")],
    episodes: Annotated[str | None, typer.Option(help="Episode range (e.g. 1-12).")] = None,
    ovas: Annotated[str | None, typer.Option(help="OVA range, or 0 for none.")] = None,
    movies: Annotated[str | None, typer.Option(help="Movie range, or 0 for none.")] = None,
    specials: Annotated[str | None, typer.Option(help="Special range, or 0 for none.")] = None,
    quality: Annotated[str | None, typer.Option(help="Quality label, or 'best'.")] = None,
    sort: Annotated[
        str | None, typer.Option(help="biggest-size | latest | most-downloaded.")
    ] = None,
    output_dir: Annotated[
        Path | None, typer.Option("--output-dir", help="Override the configured output directory.")
    ] = None,
) -> None:
    """Download the selected items through the compliant client."""

    services: Services = ctx.obj.services()
    try:
        if output_dir is not None:
            services.config.storage.base_output_directory = str(output_dir)
        ranges = _ranges_from_flags(services.config, episodes, ovas, movies, specials)
        plan = _resolve_plan(
            services,
            series_url,
            ranges=ranges,
            quality=quality,
            sort=parse_sort(sort),
        )
        _print_plan(plan, verbose=False)
        report = services.retrieve(plan, stop_event=threading.Event())
        for entry, message in report.failures:
            error_console.print(f"[red]failed[/red] {entry.item.title}: {message}")
        console.print(
            f"Downloaded [bold]{report.downloaded}[/bold] item(s); "
            f"skipped {report.skipped}; failed {len(report.failures)}."
        )
        if report.failures:
            raise typer.Exit(code=6)
    finally:
        services.close()


@app.command("export-links")
@guarded
def export_links_command(
    ctx: typer.Context,
    series_url: Annotated[str, typer.Argument(help="Series URL to resolve.")],
    episodes: Annotated[str | None, typer.Option(help="Episode range (e.g. 1-24).")] = None,
    ovas: Annotated[str | None, typer.Option(help="OVA range, or 0 for none.")] = None,
    movies: Annotated[str | None, typer.Option(help="Movie range, or 0 for none.")] = None,
    specials: Annotated[str | None, typer.Option(help="Special range, or 0 for none.")] = None,
    quality: Annotated[str | None, typer.Option(help="Quality label, or 'best'.")] = None,
    sort: Annotated[
        str | None, typer.Option(help="biggest-size | latest | most-downloaded.")
    ] = None,
    export_file: Annotated[
        Path | None, typer.Option("--export-file", help="Path for the generated links.txt.")
    ] = None,
    manifest_file: Annotated[
        Path | None, typer.Option("--manifest-file", help="Path for links-manifest.json.")
    ] = None,
) -> None:
    """Resolve links and write links.txt plus the optional manifest."""

    services: Services = ctx.obj.services()
    try:
        ranges = _ranges_from_flags(services.config, episodes, ovas, movies, specials)
        plan = _resolve_plan(
            services,
            series_url,
            ranges=ranges,
            quality=quality,
            sort=parse_sort(sort),
        )
        _print_plan(plan, verbose=False)
        links, manifest, warnings = services.export(
            plan, links_path=export_file, manifest_path=manifest_file
        )
    finally:
        services.close()

    console.print(f"Wrote [bold]{links}[/bold] ({plan.total} URL(s))")
    if manifest is not None:
        console.print(f"Wrote [bold]{manifest}[/bold]")
    for warning in warnings:
        error_console.print(f"[yellow]warning:[/yellow] {warning}")


def _exit_with_error(error: ManjiError) -> NoReturn:
    error_console.print(f"[red]error:[/red] {error}")
    raise SystemExit(error.exit_code)


def main() -> None:
    """Console-script entry point."""

    app()


__all__ = [
    "Category",
    "ManjiApp",
    "SelectionError",
    "app",
    "guarded",
    "main",
    "parse_sort",
]
