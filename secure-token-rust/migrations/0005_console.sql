-- Named administration records, invitations, browser sessions and provenance for the console.
-- Additive: no existing ID, key, balance or journal row is changed.

-- Rows that predate this migration keep a null created_at. Their real creation time was never recorded.
ALTER TABLE memberships
  ADD COLUMN display_name text CHECK (length(display_name) BETWEEN 1 AND 120),
  ADD COLUMN contact text CHECK (length(contact) BETWEEN 3 AND 254),
  ADD COLUMN created_at timestamptz,
  ADD COLUMN disabled_at timestamptz;
ALTER TABLE memberships ALTER COLUMN created_at SET DEFAULT now();
ALTER TABLE api_keys
  ADD COLUMN label text CHECK (length(label) BETWEEN 1 AND 80),
  ADD COLUMN created_at timestamptz;
ALTER TABLE api_keys ALTER COLUMN created_at SET DEFAULT now();
CREATE INDEX api_key_owner ON api_keys(org_id,user_id);

CREATE TABLE teams (
    org_id uuid REFERENCES organizations NOT NULL, id uuid NOT NULL,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    created_at timestamptz DEFAULT now(),
    PRIMARY KEY (org_id, id)
);
-- Existing projects already carry a team ID. Keep it and give it a name an administrator can change.
INSERT INTO teams (org_id,id,name,created_at)
  SELECT DISTINCT org_id,team_id,'Team '||left(team_id::text,8),NULL::timestamptz FROM projects;
ALTER TABLE projects
  ADD CONSTRAINT projects_team FOREIGN KEY (org_id,team_id) REFERENCES teams,
  ADD COLUMN repository_url text CHECK (length(repository_url) <= 512),
  ADD COLUMN default_branch text CHECK (length(default_branch) BETWEEN 1 AND 255),
  ADD COLUMN daily_budget bigint CHECK (daily_budget >= 0);

-- Team membership never grants project access. Project membership implies team membership.
CREATE TABLE team_members (
    org_id uuid NOT NULL, team_id uuid NOT NULL, user_id uuid NOT NULL,
    role text NOT NULL DEFAULT 'member' CHECK (role IN ('member','lead')),
    PRIMARY KEY (org_id, team_id, user_id),
    FOREIGN KEY (org_id, team_id) REFERENCES teams,
    FOREIGN KEY (org_id, user_id) REFERENCES memberships
);
INSERT INTO team_members (org_id,team_id,user_id)
  SELECT DISTINCT p.org_id,p.team_id,m.user_id FROM projects p
  JOIN project_members m ON (m.org_id,m.project_id)=(p.org_id,p.id);

CREATE TABLE feature_groups (
    org_id uuid NOT NULL, project_id uuid NOT NULL, id uuid NOT NULL,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
    created_at timestamptz DEFAULT now(),
    PRIMARY KEY (org_id, project_id, id),
    FOREIGN KEY (org_id, project_id) REFERENCES projects
);
INSERT INTO feature_groups (org_id,project_id,id,name,created_at)
  SELECT org_id,project_id,group_id,'Group '||left(group_id::text,8),NULL::timestamptz FROM (
    SELECT org_id,project_id,group_id FROM feature_members
    UNION SELECT org_id,project_id,audience FROM decision_notes WHERE scope='group') existing;
ALTER TABLE feature_members ADD CONSTRAINT feature_members_group
  FOREIGN KEY (org_id,project_id,group_id) REFERENCES feature_groups;

-- An administrator can never be invited. Promotion is a separate, audited step.
CREATE TABLE invitations (
    org_id uuid REFERENCES organizations NOT NULL, id uuid NOT NULL,
    token_hash text UNIQUE NOT NULL CHECK (length(token_hash) = 64),
    display_name text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 120),
    contact text CHECK (length(contact) BETWEEN 3 AND 254),
    role text NOT NULL CHECK (role IN ('developer','reviewer')),
    team_id uuid NOT NULL, project_id uuid,
    initial_wallet bigint NOT NULL DEFAULT 0 CHECK (initial_wallet >= 0),
    created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    issued integer NOT NULL DEFAULT 1, expires_at timestamptz NOT NULL,
    accepted_at timestamptz, accepted_by uuid, cancelled_at timestamptz,
    PRIMARY KEY (org_id, id),
    FOREIGN KEY (org_id, team_id) REFERENCES teams,
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    FOREIGN KEY (org_id, created_by) REFERENCES memberships,
    FOREIGN KEY (org_id, accepted_by) REFERENCES memberships,
    CHECK ((accepted_at IS NULL) = (accepted_by IS NULL)),
    CHECK (accepted_at IS NULL OR cancelled_at IS NULL)
);

-- A browser session is bound to the key that opened it, so revoking the key ends the session.
CREATE TABLE browser_sessions (
    token_hash text PRIMARY KEY CHECK (length(token_hash) = 64),
    key_id uuid NOT NULL REFERENCES api_keys,
    created_at timestamptz NOT NULL DEFAULT now(),
    seen_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL, revoked_at timestamptz
);
CREATE INDEX browser_session_key ON browser_sessions(key_id);

-- Null means the value was not recorded when the row was written.
ALTER TABLE memory_records
  ADD COLUMN created_by uuid, ADD COLUMN embedding_model text, ADD COLUMN embedded_at timestamptz;
CREATE INDEX memory_browse ON memory_records(org_id,project_id,created_at DESC,id DESC);

CREATE TABLE worker_heartbeats (
    instance uuid PRIMARY KEY, started_at timestamptz NOT NULL DEFAULT now(),
    seen_at timestamptz NOT NULL DEFAULT now(),
    runner_mode text NOT NULL CHECK (runner_mode IN ('manual','git_metadata','external'))
);

CREATE INDEX request_recent ON requests(org_id,created_at DESC,id DESC);
CREATE INDEX request_project_day ON requests(org_id,project_id,day);
CREATE INDEX journal_recent ON journal(org_id,occurred_at DESC,id DESC);
CREATE INDEX task_owner ON agent_tasks(org_id,owner_id,updated_at DESC);
