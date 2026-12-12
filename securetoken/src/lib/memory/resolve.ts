// Pure response-memory orchestration. No I/O here: storage, permissions and the
// LLM are injected so the flow can be unit-tested with mocks.

export type TeamRole = "owner" | "admin" | "member" | "viewer";

export const ROLE_RANK: Record<TeamRole, number> = { owner: 4, admin: 3, member: 2, viewer: 1 };

/** Mirrors the SQL rules; the database is the enforcement point, this drives the UI. */
export const can = {
  invite: (me: TeamRole | null, role: TeamRole) =>
    !!me && ROLE_RANK[me] >= 3 && role !== "owner" && (role !== "admin" || me === "owner"),
  changeRole: (me: TeamRole | null, target: TeamRole, to: TeamRole) =>
    !!me && ROLE_RANK[me] >= 3 && target !== "owner" && to !== "owner" && (me === "owner" || (target !== "admin" && to !== "admin")),
  remove: (me: TeamRole | null, target: TeamRole) =>
    !!me && ROLE_RANK[me] >= 3 && target !== "owner" && (me === "owner" || target !== "admin"),
  submit: (me: TeamRole | null) => !!me && ROLE_RANK[me] >= 2,
  decideClaims: (me: TeamRole | null) => !!me && ROLE_RANK[me] >= 3,
  ownerOnly: (me: TeamRole | null) => me === "owner",
};

export function normalizeRequirement(s: string) {
  return s.normalize("NFKC").toLowerCase().replace(/\s+/g, " ").trim();
}

export async function fingerprint(requirement: string, projectId: string, projectVersion: number) {
  const input = `${normalizeRequirement(requirement)}\u0000${projectId}\u0000v${projectVersion}`;
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(input));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export function validateOutput(text: string): { ok: true } | { ok: false; reason: string } {
  const t = (text ?? "").trim();
  if (t.length === 0) return { ok: false, reason: "Model returned an empty response" };
  if (t.length > 200_000) return { ok: false, reason: "Response too large to store" };
  return { ok: true };
}

export type LookupResult = { hit: false; project_version: number } | { hit: true; project_version: number; id: string; response: string; model_alias: string | null };

export type ResolveDeps = {
  lookup: (fp: string) => Promise<LookupResult>;
  projectVersion: () => Promise<number>;
  callLLM: (requirement: string) => Promise<{ text: string; model: string; tokens: number }>;
  store: (args: { fp: string; version: number; response: string; model: string; tokens: number }) => Promise<string>;
};

export type ResolveResult = {
  source: "memory" | "llm";
  memoryId: string;
  response: string;
  model: string | null;
  llmCalls: number;
};

export async function resolveRequirement(requirement: string, projectId: string, deps: ResolveDeps): Promise<ResolveResult> {
  if (!requirement.trim()) throw new Error("Requirement is empty");
  const version = await deps.projectVersion();
  const fp = await fingerprint(requirement, projectId, version);
  const found = await deps.lookup(fp);
  if (found.hit) return { source: "memory", memoryId: found.id, response: found.response, model: found.model_alias, llmCalls: 0 };
  const out = await deps.callLLM(requirement);
  const v = validateOutput(out.text);
  if (!v.ok) throw new Error(v.reason);
  const id = await deps.store({ fp, version: found.project_version, response: out.text, model: out.model, tokens: out.tokens });
  return { source: "llm", memoryId: id, response: out.text, model: out.model, llmCalls: 1 };
}
