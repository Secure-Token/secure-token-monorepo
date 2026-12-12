CREATE TABLE public.team_conversations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE CASCADE,
 project_id uuid NOT NULL, session_id text NOT NULL CHECK(char_length(session_id) BETWEEN 1 AND 120), created_by uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(project_id,team_id) REFERENCES public.team_projects(id,team_id) ON DELETE CASCADE,
 UNIQUE(team_id,project_id,session_id,created_by), UNIQUE(id,team_id)
);
GRANT SELECT ON public.team_conversations TO authenticated;
GRANT ALL ON public.team_conversations TO service_role;
ALTER TABLE public.team_conversations ENABLE ROW LEVEL SECURITY;
CREATE POLICY "team reads conversations" ON public.team_conversations FOR SELECT TO authenticated USING(public.team_role_of(team_id,auth.uid()) IS NOT NULL);
CREATE TABLE public.team_conversation_turns (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), conversation_id uuid NOT NULL, team_id uuid NOT NULL,
 request_id uuid NOT NULL REFERENCES public.requests(id), messages jsonb NOT NULL, response jsonb NOT NULL,
 model_alias text NOT NULL, source text NOT NULL CHECK(source IN ('model','memory')), memory_id uuid REFERENCES public.response_memory(id) ON DELETE SET NULL,
 created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(conversation_id,team_id) REFERENCES public.team_conversations(id,team_id) ON DELETE CASCADE,
 UNIQUE(request_id), CHECK(octet_length(messages::text) <= 1000000), CHECK(octet_length(response::text) <= 1000000)
);
GRANT SELECT ON public.team_conversation_turns TO authenticated;
GRANT ALL ON public.team_conversation_turns TO service_role;
ALTER TABLE public.team_conversation_turns ENABLE ROW LEVEL SECURITY;
CREATE POLICY "team reads turns" ON public.team_conversation_turns FOR SELECT TO authenticated USING(public.team_role_of(team_id,auth.uid()) IS NOT NULL);
CREATE TABLE public.team_execution_records (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE CASCADE,
 project_id uuid NOT NULL, conversation_id uuid, command text NOT NULL CHECK(char_length(command) BETWEEN 1 AND 4000),
 output text NOT NULL DEFAULT '' CHECK(char_length(output) <= 200000), exit_code integer NOT NULL, created_by uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(project_id,team_id) REFERENCES public.team_projects(id,team_id) ON DELETE CASCADE,
 FOREIGN KEY(conversation_id,team_id) REFERENCES public.team_conversations(id,team_id) ON DELETE CASCADE
);
GRANT SELECT ON public.team_execution_records TO authenticated;
GRANT ALL ON public.team_execution_records TO service_role;
ALTER TABLE public.team_execution_records ENABLE ROW LEVEL SECURITY;
CREATE POLICY "team reads execution records" ON public.team_execution_records FOR SELECT TO authenticated USING(public.team_role_of(team_id,auth.uid()) IS NOT NULL);
CREATE INDEX team_conversations_recent ON public.team_conversations(team_id,updated_at DESC);
CREATE INDEX team_turns_recent ON public.team_conversation_turns(conversation_id,created_at);
CREATE INDEX team_execution_recent ON public.team_execution_records(team_id,created_at DESC);
CREATE FUNCTION public.save_team_execution(_team uuid,_project uuid,_conversation uuid,_command text,_output text,_exit integer)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=public AS $$
DECLARE rid uuid;
BEGIN
 IF public.team_rank(public.team_role_of(_team,auth.uid())) < 2 THEN RAISE EXCEPTION 'Not allowed'; END IF;
 IF NOT EXISTS(SELECT 1 FROM team_projects WHERE id=_project AND team_id=_team) THEN RAISE EXCEPTION 'Project not found in team'; END IF;
 IF _conversation IS NOT NULL AND NOT EXISTS(SELECT 1 FROM team_conversations WHERE id=_conversation AND team_id=_team AND project_id=_project) THEN RAISE EXCEPTION 'Conversation not found in project'; END IF;
 INSERT INTO team_execution_records(team_id,project_id,conversation_id,command,output,exit_code,created_by) VALUES(_team,_project,_conversation,_command,_output,_exit,auth.uid()) RETURNING id INTO rid;
 INSERT INTO audit_log(org_id,actor_user_id,event_type,detail) SELECT org_id,auth.uid(),'execution.saved',jsonb_build_object('team_id',_team,'project_id',_project,'execution_id',rid,'exit_code',_exit) FROM teams WHERE id=_team;
 RETURN rid;
END $$;
REVOKE ALL ON FUNCTION public.save_team_execution(uuid,uuid,uuid,text,text,integer) FROM PUBLIC,anon;
GRANT EXECUTE ON FUNCTION public.save_team_execution(uuid,uuid,uuid,text,text,integer) TO authenticated;
CREATE FUNCTION public.gateway_team_memory(_key uuid,_team uuid,_project uuid,_action text,_payload jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=public AS $$
DECLARE k api_keys%rowtype; p team_projects%rowtype; m response_memory%rowtype; cid uuid; mid uuid; rid uuid; r requests%rowtype;
BEGIN
 SELECT * INTO k FROM api_keys WHERE id=_key AND revoked_at IS NULL;
 IF NOT FOUND OR NOT EXISTS(SELECT 1 FROM teams WHERE id=_team AND org_id=k.org_id) OR public.team_rank(public.team_role_of(_team,k.user_id)) < 2 THEN RAISE EXCEPTION 'Team memory access denied'; END IF;
 SELECT * INTO p FROM team_projects WHERE id=_project AND team_id=_team;
 IF NOT FOUND THEN RAISE EXCEPTION 'Project not found in team'; END IF;
 IF _action='prepare' THEN RETURN jsonb_build_object('version',p.version); END IF;
 IF _action='lookup' THEN
  SELECT * INTO m FROM response_memory WHERE team_id=_team AND project_id=_project AND project_version=p.version AND fingerprint=_payload->>'fingerprint' AND validation_status='validated' AND NOT failure_confirmed AND expires_at>now() FOR UPDATE;
  IF NOT FOUND THEN RETURN jsonb_build_object('hit',false,'version',p.version); END IF;
  UPDATE response_memory SET hit_count=hit_count+1,last_hit_at=now() WHERE id=m.id;
  INSERT INTO response_events(team_id,memory_id,user_id,kind,llm_called) VALUES(_team,m.id,k.user_id,'hit',false);
  INSERT INTO audit_log(org_id,actor_user_id,api_key_id,event_type,detail) VALUES(k.org_id,k.user_id,k.id,'memory.read',jsonb_build_object('team_id',_team,'project_id',_project,'memory_id',m.id));
  RETURN jsonb_build_object('hit',true,'version',p.version,'memory_id',m.id,'response',m.response,'model',m.model_alias);
 END IF;
 IF _action <> 'save' THEN RAISE EXCEPTION 'Unknown memory operation'; END IF;
 rid := (_payload->>'request_id')::uuid;
 SELECT * INTO r FROM requests WHERE id=rid AND api_key_id=k.id AND user_id=k.user_id AND org_id=k.org_id AND status='completed';
 IF NOT FOUND THEN RAISE EXCEPTION 'Completed request not found'; END IF;
 IF (_payload->>'version')::integer <> p.version THEN RAISE EXCEPTION 'Project changed during request'; END IF;
 IF _payload->>'source'='memory' THEN
  SELECT id INTO mid FROM response_memory WHERE id=(_payload->>'memory_id')::uuid AND team_id=_team AND project_id=_project;
  IF mid IS NULL THEN RAISE EXCEPTION 'Memory not found in project'; END IF;
 ELSIF coalesce((_payload->>'reusable')::boolean,false) THEN
  IF coalesce(btrim(_payload->>'text'),'')='' THEN RAISE EXCEPTION 'Empty response'; END IF;
  INSERT INTO response_memory(team_id,project_id,project_version,fingerprint,requirement,response,model_alias,tokens,created_by,expires_at)
  VALUES(_team,_project,p.version,_payload->>'fingerprint',_payload->>'requirement',_payload->>'text',_payload->>'model',r.total_tokens,k.user_id,now()+interval '7 days')
  ON CONFLICT(team_id,project_id,project_version,fingerprint) DO UPDATE SET response=EXCLUDED.response,model_alias=EXCLUDED.model_alias,tokens=EXCLUDED.tokens,created_by=EXCLUDED.created_by,created_at=now(),expires_at=EXCLUDED.expires_at,failure_confirmed=false,validation_status='validated'
  RETURNING id INTO mid;
  INSERT INTO response_events(team_id,memory_id,user_id,kind,llm_called) VALUES(_team,mid,k.user_id,'miss',true);
  INSERT INTO audit_log(org_id,actor_user_id,api_key_id,request_id,event_type,detail) VALUES(k.org_id,k.user_id,k.id,rid,'memory.shared',jsonb_build_object('team_id',_team,'project_id',_project,'memory_id',mid));
 END IF;
 INSERT INTO team_conversations(team_id,project_id,session_id,created_by) VALUES(_team,_project,r.session_id,k.user_id)
 ON CONFLICT(team_id,project_id,session_id,created_by) DO UPDATE SET updated_at=now() RETURNING id INTO cid;
 INSERT INTO team_conversation_turns(conversation_id,team_id,request_id,messages,response,model_alias,source,memory_id,created_by)
 VALUES(cid,_team,rid,_payload->'messages',_payload->'response',_payload->>'model',_payload->>'source',mid,k.user_id);
 INSERT INTO audit_log(org_id,actor_user_id,api_key_id,request_id,event_type,detail) VALUES(k.org_id,k.user_id,k.id,rid,'conversation.saved',jsonb_build_object('team_id',_team,'project_id',_project,'conversation_id',cid));
 RETURN jsonb_build_object('conversation_id',cid,'memory_id',mid);
END $$;
REVOKE ALL ON FUNCTION public.gateway_team_memory(uuid,uuid,uuid,text,jsonb) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.gateway_team_memory(uuid,uuid,uuid,text,jsonb) TO service_role;