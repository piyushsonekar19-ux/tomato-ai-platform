# Tomato AI Platform — 20-minute walkthrough preparation

## Suggested demo order (20 min)
1. **2 min:** Draw client → gateway → providers; gateway → trace queue → worker → DB; separate control and eval planes.
2. **3 min:** Create a team and key. Show API calls using model auto, then SSE. Explain OpenAI compatibility and passthrough tool call deltas.
3. **3 min:** Inject X-Tomato-Chaos for first provider. Open traces. Explain which attempt failed and fallback provider.
4. **3 min:** Create tiny test budget and show 429. Explain fixed window RPM, reservation and settlement. Demonstrate cache MISS/HIT and team isolation.
5. **3 min:** Explain before-provider PII redaction, topic rule, JSON Schema validation/repair. No input text in request logs.
6. **3 min:** Promote refund_classifier v2; run eval job and compare two versions on two models. Open a completed result.
7. **3 min:** Run the mock refund agent. Show tool result, idempotent refund protection, and trace IDs. Discuss bottlenecks honestly.

## Where does the hot path end?
The hot path ends when the final validated response is returned (or final SSE chunk completes and usage settled). Authentication, limit checks, budget reservations, embedding lookup, policy, provider calls, and settlement are synchronous request requirements. Trace shipping and evaluation jobs are detached. The gateway inserts only metadata into a bounded in-process queue; the shipper pushes to Redis, worker consumes, stores and acknowledges.

## How does the circuit breaker open and close?
Each provider starts closed. A transient failure (429/5xx/timeout) increments consecutive failures. Once threshold is crossed, requests skip that provider until cooldown. After cooldown exactly one half-open probe per process is admitted. On success, reset count and close. If probe fails, reopen. Chaos header simulates a 503 before any external API call for that named provider. Subsequent routes can still succeed through the alternate provider. No retry after SSE material has been emitted; the client sees an upstream error rather than corrupted mixed text.

## How do we stop the cache returning a wrong answer?
Tenant ID and config/request scope are required. Only low-temperature one-user-turn non-streaming text requests are eligible. Never cache tools, schemas, multi-turn prompts, PII, IDs, time-sensitive and personal/account requests. Check ordered critical tokens before vector similarity and enforce threshold, expiry. This is a precision-oriented policy: semantic paraphrases may miss. Exact-equivalence cannot be guaranteed by cosine similarity. Route-level cache opt-out, semantic entailment checks and tighter invalidation would be production extensions.

## Why a reservation rather than charge afterwards?
Two concurrent requests could each see remaining budget and both spend it. Reserve estimated upper-bound tokens/cost in a transaction with per-team lock. Each provider attempt has its own reservation. After response, settle against actual reported input/output token usage and release unused reservation. With cache hits bill zero tokens/cost. Pricing uses configured per-million-token rates multiplied by configurable USD/INR conversion. A missing usage field is explicitly marked estimated, not claimed provider-exact. Real provider invoices may differ.

## What breaks first at 10x traffic?
- Single-process circuit state: distribute breaker probe leases/state in Redis.
- DB-based auth/budget/rate on hot path: pool, cache hashed key metadata with revocation invalidation, use Redis atomic rate limiting, retain durable budget ledger and idempotent reconciliation.
- Linear cache vector scan: pgvector HNSW or separate Qdrant index; benchmark offline/real queries.
- Slow embeddings: prewarm model, batch requests, cache exact lookup before model inference, run separate embedding worker or optimized ONNX runtime.
- Trace volume: dedicated consumer groups, backpressure/drop/lag metrics, database partitions, retention policies.
- Slow or unavailable LLMs: bounded global/provider concurrency, adaptive per-route latency statistics, deadline-based retry budget, circuit breakers with distributed state.
- Real quota/rate limits: budget-aware multi-provider admission and backoff. Do not confuse mock benchmark with provider capacity.

## Files to explain
- config.py: environment, provider metadata and rates
- store.py: SQL schema, transactions, rate and budget reservations, prompt versioning
- gateway.py: orchestration, error shape, streaming and cache, schema repair, trace accounting
- providers.py: HTTP adapters, SSE parser, breaker and model ranking
- guards.py: privacy patterns and JSON validation
- cache.py: 768-dimensional Gemini embeddings (optional 384-dimensional MiniLM), cosine, scope, lexical gates
- traces.py / worker.py: asynchronous export, persistence, eval job loop
- agent.py: strict business rule tool execution; agent calls gateway, not providers
- control.py / static: authenticated operational UI and APIs
- main.py: combined deployment mode
- compose.yaml: multi-service deployments
- tests: offline behavior, including transport mocked via HTTPX.

## Things never to claim in interview
No real-provider credentials were used in the offline development test. One optimized offline 50-stream benchmark reached 49.71 ms overhead p95; an earlier run was 66.62 ms. Do not claim sustained or production p95 performance. Docker, Postgres, Redis, real model costs, real model accuracy and the MCP transport require live verification. Shadow traffic and A/B routing are implemented and tested offline, with both disabled by default to avoid unapproved provider spend. They still require live verification. Explain these as actual trade-offs and improvements rather than making up performance numbers.
