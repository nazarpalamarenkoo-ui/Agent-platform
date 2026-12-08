# AgentHub

Web control plane and RAG backend for assembling, versioning, and exporting multi-agent configurations.

Users compose **Config Bundles** from reusable **Agent Profiles**, **Skills** (`SKILL.md`), **MCP Tools**, and **Knowledge Packs**, get LLM-assisted setup suggestions with gap detection, generate grounded skill drafts from indexed documentation, and export bundles as `.zip` archives or pull them from a local runtime via scoped device tokens.

---

## Core Capabilities

- **Bundle Configurator** — combine one or more agent profiles (private or global) with skills, MCP tools, and knowledge packs; clone, version, and export bundles as `.zip`.
- **Catalog Hint & Skill Draft Pipeline** — describe a task in plain text (`POST /catalog/hint`); the backend selects matching profiles/skills/tools/packs, identifies missing capabilities (*gaps*), and queues grounded `SKILL.md` draft generation via ARQ workers.
- **Hybrid & Agentic RAG** — ingest local files (PDF, DOCX, Markdown, HTML, plain text), web pages via SearXNG discovery + LLM judge (`llama.cpp`), `llms.txt` indexes, and GitHub documentation repositories into Qdrant + PostgreSQL. Retrieval combines dense embeddings, BM25, RRF fusion, cross-encoder reranking, and optional agentic multi-step search.
- **Multi-User Isolation & RBAC** — roles (`user`, `admin`, `super_admin`), private user-scoped profiles/skills/tools, per-user token quotas with real LLM usage accounting, and JWT access + HttpOnly rotating refresh tokens.
- **Runtime Device Access** — issue and revoke per-device tokens (`device_access_token`) bound to a bundle or full runtime scope.
- **Observability** — structured JSON logging with `X-Request-ID` propagation across API and ARQ workers, Prometheus metrics (`/metrics` on API and worker), and pre-provisioned Grafana dashboards.

---

## Architecture

```
Browser (127.0.0.1:3000)
   │
   ▼
Nginx (frontend) ──/api──► FastAPI (app :8000) ──► PostgreSQL (:5433)
                                  │                 Qdrant     (:6333)
                                  ▼                 Redis      (queue + cache)
                            ARQ Worker (:8001) ───► SearXNG    (:8080)
                                                    llama.cpp  (:8081, CUDA)

Prometheus (:9090) scrapes API + Worker ──► Grafana (:3001)
```

For the full system breakdown (data model, pipelines, auth flow, caching, and scaling notes), see [ARCHITECTURE.md](ARCHITECTURE.md).

### Frontend

The frontend is a React single-page application in `frontend/`, built with React 19, TypeScript, Vite, React Router, TanStack Query, and Tailwind CSS. In Docker, Nginx serves the production bundle and proxies `/api/*` requests to the FastAPI service. During local development, Vite serves the app and uses the configured API base URL.

The main user journey is:

1. **Home (`/`)** explains the product and directs visitors to sign in or create an account.
2. **Configurator (`/config`)** combines agent profiles, skills, tools, and knowledge packs into a configuration bundle. The catalog hint can recommend components and queue a skill draft.
3. **Skill draft review** shows the generated `SKILL.md` and its sources for user review before saving it to the private library.
4. **Profile and bundles (`/profile`)** provide access to saved bundles, private skills and tools, device tokens, and export history. A bundle can be downloaded as a ZIP archive.

The application shell and pages are in `frontend/src/pages/` and `frontend/src/layouts/`; reusable builder UI is in `frontend/src/components/builder/`. Typed API modules are in `frontend/src/api/`, shared HTTP and error handling in `frontend/src/lib/http.ts`, and server-state fetching/mutations in `frontend/src/hooks/`. Authentication uses an in-memory access token with the refresh token held in an HttpOnly cookie; `RequireAuth` and `GuestOnly` guard routes. See [ARCHITECTURE.md](ARCHITECTURE.md#10-frontend-architecture-frontendsrc) for the full component map.

### Services & Ports

| Service | Port | Purpose |
| --- | --- | --- |
| `frontend` | `127.0.0.1:3000` | React SPA served by Nginx, proxies `/api/*` to `app` |
| `app` | `127.0.0.1:8000` | FastAPI HTTP API, OpenAPI docs at `/docs`, metrics at `/metrics` |
| `worker` | `8001` (internal) | ARQ background worker (skill drafts, ingestion, daily Qdrant reconciliation) |
| `postgres` | `127.0.0.1:5433` | PostgreSQL 16 (catalog, users, bundles, chunks metadata, token usage) |
| `qdrant` | `127.0.0.1:6333` | Vector database for document chunks |
| `redis` | internal | ARQ job queue, auth/candidate caches, refresh token JTI store |
| `searxng` | `127.0.0.1:8080` | Local metasearch engine for knowledge discovery |
| `llama-judge` | `127.0.0.1:8081` | Local `llama.cpp` server (CUDA) for document relevance judging |
| `prometheus` | `127.0.0.1:9090` | Metrics scraping and TSDB |
| `grafana` | `127.0.0.1:3001` | Provisioned dashboards; credentials come from `.env` |
| `phoenix` | `127.0.0.1:6006` | Local OpenTelemetry traces and LLM/RAG spans |
| `loki`, `alloy` | internal | Container log collection and storage |

All host-published ports bind to loopback (`127.0.0.1`) for local development and interview demos. Internal service-to-service traffic stays on the Compose network. This Compose file still bind-mounts source code for development; use a separate hardened deployment, TLS, secret management, backups, and restricted admin access before any network-facing deployment.

---

## Stack

- **Backend:** Python 3.11, FastAPI, SQLAlchemy 2 (asyncpg), Alembic, ARQ, Redis, Qdrant, Sentence-Transformers / CrossEncoder, PyMuPDF, `uv`
- **Frontend:** React 19, TypeScript, Vite 8, TanStack Query, React Router 7, Tailwind CSS, Vitest + MSW
- **Infra:** Docker Compose, Nginx, PostgreSQL 16, Qdrant, Redis 7, SearXNG, `llama.cpp`, Prometheus, Grafana

---

## Quick Start (Docker)

### Prerequisites

- Docker and Docker Compose (BuildKit enabled)
- NVIDIA GPU + NVIDIA Container Toolkit if you run the local `llama-judge` service (place `qwen2.5-3b-instruct-q4_k_m.gguf` in `./models/`; otherwise point `JUDGE_BASE_URL` to any OpenAI-compatible endpoint and omit `llama-judge`)

### 1. Configure `.env`

Copy `.env.example` to `.env` in the repository root, then replace all `CHANGE_ME` values. The demo seed needs a strong `DEMO_ADMIN_PASSWORD`; Grafana requires a separate strong `GRAFANA_ADMIN_PASSWORD` and Compose refuses the insecure `admin/admin` default. Set `MODEL_API_KEY` for catalog suggestions and skill drafting. SMTP is needed for self-service signup and password recovery; the seeded demo admin can sign in without email delivery. Keep `.env` local and do not include it in screenshots or commits.

### 2. Start the stack

```bash
docker compose up --build -d
```

### 3. Run database migrations

```bash
docker compose exec app alembic upgrade head
```

### 4. Open the app

- Web UI: `http://localhost:3000`
- API docs: `http://localhost:8000/docs`
- Grafana: `http://127.0.0.1:3001`
- Prometheus: `http://127.0.0.1:9090`
- Phoenix traces: `http://127.0.0.1:6006`

### Prepare repeatable demo data

After the containers are healthy, apply migrations and create a demo administrator, sample domains, three knowledge packs, and a starter bundle:

```bash
docker compose exec app alembic upgrade head
docker compose exec app python -m scripts.seed_demo
```

The seed is idempotent: it adds missing records and links without deleting data, resetting passwords, or changing an existing user's role. It refuses to reuse a non-admin account. Sign in with the `DEMO_ADMIN_EMAIL` and `DEMO_ADMIN_PASSWORD` from `.env`, open the configurator, and use **MVP Demo Bundle** as the starting point. The packs are catalog fixtures; queue web discovery for one to add source documents to RAG. A ready bundle does not imply its packs already contain indexed documents.

Run the optional full-flow smoke test to verify catalog hint, web discovery, RAG indexing and retrieval, grounded skill generation, bundle attachment, and ZIP export:

```bash
docker compose exec app python -m scripts.smoke_demo
```

The smoke test calls the configured LLM provider and local judge, then creates or reuses `mvp-smoke-linux-kernel` and saves a grounded skill in `MVP Demo Bundle`. It reports if the hint-selected packs have no relevant indexed sources and continues with the fixed, indexed smoke pack. It does not reset data; repeated runs reuse the pack and can add another skill to the bundle. Use a fresh demo account for a presentation run if the hourly hint/draft rate limit was reached during rehearsal.

For the full demo flow, verify that the `worker`, `searxng`, `llama-judge`, and `qdrant` services are healthy. Local web discovery requires the configured GGUF judge model and NVIDIA Container Toolkit; alternatively point `JUDGE_BASE_URL` at a compatible judge endpoint and omit the `llama-judge` service.

---

## Environment Variables

Core variables read by `backend/src/config.py`:

| Group | Variables |
| --- | --- |
| Database | `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `DATABASE_URL`, `DATABASE_URL_LOCAL` |
| Storage & Queue | `REDIS_URL`, `QDRANT_URL`, `QDRANT_COLLECTION`, `SEARXNG_URL` |
| Auth & App | `JWT_SECRET_KEY`, `PROJECT_NAME`, `FRONTEND_URL` |
| SMTP Mail | `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_FROM`, `MAIL_STARTTLS`, `MAIL_SSL_TLS`, `USE_CREDENTIALS` |
| LLM & Judge | `MODEL_API_KEY`, `AGENTIC_STRATEGY` (`llm` \| `heuristic`), `JUDGE_BASE_URL`, `JUDGE_MODEL`, `JUDGE_API_KEY`, `JUDGE_TIMEOUT`, `JUDGE_BATCH_SIZE`, `JUDGE_ACCEPTANCE_THRESHOLD`, `JUDGE_MAX_TOKENS`, `JUDGE_USE_JSON_SCHEMA` |
| Discovery | `DISCOVERY_MAX_RESULTS_PER_QUERY`, `RANKER_TOP_N` |
| Monitoring (optional) | `GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD` |

---

## Local Development

Start only the backing infrastructure in Docker:

```bash
docker compose up -d postgres qdrant redis searxng
```

### Backend

```bash
cd backend
uv sync
alembic upgrade head
uvicorn src.main:app --reload --port 8000
```

In a second terminal, start the ARQ worker:

```bash
cd backend
arq src.worker.arq_worker.WorkerSettings
```

### Frontend

```bash
cd frontend
npm ci
npm run dev
```

---

## Testing

### Backend

```bash
cd backend
pytest -q
```

### Frontend

```bash
cd frontend
npm test -- --run
npm run build
```

---

## Product Readiness Roadmap

This roadmap separates a repeatable local demo from a product that can be offered to external users. The current Compose setup is intended for local development and demos; it is **not a production deployment**. Complete the phases in order and keep the acceptance checks as release gates.

### Phase 1 — Repeatable demo / MVP

- [x] Provide an idempotent demo seed and a documented end-to-end smoke flow.
- [x] Keep local Compose host ports bound to `127.0.0.1` and require an explicit Grafana password.
- [x] Show a clear outcome when a selected pack has no relevant indexed sources.

**Exit criteria:** the demo can be repeated successfully from the documented starting state, the no-source case is understandable, and the presenter can explain each component shown.

### Phase 2 — Public beta quality

- [ ] Add a CI pipeline for backend lint/type checks and tests, frontend lint/tests/build, database migration checks, and dependency/image vulnerability scanning.
- [ ] Add browser-level end-to-end coverage for sign-up/sign-in, the bundle builder, draft review, and export, including empty, loading, and failure states.
- [ ] Define and exercise retry, timeout, idempotency, and failure handling for ARQ jobs; expose failed jobs so they can be inspected and retried safely.
- [ ] Review authorization and ownership checks for every user-owned resource; add tests for cross-user access and admin-only actions.
- [ ] Document user-facing behavior and support procedures, including email setup, account recovery, source discovery, and known limits of grounded generation.

**Exit criteria:** changes are checked automatically, core flows have repeatable browser coverage, background failures are diagnosable, and user data boundaries have explicit tests.

### Phase 3 — Production deployment and operations

- [ ] Create a production deployment configuration separate from the development Compose file: immutable built images, no source-code bind mounts, private database/vector/monitoring networks, and only the required web entry point exposed.
- [ ] Terminate HTTPS at a maintained reverse proxy or load balancer; configure production CORS, trusted hosts, secure cookies, and authenticated access to operational dashboards.
- [ ] Move secrets to the deployment environment's secret manager, rotate credentials, and remove insecure defaults from every deployment path.
- [ ] Set up automated PostgreSQL and Qdrant backups, retention policies, and scheduled restore drills with documented recovery objectives.
- [ ] Define service-level indicators and alert thresholds for API errors/latency, worker queue age/failures, database and Qdrant availability, and LLM provider errors/limits. Route alerts to an actively monitored channel.
- [ ] Set retention and deletion policies for accounts, generated content, logs, traces, and indexed source data; verify that account deletion removes or anonymizes associated records as intended.
- [ ] Deploy through staging before production, with controlled Alembic migrations, rollback guidance, release notes, and a post-deploy smoke check.

**Exit criteria:** a staging restore and release have been exercised, production services are not directly exposed, operators receive actionable alerts, and deployment/recovery steps are documented and tested.

### Phase 4 — Ongoing product improvement

- [ ] Collect user feedback on saved, edited, and discarded drafts with clear consent and a defined retention policy.
- [ ] Build a reviewed evaluation dataset and run deterministic checks plus faithfulness/relevance evaluations when prompts or retrieval settings change.
- [ ] Use trace and feedback evidence to prioritize quality improvements; do not treat LLM judge scores as a substitute for human review.
- [ ] Track product adoption and operational cost with privacy-aware metrics, then prioritize improvements based on observed usage.

**Exit criteria:** product changes are informed by reviewed user outcomes and repeatable quality checks, with data collection and retention documented.

### Readiness labels

- **Demo-ready:** Phase 1 exit criteria pass on the target demo machine.
- **Public-beta-ready:** Phase 2 exit criteria pass and users are told the service is a beta with its current limits.
- **Production-ready:** Phase 3 exit criteria pass in the intended deployment environment; a successful local Docker demo alone does not meet this bar.

---

## Project Layout

```
.
├── backend/
│   ├── alembic/             # Database migrations
│   ├── src/
│   │   ├── api/             # FastAPI routers, auth, schemas
│   │   ├── catalog/         # Hint selection & skill draft generation
│   │   ├── core/            # Logging, Prometheus metrics, security
│   │   ├── db/              # SQLAlchemy models and enums
│   │   ├── knowledge/       # Discovery, fetching, ingestion, hybrid & agentic RAG
│   │   ├── repositories/    # Data access layer
│   │   ├── services/        # Business logic
│   │   └── worker/          # ARQ tasks & scheduled maintenance
│   └── tests/               # Unit and integration tests
├── frontend/
│   ├── src/                 # React app (pages, builder components, hooks, API client)
│   └── tests/               # Vitest + MSW unit tests
├── monitoring/              # Prometheus config & Grafana provisioning
├── searxng/                 # SearXNG configuration
├── models/                  # Local GGUF models for llama-judge (not committed)
├── docker-compose.yml
└── LICENSE
```

---

## License

This project is licensed under the MIT License — see [LICENSE](LICENSE) for details.
