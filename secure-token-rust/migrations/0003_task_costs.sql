ALTER TABLE agent_tasks
  ADD COLUMN cost_limit_micro bigint CHECK(cost_limit_micro > 0),
  ADD COLUMN cost_micro bigint NOT NULL DEFAULT 0 CHECK(cost_micro >= 0);

-- Records under this path become visible only once their vector publication commits.
CREATE VIEW searchable_project_memory AS
SELECT m.* FROM memory_records m
WHERE COALESCE(m.content->>'path','') NOT LIKE 'decisions/%'
   OR EXISTS (SELECT 1 FROM agent_tasks t WHERE t.org_id=m.org_id
   AND t.project_id=m.project_id AND t.commit_sha=m.commit_sha
   AND t.publish_state='published' AND m.id=ANY(t.memory_ids));
