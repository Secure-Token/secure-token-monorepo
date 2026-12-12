import { createFileRoute } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { ShieldCheck } from "lucide-react";
import { supabase } from "@/integrations/supabase/client";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { useWorkspace } from "@/lib/workspace";

export const Route = createFileRoute("/_authenticated/audit")({
  head: () => ({ meta: [{ title: "Audit log — Secure-Token" }, { name: "description", content: "Append-only, hash-chained audit log." }, { property: "og:title", content: "Audit log — Secure-Token" }, { property: "og:description", content: "Append-only, hash-chained audit log." }, { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" }] }),
  component: AuditPage,
});

const filters = ["all", "request", "routing", "policy", "auth", "admin"] as const;

function AuditPage() {
  const ws = useWorkspace();
  const [filter, setFilter] = useState<(typeof filters)[number]>("all");
  const log = useQuery({
    queryKey: ["audit", ws.orgId, filter],
    queryFn: async () => {
      let q = supabase.from("audit_log").select("*").eq("org_id", ws.orgId).order("id", { ascending: false }).limit(200);
      if (filter !== "all") q = q.like("event_type", `${filter}.%`);
      return (await q).data ?? [];
    },
    refetchInterval: 5000,
  });

  async function verify() {
    const { data, error } = await supabase.rpc("verify_audit_chain");
    if (error) { toast.error(error.message); return; }
    const r = data?.[0];
    if (r?.first_broken_id) toast.error(`Chain broken at entry #${r.first_broken_id}`);
    else toast.success(`Chain intact · ${r?.checked ?? 0} entries verified`);
  }

  return (
    <div>
      <PageHeader title="Audit log" sub="Append-only. Each entry stores the hash of the previous one, so any edit is detectable.">
        <Button variant="outline" onClick={verify}><ShieldCheck className="mr-1 h-4 w-4" /> Verify chain</Button>
      </PageHeader>
      <div className="mb-4 flex flex-wrap gap-1">
        {filters.map((f) => (
          <Button key={f} size="sm" variant={filter === f ? "default" : "ghost"} onClick={() => setFilter(f)}>{f}</Button>
        ))}
      </div>
      <div className="overflow-x-auto rounded-md border">
        <table className="w-full text-xs">
          <thead className="bg-muted/50 font-mono text-[11px] uppercase tracking-wider text-muted-foreground">
            <tr>{["#", "Time", "Event", "Detail", "Hash"].map((h) => <th key={h} className="px-3 py-2 text-left font-normal">{h}</th>)}</tr>
          </thead>
          <tbody className="font-mono">
            {(log.data ?? []).map((e) => (
              <tr key={e.id} className="border-t align-top">
                <td className="px-3 py-2 text-muted-foreground">{e.id}</td>
                <td className="px-3 py-2 whitespace-nowrap">{new Date(e.created_at).toLocaleString()}</td>
                <td className="px-3 py-2">
                  <Badge variant={e.event_type.startsWith("policy") || e.event_type.endsWith("failed") ? "destructive" : "secondary"}>{e.event_type}</Badge>
                </td>
                <td className="max-w-md px-3 py-2 break-all text-muted-foreground">{JSON.stringify(e.detail)}</td>
                <td className="px-3 py-2 text-muted-foreground" title={e.hash ?? ""}>{e.hash?.slice(0, 10)}…</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
