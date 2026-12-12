"""Throwaway PostgreSQL schemas for browser journeys and live capability runs. Never point at real data."""
from __future__ import annotations

import atexit
import os
import tempfile
from uuid import uuid4


def isolated_database(prefix: str = "st_e2e_") -> None:
    """Fresh schema `<prefix><hex>`. Leftovers with the same prefix are dropped first: a browser run's server is
    killed by Playwright, so its exit hook may never run. Use a distinct prefix for concurrent runs."""
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    base = make_url(os.getenv("TEST_DATABASE_URL", "postgresql+psycopg://secure_token:secure_token_dev_only@"
                                                    "127.0.0.1:5432/secure_token"))
    if not prefix.startswith("st_") or not prefix.endswith("_"):
        raise ValueError("schema prefix must look like st_<name>_")
    schema = f"{prefix}{uuid4().hex[:12]}"
    admin = create_engine(base)
    with admin.connect() as conn:
        stale = conn.exec_driver_sql("SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE %s",
                                     (prefix.replace("_", r"\_") + "%",)).scalars().all()
    for old in stale:  # one transaction each: a schema holds many relations and locks
        with admin.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA "{old}" CASCADE')
    with admin.begin() as conn:
        conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')

    def drop() -> None:
        with admin.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')

    atexit.register(drop)
    os.environ["DATABASE_URL"] = base.update_query_dict({"options": f"-csearch_path={schema}"}).render_as_string(
        hide_password=False)
    os.environ.setdefault("ST_KEY_DIR", tempfile.mkdtemp(prefix="st_e2e_keys_"))
