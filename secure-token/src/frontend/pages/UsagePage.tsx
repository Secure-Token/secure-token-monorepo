import { useEffect, useMemo, useState } from "react";
import { useLiveTick } from "../live";
import { api } from "../api";
import { labelFor } from "../rbac";
import { DataTable, EmptyState, PageHeader, Section, StatCard } from "../ui/console";
import { ConsoleProps, KPI_KEYS } from "./context";
import { Metric, formatDate, formatMetric, formatNumber } from "./format";

type Quality = Record<string, Metric | number | Record<string, number>>;
type Bucket = Record<string, number>;
type UsageReport = {
  central?: Bucket;
  local?: Bucket;
  call_status_counts?: Record<string, number>;
  usage_coverage?: { value: number | null; reported_calls: number; all_calls: number; certified: boolean };
  breakdown?: Record<"task" | "stage" | "model" | "agent_run", Record<string, Bucket>>;
  detail?: string;
};
type CallUsage = { status: string; input_tokens: number | null; output_tokens: number | null;
  cached_input_tokens: number | null; estimated_input_tokens: number | null } | null;
type Call = { model_call_id: string; task_id?: string | null; stage: string; status: string; model_key?: string; provider_id?: string;
  model_id?: string; provider?: string; model?: string; attempt_no: number; latency_ms: number | null; started_at: string; usage: CallUsage };
type Dimension = "task" | "stage" | "model";
/** A drill-down: a table row (task, stage, model) or a tile filter (locality, status). */
type OpenKind = Dimension | "locality" | "status";
type Row = { key: string; calls: number; tokens: number };

const sum = (a?: Bucket, b?: Bucket, key = "") => (a?.[key] ?? 0) + (b?.[key] ?? 0);

/** Token usage measured from provider-reported counts. Estimates exist only for calls whose provider reported
 *  nothing (timeouts, failures); they are shown apart and never added to the totals. Every tile drills down. */
export function UsagePage({ role, activeProject, tasks }: ConsoleProps) {
  const [usage, setUsage] = useState<UsageReport | null>(null);
  const [quality, setQuality] = useState<Quality | null>(null);
  const [dimension, setDimension] = useState<Dimension>("task");
  // The open row: a task, a stage or a provider/model. Its calls load beneath the table.
  const [openRow, setOpenRow] = useState<{ dimension: OpenKind; key: string } | null>(null);
  const [openKpi, setOpenKpi] = useState<string | null>(null);
  const [loadedCalls, setLoadedCalls] = useState<{ id: string; calls: Call[] } | null>(null);
  const openId = openRow ? `${openRow.dimension}:${openRow.key}` : null;
  const calls = openId && loadedCalls?.id === openId ? loadedCalls.calls : null;
  const projectId = activeProject?.project_id;
  const tick = useLiveTick();

  useEffect(() => {
    if (!projectId || !role) return;
    let cancelled = false;
    Promise.all([
      api<UsageReport>(`/api/v1/projects/${projectId}/usage`).catch(() => null),
      api<Quality>(`/api/v1/projects/${projectId}/quality`).catch(() => null),
    ]).then(([u, q]) => { if (!cancelled) { setUsage(u); setQuality(q); } });
    return () => { cancelled = true; };
  }, [projectId, role, tick]);

  useEffect(() => {
    if (!openRow || !openId || !projectId) return;
    let cancelled = false;
    const url = openRow.dimension === "task" ? `/api/v1/tasks/${openRow.key}/usage`
      : `/api/v1/projects/${projectId}/model-calls?${openRow.dimension}=${encodeURIComponent(openRow.key)}`;
    api<{ calls: Call[] }>(url)
      .then((r) => { if (!cancelled) setLoadedCalls({ id: openId, calls: r.calls }); })
      .catch(() => { if (!cancelled) setLoadedCalls({ id: openId, calls: [] }); });
    return () => { cancelled = true; };
  }, [openRow, openId, projectId, tick]);
  const toggleTile = (kind: "locality" | "status", key: string) => setOpenRow((current) =>
    current && current.dimension === kind ? null : { dimension: kind, key });
  const toggleRow = (key: string) => setOpenRow((current) =>
    current && current.dimension === dimension && current.key === key ? null : { dimension, key });

  const taskName = useMemo(() => Object.fromEntries(tasks.map((t) => [t.task_id, t.raw_request])), [tasks]);
  const rows: Row[] = useMemo(() => {
    const table = usage?.breakdown?.[dimension] ?? {};
    return Object.entries(table).map(([key, b]) => ({
      key, calls: b.calls ?? 0, tokens: (b.central_tokens ?? 0) + (b.local_tokens ?? 0),
    })).sort((a, b) => b.tokens - a.tokens);
  }, [usage, dimension]);

  if (!activeProject || !role) return <EmptyState title="Select a project you belong to." />;
  const c = usage?.central, l = usage?.local;
  const total = sum(c, l, "total_tokens");
  const coverage = usage?.usage_coverage;
  const unreported = sum(c, l, "unknown_usage_calls");
  const estimated = sum(c, l, "estimated_input_tokens");
  const failed = Object.entries(usage?.call_status_counts ?? {}).filter(([s]) => s !== "SUCCEEDED")
    .reduce((n, [, v]) => n + v, 0);

  return (
    <div className="copilot-container">
      <PageHeader eyebrow={activeProject.name} title={labelFor(role, "usage")}
                  description="Tokens as reported by each model provider (Ollama, Anthropic, OpenAI, Mistral). Nothing here is a rough estimate." />
      {!usage ? <EmptyState title="No usage recorded yet." /> : (
        <>
          <div className="stat-grid" aria-label="Project usage">
            <StatCard label="Total tokens (reported)" value={formatNumber(total)}
                      hint={`${formatNumber(sum(c, l, "input_tokens"))} in / ${formatNumber(sum(c, l, "output_tokens"))} out`}
                      onClick={() => setDimension("task")} active={dimension === "task"} />
            <StatCard label="Central models" value={formatNumber(c?.total_tokens ?? 0)}
                      hint={`${c?.reported_calls ?? 0} of ${c?.calls ?? 0} calls reported`}
                      onClick={() => setDimension("model")} active={dimension === "model"} />
            <StatCard label="Local models" value={formatNumber(l?.total_tokens ?? 0)}
                      hint={`${l?.reported_calls ?? 0} of ${l?.calls ?? 0} calls reported`}
                      onClick={role === "VIEWER" ? undefined : () => toggleTile("locality", "LOCAL")}
                      active={openRow?.dimension === "locality"} />
            <StatCard label="Usage coverage"
                      value={coverage?.value == null ? "n/a" : `${Math.round(coverage.value * 100)}%`}
                      hint={`${coverage?.reported_calls ?? 0}/${coverage?.all_calls ?? 0} calls${coverage?.certified ? " - certified" : ""}`}
                      onClick={() => setDimension("stage")} active={dimension === "stage"} />
            <StatCard label="Failed or timed-out calls" value={formatNumber(failed)}
                      hint={Object.entries(usage.call_status_counts ?? {}).map(([s, n]) => `${s.toLowerCase()} ${n}`).join(" · ")}
                      onClick={role === "VIEWER" ? undefined : () => toggleTile("status", "failed")}
                      active={openRow?.dimension === "status"} />
          </div>
          {unreported > 0 && (
            <p className="usage-note" role="note">
              {unreported} call{unreported === 1 ? "" : "s"} ended without a provider usage report (usually a timeout), so
              {" "}no tokens are counted for them. Their prompt size, about {formatNumber(estimated)} input tokens by a
              {" "}local estimate, is shown here for reference only and is not part of any total.
            </p>
          )}

          {usage.breakdown && (
            <Section title="Where the tokens went" label="Usage breakdown">
              <div className="tab-row" role="tablist" aria-label="Group usage by">
                {(["task", "stage", "model"] as Dimension[]).map((d) => (
                  <button key={d} type="button" role="tab" aria-selected={dimension === d}
                          className={dimension === d ? "active" : undefined}
                          onClick={() => { setDimension(d); setOpenRow(null); }}>
                    By {d}
                  </button>
                ))}
              </div>
              <DataTable<Row> rows={rows} rowKey={(r) => r.key} label={`Usage by ${dimension}`}
                              empty="No reported usage in this group yet."
                              onRowClick={role === "VIEWER" ? undefined : (r) => toggleRow(r.key)}
                              columns={[
                                { key: "name", header: dimension === "task" ? "Task" : dimension === "stage" ? "Stage" : "Model",
                                  primary: true,
                                  render: (r) => dimension === "task" ? (taskName[r.key] ?? r.key.slice(0, 8)) : r.key },
                                { key: "calls", header: "Calls", render: (r) => formatNumber(r.calls) },
                                { key: "tokens", header: "Tokens", render: (r) => formatNumber(r.tokens) },
                                { key: "share", header: "Share", render: (r) => total ? `${Math.round((r.tokens / total) * 100)}%` : "—" },
                              ]} />
              {role !== "VIEWER" && <p className="muted-text">Select a row to see every model call behind it.</p>}
            </Section>
          )}

          {openRow && (
            <Section title={`Model calls - ${openRow.dimension === "task" ? (taskName[openRow.key] ?? openRow.key.slice(0, 8))
                     : openRow.dimension === "locality" ? "local models" : openRow.dimension === "status" ? "failed or timed out" : openRow.key}`}
                     label="Model calls"
                     actions={<button type="button" className="btn-secondary" onClick={() => setOpenRow(null)}>Close</button>}>
              {calls === null ? <p className="muted-text">Loading calls...</p> : (
                <DataTable<Call> rows={calls} rowKey={(r) => r.model_call_id} label="Calls" empty="No calls here."
                                 columns={[
                                   { key: "when", header: "Started", render: (r) => formatDate(r.started_at) },
                                   { key: "stage", header: "Stage", primary: true, render: (r) => r.stage },
                                   ...(openRow.dimension === "task" ? [] : [{ key: "task", header: "Task",
                                     render: (r: Call) => r.task_id ? (taskName[r.task_id] ?? r.task_id.slice(0, 8)).slice(0, 60) : "—" }]),
                                   { key: "model", header: "Model", render: (r) => `${r.provider ?? ""}/${r.model ?? ""}` },
                                   { key: "status", header: "Status", render: (r) => <span className={`badge ${r.status === "SUCCEEDED" ? "ok" : "err"}`}>{r.status}</span> },
                                   { key: "in", header: "Input", render: (r) => formatNumber(r.usage?.input_tokens) },
                                   { key: "out", header: "Output", render: (r) => formatNumber(r.usage?.output_tokens) },
                                   { key: "lat", header: "Latency", render: (r) => r.latency_ms == null ? "—" : `${(r.latency_ms / 1000).toFixed(1)} s` },
                                 ]} />
              )}
            </Section>
          )}
        </>
      )}
      {role !== "MEMBER" && quality && (
        <Section title="Quality & delivery KPIs" label="Project KPIs">
          <div className="stat-grid">
            {KPI_KEYS.map((key) => (
              <StatCard key={key} label={key.replace(/_/g, " ")} value={formatMetric(quality[key] as Metric | undefined)}
                        onClick={() => setOpenKpi(openKpi === key ? null : key)} active={openKpi === key} />
            ))}
          </div>
          {openKpi && (() => {
            const metric = quality[openKpi] as Metric | undefined;
            return (
              <div className="kpi-detail" role="region" aria-label={`How ${openKpi} is measured`}>
                <strong>{openKpi.replace(/_/g, " ")}</strong>
                <p className="muted-text">{metric?.formula || "Measured from recorded task outcomes."}</p>
                <p>{metric ? `${formatNumber(metric.numerator)} / ${formatNumber(metric.denominator)}` : "No data yet"}
                  {metric?.denominator === 0 ? " - nothing has reached this step yet, so the value is n/a rather than 0." : ""}</p>
              </div>
            );
          })()}
        </Section>
      )}
    </div>
  );
}
