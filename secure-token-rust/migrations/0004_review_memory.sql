ALTER TABLE agent_tasks ADD COLUMN review_until timestamptz;
UPDATE agent_tasks SET review_until=updated_at+interval '1 hour' WHERE state IN ('review','verify');

CREATE TABLE feature_members (
 org_id uuid NOT NULL, project_id uuid NOT NULL, group_id uuid NOT NULL, user_id uuid NOT NULL,
 PRIMARY KEY(org_id,project_id,group_id,user_id),
 FOREIGN KEY(org_id,project_id,user_id) REFERENCES project_members ON DELETE CASCADE
);
CREATE TABLE decision_notes (
 org_id uuid NOT NULL, project_id uuid NOT NULL, task_id uuid NOT NULL,
 scope text NOT NULL CHECK(scope IN ('individual','group','team')),
 audience uuid NOT NULL, body text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(org_id,task_id,scope,audience),
 FOREIGN KEY(org_id,task_id) REFERENCES agent_tasks,
 FOREIGN KEY(org_id,project_id) REFERENCES projects
);
CREATE INDEX decision_lookup ON decision_notes(org_id,project_id,created_at DESC);

ALTER TABLE agent_tasks ADD COLUMN capture_after text;
