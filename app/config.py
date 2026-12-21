"""Application settings, read from environment variables (or a local .env file)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://docintel:docintel@localhost:5432/docintel"

    # "gemini" for real use, "fake" for offline tests.
    llm_provider: str = "gemini"
    gemini_api_key: str | None = None
    gemini_chat_model: str = "gemini-3.5-flash"
    # Tried in order when the main model is overloaded (503) or rate-limited (429).
    gemini_fallback_models: str = "gemini-2.5-flash,gemini-3.1-flash-lite"
    gemini_max_retries: int = 2
    # Model routing: light tasks (question rewriting, reranking, dataset picking) use the fast
    # model; analysis, reports and research use the reasoning model. Empty = GEMINI_CHAT_MODEL.
    gemini_fast_model: str = "gemini-3.1-flash-lite"
    gemini_reasoning_model: str = ""
    gemini_embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 768

    # Chunking
    chunk_size_chars: int = 1200
    chunk_overlap_chars: int = 200

    # Retrieval
    retrieval_candidates: int = 40
    retrieval_top_k: int = 10
    max_chunks_per_document: int = 4
    # Below this cosine similarity a chunk is not considered evidence at all.
    min_similarity: float = 0.35
    # Reranking of retrieved passages: heuristic (default, no extra call) | llm | off
    reranker: str = "heuristic"
    # Earlier turns of a conversation given to the model as context for a follow-up question.
    conversation_turns: int = 3

    # OCR: pages with fewer native-text characters than this are OCR'd.
    ocr_min_chars: int = 40
    ocr_dpi: int = 300
    # Pages whose average OCR word confidence is below this are flagged in the data notes.
    ocr_low_confidence: float = 80.0

    max_upload_mb: int = 25

    # Authentication. Set JWT_SECRET in .env; without it a random secret is generated at
    # start-up, which signs everyone out whenever the server restarts.
    jwt_secret: str | None = None
    jwt_expire_minutes: int = 8 * 60
    allow_registration: bool = True

    # External research. Only these domains (and their subdomains) are fetched.
    research_allowed_domains: str = (
        "abs.gov.au,data.gov.au,qld.gov.au,tq.com.au,tra.gov.au,austrade.gov.au,infrastructure.gov.au,"
        "rba.gov.au,tourism.australia.com"
    )
    # off (default): ABS Data API and pages users add. gemini: also Google Search grounding
    # (may be billed beyond the free allowance, so only with approval).
    research_web_search: str = "off"

    # Background jobs. The worker runs inside the web server unless WORKER_ENABLED=false
    # (then run `python -m app.worker` separately, or tests call jobs.run_pending()).
    worker_enabled: bool = True
    worker_poll_seconds: float = 1.0
    job_max_attempts: int = 3
    job_retry_base_seconds: float = 5.0
    # A running job whose worker has not reported for this long is treated as interrupted.
    job_stale_seconds: int = 90


@lru_cache
def get_settings() -> Settings:
    return Settings()
