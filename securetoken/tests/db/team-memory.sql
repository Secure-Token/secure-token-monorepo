-- Rollback-only permission and isolation regression tests for session memory.
BEGIN;
CREATE TEMP TABLE memory_test_ids(k text PRIMARY KEY, v uuid);
GRANT ALL ON memory_test_ids TO authenticated, service_role;
CREATE FUNCTION pg_temp.assert_true(condition boolean,label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN IF condition IS NOT TRUE THEN RAISE EXCEPTION 'FAIL: %',label; END IF; RAISE NOTICE 'PASS: %',label; END $$;
CREATE FUNCTION pg_temp.assert_denied(statement text,label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN BEGIN EXECUTE statement; EXCEPTION WHEN OTHERS THEN RAISE NOTICE 'PASS: %',label; RETURN; END; RAISE EXCEPTION 'FAIL: %',label; END $$;
INSERT INTO organizations(id,name) VALUES('20000000-0000-0000-0000-000000000001','Memory test org'),('20000000-0000-0000-0000-000000000002','Other memory org');
INSERT INTO teams(id,org_id,name,owner_id) VALUES('20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000001','Memory test team','20000000-0000-0000-0000-000000000004');
INSERT INTO team_members(team_id,user_id,email,role) VALUES
('20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000004','owner@test.invalid','owner'),
('20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000005','member@test.invalid','member'),
('20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000006','viewer@test.invalid','viewer');
INSERT INTO team_projects(id,team_id,name,created_by) VALUES('20000000-0000-0000-0000-000000000007','20000000-0000-0000-0000-000000000003','Default','20000000-0000-0000-0000-000000000004');
INSERT INTO api_keys(id,org_id,user_id,name,prefix,key_hash) VALUES
('20000000-0000-0000-0000-000000000008','20000000-0000-0000-0000-000000000001','20000000-0000-0000-0000-000000000004','owner','test','memory-test-owner'),
('20000000-0000-0000-0000-000000000009','20000000-0000-0000-0000-000000000001','20000000-0000-0000-0000-000000000005','member','test','memory-test-member'),
('20000000-0000-0000-0000-000000000010','20000000-0000-0000-0000-000000000002','20000000-0000-0000-0000-000000000004','wrong org','test','memory-test-wrong-org'),
('20000000-0000-0000-0000-000000000011','20000000-0000-0000-0000-000000000001','20000000-0000-0000-0000-000000000006','viewer','test','memory-test-viewer');
INSERT INTO requests(id,org_id,user_id,api_key_id,session_id,endpoint,status) VALUES('20000000-0000-0000-0000-000000000012','20000000-0000-0000-0000-000000000001','20000000-0000-0000-0000-000000000004','20000000-0000-0000-0000-000000000008','test-session','chat','completed');
SET LOCAL ROLE service_role;
SELECT pg_temp.assert_true((gateway_team_memory('20000000-0000-0000-0000-000000000008','20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000007','prepare','{}')->>'version')::int=1,'owner scope validates');
SELECT pg_temp.assert_denied($q$SELECT gateway_team_memory('20000000-0000-0000-0000-000000000010','20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000007','prepare','{}')$q$,'key workspace mismatch denied');
SELECT pg_temp.assert_denied($q$SELECT gateway_team_memory('20000000-0000-0000-0000-000000000011','20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000007','prepare','{}')$q$,'viewer gateway writes denied');
SELECT gateway_team_memory('20000000-0000-0000-0000-000000000008','20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000007','save','{"request_id":"20000000-0000-0000-0000-000000000012","version":1,"fingerprint":"test-gateway","messages":[{"role":"user","content":"hello"}],"response":{"role":"assistant","content":"answer"},"text":"answer","requirement":"hello","model":"qwen","source":"model","reusable":true}');
SELECT pg_temp.assert_true(gateway_team_memory('20000000-0000-0000-0000-000000000009','20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000007','lookup','{"fingerprint":"test-gateway"}')->>'response'='answer','teammate reuses another model response');
SELECT pg_temp.assert_denied($q$SELECT gateway_team_memory('20000000-0000-0000-0000-000000000009','20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000007','save','{"request_id":"20000000-0000-0000-0000-000000000012","version":1}')$q$,'another key cannot save someone else request');
RESET ROLE;
SELECT set_config('request.jwt.claims','{"sub":"20000000-0000-0000-0000-000000000006","role":"authenticated"}',true);
SET LOCAL ROLE authenticated;
SELECT pg_temp.assert_true((SELECT count(*) FROM team_conversations WHERE session_id='test-session')=1,'viewer reads team conversation');
SELECT pg_temp.assert_denied($q$SELECT save_team_execution('20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000007',null,'bun test','passed',0)$q$,'viewer execution write denied');
SELECT pg_temp.assert_denied($q$INSERT INTO team_execution_records(team_id,project_id,command,exit_code,created_by) VALUES('20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000007','bun test',0,'20000000-0000-0000-0000-000000000006')$q$,'direct execution writes denied');
RESET ROLE;
SELECT set_config('request.jwt.claims','{"sub":"20000000-0000-0000-0000-000000000005","role":"authenticated"}',true);
SET LOCAL ROLE authenticated;
SELECT save_team_execution('20000000-0000-0000-0000-000000000003','20000000-0000-0000-0000-000000000007',null,'bun test','passed',0);
SELECT pg_temp.assert_true((SELECT count(*) FROM team_execution_records WHERE command='bun test')=1,'member saves execution');
RESET ROLE;
SELECT set_config('request.jwt.claims','{"sub":"20000000-0000-0000-0000-000000000099","role":"authenticated"}',true);
SET LOCAL ROLE authenticated;
SELECT pg_temp.assert_true((SELECT count(*) FROM team_conversations)=0,'outsider cannot read conversations');
SELECT pg_temp.assert_true((SELECT count(*) FROM team_conversation_turns)=0,'outsider cannot read turns');
SELECT pg_temp.assert_true((SELECT count(*) FROM team_execution_records)=0,'outsider cannot read executions');
RESET ROLE;
SELECT pg_temp.assert_true(NOT EXISTS(SELECT 1 FROM audit_log WHERE event_type IN ('conversation.saved','memory.shared','memory.read','execution.saved') AND detail::text ~ 'hello|answer|bun test|passed'),'new audit events contain no content');
ROLLBACK;