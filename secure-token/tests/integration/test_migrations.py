from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from src.st_app import models


def _migration_config(engine: Engine) -> Config:
    project_root = Path(__file__).resolve().parents[2]
    config = Config(str(project_root / "alembic.ini"))
    database_url = engine.url.render_as_string(hide_password=False)
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def test_initial_migration_upgrade_downgrade_cycle(postgres_engine):
    config = _migration_config(postgres_engine)

    command.upgrade(config, "head")
    migrated = set(inspect(postgres_engine).get_table_names())
    metadata = set(models.Base.metadata.tables)
    assert metadata <= migrated
    assert "alembic_version" in migrated
    # Spec 13 reconciliation: migrated catalog equals ORM metadata exactly (no drift either way).
    assert migrated - {"alembic_version"} == metadata
    change_entry_columns = {
        column["name"]: column
        for column in inspect(postgres_engine).get_columns("change_manifest_entry")
    }
    assert change_entry_columns["recorded_at"]["nullable"]

    inspector = inspect(postgres_engine)
    task_foreign_keys = inspector.get_foreign_keys("task")
    assert {"project_id", "user_id"} <= {
        column
        for foreign_key in task_foreign_keys
        for column in foreign_key["constrained_columns"]
    }
    claim_uniques = inspector.get_unique_constraints("claim")
    assert any(
        set(constraint["column_names"]) == {"idempotency_key"}
        for constraint in claim_uniques
    )

    command.downgrade(config, "base")
    assert set(inspect(postgres_engine).get_table_names()) == {"alembic_version"}

    command.upgrade(config, "head")
    reupgraded = set(inspect(postgres_engine).get_table_names())
    assert metadata <= reupgraded

    command.downgrade(config, "8c4f6a2d1e90")
    with postgres_engine.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE change_manifest_entry "
            "ALTER COLUMN recorded_at SET NOT NULL"
        )
    command.upgrade(config, "head")
    change_entry_columns = {
        column["name"]: column
        for column in inspect(postgres_engine).get_columns("change_manifest_entry")
    }
    assert change_entry_columns["recorded_at"]["nullable"]


def test_phase2_downgrade_and_reupgrade_preserves_change_type_check_constraint(
    postgres_engine,
):
    config = _migration_config(postgres_engine)

    def inspect_table():
        inspector = inspect(postgres_engine)
        checks = inspector.get_check_constraints("change_manifest_entry")
        foreign_keys = inspector.get_foreign_keys("change_manifest_entry")
        columns = {
            column["name"]
            for column in inspector.get_columns("change_manifest_entry")
        }
        return checks, foreign_keys, columns

    command.upgrade(config, "head")
    checks_up, fks_up, cols_up = inspect_table()
    assert any(
        "change_type" in check["sqltext"]
        and "ADDED" in check["sqltext"]
        and "UNCHANGED" in check["sqltext"]
        for check in checks_up
    )
    assert any(
        foreign_key["referred_table"] == "change_manifest"
        and foreign_key["constrained_columns"] == ["manifest_id"]
        for foreign_key in fks_up
    )
    assert "execution_id" in cols_up

    command.downgrade(config, "a87b8a2662f2")
    checks_down, fks_down, cols_down = inspect_table()
    assert any("change_type" in check["sqltext"] for check in checks_down)
    assert any(
        foreign_key["referred_table"] == "change_manifest"
        and foreign_key["constrained_columns"] == ["manifest_id"]
        for foreign_key in fks_down
    )
    assert "execution_id" not in cols_down

    command.upgrade(config, "head")
    checks_reup, fks_reup, cols_reup = inspect_table()
    assert any("change_type" in check["sqltext"] for check in checks_reup)
    assert any(
        foreign_key["referred_table"] == "change_manifest"
        and foreign_key["constrained_columns"] == ["manifest_id"]
        for foreign_key in fks_reup
    )
    assert "execution_id" in cols_reup

    manifest_fk = next(
        foreign_key
        for foreign_key in fks_reup
        if foreign_key["constrained_columns"] == ["manifest_id"]
    )
    assert manifest_fk["name"]
    with postgres_engine.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE change_manifest_entry DROP CONSTRAINT "
            f'"{manifest_fk["name"]}"'
        )

    with pytest.raises(IntegrityError), postgres_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO change_manifest_entry "
                "(entry_id, manifest_id, file_path, change_type, symlink_escape) "
                "VALUES ('e2', 'm1', 'b.py', 'INVALID', false)"
            )
        )


def test_migrated_columns_and_nullability_match_orm(postgres_engine):
    """Spec 13 §13.10: the migrated catalog reconciles to the ORM column by column, not only by table name."""
    command.upgrade(_migration_config(postgres_engine), "head")
    inspector = inspect(postgres_engine)
    drift = []
    for table in models.Base.metadata.sorted_tables:
        live = {c["name"]: c for c in inspector.get_columns(table.name)}
        orm = {c.name: c for c in table.columns}
        for name in sorted(set(orm) ^ set(live)):
            drift.append(f"{table.name}.{name}: {'missing in DB' if name in orm else 'not in ORM'}")
        for name in sorted(set(orm) & set(live)):
            if bool(live[name]["nullable"]) != bool(orm[name].nullable):
                drift.append(f"{table.name}.{name}: nullable DB={live[name]['nullable']} ORM={orm[name].nullable}")
    assert drift == []
