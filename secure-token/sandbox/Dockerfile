# Image used by src/st_app/sandbox.py to run evaluation checks (tests, lint).
# Build: docker build -t secure-token-sandbox:latest -f sandbox/Dockerfile .
# Contains tooling and the project's own runtime dependencies only: no network
# is available at run time (--network=none), so everything a check needs must be baked in.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=10 \
    PYTEST_ADDOPTS="-p no:cacheprovider"

COPY requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt && rm /tmp/requirements.txt

# The workspace is mounted read-only, so run as an unprivileged user.
RUN useradd --create-home --uid 10001 sandbox
USER sandbox
WORKDIR /workspace
