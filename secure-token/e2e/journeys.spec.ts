import { expect, Page, test } from "@playwright/test";
import { openPage, rememberTotp, seed, signIn, totp } from "./helpers";

test("MEMBER auto-plans the seeded debug task from Reviews & plans", async ({ page }) => {
  const data = seed();
  await signIn(page, "MEMBER");
  await page.getByRole("button", { name: data.task_request.slice(0, 30) }).click();
  await openPage(page, "Reviews & plans");
  await page.getByRole("button", { name: "Auto plan", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("DEBUG plan created from the template");
  const plan = page.getByLabel("Plan tasks").first();
  await expect(plan).toContainText("discover");
  await expect(plan).toContainText("fix");
  await expect(plan).toContainText("verify");
});

test("OWNER changes a member's role and the change applies on the member's next request", async ({ page, browser }) => {
  const data = seed();
  await signIn(page, "OWNER");
  // privileged actions need MFA: the owner enrolls an authenticator from Settings first
  await page.getByRole("banner").getByRole("button", { name: "Settings" }).click();
  await page.getByRole("button", { name: "Enable two-factor authentication" }).click();
  const secret = (await page.getByLabel("Authenticator setup key").innerText()).trim();
  await page.getByLabel("6-digit code").fill(totp(secret));
  await page.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByText("MFA on")).toBeVisible();
  rememberTotp("OWNER", secret);
  page.once("dialog", (dialog) => void dialog.accept()); // "Signing out stops N running tasks" when there are any
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByPlaceholder("Email")).toBeVisible(); // sign-out finished before signing in again
  await signIn(page, "OWNER"); // new session: password + authenticator code, no step-up yet

  await openPage(page, "Team & roles");
  await page.waitForTimeout(3_500); // the login step-up (3 s in this run) has lapsed
  await changeRole(page, data.users.VIEWER.name, "MEMBER", data.password, secret, true);

  const ctx = await browser.newContext();
  const promoted = await ctx.newPage();
  await signIn(promoted, "VIEWER");
  const nav = promoted.getByRole("navigation", { name: "Pages" }).getByRole("button");
  await expect(nav.first()).toHaveText("Agent workspace"); // the MEMBER console now
  await ctx.close();
  await changeRole(page, data.users.VIEWER.name, "VIEWER", data.password, secret, false); // restore
});

async function changeRole(page: Page, who: string, role: string, password: string, secret: string, mustPrompt: boolean) {
  await page.getByLabel(`Role for ${who}`).selectOption(role);
  const dialog = page.getByRole("dialog", { name: "Confirm it's you" });
  const done = page.getByRole("alert").filter({ hasText: `${who} is now ${role}` });
  await expect(dialog.or(done)).toBeVisible();
  if (mustPrompt) await expect(dialog).toBeVisible();
  if (await dialog.isVisible()) {
    await dialog.getByLabel("Current password").fill(password);
    await dialog.getByLabel("Authenticator code").fill(totp(secret));
    await dialog.getByRole("button", { name: "Confirm" }).click();
  }
  await expect(done).toBeVisible();
}

test("OWNER registers another repository from the Projects page", async ({ page }) => {
  await signIn(page, "OWNER");
  await openPage(page, "Projects");
  await page.getByLabel("Project name").fill("Second service");
  await page.getByLabel("Repository").fill(process.cwd() + "/tests/fixtures/greenfield");
  await page.getByRole("button", { name: "Create project" }).click();
  await expect(page.getByLabel("Project list")).toContainText("Second service");
});
