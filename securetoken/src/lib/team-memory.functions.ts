import { createServerFn } from "@tanstack/react-start";
import { z } from "zod";
import { requireSupabaseAuth } from "@/integrations/supabase/auth-middleware";
import { redactSecrets } from "@/lib/gateway/translate";

export const saveExecutionRecord = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator((input) => z.object({ teamId: z.string().uuid(), projectId: z.string().uuid(), conversationId: z.string().uuid().nullable(),
    command: z.string().trim().min(1).max(4000), output: z.string().max(200000), exitCode: z.number().int() }).parse(input))
  .handler(async ({ data, context }) => {
    const redacted = redactSecrets([{ role: "user", content: data.command }, { role: "assistant", content: data.output }]).messages;
    const { data: id, error } = await context.supabase.rpc("save_team_execution", {
      _team: data.teamId, _project: data.projectId, _conversation: data.conversationId as unknown as string,
      _command: String(redacted[0]?.content ?? ""), _output: String(redacted[1]?.content ?? ""), _exit: data.exitCode,
    });
    if (error) throw new Error(error.message);
    return { id };
  });