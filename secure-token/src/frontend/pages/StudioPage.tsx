import { FormEvent, useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { capabilities } from "../rbac";
import { DataTable, EmptyState, PageHeader, Section } from "../ui/console";
import { formatDate } from "./format";
import { ConsoleProps } from "./context";

type Design = {
  artifact_id: string; kind: string; mime_type: string; byte_size: number; task_id: string | null;
  created_at: string; brief: string | null; format: string | null; fallback_reason: string | null;
};
type Template = {
  template_id: string; name: string; description: string | null; task_count: number; use_count: number;
  created_at: string; tasks: { task_key: string; role: string; title: string }[];
};

const KINDS = ["DIAGRAM", "ICON", "LOGO", "ILLUSTRATION", "MOCKUP", "CHART"];

/** Generated designs (sanitized SVG; PNG only when asked and an image provider is configured) and plan templates
 *  saved from successful plans. Creating needs createTask rights; everyone in the project can look. */
export function StudioPage({ role, activeProject, activeTask, onNotify }: ConsoleProps) {
  const [designs, setDesigns] = useState<Design[]>([]);
  const [templates, setTemplates] = useState<Template[]>([]);
  const [draft, setDraft] = useState({ kind: "DIAGRAM", brief: "", raster: false, palette: "" });
  const [busy, setBusy] = useState(false);
  const projectId = activeProject?.project_id;
  const canCreate = capabilities(role).createTask;

  const load = useCallback(async () => {
    if (!projectId) return;
    try {
      const [d, t] = await Promise.all([api<Design[]>(`/api/v1/projects/${projectId}/designs`),
                                        api<Template[]>(`/api/v1/projects/${projectId}/templates`)]);
      setDesigns(d);
      setTemplates(t);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to load the studio", true);
    }
  }, [projectId, onNotify]);
  useEffect(() => {
    const handle = window.setTimeout(() => void load(), 0);
    return () => window.clearTimeout(handle);
  }, [load]);

  const generate = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    const palette = draft.palette.split(/[\s,]+/).filter(Boolean);
    try {
      const made = await api<{ fallback_reason: string | null }>(`/api/v1/projects/${projectId}/designs`, {
        method: "POST", body: JSON.stringify({ kind: draft.kind, brief: draft.brief, raster: draft.raster,
                                               task_id: activeTask?.task_id ?? null,
                                               palette: palette.length ? palette : null }) });
      onNotify(made.fallback_reason ? "Generated as SVG (no image provider configured)" : "Design generated");
      setDraft({ ...draft, brief: "" });
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to generate", true);
    } finally {
      setBusy(false);
    }
  };

  const applyTemplate = async (template: Template) => {
    if (!activeTask) return;
    try {
      await api(`/api/v1/tasks/${activeTask.task_id}/plans/from-template`, {
        method: "POST", body: JSON.stringify({ template_id: template.template_id }) });
      onNotify(`Plan created from "${template.name}" — review and activate it on the task`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to use the template", true);
    }
  };

  if (!activeProject) return <EmptyState title="Select a project to open the studio." />;
  const contentUrl = (d: Design) => `/api/v1/projects/${projectId}/designs/${d.artifact_id}/content`;
  return (
    <div className="copilot-container">
      <PageHeader eyebrow={activeProject.name} title="Studio"
                  description="Diagrams, icons, mockups and charts generated as safe SVG, and plan templates that skip planning." />
      {canCreate && (
        <Section title="Generate a design">
          <form className="form-grid" onSubmit={(e) => void generate(e)}>
            <label>Kind
              <select value={draft.kind} onChange={(e) => setDraft({ ...draft, kind: e.target.value })}>
                {KINDS.map((k) => <option key={k} value={k}>{k.toLowerCase()}</option>)}
              </select>
            </label>
            <label>Brief
              <textarea required minLength={5} rows={3} value={draft.brief}
                        placeholder="e.g. Sequence of the login flow: browser -> API -> session store"
                        onChange={(e) => setDraft({ ...draft, brief: e.target.value })} />
            </label>
            <label>Palette (optional hex colours)
              <input value={draft.palette} placeholder="#1f6feb #ffffff"
                     onChange={(e) => setDraft({ ...draft, palette: e.target.value })} />
            </label>
            <label className="checkbox">
              <input type="checkbox" checked={draft.raster}
                     onChange={(e) => setDraft({ ...draft, raster: e.target.checked })} /> Raster image (PNG) if available
            </label>
            <div className="btn-row"><button type="submit" className="btn-primary" disabled={busy}>
              {busy ? "Generating…" : "Generate"}</button></div>
          </form>
        </Section>
      )}
      <Section title="Designs" badge={designs.length}>
        {designs.length === 0 ? <p className="muted">No designs yet.</p> : (
          <div className="design-grid">
            {designs.map((d) => (
              <figure key={d.artifact_id} className="design-card">
                <a href={contentUrl(d)} target="_blank" rel="noreferrer">
                  <img src={contentUrl(d)} alt={d.brief ?? d.kind} loading="lazy" />
                </a>
                <figcaption>{d.kind.toLowerCase()} · {d.format}{d.fallback_reason ? " (fallback)" : ""} · {formatDate(d.created_at)}
                  <br /><span className="muted">{(d.brief ?? "").slice(0, 120)}</span></figcaption>
              </figure>
            ))}
          </div>
        )}
      </Section>
      <Section title="Plan templates" badge={templates.length}>
        <DataTable label="Templates" rows={templates} rowKey={(t) => t.template_id} empty="Save a successful plan as a template from its task."
                   columns={[
                     { key: "name", header: "Template", primary: true, render: (t) => t.name },
                     { key: "steps", header: "Steps", render: (t) => t.tasks.map((s) => s.task_key).join(" → ") },
                     { key: "used", header: "Used", render: (t) => t.use_count },
                     { key: "when", header: "Saved", render: (t) => formatDate(t.created_at) },
                     { key: "use", header: "", render: (t) => canCreate && activeTask
                         ? <button type="button" className="btn-secondary" onClick={() => void applyTemplate(t)}>Plan this task</button>
                         : null },
                   ]} />
      </Section>
    </div>
  );
}
