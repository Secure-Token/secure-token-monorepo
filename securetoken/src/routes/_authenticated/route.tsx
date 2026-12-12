import { createFileRoute, Link, Outlet, useNavigate } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { Activity, BookOpen, BrainCircuit, Cpu, Gauge, KeyRound, LogOut, ScrollText, Users } from "lucide-react";
import { supabase } from "@/integrations/supabase/client";
import { useAuth } from "@/hooks/use-auth";
import { WorkspaceContext, type Workspace } from "@/lib/workspace";

export const Route = createFileRoute("/_authenticated")({
  ssr: false,
  component: Shell,
});

const nav = [
  { to: "/dashboard", label: "Live usage", icon: Activity },
  { to: "/keys", label: "API keys", icon: KeyRound },
  { to: "/models", label: "Models", icon: Cpu },
  { to: "/limits", label: "Limits", icon: Gauge },
  { to: "/teams", label: "Teams", icon: Users },
  { to: "/response-memory", label: "Response Memory", icon: BrainCircuit },
  { to: "/team-memory", label: "Team Memory", icon: BookOpen },
  { to: "/audit", label: "Audit log", icon: ScrollText },
  { to: "/setup", label: "IDE setup", icon: BookOpen },
] as const;

function Shell() {
  const { session, loading } = useAuth();
  const navigate = useNavigate();
  const [ws, setWs] = useState<Workspace | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!loading && !session) navigate({ to: "/auth" });
  }, [loading, session, navigate]);

  useEffect(() => {
    if (!session) return;
    (async () => {
      const { data: orgId, error } = await supabase.rpc("ensure_workspace");
      if (error || !orgId) return setErr(error?.message ?? "Could not load workspace");
      const [{ data: org }, { data: mem }] = await Promise.all([
        supabase.from("organizations").select("name").eq("id", orgId).single(),
        supabase.from("org_members").select("role").eq("org_id", orgId).eq("user_id", session.user.id).single(),
      ]);
      const role = (mem?.role ?? "member") as Workspace["role"];
      setWs({ orgId, orgName: org?.name ?? "Workspace", role, isAdmin: role !== "member", userId: session.user.id, email: session.user.email ?? "" });
    })();
  }, [session]);

  if (err) return <div className="p-10 text-destructive">{err}</div>;
  if (!ws) return <div className="flex min-h-screen items-center justify-center font-mono text-sm text-muted-foreground">loading workspace…</div>;

  return (
    <WorkspaceContext.Provider value={ws}>
      <div className="flex min-h-screen">
        <aside className="hidden w-60 shrink-0 flex-col border-r bg-sidebar md:flex">
          <div className="border-b px-5 py-4">
            <div className="flex items-center gap-2 font-mono text-sm">
              <span className="inline-block h-2.5 w-2.5 rounded-full bg-primary" /> secure-token
            </div>
            <div className="mt-2 truncate text-xs text-muted-foreground">{ws.orgName}</div>
          </div>
          <nav className="flex-1 space-y-0.5 p-3">
            {nav.map((n) => (
              <Link
                key={n.to}
                to={n.to}
                className="flex items-center gap-2.5 rounded-md px-3 py-2 text-sm text-sidebar-foreground hover:bg-sidebar-accent"
                activeProps={{ className: "bg-sidebar-accent text-sidebar-accent-foreground" }}
              >
                <n.icon className="h-4 w-4" /> {n.label}
              </Link>
            ))}
          </nav>
          <div className="border-t p-3">
            <div className="truncate px-3 text-xs text-muted-foreground">{ws.email}</div>
            <div className="px-3 font-mono text-[10px] uppercase text-primary">{ws.role}</div>
            <button
              onClick={() => supabase.auth.signOut()}
              className="mt-2 flex w-full items-center gap-2 rounded-md px-3 py-2 text-sm text-muted-foreground hover:bg-sidebar-accent"
            >
              <LogOut className="h-4 w-4" /> Sign out
            </button>
          </div>
        </aside>
        <div className="flex min-w-0 flex-1 flex-col">
          <div className="flex gap-1 overflow-x-auto border-b p-2 md:hidden">
            {nav.map((n) => (
              <Link key={n.to} to={n.to} className="whitespace-nowrap rounded px-3 py-1.5 text-xs" activeProps={{ className: "bg-accent" }}>
                {n.label}
              </Link>
            ))}
          </div>
          <main className="mx-auto w-full max-w-6xl flex-1 p-6 md:p-10">
            <Outlet />
          </main>
        </div>
      </div>
    </WorkspaceContext.Provider>
  );
}
