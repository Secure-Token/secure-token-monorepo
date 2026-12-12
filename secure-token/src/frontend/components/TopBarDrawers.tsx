import { ActiveDrawer, RoutingDecision } from "../types";
import { Session } from "./AuthGate";
import { CloseIcon, SettingsIcon } from "./Icons";
import { EmailSettings } from "./EmailSettings";
import { MfaEnrollment } from "./MfaEnrollment";
import { ModelStatus } from "./ModelStatus";

type TopBarDrawersProps = {
  drawer: ActiveDrawer;
  onClose: () => void;
  session: Session;
  routingPolicy: "fixed" | "cost_transfer";
  executionClass: "CENTRAL" | "LOCAL";
  onChangeRoutingConfig: (policy: "fixed" | "cost_transfer", executionClass: "CENTRAL" | "LOCAL") => void;
  onDecideRoute: (policy: "fixed" | "cost_transfer", executionClass: "CENTRAL" | "LOCAL") => Promise<RoutingDecision | null>;
  onSignOut: () => Promise<void>;
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
  projectId?: string | null;
};

export function TopBarDrawers({
  drawer,
  onClose,
  session,
  routingPolicy,
  executionClass,
  onChangeRoutingConfig,
  onDecideRoute,
  onSignOut,
  onRefresh,
  onNotify,
  projectId,
}: TopBarDrawersProps) {
  if (drawer === "none") return null;

  return (
    <div className="drawer-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <div className="drawer-panel" onClick={(event) => event.stopPropagation()}>
        <div className="drawer-header">
          <h2>
            <SettingsIcon />
            <span>Settings</span>
          </h2>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close panel">
            <CloseIcon />
          </button>
        </div>

        <div className="drawer-body">
          <>
              <div className="drawer-section">
                <div className="card-header">
                  <h3>Account</h3>
                  {session.account.totp_enabled ? <span className="badge ok">MFA on</span> : <span className="badge warn">MFA off</span>}
                </div>
                <p className="muted-text">{session.account.display_name} · {session.account.email}</p>
                <EmailSettings email={session.account.email} onNotify={onNotify} />
                {!session.account.totp_enabled && (
                  <>
                    <p className="muted-text">Owners and admins need two-factor authentication to change roles, agents and grants.</p>
                    <MfaEnrollment onEnabled={onRefresh} onNotify={onNotify} />
                  </>
                )}
                <div className="btn-row">
                  <button type="button" className="btn-secondary" onClick={() => void onSignOut()}>Sign out</button>
                </div>
              </div>

              <div className="drawer-section">
                <h3>How models are chosen</h3>
                <p className="field-hint">
                  <strong>fixed</strong>: each kind of work uses its best-ranked free model, falling back to the next.
                  {" "}<strong>cost_transfer</strong>: prefers the cheapest model that meets the quality bar.
                  {" "}<strong>LOCAL</strong> keeps everything on this machine (Ollama); <strong>CENTRAL</strong> allows cloud models.
                </p>
                <div className="field-row">
                  <select className="field" aria-label="Routing policy" value={routingPolicy}
                          onChange={(event) => onChangeRoutingConfig(event.target.value as "fixed" | "cost_transfer", executionClass)}>
                    <option value="fixed">fixed</option>
                    <option value="cost_transfer">cost_transfer</option>
                  </select>
                  <select className="field" aria-label="Execution class" value={executionClass}
                          onChange={(event) => onChangeRoutingConfig(routingPolicy, event.target.value as "CENTRAL" | "LOCAL")}>
                    <option value="CENTRAL">CENTRAL</option>
                    <option value="LOCAL">LOCAL</option>
                  </select>
                </div>
                <button type="button" className="btn-secondary"
                        onClick={() => void onDecideRoute(routingPolicy, executionClass).then((d) => onNotify(
                          d ? `Next request would use ${d.provider_id} / ${d.model_id}` : "No model passes the routing rules right now", !d))}>
                  Show which model would be used
                </button>
              </div>

              {projectId && <ModelStatus projectId={projectId} onNotify={onNotify} />}
          </>
        </div>
      </div>
    </div>
  );
}
