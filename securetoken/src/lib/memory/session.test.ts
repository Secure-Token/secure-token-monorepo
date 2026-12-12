import { describe, expect, it } from "vitest";
import { parseMemoryScope, sessionFingerprint, reusableRequest, reusableResponse, cachedCompletion, sanitizeMemoryPayload } from "./session";

const body = { model: "qwen", messages: [{ role: "user", content: "return 1" }], temperature: 0 };
describe("team gateway memory", () => {
  it("is opt-in", () => expect(parseMemoryScope(new Headers())).toBeNull());
  it("rejects missing project scope", () => expect(() => parseMemoryScope(new Headers({ "x-team-id": "10000000-0000-0000-0000-000000000001" }))).toThrow());
  it("reuses across open-source model aliases", async () => expect(await sessionFingerprint(body, "p", 1)).toBe(await sessionFingerprint({ ...body, model: "llama", stream: true }, "p", 1)));
  it("isolates projects", async () => expect(await sessionFingerprint(body, "p", 1)).not.toBe(await sessionFingerprint(body, "other", 1)));
  it("invalidates on project version changes", async () => expect(await sessionFingerprint(body, "p", 1)).not.toBe(await sessionFingerprint(body, "p", 2)));
  it("includes system instructions", async () => expect(await sessionFingerprint(body, "p", 1)).not.toBe(await sessionFingerprint({ ...body, messages: [{ role: "system", content: "different" }, ...body.messages] }, "p", 1)));
  it("includes generation settings", async () => expect(await sessionFingerprint(body, "p", 1)).not.toBe(await sessionFingerprint({ ...body, temperature: 1 }, "p", 1)));
  it("preserves code whitespace", async () => expect(await sessionFingerprint(body, "p", 1)).not.toBe(await sessionFingerprint({ ...body, messages: [{ role: "user", content: "return  1" }] }, "p", 1)));
  it("never replays tool requests", () => expect(reusableRequest({ ...body, tools: [{ type: "function" }] })).toBe(false));
  it("never replays tool output", () => expect(reusableResponse({ content: "answer", tool_calls: [{}] }, "stop")).toBe(false));
  it("never replays truncated output", () => expect(reusableResponse({ content: "answer" }, "length")).toBe(false));
  it("reused responses consume zero model tokens", () => expect(cachedCompletion("answer", "qwen").usage.total_tokens).toBe(0));
  it("redacts credentials in nested tool arguments", () => expect(JSON.stringify(sanitizeMemoryPayload({ tool_calls: [{ arguments: 'password=supersecret' }] }))).not.toContain("supersecret"));
});