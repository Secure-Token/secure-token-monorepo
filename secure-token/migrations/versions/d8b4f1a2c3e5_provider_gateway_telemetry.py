"""Provider gateway metering, model registry and routing decisions (children 03, 08, 10, 13, 14).

- model_registry / routing_policy / route_decision: frozen DDL below.
- model_call is extended in place (no parallel table): project/task/stage/agent/route/packet binding,
  attempt lineage, call status. project_id is backfilled through execution -> task -> project, then
  made NOT NULL. execution_id becomes nullable because intake/requirement calls precede executions.
- token_usage_snapshot gains inclusive normalized fields; one usage row per call (unique).
- Append-only: a model_call row may be finalized exactly once (while IN_PROGRESS); usage rows are
  immutable. Corrections are successor records, never UPDATE/DELETE (child 13 §13.X).

Revision ID: d8b4f1a2c3e5
Revises: c7a1e5d2f903
"""

from src.st_app.migration_ddl import execute

revision = "d8b4f1a2c3e5"
down_revision = "c7a1e5d2f903"
branch_labels = None
depends_on = None

DDL = [
    "CREATE TABLE model_registry (\n\tmodel_registry_id VARCHAR(36) NOT NULL, \n\tprovider VARCHAR(32) NOT NULL, \n\tmodel_key VARCHAR(128) NOT NULL, \n\timmutable_model_version VARCHAR(128) NOT NULL, \n\tlocality VARCHAR(8) NOT NULL, \n\tdata_class_allowlist JSON NOT NULL, \n\tcapabilities JSON NOT NULL, \n\tcontext_window INTEGER NOT NULL, \n\tmax_output_tokens INTEGER NOT NULL, \n\ttokenizer_id VARCHAR(64), \n\tstructured_output BOOLEAN NOT NULL, \n\ttool_call_support BOOLEAN NOT NULL, \n\tavailability_state VARCHAR(16) NOT NULL, \n\tbenchmark_profile JSON NOT NULL, \n\tenabled BOOLEAN NOT NULL, \n\tvalid_from TIMESTAMP WITH TIME ZONE NOT NULL, \n\tvalid_to TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (model_registry_id), \n\tCONSTRAINT uq_model_registry_version UNIQUE (provider, model_key, immutable_model_version), \n\tCONSTRAINT ck_model_registry_locality CHECK (locality IN ('CENTRAL','LOCAL')), \n\tCONSTRAINT ck_model_registry_availability CHECK (availability_state IN ('AVAILABLE','DEGRADED','UNAVAILABLE')), \n\tCONSTRAINT ck_model_registry_capacity CHECK (context_window > 0 AND max_output_tokens > 0)\n)",
    "CREATE TABLE routing_policy (\n\trouting_policy_id VARCHAR(36) NOT NULL, \n\tversion VARCHAR(32) NOT NULL, \n\tconfig_json JSON NOT NULL, \n\tconfig_hash VARCHAR(64) NOT NULL, \n\tstatus VARCHAR(16) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (routing_policy_id), \n\tCONSTRAINT ck_routing_policy_status CHECK (status IN ('ACTIVE','RETIRED')), \n\tUNIQUE (version)\n)",
    "CREATE TABLE route_decision (\n\troute_decision_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\ttask_id VARCHAR(36), \n\texecution_id VARCHAR(36), \n\tstage VARCHAR(32) NOT NULL, \n\ttask_class VARCHAR(32) NOT NULL, \n\trisk_class VARCHAR(16) NOT NULL, \n\tdata_class VARCHAR(24) NOT NULL, \n\trequested_capabilities JSON NOT NULL, \n\trequired_context_tokens INTEGER NOT NULL, \n\trouting_policy_version VARCHAR(32) NOT NULL, \n\tselected_model_registry_id VARCHAR(36), \n\tfallback_from_decision_id VARCHAR(36), \n\trejected_candidates JSON NOT NULL, \n\tranking JSON NOT NULL, \n\treason_code VARCHAR(32) NOT NULL, \n\trationale TEXT NOT NULL, \n\tdecision_status VARCHAR(24) NOT NULL, \n\tdecision_hash VARCHAR(64) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (route_decision_id), \n\tCONSTRAINT ck_route_decision_status CHECK (decision_status IN ('SELECTED','FALLBACK_SELECTED','MODEL_UNAVAILABLE','HUMAN_REQUIRED')), \n\tCONSTRAINT ck_route_decision_risk CHECK (risk_class IN ('LOW','STANDARD','HIGH')), \n\tCONSTRAINT ck_route_decision_selection CHECK ((decision_status IN ('SELECTED','FALLBACK_SELECTED')) = (selected_model_registry_id IS NOT NULL)), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(task_id) REFERENCES task (task_id), \n\tFOREIGN KEY(execution_id) REFERENCES workflow_execution (execution_id), \n\tFOREIGN KEY(selected_model_registry_id) REFERENCES model_registry (model_registry_id), \n\tFOREIGN KEY(fallback_from_decision_id) REFERENCES route_decision (route_decision_id)\n)",
    'CREATE INDEX ix_route_decision_project_time ON route_decision (project_id, created_at)',
    'CREATE INDEX ix_route_decision_task_stage ON route_decision (task_id, stage, created_at)',
]

MODEL_CALL_COLUMNS = [
    "ADD COLUMN project_id VARCHAR(36) REFERENCES project (project_id)",
    "ADD COLUMN task_id VARCHAR(36) REFERENCES task (task_id)",
    "ADD COLUMN agent_run_id VARCHAR(36)",
    "ADD COLUMN stage VARCHAR(32)",
    "ADD COLUMN call_role VARCHAR(32)",
    "ADD COLUMN route_decision_id VARCHAR(36) REFERENCES route_decision (route_decision_id)",
    "ADD COLUMN model_version VARCHAR(128)",
    "ADD COLUMN prompt_hash VARCHAR(64)",
    "ADD COLUMN prompt_template_version VARCHAR(64)",
    "ADD COLUMN context_packet_id VARCHAR(36)",
    "ADD COLUMN attempt_no INTEGER",
    "ADD COLUMN parent_call_id VARCHAR(36) REFERENCES model_call (model_call_id)",
    "ADD COLUMN idempotency_key VARCHAR(200) UNIQUE",
    "ADD COLUMN provider_request_id VARCHAR(128)",
    "ADD COLUMN status VARCHAR(20)",
    "ADD COLUMN error_class VARCHAR(48)",
    "ADD COLUMN completed_at TIMESTAMP WITH TIME ZONE",
]
USAGE_COLUMNS = [
    ("provider_schema_version", "VARCHAR(32)"), ("cached_input_tokens", "BIGINT"), ("reasoning_tokens", "BIGINT"),
    ("total_reported_tokens", "BIGINT"), ("billable_tokens", "BIGINT"), ("estimated_input_tokens", "BIGINT"),
    ("estimated_output_tokens", "BIGINT"), ("tokenizer_id", "VARCHAR(64)"), ("reconciliation_status", "VARCHAR(24)"),
    ("recorded_at", "TIMESTAMP WITH TIME ZONE"),
]

TRIGGERS = [
    """CREATE FUNCTION st_model_call_finalize_once() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'model_call is append-only' USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.status <> 'IN_PROGRESS' THEN
            RAISE EXCEPTION 'model_call % is final and immutable', OLD.model_call_id USING ERRCODE = 'restrict_violation';
        END IF;
        IF NEW.model_call_id <> OLD.model_call_id OR NEW.project_id <> OLD.project_id
           OR NEW.execution_class <> OLD.execution_class OR NEW.request_hash <> OLD.request_hash
           OR NEW.attempt_no <> OLD.attempt_no OR NEW.started_at <> OLD.started_at THEN
            RAISE EXCEPTION 'model_call identity fields are immutable' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$""",
    ("CREATE TRIGGER trg_model_call_finalize_once BEFORE UPDATE OR DELETE ON model_call "
     "FOR EACH ROW EXECUTE FUNCTION st_model_call_finalize_once()"),
    """CREATE FUNCTION st_token_usage_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'token_usage_snapshot is append-only' USING ERRCODE = 'restrict_violation';
    END $$""",
    ("CREATE TRIGGER trg_token_usage_immutable BEFORE UPDATE OR DELETE ON token_usage_snapshot "
     "FOR EACH ROW EXECUTE FUNCTION st_token_usage_immutable()"),
]


def upgrade() -> None:
    for statement in DDL:
        execute(statement)
    execute("ALTER TABLE model_call " + ", ".join(MODEL_CALL_COLUMNS))
    execute("""UPDATE model_call mc SET project_id = t.project_id, task_id = t.task_id
                  FROM workflow_execution we JOIN task t ON t.task_id = we.task_id
                  WHERE we.execution_id = mc.execution_id""")
    execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM model_call WHERE project_id IS NULL) THEN
            RAISE EXCEPTION 'orphan model_call rows without a resolvable project; quarantine before upgrading';
        END IF;
        IF EXISTS (SELECT model_call_id FROM token_usage_snapshot GROUP BY model_call_id HAVING count(*) > 1) THEN
            RAISE EXCEPTION 'duplicate token_usage_snapshot rows per model_call; reconcile before upgrading';
        END IF;
    END $$""")
    execute("UPDATE model_call SET stage = 'LEGACY_UNSPECIFIED', attempt_no = 1, status = 'UNKNOWN'")
    execute("ALTER TABLE model_call ALTER COLUMN project_id SET NOT NULL, ALTER COLUMN stage SET NOT NULL, "
               "ALTER COLUMN attempt_no SET NOT NULL, ALTER COLUMN status SET NOT NULL, "
               "ALTER COLUMN execution_id DROP NOT NULL")
    execute("ALTER TABLE model_call "
               "ADD CONSTRAINT ck_model_call_execution_class CHECK (execution_class IN ('CENTRAL','LOCAL')), "
               "ADD CONSTRAINT ck_model_call_status CHECK (status IN ('IN_PROGRESS','SUCCEEDED','FAILED','TIMEOUT',"
               "'CANCELLED','INVALID_RESPONSE','UNKNOWN')), "
               "ADD CONSTRAINT ck_model_call_attempt CHECK (attempt_no >= 1), "
               "ADD CONSTRAINT ck_model_call_retry_lineage CHECK ((attempt_no = 1) OR (parent_call_id IS NOT NULL))")
    execute("CREATE INDEX ix_model_call_execution_started ON model_call (execution_id, started_at)")
    execute("CREATE INDEX ix_model_call_project_started ON model_call (project_id, started_at)")
    execute("CREATE INDEX ix_model_call_task_stage ON model_call (task_id, stage)")
    execute("ALTER TABLE token_usage_snapshot " + ", ".join(f"ADD COLUMN {n} {t}" for n, t in USAGE_COLUMNS))
    execute("UPDATE token_usage_snapshot SET recorded_at = now()")
    execute("ALTER TABLE token_usage_snapshot ALTER COLUMN recorded_at SET NOT NULL")
    execute("ALTER TABLE token_usage_snapshot ADD CONSTRAINT token_usage_snapshot_model_call_id_key UNIQUE (model_call_id), "
               "ADD CONSTRAINT ck_usage_cached_subset CHECK (cached_input_tokens IS NULL OR input_tokens IS NULL "
               "OR cached_input_tokens <= input_tokens), "
               "ADD CONSTRAINT ck_usage_reasoning_subset CHECK (reasoning_tokens IS NULL OR output_tokens IS NULL "
               "OR reasoning_tokens <= output_tokens), "
               "ADD CONSTRAINT ck_usage_zero_is_real CHECK (usage_status <> 'ZERO' OR (input_tokens = 0 AND output_tokens = 0))")
    for statement in TRIGGERS:
        execute(statement)


def downgrade() -> None:
    execute("DROP TRIGGER IF EXISTS trg_token_usage_immutable ON token_usage_snapshot")
    execute("DROP TRIGGER IF EXISTS trg_model_call_finalize_once ON model_call")
    execute("DROP FUNCTION IF EXISTS st_token_usage_immutable()")
    execute("DROP FUNCTION IF EXISTS st_model_call_finalize_once()")
    execute("ALTER TABLE token_usage_snapshot DROP CONSTRAINT ck_usage_zero_is_real, "
               "DROP CONSTRAINT ck_usage_reasoning_subset, DROP CONSTRAINT ck_usage_cached_subset, "
               "DROP CONSTRAINT token_usage_snapshot_model_call_id_key, "
               + ", ".join(f"DROP COLUMN {n}" for n, _ in USAGE_COLUMNS))
    execute("DROP INDEX ix_model_call_task_stage")
    execute("DROP INDEX ix_model_call_project_started")
    execute("DROP INDEX ix_model_call_execution_started")
    execute("DELETE FROM model_call WHERE execution_id IS NULL")
    execute("ALTER TABLE model_call DROP CONSTRAINT ck_model_call_retry_lineage, DROP CONSTRAINT ck_model_call_attempt, "
               "DROP CONSTRAINT ck_model_call_status, DROP CONSTRAINT ck_model_call_execution_class, "
               "ALTER COLUMN execution_id SET NOT NULL, "
               + ", ".join("DROP COLUMN " + c.split()[2] for c in MODEL_CALL_COLUMNS))
    for table in ("route_decision", "routing_policy", "model_registry"):
        execute(f"DROP TABLE {table}")
