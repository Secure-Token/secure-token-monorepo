import { createFileRoute } from "@tanstack/react-router";
import { PageHeader } from "@/components/page-header";

export const Route = createFileRoute("/_authenticated/setup")({
  head: () => ({ meta: [{ title: "IDE setup — Secure-Token" }, { name: "description", content: "Connect IDEs and CLIs to the gateway." }, { property: "og:title", content: "IDE setup — Secure-Token" }, { property: "og:description", content: "Connect open-source model sessions and Team Memory to your IDE." }, { property: "og:type", content: "website" }, { name: "twitter:card", content: "summary" }] }),
  component: SetupPage,
});

function Block({ title, code }: { title: string; code: string }) {
  return (
    <div className="rounded-md border bg-card">
      <div className="border-b px-4 py-2 font-mono text-[11px] uppercase tracking-wider text-muted-foreground">{title}</div>
      <pre className="overflow-x-auto p-4 font-mono text-xs leading-relaxed">{code}</pre>
    </div>
  );
}

function SetupPage() {
  const base = typeof window !== "undefined" ? `${window.location.origin}/api/public/v1` : "/api/public/v1";
  return (
    <div>
      <PageHeader title="IDE setup" sub="Point any OpenAI- or Anthropic-compatible tool at the gateway with your sk-st key. Use model 'auto' to let the router choose." />
      <div className="space-y-4">
        <Block title="Base URL" code={base} />
        <Block title="curl" code={`curl ${base}/chat/completions \\
  -H "Authorization: Bearer sk-st-YOUR_KEY" \\
  -H "Content-Type: application/json" \\
  -H "X-Session-Id: my-feature-branch" \\
  -d '{"model":"auto","stream":true,"messages":[{"role":"user","content":"Write a Python fizzbuzz"}]}'`} />
        <Block title="VS Code · Continue (config.yaml)" code={`models:
  - name: Secure-Token
    provider: openai
    model: auto
    apiBase: ${base}
    apiKey: sk-st-YOUR_KEY`} />
        <Block title="Team Memory · request headers" code={`X-Team-Id: <team ID from Team Memory>
X-Project-Id: <project ID from Team Memory>
X-Team-Memory: reuse
X-Session-Id: my-feature-branch

# reuse: save turns and reuse matching complete text answers
# capture: save turns without reading cached answers
# omit team headers to keep the standard gateway behavior`} />
        <Block title="Team Memory · records API" code={`GET ${base}/team-memory
Authorization: Bearer sk-st-YOUR_KEY
X-Team-Id: <team ID>
X-Project-Id: <project ID>

POST ${base}/team-memory
Content-Type: application/json
Authorization: Bearer sk-st-YOUR_KEY
X-Team-Id: <team ID>
X-Project-Id: <project ID>
{"command":"bun test","output":"Tests passed","exitCode":0,"conversationId":null}`} />
        <Block title="Cline / Roo · OpenAI Compatible" code={`Base URL: ${base}
API Key:  sk-st-YOUR_KEY
Model ID: auto   (or any alias from the Models page)`} />
        <Block title="aider / OpenAI SDK" code={`export OPENAI_API_BASE=${base}
export OPENAI_API_KEY=sk-st-YOUR_KEY
aider --model openai/auto`} />
        <Block title="Anthropic-style CLIs" code={`export ANTHROPIC_BASE_URL=${base.replace(/\/v1$/, "")}
export ANTHROPIC_API_KEY=sk-st-YOUR_KEY
# requests to /v1/messages are translated and served by your open-source models`} />
        <Block title="Run an open-source model server (Ollama)" code={`ollama pull qwen2.5-coder:7b
OLLAMA_HOST=0.0.0.0 ollama serve
# expose it, e.g.: cloudflared tunnel --url http://localhost:11434
# then add server  https://<tunnel>/v1  on the Models page, model qwen2.5-coder:7b`} />
      </div>
    </div>
  );
}
