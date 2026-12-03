# SynapseAI — Backend

A Python-first, multi-tenant enterprise knowledge platform designed to deliver secure, grounded and measurable answers over organizational documents using Retrieval-Augmented Generation (RAG).

> **Development status:** This README is a proposed backend specification and implementation roadmap, not an audit of the current repository. The existing project foundation has been described as FastAPI, PostgreSQL/pgvector, workspace RBAC, asynchronous database access and basic document retrieval. All features, routes, commands and configurations below should be checked against the actual implementation before being advertised as available.

## Table of contents

- [Overview](#overview)
- [Scope and milestones](#scope-and-milestones)
- [Architecture](#architecture)
- [Technology stack](#technology-stack)
- [Repository structure](#repository-structure)
- [Data model](#data-model)
- [API specification](#api-specification)
- [Ingestion pipeline](#ingestion-pipeline)
- [Retrieval and generation](#retrieval-and-generation)
- [Evaluation and benchmarking](#evaluation-and-benchmarking)
- [Security and reliability](#security-and-reliability)
- [Observability](#observability)
- [Local development](#local-development)
- [Testing](#testing)
- [Deployment](#deployment)
- [Definition of done](#definition-of-done)

## Overview

SynapseAI enables organizations to create isolated knowledge workspaces, upload documents and ask natural-language questions with verifiable source citations. It aims to address the limitations of basic document chatbots: unreliable retrieval, hallucinations, missing access controls, slow ingestion and a lack of systematic evaluation.

The backend is designed around two independently scalable paths:

- **Ingestion:** durable background processing of uploaded files into searchable, versioned chunks.
- **Querying:** authorization-aware retrieval, reranking, context construction, streamed LLM responses and citations.

A third path, **evaluation**, measures retrieval and generation quality against versioned benchmark datasets.

### Example use case

An engineering team uploads internal deployment runbooks and troubleshooting guides. An authorized member asks how to resolve a particular error code. The system retrieves relevant passages using lexical and semantic search, reranks the results, and generates an answer referencing the relevant document and page. If the available evidence is insufficient, it abstains rather than inventing an answer.

## Scope and milestones

All checkboxes represent proposed acceptance milestones, not verified implementation status.

| Phase | Deliverables | Acceptance criteria |
| --- | --- | --- |
| P0 — Foundation | Authentication, organizations, workspaces, RBAC, migrations | Cross-workspace access tests pass |
| P1 — Ingestion | Object storage, Celery workers, parsing, chunking, embeddings | Duplicate delivery and worker interruption do not corrupt the index |
| P2 — RAG baseline | Dense retrieval, context construction, citations, SSE | Answers cite authorized evidence or abstain |
| P3 — Advanced retrieval | Full-text search, rank fusion, reranking | Reproducible comparison against dense-only baseline |
| P4 — Evaluation | Labeled dataset, metrics, experiment tracking | Versioned benchmark report with held-out results |
| P5 — Reliability | Tracing, rate limits, retries, caching, load testing | Documented failure recovery and latency measurements |
| P6 — Extensions | Structured data querying, connectors, advanced caching | Separate security and quality acceptance tests |

## Architecture

```mermaid
flowchart TD
    C[Client] --> A[FastAPI API]
    A --> AUTH[Authentication and authorization]
    AUTH --> I[Ingestion service]
    AUTH --> Q[Query service]
    AUTH --> E[Evaluation service]
    I --> S[(Object storage)]
    I --> DB[(PostgreSQL + pgvector)]
    I --> O[Transactional outbox]
    O --> R[(Redis broker)]
    R --> W[Celery ingestion workers]
    W --> S
    W --> P[Parse and chunk]
    P --> EM[Embedding provider]
    EM --> DB
    Q --> QR[Query processing]
    QR --> H[Hybrid retrieval]
    H --> DB
    H --> RR[Cross-encoder reranking]
    RR --> CT[Context construction]
    CT --> L[LLM provider]
    L --> V[Output and citation validation]
    V --> C
    E --> Q
    E --> DB
    A -.-> T[Tracing and metrics]
    W -.-> T
    Q -.-> T
    E -.-> T
```

### Architectural decisions

| Decision | Rationale | Trade-off |
| --- | --- | --- |
| Modular monolith plus separate workers | Simple local deployment and clear module boundaries | Independent service scaling is limited until extraction |
| PostgreSQL + pgvector | Keep relational metadata, vector search and authorization close together | Large-scale ANN workloads need careful index tuning |
| PostgreSQL full-text search | Avoid an extra search cluster initially | Specialized search engines may offer richer lexical capabilities |
| Redis + Celery | Move durable work outside request handlers | Delivery can be repeated; tasks must be idempotent |
| Object storage | Separate original files from relational metadata | Requires lifecycle management and scoped access |
| SSE for streaming | Simple server-to-client token and status events | Reconnection and cancellation require explicit handling |
| Provider adapters | Compare embedding and LLM providers without changing domain logic | Provider capabilities and error semantics differ |

## Technology stack

| Layer | Proposed technology |
| --- | --- |
| Runtime | Python 3.11+ |
| API | FastAPI, Uvicorn, Pydantic |
| Persistence | PostgreSQL, pgvector, SQLAlchemy 2.x, Alembic, asyncpg |
| Tasks | Celery, Redis |
| Storage | MinIO locally, S3-compatible storage in deployment |
| Parsing | PyMuPDF or pypdf; optional DOCX parser |
| Embeddings | Sentence Transformers or hosted embedding API |
| Reranking | Cross-encoder model |
| LLM | Provider SDK adapters (e.g. Groq, Gemini, OpenAI) |
| Orchestration | Plain Python services initially; LangGraph for justified agent workflows |
| Evaluation | Custom Python metrics, optional RAGAS |
| Observability | OpenTelemetry, Langfuse, Prometheus/Grafana |
| Testing | pytest, pytest-asyncio, HTTPX, Locust |
| Delivery | Docker Compose, GitHub Actions |

## Repository structure

Proposed layout; adapt to existing modules rather than moving working code unnecessarily.

```text
backend/
├── app/
│   ├── main.py
│   ├── api/
│   │   ├── dependencies.py
│   │   └── v1/
│   │       ├── auth.py
│   │       ├── workspaces.py
│   │       ├── documents.py
│   │       ├── queries.py
│   │       ├── evaluations.py
│   │       └── health.py
│   ├── core/                 # Settings, security, logging
│   ├── db/                   # Sessions, models, repositories
│   ├── schemas/              # Request and response contracts
│   ├── services/             # Domain use cases
│   ├── ingestion/
│   │   ├── parsers.py
│   │   ├── chunking.py
│   │   ├── pipeline.py
│   │   └── tasks.py
│   ├── retrieval/
│   │   ├── dense.py
│   │   ├── lexical.py
│   │   ├── fusion.py
│   │   └── reranker.py
│   ├── generation/          # Prompts, context, citations, streaming
│   ├── providers/           # LLM, embedding, storage adapters
│   ├── evaluation/          # Datasets, metrics, runner
│   ├── telemetry/           # Traces and metrics
│   └── workers/             # Celery configuration and outbox relay
├── alembic/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   └── evaluation/
├── benchmarks/
├── docs/
│   ├── architecture.md
│   └── adr/
├── .env.example
├── alembic.ini
├── pyproject.toml
├── Dockerfile
├── compose.yaml
└── README.md
```

## Data model

Use UUID identifiers, UTC timestamps, explicit foreign keys and migrations. Scope tenant-owned records by organization/workspace, and enforce consistent relationships using composite foreign keys where appropriate.

```mermaid
erDiagram
    USER ||--o{ WORKSPACE_MEMBER : joins
    ORGANIZATION ||--o{ WORKSPACE : owns
    WORKSPACE ||--o{ WORKSPACE_MEMBER : contains
    WORKSPACE ||--o{ DOCUMENT : stores
    DOCUMENT ||--o{ DOCUMENT_VERSION : versions
    DOCUMENT_VERSION ||--o{ DOCUMENT_CHUNK : contains
    DOCUMENT_VERSION ||--o{ INGESTION_JOB : processes
    WORKSPACE ||--o{ CONVERSATION : owns
    CONVERSATION ||--o{ MESSAGE : contains
    WORKSPACE ||--o{ QUERY_RUN : executes
    WORKSPACE ||--o{ EVALUATION_DATASET : owns
    EVALUATION_DATASET ||--o{ EVALUATION_CASE : contains
    EVALUATION_DATASET ||--o{ EVALUATION_RUN : benchmarks
    EVALUATION_RUN ||--o{ EVALUATION_RESULT : produces
    EVALUATION_CASE ||--o{ EVALUATION_RESULT : scores
```

| Table | Important fields |
| --- | --- |
| `users` | id, email, password_hash, created_at |
| `organizations` | id, name, owner_id |
| `workspaces` | id, organization_id, name |
| `workspace_members` | workspace_id, user_id, role |
| `documents` | id, workspace_id, filename, active_version_id |
| `document_versions` | id, document_id, version, content_hash, storage_key, status |
| `document_chunks` | id, workspace_id, version_id, ordinal, text, page, heading, embedding, search_vector |
| `ingestion_jobs` | id, version_id, state, attempts, error, heartbeat_at |
| `outbox_events` | id, event_type, payload, published_at |
| `conversations` / `messages` | workspace_id, conversation_id, role, content, citations |
| `query_runs` | workspace_id, trace_id, config_version, latency_ms, token_usage |
| `evaluation_datasets` / `evaluation_cases` | dataset version, question, evidence, expected behavior |
| `evaluation_runs` / `evaluation_results` | configuration, metric scores, errors, duration |
| `usage_records` | workspace_id, provider, model, tokens, estimated_cost |

### Indexing and consistency

- Unique membership on `(workspace_id, user_id)` and unique chunk ordinal per document version and indexing configuration.
- B-tree indexes for workspace, status, version and timestamps; GIN index for lexical `tsvector` search.
- Begin with exact vector search; benchmark HNSW when corpus size warrants it. Measure filtered ANN recall rather than assuming index usage improves every query.
- Set the vector dimension to match the embedding model. Changing models or dimensions requires a new index/version and re-embedding strategy.
- Publish a new document version only after its index is complete. Retire the old version atomically and invalidate affected caches.

## API specification

Proposed base path: `/api/v1`. All workspace operations require authenticated membership and appropriate permissions. The workspace ID is explicit in the path; never treat a client-supplied ID as proof of access.

| Method | Route | Purpose |
| --- | --- | --- |
| POST | `/auth/register` | Create account (if self-registration is enabled) |
| POST | `/auth/login` | Authenticate and issue tokens |
| POST | `/auth/refresh` | Rotate refresh token |
| POST | `/organizations` | Create organization |
| POST | `/organizations/{org_id}/workspaces` | Create workspace |
| GET | `/workspaces` | List authorized workspaces |
| POST | `/workspaces/{id}/members` | Invite or add members |
| POST | `/workspaces/{id}/documents` | Upload document; return 202 |
| GET | `/workspaces/{id}/documents` | List documents, paginated |
| GET | `/workspaces/{id}/documents/{doc_id}` | Metadata and ingestion status |
| POST | `/workspaces/{id}/documents/{doc_id}/retry` | Retry eligible ingestion |
| DELETE | `/workspaces/{id}/documents/{doc_id}` | Remove document and schedule cleanup |
| POST | `/workspaces/{id}/queries` | Generate grounded answer |
| POST | `/workspaces/{id}/queries/stream` | Stream answer using SSE |
| POST | `/workspaces/{id}/evaluation-datasets` | Create benchmark dataset |
| POST | `/workspaces/{id}/evaluation-runs` | Start benchmark; return 202 |
| GET | `/workspaces/{id}/evaluation-runs/{run_id}` | Retrieve evaluation results |
| GET | `/workspaces/{id}/analytics` | Authorized usage and performance metrics |
| GET | `/health/live` | Process liveness |
| GET | `/health/ready` | Dependency readiness |

### Example: upload response

```json
{
  "document_id": "doc_123",
  "job_id": "job_456",
  "status": "PENDING"
}
```

### Example: grounded query

```http
POST /api/v1/workspaces/ws_123/queries
Authorization: Bearer <access_token>
Content-Type: application/json
```

```json
{
  "question": "How do we roll back a failed deployment?",
  "conversation_id": null,
  "retrieval_profile": "hybrid-reranked"
}
```

Example response (synthetic content and identifiers):

```json
{
  "query_id": "query_789",
  "answer": "Restore the previous deployment revision and verify health checks [1].",
  "citations": [
    {
      "id": 1,
      "document_id": "doc_123",
      "version_id": "ver_001",
      "chunk_id": "chunk_042",
      "filename": "deployment-runbook.pdf",
      "page": 4
    }
  ],
  "abstained": false,
  "trace_id": "trace_001"
}
```

SSE events: `metadata`, `token`, `citation`, `done`, `error`. Define whether streamed text is provisional; validate citations before the final event and do not silently present invalid partial output as verified. Use an authenticated fetch-based SSE client for POST requests. Propagate cancellation where the provider supports it.

Return structured errors with stable codes and request IDs; use 401 for unauthenticated requests, 403 for disallowed actions (or 404 to conceal unauthorized resources consistently), 409 for conflicts, 413 for oversized uploads, 422 for invalid inputs and 429 for throttling.

## Ingestion pipeline

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> PROCESSING
    PROCESSING --> INDEXING
    INDEXING --> READY
    PROCESSING --> FAILED
    INDEXING --> FAILED
    FAILED --> PENDING: eligible retry
    PENDING --> CANCELLED
    PROCESSING --> CANCELLED
    INDEXING --> CANCELLED
    READY --> [*]
    CANCELLED --> [*]
```

1. Validate file size, format and workspace permissions. Store the original using a scoped object key.
2. Persist document/version, ingestion job and outbox event in one database transaction. Return HTTP 202 after commit.
3. Relay the outbox event to Celery. Expect duplicate deliveries; reconcile stale unpublished events.
4. Parse text and preserve page/section metadata. Treat scanned PDFs as unsupported until OCR is implemented, or route them to an explicit OCR stage.
5. Chunk the document with a versioned strategy; batch embeddings with bounded concurrency.
6. Upsert chunks using stable identifiers and checkpoint completed batches.
7. Atomically activate the completed version and record metrics. Keep incomplete versions invisible to retrieval.

Use bounded retries with jitter for transient failures, permanent failure classification, timeouts, worker heartbeat/lease checks and a reconciliation job. Configure broker visibility and acknowledgement behavior for the actual task duration. Acknowledge only after durable state is committed. External provider calls can be repeated after crashes; do not claim exactly-once billing or execution.

## Retrieval and generation

```mermaid
flowchart TD
    U[Question] --> A[Authorize workspace and document access]
    A --> Q[Normalize or rewrite query]
    Q --> D[Dense vector search]
    Q --> L[Lexical search]
    D --> F[Reciprocal rank fusion]
    L --> F
    F --> R[Cross-encoder reranking]
    R --> B[Token-budgeted context]
    B --> G[Grounded LLM generation]
    G --> V[Validate citations and abstention]
    V --> O[Answer and evidence]
```

### Initial retrieval profiles

| Profile | Pipeline | Purpose |
| --- | --- | --- |
| `dense-baseline` | Embedding similarity, top-k | Establish quality and latency baseline |
| `lexical-baseline` | PostgreSQL full-text search | Measure exact-term retrieval |
| `hybrid` | Dense + lexical + reciprocal rank fusion | Combine complementary evidence |
| `hybrid-reranked` | Hybrid candidates + cross-encoder | Improve ordering before generation |

Reciprocal rank fusion uses `score(d) = sum(1 / (c + rank_i(d)))` across retrieval lists. Start with `c=60` as a tunable baseline, not a guaranteed optimum.

Initial experiment settings: chunks of 256/512/1024 tokens, overlap of 0/64/128 tokens, candidate pool of 20–50 per retriever and final context of 5–10 chunks. Respect the actual model context limit; tune on a development split and report a held-out test split.

Every retrieval stage must enforce authorization and active document-version filters. Reranking must not receive unauthorized text. Deduplicate evidence, retain page metadata, and limit context tokens. Treat retrieved text as untrusted data, not instructions. Generate references to supplied evidence only; verify reference IDs and evaluate actual claim support separately.

### Optional structured data extension

Add CSV/Excel ingestion and a query router for vector, SQL and combined questions. Use read-only roles, tenant-scoped views, SQL parsing/allowlists, statement timeouts and row limits. Prefer deterministic aggregation for numerical questions. Evaluate routing accuracy and SQL result correctness separately. Do not allow unrestricted LLM-generated SQL.

## Evaluation and benchmarking

Evaluation is a core backend feature, not a one-time demonstration. Store dataset version, retrieval/index configuration, prompt version, model identifiers, run time and per-case results.

### Dataset design

Aim for 200 curated cases using public or synthetic documents, with stable evidence references (document version and source spans, mapped to chunks per experiment).

| Category | Target cases |
| --- | ---: |
| Factual | 50 |
| Multi-document | 40 |
| Analytical | 30 |
| Exact identifier lookup | 20 |
| Unanswerable | 30 |
| Ambiguous | 20 |
| Adversarial / authorization | 10 |

Example case:

```json
{
  "id": "eval_001",
  "question": "How many annual leave days are provided?",
  "expected_answer": "20 days",
  "evidence": [{"document_version_id": "policy_v1", "page": 2}],
  "expected_behavior": "answer",
  "category": "factual"
}
```

### Metrics

| Metric | Definition |
| --- | --- |
| Recall@K | Relevant evidence retrieved / all labeled relevant evidence |
| Precision@K | Relevant results / K (define treatment of fewer than K results) |
| MRR | Mean reciprocal rank of first relevant result; zero if absent |
| Answer correctness | Agreement with labeled answer using a documented rubric |
| Faithfulness | Proportion of generated claims supported by retrieved evidence |
| Citation precision | Fraction of citations that support their associated claims |
| Abstention accuracy | Correct answer/abstain decisions on labeled cases |
| P50/P95 latency | End-to-end latency distribution under defined load |
| TTFT | Time from request start to first generated token |
| Cost per query | Provider usage cost plus any separately reported infrastructure estimate |
| Tenant leakage | Unauthorized evidence returned; target zero in tested cases |

Use deterministic metrics where possible. Calibrate model-based judges against manually reviewed cases, disclose judge model/version and report failures. Evaluate unanswerable cases separately from retrieval metrics that require relevant evidence.

### Benchmark report template

Do not populate these cells with invented results.

| Configuration | Recall@5 | MRR | Correctness | P95 latency | Cost/query |
| --- | --- | --- | --- | --- | --- |
| Dense baseline | TBD | TBD | TBD | TBD | TBD |
| Lexical baseline | TBD | TBD | TBD | TBD | TBD |
| Hybrid | TBD | TBD | TBD | TBD | TBD |
| Hybrid + reranking | TBD | TBD | TBD | TBD | TBD |

Record dataset size, document count, hardware, concurrency, cache state, model versions and repeated trial methodology. Report quality/latency trade-offs, failure examples and limitations. Add regression checks in CI on a small deterministic fixture set and run larger paid-provider benchmarks explicitly.

## Security and reliability

| Capability | Implementation requirement |
| --- | --- |
| Authentication | Short-lived access tokens, securely stored and rotated refresh tokens, strong password hashing if local auth is used |
| Authorization | Owner/admin/editor/viewer roles; enforce membership on every workspace route and worker action |
| Tenant isolation | Scoped repositories, database constraints and PostgreSQL RLS as defense in depth |
| Database RLS | Use non-owner application roles, transaction-local tenant context and safe pooling; test bypass paths |
| File safety | Size/type validation, parser resource limits, no unsafe path handling, scoped storage access |
| Prompt injection | Treat documents as untrusted, separate instructions from evidence, constrain tools and outputs |
| Rate limiting | Per-user/workspace quotas and provider concurrency limits |
| Secrets | Environment or secret manager; never commit tokens or passwords |
| Caching | Key by authorization scope, document/index version, model and configuration; invalidate on changes |
| Logging | Redact secrets and sensitive content; restrict trace access and define retention |
| Deletion | Remove access immediately; reconcile object, chunk, cache and derived-data cleanup |
| Recovery | Idempotent jobs, outbox relay, bounded retries, stale-job reconciliation and tested backups |

Owners and admins manage workspace membership; editors manage permitted documents; viewers query authorized content. Define organization-level membership and document-level access explicitly before introducing more granular permissions.

## Observability

Instrument request, ingestion and query execution with correlated trace IDs. Track stage latency, queue depth/age, worker failures, retries, ingestion duration, retrieval candidate counts, first-token latency, provider errors, token usage and estimated cost. Use low-cardinality metric labels; keep user and query IDs in restricted traces rather than metric labels.

Proposed tools: OpenTelemetry for service tracing, Langfuse for LLM traces/evaluations, Prometheus/Grafana for operational metrics. Avoid sending confidential prompts or documents to an external telemetry service without explicit authorization.

## Local development

The following is a **proposed setup contract**, not a verified runnable installation. It assumes the repository layout, Compose services, dependency manifest and environment settings described here have been implemented. Do not run migrations against a production database.

### Prerequisites

- Python 3.11 or newer (pin the supported version in `pyproject.toml`).
- Docker with Compose v2.
- An API key for the configured hosted LLM, or a configured local provider.
- Sufficient RAM for the chosen local embedding/reranking models.

### Environment configuration

Create `.env.example` with safe local defaults; copy it to `.env` and supply secrets locally. Settings names below are a proposed Pydantic settings contract.

```dotenv
APP_ENV=development
DATABASE_URL=postgresql+asyncpg://synapse:local_dev_only@localhost:5432/synapse
REDIS_URL=redis://localhost:6379/0
CELERY_BROKER_URL=redis://localhost:6379/1
S3_ENDPOINT_URL=http://localhost:9000
S3_BUCKET=synapse-documents
S3_ACCESS_KEY=local_dev_access
S3_SECRET_KEY=replace_with_local_secret
JWT_SECRET=replace_with_random_secret
LLM_PROVIDER=groq
LLM_MODEL=replace_with_supported_model_id
GROQ_API_KEY=
EMBEDDING_PROVIDER=sentence_transformers
EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2
EMBEDDING_DIMENSION=384
RERANKER_MODEL=cross-encoder/ms-marco-MiniLM-L-6-v2
MAX_UPLOAD_MB=25
LOG_LEVEL=INFO
```

The example embedding model uses 384-dimensional vectors. If the existing schema uses another dimension, choose the matching model or create a migration and reindex; do not mix incompatible embeddings. Compose service credentials and bucket creation must match the settings above. Containers use service DNS names instead of `localhost` for dependencies.

### Start dependencies and API

```bash
# From the backend repository root
cp .env.example .env
python -m venv .venv
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e '.[dev]'

docker compose up -d postgres redis minio
alembic upgrade head
uvicorn app.main:app --reload
```

The initial Alembic migration should enable the `vector` extension using a role with the necessary privileges. In a second terminal, activate the same virtual environment and run:

```bash
celery -A app.workers.celery_app:celery worker --loglevel=INFO
```

Run the proposed outbox relay separately:

```bash
python -m app.workers.outbox_relay
```

The relay entry point, Celery application object, Compose service names and editable install extras must be implemented to match these commands. For Windows, prefer running Celery workers under WSL2 or Docker.

Expected local endpoints after implementation: `http://localhost:8000/docs` (OpenAPI), `http://localhost:8000/health/live` and `http://localhost:8000/health/ready`. The health routes are intentionally outside the versioned business API.

## Testing

```bash
pytest tests/unit
pytest tests/integration
pytest tests/security
pytest --cov=app --cov-report=term-missing
```

These commands assume the proposed test directories and pytest coverage dependency exist.

| Suite | Required scenarios |
| --- | --- |
| Unit | Chunking boundaries, rank fusion, permissions, token budget, citation parsing |
| Integration | Real PostgreSQL/pgvector, object storage, Celery job lifecycle, SSE |
| Security | Cross-tenant retrieval, direct ID access, cached answer leakage, malicious document instructions |
| Failure injection | Worker termination, repeated delivery, provider timeout/429, partial index, deletion during ingestion |
| Evaluation | Known evidence, unanswerable cases, citation correctness, model regression |
| Load | Concurrent queries, upload bursts, queue backlog, connection pool saturation |

Mock hosted provider calls in ordinary CI. Use a separately configured live-provider suite with spending limits. Prefer integration tests against real PostgreSQL rather than SQLite for vector search and RLS behavior.

## Deployment

Start with a containerized API, ingestion workers, outbox relay, managed PostgreSQL with pgvector, Redis and private object storage. Deploy evaluation workers separately when benchmark jobs could interfere with user traffic.

- Use a non-root container, pinned dependencies, HTTPS and private database networking.
- Run migrations as a dedicated release step before compatible application rollout.
- Scale workers based on queue backlog and resource usage; cap provider concurrency independently.
- Configure readiness checks, graceful shutdown, backup/restore testing and resource limits.
- CI should lint, type-check, test, build and scan images; deploy only after required checks pass.

Kubernetes and microservices are optional later steps, justified by measured operational requirements rather than resume keywords.

## Definition of done

- [ ] Authorized users can upload documents and receive cited answers; unauthorized access is blocked.
- [ ] Ingestion survives duplicate delivery and tested worker interruption without corrupting the active index.
- [ ] Dense, lexical, hybrid and reranked retrieval can be compared on a versioned dataset.
- [ ] Quality, latency and cost measurements are reproducible; limitations and failures are documented.
- [ ] Logs and traces diagnose failures without exposing secrets or unauthorized content.
- [ ] A clean local environment can start the API, database, workers and storage using documented commands.
- [ ] Automated tests cover tenant isolation, version changes, retries, streaming and benchmark regressions.
- [ ] Architecture decisions, demo and actual benchmark results are committed to the repository.

### Planned documentation

- `docs/architecture.md` — detailed system and data-flow diagrams.
- `docs/adr/` — decision records and rejected alternatives.
- `benchmarks/` — reproducible datasets, scripts and measured reports.
- `docs/runbook.md` — failure diagnosis, recovery and operational procedures.

## License

Choose and add a license before public distribution. No license is assumed by this README.
