# DocIntelAI

> An internal AI analyst assistant — ask plain-English questions about SEC filings and get sourced, citable answers.

Built with **FastAPI + PydanticAI + pgvector** on the backend and **Vite + React + Shadcn/ui** on the frontend, using **Google Gemini** for LLM completions and embeddings.

---

## What it does

Analysts spend half their week just *reading* 10-K and 10-Q filings before producing any original analysis. DocIntelAI eliminates that intake work:

- Ask questions in plain English about a curated corpus of SEC filings
- Get answers with inline citations pointing to the exact passage in the filing
- Grounding is enforced in code — the agent cannot answer without retrieved chunks

---

## Stack

| Layer | Tool |
|---|---|
| Backend | Python 3.12 + FastAPI |
| LLM orchestration | PydanticAI (typed agents) |
| LLM + Embeddings | Google Gemini (`gemini-3.1-flash-lite` + `gemini-embedding-2`) |
| Vector search | pgvector (768-dim cosine similarity, HNSW index) |
| Keyword search | Postgres full-text search (`tsvector` / GIN index) |
| Hybrid ranking | Reciprocal Rank Fusion (Python) |
| Database | Supabase Postgres |
| Auth | Supabase Auth (JWT) |
| Schema migrations | SQLAlchemy models + Alembic |
| Frontend | Vite + React + TypeScript |
| UI | Tailwind CSS v4 + Shadcn/ui |
| Package mgmt | `uv` (backend) / `pnpm` (frontend) |

---

## Repository layout

```
docintel/
├── .gitignore
├── README.md
├── data/
│   ├── download.py          # SEC EDGAR downloader — fetches 10-K filings
│   └── convert_to_markdown.py  # HTML → Markdown normalizer
├── backend/
│   ├── pyproject.toml       # Python dependencies (uv)
│   ├── alembic.ini          # Alembic config
│   ├── alembic/             # Database migrations
│   └── app/
│       ├── config.py        # All env vars via pydantic-settings
│       ├── main.py          # FastAPI app + routers
│       ├── api/             # HTTP route handlers
│       ├── assistant/       # PydanticAI agent + system prompt
│       ├── auth/            # Supabase JWT dependencies
│       ├── chat/            # Chat orchestration + streaming
│       ├── database/        # SQLAlchemy models + query helpers
│       ├── grounding/       # Citation validation logic
│       ├── retrieval/       # Hybrid retriever (vector + FTS + RRF)
│       └── schemas/         # Pydantic request/response schemas
├── frontend/
│   ├── src/
│   │   ├── App.tsx          # Router setup
│   │   ├── components/      # Auth guards, chat UI components
│   │   ├── hooks/           # useSession, useThreads, useChatTransport
│   │   ├── lib/             # Supabase client, HTTP layer, chat utils
│   │   └── pages/           # Login, SignUp, chat pages
│   └── ...
└── backend/ingest/
    ├── load_source_documents.py  # Parses manifest → inserts source_documents rows
    ├── chunk_and_embed.py        # Chunks text, embeds, stores in document_chunks
    ├── chunking.py               # Sentence-aware token-limited chunker
    └── embeddings.py             # Gemini batch embedding wrapper
```

---

## Prerequisites

**Backend:**
- [Python 3.12+](https://www.python.org/downloads/)
- [uv](https://docs.astral.sh/uv/) — `curl -LsSf https://astral.sh/uv/install.sh | sh`

**Frontend:**
- [Node.js LTS](https://nodejs.org/)
- [pnpm](https://pnpm.io/installation) — `corepack enable && corepack prepare pnpm@latest --activate`

**External services:**
- [Supabase](https://supabase.com) — hosted Postgres + pgvector + Auth
- [Google AI Studio](https://aistudio.google.com/apikey) — Gemini API key

---

## Local setup

### 1. Data — download SEC filings

Edit `USER_AGENT` at the top of `data/download.py` (SEC EDGAR requires a real email), then:

```bash
uv run data/download.py
```

Downloads the latest 5 × 10-K filings for AAPL, MSFT, NVDA, AMZN, GOOGL into `data/downloads/`.

### 2. Backend

```bash
cd backend
cp .env.example .env     # fill in your keys
uv sync
uv run alembic upgrade head      # creates all tables in Supabase
```

Start the server:

```bash
uv run uvicorn app.main:app --reload
```

### 3. Ingest documents

After the backend is running and the DB schema is applied:

```bash
# Load filing metadata into source_documents table
uv run python -m ingest.load_source_documents

# Chunk, embed, and store (takes a few minutes for 25 filings)
uv run python -m ingest.chunk_and_embed --all
```

### 4. Frontend

```bash
cd frontend
cp .env.example .env     # fill in your Supabase and backend URL
pnpm install
pnpm dev
```

Open `http://localhost:5173`.

---

## Key environment variables

### `backend/.env.example`

```
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_ANON_KEY=your-anon-key
SUPABASE_SERVICE_ROLE_KEY=your-service-role-key
DATABASE_URL=postgresql://postgres.your-project:password@aws-0-region.pooler.supabase.com:5432/postgres
GEMINI_API_KEY=your-gemini-api-key
```

### `frontend/.env.example`

```
VITE_SUPABASE_URL=https://your-project.supabase.co
VITE_SUPABASE_ANON_KEY=your-anon-key
VITE_API_BASE_URL=http://localhost:8000
```

---

## How the retrieval pipeline works

```
User question
     │
     ▼
 ┌─────────────────────────────────────┐
 │  Retriever (hybrid search)          │
 │  ┌──────────────┐ ┌───────────────┐ │
 │  │ pgvector ANN │ │ Postgres FTS  │ │
 │  │ (cosine sim) │ │ (tsvector)    │ │
 │  └──────┬───────┘ └──────┬────────┘ │
 │         └────────┬────────┘          │
 │              RRF fusion              │
 │           (top-k chunks)             │
 └─────────────────┬───────────────────┘
                   │
                   ▼
         PydanticAI agent
         (grounding enforced —
          cannot answer without chunks)
                   │
                   ▼
        Streaming SSE response
        with inline citations
```

Every answer traces back to a retrieved passage stored in `message_citations`. The agent is prohibited from generating unsupported claims.

---

## License

MIT
