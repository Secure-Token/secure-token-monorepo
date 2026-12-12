import { supabaseAdmin } from "@/integrations/supabase/client.server";
import type { MemoryScope } from "./session";

export async function teamMemoryOperation(keyId: string, scope: MemoryScope, action: "prepare" | "lookup" | "save", payload: Record<string, unknown> = {}) {
  const { data, error } = await supabaseAdmin.rpc("gateway_team_memory", {
    _key: keyId, _team: scope.teamId, _project: scope.projectId, _action: action, _payload: payload as never,
  });
  if (error) throw new Error(error.message);
  return data as { version: number; hit?: boolean; memory_id?: string; response?: string; model?: string; conversation_id?: string };
}