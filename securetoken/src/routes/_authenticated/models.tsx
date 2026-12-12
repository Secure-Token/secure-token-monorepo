import { createFileRoute } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useServerFn } from "@tanstack/react-start";
import { useState } from "react";
import { toast } from "sonner";
import { Plus, Trash2, Wifi } from "lucide-react";
import { supabase } from "@/integrations/supabase/client";
import { logAdminAction, testModelServer } from "@/lib/console.functions";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { useWorkspace } from "@/lib/workspace";

export const Route = createFileRoute("/_authenticated/models")({
  head: () => ({ meta: [{ title: "Models — Secure-Token" }, { name: "description", content: "Open-source model servers and routing." }, { property: "og:title", content: "Models — Secure-Token" }, { property: "og:description", content: "Open-source model servers and routing." }, { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" }] }),
  component: ModelsPage,
});

function ModelsPage() {
  const ws = useWorkspace();
  const qc = useQueryClient();
  const test = useServerFn(testModelServer);
  const log = useServerFn(logAdminAction);
  const refresh = () => qc.invalidateQueries({ queryKey: ["servers", ws.orgId] });

  const servers = useQuery({
    queryKey: ["servers", ws.orgId],
    queryFn: async () => {
      const { data } = await supabase.from("model_servers").select("*, models(*)").eq("org_id", ws.orgId).order("priority");
      return data ?? [];
    },
  });

  return (
    <div>
      <PageHeader title="Models" sub="Your open-source model servers (Ollama, vLLM, any OpenAI-compatible endpoint). Lower priority number is tried first; others act as fallback.">
        {ws.isAdmin && <AddServer orgId={ws.orgId} onDone={refresh} log={log} />}
      </PageHeader>

      <div className="space-y-4">
        {(servers.data ?? []).map((s) => (
          <div key={s.id} className="rounded-md border bg-card">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
              <div>
                <div className="flex items-center gap-2 font-medium">
                  {s.name}
                  <Badge variant="secondary" className="font-mono text-[10px]">{s.kind}</Badge>
                  <span className="font-mono text-xs text-muted-foreground">priority {s.priority}</span>
                </div>
                <div className="mt-0.5 font-mono text-xs text-muted-foreground">{s.base_url}{s.api_key_secret_name ? ` · auth: ${s.api_key_secret_name}` : ""}</div>
              </div>
              <div className="flex items-center gap-2">
                <Button size="sm" variant="outline" onClick={async () => {
                  const r = await test({ data: { serverId: s.id } });
                  r.ok ? toast.success(`${r.message}${r.models.length ? ` · ${r.models.slice(0, 6).join(", ")}` : ""}`) : toast.error(r.message);
                }}><Wifi className="mr-1 h-3.5 w-3.5" /> Test</Button>
                {ws.isAdmin && (
                  <>
                    <Switch checked={s.enabled} onCheckedChange={async (v) => {
                      await supabase.from("model_servers").update({ enabled: v }).eq("id", s.id);
                      await log({ data: { orgId: ws.orgId, action: "server_toggled", detail: { server: s.name, enabled: v } } });
                      refresh();
                    }} />
                    <Button size="icon" variant="ghost" onClick={async () => {
                      if (!confirm(`Delete ${s.name}?`)) return;
                      await supabase.from("model_servers").delete().eq("id", s.id);
                      await log({ data: { orgId: ws.orgId, action: "server_deleted", detail: { server: s.name } } });
                      refresh();
                    }}><Trash2 className="h-4 w-4" /></Button>
                  </>
                )}
              </div>
            </div>
            <div className="divide-y">
              {s.models.map((m) => (
                <div key={m.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm">
                  <div className="font-mono text-xs">
                    <span className="text-primary">{m.alias}</span> → {m.upstream_model}
                    <span className="ml-3 text-muted-foreground">{m.tags.join(", ")} · ctx {m.context_window}</span>
                  </div>
                  {ws.isAdmin && (
                    <div className="flex items-center gap-2">
                      <Switch checked={m.enabled} onCheckedChange={async (v) => {
                        await supabase.from("models").update({ enabled: v }).eq("id", m.id);
                        await log({ data: { orgId: ws.orgId, action: "model_toggled", detail: { alias: m.alias, enabled: v } } });
                        refresh();
                      }} />
                      <Button size="icon" variant="ghost" onClick={async () => {
                        await supabase.from("models").delete().eq("id", m.id);
                        await log({ data: { orgId: ws.orgId, action: "model_deleted", detail: { alias: m.alias } } });
                        refresh();
                      }}><Trash2 className="h-3.5 w-3.5" /></Button>
                    </div>
                  )}
                </div>
              ))}
              {ws.isAdmin && <AddModel orgId={ws.orgId} serverId={s.id} onDone={refresh} log={log} />}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

type Log = ReturnType<typeof useServerFn<typeof logAdminAction>>;

function AddServer({ orgId, onDone, log }: { orgId: string; onDone: () => void; log: Log }) {
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({ name: "", base_url: "http://", secret: "", priority: "10" });
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (f.secret && !/^MODEL_KEY_[A-Z0-9_]+$/.test(f.secret)) { toast.error("Secret name must look like MODEL_KEY_OPENROUTER"); return; }
    const { error } = await supabase.from("model_servers").insert({ org_id: orgId, name: f.name, base_url: f.base_url.trim(), api_key_secret_name: f.secret || null, priority: Number(f.priority) || 100 });
    if (error) { toast.error(error.message); return; }
    await log({ data: { orgId, action: "server_added", detail: { name: f.name, base_url: f.base_url } } });
    setOpen(false);
    onDone();
  }
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild><Button><Plus className="mr-1 h-4 w-4" /> Add server</Button></DialogTrigger>
      <DialogContent>
        <DialogHeader><DialogTitle>Add model server</DialogTitle></DialogHeader>
        <form onSubmit={submit} className="space-y-4">
          <div className="space-y-1.5"><Label>Name</Label><Input required value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="GPU box (Ollama)" /></div>
          <div className="space-y-1.5">
            <Label>OpenAI-compatible base URL</Label>
            <Input required value={f.base_url} onChange={(e) => setF({ ...f, base_url: e.target.value })} className="font-mono text-xs" />
            <p className="text-xs text-muted-foreground">Ollama: https://your-tunnel/v1 · vLLM: https://host:8000/v1 · OpenRouter free: https://openrouter.ai/api/v1</p>
          </div>
          <div className="space-y-1.5">
            <Label>Auth secret name (optional)</Label>
            <Input value={f.secret} onChange={(e) => setF({ ...f, secret: e.target.value.toUpperCase() })} placeholder="MODEL_KEY_OPENROUTER" className="font-mono text-xs" />
            <p className="text-xs text-muted-foreground">Name of a stored secret, never the key itself.</p>
          </div>
          <div className="space-y-1.5"><Label>Priority</Label><Input type="number" value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value })} /></div>
          <Button className="w-full">Add</Button>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function AddModel({ orgId, serverId, onDone, log }: { orgId: string; serverId: string; onDone: () => void; log: Log }) {
  const [f, setF] = useState({ alias: "", upstream: "", tags: "code", ctx: "32768" });
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const { error } = await supabase.from("models").insert({
      org_id: orgId, server_id: serverId, alias: f.alias.trim(), upstream_model: f.upstream.trim(),
      tags: f.tags.split(",").map((t) => t.trim()).filter(Boolean), context_window: Number(f.ctx) || 8192,
    });
    if (error) { toast.error(error.message); return; }
    await log({ data: { orgId, action: "model_added", detail: { alias: f.alias, upstream: f.upstream } } });
    setF({ alias: "", upstream: "", tags: "code", ctx: "32768" });
    onDone();
  }
  return (
    <form onSubmit={submit} className="grid gap-2 bg-muted/30 px-4 py-3 sm:grid-cols-[1fr_1fr_1fr_100px_auto]">
      <Input required placeholder="alias (qwen-coder)" value={f.alias} onChange={(e) => setF({ ...f, alias: e.target.value })} className="font-mono text-xs" />
      <Input required placeholder="upstream (qwen2.5-coder:32b)" value={f.upstream} onChange={(e) => setF({ ...f, upstream: e.target.value })} className="font-mono text-xs" />
      <Input placeholder="tags: code,chat" value={f.tags} onChange={(e) => setF({ ...f, tags: e.target.value })} className="font-mono text-xs" />
      <Input placeholder="ctx" value={f.ctx} onChange={(e) => setF({ ...f, ctx: e.target.value })} className="font-mono text-xs" />
      <Button size="sm" variant="secondary" type="submit"><Plus className="mr-1 h-3.5 w-3.5" /> Model</Button>
    </form>
  );
}
