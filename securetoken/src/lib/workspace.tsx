import { createContext, useContext } from "react";

export type Workspace = {
  orgId: string;
  orgName: string;
  role: "owner" | "admin" | "member";
  isAdmin: boolean;
  userId: string;
  email: string;
};

export const WorkspaceContext = createContext<Workspace | null>(null);

export function useWorkspace() {
  const w = useContext(WorkspaceContext);
  if (!w) throw new Error("useWorkspace outside workspace");
  return w;
}

export function fmt(n: number | null | undefined) {
  return new Intl.NumberFormat("en-US").format(Number(n ?? 0));
}
