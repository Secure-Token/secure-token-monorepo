import { createFileRoute } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useServerFn } from "@tanstack/react-start";
import { useState } from "react";
import { toast } from "sonner";
import { Copy, Plus } from "lucide-react";
import { supabase } from "@/integrations/supabase/client";
import { createApiKey, revokeApiKey } from "@/lib/console.functions";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { useWorkspace } from "@/lib/workspace";

export const Route = createFileRoute("/_authenticated/keys")({
  head: () => ({ meta: [{ title: "API keys — Secure-Token" }, { name: "description", content: "Virtual per-developer API keys." }, { property: "og:title", content: "API keys — Secure-Token" }, { property: "og:description", content: "Virtual per-developer API keys." }, { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" }] }),
  component: KeysPage,
});

function KeysPage() {
  const ws = useWorkspace();
  const qc = useQueryClient();
  const create = useServerFn(createApiKey);
  const revoke = useServerFn(revokeApiKey);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [rpm, setRpm] = useState("");
  const [newKey, setNewKey] = useState<string | null>(null);

  const keys = useQuery({
    queryKey: ["keys", ws.orgId],
    queryFn: async () => (await supabase.from("api_keys").select("*").eq("org_id", ws.orgId).order("created_at", { ascending: false })).data ?? [],
  });

  async function onCreate(e: React.FormEvent) {
    e.preventDefault();
    try {
      const r = await create({ data: { orgId: ws.orgId, name, rpmLimit: rpm ? Number(rpm) : null } });
      setNewKey(r.key);
      setName("");
      setRpm("");
      qc.invalidateQueries({ queryKey: ["keys", ws.orgId] });
    } catch (err) {
      toast.error((err as Error).message);
    }
  }

  return (
    <div>
      <PageHeader title="API keys" sub="Virtual keys for IDEs, CLIs and CI. The real model-server credentials never leave the gateway.">
        <Dialog open={open} onOpenChange={(o) => { setOpen(o); if (!o) setNewKey(null); }}>
          <DialogTrigger asChild>
            <Button><Plus className="mr-1 h-4 w-4" /> New key</Button>
          </DialogTrigger>
          <DialogContent>
            <DialogHeader><DialogTitle>{newKey ? "Copy your key now" : "Create API key"}</DialogTitle></DialogHeader>
            {newKey ? (
              <div className="space-y-3">
                <p className="text-sm text-muted-foreground">This is the only time the full key is shown.</p>
                <div className="flex gap-2">
                  <Input readOnly value={newKey} className="font-mono text-xs" />
                  <Button size="icon" variant="outline" onClick={() => { navigator.clipboard.writeText(newKey); toast.success("Copied"); }}>
                    <Copy className="h-4 w-4" />
                  </Button>
                </div>
              </div>
            ) : (
              <form onSubmit={onCreate} className="space-y-4">
                <div className="space-y-1.5">
                  <Label>Name</Label>
                  <Input required value={name} onChange={(e) => setName(e.target.value)} placeholder="vscode-laptop" />
                </div>
                <div className="space-y-1.5">
                  <Label>Requests / minute (optional)</Label>
                  <Input type="number" min={1} value={rpm} onChange={(e) => setRpm(e.target.value)} placeholder="Uses your user limit" />
                </div>
                <Button className="w-full">Create</Button>
              </form>
            )}
          </DialogContent>
        </Dialog>
      </PageHeader>

      <div className="overflow-x-auto rounded-md border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 font-mono text-[11px] uppercase tracking-wider text-muted-foreground">
            <tr>{["Name", "Key", "RPM", "Created", "Last used", "Status", ""].map((h) => <th key={h} className="px-3 py-2 text-left font-normal">{h}</th>)}</tr>
          </thead>
          <tbody>
            {(keys.data ?? []).length === 0 && (
              <tr><td colSpan={7} className="px-3 py-10 text-center text-muted-foreground">No keys yet.</td></tr>
            )}
            {(keys.data ?? []).map((k) => (
              <tr key={k.id} className="border-t">
                <td className="px-3 py-2">{k.name}</td>
                <td className="px-3 py-2 font-mono text-xs">{k.prefix}…</td>
                <td className="px-3 py-2 font-mono text-xs">{k.rpm_limit ?? "default"}</td>
                <td className="px-3 py-2 text-xs">{new Date(k.created_at).toLocaleDateString()}</td>
                <td className="px-3 py-2 text-xs">{k.last_used_at ? new Date(k.last_used_at).toLocaleString() : "never"}</td>
                <td className="px-3 py-2">{k.revoked_at ? <Badge variant="destructive">revoked</Badge> : <Badge>active</Badge>}</td>
                <td className="px-3 py-2 text-right">
                  {!k.revoked_at && (
                    <Button size="sm" variant="ghost" onClick={async () => {
                      try { await revoke({ data: { id: k.id } }); qc.invalidateQueries({ queryKey: ["keys", ws.orgId] }); toast.success("Key revoked"); }
                      catch (err) { toast.error((err as Error).message); }
                    }}>Revoke</Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
