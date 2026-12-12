import { FormEvent, useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { capabilities, Role } from "../rbac";
import { DataTable, Section } from "../ui/console";
import { formatDate } from "../pages/format";
import { Combobox } from "./Combobox";

type Member = {
  display_name: string;
  role: Role;
  membership_id?: string;
  user_id?: string;
  email?: string;
  joined_at?: string;
  row_version?: number;
};
type Candidate = { user_id: string; display_name: string; email: string };
type Invitation = { invitation_id: string; email: string; role: string; status: string; expires_at: string };

type TeamPanelProps = {
  projectId: string;
  role: Role;
  currentUserId: string;
  onNotify: (msg: string, isError?: boolean) => void;
};

/** Project members and invitations (spec 02). The server enforces every rule shown here. */
export function TeamPanel({ projectId, role, currentUserId, onNotify }: TeamPanelProps) {
  const can = capabilities(role);
  const [members, setMembers] = useState<Member[]>([]);
  const [invitations, setInvitations] = useState<Invitation[]>([]);
  const [issuedToken, setIssuedToken] = useState<{ token: string; link: string; delivery: string } | null>(null);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [picked, setPicked] = useState("");
  const [newOwner, setNewOwner] = useState("");
  const [loadError, setLoadError] = useState<string | null>(null);
  // Admins can neither grant ADMIN nor change another admin (identity.change_role).
  const assignable: Role[] = can.inviteAdmin ? ["ADMIN", "REVIEWER", "MEMBER", "VIEWER"] : ["REVIEWER", "MEMBER", "VIEWER"];

  const load = useCallback(async () => {
    if (!can.viewMembers) return;
    try {
      setMembers(await api<Member[]>(`/api/v1/projects/${projectId}/members`));
      setInvitations(can.manageTeam ? await api<Invitation[]>(`/api/v1/projects/${projectId}/invitations`) : []);
      if (can.manageTeam) {
        const found = await api<{ people: Candidate[] }>(`/api/v1/projects/${projectId}/member-candidates?limit=200`);
        setCandidates(found.people);
      }
      setLoadError(null);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Unable to load team";
      setLoadError(msg);
      onNotify(msg, true);
    }
  }, [projectId, can.viewMembers, can.manageTeam, onNotify]);

  useEffect(() => {
    const timer = window.setTimeout(() => void load(), 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  const run = async (action: () => Promise<unknown>, success: string | null, failure: string) => {
    try {
      await action();
      if (success) onNotify(success);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : failure, true);
    }
  };

  const addExisting = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const person = candidates.find((c) => c.user_id === picked);
    if (!person) return;
    const role = new FormData(event.currentTarget).get("role");
    await run(() => api(`/api/v1/projects/${projectId}/members`, {
      method: "POST", body: JSON.stringify({ email: person.email, role }) }),
      `${person.display_name} added as ${role}.`, "Could not add the member");
    setPicked("");
  };

  const invite = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    await run(async () => {
      const created = await api<{ result: string; token?: string; link?: string; delivery?: string }>(
        `/api/v1/projects/${projectId}/members`,
        { method: "POST", body: JSON.stringify({ email: form.get("email"), role: form.get("role") }) },
      );
      formElement.reset();
      if (created.result === "ADDED") {
        setIssuedToken(null);
        onNotify(`${form.get("email")} already had an account and was added to the project.`);
      } else {
        setIssuedToken({ token: created.token ?? "", link: created.link ?? "", delivery: created.delivery ?? "" });
      }
    }, null, "Invitation failed");
  };

  const transfer = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const membershipId = newOwner;
    if (!membershipId) return;
    await run(() => api(`/api/v1/projects/${projectId}/ownership-transfer`, {
      method: "POST", body: JSON.stringify({ membership_id: membershipId }),
    }), "Ownership transferred. Your role is now ADMIN.", "Ownership transfer failed");
    setNewOwner("");
  };

  const editable = (member: Member) => can.manageTeam && !!member.membership_id && member.role !== "OWNER"
    && member.user_id !== currentUserId && (can.inviteAdmin || member.role !== "ADMIN");

  if (!can.viewMembers) {
    return (
      <Section title="Team">
        <p className="muted-text">Viewers cannot see the member list.</p>
      </Section>
    );
  }

  return (
    <>
      <Section title="Members" badge={members.length} label="Project members">
        <DataTable label="Members" rows={members} rowKey={(m) => m.membership_id ?? m.display_name}
                   empty="No members yet."
                   columns={[
                     { key: "name", header: "Name", primary: true, render: (m) => m.display_name },
                     ...(can.manageTeam ? [
                       { key: "email", header: "Email", render: (m: Member) => m.email ?? "—" },
                       { key: "joined", header: "Joined", render: (m: Member) => formatDate(m.joined_at) },
                     ] : []),
                     { key: "role", header: "Role", render: (m) => editable(m) ? (
                       <select className="field" aria-label={`Role for ${m.display_name}`} value={m.role}
                               onChange={(event) => void run(() => api(`/api/v1/projects/${projectId}/members/${m.membership_id}`, {
                                 method: "PATCH", body: JSON.stringify({ role: event.target.value, row_version: m.row_version }),
                               }), `${m.display_name} is now ${event.target.value}`, "Role change failed")}>
                         {assignable.map((r) => <option key={r} value={r}>{r}</option>)}
                       </select>
                     ) : <span className="badge">{m.role}</span> },
                     ...(can.manageTeam ? [{
                       key: "actions", header: "", render: (m: Member) => editable(m) ? (
                         <button type="button" className="btn-danger"
                                 onClick={() => void run(() => api(`/api/v1/projects/${projectId}/members/${m.membership_id}`,
                                   { method: "DELETE" }), `${m.display_name} removed`, "Removal failed")}>Remove</button>
                       ) : null,
                     }] : []),
                   ]} />
      </Section>

      {can.manageTeam && (
        <>
        <Section title="Add a member" badge={candidates.length}>
          <p className="muted-text">Pick someone who already has an account in your organization. They join at once.</p>
          <form className="inline-form" onSubmit={addExisting}>
            <div className="field-row">
              <Combobox label="Person to add" placeholder="Click to see everyone, or type a name or email"
                        value={picked} onChange={setPicked}
                        emptyText={loadError ? `Could not load people: ${loadError}`
                          : "Everyone with an account is already a member. Invite someone new below."}
                        options={candidates.map((c) => ({ value: c.user_id, label: c.display_name, detail: c.email }))} />
              <select className="field" name="role" aria-label="Role for the new member" defaultValue="MEMBER">
                {assignable.map((r) => <option key={r} value={r}>{r}</option>)}
              </select>
              <button type="submit" className="btn-primary" disabled={!picked}>Add</button>
            </div>
          </form>
        </Section>
        <Section title="Invite someone new" badge={invitations.filter((i) => i.status === "PENDING").length}>
          <p className="muted-text">For people without an account: they get an email link to sign up and join.</p>
          <form className="inline-form" onSubmit={invite}>
            <div className="field-row">
              <input className="field" name="email" type="email" placeholder="Email address" aria-label="Invitee email" required />
              <select className="field" name="role" aria-label="Invitation role" defaultValue="MEMBER">
                {assignable.map((r) => <option key={r} value={r}>{r}</option>)}
              </select>
              <button type="submit" className="btn-primary">Send invitation</button>
            </div>
          </form>
          {issuedToken && (
            <>
              <p className="muted-text">
                {issuedToken.delivery === "SENT" ? "Invitation email sent. "
                  : issuedToken.delivery === "OUTBOX" ? "SMTP is not configured: the email was written to the .st_mail folder. "
                  : "The email could not be sent. "}
                Share this link securely if needed. It is shown once and expires in 48 hours.
              </p>
              <pre className="code-block">{issuedToken.link || issuedToken.token}</pre>
            </>
          )}
          <DataTable label="Pending invitations" rows={invitations.filter((i) => i.status === "PENDING")}
                     rowKey={(i) => i.invitation_id} empty="No pending invitations."
                     columns={[
                       { key: "email", header: "Email", primary: true, render: (i) => i.email },
                       { key: "role", header: "Role", render: (i) => <span className="badge">{i.role}</span> },
                       { key: "expires", header: "Expires", render: (i) => formatDate(i.expires_at) },
                       { key: "actions", header: "", render: (i) => (
                         <div className="btn-row">
                         <button type="button" className="btn-secondary"
                                 onClick={() => void run(async () => {
                                   const sent = await api<{ token: string; link: string; delivery: string }>(
                                     `/api/v1/projects/${projectId}/invitations/${i.invitation_id}/resend`, { method: "POST" });
                                   setIssuedToken(sent);
                                 }, "Invitation re-sent", "Resend failed")}>Resend</button>
                         <button type="button" className="btn-secondary"
                                 onClick={() => void run(() => api(`/api/v1/projects/${projectId}/invitations/${i.invitation_id}/revoke`,
                                   { method: "POST" }), "Invitation revoked", "Revoke failed")}>Revoke</button>
                         </div>
                       ) },
                     ]} />
        </Section>
        </>
      )}

      {can.transferOwnership && (
        <Section title="Transfer ownership">
          <p className="muted-text">Hand the project to another member. You become an admin; this needs a recent sign-in.</p>
          <form className="inline-form" onSubmit={transfer}>
            <div className="field-row">
              <Combobox label="New owner" placeholder="Click to see members, or type a name"
                        value={newOwner} onChange={setNewOwner}
                        emptyText="No other members yet. Add someone above first."
                        options={members.filter((m) => m.membership_id && m.user_id !== currentUserId).map((m) => ({
                          value: m.membership_id as string, label: m.display_name,
                          detail: `${m.role}${m.email ? ` · ${m.email}` : ""}` }))} />
              <button type="submit" className="btn-danger" disabled={!newOwner}>Transfer</button>
            </div>
          </form>
        </Section>
      )}
    </>
  );
}
