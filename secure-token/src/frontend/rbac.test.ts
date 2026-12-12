import { describe, expect, it } from "vitest";
import { capabilities, consoleFor, escalationTarget, Role, View, viewsFor } from "./rbac";

const ROLES: Role[] = ["OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER"];

// Mirrors the server guards: OWNER/ADMIN for waivers, snapshot approval, corrections and agent grants;
// OWNER/ADMIN for claims, OWNER for ADMIN invitations; REVIEWER reviews and approves but never starts work.
const MATRIX: Record<string, Role[]> = {
  createTask: ["OWNER", "ADMIN", "MEMBER"],
  connectRepository: ["OWNER", "ADMIN"],
  manageTeam: ["OWNER", "ADMIN"],
  inviteAdmin: ["OWNER"],
  transferOwnership: ["OWNER"],
  manageAgents: ["OWNER", "ADMIN"],
  viewAgents: ["OWNER", "ADMIN", "REVIEWER", "MEMBER"],
  approveSnapshot: ["OWNER", "ADMIN", "REVIEWER"],
  waiveArtifact: ["OWNER", "ADMIN"],
  acceptArtifact: ["OWNER", "ADMIN", "REVIEWER", "MEMBER"],
  createPlan: ["OWNER", "ADMIN", "MEMBER"],
  review: ["OWNER", "ADMIN", "REVIEWER", "MEMBER"],
  approveCorrection: ["OWNER", "ADMIN"],
  fileClaim: ["OWNER", "ADMIN"],
  viewUsage: ["OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER"],
  viewSecurityEvents: ["OWNER", "ADMIN"],
  // Escalation chain and role operations (role_ops.py / authz.CAPABILITIES).
  raiseEscalation: ["ADMIN", "REVIEWER", "MEMBER", "VIEWER"],
  handleEscalation: ["OWNER", "ADMIN"],
  manageBudget: ["OWNER", "ADMIN"],
  archiveProject: ["OWNER"],
  exportAudit: ["OWNER"],
  exportUsage: ["OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER"],
  commentReview: ["OWNER", "ADMIN", "REVIEWER"],
};

describe("escalation chain", () => {
  it("routes viewers, members and reviewers to admins, admins to the owner, and the owner nowhere", () => {
    expect(ROLES.map((r) => escalationTarget(r))).toEqual([null, "OWNER", "ADMIN", "ADMIN", "ADMIN"]);
  });
  it("gives every role an inbox and the studio", () => {
    for (const role of ROLES) expect(viewsFor(role)).toEqual(expect.arrayContaining(["inbox", "studio"]));
  });
});

describe("role capability matrix", () => {
  for (const [action, allowed] of Object.entries(MATRIX)) {
    it(`${action} is offered only to ${allowed.join("/")}`, () => {
      for (const role of ROLES) {
        expect(capabilities(role)[action as keyof ReturnType<typeof capabilities>], `${role} ${action}`)
          .toBe(allowed.includes(role));
      }
    });
  }

  it("treats a missing role as no access and VIEWER as read-only", () => {
    const none = capabilities(null);
    expect(Object.entries(none).filter(([k, v]) => k !== "readOnly" && v)).toEqual([]);
    expect(none.readOnly).toBe(true);
    expect(capabilities("VIEWER").readOnly).toBe(true);
    expect(capabilities("MEMBER").readOnly).toBe(false);
  });

  it("gives every role its own console with a distinct name and home", () => {
    const names = ROLES.map((role) => consoleFor(role).name);
    expect(new Set(names).size).toBe(ROLES.length);
    expect(consoleFor("OWNER").home).toBe("overview");
    expect(consoleFor("MEMBER").home).toBe("workspace");
    expect(consoleFor(null).home).toBe("projects");
    for (const role of [...ROLES, null]) expect(viewsFor(role)).toContain(consoleFor(role).home);
  });

  it("only shows a role the pages it can use", () => {
    const has = (role: Role, view: View) => viewsFor(role).includes(view);
    expect(ROLES.filter((role) => has(role, "insurance"))).toEqual(["OWNER", "ADMIN"]);
    expect(ROLES.filter((role) => has(role, "security"))).toEqual(["OWNER", "ADMIN"]);
    expect(ROLES.filter((role) => has(role, "agents"))).toEqual(["OWNER", "ADMIN", "REVIEWER", "MEMBER"]);
    // everyone can open task threads; only these roles may start work from the workspace
    expect(ROLES.filter((role) => capabilities(role).createTask)).toEqual(["OWNER", "ADMIN", "MEMBER"]);
    expect(capabilities("REVIEWER").approveSnapshot && !capabilities("REVIEWER").manageTeam
           && !capabilities("REVIEWER").fileClaim).toBe(true);
    expect(has("VIEWER", "team")).toBe(false);
    for (const role of ROLES) {
      expect(new Set(viewsFor(role)).size).toBe(viewsFor(role).length);
      if (has(role, "security")) expect(capabilities(role).viewSecurityEvents).toBe(true);
    }
    expect(viewsFor(null)).toEqual(["projects"]);
  });
});
