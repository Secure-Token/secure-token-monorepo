import { expect, test } from "@playwright/test";
import { openPage, Role, seed, signIn } from "./helpers";

// Each role gets its own console: different pages, names and order (rbac.consoleFor).
const CONSOLES: Record<Role, string[]> = {
  OWNER: ["Overview", "Agent workspace", "Task board", "Approvals", "Studio", "Projects", "Team & roles", "Agents",
          "Usage & spend", "Security", "Feedback", "Escalations", "Insurance"],
  ADMIN: ["Overview", "Task board", "Approvals queue", "Agent workspace", "Studio", "Team", "Agents", "Usage",
          "Security", "Feedback", "Escalations", "Insurance", "Projects"],
  MEMBER: ["Agent workspace", "Home", "Studio", "My tasks", "Reviews & plans", "My usage", "My feedback",
           "Reports & appeals", "Team directory", "Agents", "Projects"],
  VIEWER: ["Overview", "Task threads", "Designs", "Tasks", "Artifacts & snapshots", "Usage", "My feedback",
           "Reports & requests", "Projects"],
};

for (const role of Object.keys(CONSOLES) as Role[]) {
  test(`${role} gets its own console navigation and role badge`, async ({ page }) => {
    await signIn(page, role);
    const nav = page.getByRole("navigation", { name: "Pages" }).getByRole("button");
    await expect(nav).toHaveText(CONSOLES[role]);
    await openPage(page, "Projects");
    await expect(page.getByLabel("Project list")).toContainText(role);
  });
}

test("VIEWER has no agent workspace and no task composer", async ({ page }) => {
  await signIn(page, "VIEWER");
  const nav = page.getByRole("navigation", { name: "Pages" });
  await expect(nav.getByRole("button", { name: "Agent workspace" })).toHaveCount(0);
  await expect(page.getByPlaceholder(/Describe|Ask|task/i)).toHaveCount(0);
  await openPage(page, "Tasks");
  await expect(page.getByLabel("Task list")).toBeVisible();
});

test("OWNER manages people and agents; MEMBER only reads", async ({ page, browser }) => {
  await signIn(page, "OWNER");
  await openPage(page, "Team & roles");
  await expect(page.getByRole("button", { name: "Send invitation" })).toBeVisible();
  await openPage(page, "Agents");
  await expect(page.getByRole("button", { name: "Create agent" })).toBeVisible();

  const memberContext = await browser.newContext();
  const member = await memberContext.newPage();
  await signIn(member, "MEMBER");
  await openPage(member, "Team directory");
  await expect(member.getByRole("button", { name: "Send invitation" })).toHaveCount(0);
  await openPage(member, "Agents");
  await expect(member.getByLabel("Agents")).toBeVisible();
  await expect(member.getByRole("button", { name: "Create agent" })).toHaveCount(0);
  await memberContext.close();
});

test("Insurance filing belongs to owners and admins; members do not get the page", async ({ page, browser }) => {
  await signIn(page, "OWNER");
  await openPage(page, "Insurance");
  await expect(page.getByText("File a claim for a finished task")).toBeVisible();
  await expect(page.getByText("SIMULATION", { exact: true })).toBeVisible();

  const ctx = await browser.newContext();
  const member = await ctx.newPage();
  await signIn(member, "MEMBER");
  await expect(member.getByRole("navigation", { name: "Pages" }).getByRole("button", { name: "Insurance" })).toHaveCount(0);
  await ctx.close();
});

test("server, not the UI, is the enforcement point: a VIEWER's direct API write is refused", async ({ page }) => {
  await signIn(page, "VIEWER");
  const data = seed();
  const status = await page.evaluate(async ({ taskId }) => {
    const csrf = document.cookie.match(/st_csrf=([^;]+)/)?.[1] ?? "";
    const res = await fetch(`/api/v1/tasks/${taskId}/plans/auto`, {
      method: "POST", headers: { "content-type": "application/json", "x-csrf-token": csrf }, body: "{}",
    });
    return res.status;
  }, { taskId: data.task_id });
  expect(status).toBe(403);
});
