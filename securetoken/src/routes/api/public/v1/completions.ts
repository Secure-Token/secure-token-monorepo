import { createFileRoute } from "@tanstack/react-router";

export const Route = createFileRoute("/api/public/v1/completions")({
  server: {
    handlers: {
      OPTIONS: async () => (await import("@/lib/gateway/core.server")).corsPreflight(),
      POST: async ({ request }) => {
        const { handleGateway } = await import("@/lib/gateway/core.server");
        return handleGateway(request, "completions");
      },
    },
  },
});
