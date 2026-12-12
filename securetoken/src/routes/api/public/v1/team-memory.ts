import { createFileRoute } from "@tanstack/react-router";

export const Route = createFileRoute("/api/public/v1/team-memory")({ server: { handlers: {
  OPTIONS: async () => (await import("@/lib/gateway/core.server")).corsPreflight(),
  GET: async ({ request }) => (await import("@/lib/gateway/core.server")).handleTeamMemory(request),
  POST: async ({ request }) => (await import("@/lib/gateway/core.server")).handleTeamMemory(request),
} } });