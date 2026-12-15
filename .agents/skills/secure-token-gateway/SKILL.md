---
name: secure-token-gateway
description: Work on Secure-Token model API compatibility, Cline or CLI integration, OpenAI and Anthropic translation, and streaming behavior.
---

# Gateway

Read [gateway and API](../../../secure-token-rust/docs/handbook/gateway-api.md). Check both /v1 and /api/public/v1 when changing routes. Keep protocol rules in st-gateway protocol.rs and the I/O pipeline in lib.rs. Preserve request IDs and supported response shapes for existing callers.

Probe an ordinary call and a streamed call, including usage and completion events. A stream can send text before upstream completion. Keep partial delivery distinct from success and restrict fallback to the phase before a committed response. Check scope, alias and origin with the real client configuration.

For Cline, verify the OpenAI Compatible provider, gateway endpoint and custom project headers in the intended workspace. Distinguish HTTP/SSE verification from an actual IDE task.
