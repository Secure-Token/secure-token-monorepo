import { describe, expect, it, vi } from "vitest";
import { can, fingerprint, resolveRequirement, type LookupResult, type ResolveDeps } from "./resolve";

type Row = { id: string; team: string; project: string; version: number; fp: string; response: string; expires: number; failed: boolean };

/** In-memory stand-in for the database rules (team + project + version scoped, expiry, confirmed failures). */
function fakeDb() {
  const rows: Row[] = [];
  const versions = new Map<string, number>();
  let now = 0;
  return {
    rows,
    versions,
    advance: (ms: number) => (now += ms),
    deps(team: string, project: string, llm: ResolveDeps["callLLM"]): ResolveDeps {
      const version = () => versions.get(project) ?? 1;
      return {
        projectVersion: async () => version(),
        lookup: async (fp): Promise<LookupResult> => {
          const r = rows.find((x) => x.team === team && x.project === project && x.version === version() && x.fp === fp && !x.failed && x.expires > now);
          return r ? { hit: true, project_version: version(), id: r.id, response: r.response, model_alias: "m" } : { hit: false, project_version: version() };
        },
        callLLM: llm,
        store: async ({ fp, version: v, response }) => {
          const id = `mem-${rows.length + 1}`;
          rows.push({ id, team, project, version: v, fp, response, expires: now + 1000, failed: false });
          return id;
        },
      };
    },
  };
}

const llmMock = () => vi.fn(async (req: string) => ({ text: `answer for ${req}`, model: "m", tokens: 7 }));

describe("response memory", () => {
  it("second member of the same team reuses the stored response with zero LLM calls", async () => {
    const db = fakeDb();
    const llm = llmMock();
    const a = await resolveRequirement("Build a login form", "p1", db.deps("teamA", "p1", llm));
    const b = await resolveRequirement("  build a   LOGIN form ", "p1", db.deps("teamA", "p1", llm));
    expect(a.source).toBe("llm");
    expect(b.source).toBe("memory");
    expect(b.response).toBe(a.response);
    expect(b.llmCalls).toBe(0);
    expect(llm).toHaveBeenCalledTimes(1);
  });

  it("different teams never share responses for identical requirements", async () => {
    const db = fakeDb();
    const llm = llmMock();
    await resolveRequirement("Same requirement", "pA", db.deps("teamA", "pA", llm));
    const other = await resolveRequirement("Same requirement", "pB", db.deps("teamB", "pB", llm));
    expect(other.source).toBe("llm");
    expect(llm).toHaveBeenCalledTimes(2);
  });

  it("expired responses are regenerated", async () => {
    const db = fakeDb();
    const llm = llmMock();
    await resolveRequirement("R", "p1", db.deps("t", "p1", llm));
    db.advance(2000);
    expect((await resolveRequirement("R", "p1", db.deps("t", "p1", llm))).source).toBe("llm");
  });

  it("confirmed failures are not reused", async () => {
    const db = fakeDb();
    const llm = llmMock();
    await resolveRequirement("R", "p1", db.deps("t", "p1", llm));
    db.rows[0]!.failed = true;
    expect((await resolveRequirement("R", "p1", db.deps("t", "p1", llm))).source).toBe("llm");
  });

  it("a new project version invalidates earlier responses", async () => {
    const db = fakeDb();
    const llm = llmMock();
    await resolveRequirement("R", "p1", db.deps("t", "p1", llm));
    db.versions.set("p1", 2);
    expect((await resolveRequirement("R", "p1", db.deps("t", "p1", llm))).source).toBe("llm");
  });

  it("empty model output is rejected and not stored", async () => {
    const db = fakeDb();
    await expect(resolveRequirement("R", "p1", db.deps("t", "p1", async () => ({ text: " ", model: "m", tokens: 0 })))).rejects.toThrow(/empty/);
    expect(db.rows).toHaveLength(0);
  });

  it("fingerprint depends on project and version", async () => {
    expect(await fingerprint("x", "p1", 1)).not.toBe(await fingerprint("x", "p2", 1));
    expect(await fingerprint("x", "p1", 1)).not.toBe(await fingerprint("x", "p1", 2));
  });
});

describe("team permissions", () => {
  it("only owners and admins can invite; only the owner can invite admins", () => {
    expect(can.invite("member", "member")).toBe(false);
    expect(can.invite("admin", "member")).toBe(true);
    expect(can.invite("admin", "admin")).toBe(false);
    expect(can.invite("owner", "admin")).toBe(true);
    expect(can.invite("owner", "owner")).toBe(false);
  });
  it("nobody can promote to owner or remove the owner", () => {
    expect(can.changeRole("owner", "member", "owner")).toBe(false);
    expect(can.remove("owner", "owner")).toBe(false);
    expect(can.remove("admin", "admin")).toBe(false);
    expect(can.remove("admin", "viewer")).toBe(true);
  });
  it("viewers cannot submit requirements", () => {
    expect(can.submit("viewer")).toBe(false);
    expect(can.submit("member")).toBe(true);
  });
});
