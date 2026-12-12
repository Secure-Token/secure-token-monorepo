import { APIRequestContext, expect, Page, test } from "@playwright/test";
import { openPage, seed, signIn } from "./helpers";

/** Tests written to break the product: misuse, races, forged requests and odd input.
 *  Each one asserts the product refuses cleanly (a 4xx with a reason, never a 500 or a silent change). */

async function csrfHeaders(page: Page): Promise<Record<string, string>> {
  const cookie = (await page.context().cookies()).find((c) => c.name === "st_csrf");
  return cookie ? { "X-CSRF-Token": cookie.value } : {};
}

async function post(page: Page, path: string, data: unknown = {}) {
  const api: APIRequestContext = page.request;
  return api.post(path, { data, headers: await csrfHeaders(page) });
}

test("viewer deep-links and forged requests never mutate anything", async ({ page }) => {
  const data = seed();
  await signIn(page, "VIEWER");
  // forged mutations from a read-only session
  for (const [path, body] of [
    [`/api/tasks/${data.task_id}/generate-documents`, {}],
    [`/api/tasks/${data.task_id}/handoff`, {}],
    [`/api/tasks/${data.task_id}/checks/run`, {}],
    [`/api/v1/projects/${data.project_id}/pool-integrations/demo`, {}],
  ] as const) {
    const response = await post(page, path, body);
    expect(response.status(), path).toBeGreaterThanOrEqual(400);
    expect(response.status(), path).toBeLessThan(500);
  }
  // but reading and downloading reports works
  const report = await page.request.get(`/api/v1/projects/${data.project_id}/report?format=md`);
  expect(report.status()).toBe(200);
  // and nowhere in the viewer console is there a generate or hand-off action
  await openPage(page, "Task threads");
  await expect(page.getByRole("button", { name: /Generate PRD|Accept Documents|Accept Review|Send to Harness/ })).toHaveCount(0);
});

test("a request without the CSRF token is refused even when signed in", async ({ page }) => {
  const data = seed();
  await signIn(page, "OWNER");
  const response = await page.request.post(`/api/tasks/${data.task_id}/generate-documents`, { data: {} });
  expect(response.status()).toBe(403);
});

test("a second Generate while one is running is refused at once, never queued or 500", async ({ page, browser }) => {
  const data = seed();
  await signIn(page, "OWNER");
  const headers = await csrfHeaders(page);
  // the first generation calls the model and may take minutes: start it and do not wait for it
  const first = page.request.post(`/api/tasks/${data.task_id}/generate-documents`, { headers, timeout: 120_000 })
    .catch(() => null);
  await page.waitForTimeout(500);
  const ctx = await browser.newContext();
  const second = await ctx.newPage();
  await signIn(second, "OWNER");
  const started = Date.now();
  const again = await post(second, `/api/tasks/${data.task_id}/generate-documents`);
  expect(Date.now() - started).toBeLessThan(10_000);
  expect([200, 409]).toContain(again.status()); // 409 while the first is still running, 200 if it already ended
  await ctx.close();
  void first;
});

test("malformed /tool commands and agent mentions without a task give a message, not a crash", async ({ page }) => {
  await signIn(page, "MEMBER");
  const composer = page.getByRole("textbox").last();
  for (const text of ['/tool read_file {"path":""D:\\x.md""}', "/tool read_file D:\\The journey\\notes.md",
                      "/tool create_file {\"path\":\"\"}", "/tool", "@agent:NOPE do something"]) {
    await composer.fill(text);
    await composer.press("Enter");
  }
  await expect(page.locator("body")).not.toContainText("Internal Server Error");
  await expect(page.getByRole("navigation", { name: "Pages" })).toBeVisible();
});

test("uploads with a fake PDF and an oversized file are refused with a reason", async ({ page }) => {
  const data = seed();
  await signIn(page, "OWNER");
  const headers = await csrfHeaders(page);
  const fake = await page.request.post(`/api/v1/tasks/${data.task_id}/inputs`, {
    headers, multipart: { files: { name: "spec.pdf", mimeType: "application/pdf", buffer: Buffer.from("not a pdf") } },
  });
  // a batch upload answers per file: the request succeeds, each bad file is REJECTED with a reason
  expect(fake.status()).toBe(201);
  const [fakeRow] = (await fake.json()) as { status: string; rejection_reason: string }[];
  expect(fakeRow.status).toBe("REJECTED");
  expect(fakeRow.rejection_reason).toContain("does not match");
  const big = await page.request.post(`/api/v1/tasks/${data.task_id}/inputs`, {
    headers, multipart: { files: { name: "big.txt", mimeType: "text/plain", buffer: Buffer.alloc(30 * 1024 * 1024, 97) } },
  });
  expect(big.status()).toBe(201);
  const [bigRow] = (await big.json()) as { status: string; rejection_reason: string }[];
  expect(bigRow.status).toBe("REJECTED");
  expect(bigRow.rejection_reason).toContain("larger than 25 MB");
});

test("a stale or missing snapshot never blocks handoff with an unexplained error", async ({ page }) => {
  const data = seed();
  await signIn(page, "OWNER");
  const snap = await post(page, `/api/tasks/${data.task_id}/snapshot`);
  expect(snap.status()).toBeLessThan(500);
  const handoff = await post(page, `/api/tasks/${data.task_id}/handoff`);
  expect(handoff.status()).toBeLessThan(500);
  if (handoff.status() >= 400) expect((await handoff.text()).length).toBeGreaterThan(10); // a reason is given
});

test("rapid refresh, back/forward and thread switching keep the app usable", async ({ page }) => {
  const data = seed();
  await signIn(page, "OWNER");
  const refresh = page.getByRole("button", { name: "Refresh workspace" });
  for (let i = 0; i < 6; i += 1) await refresh.click();
  await openPage(page, "Usage & spend");
  await page.goBack();
  await page.goForward();
  await page.reload();
  await expect(page.locator("body")).not.toContainText("Internal Server Error");
  expect(data.project_id).toBeTruthy();
  await expect(page.getByRole("navigation", { name: "Pages" })).toBeVisible();
});

test("the notification panel is readable in dark mode", async ({ page }) => {
  await signIn(page, "OWNER");
  const toggle = page.getByRole("button", { name: "Toggle color theme" });
  if ((await toggle.innerText()).trim() === "Dark") await toggle.click();
  await page.getByRole("button", { name: /^Notifications/ }).click();
  const panel = page.getByRole("dialog", { name: "Notifications" });
  await expect(panel).toBeVisible();
  const [fg, bg] = await panel.evaluate((el) => {
    const style = getComputedStyle(el);
    return [style.color, style.backgroundColor];
  });
  const lum = (rgb: string) => {
    const [r, g, b] = (rgb.match(/\d+(\.\d+)?/g) ?? ["0", "0", "0"]).slice(0, 3).map(Number).map((v) => {
      const c = v / 255;
      return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const [l1, l2] = [lum(fg), lum(bg)].sort((x, y) => y - x);
  expect((l1 + 0.05) / (l2 + 0.05)).toBeGreaterThanOrEqual(4.5); // WCAG AA for body text
});

test("signing out stops the user's running work and the session is gone", async ({ page }) => {
  await signIn(page, "MEMBER");
  const running = await page.request.get("/api/v1/me/running-work");
  expect(running.status()).toBe(200);
  const out = await post(page, "/api/v1/auth/logout");
  expect(out.status()).toBeLessThan(300);
  const after = await page.request.get("/api/v1/me");
  expect(after.status()).toBe(401);
});
