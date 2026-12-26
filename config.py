"""Configuration for LogLensAI 
Everything that chages between laptop, cloud, is read from environment variables. I'm getting rid of hard code"""
import os
from dotenv import load_dotenv

load_dotenv()
#Reading an environment variable and converting to bool
def _get_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")
# 0, false, no, off, or anything else is false
 

def _get_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
 
 
def _get_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
 
 
def _registration_mode(raw) -> str:
    mode = (raw or "closed").strip().lower()
    return mode if mode in ("closed", "invite", "open") else "closed"


class Settings:
    # Postgres:  postgresql+psycopg://loglens:loglens@db:5432/loglens
    DATABASE_URL: str = os.environ.get(
        "DATABASE_URL", "sqlite:///./policy_assistant.db"
    )
 
    # Authorization 
    SECRET_KEY: str = os.environ.get("SECRET_KEY", "")
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = _get_int("ACCESS_TOKEN_EXPIRE_MINUTES", 60)
 
    # Debug endpoints will stay OFF unless explicitly enabled.
    ENABLE_DEBUG_ENDPOINTS: bool = _get_bool("ENABLE_DEBUG_ENDPOINTS", False)
 
    # Bootstrap admin: created once on startup if it does not exist.
    # I'm replacing the old /debug/create-user endpoint.
    BOOTSTRAP_ADMIN_USERNAME: str = os.environ.get("BOOTSTRAP_ADMIN_USERNAME", "")
    BOOTSTRAP_ADMIN_EMAIL: str = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "")
    BOOTSTRAP_ADMIN_PASSWORD: str = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "")
    #public demo user created once on startup if configured.
    DEMO_USERNAME: str = os.environ.get("DEMO_USERNAME", "")
    DEMO_EMAIL: str = os.environ.get("DEMO_EMAIL", "")
    DEMO_PASSWORD: str = os.environ.get("DEMO_PASSWORD", "")
 
    # Embeddings 
    EMBEDDING_MODEL: str = os.environ.get("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
    EMBEDDING_DIM: int = _get_int("EMBEDDING_DIM", 384)  # all-MiniLM-L6-v2 = 384
 
    # Cosine similarity floor for a chunk to be considered relevant.
    # NOTE: 0.7 (like i previosly had) is too strict for all-MiniLM-L6-v2. Real
    # matches on this model usually land between 0.35 and 0.60, so a 0.7 floor
    # silently discarded every chunk and always fell back to "no context".
    SIMILARITY_THRESHOLD: float = _get_float("SIMILARITY_THRESHOLD", 0.35)
    TOP_K_CHUNKS: int = _get_int("TOP_K_CHUNKS", 5)
 
    #  Chunking 
    # Since all-MiniLM-L6-v2 has a 256 token input limit which is roughly 1000
    # characters. Anything past that is silently truncated when the chunk is
    # embedded, so a larger chunk does not fail loudly, it just becomes partly
    # invisible to search. 
    # So keeping this under the limit. 
    # raise the token limit if later switch to a longer context embedding model
    CHUNK_MAX_CHARS: int = _get_int("CHUNK_MAX_CHARS", 800)
    CHUNK_OVERLAP_CHARS: int = _get_int("CHUNK_OVERLAP_CHARS", 120)
 
    # LLM 
    # mock | ollama | gemini | openai_compatible
    LLM_PROVIDER: str = os.environ.get("LLM_PROVIDER", "mock").strip().lower()
    LLM_MODEL: str = os.environ.get("LLM_MODEL", "")
    LLM_API_KEY: str = os.environ.get("LLM_API_KEY", "")
    LLM_BASE_URL: str = os.environ.get("LLM_BASE_URL", "")
    LLM_TIMEOUT_SECONDS: float = _get_float("LLM_TIMEOUT_SECONDS", 60.0)
    LLM_MAX_TOKENS: int = _get_int("LLM_MAX_TOKENS", 800)
    #temp = 0.2, Node: change it if needed after testing
    LLM_TEMPERATURE: float = _get_float("LLM_TEMPERATURE", 0.2)
    # Context window requested from Ollama. A full prompt (rag.py) plus the answer must fit.
    OLLAMA_NUM_CTX: int = _get_int("OLLAMA_NUM_CTX", 8192)
    # How long GET /health/llm reuses its last answer.
    LLM_HEALTH_CACHE_SECONDS: float = _get_float("LLM_HEALTH_CACHE_SECONDS", 30.0)
 
    
    # Who may create an account. closed (default): nobody; existing users sign in.
    # invite: signup needs a single-use invitation made by an administrator.
    # open: anyone may sign up. Open must be chosen on purpose, in every
    # environment; an unrecognised value is treated as closed.
    REGISTRATION_MODE: str = _registration_mode(os.environ.get("REGISTRATION_MODE"))
    # Second text signal for incident-to-log matching: embedding similarity (semantic.py).
    SEMANTIC_RETRIEVAL: bool = _get_bool("SEMANTIC_RETRIEVAL", True)
    SEMANTIC_MAX_CANDIDATES: int = _get_int("SEMANTIC_MAX_CANDIDATES", 400)
    # Emails, IP addresses and usernames in log text are shown and sent to the model as per-workspace
    # keyed pseudonyms (pseudonyms.py). PSEUDONYM_KEY defaults to a value derived from SECRET_KEY.
    MASK_PERSONAL_DATA: bool = _get_bool("MASK_PERSONAL_DATA", True)
    PSEUDONYM_KEY: str = os.environ.get("PSEUDONYM_KEY", "")
    INVITATION_DEFAULT_HOURS: int = _get_int("INVITATION_DEFAULT_HOURS", 72)
    INVITATION_MAX_HOURS: int = _get_int("INVITATION_MAX_HOURS", 24 * 30)
    PASSWORD_MIN_LENGTH: int = _get_int("PASSWORD_MIN_LENGTH", 10)
    PASSWORD_MAX_LENGTH: int = 128
    # Throttling of sign-in and sign-up attempts. In memory, per process.
    AUTH_RATE_LIMIT_ENABLED: bool = _get_bool("AUTH_RATE_LIMIT_ENABLED", True)
    LOGIN_FAILURES_PER_IP: int = _get_int("LOGIN_FAILURES_PER_IP", 20)
    LOGIN_FAILURES_PER_ACCOUNT: int = _get_int("LOGIN_FAILURES_PER_ACCOUNT", 10)
    LOGIN_FAILURES_PER_ACCOUNT_AND_IP: int = _get_int("LOGIN_FAILURES_PER_ACCOUNT_AND_IP", 5)
    SIGNUP_ATTEMPTS_PER_IP: int = _get_int("SIGNUP_ATTEMPTS_PER_IP", 10)
    AUTH_RATE_WINDOW_SECONDS: int = _get_int("AUTH_RATE_WINDOW_SECONDS", 900)
    # How many reverse proxies sit in front of the app and append to
    # X-Forwarded-For. 0 (default): the header is ignored and the socket address
    # is used. Set it only when the app is reachable solely through that many proxies.
    TRUSTED_PROXY_COUNT: int = _get_int("TRUSTED_PROXY_COUNT", 0)

    CORS_ORIGINS: str = os.environ.get("CORS_ORIGINS", "")

    # Uploads. Anything over a request limit is refused before the body is parsed.
    # Where runbook files are kept. A relative path is taken from the working
    # directory. Use one directory per database: recover_uploads.py can delete
    # files that its database does not know about.
    UPLOAD_DIR: str = os.environ.get("UPLOAD_DIR", "").strip() or "uploaded_files"
    MAX_UPLOAD_REQUEST_MB: float = _get_float("MAX_UPLOAD_REQUEST_MB", 25)  # POST /admin/upload
    MAX_REQUEST_KB: float = _get_float("MAX_REQUEST_KB", 1024)  # every other route
    MAX_LOG_UPLOAD_MB: float = _get_float("MAX_LOG_UPLOAD_MB", 20)
    MAX_LOG_LINES: int = _get_int("MAX_LOG_LINES", 200_000)
    MAX_DOCUMENTS_PER_WORKSPACE: int = _get_int("MAX_DOCUMENTS_PER_WORKSPACE", 100)
    MAX_LOG_ENTRIES_PER_WORKSPACE: int = _get_int("MAX_LOG_ENTRIES_PER_WORKSPACE", 1_000_000)
    # Set to true on a public deployment to keep uploads for global admins only.
    UPLOADS_REQUIRE_GLOBAL_ADMIN: bool = _get_bool("UPLOADS_REQUIRE_GLOBAL_ADMIN", False)
    # Uploads parsed at once, and how many may wait for a turn before getting a 503.
    MAX_CONCURRENT_INGESTIONS: int = _get_int("MAX_CONCURRENT_INGESTIONS", 2)
    MAX_QUEUED_INGESTIONS: int = _get_int("MAX_QUEUED_INGESTIONS", 8)
    INGEST_QUEUE_TIMEOUT_SECONDS: float = _get_float("INGEST_QUEUE_TIMEOUT_SECONDS", 30.0)
    INGEST_LOCK_TIMEOUT_SECONDS: float = _get_float("INGEST_LOCK_TIMEOUT_SECONDS", 15.0)
    INGEST_BATCH_SIZE: int = _get_int("INGEST_BATCH_SIZE", 1000)
    # Upload requests admitted at once, counted from the moment the headers arrive until
    # the work has finished (reading the body, queueing and parsing). Per process.
    MAX_INFLIGHT_UPLOADS: int = _get_int("MAX_INFLIGHT_UPLOADS", 10)
    # A client that sends no body bytes for this long, or takes this long overall, is cut off.
    UPLOAD_BODY_IDLE_TIMEOUT_SECONDS: float = _get_float("UPLOAD_BODY_IDLE_TIMEOUT_SECONDS", 30.0)
    UPLOAD_BODY_TOTAL_TIMEOUT_SECONDS: float = _get_float("UPLOAD_BODY_TOTAL_TIMEOUT_SECONDS", 120.0)
    # A document still "processing" after this long is treated as abandoned (the process
    # died) and no longer counts toward the document quota. See recover_uploads.py.
    STALE_PROCESSING_MINUTES: float = _get_float("STALE_PROCESSING_MINUTES", 60.0)
    # How long SQLite waits for another writer before the request gets a 503.
    SQLITE_BUSY_TIMEOUT_SECONDS: float = _get_float("SQLITE_BUSY_TIMEOUT_SECONDS", 30.0)
 
    @property
    def is_postgres(self) -> bool:
        return self.DATABASE_URL.startswith("postgres")
 
    @property
    def use_pgvector(self) -> bool:
        #pgvector only used when database is PostgreSQL and USE_PGVector is enabled
        return self.is_postgres and _get_bool("USE_PGVECTOR", True)
 
    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]
 
 
settings = Settings()
 
# gonna make application refuse to run if a secret key is not set
if not settings.SECRET_KEY:
    if settings.ENABLE_DEBUG_ENDPOINTS:
        settings.SECRET_KEY = "dev-only-insecure-key-change-me"
        print("WARNING: SECRET_KEY not set. Using an insecure dev key.")
    else:
        raise RuntimeError(
            "SECRET_KEY is not set. Copy .env.example to .env and set a real "
            "value (python -c \"import secrets; print(secrets.token_urlsafe(48))\")."
        )
 