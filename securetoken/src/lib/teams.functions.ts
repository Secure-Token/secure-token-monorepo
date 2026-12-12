import { createServerFn } from "@tanstack/react-start";
import { z } from "zod";
import { requireSupabaseAuth } from "@/integrations/supabase/auth-middleware";
import { resolveRequirement, type LookupResult } from "@/lib/memory/resolve";

/** Creates an invitation and returns a one-time accept link. Permission checks live in the SQL function. */
export const createInvitation = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator((d) =>
    z.object({ teamId: z.string().uuid(), email: z.string().trim().email().max(255), role: z.enum(["admin", "member", "viewer"]), origin: z.string().url() }).parse(d),
  )
  .handler(async ({ data, context }) => {
    const { data: res, error } = await context.supabase.rpc("create_team_invitation", { _team: data.teamId, _email: data.email, _role: data.role });
    if (error) throw new Error(error.message);
    const r = res as { id: string; token: string; registered: boolean };
    const origin = new URL(data.origin).origin;
    return { id: r.id, registered: r.registered, link: `${origin}/invite?token=${encodeURIComponent(r.token)}`, emailSent: false };
  });

/**
 * Submit a requirement for a team project. Team and project are verified on the
 * server via the caller's own session; memory is searched only inside that team.
 */
export const submitRequirement = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator((d) => z.object({ teamId: z.string().uuid(), projectId: z.string().uuid(), requirement: z.string().trim().min(1).max(20000) }).parse(d))
  .handler(async ({ data, context }) => {
    const sb = context.supabase;
    const { data: role } = await sb.rpc("my_team_role", { _team: data.teamId });
    if (!role || role === "viewer") throw new Error("You don't have permission to submit requirements in this team");
    const { data: team } = await sb.from("teams").select("org_id").eq("id", data.teamId).single();
    if (!team) throw new Error("Team not found");

    return resolveRequirement(data.requirement, data.projectId, {
      projectVersion: async () => {
        const { data: p, error } = await sb.from("team_projects").select("version").eq("id", data.projectId).eq("team_id", data.teamId).single();
        if (error || !p) throw new Error("Project not found in this team");
        return p.version;
      },
      lookup: async (fp) => {
        const { data: r, error } = await sb.rpc("memory_lookup", { _team: data.teamId, _project: data.projectId, _fingerprint: fp });
        if (error) throw new Error(error.message);
        return r as unknown as LookupResult;
      },
      callLLM: async (requirement) => {
        const { completeForOrg } = await import("@/lib/gateway/core.server");
        return completeForOrg({
          orgId: team.org_id,
          userId: context.userId,
          sessionId: `team:${data.teamId}`,
          messages: [
            { role: "system", content: "You are a software engineering assistant. Answer the requirement precisely." },
            { role: "user", content: requirement },
          ],
        });
      },
      store: async ({ fp, version, response, model, tokens }) => {
        const { data: id, error } = await sb.rpc("memory_store", {
          _team: data.teamId, _project: data.projectId, _version: version, _fingerprint: fp,
          _requirement: data.requirement, _response: response, _model: model, _tokens: tokens, _ttl_hours: 168,
        });
        if (error) throw new Error(error.message);
        return id as string;
      },
    });
  });
