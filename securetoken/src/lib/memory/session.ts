import { z } from "zod";
import { redactSecrets } from "@/lib/gateway/translate";

export const executionRecordSchema = z.object({
  conversationId: z.string().uuid().nullable().default(null), command: z.string().trim().min(1).max(4000),
  output: z.string().max(200000), exitCode: z.number().int(),
});

/** Scrub strings anywhere in tool arguments or nested message payloads before persistence. */
export function sanitizeMemoryPayload(value: unknown): unknown {
  if (typeof value === "string") return redactSecrets([{ role: "user", content: value }]).messages[0]?.content ?? "";
  if (Array.isArray(value)) return value.map(sanitizeMemoryPayload);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, sanitizeMemoryPayload(item)]));
  return value;
}

export const memoryScopeSchema = z.object({
  teamId: z.string().uuid(), projectId: z.string().uuid(), mode: z.enum(["reuse", "capture"]),
});
export type MemoryScope = z.infer<typeof memoryScopeSchema>;

export function parseMemoryScope(headers: Headers): MemoryScope | null {
  const teamId = headers.get("x-team-id");
  const projectId = headers.get("x-project-id");
  const mode = headers.get("x-team-memory");
  if (!teamId && !projectId && !mode) return null;
  return memoryScopeSchema.parse({ teamId, projectId, mode: mode ?? "reuse" });
}

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => [k, canonical(v)]));
  return value;
}

/** Model-independent, full-context identity; whitespace in code is significant. */
export async function sessionFingerprint(body: Record<string, unknown>, projectId: string, version: number) {
  const { model: _model, stream: _stream, stream_options: _options, ...context } = body;
  const input = JSON.stringify(canonical({ namespace: "gateway-chat-v1", projectId, version, context }));
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(input));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Never replay tool actions, multimodal inputs, structured output, or partial answers. */
export function reusableRequest(body: Record<string, unknown>): boolean {
  if (body['tools'] || body['functions'] || body['response_format'] || (body['n'] !== undefined && body['n'] !== 1)) return false;
  return Array.isArray(body['messages']) && body['messages'].every((m: unknown) => {
    if (!m || typeof m !== "object") return false;
    const message = m as Record<string, unknown>;
    return ["system", "user", "assistant"].includes(String(message['role'])) && typeof message['content'] === "string" && !message['tool_calls'] && !message['function_call'];
  });
}

export function reusableResponse(message: Record<string, unknown> | undefined, finish: unknown): boolean {
  return finish === "stop" && typeof message?.['content'] === "string" && message['content'].trim().length > 0 && message['content'].length <= 200_000 && !message['tool_calls'] && !message['function_call'];
}

export function cachedCompletion(text: string, model: string) {
  return { id: `chatcmpl-memory-${crypto.randomUUID()}`, object: "chat.completion", created: Math.floor(Date.now() / 1000), model,
    choices: [{ index: 0, message: { role: "assistant", content: text }, finish_reason: "stop" }],
    usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 } };
}

export function cachedStream(text: string, model: string): Response {
  const json = cachedCompletion(text, model);
  const chunk = { id: json.id, object: "chat.completion.chunk", created: json.created, model };
  const events = [
    { ...chunk, choices: [{ index: 0, delta: { role: "assistant", content: text }, finish_reason: null }] },
    { ...chunk, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
    { ...chunk, choices: [], usage: json.usage },
  ];
  return new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join("") + "data: [DONE]\n\n", { headers: { "content-type": "text/event-stream" } });
}