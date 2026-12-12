"""Versioned data, memory v2 and token-efficient retrieval (child 03, child 13 §13.5).

Creates the content-addressed blob/artifact registry, repository index + chunks (PostgreSQL FTS),
immutable memory versions, retrieval runs/items, context packets and the retrieval cache.
memory_entry gains scope/owner/kind/subject so PRIVATE memory has no project at all.
Retrieval evidence, packets, memory versions and artifact access events are append-only.

Revision ID: f2a9c4d6e810
Revises: e1c5a7b9d203
"""

from src.st_app.migration_ddl import execute

revision = "f2a9c4d6e810"
down_revision = "e1c5a7b9d203"
branch_labels = None
depends_on = None

DDL = [
    'CREATE TABLE artifact_blob (\n\tblob_id VARCHAR(36) NOT NULL, \n\tdedupe_scope VARCHAR(96) NOT NULL, \n\tsha256 VARCHAR(64) NOT NULL, \n\tbyte_size INTEGER NOT NULL, \n\tstorage_key VARCHAR(160) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tpayload_purged_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (blob_id), \n\tCONSTRAINT uq_artifact_blob_scope_hash UNIQUE (dedupe_scope, sha256)\n)',
    "CREATE TABLE artifact_registry (\n\tartifact_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36), \n\ttask_id VARCHAR(36), \n\towner_type VARCHAR(16) NOT NULL, \n\towner_id VARCHAR(36) NOT NULL, \n\tartifact_kind VARCHAR(32) NOT NULL, \n\tblob_id VARCHAR(36) NOT NULL, \n\tsha256 VARCHAR(64) NOT NULL, \n\tbyte_size INTEGER NOT NULL, \n\tmime_type VARCHAR(96) NOT NULL, \n\tclassification VARCHAR(20) NOT NULL, \n\tvisibility VARCHAR(8) NOT NULL, \n\tsource_revision VARCHAR(96), \n\tsource_ref JSON NOT NULL, \n\tretention_class VARCHAR(24) NOT NULL, \n\tretention_until TIMESTAMP WITH TIME ZONE, \n\tlifecycle_state VARCHAR(16) NOT NULL, \n\tcreated_by_actor_type VARCHAR(16) NOT NULL, \n\tcreated_by_actor_id VARCHAR(36) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (artifact_id), \n\tCONSTRAINT ck_artifact_classification CHECK (classification IN ('PROJECT_SHARED','USER_PRIVATE','TASK_RESTRICTED','AGENT_RESTRICTED','SIMULATION')), \n\tCONSTRAINT ck_artifact_visibility CHECK (visibility IN ('PROJECT','PRIVATE','TASK')), \n\tCONSTRAINT ck_artifact_lifecycle CHECK (lifecycle_state IN ('ACTIVE','HOLD','EXPIRED','DELETED','UNAVAILABLE')), \n\tCONSTRAINT ck_artifact_private_class CHECK ((visibility = 'PRIVATE') = (classification = 'USER_PRIVATE')), \n\tCONSTRAINT ck_artifact_private_has_no_project CHECK (visibility <> 'PRIVATE' OR (project_id IS NULL AND owner_type = 'USER')), \n\tCONSTRAINT ck_artifact_shared_has_project CHECK (visibility = 'PRIVATE' OR project_id IS NOT NULL), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(task_id) REFERENCES task (task_id), \n\tFOREIGN KEY(blob_id) REFERENCES artifact_blob (blob_id)\n)",
    'CREATE INDEX ix_artifact_project_hash ON artifact_registry (project_id, sha256)',
    "CREATE TABLE artifact_access_event (\n\tevent_id VARCHAR(36) NOT NULL, \n\tartifact_id VARCHAR(36) NOT NULL, \n\tactor_type VARCHAR(16) NOT NULL, \n\tactor_id VARCHAR(36) NOT NULL, \n\taction VARCHAR(16) NOT NULL, \n\tpurpose VARCHAR(64), \n\toccurred_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (event_id), \n\tCONSTRAINT ck_artifact_access_action CHECK (action IN ('CREATE','READ','EXPORT','PURGE')), \n\tFOREIGN KEY(artifact_id) REFERENCES artifact_registry (artifact_id)\n)",
    'CREATE TABLE memory_version (\n\tmemory_version_id VARCHAR(36) NOT NULL, \n\tmemory_id VARCHAR(36) NOT NULL, \n\tversion_no INTEGER NOT NULL, \n\tcontent_artifact_id VARCHAR(36) NOT NULL, \n\tcontent_hash VARCHAR(64) NOT NULL, \n\tvalid_from TIMESTAMP WITH TIME ZONE NOT NULL, \n\tvalid_to TIMESTAMP WITH TIME ZONE, \n\trecorded_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tsource_refs JSON NOT NULL, \n\tsource_revision VARCHAR(96), \n\tconfidence NUMERIC(4, 3), \n\tchange_reason TEXT NOT NULL, \n\tcreated_by_actor_type VARCHAR(16) NOT NULL, \n\tcreated_by_actor_id VARCHAR(36) NOT NULL, \n\tsupersedes_version_id VARCHAR(36), \n\tPRIMARY KEY (memory_version_id), \n\tCONSTRAINT uq_memory_version_no UNIQUE (memory_id, version_no), \n\tCONSTRAINT ck_memory_version_validity CHECK (valid_to IS NULL OR valid_to > valid_from), \n\tCONSTRAINT ck_memory_version_confidence CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1), \n\tFOREIGN KEY(memory_id) REFERENCES memory_entry (memory_id), \n\tFOREIGN KEY(content_artifact_id) REFERENCES artifact_registry (artifact_id), \n\tFOREIGN KEY(supersedes_version_id) REFERENCES memory_version (memory_version_id)\n)',
    "CREATE TABLE repository_index_file (\n\tindex_file_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\tcommit_sha VARCHAR(64), \n\tnormalized_path TEXT NOT NULL, \n\tsha256 VARCHAR(64) NOT NULL, \n\tlanguage VARCHAR(24), \n\tbyte_size INTEGER NOT NULL, \n\tstatus VARCHAR(12) NOT NULL, \n\texclusion_reason VARCHAR(48), \n\tcontent_artifact_id VARCHAR(36), \n\tsymbols JSON NOT NULL, \n\tdependency_refs JSON NOT NULL, \n\tindex_version VARCHAR(16) NOT NULL, \n\tindexed_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tsuperseded_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (index_file_id), \n\tCONSTRAINT ck_index_file_status CHECK (status IN ('INDEXED','EXCLUDED')), \n\tCONSTRAINT ck_index_file_exclusion CHECK ((status = 'EXCLUDED') = (exclusion_reason IS NOT NULL)), \n\tCONSTRAINT ck_index_file_no_excluded_bytes CHECK (status = 'INDEXED' OR content_artifact_id IS NULL), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(content_artifact_id) REFERENCES artifact_registry (artifact_id)\n)",
    'CREATE INDEX ix_index_file_project_sha ON repository_index_file (project_id, sha256)',
    'CREATE UNIQUE INDEX uq_index_file_current ON repository_index_file (project_id, normalized_path, index_version) WHERE superseded_at IS NULL',
    "CREATE TABLE context_chunk (\n\tchunk_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\tindex_file_id VARCHAR(36) NOT NULL, \n\tsource_revision VARCHAR(64) NOT NULL, \n\tchunk_index INTEGER NOT NULL, \n\tcontent_hash VARCHAR(64) NOT NULL, \n\ttoken_estimate INTEGER NOT NULL, \n\tlanguage VARCHAR(24), \n\tsymbol_path VARCHAR(255), \n\tstart_line INTEGER NOT NULL, \n\tend_line INTEGER NOT NULL, \n\tsearch_text TEXT NOT NULL, \n\tsearch_vector TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', search_text)) STORED, \n\tindex_version VARCHAR(16) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (chunk_id), \n\tCONSTRAINT uq_context_chunk_position UNIQUE (index_file_id, chunk_index, index_version), \n\tCONSTRAINT ck_context_chunk_max_tokens CHECK (token_estimate BETWEEN 0 AND 1000), \n\tCONSTRAINT ck_context_chunk_lines CHECK (end_line >= start_line), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(index_file_id) REFERENCES repository_index_file (index_file_id)\n)",
    'CREATE INDEX ix_context_chunk_project_symbol ON context_chunk (project_id, symbol_path)',
    'CREATE INDEX ix_context_chunk_search ON context_chunk USING gin (search_vector)',
    "CREATE TABLE retrieval_run (\n\tretrieval_run_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\ttask_id VARCHAR(36) NOT NULL, \n\texecution_id VARCHAR(36), \n\tactor_type VARCHAR(16) NOT NULL, \n\tactor_id VARCHAR(36) NOT NULL, \n\tstage VARCHAR(32) NOT NULL, \n\tlocality VARCHAR(8) NOT NULL, \n\trequirement_version_id VARCHAR(36), \n\trequirement_hash VARCHAR(64), \n\tsnapshot_id VARCHAR(36), \n\tsnapshot_hash VARCHAR(64), \n\tacl_version VARCHAR(64) NOT NULL, \n\tretrieval_policy_version VARCHAR(32) NOT NULL, \n\tindex_version VARCHAR(16) NOT NULL, \n\tquery_hash VARCHAR(64) NOT NULL, \n\tcandidate_count INTEGER NOT NULL, \n\tselected_count INTEGER NOT NULL, \n\ttoken_budget INTEGER NOT NULL, \n\testimated_tokens INTEGER, \n\tstatus VARCHAR(12) NOT NULL, \n\tblocked_reason VARCHAR(64), \n\tlatency_ms INTEGER, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (retrieval_run_id), \n\tCONSTRAINT ck_retrieval_run_status CHECK (status IN ('BUILT','CACHE_HIT','BLOCKED')), \n\tCONSTRAINT ck_retrieval_run_blocked_reason CHECK ((status = 'BLOCKED') = (blocked_reason IS NOT NULL)), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(task_id) REFERENCES task (task_id), \n\tFOREIGN KEY(execution_id) REFERENCES workflow_execution (execution_id), \n\tFOREIGN KEY(requirement_version_id) REFERENCES requirement_version (requirement_version_id), \n\tFOREIGN KEY(snapshot_id) REFERENCES project_snapshot (project_snapshot_id)\n)",
    'CREATE INDEX ix_retrieval_run_task ON retrieval_run (task_id, created_at)',
    'CREATE TABLE context_packet (\n\tcontext_packet_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\ttask_id VARCHAR(36) NOT NULL, \n\texecution_id VARCHAR(36), \n\tretrieval_run_id VARCHAR(36) NOT NULL, \n\trequirement_version_id VARCHAR(36) NOT NULL, \n\trequirement_hash VARCHAR(64) NOT NULL, \n\tsnapshot_id VARCHAR(36) NOT NULL, \n\tsnapshot_hash VARCHAR(64) NOT NULL, \n\tstage VARCHAR(32) NOT NULL, \n\tlocality VARCHAR(8) NOT NULL, \n\tretrieval_policy_version VARCHAR(32) NOT NULL, \n\tprompt_template_version VARCHAR(64) NOT NULL, \n\tacl_version VARCHAR(64) NOT NULL, \n\ttoken_budget INTEGER NOT NULL, \n\ttoken_estimate INTEGER NOT NULL, \n\tserialized_token_count INTEGER, \n\ttoken_count_method VARCHAR(32) NOT NULL, \n\tpacket_hash VARCHAR(64) NOT NULL, \n\tcontent_artifact_id VARCHAR(36) NOT NULL, \n\tmanifest JSON NOT NULL, \n\tplanner_justification TEXT, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (context_packet_id), \n\tCONSTRAINT ck_context_packet_within_budget CHECK (token_estimate <= token_budget), \n\tCONSTRAINT ck_context_packet_cap CHECK (token_budget <= 8000 OR (token_budget <= 12000 AND planner_justification IS NOT NULL)), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(task_id) REFERENCES task (task_id), \n\tFOREIGN KEY(execution_id) REFERENCES workflow_execution (execution_id), \n\tFOREIGN KEY(retrieval_run_id) REFERENCES retrieval_run (retrieval_run_id), \n\tFOREIGN KEY(requirement_version_id) REFERENCES requirement_version (requirement_version_id), \n\tFOREIGN KEY(snapshot_id) REFERENCES project_snapshot (project_snapshot_id), \n\tFOREIGN KEY(content_artifact_id) REFERENCES artifact_registry (artifact_id)\n)',
    'CREATE INDEX ix_context_packet_task ON context_packet (task_id, created_at)',
    "CREATE TABLE retrieval_item (\n\tretrieval_item_id VARCHAR(36) NOT NULL, \n\tretrieval_run_id VARCHAR(36) NOT NULL, \n\tordinal INTEGER NOT NULL, \n\tsource_type VARCHAR(20) NOT NULL, \n\tsource_id VARCHAR(64) NOT NULL, \n\tsource_revision VARCHAR(96), \n\tsource_hash VARCHAR(64) NOT NULL, \n\tlocator TEXT, \n\tscores JSON NOT NULL, \n\tfreshness_status VARCHAR(12) NOT NULL, \n\tacl_decision VARCHAR(8) NOT NULL, \n\tincluded BOOLEAN NOT NULL, \n\tselection_reason VARCHAR(64), \n\texclusion_reason VARCHAR(64), \n\ttoken_estimate INTEGER NOT NULL, \n\tPRIMARY KEY (retrieval_item_id), \n\tCONSTRAINT uq_retrieval_item_ordinal UNIQUE (retrieval_run_id, ordinal), \n\tCONSTRAINT ck_retrieval_item_acl CHECK (acl_decision IN ('ALLOW','DENY')), \n\tCONSTRAINT ck_retrieval_item_never_denied_included CHECK (NOT included OR acl_decision = 'ALLOW'), \n\tCONSTRAINT ck_retrieval_item_exclusion_reason CHECK (included = (exclusion_reason IS NULL)), \n\tFOREIGN KEY(retrieval_run_id) REFERENCES retrieval_run (retrieval_run_id)\n)",
    'CREATE TABLE context_packet_item (\n\tcontext_packet_id VARCHAR(36) NOT NULL, \n\tposition INTEGER NOT NULL, \n\tsection VARCHAR(16) NOT NULL, \n\tsource_type VARCHAR(20) NOT NULL, \n\tsource_id VARCHAR(64) NOT NULL, \n\tsource_revision VARCHAR(96), \n\tsource_hash VARCHAR(64) NOT NULL, \n\tlocator TEXT, \n\tincluded_tokens INTEGER NOT NULL, \n\tcitation_ref VARCHAR(16) NOT NULL, \n\tauthority VARCHAR(24) NOT NULL, \n\tPRIMARY KEY (context_packet_id, position), \n\tFOREIGN KEY(context_packet_id) REFERENCES context_packet (context_packet_id)\n)',
    'CREATE TABLE retrieval_cache (\n\tcache_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\tcache_key_hash VARCHAR(64) NOT NULL, \n\tpolicy_version VARCHAR(32) NOT NULL, \n\tcontext_packet_id VARCHAR(36) NOT NULL, \n\tsource_hash_set VARCHAR(64) NOT NULL, \n\ttoken_count INTEGER NOT NULL, \n\thit_count INTEGER NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tinvalidated_at TIMESTAMP WITH TIME ZONE, \n\tinvalidation_reason VARCHAR(64), \n\tPRIMARY KEY (cache_id), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(context_packet_id) REFERENCES context_packet (context_packet_id)\n)',
    'CREATE UNIQUE INDEX uq_retrieval_cache_live ON retrieval_cache (project_id, cache_key_hash, policy_version) WHERE invalidated_at IS NULL',
]

MEMORY_ENTRY = [
    "ALTER TABLE memory_entry ALTER COLUMN project_id DROP NOT NULL",
    "ALTER TABLE memory_entry ADD COLUMN scope VARCHAR(8) NOT NULL DEFAULT 'PROJECT'",
    "ALTER TABLE memory_entry ADD COLUMN owner_user_id VARCHAR(36) REFERENCES user_account (user_id)",
    "ALTER TABLE memory_entry ADD COLUMN memory_kind VARCHAR(20) NOT NULL DEFAULT 'PROJECT_FACT'",
    "ALTER TABLE memory_entry ADD COLUMN subject_key VARCHAR(160)",
    "ALTER TABLE memory_entry ADD COLUMN current_version_id VARCHAR(36)",
    "ALTER TABLE memory_entry ADD COLUMN created_at TIMESTAMP WITH TIME ZONE",
    "UPDATE memory_entry SET created_at = COALESCE(valid_from, now())",
    "ALTER TABLE memory_entry ALTER COLUMN created_at SET NOT NULL",
    "ALTER TABLE memory_entry ADD CONSTRAINT ck_memory_scope CHECK (scope IN ('PROJECT','PRIVATE'))",
    ("ALTER TABLE memory_entry ADD CONSTRAINT ck_memory_scope_shape CHECK ("
     "(scope = 'PRIVATE' AND project_id IS NULL AND owner_user_id IS NOT NULL) "
     "OR (scope = 'PROJECT' AND project_id IS NOT NULL))"),
    ("ALTER TABLE memory_entry ADD CONSTRAINT fk_memory_current_version FOREIGN KEY (current_version_id) "
     "REFERENCES memory_version (memory_version_id) DEFERRABLE INITIALLY DEFERRED"),
]

APPEND_ONLY = ("retrieval_run", "retrieval_item", "context_packet", "context_packet_item", "memory_version",
               "artifact_access_event", "context_chunk")


def upgrade() -> None:
    for statement in DDL:
        execute(statement)
    for statement in MEMORY_ENTRY:
        execute(statement)
    execute("""CREATE FUNCTION st_context_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'restrict_violation';
    END $$""")
    for table in APPEND_ONLY:
        execute(f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION st_context_append_only()")


def downgrade() -> None:
    for table in APPEND_ONLY:
        execute(f"DROP TRIGGER IF EXISTS trg_{table}_append_only ON {table}")
    execute("DROP FUNCTION IF EXISTS st_context_append_only()")
    execute("ALTER TABLE memory_entry DROP CONSTRAINT IF EXISTS fk_memory_current_version")
    for table in ("retrieval_cache", "context_packet_item", "context_packet", "retrieval_item", "retrieval_run",
                  "memory_version", "context_chunk", "repository_index_file", "artifact_access_event",
                  "artifact_registry", "artifact_blob"):
        execute(f"DROP TABLE IF EXISTS {table}")
    execute("ALTER TABLE memory_entry DROP CONSTRAINT IF EXISTS ck_memory_scope_shape")
    execute("ALTER TABLE memory_entry DROP CONSTRAINT IF EXISTS ck_memory_scope")
    for column in ("created_at", "current_version_id", "subject_key", "memory_kind", "owner_user_id", "scope"):
        execute(f"ALTER TABLE memory_entry DROP COLUMN IF EXISTS {column}")
    execute("DELETE FROM memory_entry WHERE project_id IS NULL")
    execute("ALTER TABLE memory_entry ALTER COLUMN project_id SET NOT NULL")
