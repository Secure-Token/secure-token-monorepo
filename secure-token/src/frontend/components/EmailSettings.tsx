import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";

type EmailStatus = { mode: "smtp" | "outbox"; host: string | null; sender: string; problems: string[] };

/** Account email: change it (confirmed from the new inbox) and see whether real delivery is set up. */
export function EmailSettings({ email, onNotify }: { email: string | null; onNotify: (t: string, e?: boolean) => void }) {
  const [status, setStatus] = useState<EmailStatus | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { api<EmailStatus>("/api/v1/email-status").then(setStatus).catch(() => setStatus(null)); }, []);
  const undeliverable = !!email && /\.(local|test|example|invalid)$|@localhost$/i.test(email);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const target = event.currentTarget;
    const form = new FormData(target);
    setBusy(true);
    try {
      const result = await api<{ delivery: string }>("/api/v1/me/email", {
        method: "POST", body: JSON.stringify({ new_email: form.get("new_email"), password: form.get("password") }),
      });
      target.reset();
      onNotify(result.delivery === "SENT" ? "Check the new inbox and open the confirmation link."
        : result.delivery === "OUTBOX" ? "Email is not delivered on this server: the confirmation link was written to the mail outbox (.st_mail)."
        : "The confirmation email could not be sent. See the email settings below.", result.delivery === "FAILED");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Changing the email failed", true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <details className="email-settings">
      <summary className="muted-text">Change email{undeliverable ? " (this address cannot receive mail)" : ""}</summary>
      <form className="inline-form" onSubmit={(e) => void submit(e)}>
        <label className="field-label">New email
          <input className="field" name="new_email" type="email" placeholder="you@company.com" required autoComplete="email" />
          <span className="field-hint">We send a link to this address; the change happens when you open it.</span></label>
        <label className="field-label">Current password
          <input className="field" name="password" type="password" required autoComplete="current-password" /></label>
        <button type="submit" className="btn-secondary" disabled={busy}>Send confirmation</button>
      </form>
      {status && (
        <div className="field-hint" aria-label="Email delivery">
          {status.mode === "outbox"
            ? "Email delivery: off. Messages go to the .st_mail outbox. Set SMTP_HOST, SMTP_USERNAME and SMTP_PASSWORD in .env to send real mail."
            : `Email delivery: ${status.host}, from ${status.sender}.`}
          {status.problems.map((p) => <p key={p} className="error-text">{p}</p>)}
        </div>
      )}
    </details>
  );
}
