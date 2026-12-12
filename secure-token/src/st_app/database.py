import os
from collections.abc import Generator
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from . import dotenv

dotenv.load()  # before any os.getenv below; every entry point imports this module first

# Host-side default (the published Compose port). Containers set DATABASE_URL to the "postgres" service host.
DEFAULT_DATABASE_URL = "postgresql+psycopg://secure_token:secure_token_dev_only@127.0.0.1:5432/secure_token"
DATABASE_URL = os.getenv("DATABASE_URL") or DEFAULT_DATABASE_URL
database_url = make_url(DATABASE_URL)
if database_url.drivername != "postgresql+psycopg":
    raise RuntimeError("DATABASE_URL must use PostgreSQL with the psycopg driver.")

_url_options = database_url.query.get("options", "")
connection_options = [
    _url_options if isinstance(_url_options, str) else " ".join(_url_options),
    f"-c statement_timeout={int(os.getenv('DATABASE_STATEMENT_TIMEOUT_MS', '30000'))}",
]
engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=int(os.getenv("DATABASE_POOL_SIZE", "10")),
    max_overflow=int(os.getenv("DATABASE_MAX_OVERFLOW", "20")),
    pool_timeout=int(os.getenv("DATABASE_POOL_TIMEOUT", "30")),
    connect_args={
        "connect_timeout": int(os.getenv("DATABASE_CONNECT_TIMEOUT", "10")),
        "options": " ".join(option for option in connection_options if option),
    },
)


class Base(DeclarativeBase):
    pass


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def initialize_database() -> None:
    """Explicitly apply migrations for development startup."""
    project_root = Path(__file__).resolve().parents[2]
    alembic_cfg = Config(str(project_root / "alembic.ini"))
    alembic_cfg.set_main_option("sqlalchemy.url", DATABASE_URL.replace("%", "%%"))
    command.upgrade(alembic_cfg, "head")


def verify_migrations() -> None:
    """Fail startup when the database is unmigrated or missing metadata tables."""
    from sqlalchemy import inspect

    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    required = set(Base.metadata.tables)
    missing = sorted(required - table_names)
    if "alembic_version" not in table_names:
        raise RuntimeError(
            "Database is missing Alembic migration state. Run `.venv/Scripts/python.exe -m alembic upgrade head`."
        )
    if missing:
        raise RuntimeError(
            "Database schema is missing migrated tables: " + ", ".join(missing)
        )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    except SQLAlchemyError:
        db.rollback()
        raise
    finally:
        db.close()
