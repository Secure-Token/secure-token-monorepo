import { useState } from "react";
import { api } from "../api";

type Status = {
  local_model: string;
  providers: { provider: string; configured: boolean; model: string }[];
  work: { task_class: string; models: { model: string; cooling_seconds: number; last_status: string | null }[] }[];
};

/** Settings -> Models: which providers have a key and which model each kind of work would use now. */
export function ModelStatus({ projectId, onNotify }: { projectId: string; onNotify: (m: string, e?: boolean) => void }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [busy, setBusy] = useState(false);
  const check = async () => {
    setBusy(true);
    try { setStatus(await api<Status>(`/api/v1/projects/${projectId}/model-status`)); }
    catch (err) { onNotify(err instanceof Error ? err.message : "Could not check the models", true); }
    finally { setBusy(false); }
  };
  const badge = (s: string | null, cooling: number) => cooling > 0 ? <span className="badge warn">cooling {cooling}s</span>
    : s === "SUCCEEDED" ? <span className="badge ok">worked last time</span>
    : s ? <span className="badge err">{s.toLowerCase()} last time</span> : <span className="badge">not used yet</span>;
  return (
    <div className="drawer-section">
      <h3>Models</h3>
      <p className="field-hint">
        API keys are set in the server's <code>.env</code> file (for example <code>GROQ_API_KEY</code>,
        {" "}<code>OPENROUTER_API_KEY</code>), never here. Restart the server after changing it.
      </p>
      <button type="button" className="btn-secondary" disabled={busy} onClick={() => void check()}>
        {busy ? "Checking..." : "Check models"}
      </button>
      {status && (
        <>
          <p className="muted-text">Local: <code>{status.local_model}</code></p>
          <ul className="file-list">
            {status.providers.map((p) => (
              <li key={p.provider}>{p.provider}: {p.configured ? <span className="badge ok">key set</span>
                : <span className="badge">no key</span>}</li>
            ))}
          </ul>
          <table className="data-table compact" aria-label="Model per kind of work">
            <thead><tr><th>Work</th><th>Models in order</th></tr></thead>
            <tbody>
              {status.work.map((w) => (
                <tr key={w.task_class}>
                  <td>{w.task_class.toLowerCase().replace(/_/g, " ")}</td>
                  <td>{w.models.map((m) => <div key={m.model}><code>{m.model}</code> {badge(m.last_status, m.cooling_seconds)}</div>)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}
