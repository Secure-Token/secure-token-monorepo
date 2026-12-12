import { FormEvent, useEffect, useState } from "react";
import { api, setReauthHandler, type StepUpReason } from "../api";
import { CloseIcon } from "./Icons";
import { MfaEnrollment } from "./MfaEnrollment";

/** Step-up prompt for privileged actions (role changes, agents, grants): re-enter the password (and the
 *  authenticator code when MFA is on). The pending action is retried once by api() after success. */
export function ReauthDialog({ totpEnabled }: { totpEnabled: boolean }) {
  const [pending, setPending] = useState<((ok: boolean) => void) | null>(null);
  const [reason, setReason] = useState<StepUpReason>("REAUTH");
  const [justEnrolled, setJustEnrolled] = useState(false);
  const enrolled = totpEnabled || justEnrolled;
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setReauthHandler((why) => new Promise<boolean>((resolve) => { setReason(why); setPending(() => resolve); }));
    return () => setReauthHandler(null);
  }, []);

  if (!pending) return null;

  const finish = (ok: boolean) => {
    pending(ok);
    setPending(null);
    setError(null);
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    try {
      await api("/api/v1/auth/reauthenticate", {
        method: "POST",
        body: JSON.stringify({ password: form.get("password"), totp: form.get("totp") || null }),
      });
      finish(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Re-authentication failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="drawer-backdrop" role="dialog" aria-modal="true" aria-label="Confirm it's you">
      <div className="drawer-panel">
        <div className="drawer-header">
          <h2><span>{reason === "MFA" ? "Set up two-factor sign-in" : "Confirm it\u2019s you"}</span></h2>
          <button type="button" className="icon-btn" onClick={() => finish(false)} aria-label="Cancel re-authentication">
            <CloseIcon />
          </button>
        </div>
        <div className="drawer-body">
          {reason === "MFA" ? (
          <div className="drawer-section">
            <p className="muted-text">
              Changing roles, invitations and agent grants requires two-factor sign-in (TOTP): a 6-digit code from an
              authenticator app such as Google Authenticator, Microsoft Authenticator or 1Password. Set it up once and
              the action continues.
            </p>
            <MfaEnrollment onNotify={(m, e) => setError(e ? m : null)}
                           onEnabled={async () => { setJustEnrolled(true); finish(true); }} />
            {error && <p className="muted-text" role="alert">{error}</p>}
          </div>
          ) : (
          <div className="drawer-section">
            <p className="muted-text">This action changes access. Re-enter your password to continue (valid for 5 minutes).</p>
            <form className="inline-form" onSubmit={submit}>
              <input className="field" name="password" type="password" placeholder="Current password"
                     aria-label="Current password" autoComplete="current-password" required />
              {enrolled && (
                <input className="field" name="totp" inputMode="numeric" placeholder="Authenticator code"
                       aria-label="Authenticator code" autoComplete="one-time-code" required />
              )}
              {error && <p className="muted-text" role="alert">{error}</p>}
              <div className="btn-row">
                <button type="submit" className="btn-primary" disabled={busy}>{busy ? "Checking…" : "Confirm"}</button>
                <button type="button" className="btn-secondary" onClick={() => finish(false)}>Cancel</button>
              </div>
            </form>
          </div>
          )}
        </div>
      </div>
    </div>
  );
}
