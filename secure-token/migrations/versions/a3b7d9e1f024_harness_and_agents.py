"""Durable harness and multi-agent runtime (child 08 / 09 / 13).

Creates execution plans, plan tasks + dependencies, the append-only task_event log, isolated
workspaces, leased resource locks with a fencing sequence, merge records, agent runs and handoffs.
model_call.agent_run_id gains its foreign key now that agent_run exists.

Revision ID: a3b7d9e1f024
Revises: f2a9c4d6e810
"""

from src.st_app.migration_ddl import execute

revision = "a3b7d9e1f024"
down_revision = "f2a9c4d6e810"
branch_labels = None
depends_on = None

DDL = [
    "CREATE TABLE execution_plan (\n\tplan_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\ttask_id VARCHAR(36) NOT NULL, \n\texecution_id VARCHAR(36), \n\trequirement_version_id VARCHAR(36) NOT NULL, \n\trequirement_hash VARCHAR(64) NOT NULL, \n\tpre_snapshot_id VARCHAR(36) NOT NULL, \n\tsnapshot_hash VARCHAR(64) NOT NULL, \n\tstatus VARCHAR(16) NOT NULL, \n\tcentral_token_budget BIGINT NOT NULL, \n\tlocal_token_budget BIGINT NOT NULL, \n\tmodel_call_budget INTEGER NOT NULL, \n\ttool_call_budget INTEGER NOT NULL, \n\twall_clock_seconds INTEGER NOT NULL, \n\treserve_ratio DOUBLE PRECISION NOT NULL, \n\tmax_concurrency INTEGER NOT NULL, \n\tsupersedes_plan_id VARCHAR(36), \n\tcreated_by_user_id VARCHAR(36) NOT NULL, \n\trow_version INTEGER NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tcompleted_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (plan_id), \n\tCONSTRAINT ck_execution_plan_status CHECK (status IN ('VALIDATED','ACTIVE','COMPLETED','FAILED','CANCELLED','BLOCKED','SUPERSEDED')), \n\tCONSTRAINT ck_execution_plan_concurrency CHECK (max_concurrency BETWEEN 1 AND 3), \n\tCONSTRAINT ck_execution_plan_reserve CHECK (reserve_ratio >= 0.20 AND reserve_ratio < 1), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(task_id) REFERENCES task (task_id), \n\tFOREIGN KEY(execution_id) REFERENCES workflow_execution (execution_id), \n\tFOREIGN KEY(requirement_version_id) REFERENCES requirement_version (requirement_version_id), \n\tFOREIGN KEY(pre_snapshot_id) REFERENCES project_snapshot (project_snapshot_id), \n\tFOREIGN KEY(supersedes_plan_id) REFERENCES execution_plan (plan_id), \n\tFOREIGN KEY(created_by_user_id) REFERENCES user_account (user_id)\n)",
    "CREATE TABLE plan_task (\n\tplan_task_id VARCHAR(36) NOT NULL, \n\tplan_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\ttask_key VARCHAR(64) NOT NULL, \n\ttitle VARCHAR(255) NOT NULL, \n\ttask_type VARCHAR(24) NOT NULL, \n\trole VARCHAR(24) NOT NULL, \n\tobjective TEXT NOT NULL, \n\tacceptance_criteria_ids JSON NOT NULL, \n\towner_type VARCHAR(8) NOT NULL, \n\towner_id VARCHAR(36) NOT NULL, \n\tread_only BOOLEAN NOT NULL, \n\twrite_paths JSON NOT NULL, \n\tallowed_tools JSON NOT NULL, \n\tverification JSON NOT NULL, \n\tpriority INTEGER NOT NULL, \n\tstate VARCHAR(20) NOT NULL, \n\trow_version INTEGER NOT NULL, \n\tlease_owner VARCHAR(64), \n\tlease_expires_at TIMESTAMP WITH TIME ZONE, \n\theartbeat_at TIMESTAMP WITH TIME ZONE, \n\tattempt_no INTEGER NOT NULL, \n\tretry_cap INTEGER NOT NULL, \n\tcentral_token_budget BIGINT NOT NULL, \n\tlocal_token_budget BIGINT NOT NULL, \n\tmodel_call_budget INTEGER NOT NULL, \n\ttool_call_budget INTEGER NOT NULL, \n\twall_clock_seconds INTEGER NOT NULL, \n\tcentral_tokens_used BIGINT NOT NULL, \n\tlocal_tokens_used BIGINT NOT NULL, \n\tcentral_tokens_reserved BIGINT NOT NULL, \n\tlocal_tokens_reserved BIGINT NOT NULL, \n\tmodel_calls_used INTEGER NOT NULL, \n\ttool_calls_used INTEGER NOT NULL, \n\tunknown_usage_calls INTEGER NOT NULL, \n\tidempotency_key VARCHAR(128) NOT NULL, \n\tcontext_packet_id VARCHAR(36), \n\tworkspace_id VARCHAR(36), \n\tblocker_type VARCHAR(40), \n\tblocker_next_actor VARCHAR(40), \n\tfailure_code VARCHAR(48), \n\tresult_artifact_id VARCHAR(36), \n\tsupersedes_plan_task_id VARCHAR(36), \n\tcancel_requested_at TIMESTAMP WITH TIME ZONE, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tstarted_at TIMESTAMP WITH TIME ZONE, \n\tcompleted_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (plan_task_id), \n\tCONSTRAINT uq_plan_task_key UNIQUE (plan_id, task_key), \n\tCONSTRAINT ck_plan_task_state CHECK (state IN ('PLANNED','READY','CLAIMED','RUNNING','WAITING_INPUT','WAITING_DEPENDENCY','RETRY_WAIT','RECOVERY_REQUIRED','VERIFYING','REVIEW_REQUIRED','SUCCEEDED','FAILED','BLOCKED','CANCELLED','SKIPPED','SUPERSEDED','BUDGET_EXHAUSTED')), \n\tCONSTRAINT ck_plan_task_type CHECK (task_type IN ('DISCOVERY','INTERFACE','IMPLEMENTATION','TEST','REVIEW','DOCS','CONFLICT_RESOLUTION')), \n\tCONSTRAINT ck_plan_task_role CHECK (role IN ('COORDINATOR','REQUIREMENT_ANALYST','CONTEXT_CURATOR','PLANNER','IMPLEMENTER','TESTER','REVIEWER','DOC_GENERATOR')), \n\tCONSTRAINT ck_plan_task_owner_type CHECK (owner_type IN ('USER','AGENT')), \n\tCONSTRAINT ck_plan_task_blocker CHECK (state <> 'BLOCKED' OR (blocker_type IS NOT NULL AND blocker_next_actor IS NOT NULL)), \n\tCONSTRAINT ck_plan_task_read_only_paths CHECK (NOT read_only OR write_paths::text = '[]'), \n\tCONSTRAINT ck_plan_task_usage_nonneg CHECK (central_tokens_used >= 0 AND local_tokens_used >= 0 AND model_calls_used >= 0 AND tool_calls_used >= 0), \n\tCONSTRAINT ck_plan_task_call_caps CHECK (model_calls_used <= model_call_budget AND tool_calls_used <= tool_call_budget), \n\tCONSTRAINT ck_plan_task_token_caps CHECK (central_tokens_used + central_tokens_reserved <= central_token_budget AND local_tokens_used + local_tokens_reserved <= local_token_budget), \n\tFOREIGN KEY(plan_id) REFERENCES execution_plan (plan_id), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tUNIQUE (idempotency_key), \n\tFOREIGN KEY(context_packet_id) REFERENCES context_packet (context_packet_id), \n\tFOREIGN KEY(result_artifact_id) REFERENCES artifact_registry (artifact_id), \n\tFOREIGN KEY(supersedes_plan_task_id) REFERENCES plan_task (plan_task_id)\n)",
    "CREATE INDEX ix_plan_task_lease ON plan_task (lease_expires_at) WHERE state IN ('CLAIMED','RUNNING','VERIFYING')",
    'CREATE INDEX ix_plan_task_queue ON plan_task (state, priority, created_at)',
    "CREATE TABLE agent_run (\n\tagent_run_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\tplan_id VARCHAR(36) NOT NULL, \n\tplan_task_id VARCHAR(36) NOT NULL, \n\tagent_id VARCHAR(36) NOT NULL, \n\tgrant_id VARCHAR(36) NOT NULL, \n\tgrant_version INTEGER NOT NULL, \n\trole VARCHAR(24) NOT NULL, \n\trole_version VARCHAR(16) NOT NULL, \n\tstatus VARCHAR(16) NOT NULL, \n\tattempt_no INTEGER NOT NULL, \n\tprior_agent_run_id VARCHAR(36), \n\tassigned_by_type VARCHAR(8) NOT NULL, \n\tassigned_by_id VARCHAR(36) NOT NULL, \n\tlease_expires_at TIMESTAMP WITH TIME ZONE, \n\theartbeat_at TIMESTAMP WITH TIME ZONE, \n\tstatus_reason VARCHAR(255), \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tended_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (agent_run_id), \n\tCONSTRAINT ck_agent_run_status CHECK (status IN ('CREATED','GRANTED','READY','RUNNING','WAITING','HANDOFF_PENDING','SUCCEEDED','FAILED','REVOKED','CANCELLED','TIMED_OUT')), \n\tCONSTRAINT ck_agent_run_role CHECK (role IN ('COORDINATOR','REQUIREMENT_ANALYST','CONTEXT_CURATOR','PLANNER','IMPLEMENTER','TESTER','REVIEWER','DOC_GENERATOR')), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(plan_id) REFERENCES execution_plan (plan_id), \n\tFOREIGN KEY(plan_task_id) REFERENCES plan_task (plan_task_id), \n\tFOREIGN KEY(agent_id) REFERENCES agent_identity (agent_id), \n\tFOREIGN KEY(grant_id) REFERENCES agent_grant (grant_id), \n\tFOREIGN KEY(prior_agent_run_id) REFERENCES agent_run (agent_run_id)\n)",
    "CREATE INDEX ix_agent_run_project_active ON agent_run (project_id) WHERE status IN ('CREATED','GRANTED','READY','RUNNING','WAITING','HANDOFF_PENDING')",
    'CREATE TABLE plan_task_dependency (\n\tplan_task_id VARCHAR(36) NOT NULL, \n\tdepends_on_plan_task_id VARCHAR(36) NOT NULL, \n\tPRIMARY KEY (plan_task_id, depends_on_plan_task_id), \n\tCONSTRAINT ck_dependency_not_self CHECK (plan_task_id <> depends_on_plan_task_id), \n\tFOREIGN KEY(plan_task_id) REFERENCES plan_task (plan_task_id), \n\tFOREIGN KEY(depends_on_plan_task_id) REFERENCES plan_task (plan_task_id)\n)',
    'CREATE TABLE resource_lock (\n\tlock_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\tplan_id VARCHAR(36) NOT NULL, \n\tresource_key VARCHAR(512) NOT NULL, \n\towner_plan_task_id VARCHAR(36) NOT NULL, \n\tfencing_token BIGINT NOT NULL, \n\tlease_expires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tacquired_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\treleased_at TIMESTAMP WITH TIME ZONE, \n\trelease_reason VARCHAR(32), \n\tPRIMARY KEY (lock_id), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(plan_id) REFERENCES execution_plan (plan_id), \n\tFOREIGN KEY(owner_plan_task_id) REFERENCES plan_task (plan_task_id)\n)',
    'CREATE UNIQUE INDEX uq_resource_lock_live ON resource_lock (project_id, resource_key) WHERE released_at IS NULL',
    'CREATE TABLE task_event (\n\tevent_id VARCHAR(36) NOT NULL, \n\tplan_task_id VARCHAR(36) NOT NULL, \n\tplan_id VARCHAR(36) NOT NULL, \n\tevent_type VARCHAR(32) NOT NULL, \n\tfrom_state VARCHAR(20), \n\tto_state VARCHAR(20), \n\trow_version INTEGER NOT NULL, \n\tattempt_no INTEGER NOT NULL, \n\tactor_type VARCHAR(8) NOT NULL, \n\tactor_id VARCHAR(64) NOT NULL, \n\treason VARCHAR(255), \n\tevidence JSON NOT NULL, \n\toccurred_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (event_id), \n\tFOREIGN KEY(plan_task_id) REFERENCES plan_task (plan_task_id), \n\tFOREIGN KEY(plan_id) REFERENCES execution_plan (plan_id)\n)',
    'CREATE INDEX ix_task_event_task ON task_event (plan_task_id, occurred_at)',
    "CREATE TABLE task_workspace (\n\tworkspace_id VARCHAR(36) NOT NULL, \n\tplan_task_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\tbase_snapshot_hash VARCHAR(64) NOT NULL, \n\tbase_manifest JSON NOT NULL, \n\tstorage_key VARCHAR(64) NOT NULL, \n\tstatus VARCHAR(12) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tclosed_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (workspace_id), \n\tCONSTRAINT ck_workspace_status CHECK (status IN ('ACTIVE','MERGED','CONFLICT','DISCARDED')), \n\tFOREIGN KEY(plan_task_id) REFERENCES plan_task (plan_task_id), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id)\n)",
    "CREATE TABLE agent_handoff (\n\thandoff_id VARCHAR(36) NOT NULL, \n\tschema_version VARCHAR(16) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\tplan_id VARCHAR(36) NOT NULL, \n\tplan_task_id VARCHAR(36) NOT NULL, \n\tsender_agent_run_id VARCHAR(36) NOT NULL, \n\treceiver_role VARCHAR(24) NOT NULL, \n\treceiver_agent_run_id VARCHAR(36), \n\trequirement_hash VARCHAR(64) NOT NULL, \n\tsnapshot_hash VARCHAR(64) NOT NULL, \n\tcontext_packet_id VARCHAR(36), \n\tpacket_hash VARCHAR(64), \n\tgrant_version INTEGER NOT NULL, \n\tpayload_artifact_id VARCHAR(36) NOT NULL, \n\tpayload_hash VARCHAR(64) NOT NULL, \n\thop_count INTEGER NOT NULL, \n\ttokens_used JSON NOT NULL, \n\tstatus VARCHAR(16) NOT NULL, \n\tdecision_reason VARCHAR(255), \n\tidempotency_key VARCHAR(128) NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tdecided_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (handoff_id), \n\tCONSTRAINT ck_handoff_status CHECK (status IN ('PENDING','ACCEPTED','REJECTED','HANDOFF_STALE','EXPIRED')), \n\tCONSTRAINT ck_handoff_hops CHECK (hop_count BETWEEN 1 AND 3), \n\tCONSTRAINT ck_handoff_receiver_role CHECK (receiver_role IN ('COORDINATOR','REQUIREMENT_ANALYST','CONTEXT_CURATOR','PLANNER','IMPLEMENTER','TESTER','REVIEWER','DOC_GENERATOR')), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(plan_id) REFERENCES execution_plan (plan_id), \n\tFOREIGN KEY(plan_task_id) REFERENCES plan_task (plan_task_id), \n\tFOREIGN KEY(sender_agent_run_id) REFERENCES agent_run (agent_run_id), \n\tFOREIGN KEY(receiver_agent_run_id) REFERENCES agent_run (agent_run_id), \n\tFOREIGN KEY(context_packet_id) REFERENCES context_packet (context_packet_id), \n\tFOREIGN KEY(payload_artifact_id) REFERENCES artifact_registry (artifact_id), \n\tUNIQUE (idempotency_key)\n)",
    "CREATE TABLE merge_record (\n\tmerge_id VARCHAR(36) NOT NULL, \n\tplan_id VARCHAR(36) NOT NULL, \n\tplan_task_id VARCHAR(36) NOT NULL, \n\tworkspace_id VARCHAR(36) NOT NULL, \n\tsequence_no INTEGER NOT NULL, \n\tstatus VARCHAR(12) NOT NULL, \n\tchanged_files JSON NOT NULL, \n\tconflicts JSON NOT NULL, \n\tconflict_plan_task_id VARCHAR(36), \n\tmerged_by_type VARCHAR(8) NOT NULL, \n\tmerged_by_id VARCHAR(36) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (merge_id), \n\tCONSTRAINT uq_merge_sequence UNIQUE (plan_id, sequence_no), \n\tCONSTRAINT ck_merge_status CHECK (status IN ('MERGED','CONFLICT','NO_CHANGES')), \n\tFOREIGN KEY(plan_id) REFERENCES execution_plan (plan_id), \n\tFOREIGN KEY(plan_task_id) REFERENCES plan_task (plan_task_id), \n\tFOREIGN KEY(workspace_id) REFERENCES task_workspace (workspace_id), \n\tFOREIGN KEY(conflict_plan_task_id) REFERENCES plan_task (plan_task_id)\n)",
]

APPEND_ONLY = ("task_event", "merge_record")


def upgrade() -> None:
    execute("CREATE SEQUENCE resource_lock_fence_seq")
    for statement in DDL:
        execute(statement)
    execute("UPDATE model_call SET agent_run_id = NULL WHERE agent_run_id IS NOT NULL "
               "AND agent_run_id NOT IN (SELECT agent_run_id FROM agent_run)")
    execute("ALTER TABLE model_call ADD CONSTRAINT fk_model_call_agent_run FOREIGN KEY (agent_run_id) "
               "REFERENCES agent_run (agent_run_id)")
    execute("""CREATE FUNCTION st_harness_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'restrict_violation';
    END $$""")
    for table in APPEND_ONLY:
        execute(f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION st_harness_append_only()")
    # handoff payload identity is immutable once written; only the decision columns may change
    execute("""CREATE FUNCTION st_handoff_decide_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'agent_handoff is append-only' USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.status <> 'PENDING' OR NEW.payload_hash <> OLD.payload_hash
           OR NEW.payload_artifact_id <> OLD.payload_artifact_id OR NEW.requirement_hash <> OLD.requirement_hash
           OR NEW.snapshot_hash <> OLD.snapshot_hash OR NEW.sender_agent_run_id <> OLD.sender_agent_run_id THEN
            RAISE EXCEPTION 'agent_handoff content is immutable' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$""")
    execute("CREATE TRIGGER trg_agent_handoff_decide_only BEFORE UPDATE OR DELETE ON agent_handoff "
               "FOR EACH ROW EXECUTE FUNCTION st_handoff_decide_only()")


def downgrade() -> None:
    execute("DROP TRIGGER IF EXISTS trg_agent_handoff_decide_only ON agent_handoff")
    execute("DROP FUNCTION IF EXISTS st_handoff_decide_only()")
    for table in APPEND_ONLY:
        execute(f"DROP TRIGGER IF EXISTS trg_{table}_append_only ON {table}")
    execute("DROP FUNCTION IF EXISTS st_harness_append_only()")
    execute("ALTER TABLE model_call DROP CONSTRAINT IF EXISTS fk_model_call_agent_run")
    for table in ("agent_handoff", "agent_run", "merge_record", "resource_lock", "task_workspace", "task_event",
                  "plan_task_dependency", "plan_task", "execution_plan"):
        execute(f"DROP TABLE IF EXISTS {table}")
    execute("DROP SEQUENCE IF EXISTS resource_lock_fence_seq")
