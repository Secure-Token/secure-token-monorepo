// Pure helpers for the Secure-Token gateway: format translation, SSE parsing,
// usage extraction, secret redaction and token estimation. No I/O here.

export type ChatMessage = { role: string; content: unknown; [k: string]: unknown };
export type Usage = { input: number; output: number };

/** Apply chat-only defaults using the requested alias, before upstream model mapping. */
export function applyChatDefaults(body: Record<string, unknown>, mode: string): Record<string, unknown> {
  if (mode === "chat" && body["model"] === "qwen-3.5-4b" && !Object.prototype.hasOwnProperty.call(body, "reasoning_effort")) {
    return { ...body, reasoning_effort: "none" };
  }
  return body;
}

export function contentToText(content: unknown): string {
  if (typeof content === "string") return content;
  if (Array.isArray(content))
    return content
      .map((p) => {
        if (typeof p === "string") return p;
        if (p && typeof p === "object" && "text" in p) return String((p as { text: unknown }).text ?? "");
        return "";
      })
      .join("");
  return "";
}

/** Rough tokenizer fallback (~4 chars per token). */
export function estimateTokens(text: string): number {
  if (!text) return 0;
  return Math.max(1, Math.ceil(text.length / 4));
}

export function estimatePromptTokens(messages: ChatMessage[]): number {
  return messages.reduce((n, m) => n + 4 + estimateTokens(contentToText(m.content)), 2);
}

const SECRET_PATTERNS: { name: string; re: RegExp }[] = [
  { name: "private_key", re: /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g },
  { name: "aws_access_key", re: /\bAKIA[0-9A-Z]{16}\b/g },
  { name: "github_token", re: /\bgh[pousr]_[A-Za-z0-9]{30,}\b/g },
  { name: "openai_style_key", re: /\bsk-(?!st-)[A-Za-z0-9_-]{20,}\b/g },
  { name: "secure_token_key", re: /\bsk-st-[a-f0-9]{20,}\b/g },
  { name: "slack_token", re: /\bxox[baprs]-[A-Za-z0-9-]{10,}\b/g },
  { name: "jwt", re: /\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/g },
  { name: "password_assignment", re: /\b(password|passwd|secret|api_key)\s*[:=]\s*["']?[^\s"']{6,}/gi },
];

/** Redacts secrets in string / text-part message content. Returns findings. */
export function redactSecrets(messages: ChatMessage[]): { messages: ChatMessage[]; findings: string[] } {
  const findings = new Set<string>();
  const scrub = (s: string) => {
    let out = s;
    for (const p of SECRET_PATTERNS) {
      out = out.replace(p.re, () => {
        findings.add(p.name);
        return `[REDACTED:${p.name}]`;
      });
    }
    return out;
  };
  const next = messages.map((m) => {
    if (typeof m.content === "string") return { ...m, content: scrub(m.content) };
    if (Array.isArray(m.content))
      return {
        ...m,
        content: m.content.map((p) =>
          p && typeof p === "object" && typeof (p as { text?: unknown }).text === "string"
            ? { ...p, text: scrub((p as { text: string }).text) }
            : p,
        ),
      };
    return m;
  });
  return { messages: next, findings: [...findings] };
}

/** Extract usage from any OpenAI-compatible (or Ollama) payload. */
export function extractUsage(obj: unknown): Usage | null {
  if (!obj || typeof obj !== "object") return null;
  const o = obj as any;
  if (o.usage && typeof o.usage === "object") {
    const u = o.usage;
    const input = u.prompt_tokens ?? u.input_tokens;
    const output = u.completion_tokens ?? u.output_tokens;
    if (typeof input === "number" || typeof output === "number")
      return { input: Number(input ?? 0), output: Number(output ?? 0) };
  }
  if (typeof o.prompt_eval_count === "number" || typeof o.eval_count === "number")
    return { input: o.prompt_eval_count ?? 0, output: o.eval_count ?? 0 };
  return null;
}

/** Incremental SSE parser: feed text, get complete `data:` payloads. */
export class SSEParser {
  private buf = "";
  push(chunk: string): string[] {
    this.buf += chunk;
    const out: string[] = [];
    let idx: number;
    while ((idx = this.buf.search(/\r?\n\r?\n/)) >= 0) {
      const frame = this.buf.slice(0, idx);
      const sepLen = this.buf.slice(idx).match(/^\r?\n\r?\n/)![0].length;
      this.buf = this.buf.slice(idx + sepLen);
      const data = frame
        .split(/\r?\n/)
        .filter((l) => l.startsWith("data:"))
        .map((l) => l.slice(5).replace(/^ /, ""))
        .join("\n");
      if (data) out.push(data);
    }
    return out;
  }
  flush(): string[] {
    const rest = this.buf.trim();
    this.buf = "";
    if (!rest) return [];
    return rest
      .split(/\r?\n/)
      .filter((l) => l.startsWith("data:"))
      .map((l) => l.slice(5).trim());
  }
}

// ---------- Anthropic Messages <-> OpenAI chat ----------

export function anthropicToOpenAI(body: any): any {
  const messages: ChatMessage[] = [];
  if (body.system) {
    const sys = typeof body.system === "string" ? body.system : contentToText(body.system);
    messages.push({ role: "system", content: sys });
  }
  for (const m of body.messages ?? []) {
    if (typeof m.content === "string") {
      messages.push({ role: m.role, content: m.content });
      continue;
    }
    const parts = Array.isArray(m.content) ? m.content : [];
    const text = parts.filter((p: any) => p.type === "text").map((p: any) => p.text).join("");
    const toolUses = parts.filter((p: any) => p.type === "tool_use");
    const toolResults = parts.filter((p: any) => p.type === "tool_result");
    for (const tr of toolResults)
      messages.push({
        role: "tool",
        tool_call_id: tr.tool_use_id,
        content: typeof tr.content === "string" ? tr.content : contentToText(tr.content),
      });
    if (text || toolUses.length)
      messages.push({
        role: m.role,
        content: text,
        ...(toolUses.length
          ? {
              tool_calls: toolUses.map((t: any) => ({
                id: t.id,
                type: "function",
                function: { name: t.name, arguments: JSON.stringify(t.input ?? {}) },
              })),
            }
          : {}),
      });
  }
  const out: any = {
    model: body.model,
    messages,
    stream: !!body.stream,
  };
  if (body.max_tokens) out.max_tokens = body.max_tokens;
  if (body.temperature != null) out.temperature = body.temperature;
  if (body.top_p != null) out.top_p = body.top_p;
  if (body.stop_sequences) out.stop = body.stop_sequences;
  if (Array.isArray(body.tools) && body.tools.length)
    out.tools = body.tools.map((t: any) => ({
      type: "function",
      function: { name: t.name, description: t.description, parameters: t.input_schema },
    }));
  return out;
}

const STOP_MAP: Record<string, string> = {
  stop: "end_turn",
  length: "max_tokens",
  tool_calls: "tool_use",
  content_filter: "end_turn",
};

export function openAIToAnthropicResponse(resp: any, model: string, usage: Usage) {
  const choice = resp.choices?.[0] ?? {};
  const msg = choice.message ?? {};
  const content: any[] = [];
  if (msg.content) content.push({ type: "text", text: contentToText(msg.content) });
  for (const tc of msg.tool_calls ?? []) {
    let input = {};
    try {
      input = JSON.parse(tc.function?.arguments || "{}");
    } catch {
      /* keep empty */
    }
    content.push({ type: "tool_use", id: tc.id, name: tc.function?.name, input });
  }
  return {
    id: "msg_" + (resp.id ?? crypto.randomUUID()),
    type: "message",
    role: "assistant",
    model,
    content,
    stop_reason: STOP_MAP[choice.finish_reason] ?? "end_turn",
    stop_sequence: null,
    usage: { input_tokens: usage.input, output_tokens: usage.output },
  };
}

/** Converts streamed OpenAI chat chunks into Anthropic SSE events. */
export class AnthropicStreamWriter {
  private started = false;
  private textOpen = false;
  private blockIndex = 0;
  private stopReason = "end_turn";
  constructor(
    private model: string,
    private id: string,
  ) {}
  private ev(type: string, data: object) {
    return `event: ${type}\ndata: ${JSON.stringify({ type, ...data })}\n\n`;
  }
  start(inputTokens: number) {
    if (this.started) return "";
    this.started = true;
    return this.ev("message_start", {
      message: {
        id: this.id,
        type: "message",
        role: "assistant",
        model: this.model,
        content: [],
        stop_reason: null,
        stop_sequence: null,
        usage: { input_tokens: inputTokens, output_tokens: 0 },
      },
    });
  }
  chunk(c: any, inputTokens: number): string {
    let out = this.start(inputTokens);
    const choice = c.choices?.[0];
    if (!choice) return out;
    const delta = choice.delta ?? {};
    const text = typeof delta.content === "string" ? delta.content : "";
    if (text) {
      if (!this.textOpen) {
        out += this.ev("content_block_start", { index: this.blockIndex, content_block: { type: "text", text: "" } });
        this.textOpen = true;
      }
      out += this.ev("content_block_delta", { index: this.blockIndex, delta: { type: "text_delta", text } });
    }
    for (const tc of delta.tool_calls ?? []) {
      if (tc.id) {
        if (this.textOpen) {
          out += this.ev("content_block_stop", { index: this.blockIndex });
          this.textOpen = false;
          this.blockIndex++;
        }
        out += this.ev("content_block_start", {
          index: this.blockIndex,
          content_block: { type: "tool_use", id: tc.id, name: tc.function?.name ?? "", input: {} },
        });
      }
      if (tc.function?.arguments)
        out += this.ev("content_block_delta", {
          index: this.blockIndex,
          delta: { type: "input_json_delta", partial_json: tc.function.arguments },
        });
    }
    if (choice.finish_reason) this.stopReason = STOP_MAP[choice.finish_reason] ?? "end_turn";
    return out;
  }
  finish(usage: Usage): string {
    let out = this.start(usage.input);
    if (this.textOpen || this.blockIndex > 0) out += this.ev("content_block_stop", { index: this.blockIndex });
    out += this.ev("message_delta", {
      delta: { stop_reason: this.stopReason, stop_sequence: null },
      usage: { output_tokens: usage.output },
    });
    out += this.ev("message_stop", {});
    return out;
  }
}

// ---------- Legacy completions <-> chat ----------

export function completionsToChat(body: any): any {
  const prompt = Array.isArray(body.prompt) ? body.prompt.join("\n") : String(body.prompt ?? "");
  const { prompt: _p, ...rest } = body;
  return { ...rest, messages: [{ role: "user", content: prompt }] };
}

export function chatToCompletionResponse(resp: any, usage: Usage) {
  const c = resp.choices?.[0] ?? {};
  return {
    id: resp.id ?? "cmpl-" + crypto.randomUUID(),
    object: "text_completion",
    created: resp.created ?? Math.floor(Date.now() / 1000),
    model: resp.model,
    choices: [{ index: 0, text: contentToText(c.message?.content), finish_reason: c.finish_reason ?? "stop", logprobs: null }],
    usage: { prompt_tokens: usage.input, completion_tokens: usage.output, total_tokens: usage.input + usage.output },
  };
}

export function chatChunkToCompletionChunk(c: any) {
  const ch = c.choices?.[0];
  return {
    id: c.id,
    object: "text_completion",
    created: c.created,
    model: c.model,
    choices: ch ? [{ index: 0, text: ch.delta?.content ?? "", finish_reason: ch.finish_reason ?? null }] : [],
    ...(c.usage ? { usage: c.usage } : {}),
  };
}

/** Very small task classifier used by the router for model "auto". */
export function inferTaskTags(messages: ChatMessage[]): string[] {
  const text = messages.map((m) => contentToText(m.content)).join("\n").toLowerCase();
  const tags: string[] = [];
  if (/```|function |class |def |import |const |error:|stack trace|refactor|bug|typescript|python/.test(text)) tags.push("code");
  if (text.length > 12000) tags.push("long");
  if (!tags.length) tags.push("chat");
  return tags;
}
