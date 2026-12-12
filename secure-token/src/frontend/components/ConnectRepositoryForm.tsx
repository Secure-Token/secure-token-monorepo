import { FormEvent, useState } from "react";
import { api } from "../api";
import { repositorySourcePayload } from "../repositorySource";

type Props = {
  userId: string;
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
};

/** Register a project and connect its repository. The creator becomes the project OWNER (server-side). */
export function ConnectRepositoryForm({ userId, onRefresh, onNotify }: Props) {
  const [registering, setRegistering] = useState(false);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    setRegistering(true);
    try {
      const repositorySource = String(form.get("repository") || "").trim();
      const name = String(form.get("name") || "").trim();
      if (repositorySource) {
        await api("/api/projects", {
          method: "POST",
          body: JSON.stringify({
            owner_user_id: userId,
            name,
            ...repositorySourcePayload(repositorySource),
            is_authorized: form.get("authorized") === "on",
          }),
        });
      } else {
        // No repository yet: the server gives the project its own empty workspace.
        await api("/api/v1/projects", { method: "POST", body: JSON.stringify({ name }) });
      }
      onNotify(`Project "${name}" created. You are its owner.`);
      formElement.reset();
      await onRefresh();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Project registration failed", true);
    } finally {
      setRegistering(false);
    }
  };

  return (
    <div className="drawer-section">
      <h3>Create a project</h3>
      <form className="inline-form" onSubmit={submit}>
        <input className="field" name="name" placeholder="Project name" aria-label="Project name" required />
        <input className="field" name="repository" placeholder="Local repository path or public HTTPS Git URL"
               aria-label="Repository" autoComplete="off" />
        <p className="muted-text">Leave the repository empty to start with an empty workspace. Public GitHub, GitLab, and Bitbucket links are checked out for analysis. Private repositories must be available as a local checkout.</p>
        <label className="checkbox-row">
          <input name="authorized" type="checkbox" defaultChecked />
          <span>Authorize workspace access</span>
        </label>
        <button type="submit" className="btn-primary" disabled={registering}>
          {registering ? "Creating..." : "Create project"}
        </button>
      </form>
    </div>
  );
}
