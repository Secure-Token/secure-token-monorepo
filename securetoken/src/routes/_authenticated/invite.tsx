import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { z } from "zod";
import { supabase } from "@/integrations/supabase/client";
import { useWorkspace } from "@/lib/workspace";
import { Button } from "@/components/ui/button";

export const Route = createFileRoute("/_authenticated/invite")({
  validateSearch: (s) => z.object({ token: z.string().optional() }).parse(s),
  head: () => ({ meta: [{ title: "Team invitation — Secure-Token" }, { name: "description", content: "Accept an invitation to join a Secure-Token team." }, { property: "og:title", content: "Team invitation — Secure-Token" }, { property: "og:description", content: "Accept an invitation to join a Secure-Token team." }, { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" }, { name: "robots", content: "noindex" }] }),
  component: InvitePage,
});

function InvitePage() {
  const { token } = Route.useSearch();
  const ws = useWorkspace();
  const navigate = useNavigate();
  const [state, setState] = useState<{ busy?: boolean; error?: string }>({});
  if (!token) return <div className="text-sm text-muted-foreground">This invitation link is incomplete.</div>;
  return (
    <div className="mx-auto max-w-md rounded-md border bg-card p-6">
      <h1 className="text-xl font-semibold">Join a team</h1>
      <p className="mt-2 text-sm text-muted-foreground">You're signed in as <span className="text-foreground">{ws.email}</span>. The invitation must have been sent to this email.</p>
      {state.error && <p className="mt-3 text-sm text-destructive">{state.error}</p>}
      <Button className="mt-4" disabled={state.busy} onClick={async () => {
        setState({ busy: true });
        const { error } = await supabase.rpc("accept_team_invitation", { _token: token });
        if (error) { setState({ error: error.message }); return; }
        navigate({ to: "/teams" });
      }}>{state.busy ? "Joining…" : "Accept invitation"}</Button>
    </div>
  );
}
