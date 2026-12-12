from __future__ import annotations

import pytest
from typer.testing import CliRunner

from manji.adapters.registry import get_registry
from manji.cli.app import app
from manji.errors import UnsupportedSiteError
from tests.helpers import StubAdapter, make_metadata

pytestmark = pytest.mark.unit

runner = CliRunner()


def test_version_output() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.output.startswith("manji ")


def test_adapters_list_empty() -> None:
    result = runner.invoke(app, ["adapters", "list"])
    assert result.exit_code == 0
    assert "No adapters registered." in result.output


def test_adapters_list_with_adapter() -> None:
    get_registry().register(StubAdapter(make_metadata()))
    result = runner.invoke(app, ["adapters", "list"])
    assert result.exit_code == 0
    assert "mock-json" in result.output


def test_no_arguments_without_tty_is_a_usage_error() -> None:
    """Phase 5: bare ``manji`` launches the wizard, so non-TTY input is a usage error."""

    result = runner.invoke(app, [])
    assert result.exit_code == 2
    assert "not a terminal" in result.output


def test_help_flag_shows_usage() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Usage" in result.output


def test_supported_commands_are_listed() -> None:
    result = runner.invoke(app, ["--help"])
    for command in ("adapters", "audit", "info", "retrieve", "export-links", "version"):
        assert command in result.output


def test_error_rendering() -> None:
    from manji.cli.app import _exit_with_error

    with pytest.raises(SystemExit) as excinfo:
        _exit_with_error(UnsupportedSiteError("no adapter"))
    assert excinfo.value.code == 3


def test_audit_offline_with_no_adapters(tmp_path) -> None:
    cfg = tmp_path / "manji-config.yaml"
    cfg.write_text("version: '1.0'\n", encoding="utf-8")
    result = runner.invoke(app, ["--config", str(cfg), "audit"])
    assert result.exit_code == 0, result.output
    assert "Global compliance settings" in result.output
    assert "No adapters registered or configured." in result.output


def test_audit_unknown_site_exits_three(tmp_path) -> None:
    cfg = tmp_path / "manji-config.yaml"
    cfg.write_text("version: '1.0'\n", encoding="utf-8")
    result = runner.invoke(app, ["--config", str(cfg), "audit", "--site", "missing"])
    assert result.exit_code == 3


def test_audit_with_registered_and_configured_adapters(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from rich.console import Console

    from manji.cli import app as cli_app

    monkeypatch.setattr(cli_app, "console", Console(width=220))

    cookie = tmp_path / "alpha.txt"
    cookie.write_text("alpha.test\tFALSE\t/\tFALSE\t0\tsid\tsecret-value\n", encoding="utf-8")
    if sys.platform != "win32":
        cookie.chmod(0o600)

    cfg = tmp_path / "manji-config.yaml"
    cfg.write_text(
        f"""
version: "1.0"
site_adapters:
  alpha:
    enabled: true
    base_domain: "alpha.test"
    auth_mode: "cookie_session"
    cookie_file: "{cookie.as_posix()}"
    min_request_delay_seconds: 1.5
  beta:
    enabled: false
    base_domain: "beta.test"
""",
        encoding="utf-8",
    )
    get_registry().register(StubAdapter(make_metadata("alpha", ("alpha.test",))))
    result = runner.invoke(app, ["--config", str(cfg), "audit"])
    assert result.exit_code == 0, result.output
    assert "alpha" in result.output
    assert "beta" in result.output
    assert "1 cookie(s) loaded" in result.output
    assert "secret-value" not in result.output


def test_audit_fails_on_corrupt_cookie_file(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from rich.console import Console

    from manji.cli import app as cli_app

    monkeypatch.setattr(cli_app, "console", Console(width=220))

    bad_cookie = tmp_path / "bad.txt"
    bad_cookie.write_text("not-enough-columns\n", encoding="utf-8")
    if sys.platform != "win32":
        bad_cookie.chmod(0o600)

    cfg = tmp_path / "manji-config.yaml"
    cfg.write_text(
        f"""
version: "1.0"
site_adapters:
  alpha:
    enabled: true
    base_domain: "alpha.test"
    auth_mode: "cookie_session"
    cookie_file: "{bad_cookie.as_posix()}"
""",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["--config", str(cfg), "audit"])
    assert result.exit_code == 4
    assert "FAIL" in result.output
    assert "invalid cookie file" in result.output
