import QRCode from "qrcode";
import { FormEvent, useEffect, useState } from "react";
import { api } from "../api";

type Enrollment = { secret: string; provisioning_uri: string };

/** Enroll an authenticator app (spec 02). Required before any privileged action (roles, agents, grants). The secret
 *  is shown once for entry into the app and is never stored by the browser. */
export function MfaEnrollment({ onEnabled, onNotify }: { onEnabled: () => Promise<void>; onNotify: (m: string, e?: boolean) => void }) {
  const [enrollment, setEnrollment] = useState<Enrollment | null>(null);
  const [busy, setBusy] = useState(false);
  const [qrImage, setQrImage] = useState<{ uri: string; data: string } | null>(null);
  const qr = enrollment && qrImage?.uri === enrollment.provisioning_uri ? qrImage.data : null;

  useEffect(() => {
    if (!enrollment) return;
    const uri = enrollment.provisioning_uri;
    QRCode.toDataURL(uri, { margin: 1, width: 180 }).then((data) => setQrImage({ uri, data })).catch(() => undefined);
  }, [enrollment]);

  const start = async () => {
    setBusy(true);
    try {
      setEnrollment(await api<Enrollment>("/api/v1/auth/totp/enroll", { method: "POST" }));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Could not start MFA enrollment", true);
    } finally {
      setBusy(false);
    }
  };

  const confirm = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const code = String(new FormData(event.currentTarget).get("code") || "").trim();
    setBusy(true);
    try {
      await api("/api/v1/auth/totp/confirm", { method: "POST", body: JSON.stringify({ code }) });
      setEnrollment(null);
      onNotify("Two-factor authentication enabled");
      await onEnabled();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Code not accepted", true);
    } finally {
      setBusy(false);
    }
  };

  if (!enrollment) {
    return (
      <div className="btn-row">
        <button type="button" className="btn-primary" disabled={busy} onClick={() => void start()}>
          Enable two-factor authentication
        </button>
      </div>
    );
  }
  return (
    <form className="inline-form" onSubmit={confirm} aria-label="Confirm two-factor authentication">
      <p className="muted-text">Scan this code with your authenticator app (or type the key below), then enter the 6-digit code it shows.</p>
      {qr && <img className="mfa-qr" src={qr} alt="Authenticator QR code" width={180} height={180} />}
      <pre className="code-block" aria-label="Authenticator setup key">{enrollment.secret}</pre>
      <div className="btn-row">
        <button type="button" className="btn-secondary btn-small"
                onClick={() => void navigator.clipboard?.writeText(enrollment.secret)}>Copy setup key</button>
        <a className="btn-secondary btn-small" href={enrollment.provisioning_uri}>Open in authenticator app</a>
      </div>
      <p className="field-hint">
        "Open in authenticator app" works on a phone with an authenticator installed. On a computer, scan the QR code
        with your phone, or type the setup key into the app (account: your email, time-based).
      </p>
      <input className="field" name="code" inputMode="numeric" placeholder="6-digit code" aria-label="6-digit code"
             autoComplete="one-time-code" required />
      <button type="submit" className="btn-primary" disabled={busy}>Confirm</button>
    </form>
  );
}
