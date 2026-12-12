import { createFileRoute, Link } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { useServerFn } from "@tanstack/react-start";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { supabase } from "@/integrations/supabase/client";
import { submitRequirement } from "@/lib/teams.functions";
import { useActiveTeam, useMyTeams } from "@/lib/active-team";
import { can } from "@/lib/memory/resolve";
import { fmt } from "@/lib/workspace";
import { PageHeader, Stat } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

export const Route = createFileRoute("/_authenticated/response-memory")({
  head: () => ({ meta: [{ title: "Response Memory — Secure-Token" }, { name: "description", content: "Team-shared, validated model responses reused without extra model calls." }, { property: "og:title", content: "Response Memory — Secure-Token" }, { property: "og:description", content: "Team-shared, validated model responses reused without extra model calls." }, { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" }] }),
  component: MemoryPage,
});

function MemoryPage() {
  const teams = useMyTeams();
  const { team, select } = useActiveTeam(teams.data);
  const submit = useServerFn(submitRequirement);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [req, setReq] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Awaited<ReturnType<typeof submitRequirement>> | null>(null);

  const projects = useQuery({
    enabled: !!team,
    queryKey: ["team-projects", team?.id],
    queryFn: async () => (await supabase.from("team_projects").select("id, name, version").eq("team_id", team!.id).order("created_at")).data ?? [],
  });
  useEffect(() => { setProjectId(projects.data?.[0]?.id ?? null); setResult(null); }, [projects.data]);

  const memory = useQuery({
    enabled: !!team,
    queryKey: ["memory", team?.id],
    queryFn: async () => (await supabase.from("response_memory").select("*").eq("team_id", team!.id).order("created_at", { ascending: false }).limit(50)).data ?? [],
  });
  const events = useQuery({
    enabled: !!team,
    queryKey: ["memory-events", team?.id],
    queryFn: async () => (await supabase.from("response_events").select("kind, llm_called").eq("team_id", team!.id).limit(1000)).data ?? [],
  });
  const claims = useQuery({
    enabled: !!team,
    queryKey: ["memory-claims", team?.id],
    queryFn: async () => (await supabase.from("response_claims").select("*").eq("team_id", team!.id).order("created_at", { ascending: false })).data ?? [],
  });
  const refetch = () => { memory.refetch(); events.refetch(); claims.refetch(); };

  if (teams.isLoading) return <div className="font-mono text-sm text-muted-foreground">loading…</div>;
  if (!team) return (
    <div>
      <PageHeader title="Response Memory" />
      <div className="rounded-md border border-dashed p-10 text-center text-sm text-muted-foreground">Join or <Link to="/teams" className="text-primary underline">create a team</Link> to share responses.</div>
    </div>
  );

  const hits = events.data?.filter((e) => e.kind === "hit").length ?? 0;
  const calls = events.data?.filter((e) => e.llm_called).length ?? 0;

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!projectId) return;
    setBusy(true);
    setResult(null);
    try {
      const r = await submit({ data: { teamId: team!.id, projectId, requirement: req } });
      setResult(r);
      toast.success(r.source === "memory" ? "Reused a stored team response — no model call" : "New response generated and stored");
      refetch();
    } catch (err) { toast.error(err instanceof Error ? err.message : "Failed"); } finally { setBusy(false); }
  }

  return (
    <div>
      <PageHeader title="Response Memory" sub="Validated answers are shared within a team and reused without calling the model again.">
        <Select value={team.id} onValueChange={select}>
          <SelectTrigger className="w-56"><SelectValue /></SelectTrigger>
          <SelectContent>{teams.data!.map((t) => <SelectItem key={t.id} value={t.id}>{t.name} · {t.role}</SelectItem>)}</SelectContent>
        </Select>
      </PageHeader>

      <div className="grid gap-3 sm:grid-cols-3">
        <Stat label="Stored responses" value={fmt(memory.data?.length)} />
        <Stat label="Reuses (no model call)" value={fmt(hits)} />
        <Stat label="Model calls" value={fmt(calls)} />
      </div>

      {can.submit(team.role) ? (
        <form onSubmit={onSubmit} className="mt-6 space-y-3 rounded-md border bg-card p-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[11px] uppercase tracking-wider text-muted-foreground">Project</span>
            <Select value={projectId ?? ""} onValueChange={(v) => { setProjectId(v); setResult(null); }}>
              <SelectTrigger className="h-8 w-48"><SelectValue placeholder="Choose project" /></SelectTrigger>
              <SelectContent>{projects.data?.map((p) => <SelectItem key={p.id} value={p.id}>{p.name} · v{p.version}</SelectItem>)}</SelectContent>
            </Select>
          </div>
          <Textarea rows={4} placeholder="Describe the requirement…" value={req} onChange={(e) => setReq(e.target.value)} required maxLength={20000} />
          <Button type="submit" disabled={busy || !projectId}>{busy ? "Working…" : "Submit requirement"}</Button>
          {result && (
            <div className="rounded-md border p-3 text-sm">
              <div className="mb-2 flex gap-2">
                <Badge variant={result.source === "memory" ? "default" : "secondary"}>{result.source === "memory" ? "reused from team memory" : "generated"}</Badge>
                <Badge variant="outline">model calls: {result.llmCalls}</Badge>
              </div>
              <pre className="whitespace-pre-wrap font-mono text-xs">{result.response}</pre>
            </div>
          )}
        </form>
      ) : (
        <div className="mt-6 text-sm text-muted-foreground">Viewers can read shared responses but can't submit requirements.</div>
      )}

      <h2 className="mt-8 mb-3 text-sm font-medium">Stored responses</h2>
      <div className="space-y-2">
        {memory.data?.length === 0 && <div className="rounded-md border border-dashed p-6 text-center text-sm text-muted-foreground">Nothing stored yet for this team.</div>}
        {memory.data?.map((m) => {
          const expired = new Date(m.expires_at) < new Date();
          return (
            <details key={m.id} className="rounded-md border bg-card p-3">
              <summary className="flex cursor-pointer flex-wrap items-center gap-2 text-sm">
                <span className="max-w-md truncate">{m.requirement}</span>
                <Badge variant="outline">v{m.project_version}</Badge>
                <Badge variant="outline">reused {m.hit_count}×</Badge>
                {m.failure_confirmed && <Badge variant="destructive">failure confirmed</Badge>}
                {expired && <Badge variant="secondary">expired</Badge>}
              </summary>
              <pre className="mt-2 whitespace-pre-wrap font-mono text-xs text-muted-foreground">{m.response}</pre>
              {can.submit(team.role) && !m.failure_confirmed && (
                <Button size="sm" variant="ghost" className="mt-2" onClick={async () => {
                  const reason = window.prompt("What is wrong with this response?");
                  if (!reason) return;
                  const { error } = await supabase.rpc("submit_response_claim", { _memory: m.id, _reason: reason });
                  if (error) { toast.error(error.message); return; }
                  toast.success("Claim submitted"); refetch();
                }}>Report failure</Button>
              )}
            </details>
          );
        })}
      </div>

      {(claims.data?.length ?? 0) > 0 && (
        <>
          <h2 className="mt-8 mb-3 text-sm font-medium">Claims</h2>
          <div className="space-y-2">
            {claims.data!.map((c) => (
              <div key={c.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm">
                <span>{c.reason}</span>
                <div className="flex items-center gap-2">
                  <Badge variant={c.status === "confirmed" ? "destructive" : "outline"}>{c.status}</Badge>
                  {c.status === "pending" && can.decideClaims(team.role) && (
                    <>
                      <Button size="sm" variant="outline" onClick={async () => { const { error } = await supabase.rpc("decide_response_claim", { _claim: c.id, _confirm: true }); if (error) toast.error(error.message); refetch(); }}>Confirm</Button>
                      <Button size="sm" variant="ghost" onClick={async () => { const { error } = await supabase.rpc("decide_response_claim", { _claim: c.id, _confirm: false }); if (error) toast.error(error.message); refetch(); }}>Reject</Button>
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
