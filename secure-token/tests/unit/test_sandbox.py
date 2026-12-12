import subprocess

import pytest

from src.st_app.sandbox import (
    DEFAULT_SANDBOX_IMAGE,
    FALLBACK_SANDBOX_IMAGE,
    SANDBOX_IMAGE_ENV,
    _select_image,
    run_sandbox,
)


class Completed:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def fake_docker(monkeypatch, *, inspect: int | BaseException = 0, run: object = None):
    """Patch subprocess.run with a fake docker CLI and return the list of recorded calls.

    inspect: returncode for `docker image inspect`, or an exception to raise.
    run: a Completed for `docker run`, or an exception to raise.
    """
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        if command[:2] == ["docker", "info"]:
            return Completed(0)
        if command[:3] == ["docker", "image", "inspect"]:
            if isinstance(inspect, BaseException):
                raise inspect
            return Completed(inspect)
        if command[:2] == ["docker", "run"]:
            if isinstance(run, BaseException):
                raise run
            return run or Completed(0, "ok", "")
        if command[:3] == ["docker", "rm", "-f"]:
            return Completed(0)
        raise AssertionError(f"unexpected command {command}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def docker_run_call(calls):
    return next(call for call in calls if call[:2] == ["docker", "run"])


def inspect_calls(calls):
    return [call for call in calls if call[:3] == ["docker", "image", "inspect"]]


def test_select_image_uses_configured_image_when_present(monkeypatch):
    monkeypatch.setenv(SANDBOX_IMAGE_ENV, "custom-sandbox:1")
    calls = fake_docker(monkeypatch, inspect=0)
    assert _select_image() == "custom-sandbox:1"
    assert inspect_calls(calls) == [["docker", "image", "inspect", "custom-sandbox:1"]]


def test_select_image_defaults_to_project_image(monkeypatch):
    monkeypatch.delenv(SANDBOX_IMAGE_ENV, raising=False)
    calls = fake_docker(monkeypatch, inspect=0)
    assert _select_image() == DEFAULT_SANDBOX_IMAGE
    assert inspect_calls(calls) == [["docker", "image", "inspect", DEFAULT_SANDBOX_IMAGE]]


def test_select_image_treats_blank_env_as_default(monkeypatch):
    monkeypatch.setenv(SANDBOX_IMAGE_ENV, "  ")
    calls = fake_docker(monkeypatch, inspect=0)
    assert _select_image() == DEFAULT_SANDBOX_IMAGE
    assert inspect_calls(calls) == [["docker", "image", "inspect", DEFAULT_SANDBOX_IMAGE]]


def test_select_image_falls_back_when_image_missing(monkeypatch):
    monkeypatch.delenv(SANDBOX_IMAGE_ENV, raising=False)
    fake_docker(monkeypatch, inspect=1)
    assert _select_image() == FALLBACK_SANDBOX_IMAGE


@pytest.mark.parametrize("error", [
    FileNotFoundError("docker"),
    subprocess.TimeoutExpired(cmd="docker", timeout=10),
])
def test_select_image_falls_back_when_inspect_fails(monkeypatch, error):
    monkeypatch.setenv(SANDBOX_IMAGE_ENV, "custom-sandbox:1")
    fake_docker(monkeypatch, inspect=error)
    assert _select_image() == FALLBACK_SANDBOX_IMAGE


def test_select_image_skips_inspect_for_fallback_image(monkeypatch):
    monkeypatch.setenv(SANDBOX_IMAGE_ENV, FALLBACK_SANDBOX_IMAGE)
    calls = fake_docker(monkeypatch, inspect=AssertionError("inspect must not run"))
    assert _select_image() == FALLBACK_SANDBOX_IMAGE
    assert inspect_calls(calls) == []


@pytest.mark.parametrize("inspect, expected", [
    (0, "custom-sandbox:1"),
    (1, FALLBACK_SANDBOX_IMAGE),
])
def test_run_sandbox_uses_selected_image(monkeypatch, tmp_path, inspect, expected):
    monkeypatch.setenv(SANDBOX_IMAGE_ENV, "custom-sandbox:1")
    calls = fake_docker(monkeypatch, inspect=inspect, run=Completed(0, "ok", ""))
    result = run_sandbox(["pytest", "-q"], tmp_path)

    command = docker_run_call(calls)
    image_index = command.index("/workspace", command.index("-w")) + 1
    assert command[image_index:] == [expected, "pytest", "-q"]
    assert "--network=none" in command
    assert result == {
        "returncode": 0,
        "stdout": "ok",
        "stderr": "",
        "isolation_level": "CONTAINER_ISOLATED",
        "image": expected,
    }


def test_run_sandbox_timeout_reports_image_and_removes_container(monkeypatch, tmp_path):
    monkeypatch.setenv(SANDBOX_IMAGE_ENV, "custom-sandbox:1")
    calls = fake_docker(
        monkeypatch, inspect=0, run=subprocess.TimeoutExpired(cmd="docker", timeout=1)
    )
    result = run_sandbox(["pytest", "-q"], tmp_path, timeout=1)

    command = docker_run_call(calls)
    assert "custom-sandbox:1" in command
    container_name = command[command.index("--name") + 1]
    assert ["docker", "rm", "-f", container_name] in calls
    assert result["returncode"] is None
    assert result["isolation_level"] == "CONTAINER_ISOLATED"
    assert result["image"] == "custom-sandbox:1"


def test_restricted_process_result_has_no_image(monkeypatch, tmp_path):
    def fake_run(command, **_kwargs):
        if command[0] == "docker":
            raise FileNotFoundError
        return Completed(0, "ok", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("ST_ALLOW_UNSANDBOXED", "true")
    result = run_sandbox(["python", "-V"], tmp_path)
    assert result["isolation_level"] == "RESTRICTED_PROCESS"
    assert "image" not in result
