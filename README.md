# DocIntelAI

> An AI research assistant for SEC filings. Ask plain-English questions, get answers with inline citations traced back to the exact passage in the source document.

### [Open the live app →](https://docintelai-v6mn.onrender.com)

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-TypeScript-61DAFB?logo=react&logoColor=white)
![Supabase](https://img.shields.io/badge/Supabase-pgvector-3ECF8E?logo=supabase&logoColor=white)
![Gemini](https://img.shields.io/badge/LLM-Google%20Gemini-4285F4?logo=google&logoColor=white)
![CI](https://github.com/akphp7/DocIntelAI/actions/workflows/ci.yml/badge.svg)
![License](https://img.shields.io/badge/license-MIT-green)

![DocIntelAI home page](docs/images/home.png)

---

## The Problem

Financial analysts spend half their week just *reading* 10-K filings before they can produce any original insight. DocIntelAI eliminates that intake work.

- Ask questions about **GOOGL, AMZN, AAPL, MSFT, NVDA** 10-K filings (2021–2025) in plain English
- Get answers with **numbered inline citations** pointing to the exact passage in the source document
- Answers are **fail-closed** — claims the checker rejects are removed or the answer is blocked
- Browse all 25 filings in the **document library**, and limit a question to the ones you choose
- Ask **follow-up questions** such as "What about 2023?" without repeating the company or topic

---

## High-Level Architecture

Two paths: the **live chat path** that serves users, and the **ingestion path** that prepares SEC filings for retrieval.

```mermaid
flowchart LR
    user[Analyst] --> browser[Browser\nReact chat app]
    library[Document Library\nsee all 25 filings]:::new
    scope[Document Picker\nlimit a question to chosen filings]:::new

    subgraph backend_svc[Backend Service\nFastAPI + PydanticAI]
        auth_verify[JWT Verify]
        router[Message Router\nfiling question, library question\nor finance term]:::new
        retrieval[Hybrid Retrieval\npgvector + FTS + RRF]
        agent[PydanticAI Agent\nAnswer Synthesis]
        validator[Grounding Validator\nfail-closed]
        rate_limit[Rate Limiter\n5 req / 60s per user\n+ 100 questions / day]
        stream[SSE Stream]
    end

    subgraph supabase[Supabase]
        auth[Auth\nJWT session]
        db[(Postgres\nchunks + embeddings\nchats + citations)]
    end

    gemini[Google Gemini\nLLM + embeddings]
    backup[Backup Gemini model\nused when the first is slow]:::new
    corpus[SEC filing corpus\nGOOGL AMZN AAPL MSFT NVDA]
    ingestion[Ingestion pipeline\ndownload, parse, chunk, embed]
    loader[Resumable Loader\ncontinues after daily quota]:::new

    browser -->|sign in| auth
    auth -->|JWT session| browser
    browser -->|chat request + JWT| auth_verify
    browser --- library
    browser --- scope
    auth_verify --> rate_limit
    rate_limit --> router
    router --> retrieval
    scope -.-> retrieval
    retrieval -->|pgvector ANN\nFTS tsvector| db
    retrieval --> agent
    agent -->|generate answer| gemini
    agent -.-> backup
    agent --> validator
    validator --> stream
    stream -->|stream answer + citations| browser

    corpus --> ingestion
    ingestion --> loader
    loader -->|batch embed| gemini
    loader -->|store chunks + vectors| db

    classDef new fill:#dcfce7,stroke:#16a34a,color:#14532d
```

---

## Chat Turn — Internal Pipeline

What happens inside the backend on each user message:

```mermaid
flowchart LR
    Q([User Question]) --> MR
    MR["Message Router\n──────────────\nlibrary questions and\nfinance terms get\na direct reply"]:::new --> KW
    CH["Follow-up Context\n──────────────\nearlier question gives\ncompany and year"]:::new -.-> KW
    DP["Document Picker\n──────────────\nsearch only the\nchosen filings"]:::new -.-> HS

    subgraph pipeline[FastAPI Turn Pipeline]
        direction LR
        KW["Keyword Extraction\n──────────────\nplain code, no LLM\nextracts ticker, year,\nFTS keywords"] --> HS
        HS["Hybrid Search\n──────────────\npgvector HNSW\n+ Postgres tsvector\ncandidates"] --> RRF
        RRF["RRF Fusion\n──────────────\nReciprocal Rank Fusion\nmerges semantic + lexical\ntop-k chunk IDs"] --> NH
        NH["Neighbor Hydration\n──────────────\nfetch anchor chunks\n+ adjacent neighbors\nsingle bulk query"] --> AG
        AG["PydanticAI Agent\n──────────────\ngemini-3.1-flash-lite\ngrounded synthesis\ncitations enforced"] --> AC
        AC["Citation Auto-Correction\n──────────────\nUUID markers → [1][2][3]\nre-index + deduplicate\nbefore validation"] --> GV
        GV["Grounding Validator\n──────────────\ngemini-3.5-flash-lite judge\nverifies each claim\nagainst raw chunk text"] --> SS
        SS["SSE Stream\n──────────────\nstream text deltas\n+ citation events\npersist turn to DB"]
    end

    BM["Backup Model\n──────────────\nasked if the first\nis slow or fails"]:::new -.-> AG
    GV -.->|rejected| RT["Second Attempt\n──────────────\nrewrite once using\nthe checker's reason"]:::new
    RT -.-> AG
    SS --> UI([React Frontend\nStreaming + Inline Citations])

    classDef new fill:#dcfce7,stroke:#16a34a,color:#14532d
```

---

## Architectural Goals

- **Trust first.** Every factual claim must be citable. The system fails clearly when the corpus does not support an answer.
- **Thin browser.** The React SPA renders chat state and streams responses. It never holds service-role credentials or calls the LLM directly.
- **Authoritative backend.** Retrieval, grounding, citation checks, rate limiting, and database writes happen exclusively in FastAPI.
- **Typed LLM boundary.** PydanticAI agents have explicit dependency injection, typed output schemas, and tool boundaries — keeping the LLM path testable.
- **Hybrid retrieval.** `pgvector` for semantic similarity + Postgres full-text search for keyword precision, fused with Reciprocal Rank Fusion.
- **Bounded latency.** Search and every model call have a time limit, and a backup model covers slow or failed calls.
- **Measured quality.** A 50-question test set with known answers tracks accuracy, refusals, and response time.

---

## Key Engineering Work

### Sequential DB Session — 92% Retrieval Latency Reduction

The original hybrid search used `ThreadPoolExecutor` with each thread opening a new DB connection. Supabase's Supavisor pooler exhausted under this pattern, causing query times up to **14.0s**.

Restructuring to sequential execution on a **single reused SQLAlchemy session** dropped retrieval from **14.0s → 1.1s** (92% reduction, zero pool overhead).

Hydration also loads only the columns a passage needs. It previously pulled stored vectors and full filing text as well, about **8–11 MB per question**.

### IPv6 Socket Patch — Eliminating 170-Second DNS Hangs

Campus firewalls advertise IPv6 DNS records but silently drop IPv6 packets. Python's `httpx` hung up to 170s before IPv4 fallback on every cold Supabase connection. A targeted `socket.getaddrinfo` monkey-patch at app startup forces `AF_INET`, eliminating the hang entirely.

### Per-User Sliding-Window Rate Limiter

`app/middleware/rate_limit.py` — runs after login, 5 requests per 60-second window per authenticated user. Uses `asyncio.Lock` + `collections.deque` of monotonic timestamps. Timestamps older than the window are evicted O(1) amortised. Returns HTTP 429 with `Retry-After` before the LLM turn begins.

Validated with unit tests using mocked `time.monotonic()` — zero real API calls.

A second limit of 100 questions per day across all users protects the AI quota on the public link.

### Query Planner and Message Router

`app/assistant/query_plan.py` finds companies, years, and metrics in plain code, which removed one LLM call from every search. Comparison questions are split into one search per company and metric, so one long filing cannot crowd out the other. Follow-up questions inherit the missing company, year, or topic from the previous question.

`app/assistant/router.py` decides whether a message needs retrieval at all. Library questions are answered from the database. General finance terms get a labelled explanation with no company facts. Everything else goes through the full cited pipeline.

### Document Library and Scoped Search

The Library page lists every filing with a link to the original on SEC EDGAR. Users can select specific filings, and the selection becomes a SQL filter on both vector and keyword search. A selection is never silently widened: if it cannot be honoured, the request fails with a clear message.

### Hedged Model Calls

`app/hedge.py` — if the main model has not answered within 8 seconds, or fails, a backup model is asked as well and the first successful answer wins. The citation judge works the same way after 5 seconds. This replaced a 10-minute default timeout that could leave a question hanging.

### Resumable Embedding Loader

`ingest/load_missing_chunks.py` — 7,292 chunks exceed the free daily embedding quota. The loader stores all text first, so keyword search works immediately, then adds vectors in batches. Each batch is saved, and the next run continues where the last one stopped.

### Fail-Closed Grounding Validator

After synthesis, a separate judge LLM (`gemini-3.5-flash-lite`) verifies each cited claim against the raw chunk text. If a claim fails, the lines that depend on it are removed, or the answer is rewritten once and checked again. If nothing can be confirmed, the turn is **blocked**. A citation can only point to a passage retrieved during the same turn. If the judge cannot run, the answer is not shown.

### Citation Auto-Correction Pipeline

`gemini-3.1-flash-lite` frequently writes raw UUID chunk IDs instead of sequential citation integers. A post-processing layer automatically translates UUID markers to 1-based sequential indexes and re-indexes citations before the grounding validation step.

---

## Benchmark Results

> Measured on 25 December 2026 with `evals/evaluate.py` — 50 questions with known answers, run through the live app's pipeline. The search planner was improved after this run.

| Measure | Result |
|---|---|
| Correct answers | 36 of 41 (88%) |
| Wrong answers shown | 2 of 41 |
| Blocked by the citation check | 3 of 41 |
| Unanswerable questions refused | 7 of 8 |
| Median response time | 8.3 s |

One more question got no answer because the AI service was busy.

---

## Stack

| Layer | Choice |
|---|---|
| Backend | Python 3.12 + FastAPI + Uvicorn |
| LLM orchestration | PydanticAI (typed agentic pipeline) |
| Agent model | `gemini-3.1-flash-lite` (grounded synthesis), `gemini-3.5-flash-lite` as backup |
| Grounding judge | `gemini-3.5-flash-lite` (isolated citation validation) |
| Embeddings | `gemini-embedding-2` (768-dim) |
| Vector search | pgvector HNSW (cosine similarity) |
| Keyword search | Postgres `tsvector` / GIN index |
| Hybrid ranking | Reciprocal Rank Fusion (Python, no extra dep) |
| Rate limiting | Sliding-window token bucket (`asyncio.Lock` + `deque`) |
| Database | Supabase Postgres + Supavisor connection pooler |
| Auth | Supabase Auth (JWT) |
| ORM + Migrations | SQLAlchemy 2.0 + Alembic |
| Hosting | Render (Docker API + static site), configured in `render.yaml` |
| CI | GitHub Actions: lint, tests, frontend build |
| Frontend | Vite + React + TypeScript |
| UI components | Tailwind CSS v4 + Shadcn/ui |
| Package mgmt | `uv` (backend) / `pnpm` (frontend) |

---

## Data Model

| Table | Purpose |
|---|---|
| `users` | One row per authenticated user, keyed by Supabase `auth.users.id` |
| `chat_threads` | Thread metadata, owner, title, timestamps |
| `chat_messages` | User and assistant messages in order, with any selected filings |
| `message_citations` | Normalized citation records linked to assistant messages |
| `source_documents` | Filing metadata + normalized Markdown content |
| `document_chunks` | Chunk text, 768-dim embedding, `tsvector`, page, section, ticker metadata |

---

## Repo Layout

```text
docintel/
├── README.md
├── render.yaml                      # Render deployment (API + website)
├── .github/workflows/               # CI and daily keep-awake job
├── data/
│   ├── download.py                  # SEC EDGAR downloader (EDGAR API)
│   └── convert_to_markdown.py       # Docling HTML → Markdown
├── backend/
│   ├── app/
│   │   ├── __init__.py              # IPv4 socket patch applied at startup
│   │   ├── main.py                  # FastAPI app + CORS + routers
│   │   ├── config.py                # All env vars via pydantic-settings
│   │   ├── hedge.py                 # Time limits + backup model
│   │   ├── api/
│   │   │   ├── chat.py              # /chat/stream with rate limiting
│   │   │   └── library.py           # Document library
│   │   ├── assistant/
│   │   │   ├── agent.py             # PydanticAI agent definition
│   │   │   ├── router.py            # Filing question, library, or finance term
│   │   │   ├── query_plan.py        # Companies, years, metrics, follow-ups
│   │   │   ├── definitions.py       # General finance terms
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
│   │       ├── models/              # SQLAlchemy table models
│   │       ├── library.py           # Filing list + load status
│   │       ├── chats.py             # Thread + message persistence
│   │       └── documents.py         # Chunk + embedding queries
│   ├── ingest/
│   │   ├── chunk_and_embed.py       # Chunker + Gemini batch embedding
│   │   ├── load_missing_chunks.py   # Resumable loader for the free quota
│   │   └── embeddings.py            # Retry + exponential backoff
│   ├── evals/                       # 50-question accuracy test
│   ├── scripts/
│   │   └── benchmark.py             # End-to-end latency benchmark
│   └── tests/                       # Offline tests, no API calls
└── frontend/
    └── src/
        ├── components/chat/         # Chat UI, citations, pipeline status
        ├── hooks/                   # useSession, useThreads, useChatTransport, useLibrary
        └── pages/                   # Login, SignUp, Chat, Library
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
uv run ../data/download.py              # set your email in USER_AGENT first
uv run ../data/convert_to_markdown.py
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

### 4. Accuracy test

```bash
cd backend && uv run python -m evals.evaluate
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
ALLOWED_ORIGINS=http://localhost:5173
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
- *"Which documents do you have?"*
- *"What is operating margin?"*

---

## Non-Goals

- No Next.js, SSR, or server components
- No direct LLM calls from the browser
- No separate managed vector database outside Supabase
- No multi-tenant architecture
- No real-time market data or stock recommendations
- No user document uploads: they would need background processing and private storage per user

---

## License

MIT
