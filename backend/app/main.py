import logging

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
import uvicorn
from app.api.auth import router as auth_router
from app.api.chat import router as chat_router
from app.api.library import router as library_router
from app.config import settings
from app.database.session import get_session

# Show timings of each step in the server log; the HTTP client itself is too chatty.
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(name)s %(message)s")
for noisy in ("httpx", "httpcore", "google_genai", "hpack"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

app = FastAPI(title="DocIntelAI")
app.include_router(auth_router)
app.include_router(chat_router)
app.include_router(library_router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict[str, str]:
    """Health check that touches the database; pinging it daily keeps Supabase awake."""
    try:
        with get_session() as session:
            session.execute(text("SELECT 1 FROM source_documents LIMIT 1"))
    except Exception as exc:
        logging.getLogger(__name__).exception("Database check failed")
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ready"}


if __name__ == "__main__":
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000)
