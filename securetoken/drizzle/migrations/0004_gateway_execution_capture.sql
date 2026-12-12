CREATE FUNCTION public.gateway_save_execution(_key uuid,_team uuid,_project uuid,_conversation uuid,_command text,_output text,_exit integer)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=public AS $$
DECLARE k api_keys%rowtype; rid uuid;
BEGIN
 SELECT * INTO k FROM api_keys WHERE id=_key AND revoked_at IS NULL;
 IF NOT FOUND OR public.team_rank(public.team_role_of(_team,k.user_id)) < 2 OR NOT EXISTS(SELECT 1 FROM teams WHERE id=_team AND org_id=k.org_id) THEN RAISE EXCEPTION 'Team memory access denied'; END IF;
 IF NOT EXISTS(SELECT 1 FROM team_projects WHERE id=_project AND team_id=_team) THEN RAISE EXCEPTION 'Project not found in team'; END IF;
 IF _conversation IS NOT NULL AND NOT EXISTS(SELECT 1 FROM team_conversations WHERE id=_conversation AND team_id=_team AND project_id=_project) THEN RAISE EXCEPTION 'Conversation not found in project'; END IF;
 INSERT INTO team_execution_records(team_id,project_id,conversation_id,command,output,exit_code,created_by) VALUES(_team,_project,_conversation,_command,_output,_exit,k.user_id) RETURNING id INTO rid;
 INSERT INTO audit_log(org_id,actor_user_id,api_key_id,event_type,detail) VALUES(k.org_id,k.user_id,k.id,'execution.saved',jsonb_build_object('team_id',_team,'project_id',_project,'execution_id',rid,'exit_code',_exit));
 RETURN rid;
END $$;
REVOKE ALL ON FUNCTION public.gateway_save_execution(uuid,uuid,uuid,uuid,text,text,integer) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.gateway_save_execution(uuid,uuid,uuid,uuid,text,text,integer) TO service_role;