
CREATE TYPE public.team_role AS ENUM ('owner','admin','member','viewer');
CREATE TYPE public.team_member_status AS ENUM ('active','removed','left');
CREATE TYPE public.team_invite_status AS ENUM ('pending','accepted','expired','revoked');

CREATE TABLE public.teams (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES public.organizations(id),
  name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
  description text CHECK (description IS NULL OR char_length(description) <= 500),
  owner_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE public.team_members (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE CASCADE,
  user_id uuid NOT NULL,
  email text NOT NULL,
  display_name text,
  role public.team_role NOT NULL DEFAULT 'member',
  status public.team_member_status NOT NULL DEFAULT 'active',
  joined_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX team_members_active_uq ON public.team_members(team_id, user_id) WHERE status = 'active';
CREATE INDEX team_members_user_idx ON public.team_members(user_id) WHERE status = 'active';

CREATE TABLE public.team_invitations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE CASCADE,
  invited_email text NOT NULL,
  invited_user_id uuid,
  role public.team_role NOT NULL CHECK (role <> 'owner'),
  invitation_token_hash text NOT NULL UNIQUE,
  invited_by uuid NOT NULL,
  status public.team_invite_status NOT NULL DEFAULT 'pending',
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  accepted_at timestamptz,
  accepted_by uuid
);
CREATE INDEX team_invitations_team_idx ON public.team_invitations(team_id, status);
CREATE INDEX team_invitations_email_idx ON public.team_invitations(lower(invited_email)) WHERE status = 'pending';

CREATE TABLE public.team_projects (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
  description text,
  version integer NOT NULL DEFAULT 1,
  created_by uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (team_id, name),
  UNIQUE (id, team_id)
);

CREATE TABLE public.response_memory (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE CASCADE,
  project_id uuid NOT NULL,
  project_version integer NOT NULL,
  fingerprint text NOT NULL,
  requirement text NOT NULL,
  response text NOT NULL,
  model_alias text,
  tokens integer NOT NULL DEFAULT 0,
  validation_status text NOT NULL DEFAULT 'validated' CHECK (validation_status IN ('validated','rejected')),
  failure_confirmed boolean NOT NULL DEFAULT false,
  hit_count integer NOT NULL DEFAULT 0,
  last_hit_at timestamptz,
  created_by uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  FOREIGN KEY (project_id, team_id) REFERENCES public.team_projects(id, team_id) ON DELETE CASCADE,
  UNIQUE (team_id, project_id, project_version, fingerprint)
);
CREATE INDEX response_memory_lookup_idx ON public.response_memory(team_id, project_id, fingerprint);

CREATE TABLE public.response_claims (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE CASCADE,
  memory_id uuid NOT NULL REFERENCES public.response_memory(id) ON DELETE CASCADE,
  claimant_id uuid NOT NULL,
  reason text NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 1000),
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','confirmed','rejected')),
  decided_by uuid,
  decided_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX response_claims_team_idx ON public.response_claims(team_id, status);

CREATE TABLE public.response_events (
  id bigserial PRIMARY KEY,
  team_id uuid NOT NULL REFERENCES public.teams(id) ON DELETE CASCADE,
  memory_id uuid REFERENCES public.response_memory(id) ON DELETE SET NULL,
  user_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('hit','miss')),
  llm_called boolean NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX response_events_team_idx ON public.response_events(team_id, created_at DESC);

GRANT SELECT ON public.teams, public.team_members, public.team_invitations, public.team_projects,
  public.response_memory, public.response_claims, public.response_events TO authenticated;
GRANT ALL ON public.teams, public.team_members, public.team_invitations, public.team_projects,
  public.response_memory, public.response_claims, public.response_events TO service_role;
GRANT USAGE ON SEQUENCE public.response_events_id_seq TO service_role;

CREATE OR REPLACE FUNCTION public.team_role_of(_team uuid, _uid uuid)
RETURNS public.team_role LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
  SELECT role FROM public.team_members WHERE team_id = _team AND user_id = _uid AND status = 'active' LIMIT 1
$$;
CREATE OR REPLACE FUNCTION public.my_team_role(_team uuid)
RETURNS public.team_role LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
  SELECT public.team_role_of(_team, auth.uid())
$$;
CREATE OR REPLACE FUNCTION public.team_rank(_r public.team_role)
RETURNS int LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE _r WHEN 'owner' THEN 4 WHEN 'admin' THEN 3 WHEN 'member' THEN 2 WHEN 'viewer' THEN 1 ELSE 0 END
$$;

ALTER TABLE public.teams ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.team_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.team_invitations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.team_projects ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.response_memory ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.response_claims ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.response_events ENABLE ROW LEVEL SECURITY;

CREATE POLICY "members read team" ON public.teams FOR SELECT TO authenticated USING (public.team_role_of(id, auth.uid()) IS NOT NULL);
CREATE POLICY "members read members" ON public.team_members FOR SELECT TO authenticated USING (public.team_role_of(team_id, auth.uid()) IS NOT NULL);
CREATE POLICY "admins or invitee read invites" ON public.team_invitations FOR SELECT TO authenticated USING (
  public.team_rank(public.team_role_of(team_id, auth.uid())) >= 3
  OR invited_user_id = auth.uid()
  OR lower(invited_email) = lower(coalesce(auth.jwt() ->> 'email', '')));
CREATE POLICY "members read projects" ON public.team_projects FOR SELECT TO authenticated USING (public.team_role_of(team_id, auth.uid()) IS NOT NULL);
CREATE POLICY "members read memory" ON public.response_memory FOR SELECT TO authenticated USING (public.team_role_of(team_id, auth.uid()) IS NOT NULL);
CREATE POLICY "members read claims" ON public.response_claims FOR SELECT TO authenticated USING (public.team_role_of(team_id, auth.uid()) IS NOT NULL);
CREATE POLICY "members read events" ON public.response_events FOR SELECT TO authenticated USING (public.team_role_of(team_id, auth.uid()) IS NOT NULL);

-- ---------- team management RPCs ----------
CREATE OR REPLACE FUNCTION public.create_team(_name text, _description text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE uid uuid := auth.uid(); org uuid; tid uuid; em text;
BEGIN
  IF uid IS NULL THEN RAISE EXCEPTION 'Not signed in'; END IF;
  IF coalesce(btrim(_name),'') = '' THEN RAISE EXCEPTION 'Team name is required'; END IF;
  SELECT org_id INTO org FROM org_members WHERE user_id = uid AND role = 'owner' ORDER BY created_at LIMIT 1;
  IF org IS NULL THEN org := public.ensure_workspace(); END IF;
  SELECT email INTO em FROM auth.users WHERE id = uid;
  INSERT INTO teams(org_id, name, description, owner_id) VALUES (org, btrim(_name), nullif(btrim(coalesce(_description,'')),''), uid) RETURNING id INTO tid;
  INSERT INTO team_members(team_id, user_id, email, role) VALUES (tid, uid, coalesce(em,''), 'owner');
  INSERT INTO team_projects(team_id, name, created_by) VALUES (tid, 'Default', uid);
  INSERT INTO audit_log(org_id, actor_user_id, event_type, detail) VALUES (org, uid, 'team.created', jsonb_build_object('team_id', tid, 'name', btrim(_name)));
  RETURN tid;
END $$;

CREATE OR REPLACE FUNCTION public.create_team_invitation(_team uuid, _email text, _role public.team_role)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, extensions AS $$
DECLARE uid uuid := auth.uid(); my public.team_role; tok text; target uuid; inv uuid; em text := lower(btrim(coalesce(_email,'')));
BEGIN
  my := public.team_role_of(_team, uid);
  IF my IS NULL OR public.team_rank(my) < 3 THEN RAISE EXCEPTION 'Only team owners and admins can invite members'; END IF;
  IF _role = 'owner' THEN RAISE EXCEPTION 'Ownership can only be transferred, not invited'; END IF;
  IF _role = 'admin' AND my <> 'owner' THEN RAISE EXCEPTION 'Only the owner can invite admins'; END IF;
  IF em !~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' THEN RAISE EXCEPTION 'Enter a valid email address'; END IF;
  SELECT id INTO target FROM auth.users WHERE lower(email) = em LIMIT 1;
  IF target IS NOT NULL AND public.team_role_of(_team, target) IS NOT NULL THEN RAISE EXCEPTION 'That user is already a member'; END IF;
  UPDATE team_invitations SET status = 'revoked' WHERE team_id = _team AND lower(invited_email) = em AND status = 'pending';
  tok := 'sti_' || encode(gen_random_bytes(32), 'hex');
  INSERT INTO team_invitations(team_id, invited_email, invited_user_id, role, invitation_token_hash, invited_by, expires_at)
  VALUES (_team, em, target, _role, encode(digest(tok, 'sha256'), 'hex'), uid, now() + interval '7 days') RETURNING id INTO inv;
  INSERT INTO audit_log(org_id, actor_user_id, event_type, detail)
  SELECT org_id, uid, 'team.invited', jsonb_build_object('team_id', _team, 'email', em, 'role', _role) FROM teams WHERE id = _team;
  RETURN jsonb_build_object('id', inv, 'token', tok, 'registered', target IS NOT NULL);
END $$;

CREATE OR REPLACE FUNCTION public._accept_invite(_inv public.team_invitations)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE uid uuid := auth.uid(); em text;
BEGIN
  SELECT lower(email) INTO em FROM auth.users WHERE id = uid;
  IF _inv.status <> 'pending' THEN RAISE EXCEPTION 'This invitation is %', _inv.status; END IF;
  IF _inv.expires_at < now() THEN
    UPDATE team_invitations SET status = 'expired' WHERE id = _inv.id;
    RETURN NULL;
  END IF;
  IF em IS DISTINCT FROM lower(_inv.invited_email) THEN RAISE EXCEPTION 'This invitation was sent to a different email address'; END IF;
  IF public.team_role_of(_inv.team_id, uid) IS NULL THEN
    INSERT INTO team_members(team_id, user_id, email, role) VALUES (_inv.team_id, uid, em, _inv.role);
  END IF;
  UPDATE team_invitations SET status = 'accepted', accepted_at = now(), accepted_by = uid WHERE id = _inv.id;
  INSERT INTO audit_log(org_id, actor_user_id, event_type, detail)
  SELECT org_id, uid, 'team.joined', jsonb_build_object('team_id', _inv.team_id, 'role', _inv.role) FROM teams WHERE id = _inv.team_id;
  RETURN _inv.team_id;
END $$;
REVOKE EXECUTE ON FUNCTION public._accept_invite(public.team_invitations) FROM PUBLIC, anon, authenticated;

CREATE OR REPLACE FUNCTION public.accept_team_invitation(_token text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, extensions AS $$
DECLARE inv team_invitations%rowtype; r uuid;
BEGIN
  IF auth.uid() IS NULL THEN RAISE EXCEPTION 'Not signed in'; END IF;
  SELECT * INTO inv FROM team_invitations WHERE invitation_token_hash = encode(digest(coalesce(_token,''), 'sha256'), 'hex') FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Invitation not found'; END IF;
  r := public._accept_invite(inv);
  IF r IS NULL THEN RAISE EXCEPTION 'This invitation has expired'; END IF;
  RETURN r;
END $$;

CREATE OR REPLACE FUNCTION public.accept_team_invitation_by_id(_id uuid)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE inv team_invitations%rowtype; r uuid;
BEGIN
  IF auth.uid() IS NULL THEN RAISE EXCEPTION 'Not signed in'; END IF;
  SELECT * INTO inv FROM team_invitations WHERE id = _id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Invitation not found'; END IF;
  r := public._accept_invite(inv);
  IF r IS NULL THEN RAISE EXCEPTION 'This invitation has expired'; END IF;
  RETURN r;
END $$;

CREATE OR REPLACE FUNCTION public.revoke_team_invitation(_id uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE inv team_invitations%rowtype;
BEGIN
  SELECT * INTO inv FROM team_invitations WHERE id = _id FOR UPDATE;
  IF NOT FOUND OR public.team_rank(public.team_role_of(inv.team_id, auth.uid())) < 3 THEN RAISE EXCEPTION 'Not allowed'; END IF;
  IF inv.status <> 'pending' THEN RAISE EXCEPTION 'Only pending invitations can be revoked'; END IF;
  UPDATE team_invitations SET status = 'revoked' WHERE id = _id;
END $$;

CREATE OR REPLACE FUNCTION public.change_team_member_role(_member uuid, _role public.team_role)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE m team_members%rowtype; my public.team_role;
BEGIN
  SELECT * INTO m FROM team_members WHERE id = _member AND status = 'active' FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Member not found'; END IF;
  my := public.team_role_of(m.team_id, auth.uid());
  IF my IS NULL OR public.team_rank(my) < 3 THEN RAISE EXCEPTION 'Not allowed'; END IF;
  IF _role = 'owner' THEN RAISE EXCEPTION 'Use ownership transfer to make someone owner'; END IF;
  IF m.role = 'owner' THEN RAISE EXCEPTION 'The owner''s role cannot be changed'; END IF;
  IF my = 'admin' AND (m.role = 'admin' OR _role = 'admin') THEN RAISE EXCEPTION 'Only the owner can manage admins'; END IF;
  UPDATE team_members SET role = _role, updated_at = now() WHERE id = _member;
END $$;

CREATE OR REPLACE FUNCTION public.remove_team_member(_member uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE m team_members%rowtype; my public.team_role;
BEGIN
  SELECT * INTO m FROM team_members WHERE id = _member AND status = 'active' FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Member not found'; END IF;
  my := public.team_role_of(m.team_id, auth.uid());
  IF my IS NULL OR public.team_rank(my) < 3 THEN RAISE EXCEPTION 'Not allowed'; END IF;
  IF m.role = 'owner' THEN RAISE EXCEPTION 'The owner cannot be removed'; END IF;
  IF my = 'admin' AND m.role = 'admin' THEN RAISE EXCEPTION 'Only the owner can remove admins'; END IF;
  UPDATE team_members SET status = 'removed', updated_at = now() WHERE id = _member;
END $$;

CREATE OR REPLACE FUNCTION public.leave_team(_team uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE my public.team_role := public.team_role_of(_team, auth.uid());
BEGIN
  IF my IS NULL THEN RAISE EXCEPTION 'Not a member'; END IF;
  IF my = 'owner' THEN RAISE EXCEPTION 'Transfer ownership before leaving'; END IF;
  UPDATE team_members SET status = 'left', updated_at = now() WHERE team_id = _team AND user_id = auth.uid() AND status = 'active';
END $$;

CREATE OR REPLACE FUNCTION public.transfer_team_ownership(_team uuid, _member uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE m team_members%rowtype;
BEGIN
  IF public.team_role_of(_team, auth.uid()) IS DISTINCT FROM 'owner' THEN RAISE EXCEPTION 'Only the owner can transfer ownership'; END IF;
  SELECT * INTO m FROM team_members WHERE id = _member AND team_id = _team AND status = 'active' FOR UPDATE;
  IF NOT FOUND OR m.user_id = auth.uid() THEN RAISE EXCEPTION 'Choose another active member'; END IF;
  UPDATE team_members SET role = 'admin', updated_at = now() WHERE team_id = _team AND user_id = auth.uid() AND status = 'active';
  UPDATE team_members SET role = 'owner', updated_at = now() WHERE id = _member;
  UPDATE teams SET owner_id = m.user_id, updated_at = now() WHERE id = _team;
END $$;

CREATE OR REPLACE FUNCTION public.update_team(_team uuid, _name text, _description text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
  IF public.team_rank(public.team_role_of(_team, auth.uid())) < 4 THEN RAISE EXCEPTION 'Only the owner can edit team settings'; END IF;
  IF coalesce(btrim(_name),'') = '' THEN RAISE EXCEPTION 'Team name is required'; END IF;
  UPDATE teams SET name = btrim(_name), description = nullif(btrim(coalesce(_description,'')),''), updated_at = now() WHERE id = _team;
END $$;

CREATE OR REPLACE FUNCTION public.delete_team(_team uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
  IF public.team_role_of(_team, auth.uid()) IS DISTINCT FROM 'owner' THEN RAISE EXCEPTION 'Only the owner can delete the team'; END IF;
  INSERT INTO audit_log(org_id, actor_user_id, event_type, detail) SELECT org_id, auth.uid(), 'team.deleted', jsonb_build_object('team_id', id, 'name', name) FROM teams WHERE id = _team;
  DELETE FROM teams WHERE id = _team;
END $$;

CREATE OR REPLACE FUNCTION public.create_team_project(_team uuid, _name text, _description text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE pid uuid;
BEGIN
  IF public.team_rank(public.team_role_of(_team, auth.uid())) < 3 THEN RAISE EXCEPTION 'Only owners and admins can create projects'; END IF;
  INSERT INTO team_projects(team_id, name, description, created_by) VALUES (_team, btrim(_name), nullif(btrim(coalesce(_description,'')),''), auth.uid()) RETURNING id INTO pid;
  RETURN pid;
END $$;

CREATE OR REPLACE FUNCTION public.bump_project_version(_project uuid)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE p team_projects%rowtype;
BEGIN
  SELECT * INTO p FROM team_projects WHERE id = _project FOR UPDATE;
  IF NOT FOUND OR public.team_rank(public.team_role_of(p.team_id, auth.uid())) < 3 THEN RAISE EXCEPTION 'Not allowed'; END IF;
  UPDATE team_projects SET version = version + 1 WHERE id = _project RETURNING version INTO p.version;
  RETURN p.version;
END $$;

-- ---------- response memory RPCs ----------
CREATE OR REPLACE FUNCTION public.memory_lookup(_team uuid, _project uuid, _fingerprint text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE p team_projects%rowtype; m response_memory%rowtype;
BEGIN
  IF public.team_rank(public.team_role_of(_team, auth.uid())) < 2 THEN RAISE EXCEPTION 'Not allowed to submit requirements for this team'; END IF;
  SELECT * INTO p FROM team_projects WHERE id = _project AND team_id = _team;
  IF NOT FOUND THEN RAISE EXCEPTION 'Project not found in this team'; END IF;
  SELECT * INTO m FROM response_memory
   WHERE team_id = _team AND project_id = _project AND project_version = p.version AND fingerprint = _fingerprint
     AND validation_status = 'validated' AND NOT failure_confirmed AND expires_at > now()
   FOR UPDATE;
  IF NOT FOUND THEN RETURN jsonb_build_object('hit', false, 'project_version', p.version); END IF;
  UPDATE response_memory SET hit_count = hit_count + 1, last_hit_at = now() WHERE id = m.id;
  INSERT INTO response_events(team_id, memory_id, user_id, kind, llm_called) VALUES (_team, m.id, auth.uid(), 'hit', false);
  RETURN jsonb_build_object('hit', true, 'project_version', p.version, 'id', m.id, 'response', m.response, 'model_alias', m.model_alias,
    'created_by', m.created_by, 'created_at', m.created_at, 'expires_at', m.expires_at);
END $$;

CREATE OR REPLACE FUNCTION public.memory_store(_team uuid, _project uuid, _version integer, _fingerprint text, _requirement text,
  _response text, _model text, _tokens integer, _ttl_hours integer)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE p team_projects%rowtype; mid uuid;
BEGIN
  IF public.team_rank(public.team_role_of(_team, auth.uid())) < 2 THEN RAISE EXCEPTION 'Not allowed'; END IF;
  SELECT * INTO p FROM team_projects WHERE id = _project AND team_id = _team;
  IF NOT FOUND OR p.version <> _version THEN RAISE EXCEPTION 'Project changed; resubmit'; END IF;
  IF coalesce(btrim(_response),'') = '' THEN RAISE EXCEPTION 'Empty response cannot be stored'; END IF;
  INSERT INTO response_memory(team_id, project_id, project_version, fingerprint, requirement, response, model_alias, tokens, created_by, expires_at)
  VALUES (_team, _project, _version, _fingerprint, _requirement, _response, _model, coalesce(_tokens,0), auth.uid(),
          now() + make_interval(hours => greatest(1, least(coalesce(_ttl_hours,168), 24*90))))
  ON CONFLICT (team_id, project_id, project_version, fingerprint) DO UPDATE
    SET response = EXCLUDED.response, model_alias = EXCLUDED.model_alias, tokens = EXCLUDED.tokens, created_by = EXCLUDED.created_by,
        created_at = now(), expires_at = EXCLUDED.expires_at, failure_confirmed = false, validation_status = 'validated', hit_count = 0
  RETURNING id INTO mid;
  INSERT INTO response_events(team_id, memory_id, user_id, kind, llm_called) VALUES (_team, mid, auth.uid(), 'miss', true);
  RETURN mid;
END $$;

CREATE OR REPLACE FUNCTION public.submit_response_claim(_memory uuid, _reason text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE m response_memory%rowtype; cid uuid;
BEGIN
  SELECT * INTO m FROM response_memory WHERE id = _memory;
  IF NOT FOUND OR public.team_rank(public.team_role_of(m.team_id, auth.uid())) < 2 THEN RAISE EXCEPTION 'Not allowed'; END IF;
  INSERT INTO response_claims(team_id, memory_id, claimant_id, reason) VALUES (m.team_id, _memory, auth.uid(), btrim(_reason)) RETURNING id INTO cid;
  RETURN cid;
END $$;

CREATE OR REPLACE FUNCTION public.decide_response_claim(_claim uuid, _confirm boolean)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE c response_claims%rowtype;
BEGIN
  SELECT * INTO c FROM response_claims WHERE id = _claim FOR UPDATE;
  IF NOT FOUND OR public.team_rank(public.team_role_of(c.team_id, auth.uid())) < 3 THEN RAISE EXCEPTION 'Only owners and admins can decide claims'; END IF;
  IF c.status <> 'pending' THEN RAISE EXCEPTION 'Claim already decided'; END IF;
  UPDATE response_claims SET status = CASE WHEN _confirm THEN 'confirmed' ELSE 'rejected' END, decided_by = auth.uid(), decided_at = now() WHERE id = _claim;
  IF _confirm THEN UPDATE response_memory SET failure_confirmed = true WHERE id = c.memory_id; END IF;
END $$;

REVOKE EXECUTE ON FUNCTION public.create_team(text,text), public.create_team_invitation(uuid,text,public.team_role),
  public.accept_team_invitation(text), public.accept_team_invitation_by_id(uuid), public.revoke_team_invitation(uuid),
  public.change_team_member_role(uuid,public.team_role), public.remove_team_member(uuid), public.leave_team(uuid),
  public.transfer_team_ownership(uuid,uuid), public.update_team(uuid,text,text), public.delete_team(uuid),
  public.create_team_project(uuid,text,text), public.bump_project_version(uuid), public.memory_lookup(uuid,uuid,text),
  public.memory_store(uuid,uuid,integer,text,text,text,text,integer,integer), public.submit_response_claim(uuid,text),
  public.decide_response_claim(uuid,boolean) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.create_team(text,text), public.create_team_invitation(uuid,text,public.team_role),
  public.accept_team_invitation(text), public.accept_team_invitation_by_id(uuid), public.revoke_team_invitation(uuid),
  public.change_team_member_role(uuid,public.team_role), public.remove_team_member(uuid), public.leave_team(uuid),
  public.transfer_team_ownership(uuid,uuid), public.update_team(uuid,text,text), public.delete_team(uuid),
  public.create_team_project(uuid,text,text), public.bump_project_version(uuid), public.memory_lookup(uuid,uuid,text),
  public.memory_store(uuid,uuid,integer,text,text,text,text,integer,integer), public.submit_response_claim(uuid,text),
  public.decide_response_claim(uuid,boolean) TO authenticated;
