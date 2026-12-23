# Tomato AI Platform
An internal, OpenAI-compatible LLM gateway with tenant controls, provider resilience, semantic caching, privacy guardrails, prompt versions, evaluation jobs, traces, and a mock refund-resolution agent.

**Provider status:** Google Gemini and Groq are the two selected independent LLM providers. Gemini 3.5 Flash-Lite and Groq GPT-OSS 120B are the defaults, configurable for account availability. Both adapters are configured via environment variables, not committed credentials. Both providers were verified via the deployed gateway on December 22, 2026. No API key is stored in this repository.

**Submission status:** deployed and smoke-tested with both real providers. The public GitHub repository was created after the brief unlocked. The project is intentionally not wired to any real order or payment system.

**Live demo:** [https://tomato-ai-ftie.onrender.com](https://tomato-ai-ftie.onrender.com) — free Render web service and Redis-compatible Key Value, with Neon-hosted Lakebase Postgres on its free plan. The admin token is privately available in the Render environment dashboard; no secrets belong in this repository. Free web and database compute can sleep, and free-tier quotas apply.

### Database migration (December 22, 2026)
The original free Render PostgreSQL instance was due to expire January 21, 2027, before the January 31 availability requirement. Migrated all 12 application tables to Neon (Oregon, PostgreSQL 18, free organization) before changing only the Render `DATABASE_URL` secret. All table row counts and per-row contents matched, including 9 teams, 9 API key hashes, 34 traces, 2 prompt versions, 1 evaluation run and 4 mock orders. The app URL and other credentials are unchanged. Subsequent live requests created a new team and three new traces in Neon (10 teams, 37 traces after checks), confirmed both real providers, fallback in either chaos scenario, and SSE completion. Prompt v2 and the historical eval remain active/available. The old database is left untouched as a short-term rollback source until expiry. Neon has no fixed trial expiry on the free plan, but usage quotas and cold starts remain; no guarantee of uninterrupted availability.

### Live acceptance checks (December 22, 2026)
- `/health`, provider discovery, and team-key creation returned HTTP 200.
- Real Gemini and Groq chat completions and function tool calls worked; both explicit provider failures returned successful responses via the alternate provider. SSE ended with `[DONE]`.
- Zero budget and zero RPM returned distinct 429 codes; a blocked topic returned 400. The semantic cache served an exact repeat and a paraphrase with zero provider tokens, while another team missed. JSON schema output returned valid JSON.
- Async traces persisted to PostgreSQL; admin metrics returned latency, error rate, cache hit rate and spend. The refund agent looked up TOM-1001 via the live gateway and correctly explained its eligibility, without issuing a refund.
- A real 2×2 evaluation over the four seeded refund cases completed. These are small demo results, not claims of general model accuracy. Costs are gateway estimates based on configured provider rates, not provider invoices.

| Prompt | Model | Accuracy | Mean latency (ms) | Cost (INR) |
|---|---|---:|---:|---:|
| v1 | Gemini 3.5 Flash-Lite | 75% | 613.3 | 0.0041225 |
| v1 | Groq GPT-OSS 120B | 75% | 354.9 | 0.0311219 |
| v2 | Gemini 3.5 Flash-Lite | 100% | 653.0 | 0.0046240 |
| v2 | Groq GPT-OSS 120B | 100% | 320.8 | 0.0369767 |

Promoted v2 through the admin endpoint and verified it became active without a redeploy. JSON-schema validation was exercised live; forced schema repair and actual refund mutation were covered locally rather than forced on the public demo. The benchmark below uses mock upstreams; no 50-concurrent real-provider load test was performed.

## Quick start (offline)
Python 3.12 recommended. On Windows use PowerShell in the extracted project folder.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python scripts/run_local.py
```

Linux/macOS: `python3 -m venv .venv && source .venv/bin/activate`, then the same install/start commands. Open http://127.0.0.1:8000 for the public demo, or http://127.0.0.1:8000/admin with token `local-admin`. **Mock provider mode is exclusively for offline testing**. The proxy returns explicitly mock responses, including fake token counts, and does not contact Gemini or Groq.

## Real provider configuration
1. Obtain a Google AI Studio Gemini API key and a Groq API key in your own accounts.
2. Copy `.env.example` to `.env`. Set both keys, your own strong admin and demo secrets, accurate model names and account-specific USD token rates. Do not push `.env`.
3. For local real mode, use the Gemini embedding endpoint (`EMBEDDING_BACKEND=gemini`). Optionally install `pip install -r requirements-embeddings.txt` for local Sentence Transformers. To start on Linux/macOS: `set -a; source .env; set +a; uvicorn tomato.main:app --host 0.0.0.0 --port 8000`. On Windows load the environmental variables in PowerShell or run with `uvicorn tomato.main:app --env-file .env --port 8000` (uvicorn standard includes dotenv). Set `GATEWAY_URL=http://127.0.0.1:8000`.
4. Check providers and run `python scripts/check_live.py http://127.0.0.1:8000`. Both real keys and supported models must be valid. Depending on provider availability, adjust `GEMINI_MODEL`, `GROQ_MODEL` and rates. Google Gemini's compatibility endpoint is `https://generativelanguage.googleapis.com/v1beta/openai/`; Groq's is `https://api.groq.com/openai/v1`. The Gemini default uses the current Flash-Lite model because new projects may have restricted access to the older 2.5 model. See their official compatibility docs: [Gemini](https://ai.google.dev/gemini-api/docs/openai), [Groq](https://console.groq.com/docs/openai), [Groq models](https://console.groq.com/docs/models).
5. Verify the dashboard's agent and eval run against **real** APIs. Provider counts are used as returned; prices are configurable estimates in INR, not reconciled invoices.

## Multiple-service deployment
`docker compose up --build` starts:
- Gateway :8000 (data plane)
- Control console :8001 (admin UI and reference app)
- Worker (trace and eval consumers)
- PostgreSQL (teams, usage, prompts, traces, cache vectors)
- Redis (durable trace queue)

The lean Docker image uses Gemini’s 768-dimensional semantic embedding API and avoids heavyweight PyTorch dependencies. Set `GEMINI_API_KEY` securely. Exact text cache hits skip the embedding request. Local Sentence Transformers is optional via its separate requirements file; hash embedding mode is only an offline fallback. Remote embedding quota/cost is not included in the chat-token budget ledger. The reference app and eval runner call the gateway over HTTP.

**One public URL option:** `tomato.main:app` combines the ASGI gateway and control apps with their original paths, starts a separate background task for workers, and uses the same database and Redis. Use this when hosting a single public service; for service isolation use Compose or independent managed services.

### Deployment checklist
- Create a new **public** GitHub repo named `tomato-ai-platform` after the brief unlocked. Do not initialize it with a README. From the extracted project:
```bash
git init
git add .
git commit -m "Build Tomato AI platform"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/tomato-ai-platform.git
git push -u origin main
```
- Deploy through a Docker-compatible provider. A Render Blueprint example is included (`render.yaml`); validate current plans and hosting costs before approving infrastructure. It provisions a free web service and Redis; provision a separate Neon free PostgreSQL project (choose a region close to the app) first, then enter its TLS-enabled pooled connection string as the `DATABASE_URL` secret in Render. The running demo's existing Blueprint has auto-sync paused; do not reapply it without reviewing the resource plan. Free resources may sleep or restart, and Neon enforces monthly compute, network and storage quotas. Set both provider secrets through its dashboard. For a single web service use `GATEWAY_URL=http://127.0.0.1:<PORT>` (Render defaults to 10000). The admin secret is only for evaluator/demo access; never commit it.
- If using a reverse proxy, disable buffering for SSE.
- Ensure `MOCK_PROVIDERS=0`, `EMBEDDING_BACKEND=gemini`, and `ENABLE_EVAL_HOOKS=1` for the evaluation link. The test hooks intentionally create teams without an admin key when enabled; disable after evaluation and restrict exposure / protect against quota abuse.
- Run `python scripts/check_live.py https://YOUR_HOST` from a local terminal. Run one real eval and a real refund demo in the UI, and verify they appear in traces. Submit the public URL and repository URL to the evaluator; share the admin token through an approved private submission channel if required.
- Docker, managed Postgres, Redis and real external providers were not available in the offline execution environment. Verify those on the selected host before submission.

## Required API contract
```bash
curl -X POST http://localhost:8000/api/eval/team -H 'Content-Type: application/json' -d '{"rpm":30,"budget_inr":25,"blocked_topics":["politics"]}'
curl http://localhost:8000/api/eval/providers
curl -X POST http://localhost:8000/v1/chat/completions -H "Authorization: Bearer YOUR_TEAM_KEY" -H 'Content-Type: application/json' -d '{"model":"auto","messages":[{"role":"user","content":"Explain photosynthesis"}],"temperature":0}'
curl -N -X POST http://localhost:8000/v1/chat/completions -H "Authorization: Bearer YOUR_TEAM_KEY" -H 'Content-Type: application/json' -H 'X-Tomato-Chaos: fail-provider=gemini' -d '{"model":"auto","stream":true,"stream_options":{"include_usage":true},"messages":[{"role":"user","content":"Say hello"}]}'
```
Use `http://localhost:8001` for the control plane in Compose; the combined mode is all on 8000. On Windows PowerShell use `curl.exe`.

## Engineering design
```mermaid
flowchart LR
    Client --> Gateway
    Agent --> Gateway
    EvalWorker --> Gateway
    Gateway --> Limits[Auth / RPM / Budget]
    Limits --> Guards[Redaction / Topics]
    Guards --> Cache[Scoped embedding cache]
    Cache --> Router[Policy / Breakers]
    Router --> Gemini
    Router --> Groq
    Gateway -.metadata only.-> Queue[Redis Stream]
    Queue --> TraceWorker --> TraceStore[(Postgres)]
    Admin --> Control --> DB[(Postgres control data)]
    Gateway --> DB
    Control --> EvalWorker
```
The hot path includes auth, fixed-window key rate limit, prompt resolution, PII/topic checks, cache lookup, budget reservation, routing, provider response and budget settlement. Trace enqueue is nonblocking: a bounded in-process queue ships metadata to Redis (DB spool if Redis absent/unavailable); worker persists traces. There is no prompt/response payload or API key in trace rows. No streaming provider failover after first chunk reaches a client: a partial response cannot safely be merged with a new model. Retry/failover is supported before first SSE event. Schema streaming is validated before emission.

### Implementation map and trade-offs
| Requirement | Files / implementation |
|---|---|
| M1 | `gateway.py`, `providers.py`: OpenAI-compatible chat, SSE and tool call payload/deltas; bearer keys hashed SHA-256 |
| M2 | `providers.py`: static cost/speed/quality rankings and known-model preference; retries/backoff on transient errors; in-memory per-process breaker, half-open probe, chaos |
| M3 | `store.py`: fixed-window RPM; monthly token and INR reserves under transaction/advisory locks; provider usage settlement; usage fallback explicitly tagged estimated if upstream doesn't report |
| M4 | `cache.py`: Gemini embedding cosine similarity (MiniLM optional), isolated by team and request scope; configurable similarity threshold (default 0.95) and TTL (default 3600 seconds / one hour for new teams), conservative lexical gate preserving token order, no streaming, tools, high temperature, personalized or dynamic inputs. JSON vectors stored in SQL and scanned (limit 500); no ANN index. Hash vectors for offline only. |
| M5 | `guards.py`: phone/email/Aadhaar/PAN patterns, Unicode decimal normalization (including Hindi); blocked topics are exact phrase matching; JSON Schema validated with one repair attempt; no claim of classifier-grade policy coverage |
| M6 | `control.py`, `store.py`, `worker.py`: templates, version creation and active promotion, editable datasets; four asynchronous version/model evaluation cells; exact normalized match accuracy; mean latency/cost and case results |
| M7 | `traces.py`, `worker.py`: Redis Stream consumer and SQLite/DB spool, metadata-only request traces; p50/p95, error rate, cache hit rate and spend |
| M8 | `agent.py`: a tool-using refund agent calling only gateway HTTP; mock order lookup, idempotent refund under DB lock, explicit UI confirmation |
| G1 | `static/`: admin dashboard, team/key controls, budgets, policy, prompt registry, eval runs, agent and traces |
| G2 | `scripts/load_test.py`: 50 simultaneous streams, measured offline (below) |
| G3 | Optional detached shadow requests; candidate usage, comparison, cost and latency stored as metadata without retaining prompts or answers. |
| Bonus | A/B routing with observed metrics, optional MCP server exposing spend, Unicode numeric PII detection. MCP transport not tested or deployed publicly. |
| Not implemented | Full Hindi NER; only supported pattern detection with Unicode digit normalization. |

**Experiments (optional):** `AB_PERCENT` routes a deterministic percentage of auto requests to the alternate provider, tagging traces as candidate/control and reporting success rate, cost and latency. Explicit model and chaos requests are excluded. A/B requests are not served from shared cache. `SHADOW_PERCENT` mirrors a sampled safe nonstreaming text request to the other provider, skipping tools, schemas, PII, cache hits and chaos. Candidate comparison uses exact normalized text agreement, which is not an accuracy judgment. Shadow work is detached, bounded at 20 in-flight requests and debited against the same team budget. Neither user text nor model text is persisted in comparison traces. These experiments default to 0 to avoid unwanted usage. To observe the dashboard reports, enable a small percentage through environment configuration and restart. They are offline-tested, not real-provider validated.

**Routing:** cheapest is lowest configured input+output rate; fastest and quality use configurable-by-code relative rankings, not measured adaptive load. For known model names, that model is preferred and others are fallback. An unknown model including auto follows team policy. Circuit state is local to gateway process; at scale put state in shared Redis and use a distributed probe lease.

**Budget:** prompt bytes plus output cap are deliberately conservative preflight estimates. Successful requests use provider-reported token counts; if missing, approximate tagged usage. Cache hits return zero billable usage. Transient upstream failures that return no usable billing metadata cannot be reconciled. Valid provider costs can differ from estimated configured prices (including discount/cached/reasoning rates). Expired reservations are recovered on next request. A tokenization-aware reservation estimator and reconciliation with provider billing are production improvements.

**Cache:** scoped by tenant, provider policy, model and parameters. Conservative cache eligibility prioritizes precision over hit rate. For a changed question, same words with different roles are rejected by ordered critical tokens. Even so, semantic caching is not a proof of equivalence; dynamic and sensitive tasks should stay uncached. At 10x traffic use pgvector/HNSW and a shared Redis exact cache; current SQL vector scan is bounded and deliberately simple.

**Trace durability:** bounded queue prevents blocking provider calls; process death or overflow before Redis enqueue can lose a trace. Redis Streams and idempotent DB insert avoid duplicate persisted traces. A production gateway needs queue depth metrics, drop alerts, distributed circuit state and persistent outbox for stronger guarantees.

**Evaluation:** exact label matching on supplied test cases is not a general quality judge. A fallback in a model-pinned evaluation is marked incorrect, and actual model is recorded. Run real 2×2 comparisons after provisioning providers. No fabricated real accuracy numbers.

## Reproduce tests and benchmark
```bash
python -m unittest discover -s tests -v
python scripts/run_local.py
# New shell:
ADMIN_TOKEN=local-admin python scripts/load_test.py --concurrency 50
```
On Windows use `$env:ADMIN_TOKEN="local-admin"` before the test command.
Measured on the provided development environment (SQLite, offline mock providers, 22 Dec 2026), after combining API authentication with the atomic rate-limit transaction:
- 50/50 completed SSE streams
- elapsed 0.15 s
- client p95 131.77 ms
- gateway overhead p95 **49.71 ms** excluding measured provider interval
- provider interval p95 9.57 ms
- traces found: 50/50

The target is below 50 ms. This single offline run met it narrowly; the earlier run was 66.62 ms. Performance is not guaranteed across repeats or deployed infrastructure. No real-provider or production-infrastructure load test was performed. The original and latest raw results are `benchmark.json` and `benchmark-new.json`. Rerun on deployed infrastructure using the configured admin token and both endpoint URLs.

## Test logins and evaluator access

| Environment | Test access |
| --- | --- |
| Local mock-only dashboard | Start with `python scripts/run_local.py`; visit http://127.0.0.1:8000/admin and enter `local-admin` (development-only token; not accepted by the live deployment). |
| Live OpenAI-compatible API | No existing login required for evaluator setup. POST `/api/eval/team` to receive a fresh per-team bearer key; use it with `POST /v1/chat/completions`. GET `/api/eval/providers` lists the accepted chaos provider names. These hooks are enabled for the assignment. |
| Public evaluator dashboard | Visit https://tomato-ai-ftie.onrender.com/ — no token required. Explore live sanitized aggregate metrics, provider status, completed demo evals and prompt version metadata; run a bounded, read-only refund eligibility demo and view its request traces. |
| Live admin dashboard and write operations | Visit https://tomato-ai-ftie.onrender.com/admin and enter the deployment's private `ADMIN_TOKEN`. It is stored as a Render environment secret; the owner can share it with the evaluator through an approved private submission channel. Do not publish it or provider keys. The live admin UI is not anonymously unlocked. |

The public dashboard and evaluation hooks do not depend on a user session; admin operations intentionally require authorization. Public demo APIs are read-only except the fixed-order eligibility lookup, which uses a separate server-only gateway key on a dedicated team, limited to two runs per UTC minute, 12 per day and 60 per month across all visitors, plus a ₹5 monthly chat budget and 100,000 token budget. Counter checks are atomic in PostgreSQL; requests contain no arbitrary user prompts and cannot issue refunds. Snapshots cache for 15 seconds, expose bounded sanitized aggregate metrics and only public-demo trace rows, and exclude tenant names, key fragments, raw prompts, case outputs and other secrets. `PUBLIC_DEMO_ENABLED=0` disables the anonymous demo without changing the required evaluation API hooks. See the live acceptance results and required API contract above. A free web service may take time to wake from idle. The live refund database contains four fictional orders (TOM-1001 through TOM-1004), not real customer information.

## AI usage log

AI tools are permitted by the assignment. ChatGPT provided extensive coding and deployment assistance; this is not a claim that all source was written without AI. The project owner supplied the assignment requirements, selected Gemini and Groq, provided the GitHub/hosting accounts, and approved the free deployment and the database migration. Code review and walkthrough preparation are the owner's responsibility before declaring understanding of every shipped line.

| Date (IST) | AI-assisted activity | Verification |
| --- | --- | --- |
| 22 Dec 2026 | ChatGPT converted the brief into the gateway/control/worker/reference-agent design and generated the Python, admin UI, database schema, tests, Compose and documentation. | Offline unit/integration tests and code review; 16 tests passed. |
| 22 Dec 2026 | ChatGPT implemented provider adapters, Gemini semantic embeddings, routing, retries/fallback, budgets, PII guards, prompt registry and trace flow; assisted with optional shadow and A/B features and benchmark optimization. | Mock concurrency run recorded in benchmark JSON; real integrations verified after deployment; optional experiments not enabled live. |
| 22 Dec 2026 | ChatGPT assisted with GitHub commits, Render free deployment, real API smoke tests, real prompt evaluations, and documentation. | Both providers, SSE, tools, chaos fallback, limits, cache isolation, observed traces, prompt promotion and refund lookup tested live; full scope and remaining limitations documented above. |
| 22 Dec 2026 | ChatGPT assisted with migrating the Render database to Neon to avoid the original expiry, kept secrets in hosting configuration, and audited public Git history. | Matched imported table contents; verified live provider requests and fresh traces in Neon. Pattern scan of all 9 previous commits / 60 historical file blobs found no matches for known real provider keys, embedded credential URLs, private keys or secret filenames (environment interpolation excluded). This is a point-in-time scan, not a guarantee against all secret formats. |

| 22 Dec 2026 | ChatGPT implemented a limited anonymous evaluator dashboard and separate protected admin page; added dedicated mock-order agent team and persistent quota counters. | 18 offline tests passed, including anonymous access, admin authorization, atomic quota enforcement and no mock refund mutation. |

Future entries will record actual dated changes and verification; no backdated commits or invented usage are claimed.

## Walkthrough prep
Read WALKTHROUGH.md, then explain the code using tests and traces. The assignment allows AI tools but requires you personally understand every line you ship.
