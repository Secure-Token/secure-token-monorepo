import { api } from "./api";

/** One stoppable request that waits on a model (chat reply, spec analysis, re-evaluation).
 *  The server makes the X-ST-Run-Id current for the request; stopping aborts the fetch here and tells the server,
 *  which abandons the in-flight model call and records it as CANCELLED. */
export type Run = {
  id: string;
  init: { signal: AbortSignal; headers: Record<string, string> };
  stop: () => Promise<void>;
};

export function newRun(): Run {
  const id = typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const controller = new AbortController();
  return {
    id,
    init: { signal: controller.signal, headers: { "X-ST-Run-Id": id } },
    stop: async () => {
      try {
        await api(`/api/v1/runs/${id}/cancel`, { method: "POST" });
      } catch {
        /* the request may already have finished */
      }
      controller.abort();
    },
  };
}

/** True when a fetch failed because the user pressed Stop. */
export function wasStopped(error: unknown): boolean {
  return (error instanceof DOMException && error.name === "AbortError")
    || (error instanceof Error && error.message.startsWith("STOPPED"));
}
