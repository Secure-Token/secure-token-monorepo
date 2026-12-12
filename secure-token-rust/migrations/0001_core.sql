CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE organizations (
    id uuid PRIMARY KEY, name text NOT NULL,
    rpm integer NOT NULL DEFAULT 120 CHECK (rpm > 0),
    daily_budget bigint NOT NULL DEFAULT 1000000 CHECK (daily_budget >= 0),
    user_daily_budget bigint NOT NULL DEFAULT 250000 CHECK (user_daily_budget >= 0),
    claim_cap bigint NOT NULL DEFAULT 20000 CHECK (claim_cap >= 0),
    monthly_claim_cap bigint NOT NULL DEFAULT 100000 CHECK (monthly_claim_cap >= 0),
    projected_payout bigint NOT NULL DEFAULT 0 CHECK (projected_payout >= 0)
);

CREATE TABLE memberships (
    org_id uuid REFERENCES organizations NOT NULL, user_id uuid NOT NULL,
    role text NOT NULL CHECK (role IN ('developer','org_admin','reviewer')),
    PRIMARY KEY (org_id, user_id)
);

CREATE TABLE api_keys (
    id uuid PRIMARY KEY, org_id uuid NOT NULL, user_id uuid NOT NULL,
    key_hash text UNIQUE NOT NULL CHECK (length(key_hash) = 64),
    rpm integer NOT NULL DEFAULT 30 CHECK (rpm > 0),
    revoked_at timestamptz,
    FOREIGN KEY (org_id, user_id) REFERENCES memberships
);

CREATE TABLE oauth_identities (
    org_id uuid NOT NULL, user_id uuid NOT NULL,
    issuer text NOT NULL, subject text NOT NULL,
    PRIMARY KEY (issuer, subject),
    FOREIGN KEY (org_id,user_id) REFERENCES memberships
);

CREATE TABLE projects (
    org_id uuid REFERENCES organizations NOT NULL, id uuid NOT NULL, team_id uuid NOT NULL,
    name text NOT NULL, current_commit text NOT NULL,
    PRIMARY KEY (org_id, id)
);

CREATE TABLE project_members (
    org_id uuid NOT NULL, project_id uuid NOT NULL, user_id uuid NOT NULL,
    PRIMARY KEY (org_id, project_id, user_id),
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    FOREIGN KEY (org_id, user_id) REFERENCES memberships
);

CREATE TABLE contracts (
    org_id uuid NOT NULL, id uuid NOT NULL, project_id uuid NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    author uuid NOT NULL, requirements text NOT NULL,
    criteria jsonb NOT NULL CHECK (jsonb_typeof(criteria) = 'array'),
    body_hash text NOT NULL, approved_at timestamptz, approved_by uuid,
    PRIMARY KEY (org_id, id, version),
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    FOREIGN KEY (org_id, author) REFERENCES memberships,
    FOREIGN KEY (org_id, approved_by) REFERENCES memberships,
    CHECK ((approved_at IS NULL) = (approved_by IS NULL))
);

CREATE TABLE model_servers (
    org_id uuid REFERENCES organizations NOT NULL, id uuid NOT NULL,
    name text NOT NULL, base_url text NOT NULL, secret_name text,
    enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY (org_id, id),
    CHECK (secret_name IS NULL OR secret_name ~ '^MODEL_KEY_[A-Z0-9_]+$')
);

CREATE TABLE models (
    org_id uuid NOT NULL, server_id uuid NOT NULL,
    alias text NOT NULL, upstream_model text NOT NULL,
    task_tags text[] NOT NULL DEFAULT '{}',
    cost_per_million bigint NOT NULL DEFAULT 0 CHECK (cost_per_million >= 0),
    quality float8 NOT NULL DEFAULT 0.75 CHECK (quality BETWEEN 0 AND 1),
    priority integer NOT NULL DEFAULT 10, enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY (org_id, server_id, alias),
    FOREIGN KEY (org_id, server_id) REFERENCES model_servers
);

CREATE TABLE route_sessions (
    org_id uuid NOT NULL, user_id uuid NOT NULL, session_id text NOT NULL,
    server_id uuid NOT NULL, alias text NOT NULL, switched_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, user_id, session_id),
    FOREIGN KEY (org_id, server_id, alias) REFERENCES models
);

CREATE TABLE accounts (
    org_id uuid REFERENCES organizations NOT NULL, id uuid NOT NULL,
    owner_id uuid, kind text NOT NULL CHECK (kind IN ('wallet', 'reserve', 'usage', 'funding')),
    balance bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (org_id, id),
    UNIQUE NULLS NOT DISTINCT (org_id, kind, owner_id),
    CHECK ((kind = 'wallet') = (owner_id IS NOT NULL)),
    CHECK (kind IN ('usage','funding') OR balance >= 0)
);

CREATE TABLE requests (
    org_id uuid NOT NULL, id uuid NOT NULL, user_id uuid NOT NULL,
    key_id uuid REFERENCES api_keys NOT NULL, session_id text,
    project_id uuid, contract_id uuid, contract_version integer,
    created_at timestamptz NOT NULL DEFAULT now(), day date NOT NULL DEFAULT (now() AT TIME ZONE 'UTC')::date,
    reserved bigint NOT NULL CHECK (reserved >= 0),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','completed','reused','failed','incomplete')),
    server_id uuid, model_alias text, input_tokens bigint, output_tokens bigint,
    usage_source text CHECK (usage_source IN ('reported','estimated','zero','unknown')),
    finished_at timestamptz,
    PRIMARY KEY (org_id, id),
    FOREIGN KEY (org_id, user_id) REFERENCES memberships,
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    FOREIGN KEY (org_id, contract_id, contract_version) REFERENCES contracts,
    CHECK ((contract_id IS NULL) = (contract_version IS NULL)),
    CHECK (input_tokens >= 0 AND output_tokens >= 0)
);

CREATE INDEX request_usage ON requests(org_id, day, user_id);
CREATE INDEX request_active ON requests(org_id, user_id) WHERE status = 'pending';

CREATE TABLE model_attempts (
    org_id uuid NOT NULL, request_id uuid NOT NULL, no integer NOT NULL,
    server_id uuid NOT NULL, alias text NOT NULL, status text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, request_id, no),
    FOREIGN KEY (org_id, request_id) REFERENCES requests,
    FOREIGN KEY (org_id, server_id, alias) REFERENCES models
);

CREATE TABLE paused_threads (
    org_id uuid NOT NULL,
    user_id uuid NOT NULL,
    session_id text NOT NULL,
    request_id uuid NOT NULL,
    paused_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id,user_id,session_id),
    FOREIGN KEY (org_id,request_id) REFERENCES requests
);

CREATE TABLE claims (
    org_id uuid NOT NULL, id uuid NOT NULL, request_id uuid NOT NULL,
    user_id uuid NOT NULL, submitted_at timestamptz NOT NULL DEFAULT now(), statement text NOT NULL,
    state text NOT NULL DEFAULT 'submitted' CHECK (state IN ('submitted','review','rejected','settlement_blocked','settled','appealed')),
    evidence jsonb, decision jsonb, credited bigint NOT NULL DEFAULT 0 CHECK (credited >= 0),
    reviewed_by uuid, appeal_statement text, resolved_at timestamptz,
    PRIMARY KEY (org_id, id),
    UNIQUE (org_id, request_id),
    FOREIGN KEY (org_id, request_id) REFERENCES requests
);

CREATE TABLE journal (
    org_id uuid NOT NULL, id uuid NOT NULL, event_key text NOT NULL,
    debit_account uuid NOT NULL, credit_account uuid NOT NULL, amount bigint NOT NULL CHECK (amount > 0),
    occurred_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, id), UNIQUE (org_id, event_key),
    FOREIGN KEY (org_id, debit_account) REFERENCES accounts,
    FOREIGN KEY (org_id, credit_account) REFERENCES accounts,
    CHECK (debit_account <> credit_account)
);

CREATE VIEW ledger_entries AS
    SELECT org_id, id AS transaction_id, debit_account AS account_id, -amount AS delta, occurred_at FROM journal
    UNION ALL
    SELECT org_id, id, credit_account, amount, occurred_at FROM journal;

CREATE TABLE audit_heads (
    org_id uuid PRIMARY KEY REFERENCES organizations,
    sequence bigint NOT NULL DEFAULT 0, hash text NOT NULL DEFAULT repeat('0', 64)
);

CREATE TABLE audit_events (
    org_id uuid NOT NULL REFERENCES organizations,
    sequence bigint NOT NULL, predecessor text NOT NULL,
    payload jsonb NOT NULL, payload_bytes text NOT NULL,
    hash text NOT NULL, PRIMARY KEY (org_id, sequence)
);

CREATE OR REPLACE FUNCTION immutable_posting() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'append-only relation';
END;
$$;
CREATE TRIGGER journal_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON journal
    FOR EACH STATEMENT EXECUTE FUNCTION immutable_posting();
CREATE TRIGGER audit_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_events
    FOR EACH STATEMENT EXECUTE FUNCTION immutable_posting();

CREATE OR REPLACE FUNCTION post_transfer(
    p_org uuid, p_key text, p_from uuid, p_to uuid, p_amount bigint
) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    existing journal%ROWTYPE;
BEGIN
    IF p_from = p_to OR p_amount <= 0 THEN RAISE EXCEPTION 'invalid transfer'; END IF;
    PERFORM id FROM accounts WHERE org_id = p_org AND id IN (p_from, p_to) ORDER BY id FOR UPDATE;
    SELECT * INTO existing FROM journal WHERE org_id = p_org AND event_key = p_key;
    IF FOUND THEN
        IF existing.debit_account <> p_from OR existing.credit_account <> p_to OR existing.amount <> p_amount THEN
            RAISE EXCEPTION 'conflicting idempotency key';
        END IF;
        RETURN;
    END IF;
    INSERT INTO journal (org_id,id,event_key,debit_account,credit_account,amount)
        VALUES (p_org,gen_random_uuid(),p_key,p_from,p_to,p_amount);
    UPDATE accounts SET balance = balance - p_amount WHERE org_id = p_org AND id = p_from;
    UPDATE accounts SET balance = balance + p_amount WHERE org_id = p_org AND id = p_to;
END;
$$;

CREATE TABLE claim_jobs (
    org_id uuid NOT NULL, claim_id uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, claim_id), FOREIGN KEY (org_id, claim_id) REFERENCES claims
);

CREATE TABLE execution_evidence (
    org_id uuid NOT NULL, request_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('pre','post','delta')),
    payload jsonb NOT NULL, content_hash text NOT NULL, captured_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, request_id, kind), FOREIGN KEY (org_id, request_id) REFERENCES requests
);

CREATE TABLE snapshot_jobs (
    org_id uuid NOT NULL, request_id uuid NOT NULL,
    specification jsonb NOT NULL, enqueued_at timestamptz NOT NULL DEFAULT now(),
    attempts integer NOT NULL DEFAULT 0, leased_until timestamptz,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','complete','failed')),
    PRIMARY KEY (org_id,request_id), FOREIGN KEY (org_id,request_id) REFERENCES requests
);

CREATE TABLE memory_records (
    org_id uuid NOT NULL, project_id uuid NOT NULL, id uuid NOT NULL, commit_sha text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('context','code','snapshot','model')),
    content jsonb NOT NULL, content_hash text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    tombstoned_at timestamptz, PRIMARY KEY (org_id, project_id, id),
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    UNIQUE (org_id, project_id, commit_sha, kind, content_hash)
);

CREATE TABLE response_cache (
    org_id uuid NOT NULL, project_id uuid NOT NULL, commit_sha text NOT NULL,
    fingerprint text NOT NULL, request_id uuid NOT NULL, response jsonb NOT NULL,
    approved_at timestamptz, invalidated_at timestamptz,
    PRIMARY KEY (org_id, project_id, commit_sha, fingerprint),
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    FOREIGN KEY (org_id, request_id) REFERENCES requests
);
