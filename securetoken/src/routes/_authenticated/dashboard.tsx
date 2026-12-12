import { createFileRoute } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { Bar, BarChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { supabase } from "@/integrations/supabase/client";
import { PageHeader, Stat } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { fmt, useWorkspace } from "@/lib/workspace";

export const Route = createFileRoute("/_authenticated/dashboard")({
  head: () => ({ meta: [{ title: "Live usage — Secure-Token" }, { name: "description", content: "Real-time token usage per request and session." }, { property: "og:title", content: "Live usage — Secure-Token" }, { property: "og:description", content: "Real-time token usage per request and session." }, { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" }] }),
  component: Dashboard,
});

function Dashboard() {
  const ws = useWorkspace();
  const qc = useQueryClient();
  const today = new Date().toISOString().slice(0, 10);

  const requests = useQuery({
    queryKey: ["requests", ws.orgId],
    queryFn: async () => {
      const { data, error } = await supabase.from("requests").select("*").eq("org_id", ws.orgId).order("created_at", { ascending: false }).limit(50);
      if (error) throw error;
      return data;
    },
  });
  const wallet = useQuery({
    queryKey: ["wallet", ws.orgId],
    queryFn: async () => (await supabase.from("wallets").select("balance").eq("org_id", ws.orgId).eq("user_id", ws.userId).maybeSingle()).data,
  });
  const usage = useQuery({
    queryKey: ["usage", ws.orgId],
    queryFn: async () => {
      const since = new Date(Date.now() - 13 * 864e5).toISOString().slice(0, 10);
      const { data } = await supabase.from("daily_usage").select("day, tokens, requests").eq("org_id", ws.orgId).gte("day", since);
      const map = new Map<string, { day: string; tokens: number; requests: number }>();
      for (let i = 13; i >= 0; i--) {
        const d = new Date(Date.now() - i * 864e5).toISOString().slice(0, 10);
        map.set(d, { day: d.slice(5), tokens: 0, requests: 0 });
      }
      for (const r of data ?? []) {
        const m = map.get(r.day);
        if (m) {
          m.tokens += Number(r.tokens);
          m.requests += r.requests;
        }
      }
      return [...map.values()];
    },
  });

  useEffect(() => {
    const ch = supabase
      .channel("requests-live")
      .on("postgres_changes", { event: "*", schema: "public", table: "requests", filter: `org_id=eq.${ws.orgId}` }, () => {
        qc.invalidateQueries({ queryKey: ["requests", ws.orgId] });
        qc.invalidateQueries({ queryKey: ["wallet", ws.orgId] });
        qc.invalidateQueries({ queryKey: ["usage", ws.orgId] });
      })
      .subscribe();
    return () => {
      supabase.removeChannel(ch);
    };
  }, [ws.orgId, qc]);

  const todayRow = usage.data?.find((d) => d.day === today.slice(5));
  const rows = requests.data ?? [];
  const sessions = new Set(rows.map((r) => r.session_id)).size;

  return (
    <div>
      <PageHeader title="Live usage" sub="Every request through the gateway, metered in real time." />
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="Wallet balance" value={fmt(wallet.data?.balance)} hint="Secure-Token units" />
        <Stat label="Tokens today" value={fmt(todayRow?.tokens)} />
        <Stat label="Requests today" value={fmt(todayRow?.requests)} />
        <Stat label="Sessions (last 50)" value={sessions} />
      </div>

      <div className="mt-6 rounded-md border bg-card p-4">
        <div className="mb-3 font-mono text-[11px] uppercase tracking-wider text-muted-foreground">Tokens · last 14 days</div>
        <div className="h-48">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={usage.data ?? []}>
              <XAxis dataKey="day" stroke="var(--color-muted-foreground)" fontSize={11} tickLine={false} axisLine={false} />
              <YAxis stroke="var(--color-muted-foreground)" fontSize={11} tickLine={false} axisLine={false} width={50} />
              <Tooltip cursor={{ fill: "var(--color-accent)" }} contentStyle={{ background: "var(--color-popover)", border: "1px solid var(--color-border)", fontSize: 12 }} />
              <Bar dataKey="tokens" fill="var(--color-chart-1)" radius={[2, 2, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>

      <div className="mt-6 overflow-x-auto rounded-md border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 font-mono text-[11px] uppercase tracking-wider text-muted-foreground">
            <tr>
              {["Time", "Status", "Endpoint", "Model", "Session", "In", "Out", "Latency"].map((h) => (
                <th key={h} className="px-3 py-2 text-left font-normal">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody className="font-mono text-xs">
            {rows.length === 0 && (
              <tr>
                <td colSpan={8} className="px-3 py-10 text-center text-muted-foreground">
                  No requests yet. Create an API key and follow IDE setup to send your first request.
                </td>
              </tr>
            )}
            {rows.map((r) => (
              <tr key={r.id} className="border-t">
                <td className="px-3 py-2 whitespace-nowrap">{new Date(r.created_at).toLocaleTimeString()}</td>
                <td className="px-3 py-2">
                  <Badge variant={r.status === "completed" ? "default" : r.status === "pending" ? "secondary" : "destructive"}>{r.status}</Badge>
                </td>
                <td className="px-3 py-2">{r.endpoint}{r.stream ? " · stream" : ""}</td>
                <td className="px-3 py-2">{r.model_alias ?? r.requested_model ?? "—"}</td>
                <td className="max-w-[140px] truncate px-3 py-2 text-muted-foreground" title={r.session_id}>{r.session_id}</td>
                <td className="px-3 py-2">{fmt(r.input_tokens)}</td>
                <td className="px-3 py-2">{fmt(r.output_tokens)}{r.usage_estimated ? <span className="text-warning" title="Estimated"> ~</span> : null}</td>
                <td className="px-3 py-2">{r.latency_ms != null ? `${r.latency_ms} ms` : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
