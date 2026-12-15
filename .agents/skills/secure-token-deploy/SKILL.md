---
name: secure-token-deploy
description: Deploy, restart, and diagnose the Secure-Token laptop pilot or adapt its Docker, Tailscale, Kubernetes, and Terraform deployment artifacts.
---

# Deploy

Read [operations](../../../secure-token-rust/docs/handbook/operations.md). For the existing laptop, use the [Windows runbook](../../../secure-token-rust/docs/windows-pilot.md) and retain the project namespace, volumes and parameter files.

Verify Docker/WSL, model reachability from the API network, readiness, private HTTPS and scoped inference separately. Publish the gateway to the intended private network only. Check Ollama, Qdrant and Postgres health according to the symptom. Confirm a second authorized device before declaring remote onboarding verified.

The sample cloud files require an approved environment, secret injection, database and vector services, network policy and a reachable authenticated model. Check cost authorization before provisioning services. Record any local-only choices and separate pilot verification from cloud rollout.
