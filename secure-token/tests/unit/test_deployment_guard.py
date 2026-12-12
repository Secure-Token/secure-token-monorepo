import pytest

from src.st_app.deployment import (
    DeploymentError,
    configuration_problems,
    verify_deployment,
)

SAFE = {"ST_ENV": "production", "ST_DATA_ENCRYPTION_KEY": "x" * 44, "ST_COOKIE_SECURE": "true",
        "ST_ALLOW_UNSANDBOXED": "false"}


def _env(monkeypatch, **overrides):
    for key, value in {**SAFE, **overrides}.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)


def test_development_never_blocks(monkeypatch):
    _env(monkeypatch, ST_ENV=None, ST_ALLOW_UNSANDBOXED="true", ST_DATA_ENCRYPTION_KEY=None)
    assert configuration_problems() == []
    verify_deployment()


def test_safe_production_config_passes(monkeypatch):
    _env(monkeypatch)
    assert configuration_problems() == []


@pytest.mark.parametrize("override, fragment", [
    ({"ST_ALLOW_UNSANDBOXED": "true"}, "ST_ALLOW_UNSANDBOXED"),
    ({"ST_DATA_ENCRYPTION_KEY": None}, "ST_DATA_ENCRYPTION_KEY"),
    ({"ST_COOKIE_SECURE": "false"}, "ST_COOKIE_SECURE"),
    ({"ST_ALLOW_LOCAL_SERVICES": "true"}, "ST_ALLOW_LOCAL_SERVICES"),
])
def test_unsafe_production_config_refuses_to_start(monkeypatch, override, fragment):
    _env(monkeypatch, **override)
    with pytest.raises(DeploymentError, match=fragment):
        verify_deployment()
