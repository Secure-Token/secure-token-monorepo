import os
import tempfile
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

DEFAULT_TEST_DATABASE_URL = (
    "postgresql+psycopg://secure_token:secure_token_dev_only@"
    "127.0.0.1:5432/secure_token"
)
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL)

# Tests must not inherit a developer shell that sourced .env: no real mail, provider keys, routing overrides,
# unsandboxed commands or developer key directories. Only the database URLs survive.
_SCRUB_PREFIXES = ("ST_", "SMTP_", "OLLAMA_", "QWEN_", "OPENAI_", "ANTHROPIC_", "GEMINI_", "MISTRAL_", "DEEPSEEK_",
                   "VLLM_", "TAVILY_", "INSURANCE_", "LOCAL_PROVIDER_", "DATABASE_POOL", "DATABASE_MAX",
                   "DATABASE_CONNECT", "DATABASE_STATEMENT")
for _name in [n for n in os.environ if n.startswith(_SCRUB_PREFIXES) or n.endswith("_API_KEY")]:
    if _name not in ("TEST_DATABASE_URL",):
        del os.environ[_name]
# Test signing keys never land in the developer key directory.
os.environ.setdefault("ST_KEY_DIR", tempfile.mkdtemp(prefix="st_test_keys_"))


def _create_isolated_engine():
    base_url = make_url(TEST_DATABASE_URL)
    if base_url.get_backend_name() != "postgresql":
        raise RuntimeError("Tests require PostgreSQL; set TEST_DATABASE_URL.")

    schema = f"st_test_{uuid4().hex}"
    admin_engine = create_engine(base_url, pool_pre_ping=True)
    with admin_engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    scoped_url = base_url.update_query_dict(
        # application_name lets teardown find this run's connections (see _drop_schema).
        {"options": f"-csearch_path={schema}", "application_name": schema[:63]}
    )
    engine = create_engine(scoped_url, pool_pre_ping=True)
    return schema, admin_engine, engine


def _drop_schema(schema: str, admin_engine) -> None:
    # A session a test leaked (checked out, idle in transaction) holds locks that would block DROP SCHEMA
    # forever; end this run's leftover connections first.
    with admin_engine.begin() as connection:
        connection.exec_driver_sql(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE application_name = %s AND pid <> pg_backend_pid()", (schema[:63],))
        connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
    admin_engine.dispose()


_session_schema, _session_admin_engine, _bootstrap_engine = _create_isolated_engine()
os.environ["DATABASE_URL"] = _bootstrap_engine.url.render_as_string(
    hide_password=False
)
_bootstrap_engine.dispose()

from src.st_app.database import engine as app_engine
from src.st_app.database import initialize_database

initialize_database()


@pytest.fixture(autouse=True)
def _open_project_creation(request, monkeypatch):
    """Most tests create projects as several different users. Production allows only the organization owner
    (identity.may_create_project); tests marked `org_rules` keep the real rule."""
    if request.node.get_closest_marker("org_rules") is None:
        from src.st_app import identity

        monkeypatch.setattr(identity, "may_create_project", lambda _db, _user_id: True)


@pytest.fixture(autouse=True)
def _offline_task_evaluator(monkeypatch):
    """Post-snapshot evaluation must never depend on a locally running model."""
    async def offline(*_args, **_kwargs):
        raise RuntimeError("task evaluator disabled in tests")

    monkeypatch.setattr("src.st_app.main.evaluate_task_with_ollama", offline)


@pytest.fixture
def postgres_engine():
    schema, admin_engine, engine = _create_isolated_engine()
    try:
        yield engine
    finally:
        engine.dispose()
        _drop_schema(schema, admin_engine)


def pytest_sessionfinish(session, exitstatus):
    app_engine.dispose()
    _drop_schema(_session_schema, _session_admin_engine)


@pytest.fixture(autouse=True)
def _fresh_model_quota():
    """Free-tier cooldowns and request counters are per process; start every test with none."""
    from src.st_app import model_quota

    model_quota.reset()
    yield
    model_quota.reset()
