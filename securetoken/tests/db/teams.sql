-- Database-level tests for teams, invitations, RBAC and response memory isolation.
-- Runs inside a transaction that is always rolled back: `psql -v ON_ERROR_STOP=1 -f tests/db/teams.sql`
BEGIN;
SET LOCAL client_min_messages = warning;

CREATE TEMP TABLE t_ids(k text PRIMARY KEY, v text);
CREATE TEMP TABLE t_results(n serial, result text);
GRANT ALL ON t_ids, t_results, t_results_n_seq TO authenticated;

INSERT INTO auth.users(id, email, aud, role, instance_id) VALUES
 ('10000000-0000-0000-0000-000000000001','owner@t.test','authenticated','authenticated','00000000-0000-0000-0000-000000000000'),
 ('10000000-0000-0000-0000-000000000002','member@t.test','authenticated','authenticated','00000000-0000-0000-0000-000000000000'),
 ('10000000-0000-0000-0000-000000000003','outsider@t.test','authenticated','authenticated','00000000-0000-0000-0000-000000000000'),
 ('10000000-0000-0000-0000-000000000004','viewer@t.test','authenticated','authenticated','00000000-0000-0000-0000-000000000000');

CREATE OR REPLACE FUNCTION pg_temp.as_user(n int) RETURNS void LANGUAGE plpgsql AS $$
DECLARE emails text[] := ARRAY['owner@t.test','member@t.test','outsider@t.test','viewer@t.test'];
BEGIN
  PERFORM set_config('request.jwt.claims', json_build_object('sub', '10000000-0000-0000-0000-00000000000' || n, 'email', emails[n], 'role','authenticated')::text, true);
  PERFORM set_config('role', 'authenticated', true);
END $$;
CREATE OR REPLACE FUNCTION pg_temp.ok(cond boolean, label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN IF cond IS NOT TRUE THEN RAISE EXCEPTION 'FAIL: %', label; END IF; INSERT INTO t_results(result) VALUES ('PASS: ' || label); END $$;
CREATE OR REPLACE FUNCTION pg_temp.fails(sql text, label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN EXECUTE sql; EXCEPTION WHEN OTHERS THEN INSERT INTO t_results(result) VALUES ('PASS: ' || label || ' (' || SQLERRM || ')'); RETURN; END;
  RAISE EXCEPTION 'FAIL: % (statement succeeded)', label;
END $$;

-- 1. team creation + ownership
SELECT pg_temp.as_user(1);
INSERT INTO t_ids SELECT 'team', public.create_team('Alpha', 'first team');
INSERT INTO t_ids SELECT 'team2', public.create_team('Beta', null);
SELECT pg_temp.ok((SELECT owner_id::text FROM teams WHERE id = (SELECT v::uuid FROM t_ids WHERE k='team')) = '10000000-0000-0000-0000-000000000001', 'creator is team owner');
SELECT pg_temp.ok(public.my_team_role((SELECT v::uuid FROM t_ids WHERE k='team')) = 'owner', 'creator has owner membership');
INSERT INTO t_ids SELECT 'proj', id FROM team_projects WHERE team_id = (SELECT v::uuid FROM t_ids WHERE k='team');
INSERT INTO t_ids SELECT 'proj2', id FROM team_projects WHERE team_id = (SELECT v::uuid FROM t_ids WHERE k='team2');

-- 2. invitations
INSERT INTO t_ids SELECT 'inv', public.create_team_invitation((SELECT v::uuid FROM t_ids WHERE k='team'), 'member@t.test', 'member')->>'token';
INSERT INTO t_ids SELECT 'inv_v', public.create_team_invitation((SELECT v::uuid FROM t_ids WHERE k='team'), 'viewer@t.test', 'viewer')->>'token';
SELECT pg_temp.ok((SELECT count(*) FROM team_invitations WHERE invitation_token_hash = (SELECT v FROM t_ids WHERE k='inv')) = 0, 'raw token is not stored');
SELECT pg_temp.fails($$SELECT public.create_team_invitation((SELECT v::uuid FROM t_ids WHERE k='team'), 'x@t.test', 'owner')$$, 'cannot invite as owner');

SELECT pg_temp.as_user(3);
SELECT pg_temp.fails($$SELECT public.accept_team_invitation((SELECT v FROM t_ids WHERE k='inv'))$$, 'other email cannot accept invitation');
SELECT pg_temp.fails($$SELECT public.create_team_invitation((SELECT v::uuid FROM t_ids WHERE k='team'), 'outsider@t.test', 'admin')$$, 'non-member cannot invite');
SELECT pg_temp.ok((SELECT count(*) FROM teams) = 0, 'outsider sees no teams');

SELECT pg_temp.as_user(2);
SELECT public.accept_team_invitation((SELECT v FROM t_ids WHERE k='inv'));
SELECT pg_temp.ok(public.my_team_role((SELECT v::uuid FROM t_ids WHERE k='team')) = 'member', 'invite accepted -> member');
SELECT pg_temp.fails($$SELECT public.accept_team_invitation((SELECT v FROM t_ids WHERE k='inv'))$$, 'invitation token is single-use');
-- 3. escalation prevention
SELECT pg_temp.fails($$SELECT public.change_team_member_role((SELECT id FROM team_members WHERE user_id='10000000-0000-0000-0000-000000000002' AND status='active'), 'admin')$$, 'member cannot self-promote');
SELECT pg_temp.fails($$SELECT public.create_team_invitation((SELECT v::uuid FROM t_ids WHERE k='team'), 'outsider@t.test', 'member')$$, 'member cannot invite');
SELECT pg_temp.fails($$INSERT INTO team_members(team_id,user_id,email,role) VALUES ((SELECT v::uuid FROM t_ids WHERE k='team'), '10000000-0000-0000-0000-000000000003','o','owner')$$, 'no direct writes to memberships');

-- expired invitation
RESET role;
UPDATE team_invitations SET expires_at = now() - interval '1 minute' WHERE lower(invited_email) = 'viewer@t.test';
SELECT pg_temp.as_user(4);
SELECT pg_temp.fails($$SELECT public.accept_team_invitation((SELECT v FROM t_ids WHERE k='inv_v'))$$, 'expired invitation rejected');
-- revoke flow
SELECT pg_temp.as_user(1);
INSERT INTO t_ids SELECT 'inv_r', public.create_team_invitation((SELECT v::uuid FROM t_ids WHERE k='team'), 'viewer@t.test', 'viewer')->>'id';
SELECT public.revoke_team_invitation((SELECT v::uuid FROM t_ids WHERE k='inv_r'));
SELECT pg_temp.as_user(4);
SELECT pg_temp.fails($$SELECT public.accept_team_invitation_by_id((SELECT v::uuid FROM t_ids WHERE k='inv_r'))$$, 'revoked invitation rejected');

-- owner protections
SELECT pg_temp.as_user(1);
SELECT pg_temp.fails($$SELECT public.leave_team((SELECT v::uuid FROM t_ids WHERE k='team'))$$, 'owner cannot leave without transfer');
SELECT pg_temp.fails($$SELECT public.remove_team_member((SELECT id FROM team_members WHERE role='owner' AND team_id=(SELECT v::uuid FROM t_ids WHERE k='team')))$$, 'last owner cannot be removed');

-- 4. response memory reuse + isolation
SELECT pg_temp.as_user(1);
SELECT pg_temp.ok((public.memory_lookup((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT v::uuid FROM t_ids WHERE k='proj'), 'fp1')->>'hit')::boolean = false, 'first lookup misses');
INSERT INTO t_ids SELECT 'mem', public.memory_store((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT v::uuid FROM t_ids WHERE k='proj'), 1, 'fp1', 'req', 'answer A', 'st-echo', 10, 24);
SELECT pg_temp.as_user(2);
SELECT pg_temp.ok(public.memory_lookup((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT v::uuid FROM t_ids WHERE k='proj'), 'fp1')->>'response' = 'answer A', 'second member reuses stored response');
SELECT pg_temp.ok((SELECT count(*) FROM response_events WHERE team_id=(SELECT v::uuid FROM t_ids WHERE k='team') AND llm_called) = 1, 'only one LLM call recorded for team');
SELECT pg_temp.fails($$SELECT public.memory_lookup((SELECT v::uuid FROM t_ids WHERE k='team2'), (SELECT v::uuid FROM t_ids WHERE k='proj2'), 'fp1')$$, 'member cannot query another team');
SELECT pg_temp.fails($$SELECT public.memory_lookup((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT v::uuid FROM t_ids WHERE k='proj2'), 'fp1')$$, 'cannot mix team id with foreign project');
SELECT pg_temp.as_user(1);
SELECT pg_temp.ok((public.memory_lookup((SELECT v::uuid FROM t_ids WHERE k='team2'), (SELECT v::uuid FROM t_ids WHERE k='proj2'), 'fp1')->>'hit')::boolean = false, 'same requirement in a different team does not reuse');

-- claims + confirmed failure
SELECT pg_temp.as_user(2);
INSERT INTO t_ids SELECT 'claim', public.submit_response_claim((SELECT v::uuid FROM t_ids WHERE k='mem'), 'wrong answer');
SELECT pg_temp.fails($$SELECT public.decide_response_claim((SELECT v::uuid FROM t_ids WHERE k='claim'), true)$$, 'member cannot decide claims');
SELECT pg_temp.as_user(1);
SELECT public.decide_response_claim((SELECT v::uuid FROM t_ids WHERE k='claim'), true);
SELECT pg_temp.ok((public.memory_lookup((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT v::uuid FROM t_ids WHERE k='proj'), 'fp1')->>'hit')::boolean = false, 'confirmed failure is not reused');

-- expiry + project version
SELECT public.memory_store((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT v::uuid FROM t_ids WHERE k='proj'), 1, 'fp2', 'req2', 'answer B', 'st-echo', 5, 24);
RESET role;
UPDATE response_memory SET expires_at = now() - interval '1 second' WHERE fingerprint = 'fp2';
SELECT pg_temp.as_user(1);
SELECT pg_temp.ok((public.memory_lookup((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT v::uuid FROM t_ids WHERE k='proj'), 'fp2')->>'hit')::boolean = false, 'expired response is not reused');
SELECT public.memory_store((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT v::uuid FROM t_ids WHERE k='proj'), 1, 'fp3', 'req3', 'answer C', 'st-echo', 5, 24);
SELECT public.bump_project_version((SELECT v::uuid FROM t_ids WHERE k='proj'));
SELECT pg_temp.ok((public.memory_lookup((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT v::uuid FROM t_ids WHERE k='proj'), 'fp3')->>'hit')::boolean = false, 'new project version invalidates memory');

-- 5. immediate revocation on removal
SELECT public.remove_team_member((SELECT id FROM team_members WHERE user_id='10000000-0000-0000-0000-000000000002' AND status='active'));
SELECT pg_temp.as_user(2);
SELECT pg_temp.ok((SELECT count(*) FROM response_memory) = 0, 'removed member sees no shared responses');
SELECT pg_temp.ok((SELECT count(*) FROM team_projects) = 0, 'removed member sees no projects');
SELECT pg_temp.fails($$SELECT public.memory_lookup((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT v::uuid FROM t_ids WHERE k='proj'), 'fp1')$$, 'removed member cannot submit');

-- ownership transfer + delete
SELECT pg_temp.as_user(1);
SELECT public.create_team_invitation((SELECT v::uuid FROM t_ids WHERE k='team'), 'viewer@t.test', 'admin');
SELECT pg_temp.as_user(4);
SELECT public.accept_team_invitation_by_id((SELECT id FROM team_invitations WHERE status='pending' AND lower(invited_email)='viewer@t.test' LIMIT 1));
SELECT pg_temp.fails($$SELECT public.delete_team((SELECT v::uuid FROM t_ids WHERE k='team'))$$, 'admin cannot delete team');
SELECT pg_temp.as_user(1);
SELECT public.transfer_team_ownership((SELECT v::uuid FROM t_ids WHERE k='team'), (SELECT id FROM team_members WHERE user_id='10000000-0000-0000-0000-000000000004' AND status='active' AND team_id=(SELECT v::uuid FROM t_ids WHERE k='team')));
SELECT pg_temp.ok(public.my_team_role((SELECT v::uuid FROM t_ids WHERE k='team')) = 'admin', 'previous owner becomes admin after transfer');

RESET role;
SELECT result FROM t_results ORDER BY n;
ROLLBACK;
