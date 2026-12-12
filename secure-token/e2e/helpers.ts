import { expect, Page } from "@playwright/test";
import { createHmac } from "node:crypto";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export type Role = "OWNER" | "ADMIN" | "MEMBER" | "VIEWER";
type Seed = {
  password: string;
  users: Record<Role, { email: string; user_id: string; name: string }>;
  project_id: string;
  task_id: string;
  task_request: string;
};

const SEED = join(process.cwd(), "e2e", ".seed.json");
const TOTP = join(process.cwd(), "e2e", ".totp.json"); // secrets enrolled during this run (throwaway schema)

export function seed(): Seed {
  return JSON.parse(readFileSync(SEED, "utf-8")) as Seed;
}

function totpSecrets(): Record<string, string> {
  return existsSync(TOTP) ? (JSON.parse(readFileSync(TOTP, "utf-8")) as Record<string, string>) : {};
}

export function rememberTotp(role: Role, secret: string): void {
  writeFileSync(TOTP, JSON.stringify({ ...totpSecrets(), [`${seed().users[role].email}`]: secret }));
}

/** RFC 6238 (SHA-1, 30 s, 6 digits), matching crypto_primitives.totp_code. */
export function totp(secretB32: string, at = Date.now()): string {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let bits = "";
  for (const ch of secretB32.replace(/=+$/, "").toUpperCase()) bits += alphabet.indexOf(ch).toString(2).padStart(5, "0");
  const key = Buffer.from(bits.match(/.{8}/g)!.map((b) => parseInt(b, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(at / 1000 / 30)));
  const digest = createHmac("sha1", key).update(counter).digest();
  const offset = digest[digest.length - 1] & 0x0f;
  return String((digest.readUInt32BE(offset) & 0x7fffffff) % 1_000_000).padStart(6, "0");
}

export async function signIn(page: Page, role: Role): Promise<void> {
  const data = seed();
  const email = data.users[role].email;
  await page.goto("/");
  await page.getByPlaceholder("Email").fill(email);
  await page.getByPlaceholder("Password").fill(data.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  const secret = totpSecrets()[email];
  if (secret) {
    await page.getByPlaceholder("Authenticator code").fill(totp(secret));
    await page.getByRole("button", { name: "Sign in" }).click();
  }
  await expect(page.getByRole("navigation", { name: "Pages" })).toBeVisible();
}

export async function openPage(page: Page, name: string): Promise<void> {
  await page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name }).click();
}
