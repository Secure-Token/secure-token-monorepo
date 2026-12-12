import { createServerFn } from "@tanstack/react-start";
import { z } from "zod";
import { requireSupabaseAuth } from "@/integrations/supabase/auth-middleware";

function randomHex(bytes: number) {
  const a = new Uint8Array(bytes);
  crypto.getRandomValues(a);
  return [...a].map((b) => b.toString(16).padStart(2, "0")).join("");
}
async function sha256Hex(s: string) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export const createApiKey = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator((d) => z.object({ orgId: z.string().uuid(), name: z.string().trim().min(1).max(60), rpmLimit: z.number().int().min(1).max(10000).nullable() }).parse(d))
  .handler(async ({ data, context }) => {
    const { data: member } = await context.supabase.from("org_members").select("role").eq("org_id", data.orgId).eq("user_id", context.userId).maybeSingle();
    if (!member) throw new Error("Not a member of this organization");
    const key = "sk-st-" + randomHex(24);
    const { supabaseAdmin } = await import("@/integrations/supabase/client.server");
    const { data: row, error } = await supabaseAdmin
      .from("api_keys")
      .insert({ org_id: data.orgId, user_id: context.userId, name: data.name, prefix: key.slice(0, 12), key_hash: await sha256Hex(key), rpm_limit: data.rpmLimit })
      .select("id")
      .single();
    if (error) throw new Error(error.message);
    await supabaseAdmin.from("audit_log").insert({ org_id: data.orgId, actor_user_id: context.userId, api_key_id: row.id, event_type: "admin.key_created", detail: { name: data.name } });
    return { key, id: row.id };
  });

export const revokeApiKey = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator((d) => z.object({ id: z.string().uuid() }).parse(d))
  .handler(async ({ data, context }) => {
    const { data: row, error } = await context.supabase
      .from("api_keys")
      .update({ revoked_at: new Date().toISOString() })
      .eq("id", data.id)
      .select("org_id, name")
      .single();
    if (error) throw new Error(error.message);
    const { supabaseAdmin } = await import("@/integrations/supabase/client.server");
    await supabaseAdmin.from("audit_log").insert({ org_id: row.org_id, actor_user_id: context.userId, api_key_id: data.id, event_type: "admin.key_revoked", detail: { name: row.name } });
    return { ok: true };
  });

export const logAdminAction = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator((d) => z.object({ orgId: z.string().uuid(), action: z.string().max(60), detail: z.record(z.unknown()) }).parse(d))
  .handler(async ({ data, context }) => {
    const { data: isAdmin } = await context.supabase.rpc("is_org_admin", { _org: data.orgId, _uid: context.userId });
    if (!isAdmin) throw new Error("Forbidden");
    const { supabaseAdmin } = await import("@/integrations/supabase/client.server");
    await supabaseAdmin.from("audit_log").insert({ org_id: data.orgId, actor_user_id: context.userId, event_type: `admin.${data.action}`, detail: data.detail as never });
    return { ok: true };
  });

export const testModelServer = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator((d) => z.object({ serverId: z.string().uuid() }).parse(d))
  .handler(async ({ data, context }) => {
    const { data: s, error } = await context.supabase.from("model_servers").select("kind, base_url, api_key_secret_name").eq("id", data.serverId).single();
    if (error || !s) throw new Error("Server not found");
    if (s.kind === "builtin_echo") return { ok: true, models: ["echo"], message: "Built-in test model is always online." };
    const headers: Record<string, string> = {};
    if (s.api_key_secret_name) {
      if (!/^MODEL_KEY_[A-Z0-9_]+$/.test(s.api_key_secret_name)) return { ok: false, models: [], message: "Secret name must start with MODEL_KEY_." };
      const k = process.env[s.api_key_secret_name];
      if (!k) return { ok: false, models: [], message: `Secret ${s.api_key_secret_name} is not set.` };
      headers["authorization"] = `Bearer ${k}`;
    }
    try {
      const res = await fetch(s.base_url.replace(/\/+$/, "") + "/models", { headers });
      if (!res.ok) return { ok: false, models: [], message: `HTTP ${res.status}` };
      const j = (await res.json()) as { data?: { id: string }[] };
      return { ok: true, models: (j.data ?? []).map((m) => m.id).slice(0, 200), message: "Reachable" };
    } catch (e) {
      return { ok: false, models: [], message: (e as Error).message };
    }
  });
