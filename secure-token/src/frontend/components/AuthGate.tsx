import { FormEvent, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { SparkleIcon } from "./Icons";

export type Account = {
  user_id: string;
  email: string;
  display_name: string;
  account_status: string;
  /** OWNER: the organization owner (sees every project, the only one who creates projects). */
  org_role?: "OWNER" | "MEMBER";
  can_create_project?: boolean;
  totp_enabled: boolean;
};

export type ProjectEntry = {
  project_id: string;
  name: string;
  role: "OWNER" | "ADMIN" | "REVIEWER" | "MEMBER" | "VIEWER";
  dashboard_route: string;
};

export type Session = { account: Account; projects: ProjectEntry[] };

type AuthGateProps = {
  title?: string;
  onAuthenticated: (session: Session) => void;
};

/** Sign-in and invitation-based registration (spec 02: there is no open self-registration). */
export function AuthGate({ title = "Secure Token", onAuthenticated }: AuthGateProps) {
  const params = new URLSearchParams(window.location.search);
  const linkInvitation = params.get("invitation") || "";
  const resetToken = params.get("reset") || "";
  const [mode, setMode] = useState<"login" | "register" | "forgot" | "reset">(resetToken ? "reset" : "login");
  const [needsTotp, setNeedsTotp] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const confirmToken = params.get("confirm-email") || "";
  useEffect(() => {
    if (!confirmToken) return;
    api<{ email: string }>("/api/v1/auth/email-change/confirm", { method: "POST", body: JSON.stringify({ token: confirmToken }) })
      .then((r) => setNotice(`Your email is now ${r.email}. Sign in with it.`))
      .catch((err) => setError(err instanceof Error ? err.message : "This confirmation link is not valid"))
      .finally(() => window.history.replaceState(null, "", window.location.pathname));
  }, [confirmToken]);

  const signIn = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      await api("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({
          email: form.get("email"),
          password: form.get("password"),
          totp: form.get("totp") || null,
        }),
      });
      const invitation = String(form.get("invitation") || "").trim();
      if (invitation) {
        try {
          await api("/api/v1/auth/invitations/accept", { method: "POST", body: JSON.stringify({ token: invitation }) });
        } catch (acceptErr) {
          // Signed in already: report the invitation problem but do not keep the user on the sign-in screen.
          window.alert(`Signed in, but the invitation could not be accepted: ${
            acceptErr instanceof Error ? acceptErr.message : "unknown error"}`);
        }
        window.history.replaceState(null, "", window.location.pathname);
      }
      onAuthenticated(await api<Session>("/api/v1/me"));
    } catch (err) {
      if (err instanceof ApiError && err.code === "MFA_REQUIRED") {
        setNeedsTotp(true);
        setError("Enter the 6-digit code from your authenticator app.");
      } else {
        setError(err instanceof Error ? err.message : "Sign-in failed");
      }
    } finally {
      setBusy(false);
    }
  };

  const register = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      await api("/api/v1/auth/register", {
        method: "POST",
        body: JSON.stringify({
          invitation_token: form.get("invitation"),
          email: form.get("email"),
          display_name: form.get("name"),
          password: form.get("password"),
        }),
      });
      setNotice("Account created. Sign in with the same invitation token to join the project.");
      setMode("login");
    } catch (err) {
      if (err instanceof ApiError && err.code === "ACCOUNT_EXISTS") {
        setNotice("You already have an account. Sign in below: the invitation is accepted automatically.");
        setMode("login");
        return;
      }
      setError(err instanceof Error ? err.message : "Registration failed");
    } finally {
      setBusy(false);
    }
  };

  const forgot = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      await api("/api/v1/auth/password-reset/request", { method: "POST", body: JSON.stringify({ email: form.get("email") }) });
      setNotice("If that account exists, a reset link is on its way. Check your inbox (or the .st_mail folder in development).");
      setMode("login");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not request a reset");
    } finally {
      setBusy(false);
    }
  };

  const reset = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      await api("/api/v1/auth/password-reset/confirm", {
        method: "POST", body: JSON.stringify({ token: resetToken, new_password: form.get("password") }),
      });
      window.history.replaceState(null, "", window.location.pathname);
      setNotice("Password changed. Sign in with your new password.");
      setMode("login");
    } catch (err) {
      setError(err instanceof Error ? err.message : "This reset link is invalid or has expired");
    } finally {
      setBusy(false);
    }
  };

  const subtitle = { login: "Sign in to your workspace", register: "Join a project with your invitation",
    forgot: "Reset your password", reset: "Choose a new password" }[mode];

  return (
    <div className="gemini-shell">
      <div className="gemini-main">
        <main className="copilot-scroll">
          <div className="copilot-container">
            <section className="welcome-hero" aria-label="Sign in">
              <h1 className="welcome-title">{title}</h1>
              <p className="welcome-subtitle">
                {subtitle}
              </p>
              <div className="assistant-row">
                <div className="assistant-avatar">
                  <SparkleIcon size={16} />
                </div>
                <div className="assistant-card">
                  {notice && <div className="status-banner info" role="status"><span>{notice}</span></div>}
                  {error && <div className="status-banner error" role="alert"><span>{error}</span></div>}
                  {mode === "login" ? (
                    <form className="inline-form" onSubmit={signIn}>
                      <input className="field" name="email" type="email" placeholder="Email" autoComplete="username" required />
                      <input className="field" name="password" type="password" placeholder="Password"
                             autoComplete="current-password" required />
                      {needsTotp && (
                        <input className="field" name="totp" inputMode="numeric" placeholder="Authenticator code"
                               autoComplete="one-time-code" />
                      )}
                      <input className="field" name="invitation" placeholder="Invitation token (optional)"
                             autoComplete="off" defaultValue={linkInvitation} />
                      <div className="btn-row">
                        <button type="submit" className="btn-primary" disabled={busy}>
                          {busy ? "Signing in..." : "Sign in"}
                        </button>
                        <button type="button" className="btn-secondary" onClick={() => { setMode("register"); setError(null); }}>
                          I have an invitation
                        </button>
                        <button type="button" className="btn-link" onClick={() => { setMode("forgot"); setError(null); }}>
                          Forgot password?
                        </button>
                      </div>
                    </form>
                  ) : mode === "forgot" ? (
                    <form className="inline-form" onSubmit={forgot}>
                      <input className="field" name="email" type="email" placeholder="Account email" autoComplete="username" required />
                      <div className="btn-row">
                        <button type="submit" className="btn-primary" disabled={busy}>{busy ? "Sending..." : "Send reset link"}</button>
                        <button type="button" className="btn-secondary" onClick={() => setMode("login")}>Back to sign in</button>
                      </div>
                    </form>
                  ) : mode === "reset" ? (
                    <form className="inline-form" onSubmit={reset}>
                      <input className="field" name="password" type="password" placeholder="New password (12+ characters)"
                             autoComplete="new-password" minLength={12} required />
                      <div className="btn-row">
                        <button type="submit" className="btn-primary" disabled={busy}>{busy ? "Saving..." : "Set new password"}</button>
                      </div>
                    </form>
                  ) : (
                    <form className="inline-form" onSubmit={register}>
                      <input className="field" name="invitation" placeholder="Invitation token" autoComplete="off" required
                             defaultValue={linkInvitation} />
                      <input className="field" name="email" type="email" placeholder="Invited email" autoComplete="username" required />
                      <input className="field" name="name" placeholder="Display name" required />
                      <input className="field" name="password" type="password" placeholder="Password (12+ characters)"
                             autoComplete="new-password" minLength={12} required />
                      <div className="btn-row">
                        <button type="submit" className="btn-primary" disabled={busy}>
                          {busy ? "Creating..." : "Create account"}
                        </button>
                        <button type="button" className="btn-secondary" onClick={() => { setMode("login"); setError(null); }}>
                          Back to sign in
                        </button>
                      </div>
                    </form>
                  )}
                  <p className="muted-text">
                    Accounts are invitation-only. Operators create the first account with
                    {" "}<code className="md-inline-code">python -m src.st_app.bootstrap create-user</code>.
                  </p>
                </div>
              </div>
            </section>
          </div>
        </main>
      </div>
    </div>
  );
}
