from __future__ import annotations

import pytest

from manji.adapters import AuthMode, SiteMetadata
from manji.adapters.registry import AdapterRegistry
from manji.errors import UnsupportedSiteError
from tests.helpers import StubAdapter, make_metadata

pytestmark = pytest.mark.unit


def test_register_and_route() -> None:
    registry = AdapterRegistry()
    adapter = StubAdapter(make_metadata())
    registry.register(adapter)
    assert registry.resolve_for_url("https://mock-json.test/series/1") is adapter


def test_duplicate_registration_rejected() -> None:
    registry = AdapterRegistry()
    registry.register(StubAdapter(make_metadata()))
    with pytest.raises(ValueError, match="already registered"):
        registry.register(StubAdapter(make_metadata()))


def test_empty_id_rejected() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        SiteMetadata(
            id="",
            display_name="Empty",
            domains=("example.test",),
            default_min_request_delay_seconds=1.0,
            auth_mode=AuthMode.NONE,
        )


def test_metadata_requires_domain() -> None:
    with pytest.raises(ValueError, match="at least one domain"):
        SiteMetadata(
            id="no-domain",
            display_name="No Domain",
            domains=(),
            default_min_request_delay_seconds=1.0,
            auth_mode=AuthMode.NONE,
        )


def test_negative_delay_rejected() -> None:
    with pytest.raises(ValueError, match="negative request delay"):
        SiteMetadata(
            id="neg",
            display_name="Negative",
            domains=("example.test",),
            default_min_request_delay_seconds=-1.0,
            auth_mode=AuthMode.NONE,
        )


def test_unsupported_url() -> None:
    registry = AdapterRegistry()
    registry.register(StubAdapter(make_metadata()))
    with pytest.raises(UnsupportedSiteError):
        registry.resolve_for_url("https://other.test/series/1")


@pytest.mark.parametrize("url", ["ftp://mock-json.test/x", "not-a-url", "https://"])
def test_invalid_urls_rejected(url: str) -> None:
    registry = AdapterRegistry()
    registry.register(StubAdapter(make_metadata()))
    with pytest.raises(UnsupportedSiteError):
        registry.resolve_for_url(url)


def test_listing_is_deterministic() -> None:
    registry = AdapterRegistry()
    registry.register(StubAdapter(make_metadata("zeta", ("zeta.test",))))
    registry.register(StubAdapter(make_metadata("alpha", ("alpha.test",))))
    ids = [meta.id for meta in registry.list_supported_sites()]
    assert ids == ["alpha", "zeta"]


def test_len_and_get() -> None:
    registry = AdapterRegistry()
    adapter = StubAdapter(make_metadata())
    assert len(registry) == 0
    registry.register(adapter)
    assert len(registry) == 1
    assert registry.get("mock-json") is adapter
    assert registry.get("missing") is None
    registry.clear()
    assert len(registry) == 0


def test_load_entry_points_supports_class_factory_instance_and_warnings() -> None:
    class FakeEP:
        def __init__(self, name: str, loader) -> None:
            self.name = name
            self._loader = loader

        def load(self) -> object:
            return self._loader()

    class ClassAdapter(StubAdapter):
        def __init__(self, client: object | None = None, config: object | None = None) -> None:
            super().__init__(make_metadata("class-site", ("class.test",)))
            self.client = client
            self.config = config

    def make_factory_adapter(client: object | None = None) -> StubAdapter:
        assert client == "fake-client"
        return StubAdapter(make_metadata("factory-site", ("factory.test",)))

    prebuilt = StubAdapter(make_metadata("instance-site", ("instance.test",)))
    duplicate = StubAdapter(make_metadata("class-site", ("class.test",)))

    def broken() -> object:
        raise RuntimeError("boom")

    eps = [
        FakeEP("z_broken", broken),
        FakeEP("c_instance", lambda: prebuilt),
        FakeEP("b_factory", lambda: make_factory_adapter),
        FakeEP("a_class", lambda: ClassAdapter),
        FakeEP("d_duplicate", lambda: duplicate),
    ]

    registry = AdapterRegistry()
    result = registry.load_entry_points(
        client="fake-client",
        config="fake-config",
        entry_points_fn=lambda *, group: eps if group == "manji.adapters" else (),
    )

    assert result.loaded == ("class-site", "factory-site", "instance-site")
    assert len(result.warnings) == 1
    assert "z_broken" in result.warnings[0]
    assert [meta.id for meta in registry.list_supported_sites()] == [
        "class-site",
        "factory-site",
        "instance-site",
    ]
    loaded_class = registry.get("class-site")
    assert isinstance(loaded_class, ClassAdapter)
    assert loaded_class.client == "fake-client"
    assert loaded_class.config == "fake-config"


def test_disabled_adapter_in_config_rejected_without_network_call(tmp_path) -> None:
    from manji.app import Services
    from manji.config import AppConfig, LoadedConfig, SiteAdapterConfig

    class ExplodingAdapter(StubAdapter):
        def validate_access(self, target: object) -> None:
            raise AssertionError("validate_access should not run when disabled")

        def resolve_series_catalog(self, series_url: str):
            raise AssertionError("resolve_series_catalog should not run when disabled")

    registry = AdapterRegistry()
    registry.register(ExplodingAdapter(make_metadata("alpha", ("alpha.test",))))
    config = AppConfig(
        site_adapters={
            "alpha": SiteAdapterConfig(enabled=False, base_domain="alpha.test"),
        }
    )
    config.cache.directory = str(tmp_path / "cache")
    services = Services.build(
        LoadedConfig(config=config, path=None), registry=registry, configure=False
    )
    try:
        with pytest.raises(UnsupportedSiteError, match="disabled"):
            services.resolve_catalog("https://alpha.test/series/1")
    finally:
        services.close()
