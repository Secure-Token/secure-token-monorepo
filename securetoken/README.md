# API Nexus Hub

Task 1: API Gateway, Universal IDE Proxy, and Token Metering

Build the foundational routing and metering infrastructure (Layer 1 & 2).

OpenAI-Compatible Proxy: Create a proxy service that translates incoming requests from any IDE or CLI into the formats required by OpenAI, Anthropic, or other providers.

Authentication & Limits: Implement an OAuth-based authentication system that issues virtual per-developer API keys. Securely store actual provider keys in a secret manager. Implement rate limiting (per-user/org limits and daily budgets).

Token Metering: Build a real-time token tracking service that captures input/output tokens from provider API responses (including streaming chunks) and ties them to the user, session, and specific request.

Immutable Logging: Establish an append-only audit log for all requests, routing decisions, and policy blocks.

This project was built with [Lovable](https://lovable.dev).

**Live app**: https://securetoken.lovable.app

## Build with Lovable

Continue developing this project in the [Lovable editor](https://lovable.dev/projects/e498d328-1853-40f4-bf7a-5d35479c3b0f).

- **Ship faster**: describe what you want to build and Lovable handles the code.
- **Stay in sync**: every change made in Lovable is committed straight to this repository.
- **Full ownership**: this code is yours. Push to `main` on GitHub and your changes sync back into Lovable, ready for your next prompt.

## Development

Prefer working locally? You need Node.js and npm — [install with nvm](https://github.com/nvm-sh/nvm#installing-and-updating).

```sh
git clone <this-repository-url>
cd <repository-name>
npm i
npm run dev
```
