from pydantic import computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Supabase
    supabase_url: str
    supabase_anon_key: str
    supabase_service_role_key: str
    database_url: str

    # Gemini (LLM + embeddings)
    gemini_api_key: str
    gemini_grounding_model: str = "gemini-3.5-flash-lite"
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_embedding_model: str = "gemini-embedding-2"
    gemini_embedding_dimensions: int = 768

    # Used when the main model is slow, down, or out of quota (separate free quota).
    gemini_fallback_model: str = "gemini-3.5-flash-lite"
    # Never let one stuck AI call block a question. Seconds per attempt.
    agent_timeout_seconds: float = 30
    prefetch_timeout_seconds: float = 25
    judge_timeout_seconds: float = 20
    # If a model has not answered by then, ask the other one as well.
    agent_hedge_seconds: float = 8
    judge_hedge_seconds: float = 5

    gemini_agent_request_limit: int = 6
    gemini_agent_temperature: float = 0.0

    retrieval_candidate_k: int = 30
    retrieval_top_k: int = 8
    retrieval_rrf_k: int = 60
    retrieval_neighbor_radius: int = 1
    retrieval_fts_config: str = "english"
    # Off: keywords are picked in code, which saves one AI call per search.
    retrieval_fts_keyword_use_llm: bool = False
    retrieval_fts_keyword_model: str = "gemini-3.1-flash-lite"
    retrieval_fts_keyword_min: int = 3
    retrieval_fts_keyword_max: int = 5
    retrieval_fts_keyword_fast_path_tokens: int = 5

    # Total questions per day across all users; protects the Gemini quota on a public link.
    daily_question_limit: int = 100

    # CORS — comma-separated string in .env, parsed into a list here
    allowed_origins: str = "http://localhost:5173"

    @computed_field
    @property
    def sqlalchemy_database_url(self) -> str:
        """Normalize Supabase-style URLs for SQLAlchemy + psycopg v3.

        Supabase gives postgresql:// but psycopg v3 needs postgresql+psycopg://.
        Without this Alembic and any direct SQLAlchemy engine will fail.
        """
        url = self.database_url
        if url.startswith("postgresql://"):
            return url.replace("postgresql://", "postgresql+psycopg://", 1)
        if url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+psycopg://", 1)
        return url

    @computed_field
    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",")]


settings = Settings()