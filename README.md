# DocIntelAI

> An AI research assistant for SEC filings. Ask plain-English questions, get answers with inline citations traced back to the exact passage in the source document.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-TypeScript-61DAFB?logo=react&logoColor=white)
![Supabase](https://img.shields.io/badge/Supabase-pgvector-3ECF8E?logo=supabase&logoColor=white)
![Gemini](https://img.shields.io/badge/LLM-Google%20Gemini-4285F4?logo=google&logoColor=white)
![CI](https://github.com/akphp7/DocIntelAI/actions/workflows/ci.yml/badge.svg)
![License](https://img.shields.io/badge/license-MIT-green)

---

## The Problem

Financial analysts spend half their week just *reading* 10-K filings before they can produce any original insight. DocIntelAI eliminates that intake work.

- Ask questions about **GOOGL, AMZN, AAPL, MSFT, NVDA** 10-K filings (2021–2025) in plain English
- Get answers with **numbered inline citations** pointing to the exact passage in the source document
- Every answer is **fail-closed** — the system blocks responses it cannot verify against retrieved source text

---

## High-Level Architecture

Two paths: the **live chat path** that serves users, and the **ingestion path** that prepares SEC filings for retrieval.

```mermaid
flowchart LR
    user[Analyst] --> browser[Browser\nReact chat app]

    subgraph backend_svc[Backend Service\nFastAPI + PydanticAI]
        auth_verify[JWT Verify]
        retrieval[Hybrid Retrieval\npgvector + FTS + RRF]
        agent[PydanticAI Agent\nAnswer Synthesis]
        validator[Grounding Validator\nfail-closed]
        rate_limit[Rate Limiter\n5 req / 60s per user]
        stream[SSE Stream]
    end

    subgraph supabase[Supabase]
        auth[Auth\nJWT session]
        db[(Postgres\nchunks + embeddings\nchats + citations)]
    end

    gemini[Google Gemini\nLLM + embeddings]
    corpus[SEC filing corpus\nGOOGL AMZN AAPL MSFT NVDA]
    ingestion[Ingestion pipeline\ndownload, parse, chunk, embed]

    browser -->|sign in| auth
    auth -->|JWT session| browser
    browser -->|chat request + JWT| rate_limit
    rate_limit --> auth_verify
    auth_verify --> retrieval
    retrieval -->|pgvector ANN\nFTS tsvector| db
    retrieval --> agent
    agent -->|generate answer| gemini
    agent --> validator
    validator --> stream
    stream -->|stream answer + citations| browser

    corpus --> ingestion
    ingestion -->|batch embed| gemini
    ingestion -->|store chunks + vectors| db
```

---

## Chat Turn — Internal Pipeline

What happens inside the backend on each user message:

```mermaid
flowchart LR
    Q([User Question]) --> KW

    subgraph pipeline[FastAPI Turn Pipeline]
        direction LR
        KW["Query Plan\n──────────────\nplain code, no LLM\nticker, year,\nFTS keywords"] --> HS
        HS["Hybrid Search\n──────────────\npgvector HNSW\n+ Postgres tsvector\ncandidates"] --> RRF
        RRF["RRF Fusion\n──────────────\nReciprocal Rank Fusion\nmerges semantic + lexical\ntop-k chunk IDs"] --> NH
        NH["Neighbor Hydration\n──────────────\nfetch anchor chunks\n+ adjacent neighbors\nsingle bulk query"] --> AG
        AG["PydanticAI Agent\n──────────────\ngemini-3.1-flash-lite\ngrounded synthesis\ncitations enforced"] --> AC
        AC["Citation Auto-Correction\n──────────────\nUUID markers → [1][2][3]\nre-index + deduplicate\nbefore validation"] --> GV
        GV["Grounding Validator\n──────────────\ngemini-3.5-flash-lite judge\nverifies each claim\nagainst raw chunk text"] --> SS
        SS["SSE Stream\n──────────────\nstream text deltas\n+ citation events\npersist turn to DB"]
    end

    SS --> UI([React Frontend\nStreaming + Inline Citations])
```

---

## Architectural Goals

- **Trust first.** Every factual claim must be citable. The system fails clearly when the corpus does not support an answer.
- **Thin browser.** The React SPA renders chat state and streams responses. It never holds service-role credentials or calls the LLM directly.
- **Authoritative backend.** Retrieval, grounding, citation checks, rate limiting, and database writes happen exclusively in FastAPI.
- **Typed LLM boundary.** PydanticAI agents have explicit dependency injection, typed output schemas, and tool boundaries — keeping the LLM path testable.
- **Hybrid retrieval.** `pgvector` for semantic similarity + Postgres full-text search for keyword precision, fused with Reciprocal Rank Fusion.

---

## Key Engineering Work

### Sequential DB Session — 92% Retrieval Latency Reduction

The original hybrid search used `ThreadPoolExecutor` with each thread opening a new DB connection. Supabase's Supavisor pooler exhausted under this pattern, causing query times up to **14.0s**.

Restructuring to sequential execution on a **single reused SQLAlchemy session** dropped retrieval from **14.0s → 1.1s** (92% reduction, zero pool overhead).

### IPv6 Socket Patch — Eliminating 170-Second DNS Hangs

Campus firewalls advertise IPv6 DNS records but silently drop IPv6 packets. Python's `httpx` hung up to 170s before IPv4 fallback on every cold Supabase connection. A targeted `socket.getaddrinfo` monkey-patch at app startup forces `AF_INET`, eliminating the hang entirely.

### Per-User Sliding-Window Rate Limiter

`app/middleware/rate_limit.py` — 5 requests per 60-second window per authenticated user. Uses `asyncio.Lock` + `collections.deque` of monotonic timestamps. Timestamps older than the window are evicted O(1) amortised. Returns HTTP 429 with `Retry-After` before the LLM turn begins.

Validated with 5 unit tests using mocked `time.monotonic()` — zero real API calls.

### Fail-Closed Grounding Validator

After synthesis, a separate judge LLM (`gemini-3.5-flash-lite`) verifies each cited claim against the raw chunk text. If any claim fails, the turn is **blocked** and flagged "unverified" on the frontend. The agent is architecturally prevented from fabricating external knowledge.

### Citation Auto-Correction Pipeline

`gemini-3.1-flash-lite` frequently writes raw UUID chunk IDs instead of sequential citation integers. A post-processing layer automatically translates UUID markers to 1-based sequential indexes and re-indexes citations before the grounding validation step.

---

## Benchmark Results

> Measured with `scripts/benchmark.py` — 10 representative financial queries, free Gemini tier, campus network with WARP VPN.

| Stage | p50 | p95 | mean |
|---|---|---|---|
| Keyword extraction | 1.38s | 2.42s | 1.53s |
| Query embedding | 0.78s | 1.17s | 0.87s |
| Hybrid retrieval | 8.36s* | 12.95s | 8.49s |
| Agent reasoning | 28.58s | 36.83s | 25.47s |
| Grounding validation | 4.72s | 13.12s | 5.76s |
| **Full turn end-to-end** | **44.6s** | **52.5s** | **42.1s** |

**Answered: 10/10 (100%). Citation validation passed: 4/10 (40%).**

> *On an unconstrained mobile network retrieval was about 1.1s p50.
>
> **These figures predate the current version and need a re-run.** The old script timed keywords, embedding and retrieval separately and then again inside the agent, so the end-to-end figure is overstated. At that time the agent also saw only the first 800 characters of each chunk, while the judge checked the full text.

---

## Stack

| Layer | Choice |
|---|---|
| Backend | Python 3.12 + FastAPI + Uvicorn |
| LLM orchestration | PydanticAI (typed agentic pipeline) |
| Agent model | `gemini-3.1-flash-lite` (grounded synthesis) |
| Grounding judge | `gemini-3.5-flash-lite` (isolated citation validation) |
| Embeddings | `gemini-embedding-2` (768-dim) |
| Vector search | pgvector HNSW (cosine similarity) |
| Keyword search | Postgres `tsvector` / GIN index |
| Hybrid ranking | Reciprocal Rank Fusion (Python, no extra dep) |
| Rate limiting | Sliding-window token bucket (`asyncio.Lock` + `deque`) |
| Database | Supabase Postgres + Supavisor connection pooler |
| Auth | Supabase Auth (JWT) |
| ORM + Migrations | SQLAlchemy 2.0 + Alembic |
| Frontend | Vite + React + TypeScript |
| UI components | Tailwind CSS v4 + Shadcn/ui |
| Package mgmt | `uv` (backend) / `pnpm` (frontend) |

---

## Data Model

| Table | Purpose |
|---|---|
| `users` | One row per authenticated user, keyed by Supabase `auth.users.id` |
| `chat_threads` | Thread metadata, owner, title, timestamps |
| `chat_messages` | User and assistant messages in order |
| `message_citations` | Normalized citation records linked to assistant messages |
| `source_documents` | Filing metadata + normalized Markdown content |
| `document_chunks` | Chunk text, 768-dim embedding, `tsvector`, page, section, ticker metadata |

---

## Repo Layout

```text
docintel/
├── README.md
├── data/
│   └── download.py                  # SEC EDGAR downloader (EDGAR API)
├── backend/
│   ├── app/
│   │   ├── __init__.py              # IPv4 socket patch applied at startup
│   │   ├── main.py                  # FastAPI app + CORS + routers
│   │   ├── config.py                # All env vars via pydantic-settings
│   │   ├── api/
│   │   │   └── chat.py              # /chat/stream with rate limiting
│   │   ├── assistant/
│   │   │   ├── agent.py             # PydanticAI agent definition
│   │   │   ├── deps.py              # Runtime dependency dataclass
│   │   │   ├── outputs.py           # GroundedAnswer + Citation types
│   │   │   └── instructions.md      # System prompt + product contract
│   │   ├── chat/
│   │   │   ├── orchestrator.py      # Coordinates one turn end-to-end
│   │   │   ├── messages.py          # AI SDK message conversion
│   │   │   └── streaming.py         # SSE event emitters
│   │   ├── grounding/
│   │   │   └── validator.py         # Fail-closed citation validator
│   │   ├── middleware/
│   │   │   └── rate_limit.py        # Sliding-window rate limiter
│   │   ├── retrieval/
│   │   │   ├── retriever.py         # Hybrid FTS + semantic + RRF
│   │   │   ├── queries.py           # pgvector + tsvector SQL
│   │   │   └── fusion.py            # Reciprocal Rank Fusion
│   │   └── database/
│   │       ├── models.py            # SQLAlchemy table models
│   │       ├── chats.py             # Thread + message persistence
│   │       └── documents.py         # Chunk + embedding queries
│   ├── ingest/
│   │   ├── chunk_and_embed.py       # Chunker + Gemini batch embedding
│   │   └── embeddings.py            # Retry + exponential backoff
│   ├── scripts/
│   │   └── benchmark.py             # End-to-end latency benchmark
│   └── tests/
│       └── middleware/
│           └── test_rate_limit.py   # 5 unit tests (mocked time)
└── frontend/
    └── src/
        ├── components/chat/         # Chat UI, citations, pipeline status
        ├── hooks/                   # useSession, useThreads, useChatTransport
        └── pages/                   # Login, SignUp, Chat
```

---

## Local Setup

### Prerequisites

- Python 3.12+ with [`uv`](https://docs.astral.sh/uv/)
- Node.js LTS with [`pnpm`](https://pnpm.io/)
- [Supabase](https://supabase.com) project (free tier works)
- [Google AI Studio](https://aistudio.google.com/apikey) API key

### 1. Clone and configure

```bash
git clone https://github.com/akphp7/DocIntelAI.git
cd DocIntelAI
```

```bash
cd backend
cp .env.example .env      # fill in GEMINI_API_KEY, SUPABASE_*, DATABASE_URL
uv sync
uv run alembic upgrade head
```

```bash
cd frontend
cp .env.example .env      # fill in VITE_SUPABASE_URL, VITE_SUPABASE_ANON_KEY
pnpm install
```

### 2. Ingest SEC filings

```bash
cd backend
uv sync --group ingest      # adds Docling, needed only for this step
uv run python -m ingest.load_source_documents
uv run python -m ingest.load_missing_chunks   # repeat daily on the free tier until complete
```

### 3. Run

```bash
# Terminal 1
cd backend && uv run uvicorn app.main:app --reload

# Terminal 2
cd frontend && pnpm dev
```

Open `http://localhost:5173`, sign up, and start asking.

### 4. Benchmark

```bash
cd backend && uv run python scripts/benchmark.py
```

### 5. Unit tests

```bash
cd backend && uv run pytest -m "not integration" --ignore=tests/ingest
```

---

## Environment Variables

**`backend/.env.example`**

```
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_ANON_KEY=
SUPABASE_SERVICE_ROLE_KEY=
DATABASE_URL=postgresql://...pooler.supabase.com:5432/postgres
GEMINI_API_KEY=
```

**`frontend/.env.example`**

```
VITE_SUPABASE_URL=https://your-project.supabase.co
VITE_SUPABASE_ANON_KEY=
VITE_API_BASE_URL=http://localhost:8000
```

---

## Sample Questions

- *"What were Google's total revenues and operating income by segment in fiscal 2024?"*
- *"How did Amazon describe AWS growth drivers in its 2024 10-K?"*
- *"What antitrust proceedings does Alphabet disclose in its 2024 annual report?"*
- *"How do major tech companies characterise AI as a business risk?"*
- *"What was Apple's R&D spend trend from 2022 to 2024?"*

---

## Non-Goals

- No Next.js, SSR, or server components
- No direct LLM calls from the browser
- No separate managed vector database outside Supabase
- No multi-tenant architecture
- No real-time market data or stock recommendations

---

## License

MIT
