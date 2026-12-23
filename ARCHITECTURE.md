# Tomato AI Platform — Architecture

## 1. Deployment topology

Tomato is an OpenAI-compatible LLM gateway for multiple product teams, with separate data-plane, control-plane, asynchronous worker and reference-agent modules. The Docker Compose configuration runs the gateway, control plane and worker as distinct processes, with PostgreSQL and Redis. The public assignment demo runs the ASGI apps and a background worker together in a single free Render web service to reduce hosting costs; it uses a separate Neon-hosted Lakebase Postgres database over TLS via a pooled connection and a Render Redis-compatible Key Value resource. This is not the same isolation or availability as the multi-process Compose topology.

```mermaid
flowchart LR
    Teams[Product teams] -->|Bearer API key, OpenAI API| G[Gateway]
    Agent[Refund reference agent] -->|HTTP chat + tools| G
    E[Eval worker] -->|HTTP chat| G
    Admin[Admin dashboard] --> CP[Control plane]
    CP --> P[(PostgreSQL)]
    G --> P
    G -->|Embedding API| Emb[Gemini embeddings]
    G -->|LLM request| LLM1[Gemini]
    G -->|LLM request| LLM2[Groq]
    G -. metadata only .-> Q[Bounded async queue]
    Q --> Redis[(Redis Streams)]
    Redis --> W[Trace worker]
    W --> P
    CP -->|Queue eval job in Postgres| E
    Agent -->|Mock order tools| P
```

## 2. Request lifecycle and hot path

1. `POST /v1/chat/completions` authenticates a hashed API key and updates the per-key fixed-minute RPM counter atomically. A missing or invalid key yields HTTP 401; exceeding the rate limit yields HTTP 429.
2. The gateway parses and validates the OpenAI-style request, resolves prompt templates and variables when requested, and redacts phone, email, Aadhaar and PAN patterns. Team blocked-topic matching happens before provider calls.
3. For safe, eligible deterministic text requests, the cache searches the current team's scoped entries. Exact matches skip embedding calls. Candidate paraphrases require both cosine similarity at the configured threshold and matching ordered critical tokens. An eligible hit has zero provider token usage.
4. The gateway ranks configured providers according to the team's route policy (cheapest, fastest, best quality). An explicit recognized model is preferred; unknown names such as `auto` follow team policy. A monthly budget reservation is made transactionally before attempting provider calls.
5. The selected adapter produces chat completions, tool-call responses or SSE. Upstream transient errors can trigger backoff, retry and fallback. Nonstreaming schema responses are validated and receive at most one repair retry; schema streaming is buffered for validation.
6. Usage is settled against the reservation using provider counts when supplied. Cost is an INR estimate based on configured rates. Output is redacted before release. The gateway enqueues metadata-only trace events without waiting for durable insertion.
7. The async worker persists traces and consumes evaluation jobs. The control plane reads persisted metadata for the dashboard.

The hot path ends when the gateway sends the final response or stream terminator. Authentication, guardrails, cache, budget checks, provider calls and usage settlement are on the request path; consuming queued traces and running evaluations are not. Streaming cannot safely fail over after emitting a partial provider response.

## 3. State, data model and tenant boundaries

| Component | Data |
| --- | --- |
| PostgreSQL | Teams, hashed API keys, rate-window counts, monthly usage and reservations, scoped cache entries and embedding vectors, prompt versions, eval datasets/jobs/results, trace metadata and mock orders |
| Redis-compatible Key Value | Trace stream and consumer group; asynchronous transport between publisher and worker |
| Process memory | Provider breaker state, bounded trace-publishing queue, limited shadow work |
| Render environment | Provider credentials, admin/demo tokens, database and Redis connection strings, model/rate options, evaluation switches |

Tenant identity is resolved from the bearer key rather than trusting a user-provided team ID. Team policy controls budgets, limits, cache parameters and blocked topics. API keys are stored hashed. The admin API requires a distinct admin token. The public evaluation test hooks are intentionally enabled for the assignment and should be disabled afterwards; a production deployment also needs abuse controls.

## 4. Routing, retry and circuit breaking

The router uses configured rates and relative speed/quality rankings (not dynamically learned latency scores). It skips open breakers and handles retryable status codes 429/5xx and timeouts with bounded attempts and exponential backoff. Failed attempts trip the provider's circuit after the failure threshold; the cooldown transitions to half-open and allows a probe. Success closes the circuit; failed probes reopen it. The chaos header is enabled only through the evaluation flag and simulates a provider failure for that request. The breaker is per-process; a horizontally scaled production gateway needs shared state/probe coordination.

## 5. Accounting and semantic cache safety

Budget reservations use database transactions and per-team locks to prevent concurrent requests from independently exhausting a shared balance. Successful responses are settled using provider-reported counts, with estimates labeled when counts are absent. Failed calls without billing metadata cannot be fully reconciled. Embedding cost/quota is not included in the chat ledger.

Cache scope includes the team, model/request parameters and routing policy. Entries expire according to each team's TTL (default 3600 seconds / one hour for new teams) and use its configurable similarity threshold. Existing team settings and cache expiry timestamps are preserved; explicit overrides, including zero to disable caching, remain supported. Sensitive, dynamic, multi-message, high-temperature, streaming, schema and tool requests bypass caching. PII-redacted and chaos requests bypass it as well. Exact matching plus a conservative lexical gate and Gemini embedding similarity reduce wrong-answer risk; semantic similarity is not a proof of equivalence, and false positives remain possible. Cached responses use zero provider tokens. Vectors are currently stored in Postgres JSON text and scanned up to a bounded candidate count, rather than indexed by an ANN vector database.

## 6. Prompt registry, evaluation and refund agent

Prompt versions are persisted; changing the active version is a transactional DB update, not a code deployment. Evaluation jobs are created in PostgreSQL and processed asynchronously by the worker. For each version/model pair the runner invokes the gateway on the dataset, records normalized exact-match accuracy, latency, estimated cost and actual model, and marks a model-pinned fallback incorrect. The seeded four-case comparison of v1 and v2 across Gemini and Groq was executed against real providers; its results are in README.md.

The reference agent only invokes language models through the gateway. It has mock `get_order` and `issue_refund` tools, a bounded tool iteration loop, and returns gateway trace IDs. The refund tool verifies prior lookup, explicit authorization, eligibility, and existing refund state under a database lock. No real order or payment system is connected.

## 7. Observability, security and reliability

Trace metadata contains routing, provider/model, attempts, latency, input/output tokens, INR estimate, cache hit, fallback and status. Request prompts, full outputs and API keys are not persisted in traces. The publisher uses a bounded queue so trace-store I/O does not block provider calls. Redis Streams are consumed asynchronously with idempotent trace insertion; a DB spool is available if Redis is unavailable. Queue overflow or process termination before publication can still lose traces; production should alert on dropped traces and use a stronger outbox strategy. The dashboard calculates p50/p95 latency, error rate, spend by team and hit rate using stored traces. Provider credentials remain in environment variables, not the public GitHub repo. Blocked-topic checking and PII patterns are not a substitute for a full production safety classifier or Hindi NER.

## 8. What breaks at 10× traffic?

Potential bottlenecks include synchronous SQL budget/rate transactions, bounded vector scans, remote embedding latency, one provider connection pool, per-process circuit state, background worker throughput and the limited memory/CPU of the free web instance. Improvements: shared Redis rate limits/cache/breakers, token-aware budget reservation with reconciliation, pgvector ANN indices, independent scalable workers, queue-depth/drop alerts, distributed tracing, load shedding and capacity testing with realistic traffic. This demo trades production resilience for a low-cost testable implementation.

The original Render free database expired after a 30-day trial; it was migrated on December 22, 2026, to the Neon free plan (Oregon, PostgreSQL 18). The same public application URL and previous data were preserved, and both providers, chaos fallback, SSE and newly persisted traces were verified after switching. Neon Free has no fixed trial expiry but enforces compute/egress/storage quotas; idle compute can suspend and Render free web instances can sleep. Do not infer production availability or continuous uptime from a successful smoke test.

## 9. Public evaluator dashboard

The public root page serves a restricted dashboard; the private admin page remains at `/admin`. The new `/api/demo/snapshot` endpoint returns a cached, bounded aggregate of recent gateway metrics, provider configuration names, public classifier version metadata, historical demo eval metrics and allowlisted fictional order fields. Only the dedicated public demo team's trace metadata is exposed; tenant IDs, key prefixes, prompts and arbitrary case outputs are omitted. GET requests do not call providers.

The demo eligibility endpoint accepts only four fixed mock order IDs. It derives a separate server-only gateway key from the deployment's existing demo secret, persists only its hash in the key table, and uses a dedicated team budget (₹5/month and 100,000 tokens). A transactional quota table with an advisory lock limits global runs to two per minute, 12 per UTC day, and 60 per UTC month. The read-only agent has only the lookup tool and explicitly rejects any attempted mutation. All admin routes retain the original bearer-token dependency. The shared demo capacity can be exhausted by other visitors; this is an intentional bounded-cost trade-off. Disable anonymous access with PUBLIC_DEMO_ENABLED=0.

## 10. Code map

- `tomato/gateway.py`: OpenAI-compatible routes, request lifecycle, accounting, streaming, trace metadata.
- `tomato/providers.py`: provider HTTP adapters, route policy, retry/fallback and circuit breaker.
- `tomato/store.py`: schema, keys, transactional usage and prompt promotions.
- `tomato/cache.py`, `tomato/guards.py`: embeddings, tenant-scoped cache, PII/topic checks and schema validation.
- `tomato/traces.py`, `tomato/worker.py`: async publisher, trace consumption and eval jobs.
- `tomato/control.py`, `static/`: admin API and dashboard.
- `tomato/public_demo.py`, `static/demo.*`: restricted anonymous dashboard and bounded read-only agent.
- `tomato/agent.py`: mock order/refund tool loop over gateway HTTP.
- `tomato/main.py`: combined ASGI app and background worker lifecycle.
- `Dockerfile`, `compose.yaml`, `render.yaml`: deployment configurations.
- `tests/`, `scripts/check_live.py`, `scripts/load_test.py`: offline tests, live smoke test, and benchmark.
- `WALKTHROUGH.md`: interview preparation.

Optional A/B and shadow paths are implemented but disabled by default to avoid consuming real provider quota. Their offline results are not claims of live production behavior; MCP transport is not publicly deployed. The recorded concurrent-stream benchmark used mock upstreams; its p95 is not a guarantee for the free Render service.
