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
Browser (localhost:3000)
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

### Services & Ports

| Service | Port | Purpose |
| --- | --- | --- |
| `frontend` | `3000` | React SPA served by Nginx, proxies `/api/*` to `app` |
| `app` | `8000` | FastAPI HTTP API, OpenAPI docs at `/docs`, metrics at `/metrics` |
| `worker` | `8001` (internal) | ARQ background worker (skill drafts, ingestion, daily Qdrant reconciliation) |
| `postgres` | `5433` | PostgreSQL 16 (catalog, users, bundles, chunks metadata, token usage) |
| `qdrant` | `6333` | Vector database for document chunks |
| `redis` | internal | ARQ job queue, auth/candidate caches, refresh token JTI store |
| `searxng` | `8080` | Local metasearch engine for knowledge discovery |
| `llama-judge` | `8081` | Local `llama.cpp` server (CUDA) for document relevance judging |
| `prometheus` | `9090` | Metrics scraping and TSDB |
| `grafana` | `3001` | Pre-provisioned dashboards (default `admin` / `admin`) |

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

Create a `.env` file in the repository root with the required settings (see [Environment Variables](#environment-variables) below).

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
- Grafana: `http://localhost:3001`
- Prometheus: `http://localhost:9090`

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
