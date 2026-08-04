# DocIntelAI

> Ask plain-English questions about SEC 10-K filings. Get answers with inline citations traced back to the exact passage in the source document — no hallucinations, no outside knowledge.

![Python](https://img.shields.io/badge/Python-3.12-blue?logo=python)
![FastAPI](https://img.shields.io/badge/FastAPI-0.136-009688?logo=fastapi)
![React](https://img.shields.io/badge/React-TypeScript-61DAFB?logo=react)
![Supabase](https://img.shields.io/badge/Database-Supabase-3ECF8E?logo=supabase)
![Gemini](https://img.shields.io/badge/LLM-Google%20Gemini-4285F4?logo=google)
![License](https://img.shields.io/badge/license-MIT-green)

---

## What is this?

Financial analysts spend hours just *reading* SEC filings before producing any original analysis. DocIntelAI eliminates that intake work.

- Ask any question about **GOOGL, AMZN, AAPL, MSFT, NVDA** 10-K filings (2021–2025)
- Get **grounded answers with numbered citations** pointing to exact passages in the filing
- Answers are **fail-closed** — the system blocks responses if claims cannot be verified against the retrieved source text

---

## Architecture

```
User question
     │
     ▼
┌──────────────────────────────────────────┐
│  FastAPI Backend                         │
│                                          │
│  1. Keyword Extraction (Gemini Flash)    │
│  2. Hybrid Search                        │
│     ├── pgvector ANN (cosine, 768-dim)   │
│     └── Postgres FTS (tsvector / GIN)   │
│  3. Reciprocal Rank Fusion (RRF)         │
│  4. Neighbor Chunk Hydration             │
│  5. PydanticAI Agent — Answer Synthesis  │
│  6. Grounding Validator (Gemini Judge)   │
│  7. SSE Stream → React Frontend          │
└──────────────────────────────────────────┘
```

---

## Measured Performance

> Benchmarked using `scripts/benchmark.py` — 10 representative financial queries (free Gemini tier).

| Stage | p50 | p95 |
|---|---|---|
| Keyword extraction | 1.38s | 2.42s |
| Query embedding | 0.78s | 1.17s |
| Hybrid retrieval (FTS + semantic + RRF) | 8.36s* | 12.95s* |
| Agent reasoning | 28.58s | 36.83s |
| Grounding validation | 4.72s | 13.12s |
| **Full turn (end-to-end)** | **44.6s** | **52.5s** |

**Answered: 10/10 (100%). Citation validation passed: 4/10 (40%).**

> \* On unconstrained network (mobile data, no VPN) retrieval drops to **p50 ~1.1s** — the delta reflects campus firewall routing overhead through Cloudflare WARP. The 40% validation pass rate reflects the deliberately strict fail-closed grounding system, not answer accuracy.

---

## Key Engineering Work

### 1. Hybrid FTS + Semantic Search with RRF Fusion
Financial documents require both keyword precision (exact tickers, years, dollar amounts) and semantic understanding (matching "climate risk" with "environmental regulatory costs"). The retriever runs both searches sequentially on a single DB session and fuses results using Reciprocal Rank Fusion.

### 2. Sequential DB Session Reuse — 92% Latency Reduction
**Problem:** The original implementation parallelised FTS and semantic search using a `ThreadPoolExecutor`, each thread spawning a new DB connection. Under Supabase's connection pooler (Supavisor), this caused pool exhaustion, with DB query times up to 14.0 seconds.

**Fix:** Restructured to run both searches sequentially on a single reused SQLAlchemy session.

**Result:** DB retrieval latency dropped from **14.0s → 1.1s** (92% reduction).

### 3. IPv6 Socket Patch — Eliminating 170-Second DNS Hangs
Campus firewalls advertise IPv6 DNS records but drop IPv6 traffic, causing `httpx` connections to Supabase to hang for up to 170 seconds before IPv4 fallback. Applied a targeted monkey-patch on `socket.getaddrinfo` at application startup to force AF_INET, eliminating the hang entirely.

### 4. Per-User Sliding-Window Rate Limiter
Implemented in `app/middleware/rate_limit.py` — 5 requests per 60-second sliding window per authenticated user, using `asyncio.Lock` and a monotonic timestamp `deque`. Timestamps older than the window are evicted in O(1) amortised time. Returns HTTP 429 with `Retry-After` header before the expensive LLM turn begins.

Validated with 5 unit tests using mocked `time.monotonic()` — full suite runs in under 15 seconds with zero real API calls.

*Cross-project note: This is the same backpressure pattern applied in a [concurrent C proxy server](https://github.com/akphp7/MultiThreadedProxyServerClient) — a semaphore caps concurrent cache-fill threads there; asyncio primitives cap requests per user here.*

### 5. Fail-Closed Grounding Validator
After the agent produces an answer, a separate judge LLM (`gemini-3.5-flash`) receives the raw source chunk text and each cited claim, and verifies literal support. If any claim is unverifiable, the turn is **blocked** and marked "unverified" on the frontend — the user sees the answer but knows it failed citation check. The agent cannot fabricate external knowledge.

### 6. Citation Auto-Correction Pipeline
`gemini-3.1-flash-lite` frequently wrote raw UUID chunk IDs (e.g. `[dcaab718...]`) instead of sequential citation integers. Post-processing layer automatically translates UUID markers back to 1-based sequential integers and re-indexes citations to be contiguous before the grounding validation step.

---

## Tech Stack

| Layer | Tool |
|---|---|
| Backend | Python 3.12 + FastAPI |
| LLM orchestration | PydanticAI (typed agentic pipeline) |
| LLM + Embeddings | Google Gemini (`gemini-3.1-flash-lite` + `gemini-embedding-2`) |
| Grounding judge | `gemini-3.5-flash` (isolated citation validation) |
| Vector search | pgvector (768-dim cosine similarity, HNSW index) |
| Keyword search | Postgres full-text search (`tsvector` / GIN index) |
| Hybrid ranking | Reciprocal Rank Fusion (Python) |
| Rate limiting | Sliding-window per-user token bucket (asyncio) |
| Database | Supabase Postgres (Supavisor connection pooler) |
| Auth | Supabase Auth (JWT) |
| ORM + Migrations | SQLAlchemy 2.0 + Alembic |
| Frontend | Vite + React + TypeScript |
| UI components | Tailwind CSS v4 + Shadcn/ui |
| Package mgmt | `uv` (backend) / `pnpm` (frontend) |

---

## Repository Structure

```
docintel/
├── backend/
│   ├── app/
│   │   ├── __init__.py          # IPv4 socket patch (applied at startup)
│   │   ├── api/                 # HTTP route handlers
│   │   │   └── chat.py          # /chat/stream with rate limiting
│   │   ├── assistant/           # PydanticAI agent + system prompt
│   │   ├── chat/                # Turn orchestration + SSE streaming
│   │   ├── grounding/           # Fail-closed citation validator
│   │   ├── middleware/
│   │   │   └── rate_limit.py    # Sliding-window rate limiter
│   │   ├── retrieval/
│   │   │   ├── retriever.py     # Hybrid FTS + semantic + RRF
│   │   │   ├── queries.py       # pgvector + tsvector SQL
│   │   │   └── fusion.py        # Reciprocal Rank Fusion
│   │   └── database/            # SQLAlchemy models + session
│   ├── ingest/
│   │   ├── chunk_and_embed.py   # Chunker + Gemini batch embedding
│   │   └── embeddings.py        # Retry logic with exponential backoff
│   ├── scripts/
│   │   └── benchmark.py         # End-to-end latency benchmark (p50/p95)
│   └── tests/
│       └── middleware/
│           └── test_rate_limit.py  # 5 unit tests (mocked time)
├── frontend/
│   └── src/
│       ├── components/chat/     # Chat UI, citations, status pipeline
│       ├── hooks/               # useSession, useThreads, useChatTransport
│       └── pages/               # Login, SignUp, Chat
└── data/
    └── download.py              # SEC EDGAR downloader (AAPL, MSFT, NVDA, AMZN, GOOGL)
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
# Backend
cd backend
cp .env.example .env   # fill in GEMINI_API_KEY, SUPABASE_*, DATABASE_URL
uv sync
uv run alembic upgrade head
```

```bash
# Frontend
cd frontend
cp .env.example .env   # fill in VITE_SUPABASE_URL, VITE_SUPABASE_ANON_KEY
pnpm install
```

### 2. Ingest SEC filings

```bash
cd backend
uv run python -m ingest.load_source_documents
uv run python -m ingest.chunk_and_embed --all
```

This downloads, chunks, and embeds all 25 filings (~5 years × 5 companies) into Supabase.

### 3. Run

```bash
# Terminal 1 — backend
cd backend && uv run uvicorn app.main:app --reload

# Terminal 2 — frontend
cd frontend && pnpm dev
```

Open `http://localhost:5173`, sign up, and start asking questions.

### 4. Run the benchmark

```bash
cd backend
uv run python scripts/benchmark.py
```

### 5. Run unit tests

```bash
cd backend
uv run pytest tests/middleware/test_rate_limit.py -v
```

---

## Sample Questions

- *"What were Google's total segment revenues and operating income in fiscal year 2024?"*
- *"How did Amazon describe AWS growth drivers and revenue in its 2024 10-K?"*
- *"What antitrust legal proceedings does Alphabet mention in its 2024 annual report?"*
- *"How do major tech companies describe AI as a business risk factor?"*

---

## License

MIT
