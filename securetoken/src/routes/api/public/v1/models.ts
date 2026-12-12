import { createFileRoute } from "@tanstack/react-router";

export const Route = createFileRoute("/api/public/v1/models")({
  server: {
    handlers: {
      OPTIONS: async () => (await import("@/lib/gateway/core.server")).corsPreflight(),
      GET: async ({ request }) => {
        const { handleModels } = await import("@/lib/gateway/core.server");
        return handleModels(request);
      },
    },
  },
});
