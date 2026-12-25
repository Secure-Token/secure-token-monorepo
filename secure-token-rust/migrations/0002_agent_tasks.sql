CREATE TABLE agent_tasks (
 org_id uuid NOT NULL, id uuid NOT NULL, project_id uuid NOT NULL,
 owner_id uuid NOT NULL, contract_id uuid NOT NULL, contract_version integer NOT NULL,
 commit_sha text NOT NULL, token_limit bigint NOT NULL CHECK(token_limit>0),
 spent bigint NOT NULL DEFAULT 0 CHECK(spent>=0),
 max_attempts integer NOT NULL CHECK(max_attempts BETWEEN 1 AND 12),
 state text NOT NULL DEFAULT 'ready' CHECK(state IN
 ('ready','running','verify','review','revision','accepted','rejected','blocked')),
 version integer NOT NULL DEFAULT 0,
 history jsonb NOT NULL DEFAULT '[]', artifact text, artifact_hash text,
 evidence jsonb, feedback text, note text, memory_ids uuid[],
 publish_state text NOT NULL DEFAULT 'private' CHECK(publish_state IN
 ('private','pending','publishing','published','stale')),
 retry_at timestamptz, lease uuid,
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(org_id,id),
 FOREIGN KEY(org_id,owner_id) REFERENCES memberships,
 FOREIGN KEY(org_id,project_id) REFERENCES projects,
 FOREIGN KEY(org_id,contract_id,contract_version) REFERENCES contracts,
 CHECK (publish_state='private' OR (state='accepted' AND note IS NOT NULL AND evidence IS NOT NULL))
);
CREATE INDEX agent_publications ON agent_tasks(retry_at) WHERE publish_state IN ('pending','publishing');
CREATE INDEX agent_project ON agent_tasks(org_id,project_id,updated_at DESC);
