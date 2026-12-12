import { createFileRoute } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useServerFn } from "@tanstack/react-start";
import { useState } from "react";
import { toast } from "sonner";
import { ArrowLeft, Copy, Mail, Plus, Search, Users } from "lucide-react";
import { supabase } from "@/integrations/supabase/client";
import { createInvitation } from "@/lib/teams.functions";
import { useMyTeams, useActiveTeam, type MyTeam } from "@/lib/active-team";
import { can, type TeamRole } from "@/lib/memory/resolve";
import { useWorkspace } from "@/lib/workspace";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";

export const Route = createFileRoute("/_authenticated/teams")({
  head: () => ({ meta: [{ title: "Teams — Secure-Token" }, { name: "description", content: "Create teams, invite members and manage roles." }, { property: "og:title", content: "Teams — Secure-Token" }, { property: "og:description", content: "Create teams, invite members and manage roles." }, { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" }] }),
  component: TeamsPage,
});

const errMsg = (e: unknown) => (e instanceof Error ? e.message : (e as { message?: string })?.message ?? "Something went wrong");

function useConfirm() {
  const [state, setState] = useState<{ title: string; body: string; run: () => Promise<void> } | null>(null);
  const node = (
    <AlertDialog open={!!state} onOpenChange={(o) => !o && setState(null)}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{state?.title}</AlertDialogTitle>
          <AlertDialogDescription>{state?.body}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction onClick={async () => { const s = state; setState(null); await s?.run(); }}>Confirm</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
  return { confirm: setState, node };
}

function TeamsPage() {
  const teams = useMyTeams();
  const { select } = useActiveTeam(teams.data);
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);
  const qc = useQueryClient();

  const current = teams.data?.find((t) => t.id === openId);
  if (current) return <TeamDetail team={current} onBack={() => setOpenId(null)} />;

  const list = (teams.data ?? []).filter((t) => (t.name + " " + (t.description ?? "")).toLowerCase().includes(q.toLowerCase()));

  return (
    <div>
      <PageHeader title="Teams" sub="Share projects and validated responses with the people you work with.">
        <Button onClick={() => setOpen(true)}><Plus className="h-4 w-4" /> Create Team</Button>
      </PageHeader>
      <PendingInvites onAccepted={() => qc.invalidateQueries({ queryKey: ["my-teams"] })} />
      <div className="relative mb-4 max-w-sm">
        <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
        <Input className="pl-9" placeholder="Search teams" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {teams.isLoading && <div className="font-mono text-sm text-muted-foreground">loading teams…</div>}
      {teams.error && <div className="text-sm text-destructive">{errMsg(teams.error)}</div>}
      {teams.data && list.length === 0 && (
        <div className="rounded-md border border-dashed p-10 text-center text-sm text-muted-foreground">
          {teams.data.length === 0 ? "You're not in any team yet. Create one to get started." : "No teams match your search."}
        </div>
      )}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {list.map((t) => (
          <button key={t.id} onClick={() => { select(t.id); setOpenId(t.id); }} className="rounded-md border bg-card p-4 text-left transition-colors hover:border-primary/60">
            <div className="flex items-start justify-between gap-2">
              <div className="font-medium">{t.name}</div>
              <Badge variant={t.role === "owner" ? "default" : "secondary"}>{t.role}</Badge>
            </div>
            <p className="mt-1 line-clamp-2 min-h-[2.5rem] text-sm text-muted-foreground">{t.description ?? "No description"}</p>
            <div className="mt-3 flex items-center gap-1.5 font-mono text-xs text-muted-foreground"><Users className="h-3.5 w-3.5" /> {t.memberCount} member{t.memberCount === 1 ? "" : "s"}</div>
          </button>
        ))}
      </div>
      <CreateTeamDialog open={open} onOpenChange={setOpen} onCreated={(id) => { qc.invalidateQueries({ queryKey: ["my-teams"] }); select(id); }} />
    </div>
  );
}

function CreateTeamDialog({ open, onOpenChange, onCreated }: { open: boolean; onOpenChange: (o: boolean) => void; onCreated: (id: string) => void }) {
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) { toast.error("Team name is required"); return; }
    setBusy(true);
    const { data, error } = await supabase.rpc("create_team", { _name: name, _description: desc });
    setBusy(false);
    if (error) { toast.error(error.message); return; }
    toast.success("Team created");
    setName(""); setDesc(""); onOpenChange(false); onCreated(data as string);
  }
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader><DialogTitle>Create team</DialogTitle></DialogHeader>
        <form onSubmit={submit} className="space-y-4">
          <div className="space-y-1.5"><Label>Team name</Label><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} required autoFocus /></div>
          <div className="space-y-1.5"><Label>Description (optional)</Label><Textarea value={desc} onChange={(e) => setDesc(e.target.value)} maxLength={500} /></div>
          <DialogFooter><Button type="submit" disabled={busy}>{busy ? "Creating…" : "Create team"}</Button></DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function PendingInvites({ onAccepted }: { onAccepted: () => void }) {
  const ws = useWorkspace();
  const invites = useQuery({
    queryKey: ["my-invites", ws.userId],
    queryFn: async () => {
      const { data } = await supabase.from("team_invitations").select("id, team_id, role, expires_at, invited_email").eq("status", "pending").ilike("invited_email", ws.email);
      return (data ?? []).filter((i) => new Date(i.expires_at) > new Date());
    },
  });
  if (!invites.data?.length) return null;
  return (
    <div className="mb-6 rounded-md border border-primary/40 bg-primary/5 p-4">
      <div className="mb-2 text-sm font-medium">You have {invites.data.length} pending invitation{invites.data.length > 1 ? "s" : ""}</div>
      {invites.data.map((i) => (
        <div key={i.id} className="flex items-center justify-between gap-2 py-1 text-sm">
          <span>Join a team as <Badge variant="secondary">{i.role}</Badge></span>
          <Button size="sm" onClick={async () => {
            const { error } = await supabase.rpc("accept_team_invitation_by_id", { _id: i.id });
            if (error) { toast.error(error.message); return; }
            toast.success("Joined team"); invites.refetch(); onAccepted();
          }}>Accept</Button>
        </div>
      ))}
    </div>
  );
}

function TeamDetail({ team, onBack }: { team: MyTeam; onBack: () => void }) {
  const qc = useQueryClient();
  const ws = useWorkspace();
  const { confirm, node } = useConfirm();
  const me = team.role;
  const refreshAll = () => qc.invalidateQueries();

  const members = useQuery({
    queryKey: ["team-members", team.id],
    queryFn: async () => (await supabase.from("team_members").select("*").eq("team_id", team.id).eq("status", "active").order("joined_at")).data ?? [],
  });

  async function rpc(fn: PromiseLike<{ error: { message: string } | null }>, ok: string): Promise<void> {
    const { error } = await fn;
    if (error) { toast.error(error.message); return; }
    toast.success(ok); refreshAll();
  }

  return (
    <div>
      <button onClick={onBack} className="mb-4 flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"><ArrowLeft className="h-4 w-4" /> All teams</button>
      <PageHeader title={team.name} {...(team.description ? { sub: team.description } : {})}>
        <Badge>{me}</Badge>
      </PageHeader>
      <Tabs defaultValue="members">
        <TabsList>
          <TabsTrigger value="members">Members</TabsTrigger>
          <TabsTrigger value="invitations">Invitations</TabsTrigger>
          <TabsTrigger value="projects">Projects</TabsTrigger>
          <TabsTrigger value="settings">Settings</TabsTrigger>
        </TabsList>

        <TabsContent value="members" className="mt-4">
          {can.invite(me, "member") && <div className="mb-3 flex justify-end"><InviteDialog teamId={team.id} me={me} label="Add Members" /></div>}
          <div className="overflow-x-auto rounded-md border">
            <table className="w-full text-sm">
              <thead className="bg-muted/50 font-mono text-[11px] uppercase tracking-wider text-muted-foreground">
                <tr>{["Member", "Email", "Role", "Status", "Joined", "Actions"].map((h) => <th key={h} className="px-3 py-2 text-left font-normal">{h}</th>)}</tr>
              </thead>
              <tbody>
                {members.isLoading && <tr><td colSpan={6} className="px-3 py-6 text-center text-muted-foreground">loading…</td></tr>}
                {members.data?.map((m) => {
                  const self = m.user_id === ws.userId;
                  const r = m.role as TeamRole;
                  return (
                    <tr key={m.id} className="border-t">
                      <td className="px-3 py-2">{m.display_name ?? m.email.split("@")[0]}{self && <span className="ml-1 text-xs text-muted-foreground">(you)</span>}</td>
                      <td className="px-3 py-2 text-muted-foreground">{m.email}</td>
                      <td className="px-3 py-2">
                        {!self && can.changeRole(me, r, "member") ? (
                          <Select value={r} onValueChange={(v) => rpc(supabase.rpc("change_team_member_role", { _member: m.id, _role: v as TeamRole }), "Role updated")}>
                            <SelectTrigger className="h-8 w-28"><SelectValue /></SelectTrigger>
                            <SelectContent>
                              {(["admin", "member", "viewer"] as const).filter((x) => can.changeRole(me, r, x)).map((x) => <SelectItem key={x} value={x}>{x}</SelectItem>)}
                            </SelectContent>
                          </Select>
                        ) : <Badge variant="secondary">{r}</Badge>}
                      </td>
                      <td className="px-3 py-2"><Badge variant="outline">{m.status}</Badge></td>
                      <td className="px-3 py-2 font-mono text-xs">{new Date(m.joined_at).toLocaleDateString()}</td>
                      <td className="space-x-1 px-3 py-2 whitespace-nowrap">
                        {!self && can.remove(me, r) && (
                          <Button size="sm" variant="ghost" onClick={() => confirm({ title: "Remove member?", body: `${m.email} will immediately lose access to this team's projects and shared responses.`, run: () => rpc(supabase.rpc("remove_team_member", { _member: m.id }), "Member removed") })}>Remove</Button>
                        )}
                        {!self && me === "owner" && (
                          <Button size="sm" variant="ghost" onClick={() => confirm({ title: "Transfer ownership?", body: `${m.email} becomes the owner. You will become an admin.`, run: () => rpc(supabase.rpc("transfer_team_ownership", { _team: team.id, _member: m.id }), "Ownership transferred") })}>Make owner</Button>
                        )}
                        {self && me !== "owner" && (
                          <Button size="sm" variant="ghost" onClick={() => confirm({ title: "Leave team?", body: "You will lose access to this team immediately.", run: async () => { await rpc(supabase.rpc("leave_team", { _team: team.id }), "You left the team"); onBack(); } })}>Leave</Button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </TabsContent>

        <TabsContent value="invitations" className="mt-4">
          <InvitationsTab teamId={team.id} me={me} />
        </TabsContent>

        <TabsContent value="projects" className="mt-4">
          <ProjectsTab teamId={team.id} me={me} />
        </TabsContent>

        <TabsContent value="settings" className="mt-4">
          <SettingsTab team={team} onDeleted={onBack} confirm={confirm} />
        </TabsContent>
      </Tabs>
      {node}
    </div>
  );
}

function InviteDialog({ teamId, me, label }: { teamId: string; me: TeamRole; label: string }) {
  const qc = useQueryClient();
  const invite = useServerFn(createInvitation);
  const [open, setOpen] = useState(false);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<"admin" | "member" | "viewer">("member");
  const [link, setLink] = useState<{ link: string; registered: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      const r = await invite({ data: { teamId, email, role, origin: window.location.origin } });
      setLink(r);
      qc.invalidateQueries({ queryKey: ["team-invites", teamId] });
      toast.success("Invitation created");
    } catch (err) { toast.error(errMsg(err)); } finally { setBusy(false); }
  }
  return (
    <>
      <Button onClick={() => { setOpen(true); setLink(null); setEmail(""); }}><Mail className="h-4 w-4" /> {label}</Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader><DialogTitle>Invite a member</DialogTitle></DialogHeader>
          {link ? (
            <div className="space-y-3 text-sm">
              <p>{link.registered ? "This person already has an account." : "This email isn't registered yet — they'll need to sign up with it first."} Share this one-time link (valid 7 days):</p>
              <div className="flex gap-2"><Input readOnly value={link.link} className="font-mono text-xs" /><Button size="icon" variant="outline" onClick={() => { navigator.clipboard.writeText(link.link); toast.success("Copied"); }}><Copy className="h-4 w-4" /></Button></div>
              <p className="text-xs text-muted-foreground">Email delivery isn't set up yet, so the invitation isn't emailed automatically. They can also accept it from their Teams page after signing in with this email.</p>
            </div>
          ) : (
            <form onSubmit={submit} className="space-y-4">
              <div className="space-y-1.5"><Label>Registered email</Label><Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus /></div>
              <div className="space-y-1.5">
                <Label>Role</Label>
                <Select value={role} onValueChange={(v) => setRole(v as typeof role)}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent>{(["admin", "member", "viewer"] as const).filter((r) => can.invite(me, r)).map((r) => <SelectItem key={r} value={r}>{r}</SelectItem>)}</SelectContent>
                </Select>
              </div>
              <DialogFooter><Button type="submit" disabled={busy}>{busy ? "Sending…" : "Send invitation"}</Button></DialogFooter>
            </form>
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}

function InvitationsTab({ teamId, me }: { teamId: string; me: TeamRole }) {
  const invites = useQuery({
    queryKey: ["team-invites", teamId],
    queryFn: async () => (await supabase.from("team_invitations").select("*").eq("team_id", teamId).order("created_at", { ascending: false })).data ?? [],
  });
  if (!can.invite(me, "member")) return <div className="text-sm text-muted-foreground">Only owners and admins can view invitations.</div>;
  return (
    <div>
      <div className="mb-3 flex justify-end"><InviteDialog teamId={teamId} me={me} label="Invite Members" /></div>
      <div className="overflow-x-auto rounded-md border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 font-mono text-[11px] uppercase tracking-wider text-muted-foreground">
            <tr>{["Email", "Role", "Status", "Expires", ""].map((h) => <th key={h} className="px-3 py-2 text-left font-normal">{h}</th>)}</tr>
          </thead>
          <tbody>
            {invites.data?.length === 0 && <tr><td colSpan={5} className="px-3 py-6 text-center text-muted-foreground">No invitations yet.</td></tr>}
            {invites.data?.map((i) => {
              const status = i.status === "pending" && new Date(i.expires_at) < new Date() ? "expired" : i.status;
              return (
                <tr key={i.id} className="border-t">
                  <td className="px-3 py-2">{i.invited_email}</td>
                  <td className="px-3 py-2"><Badge variant="secondary">{i.role}</Badge></td>
                  <td className="px-3 py-2"><Badge variant={status === "accepted" ? "default" : status === "pending" ? "outline" : "destructive"}>{status}</Badge></td>
                  <td className="px-3 py-2 font-mono text-xs">{new Date(i.expires_at).toLocaleDateString()}</td>
                  <td className="px-3 py-2 text-right">
                    {status === "pending" && (
                      <Button size="sm" variant="ghost" onClick={async () => {
                        const { error } = await supabase.rpc("revoke_team_invitation", { _id: i.id });
                        if (error) { toast.error(error.message); return; }
                        toast.success("Invitation revoked"); invites.refetch();
                      }}>Revoke</Button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function ProjectsTab({ teamId, me }: { teamId: string; me: TeamRole }) {
  const [name, setName] = useState("");
  const projects = useQuery({
    queryKey: ["team-projects", teamId],
    queryFn: async () => (await supabase.from("team_projects").select("*").eq("team_id", teamId).order("created_at")).data ?? [],
  });
  const admin = me === "owner" || me === "admin";
  return (
    <div className="space-y-3">
      {admin && (
        <form className="flex max-w-md gap-2" onSubmit={async (e) => {
          e.preventDefault();
          const { error } = await supabase.rpc("create_team_project", { _team: teamId, _name: name, _description: "" });
          if (error) { toast.error(error.message); return; }
          setName(""); toast.success("Project created"); projects.refetch();
        }}>
          <Input placeholder="New project name" value={name} onChange={(e) => setName(e.target.value)} required maxLength={80} />
          <Button type="submit"><Plus className="h-4 w-4" /> Add</Button>
        </form>
      )}
      {projects.data?.map((p) => (
        <div key={p.id} className="flex items-center justify-between rounded-md border bg-card px-4 py-3">
          <div><div className="font-medium">{p.name}</div><div className="font-mono text-xs text-muted-foreground">version {p.version}</div></div>
          {admin && (
            <Button size="sm" variant="outline" onClick={async () => {
              const { error } = await supabase.rpc("bump_project_version", { _project: p.id });
              if (error) { toast.error(error.message); return; }
              toast.success("New version — earlier stored responses won't be reused"); projects.refetch();
            }}>New version</Button>
          )}
        </div>
      ))}
    </div>
  );
}

function SettingsTab({ team, onDeleted, confirm }: { team: MyTeam; onDeleted: () => void; confirm: (s: { title: string; body: string; run: () => Promise<void> }) => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState(team.name);
  const [desc, setDesc] = useState(team.description ?? "");
  if (team.role !== "owner") return <div className="text-sm text-muted-foreground">Only the team owner can change settings or delete the team.</div>;
  return (
    <div className="max-w-lg space-y-6">
      <form className="space-y-3" onSubmit={async (e) => {
        e.preventDefault();
        const { error } = await supabase.rpc("update_team", { _team: team.id, _name: name, _description: desc });
        if (error) { toast.error(error.message); return; }
        toast.success("Saved"); qc.invalidateQueries({ queryKey: ["my-teams"] });
      }}>
        <div className="space-y-1.5"><Label>Team name</Label><Input value={name} onChange={(e) => setName(e.target.value)} required maxLength={80} /></div>
        <div className="space-y-1.5"><Label>Description</Label><Textarea value={desc} onChange={(e) => setDesc(e.target.value)} maxLength={500} /></div>
        <Button type="submit">Save</Button>
      </form>
      <div className="rounded-md border border-destructive/40 p-4">
        <div className="font-medium text-destructive">Delete team</div>
        <p className="mt-1 text-sm text-muted-foreground">Removes the team, its projects and all shared responses.</p>
        <Button className="mt-3" variant="destructive" onClick={() => confirm({ title: "Delete team?", body: "This cannot be undone.", run: async () => {
          const { error } = await supabase.rpc("delete_team", { _team: team.id });
          if (error) return void toast.error(error.message);
          toast.success("Team deleted"); qc.invalidateQueries({ queryKey: ["my-teams"] }); onDeleted();
        } })}>Delete team</Button>
      </div>
    </div>
  );
}
