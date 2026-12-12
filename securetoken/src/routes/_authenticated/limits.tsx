import { createFileRoute } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useServerFn } from "@tanstack/react-start";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { supabase } from "@/integrations/supabase/client";
import { logAdminAction } from "@/lib/console.functions";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useWorkspace } from "@/lib/workspace";

export const Route = createFileRoute("/_authenticated/limits")({
  head: () => ({ meta: [{ title: "Limits — Secure-Token" }, { name: "description", content: "Rate limits and daily token budgets." }, { property: "og:title", content: "Limits — Secure-Token" }, { property: "og:description", content: "Rate limits and daily token budgets." }, { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" }] }),
  component: LimitsPage,
});

const fields = [
  { key: "rpm_limit", label: "Organization requests / minute" },
  { key: "user_rpm_limit", label: "Per-developer requests / minute" },
  { key: "daily_token_budget", label: "Organization daily token budget" },
  { key: "user_daily_token_budget", label: "Per-developer daily token budget" },
] as const;

type K = (typeof fields)[number]["key"];

function LimitsPage() {
  const ws = useWorkspace();
  const qc = useQueryClient();
  const log = useServerFn(logAdminAction);
  const org = useQuery({
    queryKey: ["org", ws.orgId],
    queryFn: async () => (await supabase.from("organizations").select("*").eq("id", ws.orgId).single()).data,
  });
  const [vals, setVals] = useState<Record<K, string>>({ rpm_limit: "", user_rpm_limit: "", daily_token_budget: "", user_daily_token_budget: "" });
  useEffect(() => {
    if (org.data) setVals({
      rpm_limit: String(org.data.rpm_limit), user_rpm_limit: String(org.data.user_rpm_limit),
      daily_token_budget: String(org.data.daily_token_budget), user_daily_token_budget: String(org.data.user_daily_token_budget),
    });
  }, [org.data]);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    const patch = Object.fromEntries(fields.map((f) => [f.key, Math.max(1, Number(vals[f.key]) || 1)])) as Record<K, number>;
    const { error } = await supabase.from("organizations").update(patch).eq("id", ws.orgId);
    if (error) { toast.error(error.message); return; }
    await log({ data: { orgId: ws.orgId, action: "limits_updated", detail: patch } });
    toast.success("Limits saved");
    qc.invalidateQueries({ queryKey: ["org", ws.orgId] });
  }

  return (
    <div>
      <PageHeader title="Limits" sub="Stops runaway agent loops before they burn tokens. Exceeded requests get a 429 and are written to the audit log." />
      <form onSubmit={save} className="max-w-xl space-y-5 rounded-md border bg-card p-6">
        {fields.map((f) => (
          <div key={f.key} className="space-y-1.5">
            <Label>{f.label}</Label>
            <Input type="number" min={1} disabled={!ws.isAdmin} value={vals[f.key]} onChange={(e) => setVals({ ...vals, [f.key]: e.target.value })} className="font-mono" />
          </div>
        ))}
        {ws.isAdmin ? <Button>Save limits</Button> : <p className="text-sm text-muted-foreground">Only admins can change limits.</p>}
        <p className="text-xs text-muted-foreground">Individual API keys can also have their own requests/minute cap. Each developer's wallet starts at 1,000,000 units; an empty wallet blocks requests.</p>
      </form>
    </div>
  );
}
