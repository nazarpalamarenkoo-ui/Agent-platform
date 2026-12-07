# Complete Platform Architecture (Multi-Agent Configuration & Compile-Time RAG Platform)

This document describes the architecture of the entire platform, from Docker infrastructure and the database to RAG pipelines, asynchronous skill generation, security, monitoring, and the React client application.

---

## 1. System Overview

The platform is built around the **Compile-Time RAG** principle:
* All compute-intensive knowledge retrieval work (document ingestion, hybrid dense+sparse search in Qdrant, neural reranking, source verification, and structured instruction generation) is performed **by the platform while preparing the configuration**.
* The user's output consists of **self-contained skills (`SKILL.md`) with explicit links to primary sources** and multi-agent configuration bundles (**`ConfigBundle`**). These are exported as a ready-to-run `.zip` archive (`agent.json` + `skills/<slug>/SKILL.md`) so agents can run locally without a runtime dependency on the platform's RAG API.

```mermaid
flowchart TD
    User["User / Admin (Browser)"] -->|HTTP/HTTPS :3000| Nginx["Frontend (Nginx + React 19 SPA)"]
    Nginx -->|/api/*| API["Backend API (FastAPI :8000)"]

    subgraph BackendCore["Backend (platform-api)"]
        API --> Auth["Auth & RBAC (JWT + HttpOnly Refresh + Redis Cache)"]
        API --> Catalog["Catalog, Bundles, Export (.zip)"]
        API --> Hint["CatalogHintService & SkillDraftService"]
        API --> Knowledge["KnowledgeService (Admin Ingest & Dev Search)"]
        API --> Obs["Observability (/health, /ready, /metrics, X-Request-ID)"]
    end

    subgraph AsyncWorkers["Background Worker (platform-worker / ARQ)"]
        Worker["ARQ Worker (max_jobs=4)"]
        Worker --> DraftTask["run_skill_draft (2-phase LLM Skill Generation)"]
        Worker --> IngestTask["run_discovery_ingest (Web Discovery + Judge + Index)"]
        Worker --> CronTask["cron:cleanup_stale_records (Daily 03:00 UTC)"]
        Worker --> WorkerMetrics["Metrics HTTP Server (:8001/metrics)"]
    end

    subgraph DataAndInfra["Storage and External Services"]
        PG[("PostgreSQL 16")]
        Redis[("Redis 7 (ARQ Queue + Cache + RateLimit + Refresh JTI)")]
        Qdrant[("Qdrant (Dense 1024 + Sparse Vectors)")]
        SearXNG["SearXNG (Metasearch :8080)"]
        Judge["llama-judge (Qwen2.5-3B CUDA :8081)"]
        LLM["External LLM API (Groq / OpenAI-compatible)"]
        GitHub["GitHub API / llms.txt / Open Docs"]
    end

    subgraph Monitoring["Monitoring"]
        Prom["Prometheus (:9090)"]
        Graf["Grafana (:3001)"]
    end

    API --> PG
    API --> Redis
    API --> Qdrant
    API --> LLM
    API --> GitHub

    Redis -->|Jobs + request_id| Worker
    Worker --> PG
    Worker --> Qdrant
    Worker --> SearXNG
    Worker --> Judge
    Worker --> LLM

    Prom -->|scrape :8000/metrics| Obs
    Prom -->|scrape :8001/metrics| WorkerMetrics
    Graf --> Prom
```

---

## 2. Infrastructure and Containers (`docker-compose.yml`)

The platform is deployed as a stack of **10 Docker services** on a single network:

| Service | Image / Build | Port | Purpose |
| :--- | :--- | :--- | :--- |
| **`app`** | `platform-backend:latest` (`./backend/Dockerfile`) | `8000` | Main FastAPI server (`SERVICE_NAME=platform-api`) with a `/health` health check. |
| **`worker`** | `platform-backend:latest` (`pull_policy: never`) | `8001` (internal) | ARQ worker (`SERVICE_NAME=platform-worker`) for background LLM generation, web ingestion, and scheduled cleanup. |
| **`frontend`** | `platform-frontend:latest` (`./frontend/Dockerfile`) | `3000 -> 80` | Multi-stage React SPA build (Node 22 → Nginx 1.27) with `/api/*` reverse proxy to `app:8000` and security headers. |
| **`postgres`** | `postgres:16-alpine` | `5433 -> 5432` | Relational database for all platform entities; migrations are managed with Alembic. |
| **`redis`** | `redis:7-alpine` (AOF enabled) | `6379` (internal) | ARQ task queue, rate limiter, `get_current_user` and `CandidateCollector` caches, and active refresh-token (`jti`) registry. |
| **`qdrant`** | `qdrant/qdrant:latest` | `6333` | Vector database for hybrid search (dense + sparse vectors with payload indexes). |
| **`searxng`** | `searxng/searxng:latest` | `8080` | Local metasearch engine used during web discovery for ingestion. |
| **`llama-judge`** | `ghcr.io/ggml-org/llama.cpp:server-cuda` | `8081 -> 8080` | Local LLM (`qwen2.5-3b-instruct-q4_k_m.gguf` on GPU) for assessing the relevance of discovered web documents. |
| **`prometheus`** | `prom/prometheus:v2.54.1` | `9090` | Scrapes metrics every 10 seconds from `app:8000/metrics` and `worker:8001/metrics`. |
| **`grafana`** | `grafana/grafana:11.2.0` | `3001 -> 3000` | Visualizes Prometheus metrics and automatically provisions the Prometheus data source and the `Platform API & LLM Observability` dashboard. |

**Build optimizations:**
* `backend/Dockerfile` uses BuildKit caches for `apt` and `uv`. The `uv` binary is copied from `ghcr.io/astral-sh/uv`, and the heavy ML layer (`torch`, `transformers`, `flagembedding`, `onnxruntime`) is installed before `COPY requirements.txt`, so changes to web dependencies do not trigger a PyTorch rebuild.
* The `platform-backend:latest` image is built once by `app`; `worker` reuses it without rebuilding.

---

## 3. Backend Architecture (`backend/src/`)

The backend is written in **Python 3.11 + FastAPI + SQLAlchemy 2.0 (async/asyncpg) + Pydantic v2** and follows a strict layered architecture:

```
HTTP Request
  └── CORSMiddleware → RequestContextMiddleware (X-Request-ID, timing, Prometheus HTTP metrics)
        └── API Router (src/api/routers/* & src/api/auth/*)
              ├── Pydantic schema validation (src/schemas/*)
              ├── Auth / RBAC (get_current_user, require_admin, require_super_admin)
              ├── Rate limiting (src/api/routers/rate_limit.py)
              └── Service layer (src/services/* & src/catalog/*)
                    ├── Business logic, quotas, access checks, orchestration
                    └── Repository layer (src/repositories/*) + RAG / LLM clients
                          └── PostgreSQL / Qdrant / Redis / External APIs
```

### Application Lifecycle (`src/main.py` + `src/dependencies.py`)
* **Startup (`lifespan`):**
  1. `configure_logging()` initializes structured JSON/console logging with `ContextLogFilter`.
  2. Creates `app.state.arq_pool` (Redis connection pool).
  3. `warmup_singletons(preload_ml_models=True)` initializes global clients (`_qdrant_client`, `_vector_store`, `_http_client`, `_fetch_http_client`, `_llm_client`, `_judge_llm_client`) and loads `BAAI/bge-m3` and `BAAI/bge-reranker-v2-m3` weights before the first user request, avoiding a cold start.
* **Shutdown (`lifespan finally`):**
  1. Closes `arq_pool`.
  2. `close_singletons()` safely closes all HTTP/TCP pools (`aclose()` / `close()`) and resets global references.
  3. `dispose_engine()` closes the SQLAlchemy connection pool.

### Main API Routers (`src/api/`)
* `/auth/*` — registration with email confirmation, login, `HttpOnly` refresh/rotation, logout, password recovery, and password reset.
* `/users/*` & `/admin/*` — user profile (`/users/me`), role management (`super_admin`), token limits, usage resets, and moderation of users' private content (`user_content.py`).
* `/agents/*`, `/skills/*`, `/tools/*`, `/domains/*`, `/knowledge-packs/*` — CRUD catalog for entities with soft archival (`archived_at`) and notifications.
* `/my/skills/*`, `/my/tools/*` — private user library (up to 50 private skills, `SKILL.md` import/export, and `/my/skills/drafts/*` draft pipeline).
* `/config-bundles/*` — multi-agent bundles (`agent_ids`, `skill_ids`, `tool_ids`, `knowledge_pack_ids`), cloning, effective composition resolution (`EffectiveBundleService`), and `.zip` export (`BundleExportService`).
* `/catalog/hint` — intelligent configuration recommendations and compile-time RAG skill generation.
* `/knowledge/*` — admin ingestion endpoints (`/ingest/file`, `/ingest/web`, `/ingest/llms-txt`, `/ingest/github`, `/ingest/jobs/{id}`) and restricted dev/admin search endpoints (`/search`, `/search/agentic`).
* `/device/*` — external client/device authorization using `device` JWTs associated with a `ConfigBundle`.
* `/notifications/*` — system notifications for users (for example, when a skill or tool is archived).
* `/health`, `/ready`, `/metrics` — liveness, readiness (PostgreSQL + Redis + Qdrant), and Prometheus metrics.

---

## 4. Data Model (PostgreSQL + Qdrant)

### 4.1. Relational Database Schema (PostgreSQL)

```mermaid
erDiagram
    USER ||--o{ CONFIG_BUNDLE : owns
    USER ||--o{ SKILL : owns_private
    USER ||--o{ TOOL_DEFINITION : owns_private
    USER ||--o{ TOKEN_USAGE_EVENT : incurs
    USER ||--o{ BACKGROUND_JOB : triggers
    USER ||--o{ DEVICE_CODE : authorizes
    USER ||--o{ NOTIFICATION : receives

    CONFIG_BUNDLE }o--o{ AGENT_PROFILE : includes
    CONFIG_BUNDLE }o--o{ SKILL : adds
    CONFIG_BUNDLE }o--o{ TOOL_DEFINITION : adds
    CONFIG_BUNDLE }o--o{ KNOWLEDGE_PACK : references

    AGENT_PROFILE }o--o{ SKILL : base_skills
    AGENT_PROFILE }o--o{ TOOL_DEFINITION : base_tools

    KNOWLEDGE_DOMAIN ||--o{ KNOWLEDGE_PACK : groups
    KNOWLEDGE_DOMAIN }o--o{ SKILL : categorizes
    KNOWLEDGE_DOMAIN }o--o{ TOOL_DEFINITION : categorizes

    KNOWLEDGE_PACK ||--o{ DOCUMENT : contains
    DOCUMENT ||--o{ DOCUMENT_CHUNK : splits_into
    DOCUMENT }o--o{ TAG : tagged_with
```

Key tables (`backend/src/db/models/`):
* **`users`** — accounts, roles (`user`, `admin`, `super_admin`), `token_limit`, and an atomically updated `tokens_used` counter.
* **`config_bundles`** — user configuration bundles; support multiple agents through the `config_bundle_agents` M2M table (plus the backward-compatible `agent_id`), as well as additional skills, tools, and packs.
* **`agent_profiles`, `skills`, `tools`** — core building blocks; `skills` and `tools` have `visibility` (`public` / `private`), `owner_id`, `content_hash`, and `archived_at` fields.
* **`knowledge_domains`, `knowledge_packs`, `documents`, `document_chunks`, `discovered_documents`** — knowledge domains, packs, indexed documents (`source`, `content_hash` for deduplication, `status`: `indexed`/`failed`), chunk references to `qdrant_point_id`, and the web-discovery log.
* **`background_jobs`** — unified tracker for ARQ background tasks (`job_type`, `status`: `pending`/`running`/`done`/`failed`, `payload`, `result`, `error`, timestamps).
* **`token_usage_events`, `skill_usage_events`, `tool_usage_events`, `skill_access_logs`** — audit trail and usage statistics for tokens and entities.
* **`devices`, `notifications`** — device tokens (stored as SHA-256 `token_hash`, with `expires_at` and `revoked_at`) and user notifications.

### 4.2. Vector Store Schema (Qdrant)
Each point (`VectorPoint`) in the Qdrant collection stores:
* **`dense`** — a 1024-dimensional vector from `BAAI/bge-m3` (the `COSINE` metric).
* **`sparse`** — a lexical sparse vector (indices + values) from `BAAI/bge-m3`.
* **`payload` (`ChunkPayload`)** — `document_id`, `chunk_index`, `text`, `knowledge_pack` (slug), `domain` (slug), `language`, `framework`, `version`, `source_type`, `tags`, `quality_score`, and `title`.
* **Keyword payload indexes** are created for `knowledge_pack`, `domain`, `language`, `framework`, `source_type`, and `tags` to enable fast filtering.

---

## 5. RAG Subsystem: Ingestion (`src/knowledge/`) and Retrieval (`src/rag/`)

### 5.1. Four Knowledge-Base Ingestion Channels (`CorpusBuilder`)
1. **Local files (`POST /knowledge/ingest/file`):** uploads PDF/HTML/TXT/MD files from disk with Path Traversal protection (`validate_safe_ingest_path`).
2. **Web discovery (`POST /knowledge/ingest/web` → ARQ `run_discovery_ingest`):**
   `QueryBuilder` → `Discovery` (SearXNG) → `Deduplicator` → `Ranker` (prioritizes open official documentation: `docs.*`, `readthedocs.io`, `developer.mozilla.org`, `arxiv.org`, `github.com`) → `PreviewFetcher` → `LLMJudge` (local `llama-judge` Qwen2.5-3B) → `DecisionEngine` → `Fetcher` (SSRF protection via `validate_safe_url` + per-domain rate limit of `1.0s`).
3. **`llms.txt` / `llms-full.txt` (`POST /knowledge/ingest/llms-txt`):** an AI documentation standard; supports direct ingestion of `llms-full.txt` as well as following Markdown links from `llms.txt`.
4. **Public GitHub repositories (`POST /knowledge/ingest/github`):** retrieves the file tree via the official GitHub Trees API, filters `.md`/`.mdx`/`.rst`/`.txt` files under `docs_path`, downloads them from `raw.githubusercontent.com`, and stores clickable GitHub links as `source` values.

### 5.2. Indexing Pipeline (`IngestionPipeline`)
Each `RawDocument` goes through these steps:
1. **Deduplication** by `SHA-256` (`content_hash`) in `DocumentRepository`.
2. **Text extraction** (`ExtractorRegistry`: `HTMLExtractor`, `PdfExtractor`, `TextExtractor` for `text/plain` and `text/markdown`).
3. **Language detection** (`LanguageDetect` / Lingua).
4. **Chunking and cleanup** (`Chuncking` → `Normalizer` removes repeated boilerplate → `Validator`).
5. **Quality scoring and tagging** (`TagExtractor` with YAKE + `QualityScorer` with gate filtering for low-quality chunks).
6. **Embedding** (`BAAI/bge-m3` generates dense + sparse vectors in one pass).
7. **Transactional persistence:** upsert to Qdrant → bulk insert chunks into PostgreSQL → set status to `INDEXED`. If the database write fails, `_rollback_points()` removes the Qdrant points and the status is set to `FAILED`.

### 5.3. Retrieval (`HybridRetrieval` + `AgenticOrchestrator`)
* **Hybrid search (`HybridRetrieval.retrieve`):**
  1. Encodes the query into `dense + sparse` vectors using `await asyncio.to_thread(query_encoder.encode, query)` (does not block the FastAPI event loop).
  2. Runs `dense_search` and `sparse_search` against Qdrant in parallel (`asyncio.gather`) with a `SearchFilter(knowledge_packs=slugs)`.
  3. Merges results using **RRF** (Reciprocal Rank Fusion).
  4. Reranks them with the `BAAI/bge-reranker-v2-m3` cross-encoder via `await asyncio.to_thread(reranker.rerank, ...)` (automatically selects `cuda` / `cpu`).
* **Agentic retrieval (`AgenticOrchestrator`):**
  * Iterative cycle: `Plan` (decompose into subqueries) → `Search` (`HybridSearchAdapter` filtered by `knowledge_packs`) → `Weighted RRF + Anchor Top-N` → `Evaluate` (assess coverage and confidence) → `Retry` if context is insufficient, with automatic fallback to Hybrid when the LLM rate limit is reached.
* Both modes are available to services through `KnowledgeService` (`search_by_slugs` / `search_agentic_by_slugs`) and to admins through the dev endpoints `/knowledge/search` and `/knowledge/search/agentic`.

---

## 6. Configuration and Skill Generation Core (`catalog/hint` and `catalog/draft`)

```mermaid
sequenceDiagram
    participant UI as Frontend (HintPanel + useSkillDraft)
    participant API as FastAPI (CatalogHintService)
    participant Redis as Redis (Cache + ARQ)
    participant RAG as KnowledgeService (Qdrant + Reranker)
    participant LLM as External LLM (LLMClient)
    participant Worker as ARQ Worker (run_skill_draft)
    participant PG as PostgreSQL

    UI->>API: POST /catalog/hint {intent}
    API->>PG: Check token quota (is_user_limit_exceeded)
    API->>Redis: CandidateCollector (60s cache or 4 SQL queries)
    API->>LLM: Select profile/skills/tools/packs + search_queries + gaps
    Note over API,LLM: track_token_usage() records tokens consumed
    API->>RAG: collect_snippets(queries, packs) + DocumentRepository.get_by_ids()
    API->>PG: Create BackgroundJob (SKILL_GENERATION)
    API->>Redis: enqueue_job("run_skill_draft", job_id, snippets, request_id)
    API->>PG: Deduct selection tokens (report_usage_by_user_id)
    API-->>UI: 200 OK (~1-2s): profile, skills, tools, packs, gaps, draft_job_id

    UI->>UI: Show catalog recommendations immediately + start polling draft_job_id
    Redis->>Worker: run_skill_draft(job_id, snippets, request_id)
    Worker->>LLM: SkillDraftGenerator: Phase 1 (outline) → Phase 2 (expand + ## Sources)
    Worker->>PG: Deduct generation tokens + mark_done(result)
    UI->>API: GET /my/skills/drafts/{job_id}
    API-->>UI: status="done", draft (grounded=true, sources=[...])
    UI->>API: POST /my/skills/drafts/{job_id}/confirm
    API->>PG: Save private Skill
```

* **Shared evidence collection layer (`src/catalog/draft/sources.py`):** `collect_snippets()` is used by both `CatalogHintService` and `SkillDraftService`; it deduplicates chunks, filters by `MIN_SCORE`, enriches them with real sources (a `URL` or filename) from the `documents` table, and neutralizes tag injections (`defang`).
* **Two-phase skill generation (`SkillDraftGenerator`):** produces a structured `SKILL.md` with a **`## Sources`** section, links to specific `KnowledgePack`s and documents, and explicit `grounded: true/false` and `warnings` fields.
* **`LLMClient` reliability (`src/rag/retrieval/agentic/llm_client.py`):** configurable 60-second timeout and exponential-backoff retries for `429 RateLimitError` as well as transient `APITimeoutError`, `APIConnectionError`, and `InternalServerError` (5xx) errors.

---

## 7. ARQ Background Worker (`backend/src/worker/`)

The worker (`src/worker/arq_worker.py`) runs as a separate process (`max_jobs = 4`, `job_timeout = 30 min`):
* **`startup(ctx)`:** configures JSON logging, starts the metrics HTTP server at `:8001/metrics`, marks `running` tasks as `failed` after a restart, and initializes `qdrant`, `embedding`, `http`, `fetch_http`, `judge_client`, `corpus_builder`, `llm_client`, `draft_generator`, and `token_repo`.
* **Tasks (`functions`):**
  * `run_discovery_ingest` — web search, `llama-judge` evaluation, fetching, and indexing in Qdrant/PostgreSQL.
  * `run_skill_draft` — two-phase skill generation with automatic token deduction from `job.user_id`.
* **Scheduler (`cron_jobs`):**
  * `cleanup_stale_records` (daily at `03:00 UTC`) — deletes completed `background_jobs` older than 30 days, expired/revoked `devices` older than 7 days, and read `notifications` older than 30 days.
* **Tracker (`src/worker/tracked.py`):** `run_tracked_job` propagates `request_id` (passed from the API) and `job_id` through `ContextVar`, updates `background_jobs` statuses, and records the Prometheus metrics `platform_arq_jobs_total` and `platform_arq_job_duration_seconds`.

---

## 8. Authentication, Quotas, and Security

* **RBAC:** three roles (`user`, `admin`, `super_admin`) enforced through the `get_current_user`, `require_admin`, and `require_super_admin` dependencies.
* **Tokens and sessions (`src/api/auth/`):**
  * Short-lived `access_token` JWT (`15 min`, `HS256`) in the `Authorization: Bearer` header.
  * Long-lived `refresh_token` JWT (`14 days`) in an **`HttpOnly; SameSite=Lax; Path=/auth`** cookie with a unique `jti`, stored in Redis (`auth:refresh:{jti}`).
  * **`POST /auth/refresh`** rotates tokens (revokes the old `jti`, issues a new cookie and access token). Reuse of an old refresh token is rejected (`401`).
  * **`POST /auth/logout`** immediately revokes the `jti` in Redis and clears the cookie.
  * Supports `device` JWTs for local clients (checks `token_hash`, expiration, and revocation).
* **Fast authentication:** `get_current_user` caches the user's scalar profile in Redis (`auth:user:{id}`, TTL 30s), with immediate invalidation on profile/role/limit changes or account deletion. On a cache miss, it performs one primary-key query (`get_auth_user_by_id` with `noload` for expensive relationships).
* **Actual token and quota accounting:** the `track_token_usage()` context manager uses `ContextVar` to automatically collect `prompt_tokens`/`completion_tokens`/`total_tokens` from all `LLMClient.complete()` calls (including retries) in `CatalogHintService`, `SkillDraftService`, and the ARQ worker. It checks `is_user_limit_exceeded()` before starting (`403 Forbidden`), atomically increments `users.tokens_used`, and writes to `token_usage_events`.
* **Perimeter protection:**
  * Redis rate limits on `/catalog/hint` (20/hour), `/my/skills/drafts` (5/hour), and `/auth/login`, `/auth/signup`, `/auth/password-recovery`, `/auth/refresh` (20 per 15 minutes per IP).
  * **SSRF protection** (`validate_safe_url`) in `Fetcher` and `llms.txt` blocks unsafe schemes, loopback/private/link-local IP addresses, and internal Docker hosts.
  * **Path Traversal protection** (`validate_safe_ingest_path`) in `KnowledgeService.ingest_file`.
  * **CORS** (`CORSMiddleware`) in FastAPI and **security headers** (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`) in Nginx.

---

## 9. Observability

* **Structured logging (`backend/src/core/logging.py`):**
  * Shared `configure_logging()` configuration for `platform-api` and `platform-worker`.
  * `ContextLogFilter` automatically adds `service`, `request_id`, `job_id`, and `user_id` to each log record through `ContextVar`.
  * `LOG_FORMAT=json` produces single-line JSON for Docker/Loki; `LOG_FORMAT=console` is intended for local development.
  * End-to-end correlation: `X-Request-ID` is generated/propagated by `RequestContextMiddleware`, returned in the response header, passed in the ARQ task payload, and logged by the worker.
* **Prometheus metrics (`backend/src/core/metrics.py` + `GET /metrics`):**
  * HTTP: `platform_http_requests_total`, `platform_http_request_duration_seconds`, `platform_http_requests_in_progress`.
  * LLM: `platform_llm_calls_total{model,status}`, `platform_llm_tokens_total{model,type}`, `platform_llm_call_duration_seconds`.
  * ARQ: `platform_arq_jobs_total{job_name,status}`, `platform_arq_job_duration_seconds`.
  * DB pool: `platform_db_pool_connections{state}` (`pool_size`, `checked_in`, `checked_out`, `overflow`).
* **Health checks:** `GET /health` (liveness) and `GET /ready` (checks actual PostgreSQL, Redis, and Qdrant availability).
* **Grafana:** automatically connects to Prometheus and provisions the `monitoring/grafana/provisioning/dashboards/platform_overview.json` dashboard.

---

## 10. Frontend Architecture (`frontend/src/`)

The client is a **Single Page Application** built with **React 19 + TypeScript + Vite 8 + React Router 7 + TanStack Query 5 + Tailwind CSS + shadcn/Radix UI**.

### Directory Structure (`frontend/src/`)
* **`lib/http.ts`** — centralized HTTP client (`fetch` with `credentials: "include"`, typed `ApiError`, `Retry-After` and `Content-Disposition` parsing, and **single-flight silent token refresh** on `401` via `POST /auth/refresh`, followed by an automatic request retry).
* **`api/`** — typed backend API modules (`auth`, `users`, `admin`, `catalog`, `configBundles`, `mySkills`, `myTools`, `devices`, `notifications`, `userContent`).
* **`auth/`** — session management (`session.ts`), `useAuth.ts` hook (authentication, `ME_QUERY_KEY`, logout with cookie revocation), and route guards (`RequireAuth`, `RequireAdmin`).
* **`hooks/`** — reactive state management with TanStack Query (`useCatalog`, `useBundleBuilder`, `useBundles`, `useSkillDraft` with `draft_job_id` polling via `sessionStorage` and inline `generated_skill`, `useDevices`, `useNotifications`, `useAdminUsers`, `useDownloadAndHistory`).
* **`components/`** — reusable UI primitives (`ui/`) and domain components for the builder (`builder/HintPanel.tsx`, `builder/SkillDraftCard.tsx`, `MyBundles.tsx`, and others).
* **`pages/`** — application pages:
  * `ConfiguratorPage.tsx` — main multi-agent bundle builder, AI-powered `HintPanel`, skill generation and editing, and `.zip` export.
  * `ProfilePage.tsx`, `NotificationsPage.tsx` — profile, token-usage progress bar, skill/tool library, device management, and notifications.
  * `admin/UsersPage.tsx`, `admin/UserProfilePage.tsx` — admin panel (roles, token limits, and private-content audit).
  * `auth/*` — `LoginPage`, `SignupPage`, `ConfirmEmailPage`, `ForgotPasswordPage`, and `ResetPasswordPage`.
* **Build and testing:**
  * The production bundle in `vite.config.ts` is split into cacheable vendor chunks (`react-vendor`, `query-vendor`, `ui-vendor`) plus a compact `index` chunk.
  * Test infrastructure: **Vitest + React Testing Library + MSW (Mock Service Worker)** with `isolate: false` (23 test files / 111 tests covering APIs, hooks, authentication, pages, and components).
