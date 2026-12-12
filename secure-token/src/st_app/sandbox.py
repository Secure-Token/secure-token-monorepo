import os
import subprocess
import uuid
from pathlib import Path

UNSANDBOXED_OPT_IN = "ST_ALLOW_UNSANDBOXED"
SANDBOX_IMAGE_ENV = "ST_SANDBOX_IMAGE"
DEFAULT_SANDBOX_IMAGE = "secure-token-sandbox:latest"
FALLBACK_SANDBOX_IMAGE = "python:3.11-slim"
SAFE_ENVIRONMENT_KEYS = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL",
)


def _select_image() -> str:
    """Use the configured sandbox image; fall back to bare Python if it was never built."""
    # An empty or blank value (e.g. "ST_SANDBOX_IMAGE=" in .env) means "use the default".
    image = os.getenv(SANDBOX_IMAGE_ENV, "").strip() or DEFAULT_SANDBOX_IMAGE
    if image == FALLBACK_SANDBOX_IMAGE:
        return image
    try:
        found = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True, timeout=10, check=False,
        ).returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        found = False
    return image if found else FALLBACK_SANDBOX_IMAGE


def run_sandbox(command: list[str], workspace: Path, timeout: int = 300) -> dict:
    workspace = workspace.resolve()
    if not workspace.is_dir():
        raise ValueError("workspace must be an authorized directory")
    try:
        probe = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        docker_available = probe.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        docker_available = False
    if docker_available:
        container_name = f"st-sandbox-{uuid.uuid4().hex}"
        image = _select_image()
        docker_command = [
            "docker", "run", "--rm",
            "--name", container_name,
            "--network=none",
            "--cpus=1",
            "--memory=1g",
            "-v", f"{workspace}:/workspace:ro",
            "-w", "/workspace",
            image,
            *command,
        ]
        try:
            completed = subprocess.run(
                docker_command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            # Killing the docker client does not stop the container.
            subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, timeout=300, check=False)
            return {
                "returncode": None,
                "stdout": "",
                "stderr": "Sandbox execution timed out",
                "isolation_level": "CONTAINER_ISOLATED",
                "image": image,
            }
        return {
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
            "isolation_level": "CONTAINER_ISOLATED",
            "image": image,
        }
    if os.getenv(UNSANDBOXED_OPT_IN, "").lower() != "true":
        raise RuntimeError(
            "Docker is unavailable, so the command was not run. "
            f"Set {UNSANDBOXED_OPT_IN}=true to run commands without isolation."
        )
    environment = {key: os.environ[key] for key in SAFE_ENVIRONMENT_KEYS if key in os.environ}
    try:
        completed = subprocess.run(
            command,
            cwd=workspace,
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "returncode": None,
            "stdout": "",
            "stderr": "Sandbox execution timed out",
            "isolation_level": "RESTRICTED_PROCESS",
        }
    return {
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "isolation_level": "RESTRICTED_PROCESS",
    }
