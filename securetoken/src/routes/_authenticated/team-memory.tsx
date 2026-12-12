import { createFileRoute, Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useServerFn } from "@tanstack/react-start";
import { useState } from "react";
import { toast } from "sonner";
import { MessageSquare, Terminal, Save } from "lucide-react";
import { supabase } from "@/integrations/supabase/client";
import { useActiveTeam, useMyTeams } from "@/lib/active-team";
import { can } from "@/lib/memory/resolve";
import { saveExecutionRecord } from "@/lib/team-memory.functions";
import { PageHeader, Stat } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

export const Route = createFileRoute("/_authenticated/team-memory")({
  head: () => ({ meta: [
    { title: "Team Memory — Secure-Token" },
    { name: "description", content: "Shared open-source model conversations and execution records for your team." },
    { property: "og:title", content: "Team Memory — Secure-Token" },
    { property: "og:description", content: "Team-scoped conversation history, reusable answers and execution records." },
    { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" },
  ] }), component: TeamMemoryPage,
});

function TeamMemoryPage() {
  const teams = useMyTeams();
  const { team, select } = useActiveTeam(teams.data);
  const queryClient = useQueryClient();
  const saveExecution = useServerFn(saveExecutionRecord);
  const [project, setProject] = useState("");
  const [conversation, setConversation] = useState("none");
  const [command, setCommand] = useState("");
  const [output, setOutput] = useState("");
  const [exitCode, setExitCode] = useState("0");
  const [busy, setBusy] = useState(false);
  const data = useQuery({
    queryKey: ["team-session-memory", team?.id], enabled: !!team,
    queryFn: async () => {
      if (!team) return { projects: [], conversations: [], turns: [], executions: [] };
      const results = await Promise.all([
        supabase.from("team_projects").select("id,name").eq("team_id", team.id).order("created_at"),
        supabase.from("team_conversations").select("*").eq("team_id", team.id).order("updated_at", { ascending: false }).limit(50),
        supabase.from("team_conversation_turns").select("*").eq("team_id", team.id).order("created_at", { ascending: false }).limit(100),
        supabase.from("team_execution_records").select("*").eq("team_id", team.id).order("created_at", { ascending: false }).limit(50),
      ]);
      for (const result of results) if (result.error) throw result.error;
      return { projects: results[0].data ?? [], conversations: results[1].data ?? [], turns: results[2].data ?? [], executions: results[3].data ?? [] };
    },
  });
  const projects = data.data?.projects ?? [];
  const selectedProject = projects.some((p) => p.id === project) ? project : projects[0]?.id ?? "";
  const conversations = data.data?.conversations ?? [];
  const turns = data.data?.turns ?? [];
  const executions = data.data?.executions ?? [];

  if (teams.isLoading) return <p className="text-sm text-muted-foreground">Loading teams…</p>;
  if (!team) return <div><PageHeader title="Team Memory" /><Link to="/teams" className="text-primary underline">Create or join a team</Link></div>;
  return <div>
    <PageHeader title="Team Memory">
      <Select value={team.id} onValueChange={(id) => { select(id); setProject(""); setConversation("none"); }}>
        <SelectTrigger className="w-full sm:w-56"><SelectValue /></SelectTrigger>
        <SelectContent>{teams.data?.map((t) => <SelectItem key={t.id} value={t.id}>{t.name} · {t.role}</SelectItem>)}</SelectContent>
      </Select>
    </PageHeader>
    <div className="grid gap-3 sm:grid-cols-3">
      <Stat label="Recent conversations" value={String(conversations.length)} />
      <Stat label="Reused turns (recent)" value={String(turns.filter((t) => t.source === "memory").length)} />
      <Stat label="Recent execution records" value={String(executions.length)} />
    </div>
    {data.isError && <p role="alert" className="mt-4 text-sm text-destructive">Could not load team records. <Button variant="link" onClick={() => data.refetch()}>Retry</Button></p>}
    <Tabs defaultValue="conversations" className="mt-6">
      <TabsList><TabsTrigger value="conversations"><MessageSquare className="mr-2 h-4 w-4" />Conversations</TabsTrigger><TabsTrigger value="execution"><Terminal className="mr-2 h-4 w-4" />Execution</TabsTrigger></TabsList>
      <TabsContent value="conversations" className="mt-5 space-y-3">
        <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground"><span>Team ID <code className="break-all text-foreground">{team.id}</code></span><Link to="/response-memory" className="text-primary underline">Response Memory</Link></div>
        {projects.map((p) => <p key={p.id} className="text-xs text-muted-foreground">{p.name} · <code className="break-all text-foreground">{p.id}</code></p>)}
        {data.isLoading && <p className="text-sm text-muted-foreground">Loading conversations…</p>}
        {!data.isLoading && conversations.length === 0 && <p className="border-y py-8 text-sm text-muted-foreground">No saved conversations.</p>}
        {conversations.map((c) => <details key={c.id} className="rounded-md border bg-card p-4">
          <summary className="cursor-pointer break-all text-sm"><span className="font-mono">{c.session_id}</span><span className="ml-3 text-xs text-muted-foreground">{projects.find((p) => p.id === c.project_id)?.name} · {new Date(c.updated_at).toLocaleString()}</span></summary>
          <div className="mt-4 space-y-4">{turns.filter((t) => t.conversation_id === c.id).reverse().map((t) => <div key={t.id} className="border-t pt-3">
            <div className="mb-3 flex flex-wrap gap-2"><Badge variant={t.source === "memory" ? "default" : "secondary"}>{t.source === "memory" ? "Reused" : "Generated"}</Badge><Badge variant="outline">{t.model_alias}</Badge><span className="text-xs text-muted-foreground">{new Date(t.created_at).toLocaleString()}</span></div>
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words font-mono text-xs text-muted-foreground">{JSON.stringify(t.messages, null, 2)}</pre>
            <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">{JSON.stringify(t.response, null, 2)}</pre>
          </div>)}</div>
        </details>)}
      </TabsContent>
      <TabsContent value="execution" className="mt-5 space-y-5">
        {can.submit(team.role) && <form className="space-y-3 border-y py-5" onSubmit={async (event) => {
          event.preventDefault();
          if (!selectedProject) return;
          const code = Number(exitCode);
          if (!Number.isInteger(code)) { toast.error("Enter a whole-number exit code"); return; }
          setBusy(true);
          try {
            await saveExecution({ data: { teamId: team.id, projectId: selectedProject, conversationId: conversation === "none" ? null : conversation, command, output, exitCode: code } });
            setCommand(""); setOutput(""); toast.success("Execution record saved");
            await queryClient.invalidateQueries({ queryKey: ["team-session-memory", team.id] });
          } catch (error) { toast.error(error instanceof Error ? error.message : "Could not save execution"); } finally { setBusy(false); }
        }}>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-xs">Project<Select value={selectedProject} onValueChange={(id) => { setProject(id); setConversation("none"); }}><SelectTrigger><SelectValue placeholder="Select project" /></SelectTrigger><SelectContent>{projects.map((p) => <SelectItem key={p.id} value={p.id}>{p.name}</SelectItem>)}</SelectContent></Select></label>
            <label className="space-y-1 text-xs">Conversation<Select value={conversation} onValueChange={setConversation}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="none">Unlinked</SelectItem>{conversations.filter((c) => c.project_id === selectedProject).map((c) => <SelectItem key={c.id} value={c.id}>{c.session_id}</SelectItem>)}</SelectContent></Select></label>
          </div>
          <label className="block space-y-1 text-xs">Command<Input value={command} onChange={(e) => setCommand(e.target.value)} required maxLength={4000} placeholder="bun test" /></label>
          <label className="block space-y-1 text-xs">Output<Textarea value={output} onChange={(e) => setOutput(e.target.value)} rows={5} maxLength={200000} /></label>
          <div className="flex items-end gap-3"><label className="space-y-1 text-xs">Exit code<Input className="w-24" type="number" step="1" required value={exitCode} onChange={(e) => setExitCode(e.target.value)} /></label><Button disabled={busy || !selectedProject} type="submit"><Save />{busy ? "Saving…" : "Save record"}</Button></div>
        </form>}
        {executions.length === 0 && <p className="text-sm text-muted-foreground">No execution records.</p>}
        {executions.map((record) => <details key={record.id} className="rounded-md border bg-card p-4"><summary className="flex cursor-pointer flex-wrap items-center gap-2 text-sm"><code className="min-w-0 break-all">{record.command}</code><Badge variant={record.exit_code === 0 ? "secondary" : "destructive"}>exit {record.exit_code}</Badge><span className="text-xs text-muted-foreground">{new Date(record.created_at).toLocaleString()}</span></summary><pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">{record.output}</pre></details>)}
      </TabsContent>
    </Tabs>
  </div>;
}