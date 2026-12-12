import { createFileRoute, Link } from "@tanstack/react-router";
import { ArrowRight, Gauge, KeyRound, Route as RouteIcon, ScrollText, ShieldCheck, Cpu } from "lucide-react";
import { Button } from "@/components/ui/button";

export const Route = createFileRoute("/")({
  head: () => ({
    meta: [
      { title: "Secure-Token — Token insurance for open-source AI coding agents" },
      { name: "description", content: "One OpenAI-compatible gateway for your IDE and CLI agents running open-source models. Virtual keys, rate limits, real-time token metering and a tamper-evident audit log." },
      { property: "og:title", content: "Secure-Token — Token insurance for AI coding agents" },
      { property: "og:description", content: "Gateway, metering and audit for open-source AI coding agents." },
      { property: "og:type", content: "website" },
      { name: "twitter:card", content: "summary_large_image" },
    ],
  }),
  component: Landing,
});

const features = [
  { icon: RouteIcon, title: "Universal IDE proxy", body: "OpenAI and Anthropic compatible endpoints. Point Continue, Cline, aider or any CLI at one URL." },
  { icon: Cpu, title: "Open-source models only", body: "Route to your own Ollama or vLLM servers running Qwen, DeepSeek, Llama. No per-token provider bills." },
  { icon: KeyRound, title: "Virtual developer keys", body: "Per-developer keys, stored hashed, revocable in one click. Real server credentials never leave the gateway." },
  { icon: Gauge, title: "Real-time metering", body: "Input and output tokens captured from every response, including streams, tied to user, session and request." },
  { icon: ShieldCheck, title: "Limits and policy", body: "Requests per minute, daily budgets and secret redaction stop runaway agents before they burn tokens." },
  { icon: ScrollText, title: "Tamper-evident audit", body: "Append-only, hash-chained log of every request, routing decision and policy block." },
];

function Landing() {
  return (
    <div className="min-h-screen">
      <header className="mx-auto flex max-w-6xl items-center justify-between px-6 py-5">
        <div className="flex items-center gap-2 font-mono text-sm">
          <span className="inline-block h-2.5 w-2.5 rounded-full bg-primary" />
          secure-token
        </div>
        <Button asChild variant="outline" size="sm">
          <Link to="/auth">Sign in</Link>
        </Button>
      </header>

      <section className="grid-bg border-y">
        <div className="mx-auto max-w-6xl px-6 py-24">
          <p className="font-mono text-xs uppercase tracking-[0.2em] text-primary">Layer 1 + 2 · Gateway &amp; metering</p>
          <h1 className="mt-4 max-w-3xl text-5xl font-semibold leading-[1.05] tracking-tight md:text-6xl">
            Every token your agents spend, metered and insured.
          </h1>
          <p className="mt-6 max-w-2xl text-lg text-muted-foreground">
            Secure-Token sits between your IDE and your open-source models. It authenticates developers, enforces budgets,
            counts every token and keeps an audit trail you can prove.
          </p>
          <div className="mt-8 flex flex-wrap gap-3">
            <Button asChild size="lg">
              <Link to="/auth">
                Open the console <ArrowRight className="ml-1 h-4 w-4" />
              </Link>
            </Button>
          </div>
          <pre className="mt-12 max-w-2xl overflow-x-auto rounded-md border bg-card p-4 font-mono text-xs leading-relaxed text-muted-foreground">
{`$ export OPENAI_BASE_URL=https://<your-app>/api/public/v1
$ export OPENAI_API_KEY=sk-st-••••••••••••
$ aider --model openai/auto
`}<span className="text-primary">{`→ routed to qwen2.5-coder:32b · 1,284 in / 612 out · logged`}</span>
          </pre>
        </div>
      </section>

      <section className="mx-auto grid max-w-6xl gap-px overflow-hidden px-6 py-20 md:grid-cols-3">
        {features.map((f) => (
          <div key={f.title} className="border-l border-t p-6">
            <f.icon className="h-5 w-5 text-primary" />
            <h3 className="mt-4 font-medium">{f.title}</h3>
            <p className="mt-2 text-sm text-muted-foreground">{f.body}</p>
          </div>
        ))}
      </section>

      <footer className="border-t py-8 text-center font-mono text-xs text-muted-foreground">secure-token · quality-aware token protection</footer>
    </div>
  );
}
