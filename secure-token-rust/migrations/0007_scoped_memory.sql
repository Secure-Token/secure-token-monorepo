-- Project, team, feature-group and personal memory, and the record of what each run was given.
-- Additive: no existing row is deleted. Decision notes are copied into the new tables with the same readers.

-- 1. Several independent teams can work in one project.
CREATE TABLE project_teams (
    org_id uuid NOT NULL, project_id uuid NOT NULL, team_id uuid NOT NULL,
    created_at timestamptz DEFAULT now(), revoked_at timestamptz,
    PRIMARY KEY (org_id, project_id, team_id),
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    FOREIGN KEY (org_id, team_id) REFERENCES teams
);
INSERT INTO project_teams (org_id,project_id,team_id,created_at) SELECT org_id,id,team_id,NULL FROM projects;
CREATE FUNCTION link_owning_team() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO project_teams (org_id,project_id,team_id) VALUES (NEW.org_id,NEW.id,NEW.team_id) ON CONFLICT DO NOTHING;
    RETURN NEW;
END;
$$;
CREATE TRIGGER project_owning_team AFTER INSERT ON projects FOR EACH ROW EXECUTE FUNCTION link_owning_team();

ALTER TABLE team_members DROP CONSTRAINT team_members_role_check,
  ADD CONSTRAINT team_members_role_check CHECK (role IN ('viewer','member','lead'));

-- A feature group belongs to one team in one project. Existing groups belong to the owning team.
ALTER TABLE feature_groups ADD COLUMN team_id uuid;
UPDATE feature_groups g SET team_id=p.team_id FROM projects p WHERE (p.org_id,p.id)=(g.org_id,g.project_id);
ALTER TABLE feature_groups ALTER COLUMN team_id SET NOT NULL,
  ADD CONSTRAINT feature_groups_team FOREIGN KEY (org_id,project_id,team_id) REFERENCES project_teams,
  ADD CONSTRAINT feature_groups_place UNIQUE (org_id,project_id,team_id,id);

-- Bumped by every change to what a project's members could retrieve, so a cached search can never outlive it.
ALTER TABLE projects ADD COLUMN memory_epoch bigint NOT NULL DEFAULT 0;
-- The model's working context, when the operator knows it. Null means unknown, not unlimited.
ALTER TABLE models ADD COLUMN context_tokens integer CHECK (context_tokens >= 512);

-- 2. Documents people write. Project memory is not here: it comes from main (section 4).
CREATE TABLE memory_documents (
    org_id uuid NOT NULL, project_id uuid NOT NULL, id uuid NOT NULL,
    scope text NOT NULL CHECK (scope IN ('team','group','individual')),
    team_id uuid, group_id uuid, owner_id uuid,
    kind text NOT NULL CHECK (kind IN ('frd','prd','sdd','plan','architecture','decision','milestone',
      'note','blocker','handoff','summary','preference')),
    created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    state text NOT NULL DEFAULT 'active' CHECK (state IN ('active','withdrawn','deleted')),
    -- The version agents and readers get. Null until one is approved or recorded.
    current_version integer, latest_version integer NOT NULL DEFAULT 1,
    -- any: valid across commits. commit: only at commit_sha. branch: an unmerged proposal.
    applies text NOT NULL DEFAULT 'any' CHECK (applies IN ('any','commit','branch')),
    commit_sha text, branch text CHECK (length(branch) BETWEEN 1 AND 255),
    data_class text NOT NULL DEFAULT 'internal' CHECK (data_class IN ('internal','local_only')),
    retain_until timestamptz,
    source_task uuid, source_document uuid, source_version integer,
    -- Set when the text was built from team or group memory. A reader must belong there too.
    -- Approving a publication clears them, which is how a group's text is released to its team.
    source_team uuid, source_group uuid,
    -- Set when the source changed, was withdrawn or was deleted. Kept away from agents until someone confirms it.
    stale_source_at timestamptz,
    PRIMARY KEY (org_id, id),
    UNIQUE (org_id, project_id, id),
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    FOREIGN KEY (org_id, project_id, team_id) REFERENCES project_teams,
    FOREIGN KEY (org_id, project_id, team_id, group_id) REFERENCES feature_groups (org_id, project_id, team_id, id),
    FOREIGN KEY (org_id, project_id, source_team) REFERENCES project_teams (org_id, project_id, team_id),
    FOREIGN KEY (org_id, project_id, source_team, source_group) REFERENCES feature_groups (org_id, project_id, team_id, id),
    CHECK (source_group IS NULL OR source_team IS NOT NULL),
    FOREIGN KEY (org_id, created_by) REFERENCES memberships,
    FOREIGN KEY (org_id, owner_id) REFERENCES memberships,
    FOREIGN KEY (org_id, source_task) REFERENCES agent_tasks,
    FOREIGN KEY (org_id, project_id, source_document) REFERENCES memory_documents (org_id, project_id, id),
    CHECK (CASE scope WHEN 'individual' THEN owner_id IS NOT NULL AND team_id IS NULL AND group_id IS NULL
      WHEN 'team' THEN team_id IS NOT NULL AND group_id IS NULL AND owner_id IS NULL
      ELSE team_id IS NOT NULL AND group_id IS NOT NULL AND owner_id IS NULL END),
    CHECK (applies<>'commit' OR commit_sha IS NOT NULL), CHECK (applies<>'branch' OR branch IS NOT NULL)
);
CREATE INDEX memory_document_place ON memory_documents(org_id,project_id,scope,team_id,group_id,owner_id,updated_at DESC);
CREATE INDEX memory_document_source ON memory_documents(org_id,source_document) WHERE source_document IS NOT NULL;
CREATE INDEX memory_document_expiry ON memory_documents(retain_until) WHERE retain_until IS NOT NULL AND state<>'deleted';
CREATE UNIQUE INDEX memory_document_task ON memory_documents(org_id,source_task,scope,COALESCE(group_id,team_id,owner_id))
  WHERE source_task IS NOT NULL AND source_document IS NULL AND state='active';

CREATE TABLE memory_versions (
    org_id uuid NOT NULL, document_id uuid NOT NULL, version integer NOT NULL CHECK (version > 0),
    title text NOT NULL, body text NOT NULL, content_hash text NOT NULL,
    author uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), change_note text,
    state text NOT NULL CHECK (state IN ('draft','review','approved','recorded','rejected','superseded')),
    reviewed_by uuid, reviewed_at timestamptz, review_note text, erased_at timestamptz,
    PRIMARY KEY (org_id, document_id, version),
    FOREIGN KEY (org_id, document_id) REFERENCES memory_documents,
    FOREIGN KEY (org_id, author) REFERENCES memberships,
    CHECK ((reviewed_by IS NULL) = (reviewed_at IS NULL))
);
ALTER TABLE memory_documents ADD CONSTRAINT memory_document_current
  FOREIGN KEY (org_id, id, current_version) REFERENCES memory_versions (org_id, document_id, version) DEFERRABLE INITIALLY DEFERRED;

-- A point is one embedded piece of text. It is shared by versions of the same document and by nothing else,
-- so equal text in two private notes never reveals that the other exists.
CREATE TABLE memory_points (
    org_id uuid NOT NULL, id uuid NOT NULL, document_id uuid NOT NULL, content_hash text NOT NULL,
    embedding_model text, dimensions integer, embedded_at timestamptz,
    PRIMARY KEY (org_id, id), UNIQUE (org_id, document_id, content_hash),
    FOREIGN KEY (org_id, document_id) REFERENCES memory_documents
);
CREATE TABLE memory_chunks (
    org_id uuid NOT NULL, document_id uuid NOT NULL, version integer NOT NULL, seq integer NOT NULL,
    point_id uuid NOT NULL, text text NOT NULL,
    PRIMARY KEY (org_id, document_id, version, seq),
    FOREIGN KEY (org_id, document_id, version) REFERENCES memory_versions,
    FOREIGN KEY (org_id, point_id) REFERENCES memory_points
);
CREATE INDEX memory_chunk_point ON memory_chunks(org_id,point_id);
CREATE INDEX memory_chunk_text ON memory_chunks USING gin (to_tsvector('simple',text));
CREATE INDEX memory_record_text ON memory_records USING gin (to_tsvector('simple',content->>'text'));

-- Written in the same transaction as the change it indexes or erases.
CREATE TABLE memory_jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), org_id uuid NOT NULL, project_id uuid NOT NULL,
    action text NOT NULL CHECK (action IN ('index','forget','file','forget_commit')),
    subject text NOT NULL,
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','indexing','ready','failed')),
    attempts integer NOT NULL DEFAULT 0, lease uuid, run_after timestamptz NOT NULL DEFAULT now(),
    problem text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, project_id, action, subject),
    FOREIGN KEY (org_id, project_id) REFERENCES projects
);
CREATE INDEX memory_job_due ON memory_jobs(run_after) WHERE state IN ('queued','indexing');

-- 3. The one rule for reading a scope. Every query uses it, against live memberships.
-- An organization administrator gets no exception.
CREATE FUNCTION memory_reader(p_org uuid, p_project uuid, p_user uuid, p_scope text, p_team uuid, p_group uuid, p_owner uuid)
RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT EXISTS (SELECT 1 FROM project_members m JOIN memberships u ON (u.org_id,u.user_id)=(m.org_id,m.user_id)
      WHERE m.org_id=p_org AND m.project_id=p_project AND m.user_id=p_user AND u.disabled_at IS NULL)
    AND CASE p_scope
      WHEN 'project' THEN true
      WHEN 'individual' THEN COALESCE(p_owner=p_user,false)
      ELSE EXISTS (SELECT 1 FROM project_teams l JOIN team_members t ON (t.org_id,t.team_id)=(l.org_id,l.team_id)
          WHERE l.org_id=p_org AND l.project_id=p_project AND l.team_id=p_team AND l.revoked_at IS NULL AND t.user_id=p_user)
        AND (p_scope='team' OR EXISTS (SELECT 1 FROM feature_members f JOIN feature_groups g
          ON (g.org_id,g.project_id,g.id)=(f.org_id,f.project_id,f.group_id)
          WHERE f.org_id=p_org AND f.project_id=p_project AND f.group_id=p_group AND f.user_id=p_user AND g.team_id=p_team))
      END
$$;
CREATE FUNCTION memory_document_reader(d memory_documents, p_user uuid) RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT d.state<>'deleted' AND memory_reader(d.org_id,d.project_id,p_user,d.scope,d.team_id,d.group_id,d.owner_id)
    AND (d.source_team IS NULL OR memory_reader(d.org_id,d.project_id,p_user,
      CASE WHEN d.source_group IS NULL THEN 'team' ELSE 'group' END,d.source_team,d.source_group,NULL))
$$;
-- Any useful word can match. Common English words are dropped. Null when nothing is left.
CREATE FUNCTION memory_query(p_text text) RETURNS tsquery LANGUAGE sql STABLE AS $$
  SELECT string_agg(quote_literal(lexeme),' | ')::tsquery FROM (
    SELECT lexeme FROM unnest(to_tsvector('simple',replace(p_text,'\',' ')))
    WHERE length(lexeme)>1 AND to_tsvector('english',lexeme)<>''::tsvector ORDER BY positions[1] LIMIT 60) words
$$;

-- Existing decision notes keep their text, author, time and readers.
CREATE TEMPORARY TABLE note_copy ON COMMIT DROP AS
  SELECT gen_random_uuid() AS id, n.*, t.owner_id AS author, t.commit_sha, p.team_id AS owning_team
  FROM decision_notes n JOIN agent_tasks t ON (t.org_id,t.id)=(n.org_id,n.task_id)
  JOIN projects p ON (p.org_id,p.id)=(n.org_id,n.project_id)
  WHERE n.scope<>'team' OR n.audience=p.team_id;
INSERT INTO memory_documents (org_id,project_id,id,scope,team_id,group_id,owner_id,kind,created_by,created_at,updated_at,
    current_version,commit_sha,data_class,source_task)
  SELECT org_id,project_id,id,scope,CASE WHEN scope<>'individual' THEN owning_team END,CASE WHEN scope='group' THEN audience END,
    CASE WHEN scope='individual' THEN audience END,'summary',author,created_at,created_at,1,commit_sha,
    CASE WHEN scope='individual' THEN 'local_only' ELSE 'internal' END,task_id FROM note_copy;
INSERT INTO memory_versions (org_id,document_id,version,title,body,content_hash,author,created_at,state)
  SELECT org_id,id,1,'Outcome of task '||left(task_id::text,8),body,encode(digest(body,'sha256'),'hex'),author,created_at,'recorded' FROM note_copy;
-- A note is short, so it is one searchable piece. Search by words finds it before its vector exists.
WITH piece AS (SELECT org_id,id AS document_id,'Outcome of task '||left(task_id::text,8)||E'\n'||body AS text FROM note_copy),
     point AS (INSERT INTO memory_points (org_id,id,document_id,content_hash)
       SELECT org_id,gen_random_uuid(),document_id,encode(digest(text,'sha256'),'hex') FROM piece RETURNING org_id,id,document_id)
INSERT INTO memory_chunks (org_id,document_id,version,seq,point_id,text)
  SELECT org_id,document_id,1,0,point.id,piece.text FROM piece JOIN point USING (org_id,document_id);
INSERT INTO memory_jobs (org_id,project_id,action,subject) SELECT org_id,project_id,'index',id::text FROM note_copy;

-- 4. Project memory follows main. A projection is the complete indexed content of one commit.
CREATE TABLE project_projections (
    org_id uuid NOT NULL, project_id uuid NOT NULL, commit_sha text NOT NULL, base_sha text NOT NULL,
    repository text NOT NULL, branch text NOT NULL, files_total integer NOT NULL CHECK (files_total > 0),
    state text NOT NULL DEFAULT 'staging' CHECK (state IN ('staging','active','superseded','abandoned')),
    created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), promoted_at timestamptz,
    PRIMARY KEY (org_id, project_id, commit_sha),
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    FOREIGN KEY (org_id, created_by) REFERENCES memberships
);
CREATE UNIQUE INDEX projection_active ON project_projections(org_id,project_id) WHERE state='active';
CREATE TABLE projection_files (
    org_id uuid NOT NULL, project_id uuid NOT NULL, commit_sha text NOT NULL, path text NOT NULL,
    blob_sha text NOT NULL, state text NOT NULL CHECK (state IN ('needed','queued','ready','skipped')),
    reason text, record_ids uuid[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (org_id, project_id, commit_sha, path),
    FOREIGN KEY (org_id, project_id, commit_sha) REFERENCES project_projections ON DELETE CASCADE
);
CREATE INDEX projection_blob ON projection_files(org_id,project_id,blob_sha);
-- Signed deliveries say only that a branch moved. Facts are read from Git by the sync, never from a payload.
CREATE TABLE repository_events (
    delivery text NOT NULL, org_id uuid NOT NULL, project_id uuid NOT NULL,
    branch text NOT NULL, after_sha text NOT NULL, received_at timestamptz NOT NULL DEFAULT now(), reconciled_at timestamptz,
    PRIMARY KEY (org_id, project_id, delivery),
    FOREIGN KEY (org_id, project_id) REFERENCES projects
);

-- 5. What each run was given: identifiers, versions and status. Never the prompt or the memory text.
CREATE TABLE context_manifests (
    org_id uuid NOT NULL, id uuid NOT NULL, project_id uuid NOT NULL, user_id uuid NOT NULL, key_id uuid,
    team_id uuid, group_id uuid, task_id uuid, request_id uuid,
    commit_sha text NOT NULL, permission_version text NOT NULL, prompt_hash text NOT NULL,
    state text NOT NULL CHECK (state IN ('ready','degraded')),
    -- Which restricted scopes contributed text. Together they decide who may read what was generated.
    used_team boolean NOT NULL, used_group boolean NOT NULL, used_private boolean NOT NULL,
    scopes jsonb NOT NULL, items jsonb NOT NULL, stages jsonb NOT NULL,
    budget_bytes integer NOT NULL, used_bytes integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, id),
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    FOREIGN KEY (org_id, user_id) REFERENCES memberships
);
CREATE INDEX context_by_task ON context_manifests(org_id,task_id) WHERE task_id IS NOT NULL;
CREATE INDEX context_by_user ON context_manifests(org_id,user_id,created_at DESC);
CREATE INDEX context_age ON context_manifests(created_at) WHERE task_id IS NULL;

ALTER TABLE agent_tasks
  ADD COLUMN team_id uuid, ADD COLUMN group_id uuid,
  -- These only ever turn on: a later draft is built from the earlier one.
  ADD COLUMN used_team boolean NOT NULL DEFAULT false, ADD COLUMN used_group boolean NOT NULL DEFAULT false,
  ADD COLUMN used_private boolean NOT NULL DEFAULT false,
  -- Text the requester prepared for a reviewer who may not read the draft.
  ADD COLUMN review_packet jsonb,
  ADD CONSTRAINT agent_task_team FOREIGN KEY (org_id,project_id,team_id) REFERENCES project_teams,
  ADD CONSTRAINT agent_task_group FOREIGN KEY (org_id,project_id,team_id,group_id) REFERENCES feature_groups (org_id,project_id,team_id,id);
-- Earlier runs could include team notes, which the whole project could read at that time.
UPDATE agent_tasks t SET team_id=p.team_id FROM projects p WHERE (p.org_id,p.id)=(t.org_id,t.project_id);
UPDATE agent_tasks SET used_team=true
  WHERE EXISTS (SELECT 1 FROM jsonb_array_elements(history) e WHERE jsonb_array_length(COALESCE(NULLIF(e->'team_note_tasks','null'),'[]'))>0);

-- A saved answer belongs to the readers of everything it was built from.
ALTER TABLE response_cache ADD COLUMN audience text NOT NULL DEFAULT 'project', ADD COLUMN manifest_id uuid;
