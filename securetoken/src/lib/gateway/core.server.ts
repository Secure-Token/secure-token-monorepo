import { supabaseAdmin } from "@/integrations/supabase/client.server";
import { cachedCompletion, cachedStream, executionRecordSchema, parseMemoryScope, reusableRequest, reusableResponse, sanitizeMemoryPayload, sessionFingerprint } from "@/lib/memory/session";
import { teamMemoryOperation } from "@/lib/memory/session.server";
import {
  AnthropicStreamWriter,
  SSEParser,
  applyChatDefaults,
  anthropicToOpenAI,
  chatChunkToCompletionChunk,
  chatToCompletionResponse,
  completionsToChat,
  contentToText,
  estimatePromptTokens,
  estimateTokens,
  extractUsage,
  inferTaskTags,
  openAIToAnthropicResponse,
  redactSecrets,
  type ChatMessage,
  type Usage,
} from "./translate";

export type Mode = "chat" | "completions" | "anthropic";

type KeyCtx = {
  keyId: string;
  orgId: string;
  userId: string;
  keyRpm: number | null;
  org: { rpm_limit: number; daily_token_budget: number; user_daily_token_budget: number; user_rpm_limit: number };
};

type Candidate = {
  alias: string;
  upstream_model: string;
  server: { id: string; name: string; kind: string; base_url: string; api_key_secret_name: string | null; priority: number };
};

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-api-key, content-type, x-session-id, x-team-id, x-project-id, x-team-memory, anthropic-version, anthropic-beta",
  "Access-Control-Expose-Headers": "x-secure-token-request-id, x-secure-token-model, x-secure-token-memory, x-secure-token-conversation-id",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
};

export function corsPreflight() {
  return new Response(null, { status: 204, headers: CORS });
}

async function sha256Hex(s: string) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function errorResponse(mode: Mode, status: number, type: string, message: string, extraHeaders: Record<string, string> = {}) {
  const body =
    mode === "anthropic"
      ? { type: "error", error: { type, message } }
      : { error: { message, type, code: type } };
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...CORS, ...extraHeaders },
  });
}

export async function audit(row: {
  org_id?: string | null;
  actor_user_id?: string | null;
  api_key_id?: string | null;
  request_id?: string | null;
  event_type: string;
  detail?: Record<string, unknown>;
}) {
  const { error } = await supabaseAdmin.from("audit_log").insert({ ...row, detail: (row.detail ?? {}) as never });
  if (error) console.error("audit insert failed", error.message);
}

async function authenticate(request: Request): Promise<KeyCtx | null> {
  const auth = request.headers.get("authorization");
  const raw = (auth?.replace(/^Bearer\s+/i, "") || request.headers.get("x-api-key") || "").trim();
  if (!raw.startsWith("sk-st-")) return null;
  const hash = await sha256Hex(raw);
  const { data } = await supabaseAdmin
    .from("api_keys")
    .select("id, org_id, user_id, rpm_limit, revoked_at, organizations(rpm_limit, daily_token_budget, user_daily_token_budget, user_rpm_limit)")
    .eq("key_hash", hash)
    .maybeSingle();
  if (!data || data.revoked_at || !data.organizations) return null;
  void supabaseAdmin.from("api_keys").update({ last_used_at: new Date().toISOString() }).eq("id", data.id).then(() => {});
  return {
    keyId: data.id,
    orgId: data.org_id,
    userId: data.user_id,
    keyRpm: data.rpm_limit,
    org: data.organizations as KeyCtx["org"],
  };
}

async function hitRate(scope: string, limit: number): Promise<number> {
  const { data, error } = await supabaseAdmin.rpc("hit_rate", { _scope: scope, _limit: limit });
  if (error) throw new Error("rate limiter unavailable: " + error.message);
  return data ?? 0;
}

async function checkLimits(ctx: KeyCtx): Promise<{ status: number; type: string; message: string; retryAfter?: number } | null> {
  const checks: [string, number, string][] = [
    [`key:${ctx.keyId}`, ctx.keyRpm ?? ctx.org.user_rpm_limit, "API key"],
    [`user:${ctx.orgId}:${ctx.userId}`, ctx.org.user_rpm_limit, "user"],
    [`org:${ctx.orgId}`, ctx.org.rpm_limit, "organization"],
  ];
  for (const [scope, limit, label] of checks) {
    const retry = await hitRate(scope, limit);
    if (retry > 0)
      return { status: 429, type: "rate_limit_exceeded", message: `Rate limit exceeded for ${label} (${limit} requests/min).`, retryAfter: retry };
  }
  const day = new Date().toISOString().slice(0, 10);
  const { data: usage } = await supabaseAdmin.from("daily_usage").select("user_id, tokens").eq("org_id", ctx.orgId).eq("day", day);
  const userTokens = usage?.find((u) => u.user_id === ctx.userId)?.tokens ?? 0;
  const orgTokens = (usage ?? []).reduce((n, u) => n + Number(u.tokens), 0);
  if (userTokens >= ctx.org.user_daily_token_budget)
    return { status: 429, type: "daily_budget_exceeded", message: `Daily token budget reached for user (${ctx.org.user_daily_token_budget} tokens).` };
  if (orgTokens >= ctx.org.daily_token_budget)
    return { status: 429, type: "daily_budget_exceeded", message: `Daily token budget reached for organization (${ctx.org.daily_token_budget} tokens).` };
  const { data: wallet } = await supabaseAdmin.from("wallets").select("balance").eq("org_id", ctx.orgId).eq("user_id", ctx.userId).maybeSingle();
  if (wallet && wallet.balance <= 0)
    return { status: 402, type: "insufficient_tokens", message: "Your Secure-Token wallet is empty." };
  return null;
}

async function loadCandidates(orgId: string, requested: string | undefined, tags: string[]) {
  const { data } = await supabaseAdmin
    .from("models")
    .select("alias, upstream_model, tags, enabled, model_servers!inner(id, name, kind, base_url, api_key_secret_name, priority, enabled)")
    .eq("org_id", orgId)
    .eq("enabled", true);
  const all = (data ?? [])
    .filter((m: any) => m.model_servers?.enabled)
    .map((m: any) => ({ alias: m.alias, upstream_model: m.upstream_model, tags: m.tags as string[], server: m.model_servers }))
    .sort((a, b) => a.server.priority - b.server.priority);
  const auto = !requested || requested === "auto" || requested === "st-auto";
  if (!auto) {
    const exact = all.filter((m) => m.alias === requested || m.upstream_model === requested);
    return { candidates: exact as Candidate[], strategy: "explicit", available: all.map((m) => m.alias) };
  }
  const tagged = all.filter((m) => m.tags.some((t) => tags.includes(t)));
  const rest = all.filter((m) => !tagged.includes(m) && !m.tags.includes("test"));
  const tests = all.filter((m) => !tagged.includes(m) && m.tags.includes("test"));
  return { candidates: [...tagged, ...rest, ...tests] as Candidate[], strategy: `auto:${tags.join(",")}`, available: all.map((m) => m.alias) };
}

// ---------- upstream calls ----------

function echoText(messages: ChatMessage[]) {
  const last = [...messages].reverse().find((m) => m.role === "user");
  const q = contentToText(last?.content).slice(0, 400);
  return `Secure-Token test model reply. You said: "${q}". Connect an Ollama or vLLM server to get real answers.`;
}

function builtinEcho(body: any): Response {
  const messages = body.messages as ChatMessage[];
  const text = echoText(messages);
  const usage = { prompt_tokens: estimatePromptTokens(messages), completion_tokens: estimateTokens(text) };
  const id = "chatcmpl-echo-" + crypto.randomUUID().slice(0, 8);
  const created = Math.floor(Date.now() / 1000);
  if (!body.stream) {
    return Response.json({
      id,
      object: "chat.completion",
      created,
      model: "echo",
      choices: [{ index: 0, message: { role: "assistant", content: text }, finish_reason: "stop" }],
      usage: { ...usage, total_tokens: usage.prompt_tokens + usage.completion_tokens },
    });
  }
  const words = text.split(/(?<= )/);
  const enc = new TextEncoder();
  const stream = new ReadableStream({
    async start(ctrl) {
      const send = (o: object) => ctrl.enqueue(enc.encode(`data: ${JSON.stringify(o)}\n\n`));
      send({ id, object: "chat.completion.chunk", created, model: "echo", choices: [{ index: 0, delta: { role: "assistant" }, finish_reason: null }] });
      for (const w of words) {
        send({ id, object: "chat.completion.chunk", created, model: "echo", choices: [{ index: 0, delta: { content: w }, finish_reason: null }] });
        await new Promise((r) => setTimeout(r, 15));
      }
      send({ id, object: "chat.completion.chunk", created, model: "echo", choices: [{ index: 0, delta: {}, finish_reason: "stop" }] });
      send({ id, object: "chat.completion.chunk", created, model: "echo", choices: [], usage: { ...usage, total_tokens: usage.prompt_tokens + usage.completion_tokens } });
      ctrl.enqueue(enc.encode("data: [DONE]\n\n"));
      ctrl.close();
    },
  });
  return new Response(stream, { headers: { "content-type": "text/event-stream" } });
}

async function callUpstream(c: Candidate, body: any, signal: AbortSignal): Promise<Response> {
  if (c.server.kind === "builtin_echo") return builtinEcho(body);
  const headers: Record<string, string> = { "content-type": "application/json" };
  if (c.server.api_key_secret_name && /^MODEL_KEY_[A-Z0-9_]+$/.test(c.server.api_key_secret_name)) {
    const key = process.env[c.server.api_key_secret_name];
    if (key) headers["authorization"] = `Bearer ${key}`;
  }
  const payload = { ...body, model: c.upstream_model };
  if (payload.stream) payload.stream_options = { ...(payload.stream_options ?? {}), include_usage: true };
  const url = c.server.base_url.replace(/\/+$/, "") + "/chat/completions";
  return fetch(url, { method: "POST", headers, body: JSON.stringify(payload), signal });
}

// ---------- main handler ----------

export async function handleGateway(request: Request, mode: Mode): Promise<Response> {
  const started = Date.now();
  const ctx = await authenticate(request);
  if (!ctx) {
    await audit({ event_type: "auth.failed", detail: { reason: "invalid_or_revoked_key", endpoint: mode } });
    return errorResponse(mode, 401, "invalid_api_key", "Invalid or revoked Secure-Token API key.");
  }
  const base = { org_id: ctx.orgId, actor_user_id: ctx.userId, api_key_id: ctx.keyId };

  let raw: any;
  try {
    raw = await request.json();
  } catch {
    return errorResponse(mode, 400, "invalid_request_error", "Request body must be JSON.");
  }
  let body: any =
    mode === "anthropic" ? anthropicToOpenAI(raw) : mode === "completions" ? completionsToChat(raw) : { ...raw };
  body = applyChatDefaults(body, mode);
  if (!Array.isArray(body.messages) || body.messages.length === 0)
    return errorResponse(mode, 400, "invalid_request_error", "`messages` must be a non-empty array.");
  const clientWantsUsage = mode !== "chat" || !!raw.stream_options?.include_usage;

  // policy: secret redaction
  const red = redactSecrets(body.messages);
  body.messages = red.messages;
  if (red.findings.length) await audit({ ...base, event_type: "policy.redacted", detail: { findings: red.findings } });

  let memoryScope: ReturnType<typeof parseMemoryScope> = null;
  let memoryVersion = 0;
  let memoryFingerprint = "";
  try {
    memoryScope = parseMemoryScope(request.headers);
  } catch {
    return errorResponse(mode, 400, "invalid_request_error", "Team memory requires valid x-team-id, x-project-id and x-team-memory (reuse or capture).");
  }
  if (memoryScope) {
    try {
      const prepared = await teamMemoryOperation(ctx.keyId, memoryScope, "prepare");
      memoryVersion = prepared.version;
      memoryFingerprint = await sessionFingerprint(body, memoryScope.projectId, memoryVersion);
    } catch {
      await audit({ ...base, event_type: "memory.blocked", detail: { team_id: memoryScope.teamId, project_id: memoryScope.projectId } });
      return errorResponse(mode, 403, "permission_denied", "Your API key cannot access memory for this team and project.");
    }
  }

  // limits
  let limit;
  try {
    limit = await checkLimits(ctx);
  } catch (e) {
    return errorResponse(mode, 503, "service_unavailable", (e as Error).message);
  }
  if (limit) {
    await audit({ ...base, event_type: "policy.blocked", detail: { reason: limit.type, message: limit.message } });
    return errorResponse(mode, limit.status, limit.type, limit.message, limit.retryAfter ? { "Retry-After": String(limit.retryAfter) } : {});
  }

  // routing
  const tags = inferTaskTags(body.messages);
  const { candidates, strategy, available } = await loadCandidates(ctx.orgId, raw.model, tags);
  if (!candidates.length) {
    await audit({ ...base, event_type: "policy.blocked", detail: { reason: "model_not_allowed", requested: raw.model ?? null } });
    return errorResponse(mode, 404, "model_not_found", `Model "${raw.model}" is not enabled for your organization. Available: ${available.join(", ") || "none"}.`);
  }

  const sessionId = request.headers.get("x-session-id")?.slice(0, 120) || `sess_${ctx.keyId.slice(0, 8)}_${new Date().toISOString().slice(0, 13)}`;
  const { data: reqRow, error: reqErr } = await supabaseAdmin
    .from("requests")
    .insert({
      org_id: ctx.orgId,
      user_id: ctx.userId,
      api_key_id: ctx.keyId,
      session_id: sessionId,
      endpoint: mode,
      requested_model: raw.model ?? null,
      stream: !!body.stream,
    })
    .select("id")
    .single();
  if (reqErr || !reqRow) return errorResponse(mode, 500, "server_error", "Could not record request.");
  const requestId = reqRow.id;
  await audit({ ...base, request_id: requestId, event_type: "request.received", detail: { endpoint: mode, session_id: sessionId, stream: !!body.stream, messages: body.messages.length } });

  const finalize = async (status: string, http: number, usage: Usage, est: boolean, error?: string) => {
    await supabaseAdmin.rpc("finalize_request", {
      _id: requestId,
      _status: status,
      _http: http,
      _in: usage.input,
      _out: usage.output,
      _est: est,
      _latency: Date.now() - started,
      _error: error ?? (null as unknown as string),
    });
    await audit({ ...base, request_id: requestId, event_type: status === "completed" ? "request.completed" : "request.failed", detail: { http, input_tokens: usage.input, output_tokens: usage.output, estimated: est, error: error ?? null } });
  };

  let memoryHit: Awaited<ReturnType<typeof teamMemoryOperation>> | null = null;
  if (memoryScope?.mode === "reuse" && reusableRequest(body)) {
    try {
      memoryHit = await teamMemoryOperation(ctx.keyId, memoryScope, "lookup", { fingerprint: memoryFingerprint });
    } catch {
      await finalize("failed", 503, { input: 0, output: 0 }, false, "Team memory unavailable");
      return errorResponse(mode, 503, "service_unavailable", "Team memory is unavailable. Try again.");
    }
  }
  const saveTurn = async (response: Record<string, unknown>, model: string, text: string, reusable: boolean) => {
    if (!memoryScope) return null;
    try {
      const sanitized = redactSecrets([{ role: "assistant", content: text }]).messages[0]?.content;
      return await teamMemoryOperation(ctx.keyId, memoryScope, "save", {
        request_id: requestId, version: memoryVersion, fingerprint: memoryFingerprint,
        messages: sanitizeMemoryPayload(body.messages), response: sanitizeMemoryPayload(response), text: sanitized, model,
        requirement: contentToText(body.messages.findLast((m: ChatMessage) => m.role === "user")?.content).slice(0, 20000),
        reusable, source: memoryHit?.hit ? "memory" : "model", memory_id: memoryHit?.memory_id,
      });
    } catch {
      await audit({ ...base, request_id: requestId, event_type: "memory.save_failed", detail: { team_id: memoryScope.teamId, project_id: memoryScope.projectId } });
      return null;
    }
  };
  if (memoryHit?.hit && typeof memoryHit.response === "string") {
    const alias = candidates[0]?.alias ?? "auto";
    await supabaseAdmin.from("requests").update({ model_alias: alias }).eq("id", requestId);
    await finalize("completed", 200, { input: 0, output: 0 }, false);
    const saved = await saveTurn({ role: "assistant", content: memoryHit.response }, alias, memoryHit.response, false);
    const headers = { ...CORS, "x-secure-token-request-id": requestId, "x-secure-token-model": alias, "x-secure-token-memory": "hit",
      ...(saved?.conversation_id ? { "x-secure-token-conversation-id": saved.conversation_id } : {}) };
    const cached = cachedCompletion(memoryHit.response, alias);
    if (!body.stream) {
      const out = mode === "anthropic" ? openAIToAnthropicResponse(cached, alias, { input: 0, output: 0 }) : mode === "completions" ? chatToCompletionResponse(cached, { input: 0, output: 0 }) : cached;
      return new Response(JSON.stringify(out), { headers: { ...headers, "content-type": "application/json" } });
    }
    if (mode === "anthropic") {
      const writer = new AnthropicStreamWriter(alias, "msg_" + requestId.replace(/-/g, ""));
      const chunk = { choices: [{ delta: { role: "assistant", content: memoryHit.response } }] };
      return new Response(writer.chunk(chunk, 0) + writer.finish({ input: 0, output: 0 }), { headers: { ...headers, "content-type": "text/event-stream" } });
    }
    const replay = cachedStream(memoryHit.response, alias);
    if (mode === "completions") {
      const text = await replay.text();
      const converted = text.split("\n\n").filter(Boolean).map((event) => event === "data: [DONE]" ? event : `data: ${JSON.stringify(chatChunkToCompletionChunk(JSON.parse(event.slice(6))))}`).join("\n\n") + "\n\n";
      return new Response(converted, { headers: { ...headers, "content-type": "text/event-stream" } });
    }
    return new Response(replay.body, { headers: { ...headers, "content-type": "text/event-stream" } });
  }

  // try candidates with fallback
  let upstream: Response | null = null;
  let chosen: Candidate | null = null;
  let lastErr = "";
  for (const c of candidates) {
    try {
      const res = await callUpstream(c, body, request.signal);
      if (res.ok) {
        upstream = res;
        chosen = c;
        break;
      }
      lastErr = `${c.server.name}: HTTP ${res.status} ${(await res.text()).slice(0, 300)}`;
      if (res.status < 500 && res.status !== 429) {
        upstream = null;
        chosen = c;
        break;
      }
    } catch (e) {
      lastErr = `${c.server.name}: ${(e as Error).message}`;
    }
    await audit({ ...base, request_id: requestId, event_type: "routing.fallback", detail: { server: c.server.name, model: c.upstream_model, error: lastErr } });
  }

  if (!upstream || !chosen) {
    await finalize("failed", 502, { input: 0, output: 0 }, false, lastErr);
    return errorResponse(mode, 502, "upstream_error", `No model server could serve this request. ${lastErr}`);
  }

  await supabaseAdmin.from("requests").update({ model_alias: chosen.alias, upstream_model: chosen.upstream_model, server_id: chosen.server.id }).eq("id", requestId);
  await audit({ ...base, request_id: requestId, event_type: "routing.decision", detail: { strategy, tags, alias: chosen.alias, upstream_model: chosen.upstream_model, server: chosen.server.name } });

  const promptEstimate = estimatePromptTokens(body.messages);
  const respHeaders: Record<string, string> = { ...CORS, "x-secure-token-request-id": requestId, "x-secure-token-model": chosen.alias };
  if (memoryScope) respHeaders["x-secure-token-memory"] = "miss";

  // ----- non-streaming -----
  if (!body.stream) {
    const json = (await upstream.json()) as any;
    const got = extractUsage(json);
    const usage = got ?? { input: promptEstimate, output: estimateTokens(contentToText(json.choices?.[0]?.message?.content)) };
    await finalize("completed", 200, usage, !got);
    const message = json.choices?.[0]?.message;
    const safeMessage = message ? { ...message, content: redactSecrets([{ role: "assistant", content: contentToText(message.content) }]).messages[0]?.content } : {};
    const saved = await saveTurn(safeMessage, chosen.alias, contentToText(message?.content), reusableRequest(body) && reusableResponse(message, json.choices?.[0]?.finish_reason));
    if (memoryScope) respHeaders["x-secure-token-memory"] = saved ? "saved" : "save-failed";
    if (saved?.conversation_id) respHeaders["x-secure-token-conversation-id"] = saved.conversation_id;
    json.model = chosen.alias;
    const out =
      mode === "anthropic"
        ? openAIToAnthropicResponse(json, chosen.alias, usage)
        : mode === "completions"
          ? chatToCompletionResponse(json, usage)
          : { ...json, usage: { prompt_tokens: usage.input, completion_tokens: usage.output, total_tokens: usage.input + usage.output } };
    return new Response(JSON.stringify(out), { headers: { "content-type": "application/json", ...respHeaders } });
  }

  // ----- streaming: tap usage while relaying -----
  const parser = new SSEParser();
  const dec = new TextDecoder();
  const enc = new TextEncoder();
  let usage: Usage | null = null;
  let outText = "";
  let streamReusable = true;
  let finishReason: unknown = null;
  const anth = mode === "anthropic" ? new AnthropicStreamWriter(chosen.alias, "msg_" + requestId.replace(/-/g, "")) : null;
  const alias = chosen.alias;
  let finalized = false;
  const done = async (status: string, err?: string) => {
    if (finalized) return;
    finalized = true;
    const final = usage ?? { input: promptEstimate, output: estimateTokens(outText) };
    await finalize(status, 200, final, !usage, err);
    if (status === "completed") {
      const message = { role: "assistant", content: outText };
      const safeText = redactSecrets([message]).messages[0]?.content;
      await saveTurn({ ...message, content: safeText }, alias, outText, streamReusable && reusableRequest(body) && reusableResponse(message, finishReason));
    }
    return final;
  };

  const handlePayload = (data: string): string => {
    if (data === "[DONE]") return anth ? "" : "data: [DONE]\n\n";
    let obj: any;
    try {
      obj = JSON.parse(data);
    } catch {
      return "";
    }
    const u = extractUsage(obj);
    if (u) usage = u;
    const delta = obj.choices?.[0]?.delta?.content;
    if (obj.choices?.[0]?.delta?.tool_calls || obj.choices?.[0]?.delta?.function_call) streamReusable = false;
    if (obj.choices?.[0]?.finish_reason) finishReason = obj.choices[0].finish_reason;
    if (typeof delta === "string") outText += delta;
    obj.model = alias;
    if (anth) return anth.chunk(obj, promptEstimate);
    const isUsageOnly = (!obj.choices || obj.choices.length === 0) && obj.usage;
    if (isUsageOnly && !clientWantsUsage) return "";
    if (mode === "completions") return `data: ${JSON.stringify(chatChunkToCompletionChunk(obj))}\n\n`;
    return `data: ${JSON.stringify(obj)}\n\n`;
  };

  const transform = new TransformStream<Uint8Array, Uint8Array>({
    transform(chunk, ctrl) {
      const out = parser.push(dec.decode(chunk, { stream: true })).map(handlePayload).join("");
      if (out) ctrl.enqueue(enc.encode(out));
    },
    async flush(ctrl) {
      const out = parser.flush().map(handlePayload).join("");
      if (out) ctrl.enqueue(enc.encode(out));
      const final = await done("completed");
      if (anth && final) ctrl.enqueue(enc.encode(anth.finish(final)));
    },
  });

  if (!upstream.body) return errorResponse(mode, 502, "upstream_error", "Model server returned no response body.");
  const relayed = upstream.body.pipeThrough(transform);
  request.signal.addEventListener("abort", () => {
    void done("cancelled", "client disconnected");
  });
  return new Response(relayed, {
    headers: { "content-type": "text/event-stream", "cache-control": "no-cache, no-transform", ...respHeaders },
  });
}

export async function handleModels(request: Request): Promise<Response> {
  const ctx = await authenticate(request);
  if (!ctx) return errorResponse("chat", 401, "invalid_api_key", "Invalid or revoked Secure-Token API key.");
  const { data } = await supabaseAdmin
    .from("models")
    .select("alias, created_at, model_servers!inner(name, enabled)")
    .eq("org_id", ctx.orgId)
    .eq("enabled", true);
  const list = (data ?? [])
    .filter((m: any) => m.model_servers?.enabled)
    .map((m: any) => ({ id: m.alias, object: "model", created: Math.floor(new Date(m.created_at).getTime() / 1000), owned_by: m.model_servers.name }));
  list.unshift({ id: "auto", object: "model", created: 0, owned_by: "secure-token-router" });
  return new Response(JSON.stringify({ object: "list", data: list }), { headers: { "content-type": "application/json", ...CORS } });
}

/** Raw session-memory endpoint for IDEs; execution records are supplied, never executed. */
export async function handleTeamMemory(request: Request): Promise<Response> {
  const ctx = await authenticate(request);
  if (!ctx) return errorResponse("chat", 401, "invalid_api_key", "Invalid or revoked Secure-Token API key.");
  let scope: ReturnType<typeof parseMemoryScope>;
  try { scope = parseMemoryScope(request.headers); } catch { return errorResponse("chat", 400, "invalid_request_error", "Valid team and project headers are required."); }
  if (!scope) return errorResponse("chat", 400, "invalid_request_error", "Team and project headers are required.");
  try { await teamMemoryOperation(ctx.keyId, scope, "prepare"); } catch { return errorResponse("chat", 403, "permission_denied", "Team memory access denied."); }
  const retry = await hitRate(`memory:${ctx.keyId}`, ctx.keyRpm ?? ctx.org.user_rpm_limit);
  if (retry > 0) return errorResponse("chat", 429, "rate_limit_exceeded", "Team memory rate limit exceeded.", { "Retry-After": String(retry) });
  if (request.method === "GET") {
    const [conversations, executions] = await Promise.all([
      supabaseAdmin.from("team_conversations").select("*").eq("team_id", scope.teamId).eq("project_id", scope.projectId).order("updated_at", { ascending: false }).limit(50),
      supabaseAdmin.from("team_execution_records").select("*").eq("team_id", scope.teamId).eq("project_id", scope.projectId).order("created_at", { ascending: false }).limit(50),
    ]);
    if (conversations.error || executions.error) return errorResponse("chat", 503, "service_unavailable", "Could not read team records.");
    const ids = (conversations.data ?? []).map((c) => c.id);
    const turns = ids.length ? await supabaseAdmin.from("team_conversation_turns").select("*").eq("team_id", scope.teamId).in("conversation_id", ids).order("created_at", { ascending: false }).limit(100) : { data: [], error: null };
    if (turns.error) return errorResponse("chat", 503, "service_unavailable", "Could not read conversation turns.");
    // Recheck membership after the read so removal during a request cannot expose rows.
    try { await teamMemoryOperation(ctx.keyId, scope, "prepare"); } catch { return errorResponse("chat", 403, "permission_denied", "Team memory access denied."); }
    await audit({ org_id: ctx.orgId, actor_user_id: ctx.userId, api_key_id: ctx.keyId, event_type: "memory.read", detail: { team_id: scope.teamId, project_id: scope.projectId } });
    return Response.json({ conversations: conversations.data, turns: turns.data, executions: executions.data }, { headers: { ...CORS, "cache-control": "no-store" } });
  }
  const parsed = executionRecordSchema.safeParse(await request.json().catch(() => null));
  if (!parsed.success) return errorResponse("chat", 400, "invalid_request_error", "Provide command, output, integer exitCode and optional conversationId.");
  const record = parsed.data;
  const { data, error } = await supabaseAdmin.rpc("gateway_save_execution", { _key: ctx.keyId, _team: scope.teamId, _project: scope.projectId,
    _conversation: record.conversationId as unknown as string, _command: String(sanitizeMemoryPayload(record.command)), _output: String(sanitizeMemoryPayload(record.output)), _exit: record.exitCode });
  if (error) return errorResponse("chat", 403, "permission_denied", "Could not save execution record for this team and project.");
  return Response.json({ id: data }, { status: 201, headers: { ...CORS, "cache-control": "no-store" } });
}

// ---------- internal completion (used by team response memory) ----------

export async function completeForOrg(args: {
  orgId: string;
  userId: string;
  sessionId: string;
  messages: ChatMessage[];
}): Promise<{ text: string; model: string; tokens: number }> {
  const { candidates } = await loadCandidates(args.orgId, undefined, []);
  if (candidates.length === 0) throw new Error("No model is configured for this team's workspace");
  const started = Date.now();
  let lastErr = "upstream error";
  for (const c of candidates) {
    const { data: reqRow } = await supabaseAdmin
      .from("requests")
      .insert({ org_id: args.orgId, user_id: args.userId, session_id: args.sessionId, endpoint: "memory", requested_model: "auto", model_alias: c.alias, upstream_model: c.upstream_model, server_id: c.server.id })
      .select("id")
      .single();
    try {
      const res = await callUpstream(c, { messages: args.messages, stream: false }, AbortSignal.timeout(120_000));
      const json: any = await res.json().catch(() => null);
      if (!res.ok || !json) throw new Error(`upstream ${res.status}`);
      const text = contentToText(json.choices?.[0]?.message?.content);
      const inT = json.usage?.prompt_tokens ?? estimatePromptTokens(args.messages);
      const outT = json.usage?.completion_tokens ?? estimateTokens(text);
      if (reqRow) await supabaseAdmin.rpc("finalize_request", { _id: reqRow.id, _status: "completed", _http: 200, _in: inT, _out: outT, _est: !json.usage, _latency: Date.now() - started, _error: "" });
      return { text, model: c.alias, tokens: inT + outT };
    } catch (e) {
      lastErr = e instanceof Error ? e.message : String(e);
      if (reqRow) await supabaseAdmin.rpc("finalize_request", { _id: reqRow.id, _status: "failed", _http: 502, _in: 0, _out: 0, _est: true, _latency: Date.now() - started, _error: lastErr });
    }
  }
  throw new Error("All model servers failed: " + lastErr);
}
