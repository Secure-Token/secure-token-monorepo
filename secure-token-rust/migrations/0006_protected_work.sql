-- Protected work: one approved goal, checks read before and after, and refunds without copying IDs.
-- Additive: no existing claim, balance or journal row is changed.

ALTER TABLE organizations
  -- off: every failed result goes to a reviewer. verified: the gateway must also have seen the model fail.
  -- comparison: a failed before and after comparison is enough. Every mode stays inside the limits below.
  ADD COLUMN auto_refund text NOT NULL DEFAULT 'comparison' CHECK (auto_refund IN ('off','verified','comparison')),
  ADD COLUMN auto_refund_daily bigint NOT NULL DEFAULT 50000 CHECK (auto_refund_daily >= 0);

-- What the gateway itself saw when an IDE offered tools. Null means it was not observed.
ALTER TABLE requests
  ADD COLUMN tool_outcome text CHECK (tool_outcome IN ('called','printed','declined','text'));

CREATE TABLE protected_work (
    org_id uuid NOT NULL, id uuid NOT NULL, project_id uuid NOT NULL, user_id uuid NOT NULL,
    contract_id uuid NOT NULL, contract_version integer NOT NULL DEFAULT 1,
    goal text NOT NULL, folder text NOT NULL,
    checks jsonb NOT NULL, before jsonb NOT NULL, after jsonb, result jsonb,
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','passed','failed','cancelled')),
    opened_at timestamptz NOT NULL DEFAULT now(), closed_at timestamptz,
    PRIMARY KEY (org_id, id),
    FOREIGN KEY (org_id, project_id) REFERENCES projects,
    FOREIGN KEY (org_id, user_id) REFERENCES memberships,
    FOREIGN KEY (org_id, contract_id, contract_version) REFERENCES contracts,
    CHECK ((state = 'open') = (closed_at IS NULL))
);
-- One at a time for each person, so the gateway never has to guess which goal a request belongs to.
CREATE UNIQUE INDEX protected_work_open ON protected_work(org_id, user_id) WHERE state = 'open';
CREATE INDEX protected_work_recent ON protected_work(org_id, user_id, opened_at DESC);
CREATE INDEX request_contract ON requests(org_id, contract_id) WHERE contract_id IS NOT NULL;
