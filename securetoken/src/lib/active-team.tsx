import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { supabase } from "@/integrations/supabase/client";
import { useWorkspace } from "@/lib/workspace";
import type { TeamRole } from "@/lib/memory/resolve";

export type MyTeam = { id: string; name: string; description: string | null; role: TeamRole; memberCount: number; created_at: string };

const KEY = "st.activeTeam";

export function useMyTeams() {
  const ws = useWorkspace();
  return useQuery({
    queryKey: ["my-teams", ws.userId],
    queryFn: async (): Promise<MyTeam[]> => {
      const { data: mine, error } = await supabase.from("team_members").select("team_id, role").eq("user_id", ws.userId).eq("status", "active");
      if (error) throw error;
      if (!mine?.length) return [];
      const ids = mine.map((m) => m.team_id);
      const [{ data: teams }, { data: members }] = await Promise.all([
        supabase.from("teams").select("id, name, description, created_at").in("id", ids).order("created_at"),
        supabase.from("team_members").select("team_id").in("team_id", ids).eq("status", "active"),
      ]);
      return (teams ?? []).map((t) => ({
        ...t,
        role: mine.find((m) => m.team_id === t.id)!.role as TeamRole,
        memberCount: (members ?? []).filter((m) => m.team_id === t.id).length,
      }));
    },
  });
}

/** Active team selection is a UI preference only; every server call re-checks membership. */
export function useActiveTeam(teams: MyTeam[] | undefined) {
  const [id, setId] = useState<string | null>(null);
  useEffect(() => setId(localStorage.getItem(KEY)), []);
  const valid = teams?.find((t) => t.id === id) ?? teams?.[0] ?? null;
  const select = (next: string) => {
    localStorage.setItem(KEY, next);
    setId(next);
  };
  return { team: valid, select };
}
